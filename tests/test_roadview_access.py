import tempfile
import unittest

from pudo.photo_decision import judge_photo
from pudo.photo_session import PHOTO_ACCESS_FIELDS, PhotoSession, VLMError
from pudo.vlm_policy import parse_roadview_access_report, roadview_access_question

FIELDS = list(PHOTO_ACCESS_FIELDS)


def report(sidewalk="있음", behind="보도바닥", extra=""):
    return f"보도={sidewalk} | 근거=보도블록\n원뒤={behind} | 근거=연석 너머{extra}"


def verdict(text, fields=FIELDS):
    observations, _ = parse_roadview_access_report(text, fields)
    return judge_photo(observations, required_fields=fields)["verdict"], observations


class RoadviewAccessTests(unittest.TestCase):
    def test_prompt_is_short_neutral_and_lists_only_requested_items(self):
        q = roadview_access_question(True, FIELDS)
        self.assertIn("두 번째 사진", q)
        self.assertIn("원뒤=보도바닥/", q)
        self.assertNotIn("규제선=", q)
        self.assertIn("규제선=", roadview_access_question(False, FIELDS + ["curb_line"]))
        self.assertNotIn("금속 난간은", q)          # no worked definition for the model to echo
        self.assertLess(len(q), 1000)
        self.assertIn("추가 안내: 가게 앞", roadview_access_question(False, FIELDS, note="가게 앞"))

    def test_open_paving_tree_or_post_behind_the_circle_is_possible(self):
        for behind in ("보도바닥", "가로수", "기둥·볼라드", "볼라드"):
            with self.subTest(behind=behind):
                self.assertEqual(verdict(report(behind=behind))[0], "가능")

    def test_railing_wall_or_hedge_behind_the_circle_rejects(self):
        for behind in ("금속난간", "펜스·벽", "화단·관목", "화단", "울타리"):
            with self.subTest(behind=behind):
                result, obs = verdict(report(behind=behind))
                self.assertEqual(result, "불가")
                self.assertTrue(obs["fixed_obstruction"]["value"])
                self.assertFalse(obs["passenger_path"]["value"])

    def test_no_sidewalk_or_driveway_rejects(self):
        self.assertEqual(verdict(report(sidewalk="없음"))[0], "불가")
        result, obs = verdict(report(behind="차량진입로"))
        self.assertEqual(result, "불가")
        self.assertTrue(obs["vehicle_entrance"]["value"])

    def test_unknown_holds_instead_of_rejecting(self):
        result, obs = verdict(report(behind="확인불가"))
        self.assertEqual(result, "판단 불가")
        self.assertIsNone(obs["vehicle_entrance"]["value"])
        self.assertEqual(verdict(report(sidewalk="확인불가"))[0], "판단 불가")

    def test_copied_choice_list_is_unknown_and_synonyms_stay_within_item(self):
        _, obs = verdict(report(behind="보도바닥/가로수/확인불가"))
        self.assertIsNone(obs["fixed_obstruction"]["value"])
        _, obs = verdict(report(sidewalk="없음", behind="없음"))
        self.assertFalse(obs["sidewalk"]["value"])          # '없음' is not rewritten to 보도바닥 for 보도
        self.assertFalse(obs["fixed_obstruction"]["value"])  # but means open paving for 원뒤

    def test_curb_line_only_when_requested(self):
        fields = FIELDS + ["curb_line", "stop_exception"]
        result, obs = verdict(report(extra="\n규제선=황색 실선 | 근거=노란선\n허용표지=없음 | 근거=없음"), fields)
        self.assertEqual(obs["curb_line"]["value"], "yellow_solid")
        self.assertEqual(result, "불가")
        _, obs = verdict(report(extra="\n규제선=황색실선 | 근거=노란선"))
        self.assertIsNone(obs["curb_line"]["value"])

    def test_missing_lines_are_unknown(self):
        observations, notes = parse_roadview_access_report("보도=있음 | 근거=보도", FIELDS)
        self.assertIsNone(observations["passenger_path"]["value"])
        self.assertTrue(notes)

    def test_map_without_sidewalk_is_still_judged_from_roadview(self):
        # 보도는 로드뷰로만 판정: 1:1000 지도에 보도가 없어도 로드뷰를 찍어 판독한다
        candidate = {"id": "P0001", "coordinates": [127.03, 37.49], "heading": 10,
                     "road": {"type": "로", "name": "서운로"}, "map1000": {"sidewalk": False}}
        class Reached(Exception):
            pass
        def capture(_):
            raise Reached
        with tempfile.TemporaryDirectory() as directory:
            session = PhotoSession([candidate], directory, runner=lambda *a: None, roadview=capture)
            with self.assertRaises(Reached):     # got as far as opening the roadview
                session.analyze_roadview({"candidate_id": "P0001"})
            self.assertFalse(session.lock.locked())
            # an explicit request from the UI button still looks at the photo
            session.roadview = lambda c: (_ for _ in ()).throw(RuntimeError("captured"))
            with self.assertRaisesRegex(RuntimeError, "captured"):
                session.analyze_roadview({"candidate_id": "P0001", "force_photo": True})
            self.assertFalse(session.lock.locked())


