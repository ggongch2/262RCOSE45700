"""순서형 정차 판독: 보도 → 고정 장애물 → 주차장 입구 → 차선."""
import io
import json
import unittest

import vlm_support as support  # noqa: F401
from vlm_support import FakeRunner, barrier, capture, png_bytes, stop_check, stop_check_json

from pudo.vlm.stop_check import decide_stop, parse_stop_check, stop_question
from pudo.vlm.vlm_inference import run_stop_check
from pudo.vlm.vlm_policy import AssessmentError


def judge(**overrides):
    return decide_stop(parse_stop_check(stop_check_json(**overrides)))


class DecideOrderTest(unittest.TestCase):
    def test_all_clear_is_possible(self):
        result = judge()
        self.assertEqual(result["verdict"], "가능")
        self.assertEqual([c["status"] for c in result["conditions"]], ["pass"] * 4)

    def test_no_sidewalk_is_impossible(self):
        result = judge(sidewalk={"value": "absent", "evidence": "차도 옆이 바로 벽"})
        self.assertEqual(result["verdict"], "불가")
        self.assertEqual(result["reason"], "불가: 후보 앞에 사람이 설 수 있는 보도가 없음")

    def test_sidewalk_hidden_is_undecidable_not_absent(self):
        result = judge(sidewalk={"value": "not_visible", "evidence": "트럭이 가림"})
        self.assertEqual(result["verdict"], "판단 불가")
        self.assertIn("보도 없음과 다름", result["reason"])

    def test_blocking_barrier_without_opening_is_impossible(self):
        for key, name in (("hedge_strip", "화단(관목 띠)"), ("railing_fence", "펜스"), ("wall", "벽"),
                          ("guardrail", "가드레일")):
            result = judge(barrier=barrier(True, key, opening=False))
            self.assertEqual(result["verdict"], "불가", key)
            self.assertIn(name, result["reason"])
            self.assertIn("개구부가 없음", result["reason"])

    def test_p0943_hedge_at_curb_is_impossible(self):
        """P0943: 펜스는 없어도 관목 띠가 연석에 붙어 이어지면 불가."""
        result = judge(barrier=barrier(True, "hedge_strip", opening=False))
        self.assertEqual(result["verdict"], "불가")
        self.assertIn("화단(관목 띠)", result["reason"])
        self.assertIn("관목·화단", stop_question())

    def test_p0453_only_curb_edge_is_asked(self):
        """P0453: 보도 뒤 건물 쪽 화단·벽은 묻지 않음 → 연석 위가 비어 있으면 false → 가능."""
        q = stop_question()
        self.assertIn("연석을 넘자마자", q)
        self.assertIn("보도 바닥을 지나 그 뒤(건물 쪽)에 있는 화단·벽·난간·계단은 정차와 상관없으니 보지 마세요", q)
        self.assertNotIn("behind_sidewalk", q)
        result = judge(barrier=barrier(False))
        self.assertEqual(result["verdict"], "가능")

    def test_barrier_with_opening_passes(self):
        result = judge(barrier=barrier(True, "railing_fence", opening=True))
        self.assertEqual(result["verdict"], "가능")
        self.assertTrue(any("개구부" in n["note"] for n in result["notes"]))

    def test_barrier_opening_unknown_is_undecidable(self):
        result = judge(barrier=barrier(True, "railing_fence", opening=None))
        self.assertEqual(result["verdict"], "판단 불가")
        self.assertIn("개구부가 있는지", result["reason"])

    def test_hidden_barrier_is_undecidable(self):
        result = judge(barrier=barrier(None))
        self.assertEqual(result["verdict"], "판단 불가")
        self.assertIn("가려져", result["reason"])

    def test_blocking_without_type_is_generic(self):
        result = judge(barrier=barrier(True, "none", opening=False))
        self.assertEqual(result["verdict"], "불가")
        self.assertIn("고정 시설", result["reason"])

    def test_opening_definition_excludes_gaps_between_trees(self):
        """P0943: 관목 띠 위 가로수 줄기 사이를 개구부로 봤음 → 개구부 정의를 '시설이 끊기고 보도가 연석까지 이어진 길'로."""
        q = stop_question()
        self.assertIn("가로수 줄기 사이", q)
        self.assertIn("보도 포장면이 연석까지 이어져", q)
        block = barrier(True, "hedge_strip")
        block["opening"] = {"value": False, "evidence": "관목 띠가 화면 가운데를 지나 끊김 없이 이어짐"}
        result = judge(barrier=block)
        self.assertEqual(result["verdict"], "불가")
        self.assertIn("끊김 없이", result["fail_reasons"][0]["evidence"])

    def test_spaced_trees_not_listed_as_barrier(self):
        q = stop_question()
        self.assertIn("띄엄띄엄 선 가로수", q)

    def test_parking_entrance_is_impossible(self):
        result = judge(parking_entrance={"value": True, "evidence": "주차장 입구 차단기"})
        self.assertEqual(result["verdict"], "불가")
        self.assertEqual(result["reason"], "불가: 후보 앞이 주차장·건물 차량 출입구임")
        unseen = judge(parking_entrance={"value": None, "evidence": "단서 안 보임"})
        self.assertEqual(unseen["verdict"], "가능", "출입구 단서가 안 보이면 '아님'")
        self.assertIn("위 단서가 보이지 않으면 false", stop_question())

    def test_lines(self):
        for line, verdict in (("yellow_solid", "불가"), ("yellow_double", "불가"), ("yellow_dashed", "가능"),
                              ("none", "가능"), ("white", "가능")):
            self.assertEqual(judge(curb_line={"value": line, "evidence": "선"})["verdict"], verdict, line)
        self.assertEqual(judge(curb_line={"value": None, "evidence": "가림"})["verdict"], "판단 불가")
        hidden = decide_stop(parse_stop_check(stop_check_json(curb_line={"value": None, "evidence": "가림"})),
                             curb_line_required=False)
        self.assertEqual(hidden["verdict"], "가능")

    def test_reason_follows_order(self):
        """불가 사유가 여러 개면 앞 순서(보도 → 장애물 → 입구 → 차선)가 먼저."""
        result = judge(barrier=barrier(True, "wall", opening=False),
                       parking_entrance={"value": True, "evidence": "입구"},
                       curb_line={"value": "yellow_solid", "evidence": "실선"})
        self.assertIn("벽", result["reason"])
        self.assertEqual([f["field"] for f in result["fail_reasons"]], ["barrier", "parking_entrance", "curb_line"])

    def test_impossible_beats_undecidable(self):
        result = judge(sidewalk={"value": "not_visible", "evidence": "가림"},
                       curb_line={"value": "yellow_solid", "evidence": "실선"})
        self.assertEqual(result["verdict"], "불가")


