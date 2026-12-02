"""정답 지점 성능 평가(pudo.evaluate) 검증. 판정 결과를 직접 만들어 씁니다 (실제 데이터 불필요)."""

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from pudo import evaluate as ev
from pudo.geo import to_lonlat


def judged(id, x, y, verdict, fails=(), needs=()):
    return {"type": "Feature", "geometry": {"type": "Point", "coordinates": list(to_lonlat(x, y))},
            "properties": {"id": id, "verdict": verdict, "fail_reasons": list(fails), "check_reasons": list(needs)}}


def collection(*features):
    return {"type": "FeatureCollection", "features": list(features)}


def spot(id, geometry, in_range=True, labels=None):
    return {"id": id, "spot": f"{id} 앞", "kind": "점" if geometry["type"] == "Point" else "선",
            "in_range": in_range, "geometry": geometry, "labels": labels or {}}


def point(x, y):
    return {"type": "Point", "coordinates": list(to_lonlat(x, y))}


def line(*xys):
    return {"type": "LineString", "coordinates": [list(to_lonlat(x, y)) for x, y in xys]}


class CompareTests(unittest.TestCase):
    def test_point_matches_within_7m_and_takes_best_verdict(self):
        result = collection(
            judged("P1", 3, 0, "불가", fails=["H5 주정차금지 구간 (정밀도로지도)"]),
            judged("P2", 0, 6, "확인 필요", needs=["A1 보도 지도상 있음"]),
            judged("P3", 0, 9, "가능"),   # 7m 밖
        )
        [row] = ev.compare(result, [spot("K1", point(0, 0))])
        self.assertEqual([c["id"] for c in row["candidates"]], ["P1", "P2"])
        self.assertEqual(row["outcome"], "확인 필요")
        self.assertEqual(row["blockers"], {"H5": 1})

    def test_line_matches_within_5m_of_any_segment(self):
        result = collection(judged("P1", 20, 4, "가능"), judged("P2", 20, 6, "가능"))
        [row] = ev.compare(result, [spot("K1", line((0, 0), (40, 0)))])
        self.assertEqual([c["id"] for c in row["candidates"]], ["P1"])
        self.assertEqual(row["outcome"], "가능")

    def test_out_of_range_and_missing_candidates_are_separate(self):
        result = collection(judged("P1", 0, 0, "가능"))
        rows = ev.compare(result, [spot("K1", point(0, 0), in_range=False), spot("K2", point(100, 100))])
        self.assertEqual([row["outcome"] for row in rows], ["구역 밖", "후보 없음"])

    def test_user_check_label_is_carried_by_candidate_id(self):
        result = collection(judged("P1", 0, 0, "불가", fails=["H5 x"]), judged("P2", 1, 0, "가능"))
        [row] = ev.compare(result, [spot("K1", point(0, 0), labels={"P1": "가능", "P2": "보류"})])
        self.assertEqual({c["id"]: c["user_check"] for c in row["candidates"]}, {"P1": "가능", "P2": "보류"})


class SummaryTests(unittest.TestCase):
    def setUp(self):
        result = collection(
            judged("P1", 0, 0, "불가", fails=["H5 주정차금지", "H3 정류장 7.3m"]),
            judged("P2", 100, 0, "확인 필요", needs=["A1 보도"]),
            judged("P3", 200, 0, "가능"),
        )
        spots = [spot("K1", point(0, 0), labels={"P1": "가능"}), spot("K2", point(100, 0), labels={"P2": "가능"}),
                 spot("K3", point(200, 0)), spot("K4", point(0, 0), in_range=False)]
        self.rows = ev.compare(result, spots)
        self.summary = ev.summarize(self.rows)

    def test_counts_only_spots_in_range(self):
        s = self.summary
        self.assertEqual((s["spots"], s["spots_in_range"]), (4, 3))
        self.assertEqual(s["spot_found"], 1)
        self.assertEqual(s["spot_reviewable"], 2)
        self.assertEqual(s["spot_outcomes"]["구역 밖"], 1)

    def test_labelled_candidates_and_blocking_rules(self):
        self.assertEqual(self.summary["labelled_candidates"], 2)
        self.assertEqual(self.summary["labelled_verdicts"], {"불가": 1, "확인 필요": 1})
        self.assertEqual(self.summary["blocked_spots_by_rule"], {"H5": 1, "H3": 1})

    def test_report_lists_every_spot(self):
        report = ev.format_report(self.rows, self.summary)
        self.assertIn("가능으로 찾음: 1/3 (33%)", report)
        for id in ("K1", "K2", "K3", "K4"):
            self.assertIn(f"| {id} |", report)


class WhatIfTests(unittest.TestCase):
    def test_turning_off_a_rule_reevaluates_with_that_rule(self):
        def fake_evaluate_all(measurements, *, thresholds=None, rules_off=()):
            blocked = "H5" not in rules_off
            return collection(judged("P1", 0, 0, "불가" if blocked else "가능", fails=["H5 x"] if blocked else []))

        with patch.object(ev, "evaluate_all", side_effect=fake_evaluate_all) as mocked:
            report = ev.what_if(["m"], [spot("K1", point(0, 0))], ["H1", "H5"], base_rules_off={"A1"})
        self.assertEqual(report["H1"]["spot_found"], 0)
        self.assertEqual(report["H5"]["spot_found"], 1)
        self.assertEqual(mocked.call_args_list[1].kwargs["rules_off"], {"A1", "H5"})


class ReferenceFileTests(unittest.TestCase):
    def test_load_reference_reads_kakao_ok_format(self):
        payload = collection({"type": "Feature", "geometry": point(0, 0), "properties": {
            "id": "K01", "spot": "라그릴리아 앞", "kind": "점", "in_range": True,
            "candidates": [{"id": "P1679", "user_check": "가능"}, {"id": "P1680"}]}})
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "kakao_ok_points.geojson"
            path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            [loaded] = ev.load_reference(path)
        self.assertEqual((loaded["id"], loaded["spot"], loaded["in_range"]), ("K01", "라그릴리아 앞", True))
        self.assertEqual(loaded["labels"], {"P1679": "가능"})


if __name__ == "__main__":
    unittest.main()
