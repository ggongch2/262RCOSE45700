"""경림 pudo3 로드뷰 판독(정차 순서 판독: 보도 → 차도–보도 사이 고정 장애물 → 주차장 입구 → 연석 앞 차선)을
이 화면의 사진 판독 자리에 붙이는 연결부.

- 판독 코드: PUDO3_DIR (기본 /workspace/vlm-bench/pudo3-gemma, 경림 작업본 복사 + Gemma llama-server 실행기)
- 모델: PUDO_VLM_LLAMA_URL의 llama-server (예: Gemma 4 12B). 없으면 경림 기본(Qwen3.5 4bit)을 씁니다.
- 결과: data/vlm_pudo3/ (경림 형식 기록 + 사진). 기존 data/vlm/ 판독과 섞지 않습니다.
- 화면에는 기존 사진 판독과 같은 형태(photo_decision, assessment.observations …)로 돌려줍니다.
  경림 판독은 관측값을 GIS에 적용하는 단계가 없으므로 apply는 지원하지 않습니다 (pudo3: True 표시).
"""
import base64
import os
import sys
import threading
import time
from pathlib import Path

from .photo_session import VLMError

PUDO3_DIR = Path(os.environ.get("PUDO3_DIR", "/workspace/vlm-bench/pudo3-gemma"))
# 재판정 = 6칸 한 장 방식 (일괄 판독 h5_multi_qwen/grid 와 같은 촬영·질문·판정). 판독 서버는 GRID_SCRIPT 안에서 :18081 (LLAMA_URL)
GRID_PYTHON = os.environ.get("PUDO_GRID_PYTHON", "/workspace/vlm-bench/env/kanana/bin/python")
GRID_SCRIPT = os.environ.get("PUDO_GRID_SCRIPT", "/workspace/vlm-bench/pseudo_gt/code/live_grid.py")
GRID_MODEL = {"model_id": "Qwen3.5-9B Q4_K_M · 6칸 사진 한 장 (grid), 보도·막는 구조물·출입구만 (차선은 GIS)",
              "model_path": "live_grid.py", "dtype": None, "attn_implementation": None,
              "thinking": {"localization": False, "assessment": False, "budget_tokens": 0}}
GRID_LABEL = ("6칸 한 장 — 윗줄: 같은 자리에서 숙여 찍은 왼쪽 옆 | 정차 지점 정면 | 오른쪽 옆 · "
              "아랫줄: 왼쪽 촬영지점에서 | 같은 자리 수평(도로에 수직) | 오른쪽 촬영지점에서")
FIELDS = ("sidewalk", "fixed_obstruction", "vehicle_entrance", "curb_line")
# 경림 판정 항목 → 화면 사유 이름 (사유 필터·집계 키로도 씀. 바꾸면 web/index.html RV_ITEMS도 맞출 것)
ROADVIEW_FIELD_LABELS = {"sidewalk": "보도", "barrier": "차도–보도 사이 고정 장애물",
                         "parking_entrance": "주차장 입구", "curb_line": "연석 앞 규제선"}


def _import_pudo3():
    if str(PUDO3_DIR) not in sys.path:
        sys.path.insert(0, str(PUDO3_DIR))
    from pudo3 import vlm as pudo3_vlm
    from pudo3 import vlm_inference
    from pudo3.vlm_policy import VLMError as Pudo3Error
    from pudo3.roadview import RoadviewError
    return pudo3_vlm, vlm_inference, (Pudo3Error, RoadviewError)


