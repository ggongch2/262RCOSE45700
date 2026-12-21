import copy
import json
import unittest

from pudo.vlm_policy import (PHOTO_FIELDS, VLMError, decode_response, parse_photo_response,
                             scene_access_observations)
from pudo.vlm_inference import target_crop


def response():
    values = {"sidewalk": True, "curb_blocked": False, "curb_line": "yellow_solid",
              "stop_prohibited_sign": False, "stop_exception": False,
              "door_space": True, "passenger_path": True, "fixed_obstruction": False,
              "temporary_occupancy": False, "temporary_facility": False, "vehicle_entrance": False}
    payload = {k: {"value": v, "visibility": "clear", "scope": "candidate",
                   "evidence": "화면 중앙의 열린 통로가 보도와 직접 연결됩니다."} for k, v in values.items()}
    payload["door_space"]["evidence"] = "후보 도로변에 차량 문을 열고 승객이 대기할 빈 공간이 보입니다."
    return payload


class EvidenceTests(unittest.TestCase):
    def test_evidenced_scene_access_lines_recover_after_format_retry(self):
        scene = ("보도: 있음 - 후보 마커와 차도 사이에 연속된 보도 포장이 선명합니다.\n"
                 "고정 접근 차단: 없음 - 난간이나 벽 없이 연석을 통해 보도로 연결됩니다.")
        recovered = scene_access_observations(scene)
        self.assertTrue(recovered["sidewalk"]["value"])
        self.assertFalse(recovered["fixed_obstruction"]["value"])
        payload = {name: None for name in (
            "sidewalk", "curb_blocked", "fixed_obstruction",
            "temporary_occupancy", "temporary_facility")}
        payload["objects"] = []
        obs, notes = parse_photo_response(
            json.dumps(payload), require_extended=True, scene=scene,
            requested_fields=list(payload)[:-1], allow_scalar_fallback=True)
        self.assertTrue(obs["sidewalk"]["value"])
        self.assertFalse(obs["fixed_obstruction"]["value"])
        self.assertFalse(obs["curb_blocked"]["value"])
        self.assertTrue(any("장면 관찰에서 복구" in note for note in notes))

    def test_second_attempt_can_downgrade_unsupported_scalars_and_object_aliases(self):
        payload = {
            "sidewalk": "null", "curb_blocked": None, "fixed_obstruction": False,
            "temporary_occupancy": None, "temporary_facility": None,
            "objects": [
                {"name": "building", "category": "fixed_facility", "location": "candidate",
                 "affects_candidate": "false", "effect": "none"},
                {"name": "white_truck", "category": "vehicle", "location": "road",
                 "affects_candidate": "null", "effect": "none"},
                {"name": "subway_entryway", "category": "vehicle_entrance", "location": "candidate",
                 "affects_candidate": "true", "effect": "entrance_overlap"},
            ],
            "scene_observation": ["중복 장면 설명"],
        }
        with self.assertRaises(VLMError):
            parse_photo_response(json.dumps(payload), require_extended=True)
        obs, notes = parse_photo_response(
            json.dumps(payload), require_extended=True,
            requested_fields=["sidewalk", "curb_blocked", "fixed_obstruction",
                              "temporary_occupancy", "temporary_facility"],
            allow_scalar_fallback=True,
        )
        self.assertTrue(all(obs[name]["value"] is None for name in (
            "sidewalk", "curb_blocked", "fixed_obstruction", "temporary_occupancy", "temporary_facility")))
        self.assertTrue(any("근거 객체 없이" in note for note in notes))

    def test_only_identical_repeated_json_is_collapsed(self):
        payload = response()
        raw = json.dumps(payload)
        self.assertEqual(decode_response(raw + "\n\n" + raw), payload)
        other = copy.deepcopy(payload)
        other["sidewalk"]["value"] = False
        with self.assertRaisesRegex(VLMError, "서로 다른 JSON"):
            decode_response(raw + "\n" + json.dumps(other))

    def test_only_unambiguous_quoted_value_scalars_are_corrected(self):
        payload = response()
        for name, item in payload.items():
            item["value"] = "null" if item["value"] is None else str(item["value"]).lower()
        payload["curb_line"]["value"] = "yellow_solid"
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertTrue(obs["sidewalk"]["value"])
        self.assertFalse(obs["fixed_obstruction"]["value"])
        self.assertEqual(obs["curb_line"]["value"], "yellow_solid")
        self.assertTrue(any("타입 보정" in note for note in notes))
        payload["sidewalk"]["value"] = "yes"
        with self.assertRaisesRegex(VLMError, "값 또는 근거"):
            parse_photo_response(json.dumps(payload), require_extended=True)

    def test_blank_or_invisible_is_unknown_not_absence(self):
        payload = response()
        payload["curb_line"].update(value="none", evidence="도로 가장자리 규제선이 명확히 보이지 않습니다.")
        payload["curb_blocked"].update(value=False, evidence="차단물을 확인하기 어렵습니다.")
        payload["fixed_obstruction"].update(value=False, evidence="고정 차단물을 확인하기 어렵습니다.")
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertIsNone(obs["curb_line"]["value"])
        self.assertIsNone(obs["curb_blocked"]["value"])
        self.assertGreaterEqual(len(notes), 2)

    def test_visible_other_roadside_cannot_be_assigned_to_candidate(self):
        payload = response()
        payload["curb_line"]["scope"] = "other"
        payload["passenger_path"]["visibility"] = "occluded"
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertIsNone(obs["curb_line"]["value"])
        self.assertIsNone(obs["passenger_path"]["value"])

    def test_missing_supplementary_items_are_not_silent_passes(self):
        payload = response()
        for key in ("stop_prohibited_sign", "stop_exception", "door_space", "passenger_path"):
            del payload[key]
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertEqual(set(obs), set(PHOTO_FIELDS))
        self.assertIsNone(obs["door_space"]["value"])
        self.assertEqual(len(notes), 4)

    def test_scene_and_line_absence_disagreement_abstains(self):
        payload = response()
        payload["curb_line"].update(value="none", evidence="후보 도로변에 선이 없습니다.")
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True,
                                          scene="사진 하단 도로변에 노란색 실선이 이어집니다.")
        self.assertIsNone(obs["curb_line"]["value"])
        self.assertTrue(notes)

    def test_no_fixed_obstruction_does_not_establish_a_visible_passenger_path(self):
        payload = response()
        payload["curb_blocked"].update(value=False, evidence="보도와 도로 사이에 차단물이 없습니다.")
        payload["passenger_path"].update(value=None, evidence="연결 경로는 차량에 가려 확인 불가입니다.")
        obs, _ = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertFalse(obs["curb_blocked"]["value"])
        self.assertIsNone(obs["passenger_path"]["value"])

    def test_sidewalk_continuity_alone_is_not_a_candidate_access_path(self):
        payload = response()
        payload["passenger_path"].update(
            value=True, evidence="Sidewalk appears to be a continuous path for pedestrians.")
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertIsNone(obs["passenger_path"]["value"])
        self.assertTrue(any("승객 경로" in note for note in notes))

    def test_scene_and_objects_reconcile_temporary_conditions(self):
        payload = response()
        payload["objects"] = [{"name": "white truck", "category": "temporary_occupancy",
                               "location": "candidate curb", "affects_candidate": "true",
                               "effect": "blocks_access"}]
        scene = "A white truck is parked at the curb and a temporary traffic cone is visible."
        obs, notes = parse_photo_response(json.dumps(payload), require_extended=True, scene=scene)
        self.assertTrue(obs["temporary_occupancy"]["value"])
        self.assertIsNone(obs["temporary_facility"]["value"])
        self.assertTrue(any("임시 시설" in note for note in notes))

    def test_model_visibility_metadata_is_not_optional_for_auto_inference(self):
        payload = response()
        del payload["sidewalk"]["scope"]
        obs, _ = parse_photo_response(json.dumps(payload), require_extended=True)
        self.assertIsNone(obs["sidewalk"]["value"])

    def test_target_crop_uses_projected_candidate_not_fixed_foreground(self):
        from PIL import Image
        image = Image.new("RGB", (1000, 600))
        self.assertIsNone(target_crop(image, {}))
        crop = target_crop(image, {"target_pixel": {"x": 400, "y": 200, "width": 1000, "height": 600}})
        self.assertEqual(crop.size, (650, 420))
        self.assertIsNone(target_crop(image, {"target_pixel": {"x": -10, "y": 0, "width": 1000, "height": 600}}))
