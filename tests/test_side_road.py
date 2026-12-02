"""H9 이면도로 규칙 검증: 도로명주소 구분 '길'은 불가, 도로명 없음은 확인 필요, 대로·로는 통과."""

import unittest

from support import judge
from test_rules import SIDEWALK_KNOWN, candidate, clear_map


def judged(road_type, name="테스트로", rules_off=SIDEWALK_KNOWN):
    feature = candidate()
    feature["properties"].update(road_type=road_type, name=name)
    return judge(feature, clear_map(), rules_off=rules_off)["properties"]


def h9(properties):
    return [check for check in properties["checks"] if check["item"] == "H9 이면도로"]


class SideRoadTests(unittest.TestCase):
    def test_gil_road_is_side_road_and_fails(self):
        properties = judged("길", name="테헤란로8길")
        self.assertEqual(properties["verdict"], "불가")
        self.assertIn("H9 이면도로 (테헤란로8길, 도로명 '길')", properties["fail_reasons"])
        self.assertIs(h9(properties)[0]["pass"], False)

    def test_main_roads_pass(self):
        for road_type in ("대로", "로"):
            with self.subTest(road_type=road_type):
                properties = judged(road_type)
                self.assertEqual(properties["verdict"], "가능")
                self.assertIs(h9(properties)[0]["pass"], True)

    def test_unnamed_road_needs_confirmation(self):
        properties = judged("이름 없음", name="")
        self.assertEqual(properties["verdict"], "확인 필요")
        self.assertIn("H9 도로명 없음 → 이면도로인지 확인", properties["check_reasons"])
        self.assertIsNone(h9(properties)[0]["pass"])

    def test_other_road_classes_are_not_judged(self):
        properties = judged("primary")
        self.assertEqual(h9(properties), [])
        self.assertEqual(properties["verdict"], "가능")

    def test_rule_can_be_turned_off(self):
        properties = judged("길", rules_off=(*SIDEWALK_KNOWN, "H9"))
        self.assertEqual(properties["verdict"], "가능")
        self.assertEqual(properties["rules_off"], ["A1", "H9"])


if __name__ == "__main__":
    unittest.main()
