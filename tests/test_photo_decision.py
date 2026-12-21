import unittest

from pudo.photo_decision import judge_photo


def observed(**changes):
    values = {"sidewalk": True, "curb_blocked": False, "curb_line": "white",
              "stop_prohibited_sign": False, "stop_exception": None,
              "door_space": True, "passenger_path": True}
    values.update(changes)
    return {k: {"value": v, "evidence": f"검증용 관측 {k}", "confidence": None} for k,v in values.items()}


class PhotoDecisionTests(unittest.TestCase):
    def test_photo_can_pass_without_claiming_gis_distances_are_verified(self):
        result = judge_photo(observed())
        self.assertEqual(result["verdict"], "가능")
        self.assertNotIn("H1", str(result))
        self.assertIn("대체하지", result["scope"])

    def test_gis_handled_field_is_not_required_again_by_photo(self):
        values = observed(curb_line="yellow_double")
        requested = [name for name in values if name != "curb_line"]
        self.assertEqual(judge_photo(values, required_fields=requested)["verdict"], "가능")

    def test_unknown_driveway_is_optional_but_confirmed_overlap_rejects(self):
        values = observed(curb_line=None)
        values["fixed_obstruction"] = {"value": False, "evidence": "열린 연석", "confidence": None}
        values["vehicle_entrance"] = {"value": None, "evidence": "화면 밖", "confidence": None}
        requested = ["sidewalk", "fixed_obstruction", "vehicle_entrance"]
        self.assertEqual(judge_photo(values, required_fields=requested)["verdict"], "가능")
        values["vehicle_entrance"] = {"value": True, "evidence": "주차장 입구 바로 앞", "confidence": None}
        self.assertEqual(judge_photo(values, required_fields=requested)["verdict"], "불가")

    def test_confirmed_blocker_decides_no_despite_unknown_photo_items(self):
        result = judge_photo(observed(curb_blocked=True, curb_line=None, door_space=None))
        self.assertEqual(result["verdict"], "불가")
        self.assertEqual(result["reasons"][0]["field"], "curb_blocked")
        self.assertTrue(result["unverified"])

    def test_no_facts_is_not_a_proven_illegal_or_usable_site(self):
        values = {k: {"value": None, "evidence": "미확인", "confidence": None} for k in observed()}
        result = judge_photo(values)
        self.assertEqual(result["verdict"], "판단 불가")
        self.assertEqual(result["decision"], "판단 보류")
        self.assertFalse(result["reasons"])
        self.assertIn("보도 유무를 확인하지 못함", result["unverified"][0]["reason"])
        self.assertEqual(result["unverified"][0]["evidence"], "미확인")

    def test_single_unknown_explains_required_condition_in_decision_reason(self):
        values = observed(sidewalk=None)
        result = judge_photo(values)
        self.assertEqual(result["verdict"], "판단 불가")
        self.assertIn("보도가 확인되어야 가능", result["decision_reason"])

    def test_yellow_solid_default_and_conditional_sign_are_distinct(self):
        self.assertEqual(judge_photo(observed(curb_line="yellow_solid"))["verdict"], "불가")
        self.assertEqual(judge_photo(observed(curb_line="yellow_solid", stop_exception=True))["verdict"], "판단 불가")
        self.assertEqual(judge_photo(observed(curb_line="yellow_double", stop_exception=True))["verdict"], "불가")

    def test_applied_results_respect_confidence_gate(self):
        values = observed()
        self.assertEqual(judge_photo(values, min_confidence=0.8)["verdict"], "판단 불가")
        for item in values.values():
            item["confidence"] = 1.0
        self.assertEqual(judge_photo(values, min_confidence=0.8)["verdict"], "가능")