class LlamaBackendTests(unittest.TestCase):
    def test_default_is_kanana_and_env_switches_to_llama_server(self):
        import os
        from unittest.mock import patch
        from pudo.photo_session import KananaRunner, LlamaServerRunner, default_runner
        with patch.dict(os.environ, {}, clear=True):
            runner = default_runner()
            self.assertIs(type(runner), KananaRunner)
        with patch.dict(os.environ, {"PUDO_VLM_LLAMA_URL": "http://127.0.0.1:18080/", "PUDO_VLM_LLAMA_MODEL": "gemma-4-12b"}):
            runner = default_runner()
            self.assertIsInstance(runner, LlamaServerRunner)
            self.assertEqual(runner.url, "http://127.0.0.1:18080")
            self.assertEqual(runner.model_id, "gemma-4-12b")

    def test_remote_generation_flows_through_same_parser_and_decision(self):
        import io
        import json
        import sys
        import types
        from unittest.mock import patch
        from PIL import Image
        from pudo.photo_session import LlamaServerRunner
        from pudo.vlm_inference import analyze_scene
        answer = "보도=있음 | 근거=보도\n원뒤=가로수 | 근거=나무"
        sent = {}

        class Response(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(request, timeout):
            sent["url"] = request.full_url
            sent["body"] = json.loads(request.data)
            question = sent["body"]["messages"][0]["content"][-1]["text"]
            content = "난간=없음 | 근거=보도 바닥" if "난간=" in question else answer
            return Response(json.dumps({"choices": [{"message": {"content": content}}]}).encode())

        stream = io.BytesIO()
        Image.new("RGB", (64, 32), "gray").save(stream, format="PNG")
        runner = LlamaServerRunner("http://127.0.0.1:18080", "gemma")
        with patch.dict(sys.modules, {"torch": types.SimpleNamespace(float16="float16")}), \
                patch("urllib.request.urlopen", fake_urlopen):
            observations, raw = analyze_scene(runner, stream.getvalue(), "후보", requested_fields=FIELDS)
        self.assertTrue(sent["url"].endswith("/v1/chat/completions"))
        self.assertEqual(sent["body"]["temperature"], 0)
        self.assertEqual(judge_photo(observations, required_fields=FIELDS)["verdict"], "가능")
        self.assertEqual(json.loads(raw)["report_type"], "vlm-observations.v8")


class BarrierSecondLookTests(unittest.TestCase):
    def _run(self, answers):
        import io, json, sys, types
        from unittest.mock import patch
        from PIL import Image
        from pudo.vlm_inference import analyze_scene
        from unittest.mock import Mock
        stream = io.BytesIO(); Image.new("RGB", (64, 32), "gray").save(stream, format="PNG")
        runner = Mock()
        with patch.dict(sys.modules, {"torch": types.SimpleNamespace(float16="float16")}), \
                patch("pudo.vlm_inference.generate", side_effect=answers) as generate:
            observations, raw = analyze_scene(runner, stream.getvalue(), "후보", requested_fields=FIELDS)
        return observations, json.loads(raw), generate.call_count

    def test_only_passable_readings_get_a_second_look(self):
        _, raw, calls = self._run([report(behind="금속난간")])
        self.assertEqual(calls, 1)
        self.assertIsNone(raw["barrier_check"])

    def test_second_look_disagreement_or_unsure_holds(self):
        obs, raw, calls = self._run([report(), "난간=있음 | 근거=가로대 난간"])
        self.assertEqual(calls, 2)
        self.assertEqual(judge_photo(obs, required_fields=FIELDS)["verdict"], "판단 불가")
        self.assertIn("불일치", obs["fixed_obstruction"]["evidence"])
        obs, _, _ = self._run([report(), "난간=확인불가 | 근거=가려짐"])
        self.assertEqual(judge_photo(obs, required_fields=FIELDS)["verdict"], "판단 불가")
        obs, _, _ = self._run([report(), "모르겠습니다"])
        self.assertEqual(judge_photo(obs, required_fields=FIELDS)["verdict"], "판단 불가")
        obs, _, _ = self._run([report(), "난간=없음 | 근거=보도 바닥만"])
        self.assertEqual(judge_photo(obs, required_fields=FIELDS)["verdict"], "가능")


class GisRejectedSkipTests(unittest.TestCase):
    def test_gis_rejected_candidate_skips_capture_unless_forced(self):
        candidate = {"id": "P0002", "coordinates": [127.03, 37.49], "heading": 10, "road": {"type": "대로"}}
        context = {"candidate_id": "P0002", "verdict": "불가", "fail_reasons": ["H1 교차로 안"], "checks": []}
        calls = []
        def capture(_):
            calls.append(1)
            raise VLMError("capture reached")
        with tempfile.TemporaryDirectory() as directory:
            session = PhotoSession([candidate], directory, runner=lambda *a: None, roadview=capture)
            with self.assertRaisesRegex(VLMError, "H1 교차로 안"):
                session.analyze_roadview({"candidate_id": "P0002"}, gis_context=context)
            self.assertEqual(calls, [])
            with self.assertRaisesRegex(VLMError, "capture reached"):
                session.analyze_roadview({"candidate_id": "P0002", "force_photo": True}, gis_context=context)
            self.assertEqual(calls, [1])
            self.assertFalse(session.lock.locked())