def _observations(record):
    """경림 판독값 → 화면의 세 가지 확인 항목 (보도 있음=True, 막힘·출입구=True면 나쁨)."""
    a = record.get("assessment") or {}
    sidewalk, barrier = a.get("sidewalk") or {}, a.get("barrier") or {}
    parking, line = a.get("parking_entrance") or {}, a.get("curb_line") or {}
    side_value = {"present": True, "absent": False}.get(sidewalk.get("value"))
    blocked = barrier.get("value")
    if blocked is True and barrier.get("opening") is True:
        blocked = False
    line_value = line.get("value")
    return {
        "sidewalk": {"value": side_value, "evidence": sidewalk.get("evidence", "")},
        "fixed_obstruction": {"value": blocked if isinstance(blocked, bool) else None, "evidence": barrier.get("evidence", "")},
        "vehicle_entrance": {"value": parking.get("value") if isinstance(parking.get("value"), bool) else None,
                             "evidence": parking.get("evidence", "")},
        "curb_line": {"value": line_value if isinstance(line_value, str) else None, "evidence": line.get("evidence", "")},
    }


def _to_draft(record, original_b64=None, search_b64=None, used_images=None):
    decision = record.get("decision") or {}
    conditions = decision.get("conditions") or []
    unverified = [u.get("reason") if isinstance(u, dict) else u for u in decision.get("unverified") or []]
    viewpoint = record.get("viewpoint") or {}
    timing = record.get("timing") or {}
    model = record.get("model") or {}
    result = {
        "pudo3": True,
        "draft_id": record["record_id"],
        "created_at": record.get("generated_at"),
        "assessment": {"candidate_id": record["candidate_id"], "observations": _observations(record)},
        "photo_decision": {
            "verdict": decision.get("verdict"),
            "decision_reason": decision.get("reason", ""),
            "reasons": [{"reason": r.get("reason", ""), "evidence": r.get("evidence", "")} for r in decision.get("fail_reasons") or []],
            "unverified": unverified,
            "scene_conditions": [{"label": c.get("label") or c.get("reason") or str(c)} if isinstance(c, dict) else {"label": str(c)}
                                 for c in decision.get("scene_conditions") or []],
            "scope": decision.get("scope", ""),
        },
        "analysis": {
            "requested_fields": list(FIELDS),
            "scene_observation": "\n".join(f"{c.get('label')}: {c.get('value')} ({c.get('status')}) — {c.get('evidence', '')}"
                                           for c in conditions),
            "barrier_check": f"[모델 답]\n{record.get('assessment_raw') or ''}",
            "objects": [],
            "quality_notes": [f"모델 {model.get('model_id')} · 판독 {timing.get('assessment_s')}초"
                              + (" · 생각 상한에서 끊음" if record.get("assessment_thinking_cut") else "")],
            "used_target_crop": False,
        },
        "capture": {"pano_id": record.get("pano_id"), "distance_m": record.get("distance_m"), "camera": record.get("camera"),
                    "viewpoint": {"pan": viewpoint.get("pan", 0)}, "elapsed_ms": (record.get("capture") or {}).get("elapsed_ms")},
    }
    if used_images:
        result["used_images"] = used_images
    if original_b64:
        result["preview_base64"] = original_b64
    if search_b64:
        result["detail_preview_base64"] = search_b64
    return result


