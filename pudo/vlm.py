"""Manually selected candidate + supplied or SDK-rendered image -> observations.

No automatic candidate selection or model-generated GIS distances.
Heavy ML dependencies are imported only when the first analysis is requested.
"""
import base64
import copy
import hashlib
import importlib
import json
import math
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from .vision import SCHEMA_VERSION, parse_assessments
from .vlm_policy import PHOTO_FIELDS, VLMError, parse_photo_response
from .photo_decision import judge_photo

MODEL_ID = "kakaocorp/kanana-1.5-v-3b-instruct"
REVISION = "2e00ef13ccec2e99459a8eada18a1bfd05bff44b"
MAX_IMAGE_BYTES = 8 * 1024 * 1024
PHOTO_ACCESS_FIELDS = [
    "sidewalk",
    "curb_blocked",
    "fixed_obstruction",
    "passenger_path",
    "vehicle_entrance",
]
# Candidates with no sidewalk on the 1:1000 map are not roadview-judged. The road name ("…길") is not
# used: 406 of 1430 "길" candidates have a mapped sidewalk, and 7 of 9 sampled "no sidewalk" captures
# (2026-12-01) showed none (the other 2 were building-front paving level with the road).



def parse_model_output(text):
    return parse_photo_response(text)[0]


class KananaRunner:
    def __init__(self):
        self.model = self.processor = None

    def _load(self):
        if self.model is not None:
            return
        import torch
        from transformers import AutoProcessor
        from transformers.dynamic_module_utils import get_class_from_dynamic_module
        if not torch.cuda.is_available():
            raise VLMError("PyTorch에서 GPU를 사용할 수 없습니다.")
        model_class = get_class_from_dynamic_module(
            "modeling.KananaVForConditionalGeneration", MODEL_ID, revision=REVISION)
        module = importlib.import_module(model_class.__module__)
        original = module.CustomQwen2VLVE._from_config

        def eager(config, **kwargs):
            kwargs["attn_implementation"] = "eager"
            return original(config, **kwargs)

        processor = AutoProcessor.from_pretrained(MODEL_ID, revision=REVISION, trust_remote_code=True)
        with patch.object(module.CustomQwen2VLVE, "_from_config", side_effect=eager):
            model = model_class.from_pretrained(
                MODEL_ID, revision=REVISION, torch_dtype=torch.float16,
                attn_implementation="eager", device_map={"": 0})
        model.to(dtype=torch.float16)
        model.eval()
        for name in ("vision_model", "abstractor", "language_model"):
            part = getattr(model, name)
            dtypes = {str(p.dtype) for p in part.parameters() if p.is_floating_point()}
            print(f"{name}: {sorted(dtypes)}", flush=True)
            if dtypes != {"torch.float16"}:
                raise RuntimeError(f"{name}: FP16 통일 실패")
        self.processor, self.model = processor, model

    def __call__(self, image_bytes, target):
        return self.analyze(image_bytes, target, requested_fields=list(PHOTO_ACCESS_FIELDS))

    def analyze(self, image_bytes, target, capture=None, requested_fields=None):
        from .vlm_inference import analyze_scene
        return analyze_scene(self, image_bytes, target, capture=capture, requested_fields=requested_fields)


class LlamaServerRunner(KananaRunner):
    """Same prompt/parser/decision, but generation runs on a llama.cpp server
    (OpenAI-compatible /v1/chat/completions), e.g. Gemma 4 12B GGUF + mmproj.
    Enabled only when PUDO_VLM_LLAMA_URL is set; Kanana stays the default."""

    class _NoModel:
        device = "cpu"

        def to(self, *args, **kwargs):
            return self

    def __init__(self, url, model_name):
        super().__init__()
        self.url = url.rstrip("/")
        self.model_id = model_name
        self.model = self._NoModel()

    def _load(self):
        pass


def default_runner():
    import os
    url = os.environ.get("PUDO_VLM_LLAMA_URL")
    if url:
        return LlamaServerRunner(url, os.environ.get("PUDO_VLM_LLAMA_MODEL", "llama.cpp server"))
    print("경고: PUDO_VLM_LLAMA_URL이 없어 Kanana로 사진을 판독합니다. 평가(docs/vlm-eval.md)에서 Kanana는 "
          "사진과 무관한 답을 내 운영 판정에 권장하지 않습니다. Gemma 4 12B llama.cpp 서버 사용을 권장합니다.", flush=True)
    return KananaRunner()


