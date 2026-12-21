"""Render the official Kakao Roadview SDK in an isolated, short-lived browser.

The image stays in memory. No user browser session, cookies or arbitrary URL is used.
"""
import io
import json
import math
import time
from urllib.parse import quote

from .config import api_key


class RoadviewError(ValueError):
    pass


# Capture geometry (curb-front-v2).
CAMERA_HEIGHT_M = 1.8      # effective roadview camera height, fitted so the marker lands on the curb line
                           # (2.5 m put it ~1 lane out; P0451-P0454 curb rows imply 1.65-2.0 m)
MAX_PAN_OFFSET = 35        # turn from the curb normal toward the candidate by at most this many degrees
MIN_TILT, MAX_TILT = 5, 25 # look down so the curb sits in the middle of the frame (positive = down)
MARKER_MARGIN = 30         # keep the marker within this many degrees of the frame centre (half FOV ~45 x 29)
MAX_BEARING_OFFSET = 120   # candidate this far behind the curb normal: the panorama was shot from the far side
                           # of the curb (e.g. an old sidewalk panorama, P0526 162 deg, 5.3 m), so the photo shows another spot
FAR_SIDE_MIN_DISTANCE_M = 3  # closer than this the camera is almost above the candidate and the bearing is noise (P1413 1.4 m)
SDK_RETRIES = 3            # reloads when Kakao never answers (some panoramas, e.g. P1494, stall forever)
DETAIL_ZOOM = 3            # second capture aimed at the candidate for real (not upscaled) detail
VIEW_MODE = "curb-front-v2"
# Kakao navigation arrows and zoom/compass buttons cover the curb. The copyright notice stays visible.
HIDE_UI_CSS = ('#roadview [id^="_ar_"],#roadview [id^="_at_"],#roadview [id^="rtxt_"],'
               '#roadview [id^="back_rtxt_"],#roadview [id^="_box_util_"]{display:none!important}')


