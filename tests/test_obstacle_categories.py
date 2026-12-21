import json
import unittest

from pudo.photo_decision import judge_photo
from pudo.vlm_policy import object_inventory, parse_photo_response
from test_vlm_policy import response
from test_vision import fixture, judge, photo_row


def object_row(name, category, effect="blocks_access", affects=True):
    return {"name": name, "category": category, "location": "후보 앞 도로변",
            "affects_candidate": affects, "effect": effect}


def parsed(payload, scene="도로 가장자리에 보도가 있고 흰색 선이 있습니다."):
    return parse_photo_response(json.dumps(payload), require_extended=True, scene=scene)[0]


class ObstacleCategoryTests(unittest.TestCase):
    def test_parked_truck_is_temporary_even_if_model_calls_it_fixed(self):
        payload = response()
        payload["curb_line"]["value"] = "white"
        payload["fixed_obstruction"].update(value=True, evidence="후보 앞 트럭이 경로를 막습니다.")
        payload["objects"] = [object_row("주차 트럭", "fixed")]
        obs = parsed(payload, "후보 앞에 흰색 트럭이 있고 도로 가장자리에 흰색 선이 있습니다.")
        self.assertIsNone(obs["fixed_obstruction"]["value"])
        self.assertTrue(obs["temporary_occupancy"]["value"])
        result = judge_photo(obs)
        self.assertNotEqual(result["verdict"], "불가")
        self.assertFalse(result["reasons"])
        self.assertTrue(result["scene_conditions"])

    def test_unsupported_fence_does_not_become_a_permanent_failure(self):
        payload = response()
        payload["curb_line"]["value"] = "white"
        payload["fixed_obstruction"].update(value=True, evidence="후보 앞 철제 펜스가 경로를 막습니다.")
        payload["door_space"].update(value=False, evidence="펜스가 문을 여는 공간을 막습니다.")
        payload["objects"] = [object_row("철제 펜스", "fixed")]
        obs = parsed(payload, "흰색 트럭이 도로변에 정차해 있습니다.")
        self.assertIsNone(obs["fixed_obstruction"]["value"])
        self.assertIsNone(obs["door_space"]["value"])
        self.assertNotEqual(judge_photo(obs)["verdict"], "불가")

    def test_confirmed_fixed_fence_still_rejects_site(self):
        payload = response()
        payload["fixed_obstruction"].update(value=True, evidence="후보 앞 설치된 철제 울타리가 이동 경로를 막습니다.")
        payload["objects"] = [object_row("철제 울타리", "fixed")]
        obs = parsed(payload, "후보 도로변에 철제 울타리가 이어집니다.")
        result = judge_photo(obs)
        self.assertEqual(result["verdict"], "불가")
        self.assertTrue(any(r["field"] == "fixed_obstruction" for r in result["reasons"]))

    def test_construction_fence_is_a_scene_condition_not_a_permanent_barrier(self):
        payload = response()
        payload["curb_line"]["value"] = "white"
        payload["fixed_obstruction"].update(value=True, evidence="공사용 이동식 펜스가 놓여 있습니다.")
        payload["objects"] = [object_row("공사용 펜스", "fixed")]
        obs = parsed(payload, "후보 앞에 공사용 펜스가 놓여 있습니다.")
        self.assertIsNone(obs["fixed_obstruction"]["value"])
        self.assertTrue(obs["temporary_facility"]["value"])
        self.assertNotEqual(judge_photo(obs)["verdict"], "불가")

    def test_temporary_occupancy_alone_does_not_disqualify_visible_clear_structure(self):
        payload = response()
        payload["curb_line"]["value"] = "white"
        payload["objects"] = [object_row("주차 차량", "temporary_occupancy", "none")]
        obs = parsed(payload)
        result = judge_photo(obs)
        self.assertEqual(result["verdict"], "가능")
        self.assertTrue(result["scene_conditions"])

    def test_removed_vehicle_does_not_reveal_structure_by_assumption(self):
        payload = response()
        payload["curb_line"]["value"] = "white"
        payload["temporary_occupancy"]["value"] = True
        payload["door_space"].update(value=False, evidence="트럭 때문에 내릴 공간이 막혀 있습니다.")
        payload["passenger_path"].update(value=False, evidence="차량이 이동할 경로를 막습니다.")
        obs = parsed(payload)
        self.assertIsNone(obs["door_space"]["value"])
        self.assertIsNone(obs["passenger_path"]["value"])
        result = judge_photo(obs)
        self.assertEqual(result["verdict"], "판단 불가")
        self.assertEqual(result["decision"], "판단 보류")
        self.assertFalse(result["reasons"])

    def test_driveway_overlap_and_nearby_driveway_are_distinct(self):
        payload = response()
        payload["curb_line"]["value"] = "white"
        payload["vehicle_entrance"].update(value=True, evidence="후보가 차량용 주차장 출입구 앞 진입 동선과 겹칩니다.")
        payload["objects"] = [object_row("차량 출입구", "vehicle_entrance", "entrance_overlap")]
        obs = parsed(payload, "후보 위치가 주차장 차량 출입구 앞에 있습니다.")
        self.assertEqual(object_inventory(payload)[0]["category"], "vehicle_entrance")
        self.assertTrue(obs["vehicle_entrance"]["value"])
        self.assertTrue(any(r["field"] == "vehicle_entrance" for r in judge_photo(obs)["reasons"]))
        payload["objects"][0]["affects_candidate"] = False
        obs = parsed(payload, "후보 근처에 주차장 출입구가 있습니다.")
        self.assertIsNone(obs["vehicle_entrance"]["value"])
        self.assertFalse(judge_photo(obs)["reasons"])

    def test_temporary_scene_state_does_not_add_a_gis_failure_or_pending_reason(self):
        feature, data = fixture(photo_row(curb_line="white", fixed_obstruction=False, vehicle_entrance=False,
                                         temporary_occupancy=True, temporary_facility=True, door_space=True, passenger_path=True))
        result = judge(feature, data)["properties"]
        self.assertEqual(result["verdict"], "가능")
        self.assertFalse(any(r.startswith(("V5", "V6")) for r in result["check_reasons"] + result["fail_reasons"]))
        self.assertEqual(len(result["vision"]["photo_decision"]["scene_conditions"]), 2)

    def test_driveway_conflict_is_an_operational_failure(self):
        feature, data = fixture(photo_row(fixed_obstruction=False, vehicle_entrance=True,
                                         temporary_occupancy=False, temporary_facility=False, door_space=True, passenger_path=True))
        result = judge(feature, data)["properties"]
        self.assertEqual(result["verdict"], "불가")
        self.assertTrue(any(r.startswith("A5") for r in result["fail_reasons"]))
