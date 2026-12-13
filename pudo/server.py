"""담당자 화면용 로컬 서버: 화면에서 기준값·규칙을 바꾸면 rules.py로 다시 판정합니다.

시작할 때 측정값(data/prepared/)을 한 번 읽어 두고(없거나 오래되면 준비), 요청마다 판정만 합니다.
127.0.0.1에만 열어 같은 컴퓨터에서만 접속됩니다. 외부 공개는 하지 않습니다.

  GET  /                  화면 (web/index.html)
  GET  /pudo_v0_data.js   기본 조건 판정 결과 + 지도 근거 레이어
  GET  /api/meta          기본 기준값, 규칙 목록
  POST /api/evaluate      {thresholds: {...}, rules_off: [...]} → 판정 FeatureCollection
  POST /api/export        같은 입력 → 현재 조건 결과가 들어간 단일 HTML (공유용)

정차 판독 (--vlm일 때만, GPU·Qwen3.5 모델·카카오 키 필요. pudo/vlm/):
  GET  /api/vlm/result?candidate_id=P0001   저장된 최신 판독 기록
  POST /api/vlm/roadview  {candidate_id, thresholds} → 로드뷰 캡처 + Qwen 판독(생각 끔) + Python 판정
  POST /api/vlm/locate    {candidate_id} → 로드뷰 캡처 + 보도 판독 지점만
  POST /api/vlm/reassess  {record_id, point:[x,y]} → 직접 지정한 보도 지점으로 다시 판독
"""

