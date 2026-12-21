import base64
import json
import tempfile
import unittest
from pathlib import Path

from pudo.vision import PhotoContractError, load_assessments
from pudo.photo_session import PhotoSession, VLMError, parse_model_output


def response():
    return {"sidewalk": {"value": True, "evidence": "보도 있음"},
            "curb_blocked": {"value": None, "evidence": "가려짐"},
            "curb_line": {"value": "yellow_solid", "evidence": "황색 실선"}}


class PhotoSessionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.candidates = [{"id": "P1131", "coordinates": [127.0283364, 37.498405], "heading": 69}]
        def runner(image, target):
            self.assertEqual(image, b"fake-image")
            return parse_model_output(json.dumps(response())), json.dumps(response())
        self.session = PhotoSession(self.candidates, Path(self.temp.name), runner=runner)
        self.payload = {"candidate_id": "P1131", "heading": 69, "target": "사진 중앙 도로변",
                        "image_source": "kakao", "image_base64": base64.b64encode(b"fake-image").decode()}

    def test_draft_not_applied_until_review_then_persisted_and_reloaded(self):
        draft = self.session.analyze(self.payload)
        row = draft["assessment"]
        self.assertEqual(row["coordinates"], self.candidates[0]["coordinates"])
        self.assertTrue(all(o["confidence"] is None for o in row["observations"].values()))
        self.assertFalse(self.session.result_path.exists())
        with self.assertRaises(VLMError):
            self.session.apply({"draft_id": draft["draft_id"], "confirmed": False})
        edited = response()
        edited["sidewalk"]["value"] = False
        photos = self.session.apply({"draft_id": draft["draft_id"], "confirmed": True, "observations": edited})
        self.assertFalse(photos["P1131"].observations["sidewalk"].value)
        self.assertIsNone(photos["P1131"].observations["curb_blocked"].confidence)
        self.assertIn("not probability", photos["P1131"].model)
        reloaded = PhotoSession(self.candidates, Path(self.temp.name))
        self.assertEqual(load_assessments(reloaded.result_path), photos)

    def test_unknown_candidate_bad_heading_source_and_image_are_rejected(self):
        for overrides in ({"candidate_id": "P0000"}, {"heading": 90}, {"heading": True},
                          {"heading": float("nan")}, {"image_source": "other"},
                          {"image_base64": "not-base64"}, {"target": ""}):
            with self.subTest(overrides=overrides), self.assertRaises(VLMError):
                self.session.analyze({**self.payload, **overrides})

    def test_concurrent_model_request_rejected_and_failed_runner_releases_lock(self):
        self.session.lock.acquire()
        try:
            with self.assertRaises(VLMError):
                self.session.analyze(self.payload)
        finally:
            self.session.lock.release()
        def broken(*args):
            raise RuntimeError("GPU failure")
        self.session.runner = broken
        with self.assertRaises(RuntimeError):
            self.session.analyze(self.payload)
        self.assertFalse(self.session.lock.locked())

    def test_apply_cannot_replace_candidate_and_invalid_edit_cannot_overwrite_results(self):
        draft = self.session.analyze(self.payload)
        payload = {"draft_id": draft["draft_id"], "confirmed": True, "observations": response(), "candidate_id": "P0000"}
        self.assertEqual(set(self.session.apply(payload)), {"P1131"})
        before = self.session.result_path.read_text()
        payload["observations"]["curb_line"]["value"] = "probably yellow"
        with self.assertRaises(PhotoContractError):
            self.session.apply(payload)
        self.assertEqual(self.session.result_path.read_text(), before)
        with self.assertRaises(VLMError):
            self.session.apply({**payload, "draft_id": "../../etc/passwd"})

    def test_model_output_is_strict_and_never_supplies_confidence(self):
        parsed = parse_model_output("```json\n" + json.dumps(response()) + "\n```")
        self.assertIsNone(parsed["sidewalk"]["confidence"])
        for text in ("not json", "{}", json.dumps({**response(), "verdict": "가능"})):
            with self.assertRaises(VLMError):
                parse_model_output(text)