def viewer_html(key, candidate):
    lon, lat = candidate["coordinates"]
    heading = candidate["heading"]
    if not all(isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n)
               for n in (lon, lat, heading)) or not (-180 <= lon <= 180 and -90 <= lat <= 90):
        raise RoadviewError("후보 좌표가 올바르지 않습니다.")
    data = json.dumps({"lon": lon, "lat": lat, "heading": heading})
    sdk = "https://dapi.kakao.com/v2/maps/sdk.js?autoload=false&appkey=" + quote(key, safe="")
    return """<!doctype html><html><head><meta charset="utf-8">
<style>html,body,#roadview{margin:0;width:100%;height:100%;overflow:hidden}__HIDE_UI__</style></head>
<body><div id="roadview"></div><script>
window.captureStartedAt=Date.now();
window.captureState={status:'loading',stage:'SDK 스크립트 대기'};
window.addEventListener('error',()=>{window.captureState={status:'error',stage:'브라우저 오류',error:'로드뷰 초기화 실패. 키와 Web 도메인 등록을 확인하세요.'}});
const c=__CANDIDATE__;
function startRoadview(){
  window.captureState.stage='Kakao maps.load 대기';
  kakao.maps.load(()=>{
    window.captureState.stage='가장 가까운 파노라마 조회';
    const position=new kakao.maps.LatLng(c.lat,c.lon);
    const rv=window.__rv=new kakao.maps.Roadview(document.getElementById('roadview'));
    kakao.maps.event.addListener(rv,'init',()=>{
      try {
        window.captureState.stage='파노라마 초기화·정면 방향 설정';
        const camera=rv.getPosition();
        const projected=rv.getProjection().viewpointFromCoords(position,0);
        // Ground distance camera -> candidate. viewpointFromCoords(position,0) puts the
        // point at camera height (tilt 0), so the marker floated on building walls.
        // Place it on the ground instead, assuming the camera height.
        const dN=(c.lat-camera.getLat())*111320, dE=(c.lon-camera.getLng())*111320*Math.cos(c.lat*Math.PI/180);
        const groundDist=Math.max(1,Math.hypot(dN,dE));
        const groundTilt=Math.atan2(__CAM_H__,groundDist)*180/Math.PI;   // positive = looking down
        // candidate.heading is the curb normal. Face the curb, but turn toward the
        // candidate by at most __MAX_PAN__ deg so the marker stays inside the frame
        // when the nearest panorama is ahead of or behind the candidate.
        const offset=((projected.pan-c.heading+540)%360)-180;
        // Beyond that (panorama far ahead/behind along the curb) turn just enough to keep
        // the marker __MARGIN__ deg from centre; look down further when the camera is almost
        // above the candidate (wide roads where the car drove in the curb lane).
        let frontOffset=Math.max(-__MAX_PAN__,Math.min(__MAX_PAN__,offset));
        if(Math.abs(offset-frontOffset)>__MARGIN__) frontOffset=offset-Math.sign(offset)*__MARGIN__;
        const frontPan=(c.heading+frontOffset+360)%360;
        const frontTilt=Math.max(Math.max(__MIN_TILT__,Math.min(__MAX_TILT__,groundTilt*0.6)),groundTilt-25);
        const frontZoom=0;
        window.__target={pan:projected.pan,tilt:groundTilt};
        const targetViewpoint=new kakao.maps.Viewpoint(projected.pan,groundTilt,0,rv.getPanoId());
        const anchor=new kakao.maps.CustomOverlay({position:targetViewpoint,map:rv,
          xAnchor:0.5,yAnchor:0.5,
          content:'<div id="vlm-target-anchor" style="width:16px;height:16px;border:3px solid #e11;background:#fff8;border-radius:50%;box-sizing:border-box"></div>'});
        let checks=0, completed=false;
        const finishWhenProjected=()=>{
          if(completed)return;
          const e=document.getElementById('vlm-target-anchor');
          if(e){
            const r=e.getBoundingClientRect();
            if(r.width>0&&r.height>0&&r.right>0&&r.bottom>0&&r.left<innerWidth&&r.top<innerHeight){
              completed=true;
              window.captureState={status:'ready',pano_id:String(rv.getPanoId()),
                stage:'정면 로드뷰 준비 완료',
                camera:[camera.getLng(),camera.getLat()],query_heading:c.heading,
                viewpoint:rv.getViewpoint(),target_bearing:projected.pan,
                front_offset:frontOffset,bearing_offset:offset,ground_distance_m:groundDist,
                ground_tilt:groundTilt,camera_height_assumed_m:__CAM_H__,
                view_mode:'__VIEW_MODE__',target_marker:true};
              return;
            }
          }
          if(++checks<100)setTimeout(finishWhenProjected,50);
          else window.captureState={status:'error',stage:'후보 마커 투영',error:'후보 위치 표시를 로드뷰 화면에 투영하지 못했습니다.'};
        };
        kakao.maps.event.addListener(rv,'viewpoint_changed',finishWhenProjected);
        rv.setViewpoint({pan:frontPan,tilt:frontTilt,zoom:frontZoom});
        setTimeout(finishWhenProjected,0);
      } catch(e){window.captureState={status:'error',stage:'정면 방향 설정',error:'후보 쪽 로드뷰 방향을 설정하지 못했습니다.'}}
    });
    new kakao.maps.RoadviewClient().getNearestPanoId(position,30,pano=>{
      window.captureState.stage='파노라마 ID 응답 수신';
      if(!pano){window.captureState={status:'error',stage:'파노라마 조회',error:'후보 반경 30m 안에 로드뷰가 없습니다.'};return}
      rv.setPanoId(pano,position);
    });
  });
}
</script><script src="__SDK__" onload="startRoadview()" onerror="window.captureState={status:'error',stage:'SDK 스크립트 로드',error:'카카오 SDK를 읽지 못했습니다. 키·네트워크·도메인 등록을 확인하세요.'}"></script></body></html>""".replace("__CANDIDATE__", data).replace("__HIDE_UI__", HIDE_UI_CSS).replace("__CAM_H__", str(CAMERA_HEIGHT_M)).replace("__MAX_PAN__", str(MAX_PAN_OFFSET)).replace("__MIN_TILT__", str(MIN_TILT)).replace("__MAX_TILT__", str(MAX_TILT)).replace("__VIEW_MODE__", VIEW_MODE).replace("__MARGIN__", str(MARKER_MARGIN)).replace("__SDK__", sdk.replace("&", "&amp;"))


