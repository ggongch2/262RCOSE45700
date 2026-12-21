"""담당자 화면용 로컬 서버: 화면에서 기준값·규칙을 바꾸면 rules.py로 다시 판정합니다.

시작할 때 측정값(data/prepared/)을 한 번 읽어 두고(없거나 오래되면 준비), 요청마다 판정만 합니다.
127.0.0.1에만 열어 같은 컴퓨터에서만 접속됩니다. 외부 공개는 하지 않습니다.

  GET  /                  화면 (web/index.html)
  GET  /pudo_v0_data.js   기본 조건 판정 결과 + 지도 근거 레이어
  GET  /api/vlm/summary   후보별 최신 사진 판정 (목록 필터용)
  GET  /api/meta          기본 기준값, 규칙 목록
  POST /api/evaluate      {thresholds: {...}, rules_off: [...]} → 판정 FeatureCollection
  POST /api/export        같은 입력 → 현재 조건 결과가 들어간 단일 HTML (공유용)
"""

import argparse
import copy
import json
import os
import math
import threading
import time
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .config import DATA_DIR, SV_DIR, TH, WEB_DIR, api_key
from .export import data_script, standalone_html
from .measure import load_prepared
from .rules import RULE_NAMES, evaluate_all
from .vision import PhotoContractError, SCHEMA_VERSION, load_assessments, parse_assessments
from .photo_session import PhotoSession, VLMError

MAX_BODY = 64 * 1024
MAX_EXPORT_BODY = 1024 * 1024


class RequestError(ValueError):
    pass


def parse_conditions(body):
    """요청 본문 → (기준값 전체, 끈 규칙). 모르는 기준값 이름이나 숫자가 아닌 값은 거절합니다."""
    try:
        payload = json.loads(body or b"{}")
    except (ValueError, UnicodeError):
        raise RequestError("JSON 본문이 필요합니다.") from None
    if not isinstance(payload, dict):
        raise RequestError("JSON 객체가 필요합니다.")
    overrides = payload.get("thresholds") or {}
    rules_off = payload.get("rules_off") or []
    if not isinstance(overrides, dict) or not isinstance(rules_off, list):
        raise RequestError("thresholds는 객체, rules_off는 배열이어야 합니다.")
    unknown = set(overrides) - set(TH)
    if unknown:
        raise RequestError(f"모르는 기준값: {', '.join(sorted(unknown))}")
    thresholds = dict(TH)
    for name, value in overrides.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise RequestError(f"{name}: 0 이상의 숫자가 필요합니다.")
        thresholds[name] = value
    if any(not isinstance(code, str) or code not in RULE_NAMES for code in rules_off):
        raise RequestError("rules_off에 모르는 규칙 코드가 있습니다.")
    return thresholds, rules_off