class ParseTest(unittest.TestCase):
    def test_p0740_scene_first_and_no_cue_parroting(self):
        """P0740: 생각을 끄자 근거에 단서 목록을 받아 적고 차단기를 놓침 → 맨 앞에 scene(보이는 물체 나열)."""
        q = stop_question()
        self.assertLess(q.index("0. scene"), q.index("1. sidewalk"))
        self.assertIn("그대로 되풀이하지 마세요", q)
        self.assertTrue(q.index('{"scene"') < q.index('"sidewalk": {"evidence"'))
        check = parse_stop_check(stop_check_json(scene={"objects": "아스팔트 진입로, 주차 차단기, 정산 부스"},
                                                 parking_entrance={"value": True, "evidence": "주차 차단기와 정산 부스"}))
        self.assertEqual(check["scene"]["objects"], "아스팔트 진입로, 주차 차단기, 정산 부스")
        self.assertEqual(decide_stop(check)["verdict"], "불가")
        data = json.loads(stop_check_json()); del data["scene"]
        self.assertEqual(parse_stop_check(json.dumps(data, ensure_ascii=False))["scene"], {"objects": ""}, "scene이 없어도 판정은 진행")

    def test_p0821_movable_barricade_is_not_fixed(self):
        """P0821: 연석 위 이동식 '진입금지' 차단대를 가드레일로 답함 → 고정 장애물 아님, 통과 + 메모."""
        q = stop_question()
        self.assertIn("이동식 바리케이드", q)
        block = barrier("true", "guardrail", opening="false",
                        evidence="연석 바로 위에 노란색-검은색 이동식 차단기가 설치되어 있어 보도로 진입할 수 없습니다.")
        check = parse_stop_check(json.dumps(stop_check(barrier=block, scene={"objects": ["아스팔트 차도", "연석", "이동식 차단기 2개"]}),
                                            ensure_ascii=False))
        self.assertIs(check["barrier"]["value"], False)
        self.assertTrue(check["barrier"]["movable"])
        self.assertEqual(check["scene"]["objects"], "아스팔트 차도, 연석, 이동식 차단기 2개", "목록으로 온 scene도 기록")
        result = decide_stop(check)
        self.assertEqual(result["verdict"], "가능")
        self.assertTrue(any(n["field"] == "barrier" for n in result["notes"]))

    def test_p0943_gaps_between_shrubs_are_not_opening(self):
        """P0943: 관목 띠를 막는다고 하고 '관목 사이와 가로수 줄기 사이'를 개구부로 답함 → 개구부 아님, 불가."""
        block = barrier("true", "hedge_strip", opening={"value": "true",
                        "evidence": "낮은 관목 사이와 가로수 줄기 사이로 보도 포장면이 연석까지 이어져 있어 개구부가 존재합니다."},
                        evidence="연석 바로 위에는 낮은 관목 화단과 가로수가 있습니다.")
        check = parse_stop_check(json.dumps(stop_check(barrier=block), ensure_ascii=False))
        self.assertIs(check["barrier"]["opening"], False)
        self.assertTrue(check["barrier"]["opening_rejected"])
        self.assertEqual(decide_stop(check)["verdict"], "불가")
        real = barrier("true", "hedge_strip", opening={"value": "true", "evidence": "가운데에 화단이 끊기고 타일 통로가 연석까지 이어짐"})
        self.assertIs(parse_stop_check(json.dumps(stop_check(barrier=real), ensure_ascii=False))["barrier"]["opening"], True)

    def test_spaced_trees_only_pass(self):
        """가로수만 띄엄띄엄 있음: 모델이 장애물로 답하고 '가로수 사이'를 개구부라 해도 → 장애물 아님, 가능."""
        block = barrier("true", "hedge_strip", opening={"value": "true", "evidence": "가로수 줄기 사이로 지나갈 수 있음"},
                        evidence="연석 바로 위에 가로수가 일정 간격으로 서 있습니다.")
        check = parse_stop_check(json.dumps(stop_check(barrier=block), ensure_ascii=False))
        self.assertIs(check["barrier"]["value"], False)
        self.assertTrue(check["barrier"]["trees_only"])
        result = decide_stop(check)
        self.assertEqual(result["verdict"], "가능")
        self.assertTrue(any(n["field"] == "barrier" for n in result["notes"]))

    def test_aliases(self):
        block = barrier("true", "fence", opening="false")
        check = parse_stop_check(json.dumps(stop_check(sidewalk={"value": True, "evidence": "보도"}, barrier=block),
                                            ensure_ascii=False))
        self.assertEqual(check["sidewalk"]["value"], "present")
        self.assertIs(check["barrier"]["value"], True)
        self.assertEqual(check["barrier"]["type"], "fence")
        self.assertIs(check["barrier"]["opening"], False)
        old = parse_stop_check(json.dumps(stop_check(barrier=barrier("behind_sidewalk")), ensure_ascii=False))
        self.assertIs(old["barrier"]["value"], False, "예전 위치 답 behind_sidewalk는 막지 않음으로")

    def test_p1228_missing_barrier_value_keeps_other_items(self):
        """P1228: barrier.value를 빠뜨림 → type이 시설이면 막음으로 추정, 다른 항목(주차장 입구)도 그대로 판정."""
        block = barrier("true", "railing_fence", opening="false", evidence="연석 바로 위에 금속 난간")
        del block["value"]
        check = parse_stop_check(json.dumps(stop_check(barrier=block, parking_entrance={"value": True, "evidence": "차단기, 정산 부스"}),
                                            ensure_ascii=False))
        self.assertIs(check["barrier"]["value"], True)
        self.assertEqual(decide_stop(check)["verdict"], "불가")

    def test_one_broken_item_is_unknown_not_whole_failure(self):
        """항목 하나 형식 오류 → 그 항목만 미확인. 다른 항목에 불가 사유가 있으면 불가, 없으면 판단 불가."""
        block = barrier(); del block["value"]; block["type"] = "???"
        parking = parse_stop_check(json.dumps(stop_check(barrier=block, parking_entrance={"value": True, "evidence": "차단기"}),
                                              ensure_ascii=False))
        self.assertIn("barrier", parking["parse_errors"])
        result = decide_stop(parking)
        self.assertEqual(result["verdict"], "불가")
        self.assertIn("주차장", result["reason"])
        self.assertTrue(any(u["field"] == "barrier" for u in result["unverified"]))
        clean = decide_stop(parse_stop_check(json.dumps(stop_check(barrier=block), ensure_ascii=False)))
        self.assertEqual(clean["verdict"], "판단 불가")
        with self.assertRaises(AssessmentError):   # 네 항목이 모두 틀리면 전체 실패
            parse_stop_check(json.dumps({"scene": {"objects": "x"}}))

    def test_invalid(self):
        bad = parse_stop_check(stop_check_json(sidewalk={"value": "maybe", "evidence": "?"}))
        self.assertIn("sidewalk", bad["parse_errors"], "항목 하나 오류는 그 항목만 미확인")
        self.assertEqual(decide_stop(bad)["verdict"], "판단 불가")
        with self.assertRaises(AssessmentError):
            parse_stop_check("JSON 아님")

    def test_question_has_order_and_no_point(self):
        q = stop_question()
        for word in ("sidewalk", "barrier", "parking_entrance", "curb_line"):
            self.assertIn(word, q)
        self.assertLess(q.index("1. sidewalk"), q.index("2. barrier"))
        self.assertLess(q.index("2. barrier"), q.index("3. parking_entrance"))
        self.assertLess(q.index("3. parking_entrance"), q.index("4. curb_line"))
        self.assertNotIn("sidewalk_point", q)
        self.assertIn("밝게 남겨 둔 부분이 판독 범위", q)
        for key in ("hedge_strip", "railing_fence", "wall", "guardrail"):
            self.assertIn(key, q)
        self.assertNotIn("카카오 핀", q, "카카오 마커는 사진에서 숨기므로 질문에도 없음")