import argparse
import json
import math
import threading
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from .config import DATA_DIR, SV_DIR, TH, WEB_DIR
from .export import data_script, standalone_html
from .measure import load_prepared
from .rules import RULE_NAMES, evaluate_all
from .vision import load_assessments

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
        self.vlm = vlm   # 정차 판독 세션 (--vlm일 때만)

    def evaluate(self, thresholds=None, rules_off=()):
        return evaluate_all(self.measurements, thresholds=thresholds, rules_off=rules_off,
                            photo_assessments=self.photos, photo_min_confidence=self.photo_min_confidence,
                            qwen_summaries=self.vlm.summaries() if self.vlm else None)

    def meta(self):
        info = None
        if self.vlm:
            info = {**self.vlm.model_info(), "loaded": getattr(self.vlm.runner, "loaded", None),
                    "pipeline": "Qwen3.5 4bit 정차 판독(생각 끔) → Python 판정"}
        return {"thresholds": TH, "rules": RULE_NAMES, "vlm": info is not None, "vlm_info": info}

    def gis_context(self, candidate_id, thresholds):
        """정차 판독에 넘길 GIS 판정 (전체 규칙, 사진 미포함). 규제선(H5)이 정해졌으면 사진 차선 미확인을 판단 불가로 보지 않음."""
        measurements = [m for m in self.measurements if m["id"] == candidate_id]
        if not measurements:
            raise RequestError("모르는 후보 ID입니다.")
        feature = evaluate_all(measurements, thresholds=thresholds, rules_off=())["features"][0]
        p = feature["properties"]
        return {"candidate_id": p["id"], "coordinates": feature["geometry"]["coordinates"],
                "heading": p["heading"], "verdict": p["verdict"], "checks": p["checks"],
                "fail_reasons": p["fail_reasons"], "check_reasons": p["check_reasons"],
                "basis": "GIS 계산·전체 규칙 적용·사진 미포함"}

    def index_html(self):
        return (self.web_dir / "index.html").read_text(encoding="utf-8")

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
            length = int(self.headers.get("Content-Length") or 0)
            if length < 0 or length > limit:
                raise RequestError("요청 본문이 너무 큽니다.")
            return self.rfile.read(length)

        def do_GET(self):
            parts = urlsplit(self.path)
            path = parts.path
            if path in ("/", "/index.html"):
                self._send(HTTPStatus.OK, app.index_html(), "text/html; charset=utf-8")
            elif path == "/pudo_v0_data.js":
                self._send(HTTPStatus.OK, app.default_script(), "text/javascript; charset=utf-8")
            elif path == "/api/meta":
                self._json(HTTPStatus.OK, app.meta())
            elif path == "/api/vlm/result":
                if app.vlm is None:
                    self._json(HTTPStatus.NOT_FOUND, {"error": "--vlm 옵션으로 서버를 실행하세요."})
                    return
                candidate_id = (parse_qs(parts.query).get("candidate_id") or [""])[0]
                self._json(HTTPStatus.OK, {"record": app.vlm.latest(candidate_id)})
            else:
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다."})

        def do_POST(self):
            path = urlsplit(self.path).path
            if path.startswith("/api/vlm/"):
                self._vlm_post(path)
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
            from .vlm.roadview import RoadviewError, redact
            from .vlm.vlm_policy import VLMError
            origin = self.headers.get("Origin")
            if origin and (urlsplit(origin).netloc != self.headers.get("Host") or urlsplit(origin).scheme != "http"):
                self._json(HTTPStatus.FORBIDDEN, {"error": "같은 웹 화면에서 요청하세요."})
                return
            if self.headers.get("Content-Type", "").split(";")[0] != "application/json":
                self._json(HTTPStatus.BAD_REQUEST, {"error": "JSON 본문이 필요합니다."})
                return
            if path not in ("/api/vlm/roadview", "/api/vlm/reassess", "/api/vlm/locate"):
                self._json(HTTPStatus.NOT_FOUND, {"error": "없는 주소입니다."})
                return
            try:
                body = self._body()
                payload = json.loads(body)
                if not isinstance(payload, dict):
                    raise RequestError("JSON 객체가 필요합니다.")
                if path == "/api/vlm/reassess":
                    self._json(HTTPStatus.OK, app.vlm.reassess(payload))
                    return
                if path == "/api/vlm/locate":
                    self._json(HTTPStatus.OK, app.vlm.locate(payload))
                    return
                thresholds, _ = parse_conditions(body)
                context = app.gis_context(payload.get("candidate_id"), thresholds)
                result = app.vlm.analyze_roadview(payload, gis_context=context)
                result["gis_context"] = context
                self._json(HTTPStatus.OK, result)
            except RoadviewError as error:
                self._json(HTTPStatus.BAD_GATEWAY, {"error": f"로드뷰 실패 {error}", "stage": error.stage})
            except (RequestError, VLMError, ValueError, UnicodeError) as error:
                self._json(HTTPStatus.BAD_REQUEST, {"error": redact(error)})
            except Exception as error:
                import traceback
                traceback.print_exc()
                print(f"VLM 오류: {type(error).__name__}: {redact(error)}", flush=True)
                self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                           {"error": f"VLM 실행 실패 ({type(error).__name__}). 서버 창의 오류를 확인하세요."})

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
    parser.add_argument("--vlm", action="store_true",
                        help="정차 판독: 선택한 후보의 카카오 로드뷰를 Qwen3.5(4bit)로 판독 (GPU·모델·카카오 키 필요)")
    parser.add_argument("--vlm-model", help="로컬 Qwen3.5 모델 폴더 (기본 models/Qwen3.5-9B, 환경변수 PUDO_VLM_MODEL_PATH)")
    parser.add_argument("--save-diagnostics", action="store_true",
                        help="정차 판독 진단 이미지와 원본 응답을 runtime/vlm/diagnostics/에 저장")
    args = parser.parse_args(argv)
    model_path = None
    if args.vlm:
        from .vlm.config import ModelNotFoundError, require_vision_model, resolve_model_path
        from .vlm.vlm_inference import check_dependencies
        from .vlm.vlm_policy import VLMError
        model_path = resolve_model_path(args.vlm_model)
        try:
            require_vision_model(model_path)
            print("Qwen3.5 실행 패키지 확인 중…", flush=True)
            check_dependencies()
        except (ModelNotFoundError, VLMError) as error:
            raise SystemExit(str(error)) from None
    elif args.vlm_model or args.save_diagnostics:
        parser.error("--vlm-model, --save-diagnostics는 --vlm과 함께 쓰세요.")
    print("측정값 준비 중… (입력이 바뀌었을 때만 다시 계산)", flush=True)
    measurements, layers = load_prepared(DATA_DIR, SV_DIR, refresh=args.refresh)
    photos = load_assessments(args.photo_results) if args.photo_results else None
    vlm = None
    if args.vlm:
        from .vlm.config import DEFAULT_MODEL_ID, RUNTIME_DIR
        from .vlm.vlm import create_session
        vlm = create_session(measurements, RUNTIME_DIR, model_path, save_diagnostics=args.save_diagnostics)
        print(f"정차 판독: {DEFAULT_MODEL_ID} · {model_path} (첫 판독 요청 때 로딩) · 결과 {RUNTIME_DIR}", flush=True)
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