class App:
    """측정값을 들고 판정 요청에 답합니다. HTTP와 무관하게 테스트할 수 있습니다."""

    def __init__(self, measurements, layers, web_dir, photos=None, photo_min_confidence=0.8, vlm=None):
        self.measurements, self.layers, self.web_dir = measurements, layers, web_dir
        self.photos, self.photo_min_confidence = photos, photo_min_confidence
        self.vlm = vlm
        self.photo_lock = threading.Lock()

    def evaluate(self, thresholds=None, rules_off=()):
        with self.photo_lock:
            photos = dict(self.photos or {})
        return evaluate_all(self.measurements, thresholds=thresholds, rules_off=rules_off,
                            photo_assessments=photos, photo_min_confidence=self.photo_min_confidence)

    def index_html(self):
        return (self.web_dir / "index.html").read_text(encoding="utf-8")

    def gis_context(self, candidate_id, thresholds):
        """Compute map-only context on the server, with all rules enabled."""
        measurements = [m for m in self.measurements if m["id"] == candidate_id]
        if not measurements:
            raise RequestError("모르는 후보 ID입니다.")
        feature = evaluate_all(measurements, thresholds=thresholds, rules_off=())["features"][0]
        p = feature["properties"]
        return {"candidate_id": p["id"], "coordinates": feature["geometry"]["coordinates"],
                "heading": p["heading"], "verdict": p["verdict"], "checks": p["checks"],
                "fail_reasons": p["fail_reasons"], "check_reasons": p["check_reasons"],
                "basis": "기존 GIS 계산·전체 규칙 적용·사진 미포함",
                "handled_by_gis": ["교차로·횡단보도·정류장·소화전 거리", "보호구역·안전지대·택시승강장", "지도에서 확보한 차로·폭·규제 정보"],
                "photo_tasks": ["GIS에 없거나 현장과 다른 규제선·정차 표지·허용 조건 확인",
                                "고정 시설·일시 점유·임시 시설을 구분하고 차량 출입 동선과 후보의 겹침 확인",
                                "고정 구조 기준의 문 개방 공간·승객 보도 이동 경로 확인",
                                "사진으로 정확한 거리·폭을 재추정하거나 지도 금지 조건을 해제하지 않음"],
                "thresholds": thresholds}

    def photo_proposal(self, assessment, context):
        """Provisional calculation with model values; never writes approved results."""
        row = copy.deepcopy(assessment)
        for observation in row["observations"].values():
            # This is a hypothetical preview, not a calibrated model confidence.
            observation["confidence"] = 1.0 if observation["value"] is not None else None
        photos = parse_assessments({"schema_version": SCHEMA_VERSION, "results": [row]})
        measurements = [m for m in self.measurements if m["id"] == row["candidate_id"]]
        feature = evaluate_all(measurements, thresholds=context["thresholds"], rules_off=(),
                               photo_assessments=photos, photo_min_confidence=1.0)["features"][0]
        p = feature["properties"]
        def axis(prefixes):
            fails = [r for r in p["fail_reasons"] if r.split(" ")[0] in prefixes]
            needs = [r for r in p["check_reasons"] if r.split(" ")[0] in prefixes]
            return {"verdict": "불가" if fails else "확인 필요" if needs else "가능",
                    "fail_reasons": fails, "check_reasons": needs}
        return {"verdict": p["verdict"], "fail_reasons": p["fail_reasons"],
                "check_reasons": p["check_reasons"], "provisional": True,
                "axes": {"legal": axis({"H1", "H2", "H3", "H4", "H5", "H6", "H7", "H8", "H9", "V0", "V1", "V4"}),
                         "boarding": axis({"A1", "A2", "A3", "A4", "A5", "A6", "P1", "V0", "V2", "V3"})},
                "basis": "GIS의 기존 근거 + 사진 법규 보완 + 승객 접근성·검토 전·전체 규칙 적용"}

    def default_script(self):
        return data_script(self.evaluate(), thresholds=TH, layers=self.layers)

    def export_html(self, thresholds, rules_off, poi_names=None):
        result = self.evaluate(thresholds, rules_off)
        for feature in result["features"]:
            properties = feature["properties"]
            name = (poi_names or {}).get(properties["id"])
            candidates = properties["poi_candidates"]
            if isinstance(name, str) and name.strip() and (
                any(name == candidate["name"] for candidate in candidates) or len(name.strip()) <= 100
            ):
                properties["poi_name"] = name.strip()
        script = data_script(result, thresholds=thresholds, layers=self.layers, rules_off=rules_off)
        return standalone_html(self.index_html(), script)