def validate_capture(metadata, candidate):
    if not isinstance(metadata, dict) or metadata.get("status") != "ready":
        raise RoadviewError("로드뷰가 준비되지 않았습니다.")
    camera = metadata.get("camera")
    if not isinstance(camera, list) or len(camera) != 2 or not all(
            isinstance(n, (int, float)) and not isinstance(n, bool) and math.isfinite(n) for n in camera):
        raise RoadviewError("로드뷰 촬영 좌표를 확인할 수 없습니다.")
    if not (-180 <= camera[0] <= 180 and -90 <= camera[1] <= 90):
        raise RoadviewError("로드뷰 촬영 좌표가 올바르지 않습니다.")
    lon, lat = candidate["coordinates"]
    dx = (camera[0] - lon) * 111320 * math.cos(math.radians(lat))
    dy = (camera[1] - lat) * 111320
    distance = math.hypot(dx, dy)
    if distance > 30 or distance < 1:
        raise RoadviewError("촬영 지점이 후보에서 너무 멀거나 가까워 대상 도로변을 특정할 수 없습니다.")
    v = metadata.get("viewpoint")
    if not isinstance(v, dict) or not all(isinstance(v.get(k), (int, float)) and math.isfinite(v[k]) for k in ("pan", "tilt", "zoom")):
        raise RoadviewError("로드뷰 방향을 확인할 수 없습니다.")
    pan_delta = ((v["pan"] - candidate["heading"] + 540) % 360) - 180
    front, bearing, ground = (metadata.get(k) for k in ("front_offset", "bearing_offset", "ground_tilt"))
    if all(isinstance(n, (int, float)) and math.isfinite(n) for n in (front, bearing, ground)):
        if abs(bearing) > MAX_BEARING_OFFSET and distance >= FAR_SIDE_MIN_DISTANCE_M:
            raise RoadviewError("로드뷰 촬영 위치가 후보 연석의 반대편이라 대상 도로변을 정면으로 볼 수 없습니다.")
        # The view turns from the curb normal only as far as needed to keep the marker in frame.
        pan_ok = abs(pan_delta - front) <= 1 and abs(bearing - front) <= max(MAX_PAN_OFFSET, MARKER_MARGIN) + 1
        tilt_ok = MIN_TILT - 1 <= v["tilt"] <= max(MAX_TILT, ground - 25) + 1
    else:
        pan_ok = abs(pan_delta) <= MAX_PAN_OFFSET + 1
        tilt_ok = MIN_TILT - 1 <= v["tilt"] <= MAX_TILT + 1
    if not pan_ok or not tilt_ok or abs(v["zoom"]) > 0.1:
        raise RoadviewError("후보 도로변의 정면 방향·내려다보는 각도·기본 확대 상태로 로드뷰를 맞추지 못했습니다.")
    if metadata.get("view_mode") != VIEW_MODE:
        raise RoadviewError("로드뷰가 후보 도로변 정면 판독 모드인지 확인할 수 없습니다.")
    if not isinstance(metadata.get("pano_id"), str) or not metadata["pano_id"]:
        raise RoadviewError("로드뷰 사진 ID를 확인할 수 없습니다.")
    return {**metadata, "distance_m": round(distance, 2)}


def _restore_tile_cors(route):
    try:
        response = route.fetch()
    except Exception:
        route.continue_()
        return
    headers = dict(response.headers)
    if not any(k.lower() == "access-control-allow-origin" for k in headers):
        headers["access-control-allow-origin"] = "*"
    route.fulfill(response=response, headers=headers)