class RunStopCheckTest(unittest.TestCase):
    def test_single_thinking_call_and_color_measure(self):
        from pudo.vlm.geometry import search_box
        meta = capture()
        from vlm_support import CANDIDATE
        search = search_box(meta["camera"], CANDIDATE, meta["viewpoint"]["pan"])
        runner = FakeRunner(stop_check_json(curb_line={"value": "yellow_solid", "evidence": "모델은 실선"}))
        out = run_stop_check(runner, png_bytes(), meta, search=search)
        self.assertEqual(len(runner.calls), 1)
        self.assertTrue(runner.calls[0]["thinking"])
        self.assertEqual(len(runner.calls[0]["images"]), 1)
        from PIL import Image
        sent = runner.calls[0]["images"][0]
        original = Image.open(io.BytesIO(png_bytes())).convert("RGB")
        self.assertNotEqual(sent.tobytes(), original.tobytes(), "범위 밖을 어둡게 한 사진을 넣음")
        self.assertLess(sent.getpixel((5, 5))[0], original.getpixel((5, 5))[0], "범위 밖(왼쪽 위)은 어두움")
        self.assertIs(sent, out["images"]["search"])
        if search["valid"]:
            # 테스트 사진에는 노란 칠이 없음 → 색 측정 '규제선 없음'이 모델의 '실선'을 대신함
            self.assertEqual(out["curb_line_measure"]["value"], "none")
            self.assertEqual(out["decision"]["verdict"], "가능")
        self.assertEqual(out["mode"], "stop_check")

    def test_invalid_search_is_undecidable_without_model(self):
        runner = FakeRunner()
        out = run_stop_check(runner, png_bytes(), capture(), search={"valid": False, "reason": "화면 밖"})
        self.assertEqual(out["decision"]["verdict"], "판단 불가")
        self.assertEqual(runner.calls, [])


if __name__ == "__main__":
    unittest.main()