def make_handler(app):
    class Handler(BaseHTTPRequestHandler):
        def _send(self, status, body, content_type, extra=None):
            data = body.encode("utf-8") if isinstance(body, str) else body
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status, value):
            self._send(status, json.dumps(value, ensure_ascii=False), "application/json; charset=utf-8")

        def _body(self, limit=MAX_BODY):
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                raise RequestError("올바른 Content-Length가 필요합니다.") from None
            if length < 0 or length > limit:
                raise RequestError("요청 본문이 너무 큽니다.")
            return self.rfile.read(length)

        def do_GET(self):
            path = self.path.split("?")[0]
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, app.index_html(), "text/html; charset=utf-8")
            elif path == "/pudo_v0_data.js":
                self._send(HTTPStatus.OK, app.default_script(), "text/javascript; charset=utf-8")
            elif path == "/api/meta":
                self._json(HTTPStatus.OK, {"thresholds": TH, "rules": RULE_NAMES, "vlm": app.vlm is not None,
                                          "vlm_version": "roadview-access-v7" if app.vlm else None,
                                          # Kakao JS keys are browser keys locked to registered domains (Kakao console).
                                          "kakao_js_key": api_key("kakao")})
            elif path == "/api/vlm/summary":
                if app.vlm is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "--vlm 옵션으로 서버를 실행하세요."})
                    return
                self._json(HTTPStatus.OK, {"photo": app.vlm.summaries()})
            elif path in ("/api/vlm/latest", "/api/vlm/status"):
                if app.vlm is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "--vlm 옵션으로 서버를 실행하세요."})
                    return
                body = {"busy": app.vlm.current_status()}
                if path == "/api/vlm/latest":
                    candidate_id = (parse_qs(urlsplit(self.path).query).get("candidate_id") or [""])[0]
                    saved = app.vlm.latest(candidate_id)
                    if saved is not None:
                        # GIS context is recomputed with the default thresholds; the saved one is kept for reference.
                        context = app.gis_context(candidate_id, dict(TH))
                        saved["gis_context"] = context
                        if not saved.get("pudo3"):
                            saved["proposal"] = app.photo_proposal(saved["assessment"], context)
                    body["saved"] = saved
                self._json(HTTPStatus.OK, body)
            elif path.startswith("/review/"):
                # 검수 페이지 (data/review/, git 제외: 카카오 사진이 들어 있음). 읽기 전용, data/review 밖은 거부.
                root = (DATA_DIR / "review").resolve()
                target = (root / path[len("/review/"):]).resolve()
                if target.is_dir():   # /review/random/ → 그 폴더의 index.html
                    target = target / "index.html"
                types = {".html": "text/html; charset=utf-8", ".jpg": "image/jpeg", ".png": "image/png",
                         ".json": "application/json; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
                if target.is_relative_to(root) and target.is_file() and target.suffix in types:
                    self._send(HTTPStatus.OK, target.read_bytes(), types[target.suffix])
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다."})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다."})

        def do_POST(self):
            path = self.path.split("?")[0]
            if path.startswith("/api/vlm/"):
                self._vlm_post(path)
                return
            if path == "/review/save":
                # 검수 페이지의 사람 답 저장 → data/review/<page>/answers_<시각>.json (+ answers_latest.json)
                try:
                    data = json.loads(self._body(4 * 1024 * 1024) or b"{}")
                    page, answers = data.get("page"), data.get("answers")
                    folder = DATA_DIR / "review" / str(page)
                    if not (isinstance(page, str) and page.replace("_", "").replace("-", "").isalnum()
                            and folder.is_dir() and isinstance(answers, dict)):
                        raise RequestError("page와 answers가 필요합니다.")
                except (RequestError, ValueError) as error:
                    self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                    return
                text = json.dumps({"saved_at": time.strftime("%Y-%m-%dT%H:%M:%S"), "answers": answers}, ensure_ascii=False, indent=1)
                (folder / f"answers_{time.strftime('%Y%m%d_%H%M%S')}.json").write_text(text, encoding="utf-8")
                (folder / "answers_latest.json").write_text(text, encoding="utf-8")
                self._json(HTTPStatus.OK, {"saved": len(answers)})
                return
            try:
                body = self._body(MAX_EXPORT_BODY if path == "/api/export" else MAX_BODY)
                thresholds, rules_off = parse_conditions(body)
            except RequestError as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
                return
            if path == "/api/evaluate":
                self._json(HTTPStatus.OK, app.evaluate(thresholds, rules_off))
            elif path == "/api/export":
                poi_names = json.loads(body or b"{}").get("poi_names", {})
                if not isinstance(poi_names, dict):
                    self._json(HTTPStatus.BAD_REQUEST, {"error": "poi_names는 객체여야 합니다."})
                    return
                self._send(HTTPStatus.OK, app.export_html(thresholds, rules_off, poi_names), "text/html; charset=utf-8",
                           {"Content-Disposition": 'attachment; filename="pudo_result.html"'})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다."})

        def _vlm_post(self, path):
            if app.vlm is None:
                self._json(HTTPStatus.NOT_FOUND, {"error": "--vlm 옵션으로 서버를 실행하세요."})
                return
            # Same-origin only: the UI comes through the localhost SSH tunnel (http) or the Cloudflare Access tunnel (https).
            origin = self.headers.get("Origin")
            if origin and (urlsplit(origin).netloc != self.headers.get("Host") or urlsplit(origin).scheme not in ("http", "https")):
                self._json(HTTPStatus.FORBIDDEN, {"error": "같은 웹 화면에서 요청하세요."})
                return
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON 본문이 필요합니다."})
                return
            try:
                body = self._body(12 * 1024 * 1024 if path == "/api/vlm/analyze" else MAX_BODY)
                payload = json.loads(body)
                if not isinstance(payload, dict):
                    raise RequestError("JSON 객체가 필요합니다.")
                context = None
                if path in ("/api/vlm/roadview", "/api/vlm/analyze"):
                    thresholds, _ = parse_conditions(body)
                    context = app.gis_context(payload.get("candidate_id"), thresholds)
                if path == "/api/vlm/roadview":
                    result = app.vlm.analyze_roadview(payload, gis_context=context)
                elif path == "/api/vlm/analyze":
                    result = app.vlm.analyze(payload, gis_context=context)
                elif path == "/api/vlm/apply":
                    with app.photo_lock:
                        photos = app.vlm.apply(payload)
                        app.photos = {**(app.photos or {}), **photos}
                    result = {"saved": True}
                else:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다."})
                    return
                if context is not None:
                    result["gis_context"] = context
                    if not result.get("pudo3"):
                        result["proposal"] = app.photo_proposal(result["assessment"], context)
                self._json(HTTPStatus.OK, result)
            except (RequestError, VLMError, PhotoContractError, ValueError, UnicodeError) as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            except Exception as error:
                import traceback
                traceback.print_exc()
                print(f"VLM 오류: {type(error).__name__}: {error}", flush=True)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "VLM 실행 실패. Ubuntu 서버 창의 오류를 확인하세요."})

        def log_message(self, format, *args):   # 요청마다 출력하지 않습니다
            pass

    return Handler


