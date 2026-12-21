import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pudo.roadview import KakaoRoadview, RoadviewError, validate_capture, viewer_html
from pudo.photo_session import PhotoSession, parse_model_output


class AutoRoadviewTests(unittest.TestCase):
    def setUp(self):
        self.candidate = {"id": "P1131", "coordinates": [127.0283364, 37.498405], "heading": 69}
        self.metadata = {"status": "ready", "camera": [127.02830, 37.498405], "pano_id": "123",
                         "viewpoint": {"pan": 69, "tilt": 12, "zoom": 0}, "query_heading": 69,
                         "view_mode": "curb-front-v2"}

    def test_sdk_page_uses_candidate_coordinates_and_encodes_key(self):
        html = viewer_html('key&"<>', self.candidate)
        self.assertIn('127.0283364', html)
        self.assertIn('getNearestPanoId(position,30', html)
        self.assertIn('viewpointFromCoords(position,0)', html)
        self.assertIn('new kakao.maps.Viewpoint', html)
        self.assertIn('pan:frontPan,tilt:frontTilt,zoom:frontZoom', html)
        self.assertIn("'viewpoint_changed'", html)
        self.assertIn('key%26%22%3C%3E', html)
        self.assertNotIn('key&"<>', html)
        with self.assertRaises(RoadviewError):
            viewer_html('key', {**self.candidate, "coordinates": [float('nan'), 37]})

    def test_sdk_initialization_has_no_elapsed_time_failure(self):
        source = Path('pudo/roadview.py').read_text(encoding='utf-8')
        self.assertIn("Date.now() - window.captureStartedAt >= 20000", source)
        self.assertIn("자동 재시도", source)
        self.assertNotIn('20초 안에 초기화되지 않았습니다', source)
        self.assertIn("if attempt > SDK_RETRIES:", source)   # but never retry forever (P1494 stalled indefinitely)

    def test_marker_on_ground_ui_hidden_and_pan_clamped(self):
        html = viewer_html('key', self.candidate)
        self.assertIn('Math.atan2(1.8,groundDist)', html)
        self.assertIn('Math.max(-35,Math.min(35,offset))', html)
        self.assertIn('[id^="_ar_"]', html)
        self.assertNotIn('new kakao.maps.Marker(', html)
        self.assertNotIn('__', html.replace('window.__rv', '').replace('window.__target', ''))
        self.assertTrue(validate_capture({**self.metadata, "viewpoint": {"pan": 69 + 30, "tilt": 12, "zoom": 0}},
                                         self.candidate))
        # panorama far along the curb (bearing 100 deg off): turn 70 deg so the marker sits 30 deg off centre
        far = {**self.metadata, "viewpoint": {"pan": (69 + 70) % 360, "tilt": 12, "zoom": 0},
               "front_offset": 70, "bearing_offset": 100, "ground_tilt": 20}
        self.assertTrue(validate_capture(far, self.candidate))
        with self.assertRaises(RoadviewError):   # view does not match the recorded turn
            validate_capture({**far, "viewpoint": {"pan": 69, "tilt": 12, "zoom": 0}}, self.candidate)
        near = {**self.metadata, "viewpoint": {"pan": 69, "tilt": 30, "zoom": 0},
                "front_offset": 0, "bearing_offset": 0, "ground_tilt": 55}
        self.assertTrue(validate_capture(near, self.candidate))   # camera almost above the candidate
        self.assertIn('frontOffset=offset-Math.sign(offset)*30', viewer_html('key', self.candidate))
        behind = {**self.metadata, "viewpoint": {"pan": (69 + 132) % 360, "tilt": 11, "zoom": 0},
                  "front_offset": 132, "bearing_offset": 162, "ground_tilt": 19}
        with self.assertRaises(RoadviewError):   # panorama on the far side of the curb (P0526)
            validate_capture(behind, self.candidate)
        # camera almost above the candidate (P1413, 1.4 m): the bearing is noise, keep the capture
        lon, lat = self.candidate["coordinates"]
        above = {**behind, "camera": [lon + 0.00001, lat + 0.000009]}
        self.assertLess(validate_capture(above, self.candidate)["distance_m"], 3)

    def test_detail_image_is_saved_as_file_not_in_json(self):
        import io
        from PIL import Image
        buf = io.BytesIO(); Image.new("RGB", (40, 20), "red").save(buf, format="PNG")
        meta = {**self.metadata, "detail_image": buf.getvalue()}
        raw = json.dumps({"sidewalk": {"value": True, "evidence": "보도"},
                          "curb_blocked": {"value": None, "evidence": "가려짐"},
                          "curb_line": {"value": "yellow_solid", "evidence": "황색선"}})
        def runner(image, target):
            return parse_model_output(raw), raw
        with tempfile.TemporaryDirectory() as directory:
            session = PhotoSession([self.candidate], directory, runner=runner, roadview=lambda c: (b'fake-image', dict(meta)))
            result = session.analyze_roadview({"candidate_id": "P1131"})
            self.assertIn('detail_preview_base64', result)
            self.assertNotIn('detail_image', result['capture'])
            draft_path = next(Path(directory).glob('draft-*.json'))
            draft = json.loads(draft_path.read_text())
            self.assertNotIn('detail_image', draft['capture'])
            self.assertIn('detail_image_sha256', draft['capture'])
            token = draft_path.stem.removeprefix('draft-')
            self.assertEqual((Path(directory) / f'draft-{token}_detail.png').read_bytes(), buf.getvalue())
            # a past judgment is shown again from disk, with both photos, without capturing again
            session.roadview = lambda c: self.fail('saved result must not call Kakao')
            saved = session.latest("P1131")
            self.assertEqual(saved['draft_id'], token)
            self.assertEqual(saved['preview_base64'], result['preview_base64'])
            self.assertEqual(saved['detail_preview_base64'], result['detail_preview_base64'])
            self.assertEqual(saved['photo_decision'], result['photo_decision'])
            self.assertIsNone(session.latest("P9999"))
        from pudo.vlm_inference import target_crop
        self.assertEqual(target_crop(Image.new("RGB", (1280, 720)), meta).size, (40, 20))

    def test_missing_key_is_explained_without_starting_browser(self):
        with patch('pudo.roadview.api_key', return_value=None), self.assertRaisesRegex(RoadviewError, 'KAKAO_MAPS_JS_KEY'):
            KakaoRoadview()(self.candidate)

    def test_wrong_or_missing_camera_and_viewpoint_rejected(self):
        self.assertLess(validate_capture(self.metadata, self.candidate)['distance_m'], 10)
        for extra in ({"status": "error"}, {"camera": [128, 38]}, {"camera": self.candidate['coordinates']},
                      {"camera": [True, 37]}, {"viewpoint": {}}, {"pano_id": ""},
                      {"viewpoint": {"pan": 69 + 40, "tilt": 12, "zoom": 0}},
                      {"viewpoint": {"pan": 69, "tilt": 0, "zoom": 0}}, {"view_mode": "curb-front"}):
            with self.subTest(extra=extra), self.assertRaises(RoadviewError):
                validate_capture({**self.metadata, **extra}, self.candidate)

    def test_auto_analysis_binds_server_candidate_and_saves_photo_beside_draft(self):
        raw = json.dumps({"sidewalk": {"value": True, "evidence": "보도"},
                          "curb_blocked": {"value": None, "evidence": "가려짐"},
                          "curb_line": {"value": "yellow_solid", "evidence": "황색선"}})
        captured, stages = [], []
        def capture(candidate):
            captured.append(candidate)
            stages.append(session.current_status()['stage'])   # the UI can poll what is running
            return b'fake-image', self.metadata
        def runner(image, target):
            self.assertEqual(image, b'fake-image')
            self.assertIn('빨간 원', target)
            return parse_model_output(raw), raw
        with tempfile.TemporaryDirectory() as directory:
            session = PhotoSession([self.candidate], directory, runner=runner, roadview=capture)
            result = session.analyze_roadview({"candidate_id": "P1131", "coordinates": [0, 0]})
            self.assertEqual(captured, [self.candidate])
            self.assertEqual(result['assessment']['image_id'], '123')
            self.assertEqual(result['assessment']['heading'], 69)
            self.assertEqual(result['capture']['viewpoint']['pan'], 69)
            self.assertIn('preview_base64', result)
            self.assertFalse(session.result_path.exists())
            self.assertEqual(sorted(p.suffix for p in Path(directory).iterdir()), ['.json', '.png'])
            draft = json.loads(next(Path(directory).glob('draft-*.json')).read_text())
            self.assertNotIn('preview_base64', draft)
            self.assertIn('capture', draft)
            self.assertIn('created_at', draft)
            self.assertEqual(stages, ['카카오 로드뷰 캡처 중'])
            self.assertIsNone(session.current_status())
            self.assertFalse(session.lock.locked())

    def test_capture_failure_prevents_model_call_and_releases_lock(self):
        def capture(candidate):
            raise RoadviewError('로드뷰 없음')
        def runner(*args):
            self.fail('Model must not run without a scene')
        with tempfile.TemporaryDirectory() as directory:
            session = PhotoSession([self.candidate], directory, runner=runner, roadview=capture)
            with self.assertRaises(RoadviewError):
                session.analyze_roadview({"candidate_id": "P1131"})
            self.assertFalse(session.lock.locked())
