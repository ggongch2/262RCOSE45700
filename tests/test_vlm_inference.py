import io
import json
import sys
import types
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from pudo.vlm_inference import analyze_scene
from pudo.vlm_policy import VLMError


class InferenceWorkflowTests(unittest.TestCase):
    def test_access_workflow_uses_one_short_generation_without_json(self):
        report = ("보도=있음 | 근거=후보 뒤에 포장된 보도\n"
                  "원뒤=보도바닥 | 근거=연석 너머 보도 바닥")
        fields = ["sidewalk", "curb_blocked", "fixed_obstruction", "passenger_path", "vehicle_entrance"]
        with patch.dict(sys.modules, {"torch": self.fake_torch}), patch(
                "pudo.vlm_inference.generate", side_effect=[report, "난간=없음 | 근거=보도 바닥"]) as generate:
            observations, raw = analyze_scene(
                self.runner, self.image_bytes, "후보", requested_fields=fields)
        self.assertEqual(generate.call_count, 2)   # passable → second look for barriers
        self.assertTrue(observations["sidewalk"]["value"])
        self.assertFalse(observations["fixed_obstruction"]["value"])
        self.assertTrue(observations["passenger_path"]["value"])
        self.assertEqual(json.loads(raw)["report_type"], "vlm-observations.v8")
        self.assertIn("추가 안내: 후보", generate.call_args_list[0].args[2])   # uploads keep the user's note

    def setUp(self):
        image = Image.new("RGB", (1280, 720), "gray")
        stream = io.BytesIO()
        image.save(stream, format="PNG")
        self.image_bytes = stream.getvalue()
        self.runner = Mock()
        self.fake_torch = types.SimpleNamespace(float16="float16")

    def test_fields_are_required(self):
        with patch.dict(sys.modules, {"torch": self.fake_torch}), self.assertRaisesRegex(VLMError, "항목"):
            analyze_scene(self.runner, self.image_bytes, "후보")
        self.runner._load.assert_not_called()

    def test_bad_image_never_loads_gpu_model(self):
        with patch.dict(sys.modules, {"torch": self.fake_torch}), self.assertRaises(VLMError):
            analyze_scene(self.runner, b"not an image", "후보", requested_fields=["sidewalk"])
        self.runner._load.assert_not_called()