class Pudo3PhotoSession:
    """pudo.photo_session.PhotoSession과 같은 메서드로 경림 판독을 부릅니다 (서버·화면 변경 최소화)."""

    def __init__(self, measurements, directory):
        pudo3_vlm, vlm_inference, self._errors = _import_pudo3()
        self.directory = Path(directory)
        self.images_dir = self.directory / "images"
        url = os.environ.get("PUDO_VLM_LLAMA_URL")
        if url:
            runner = vlm_inference.LlamaServerRunner(url, os.environ.get("PUDO_VLM_LLAMA_MODEL", "llama.cpp server"))
        else:
            from pudo3.config import resolve_model_path
            runner = vlm_inference.QwenRunner(resolve_model_path())
        self.status = None
        self.lock = threading.Lock()
        self.session = pudo3_vlm.QwenPhotoSession(measurements, self.directory, runner, log=self._log)

    # ---- 진행 상태 (화면이 1.5초마다 읽음)
    def _log(self, message):
        print(message, flush=True)
        if self.status:
            self.status["stage"] = message.split("] ", 1)[-1][:80]

    def current_status(self):
        status = self.status
        return {**status, "elapsed_s": round(time.time() - status["started_at"], 1)} if status else None

    # ---- 저장된 결과
    def summaries(self):
        """후보별 최신 로드뷰 판정 + 사유 항목 (화면이 사유를 GIS와 나눠 보여 주는 데 씀)."""
        cache = self.__dict__.setdefault("_reason_cache", {})
        result = {}
        for cid, row in self.session.index.items():
            key = row["record_id"]
            if key not in cache:
                record = self.session.latest(cid) or {}
                decision = record.get("decision") or {}
                labels = lambda items: [ROADVIEW_FIELD_LABELS.get(i.get("field"), "판독 실패") for i in items or []
                                        if isinstance(i, dict)]
                cache[key] = {"fails": labels(decision.get("fail_reasons")),
                              "unverified": labels(decision.get("unverified"))}
            result[cid] = {"verdict": row["verdict"], "created_at": row["generated_at"], "reason": row.get("reason", ""),
                           **cache[key]}
        return result

    def _image(self, record_id, name):
        path = self.images_dir / f"{record_id}_{name}.png"
        return base64.b64encode(path.read_bytes()).decode() if path.exists() else None

    def latest(self, candidate_id):
        record = self.session.latest(candidate_id)
        if record is None:
            return None
        rid = record["record_id"]
        return _to_draft(record, self._image(rid, "original"), self._image(rid, "search"), self._used_images(record))

    def _used_images(self, record):
        """기록의 used_images(AI에게 보낸 사진 목록)를 화면용으로: 단계·설명·사진(base64)."""
        out = []
        for item in record.get("used_images") or []:
            path = self.images_dir / Path(item.get("file", "")).name
            if path.is_file():
                mime = "image/jpeg" if path.suffix == ".jpg" else "image/png"
                out.append({"step": item.get("step", ""), "label": item.get("label", ""), "evidence": item.get("evidence", ""),
                            "src": f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"})
        return out

    # ---- 판독
    def analyze_roadview(self, payload, gis_context=None):
        if not isinstance(payload, dict) or not isinstance(payload.get("candidate_id"), str):
            raise VLMError("후보 ID가 필요합니다.")
        if (gis_context is not None and gis_context.get("verdict") == "불가"
                and payload.get("force_photo") is not True):
            reasons = ", ".join(gis_context.get("fail_reasons") or []) or "GIS 불가"
            raise VLMError(f"GIS에서 이미 불가로 판정되어 사진 판독을 생략합니다 ({reasons}).")
        if not self.lock.acquire(blocking=False):
            busy = self.current_status()
            raise VLMError(f"다른 로드뷰({busy['candidate_id']}, {busy['stage']}, {busy['elapsed_s']:.0f}초째)를 판독 중입니다. "
                           "완료 후 다시 시도하세요." if busy else "다른 로드뷰를 판독 중입니다. 완료 후 다시 시도하세요.")
        cid = payload["candidate_id"]
        try:
            self.status = {"candidate_id": cid, "stage": "카카오 로드뷰 캡처 중", "started_at": time.time()}
            try:
                return self._grid_roadview(cid, gis_context)
            except self._errors as error:
                raise VLMError(str(error)) from None
        finally:
            self.status = None
            self.lock.release()

    def _grid_roadview(self, cid, gis_context):
        """6칸 한 장 판독 (일괄 판독과 같은 방식): ⑤ 수평 원본은 여기서 찍고, 나머지 5장 촬영·붙이기·Qwen 판독은
        GRID_SCRIPT 하위 프로세스가 함 (판독 코드가 경림 pudo 패키지를 써서 사이트 pudo와 이름이 겹침)."""
        import json, subprocess, tempfile, uuid
        from datetime import datetime, timezone
        from pudo3.roadview import validate_capture, validate_target_pixel
        s = self.session
        candidate = s.candidates.get(cid)
        if candidate is None:
            raise VLMError("후보를 지도에서 선택하세요.")
        if s.roadview is None:
            from pudo3.roadview import KakaoRoadview
            s.roadview = KakaoRoadview()
        progress = s._progress(cid)
        t0 = time.time()
        image, metadata = s._capture(candidate, progress)
        metadata = validate_capture(metadata, candidate)
        metadata["target_pixel"] = validate_target_pixel(metadata.get("target_pixel"))
        self.images_dir.mkdir(parents=True, exist_ok=True)
        rid = uuid.uuid4().hex
        original = self.images_dir / f"{rid}_original.png"
        original.write_bytes(image)
        self._log(f"[{cid}] 6칸용 주변 사진 5장 촬영 중")
        with tempfile.TemporaryDirectory(prefix="grid_") as work:
            proc = subprocess.Popen([GRID_PYTHON, GRID_SCRIPT, cid, str(original), work],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            for line in proc.stderr:            # 진행 상황 → 화면 상태
                if line.strip() and "Traceback" not in line:
                    self._log(f"[{cid}] {line.strip()}")
            out, _ = proc.communicate(timeout=600)
            if proc.returncode != 0 or not out.strip():
                raise VLMError("6칸 판독 실패. Ubuntu 서버 창의 오류를 확인하세요.")
            r = json.loads(out.strip().splitlines()[-1])
            grid_name = f"{rid}_grid.jpg"
            (self.images_dir / grid_name).write_bytes(Path(r["grid"]).read_bytes())
        missing = [k for k, v in (r.get("shots") or {}).items() if v != "ok"]
        raw = ("※ 판정에는 보도·막는 구조물·차량 출입구만 씀. 아래 curb_line 답은 쓰지 않음 (차선은 GIS 규제선)"
               + (f"\n※ {r['repaired']}" if r.get("repaired") else "") + "\n" + (r.get("assessment_raw") or ""))
        record = {
            "schema_version": "pudo3-grid.v1", "record_id": rid,
            "generated_at": datetime.now(timezone.utc).isoformat(), "candidate_id": cid,
            "candidate_coordinates": candidate["coordinates"], "pano_id": metadata["pano_id"],
            "camera": metadata["camera"], "distance_m": metadata["distance_m"],
            "query_heading": metadata.get("query_heading", candidate["heading"]), "viewpoint": metadata["viewpoint"],
            "view_mode": metadata.get("view_mode"), "target_pixel": metadata["target_pixel"], "mode": "grid6",
            "assessment": r["assessment"], "assessment_raw": raw, "assessment_error": r.get("assessment_error"),
            "assessment_thinking": "", "assessment_thinking_cut": False, "curb_line_measure": None,
            "decision": r["decision"], "model": GRID_MODEL,
            "timing": {"capture_s": round(r["capture_s"] + 0.0, 1), "assessment_s": r["assessment_s"],
                       "total_s": round(time.time() - t0, 1)},
            "capture": {k: metadata.get(k) for k in ("elapsed_ms", "network_idle", "image_encoding")},
            "gis_context": None if not gis_context else {k: gis_context.get(k) for k in ("verdict", "fail_reasons", "check_reasons")},
            "used_images": [{"step": "판독", "label": GRID_LABEL + (f" (못 찍은 칸: {', '.join(missing)} — 회색)" if missing else ""),
                             "file": grid_name}],
        }
        s._save(record, {})
        progress(f"판독 끝: {record['decision']['verdict']} — {record['decision']['reason']}")
        return _to_draft(record, base64.b64encode(image).decode(), None, self._used_images(record))

    def analyze(self, payload, gis_context=None):
        raise VLMError("경림 방식 판독은 사진 업로드 판독을 지원하지 않습니다. 로드뷰 판독을 쓰세요.")

    def apply(self, payload):
        raise VLMError("경림 방식 판독은 판독값을 GIS에 적용하는 단계가 없습니다. 최종 판정에는 로드뷰 판정으로 반영됩니다.")