class KakaoRoadview:
    def __init__(self, key=None):
        self.key = key
        self.on_stage = None   # optional callback(stage text) so the UI can show progress

    def _stage(self, text):
        if self.on_stage:
            self.on_stage(text)

    def __call__(self, candidate):
        key = self.key or api_key("kakao")
        if not key:
            raise RoadviewError("카카오 JavaScript 키가 필요합니다. .env에 KAKAO_MAPS_JS_KEY를 설정하세요.")
        try:
            from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout
        except ImportError:
            raise RoadviewError("playwright를 설치하고 python -m playwright install chromium을 실행하세요.") from None
        started = time.monotonic()
        stage = "브라우저 시작"
        network_idle = True
        try:
            with sync_playwright() as p:
                stage = "Chromium 실행"
                browser = p.chromium.launch(headless=True)
                try:
                    context = browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1)
                    page = context.new_page()
                    page.set_default_timeout(35000)
                    html = viewer_html(key, candidate)
                    failed_images = []
                    page.on("response", lambda response: failed_images.append(response.status)
                            if response.status >= 400 and response.request.resource_type == "image" else None)
                    # Kakao's CDN normally serves roadview tiles with "Access-Control-Allow-Origin: *",
                    # but some edge-cached copies lack the header (P1413, P1494: same 2026-06 series,
                    # other panoramas fine). The SDK draws tiles with WebGL, so the panorama then never
                    # initialises. Restore the header for those tiles inside this isolated browser only.
                    page.route("https://map.kakaocdn.net/map_roadview/**", _restore_tile_cors)
                    url = "http://localhost:8000/__vlm_roadview__"
                    page.route(url, lambda route: route.fulfill(body=html, content_type="text/html"))
                    attempt = 0
                    print(f"로드뷰 진단 {candidate.get('id', '?')}: 시작", flush=True)
                    self._stage("카카오 로드뷰 연결 중")
                    while True:
                        attempt += 1
                        failed_images.clear()
                        stage = "카카오 SDK 페이지 접속"
                        page.goto(url, wait_until="domcontentloaded", timeout=0)
                        stage = "카카오 SDK 초기화·파노라마 탐색·정면 방향 설정"
                        # Do not fail merely because 20 seconds elapsed. If Kakao
                        # stays in loading without an explicit error, reload the
                        # isolated SDK page and retry the same candidate.
                        page.wait_for_function(
                            "window.captureState && (window.captureState.status !== 'loading' || "
                            "Date.now() - window.captureStartedAt >= 20000)",
                            timeout=0,
                        )
                        metadata = page.evaluate("window.captureState")
                        if metadata.get("status") != "loading":
                            break
                        if attempt > SDK_RETRIES:
                            raise RoadviewError(
                                f"카카오 로드뷰가 응답하지 않습니다 ({metadata.get('stage', 'SDK 초기화')} 정체, "
                                f"{SDK_RETRIES}회 재시도). 이 지점은 나중에 다시 시도하거나 사람이 확인하세요.")
                        print(
                            f"로드뷰 진단 {candidate.get('id', '?')}: "
                            f"{metadata.get('stage', 'SDK 초기화')} 정체, 자동 재시도 {attempt}",
                            flush=True,
                        )
                        self._stage(f"카카오 응답 없음 ({metadata.get('stage', 'SDK 초기화')}) · 재시도 {attempt}/{SDK_RETRIES}")
                        page.wait_for_timeout(1000)
                    if metadata.get("status") == "error":
                        raise RoadviewError(metadata.get("error", "로드뷰 연결 실패"))
                    metadata = validate_capture(metadata, candidate)
                    # Kakao can keep background panorama tile requests alive even
                    # after the requested viewpoint is visibly ready. A network-idle
                    # timeout must not discard an otherwise valid capture.
                    try:
                        stage = "로드뷰 이미지 타일 안정화"
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except BrowserTimeout:
                        network_idle = False
                    page.wait_for_timeout(1500)
                    if failed_images:
                        statuses = ", ".join(map(str, sorted(set(failed_images))))
                        raise RoadviewError(
                            f"로드뷰 이미지 일부가 HTTP {statuses}로 실패해 판독을 중단했습니다."
                        )
                    stage = "후보 마커 화면 위치 확인"
                    point = page.evaluate("""() => {
                        const e=document.getElementById('vlm-target-anchor');
                        if(!e) return null;
                        const r=e.getBoundingClientRect();
                        if(r.width===0 || r.height===0 || getComputedStyle(e).visibility==='hidden') return null;
                        return {x:r.x+r.width/2,y:r.y+r.height/2,width:1280,height:720};
                    }""")
                    if not point or not (0 <= point["x"] < 1280 and 0 <= point["y"] < 720):
                        raise RoadviewError("후보 위치가 화면에 보이지 않아 해당 도로변 판독을 중단했습니다.")
                    metadata["target_pixel"] = point
                    metadata["network_idle"] = network_idle
                    stage = "정면 로드뷰 스크린샷"
                    image = page.locator("#roadview").screenshot(type="png", timeout=15000)
                    # Second view from the same panorama: aimed at the candidate on the
                    # ground and zoomed in, so signs/curb details have real resolution.
                    stage = "후보 확대 스크린샷"
                    self._stage("확대 사진 캡처 중")
                    page.evaluate("""(zoom) => { const t=window.__target;
                        window.__rv.setViewpoint({pan:t.pan, tilt:t.tilt, zoom:zoom}); }""", DETAIL_ZOOM)
                    try:
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except BrowserTimeout:
                        pass
                    page.wait_for_timeout(1500)
                    detail_view = page.evaluate("""() => { const v=window.__rv.getViewpoint();
                        return {pan:v.pan, tilt:v.tilt, zoom:v.zoom}; }""")
                    detail = page.locator("#roadview").screenshot(type="png", timeout=15000)
                    if failed_images:
                        detail = None
                finally:
                    browser.close()
        except BrowserTimeout:
            elapsed = time.monotonic() - started
            raise RoadviewError(
                f"로드뷰 '{stage}' 단계가 시간 초과되었습니다 ({elapsed:.1f}초)."
            ) from None
        except RoadviewError:
            raise
        except Exception:
            # Browser errors can contain SDK URLs with keys. Do not expose them.
            raise RoadviewError("로드뷰 브라우저 실행 실패. Chromium 설치와 시스템 라이브러리를 확인하세요.") from None
        from PIL import Image, ImageStat
        with Image.open(io.BytesIO(image)) as screenshot:
            if max(ImageStat.Stat(screenshot.convert("RGB")).stddev) < 5:
                raise RoadviewError("로드뷰 화면이 비어 있습니다. 판독을 중단했습니다.")
        metadata["image_encoding"] = "png"
        if detail:
            # Bytes stay in memory only; vlm._draft strips this key before saving.
            metadata["detail_image"] = detail
            metadata["detail_viewpoint"] = detail_view
        metadata["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        print(
            f"로드뷰 진단 {candidate.get('id', '?')}: "
            f"성공 {metadata['elapsed_ms']}ms, 정면 {metadata['viewpoint']['pan']:.1f}°, "
            f"network_idle={network_idle}",
            flush=True,
        )
        return image, metadata