def create_server(app, port=8000):
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(app))


def main(argv=None):
    parser = argparse.ArgumentParser(description="담당자 화면 로컬 서버 (127.0.0.1 전용)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--no-browser", action="store_true", help="브라우저를 자동으로 열지 않음")
    parser.add_argument("--refresh", action="store_true", help="측정값을 다시 준비")
    parser.add_argument("--photo-results", help="사진 판독 결과 JSON (선택)")
    parser.add_argument("--photo-min-confidence", type=float, default=0.8)
    parser.add_argument("--vlm", action="store_true", help="선택한 후보의 사진을 Kanana로 판독 (GPU 필요)")
    args = parser.parse_args(argv)
    print("측정값 준비 중… (입력이 바뀌었을 때만 다시 계산)", flush=True)
    measurements, layers = load_prepared(DATA_DIR, SV_DIR, refresh=args.refresh)
    photos = load_assessments(args.photo_results) if args.photo_results else None
    pudo3 = args.vlm and os.environ.get("PUDO_VLM_PIPELINE") == "pudo3"
    vlm = PhotoSession(measurements, DATA_DIR / "vlm") if args.vlm else None
    if vlm and vlm.result_path.exists() and not pudo3:
        photos = {**(photos or {}), **vlm.restored_assessments()}
    if pudo3:
        # 로드뷰 판독을 경림 pudo3 방식으로. 예전 방식 사진값(data/vlm/photo_results.json)은 GIS에 섞지 않음 (파일은 그대로)
        from .vlm_pudo3 import Pudo3PhotoSession
        vlm = Pudo3PhotoSession(measurements, DATA_DIR / "vlm_pudo3")
        print("VLM: 경림 pudo3 방식 · 결과 data/vlm_pudo3/", flush=True)
    app = App(measurements, layers, WEB_DIR, photos, args.photo_min_confidence, vlm=vlm)
    try:
        server = create_server(app, args.port)
    except OSError:
        parser.error(f"포트 {args.port}을 열 수 없습니다. 이미 실행 중이면 그 창을 쓰거나 --port 8001처럼 바꿔 주세요.")
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    print(f"후보 {len(measurements)}개. 화면: {url}  (끄려면 Ctrl+C)", flush=True)
    if not args.no_browser:
        threading.Timer(0.5, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 껐습니다.")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