class PhotoSession:
    def __init__(self, measurements, directory, runner=None, roadview=None):
        self.candidates = {m["id"]: m for m in measurements}
        self.directory = Path(directory)
        self.runner = runner or default_runner()
        self.roadview = roadview
        self.lock = threading.Lock()
        self.status = None   # what the running roadview judgment is doing, for the UI to poll
        self.result_path = self.directory / "photo_results.json"
        if self.result_path.exists():
            payload = json.loads(self.result_path.read_text(encoding="utf-8"))
            parse_assessments(payload)
            self.rows = {row["candidate_id"]: row for row in payload["results"]}
        else:
            self.rows = {}
        for row in self.rows.values():
            has_categories = all(k in row["observations"] for k in ("fixed_obstruction", "temporary_occupancy", "temporary_facility", "vehicle_entrance"))
            if not has_categories:
                for field in ("curb_blocked", "door_space", "passenger_path"):
                    row["observations"][field] = {"value": None, "confidence": None,
                        "evidence": "기존 판독은 고정 시설과 일시 상태를 구분하지 않았습니다. 재판독이 필요합니다."}
            for field in PHOTO_FIELDS:
                row["observations"].setdefault(field, {"value": None, "confidence": None,
                    "evidence": "기존 판독에 이 보완 항목이 없습니다. 새 기준으로 재판독이 필요합니다."})

    def _set_status(self, candidate_id, stage):
        started = self.status["started_at"] if self.status and self.status["candidate_id"] == candidate_id else time.time()
        self.status = {"candidate_id": candidate_id, "stage": stage, "started_at": started,
                       "elapsed_s": round(time.time() - started, 1)}

    def current_status(self):
        status = self.status
        return {**status, "elapsed_s": round(time.time() - status["started_at"], 1)} if status else None

    def _result(self, token, draft, image=None, detail=None):
        result = {"draft_id": token, "assessment": draft["assessment"], "photo_decision": draft["photo_decision"]}
        for key in ("analysis", "capture", "created_at"):
            if key in draft:
                result[key] = draft[key]
        if image:
            result["preview_base64"] = base64.b64encode(image).decode()
        if detail:
            result["detail_preview_base64"] = base64.b64encode(detail).decode()
        return result

    def latest(self, candidate_id):
        """Most recent saved judgment of a candidate (draft + saved images), or None."""
        best = None
        for path in self.directory.glob("draft-*.json"):
            try:
                draft = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if (draft.get("assessment") or {}).get("candidate_id") != candidate_id:
                continue
            stamp = draft.get("created_at") or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
            # Prefer judgments whose photo was kept (drafts from before photos were saved have none).
            key = (path.with_suffix(".png").exists(), stamp)
            if best is None or key > best[0]:
                best = (key, path, draft)
        if best is None:
            return None
        (_, stamp), path, draft = best
        token = path.stem.removeprefix("draft-")
        image, detail = (path.with_name(f"draft-{token}{suffix}.png") for suffix in ("", "_detail"))
        result = self._result(token, draft, image.read_bytes() if image.exists() else None,
                              detail.read_bytes() if detail.exists() else None)
        result["created_at"] = stamp
        if "gis_context" in draft:
            result["gis_context"] = draft["gis_context"]
        return result

    def summaries(self):
        """Latest photo verdict per candidate {id: {"verdict", "created_at"}} for list filters.
        Same choice as latest() (judgments with a kept photo first, then newest). Cached until the
        set of draft files changes, so the web can poll it while a batch job adds drafts."""
        paths = sorted(self.directory.glob("draft-*.json"))
        key = (len(paths), max((q.stat().st_mtime for q in paths), default=0))
        cached = getattr(self, "_summary_cache", None)
        if cached and cached[0] == key:
            return cached[1]
        best = {}
        for path in paths:
            try:
                draft = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            candidate_id = (draft.get("assessment") or {}).get("candidate_id")
            if not candidate_id:
                continue
            stamp = draft.get("created_at") or datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat(timespec="seconds")
            rank = (path.with_suffix(".png").exists(), stamp)
            if candidate_id not in best or rank > best[candidate_id][0]:
                best[candidate_id] = (rank, {"verdict": (draft.get("photo_decision") or {}).get("verdict"), "created_at": stamp})
        result = {candidate_id: value for candidate_id, (_, value) in best.items()}
        self._summary_cache = (key, result)
        return result

    def restored_assessments(self):
        return parse_assessments({"schema_version": SCHEMA_VERSION, "results": list(self.rows.values())})

    def _write(self, path, value):
        self.directory.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
        temporary.replace(path)

    def analyze(self, payload, gis_context=None):
        if not isinstance(payload, dict):
            raise VLMError("JSON 객체가 필요합니다.")
        candidate_id = payload.get("candidate_id")
        if not isinstance(candidate_id, str):
            raise VLMError("후보 ID가 필요합니다.")
        candidate = self.candidates.get(candidate_id)
        if candidate is None:
            raise VLMError("후보를 지도에서 선택하세요.")
        heading = payload.get("heading")
        if isinstance(heading, bool) or not isinstance(heading, (int, float)) or not math.isfinite(heading) or not 0 <= heading < 360:
            raise VLMError("사진의 실제 방향은 0 이상 360 미만이어야 합니다.")
        delta = abs(heading - candidate["heading"]) % 360
        if min(delta, 360 - delta) > 5:
            raise VLMError("후보 방향과 5° 이상 다릅니다. 후보 쪽 도로변을 바라보는 사진을 선택하세요.")
        target = payload.get("target")
        if not isinstance(target, str) or not 1 <= len(target.strip()) <= 300:
            raise VLMError("사진에서 판독할 도로변 위치를 입력하세요.")
        source = payload.get("image_source")
        if source not in {"own", "kakao", "google", "mapillary"}:
            raise VLMError("사진 출처를 선택하세요.")
        encoded = payload.get("image_base64")
        if not isinstance(encoded, str) or len(encoded) > (MAX_IMAGE_BYTES + 2) // 3 * 4:
            raise VLMError("사진은 8MB 이하로 선택하세요.")
        try:
            image = base64.b64decode(encoded, validate=True)
        except ValueError:
            raise VLMError("이미지 인코딩이 올바르지 않습니다.") from None
        if not image or len(image) > MAX_IMAGE_BYTES:
            raise VLMError("사진은 0보다 크고 8MB 이하여야 합니다.")
        if not self.lock.acquire(blocking=False):
            raise VLMError("다른 사진을 판독 중입니다. 완료 후 다시 시도하세요.")
        try:
            return self._draft(candidate, image, target.strip(), heading, source, gis_context=gis_context)
        finally:
            self.lock.release()

    def _draft(self, candidate, image, target, heading, source, capture=None, gis_context=None):
        model_target = target
        # The operational photo question is deliberately narrow: can a passenger
        # get from this curb to the sidewalk, and is any observed obstruction
        # permanent or merely present at capture time? GIS handles the other axes.
        requested_fields = list(PHOTO_ACCESS_FIELDS)
        if gis_context is not None:
            if gis_context.get("candidate_id") != candidate["id"]:
                raise VLMError("GIS 맥락과 사진 후보가 일치하지 않습니다.")
            h5 = next((check for check in gis_context.get("checks", [])
                       if check.get("item") == "H5 규제선"), None)
            if h5 is None or h5.get("pass") is None:
                requested_fields.extend(("curb_line", "stop_exception"))
        if isinstance(self.runner, KananaRunner):
            observations, raw = self.runner.analyze(
                image, model_target, capture=capture, requested_fields=requested_fields)
        else:
            observations, raw = self.runner(image, model_target)
        token = uuid.uuid4().hex
        row = {"candidate_id": candidate["id"], "coordinates": candidate["coordinates"],
               "heading": heading, "image_id": capture["pano_id"] if capture else hashlib.sha256(image).hexdigest(),
               "image_source": source, "model": getattr(self.runner, "model_id", MODEL_ID),
               "observations": observations}
        parse_assessments({"schema_version": SCHEMA_VERSION, "results": [row]})
        draft = {"assessment": row, "raw_response": raw, "target": target, "revision": REVISION,
                 "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        draft["photo_decision"] = judge_photo(observations, required_fields=requested_fields)
        if gis_context is not None:
            draft["gis_context"] = gis_context
        try:
            analysis = json.loads(raw)
        except (ValueError, TypeError):
            analysis = None
        if isinstance(analysis, dict) and analysis.get("report_type") in {"vlm-observations.v2", "vlm-observations.v3", "vlm-observations.v4", "vlm-observations.v5", "vlm-observations.v6", "vlm-observations.v7", "vlm-observations.v8"}:
            draft["analysis"] = analysis
            if analysis.get("report_type") in {"vlm-observations.v5", "vlm-observations.v6"} and analysis.get("direct_reason"):
                # Keep the deterministic decision reason (which states the exact
                # present/absent/unknown condition). The model's free-form summary
                # remains available separately for review and must not blur it.
                draft["photo_decision"]["model_reason"] = analysis["direct_reason"]
        if capture:
            detail = capture.get("detail_image")
            stored = {k: v for k, v in capture.items() if k != "detail_image"}
            if isinstance(detail, (bytes, bytearray)):
                stored["detail_image_sha256"] = hashlib.sha256(detail).hexdigest()
            draft["capture"] = {**stored, "image_sha256": hashlib.sha256(image).hexdigest()}
        self._write(self.directory / f"draft-{token}.json", draft)
        # Keep the judged photos next to the draft so a past judgment can be shown again without
        # calling Kakao or the model (data/ is local-only and gitignored).
        detail = capture.get("detail_image") if capture else None
        detail = bytes(detail) if isinstance(detail, (bytes, bytearray)) else None
        if capture:
            (self.directory / f"draft-{token}.png").write_bytes(image)
            if detail:
                (self.directory / f"draft-{token}_detail.png").write_bytes(detail)
        return self._result(token, draft, image if capture else None, detail)

    def analyze_roadview(self, payload, gis_context=None):
        if not isinstance(payload, dict) or not isinstance(payload.get("candidate_id"), str):
            raise VLMError("후보 ID가 필요합니다.")
        candidate = self.candidates.get(payload["candidate_id"])
        if candidate is None:
            raise VLMError("후보를 지도에서 선택하세요.")
        if (gis_context is not None and gis_context.get("verdict") == "불가"
                and payload.get("force_photo") is not True):
            # A photo can never lift a GIS 불가; skip the capture and GPU time.
            reasons = ", ".join(gis_context.get("fail_reasons") or []) or "GIS 불가"
            raise VLMError(f"GIS에서 이미 불가로 판정되어 사진 판독을 생략합니다 ({reasons}).")
        if not self.lock.acquire(blocking=False):
            busy = self.current_status()
            raise VLMError(f"다른 로드뷰({busy['candidate_id']}, {busy['stage']}, {busy['elapsed_s']:.0f}초째)를 판독 중입니다. "
                           "완료 후 다시 시도하세요." if busy else "다른 로드뷰를 판독 중입니다. 완료 후 다시 시도하세요.")
        cid = candidate["id"]
        try:
            self._set_status(cid, "카카오 로드뷰 캡처 중")
            if self.roadview is None:
                from .roadview import KakaoRoadview
                self.roadview = KakaoRoadview()
            if hasattr(self.roadview, "on_stage"):
                self.roadview.on_stage = lambda stage: self._set_status(cid, stage)
            image, metadata = self.roadview(candidate)
            self._set_status(cid, "AI 판독 중")
            from .roadview import validate_capture
            metadata = validate_capture(metadata, candidate)
            target = "카카오 로드뷰 자동 캡처 (빨간 원 = 지면의 후보 위치)"
            # heading is the GIS query orientation; actual camera viewpoint is recorded
            # separately in capture, since the panorama center differs from the curb.
            return self._draft(candidate, image, target, candidate["heading"], "kakao", capture=metadata,
                               gis_context=gis_context)
        finally:
            self.status = None
            self.lock.release()

    def apply(self, payload):
        if not isinstance(payload, dict) or payload.get("confirmed") is not True:
            raise VLMError("사진의 후보·위치·방향과 각 판독값을 확인한 후 적용하세요.")
        token = payload.get("draft_id")
        if not isinstance(token, str) or len(token) != 32 or any(c not in "0123456789abcdef" for c in token):
            raise VLMError("판독 초안을 찾을 수 없습니다.")
        with self.lock:
            path = self.directory / f"draft-{token}.json"
            if not path.exists():
                raise VLMError("판독 초안을 찾을 수 없습니다.")
            draft = json.loads(path.read_text(encoding="utf-8"))
            row = copy.deepcopy(draft["assessment"])
            supplied = payload.get("observations")
            if not isinstance(supplied, dict) or set(supplied) != set(row["observations"]):
                raise VLMError("표시된 사진 판독 항목을 모두 확인하세요.")
            for item in supplied.values():
                if not isinstance(item, dict) or set(item) != {"value", "evidence"} or not isinstance(item["evidence"], str) or len(item["evidence"]) > 2000:
                    raise VLMError("판독값과 근거를 확인하세요.")
            contract_row = {**row, "observations": {name: {**item, "confidence": None}
                                                    for name, item in supplied.items()}}
            parse_assessments({"schema_version": SCHEMA_VERSION, "results": [contract_row]})
            reviewed, _ = parse_photo_response(json.dumps(supplied, ensure_ascii=False))
            for name in row["observations"]:
                item = supplied[name]
                # 1.0 is a reviewed-observation marker, not a model probability.
                normalized = reviewed[name]
                row["observations"][name] = {**normalized, "confidence": None if normalized["value"] is None else 1.0}
            row["model"] += " + human-reviewed (confidence=review flag, not probability)"
            parse_assessments({"schema_version": SCHEMA_VERSION, "results": [row]})
            updated = {**self.rows, row["candidate_id"]: row}
            self._write(self.result_path, {"schema_version": SCHEMA_VERSION, "results": list(updated.values())})
            self.rows = updated
            return parse_assessments({"schema_version": SCHEMA_VERSION, "results": list(updated.values())})
