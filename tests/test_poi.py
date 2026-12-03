import unittest

from shapely.geometry import LineString, Point, box

from pudo.datasets import Map1000
from pudo.geo import to_lonlat
from pudo.poi import PoiIndex, _rank_options


def entrance(id, x, y, **tags):
    lon, lat = to_lonlat(x, y)
    return {"type": "node", "id": id, "lon": lon, "lat": lat, "tags": tags}


def stop(x, y, name, number):
    return (x, y), {"정류소": name, "번호": number}


class PoiTests(unittest.TestCase):
    def setUp(self):
        self.layers = {
            "C 소화전": {"features": []},
            "C 횡단보도": {"features": []},
        }
        self.buses = [stop(2, 3, "맞은편", "1"), stop(20, -3, "같은 쪽", "2")]
        lines = [(LineString([(-20, 0), (40, 0)]), 2, False, "테스트로", 4)]
        self.source = Map1000(lines, box(-20, -2, 40, 2),
                              [(box(-20, -6, 10, -2), 4), (box(10, -6, 40, -2), 4),
                               (box(-20, 2, 40, 6), 4)])

    def test_distance_precedes_priority_and_opposite_side_is_excluded(self):
        elements = [
            entrance(1, 30, -4, railway="subway_entrance", ref="1", description="강남역 1번출구"),
            entrance(2, 2, -3, entrance="service", brand="스타벅스"),
        ]
        ranked, fallback = PoiIndex(self.source, self.layers, self.buses, osm_elements=elements).suggest((0, -1), 180, (0, 0))
        self.assertEqual([item["name"] for item in ranked], ["같은 쪽 버스정류장 (2)", "강남역 1번출구"])
        self.assertEqual(fallback["distance_m"], 1)
        self.assertEqual(fallback["bearing"], 0)

    def test_disconnected_same_side_is_included_and_list_stops_at_five(self):
        self.source.sidewalks[1] = (box(11, -6, 40, -2), 4)
        elements = [
            entrance(i, i, -3, railway="subway_entrance", ref=str(i)) for i in range(1, 8)
        ]
        ranked, _ = PoiIndex(self.source, self.layers, self.buses, osm_elements=elements).suggest((0, -1), 180, (0, 0))
        self.assertEqual(len(ranked), 5)
        self.assertTrue(all(item["priority"] == 1 for item in ranked))
        ranked, _ = PoiIndex(self.source, self.layers, self.buses).suggest((0, -1), 180, (0, 0))
        self.assertEqual([item["name"] for item in ranked], ["같은 쪽 버스정류장 (2)"])

    def test_outside_sidewalk_and_curb_gap_allow_same_side_anchors(self):
        self.source.sidewalks = []
        buildings = [(3, "건물 출입구", Point(10, -10)), (5, "테스트로 10", Point(10, -10))]
        junctions = [("가로 · 나로 · 다로 교차로", Point(15, 0))]
        ranked, fallback = PoiIndex(self.source, self.layers, [], junctions, buildings).suggest((0, -1), 180, (0, 0))
        self.assertEqual([item["priority"] for item in ranked], [3, 5, 6])
        self.assertEqual(ranked[-1]["coordinates"], to_lonlat(15, 0))
        self.assertIsNone(fallback)

    def test_building_boundary_suggests_a_roadside_landmark(self):
        buildings = [
            ("맞은편 건물", box(0, 3, 3, 7).exterior),
            ("같은 쪽 건물", box(1, -14, 8, -8).exterior),
            ("먼 건물", box(0, -55, 4, -50).exterior),
        ]
        entrances = [(3, "같은 쪽 건물", Point(20, -15))]
        index = PoiIndex(self.source, self.layers, [], buildings=entrances, building_boundaries=buildings)
        ranked, _ = index.suggest((0, -1), 180, (0, 0))
        self.assertEqual([item["name"] for item in ranked], ["같은 쪽 건물 옆 · 테스트로"])
        self.assertEqual(ranked[0]["kind"], "building_side")
        self.assertEqual(ranked[0]["coordinates"], to_lonlat(1, -8))

    def test_shop_candidates_use_nearest_same_side_and_keep_review_details(self):
        shops = [
            ("맞은편 가게", Point(1, 3), {"kind": "shop"}),
            ("두 번째 가게", Point(10, -8), {"kind": "shop"}),
            ("가까운 가게", Point(4, -8), {"kind": "shop", "address": "테스트로 5", "floor": "1"}),
            ("먼 가게", Point(0, -55), {"kind": "shop"}),
        ]
        index = PoiIndex(self.source, self.layers, [], shops=shops)
        ranked, _ = index.suggest((0, -1), 180, (0, 0))
        self.assertEqual([item["name"] for item in ranked], ["가까운 가게", "두 번째 가게"])
        self.assertEqual(ranked[0]["address"], "테스트로 5")
        self.assertEqual(ranked[0]["kind"], "shop")

    def test_shops_attach_to_roadside_building_ground_floor_first(self):
        # 상가 좌표는 건물 대표점(멀리 있음)이라 건물관리번호로 도로 쪽 건물에 붙여 찾습니다.
        buildings = [("같은 쪽 건물", box(1, -14, 8, -8).exterior, "B1"),
                     ("이름 없는 건물", box(10, -14, 16, -9).exterior, "B2")]
        shops = [
            ("위층 사무실", Point(4, -40), {"kind": "shop", "floor": "5", "building": "B1"}),
            ("층 모름 가게", Point(4, -40), {"kind": "shop", "floor": "", "building": "B1"}),
            ("1층 가게", Point(4, -40), {"kind": "shop", "floor": "1", "building": "B1"}),
            ("체인 1층 가게 강남점", Point(4, -40), {"kind": "shop", "floor": "1", "chain": True, "building": "B1"}),
        ]
        index = PoiIndex(self.source, self.layers, [], building_boundaries=buildings, shops=shops)
        ranked, _ = index.suggest((0, -1), 180, (0, 0))
        self.assertEqual([item["name"] for item in ranked],
                         ["같은 쪽 건물 옆 · 테스트로", "체인 1층 가게 강남점 (1층)", "1층 가게 (1층)"])
        self.assertEqual(ranked[1]["building_name"], "같은 쪽 건물")
        self.assertEqual(ranked[1]["coordinates"], to_lonlat(1, -8))

    def test_places_attach_to_containing_building_one_per_org(self):
        # 기관 점은 건물 안 대표점이라 든 건물에 붙이고, 같은 기관의 여러 이름은 하나만 남깁니다.
        buildings = [("같은 쪽 건물", box(1, -14, 8, -8).exterior, "B1")]
        place = lambda name, org, kind: (name, Point(4, -12), {"kind": "place", "org": org, "place_kind": kind})
        places = [
            place("강남서부지사", "강남서부지사", "public"),
            place("국민건강보험공단 강남서부지사", "국민건강보험공단", "public"),
            place("IBK기업은행 역삼WM센터", "기업은행", "bank"),
            place("기업은행 역삼WM센터지점", "기업은행", "bank"),
            place("같은쪽건물", "같은쪽건물", "corporate"),   # 건물 이름과 같으면 건물 옆 안내와 겹쳐 뺌
        ]
        index = PoiIndex(self.source, self.layers, [], building_boundaries=buildings, places=places)
        ranked, _ = index.suggest((0, -1), 180, (0, 0))
        names = [item["name"] for item in ranked]
        self.assertIn("국민건강보험공단 강남서부지사", names)
        self.assertIn("기업은행 역삼WM센터지점", names)
        self.assertNotIn("강남서부지사", names)
        self.assertNotIn("IBK기업은행 역삼WM센터", names)
        self.assertNotIn("같은쪽건물", names)

    def test_place_file_keeps_banks_public_offices_and_headquarters(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from pudo.datasets import _place_anchors

        def item(title, category, x=0):
            lon, lat = to_lonlat(x, 0)
            return {"id": title, "title": title, "category": category, "point": {"x": str(lon), "y": str(lat)}}

        with TemporaryDirectory() as folder:
            path = Path(folder) / "places.json"
            path.write_text(json.dumps({"items": [
                item("강남역금융센터지점", "은행및저축기관 > 일반은행 > 신한은행"),
                item("국민건강보험공단강남서부지사", "공공기관"),
                item("현대해상강남사옥입구", "진출입시설"),
                item("어느의원", "의원"),
                item("먼 은행", "은행 > 은행지점 > 우리은행", x=900),
            ]}, ensure_ascii=False), encoding="utf-8")
            found = {name: details for name, _, details in _place_anchors(path)}
        self.assertEqual(set(found), {"신한은행 강남역금융센터지점", "국민건강보험공단 강남서부지사", "현대해상 강남사옥"})
        self.assertEqual(found["신한은행 강남역금융센터지점"]["org"], "신한은행")
        self.assertEqual(found["국민건강보험공단 강남서부지사"]["place_kind"], "public")

    def test_place_file_drops_staff_housing_unaddressed_copies_and_place_only_orgs(self):
        import json
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from pudo.datasets import _place_anchors

        def item(title, category, x=0, road=""):
            lon, lat = to_lonlat(x, 0)
            return {"id": title + str(x), "title": title, "category": category,
                    "point": {"x": str(lon), "y": str(lat)}, "address": {"road": road}}

        with TemporaryDirectory() as folder:
            path = Path(folder) / "places.json"
            path.write_text(json.dumps({"items": [
                item("강남역금융센터지점", "은행및저축기관 > 일반은행 > 신한은행", road="서초대로 396"),
                item("신한은행 강남역금융센터", "은행 > 은행지점 > 신한은행", x=60),   # 주소 없는 다른 좌표의 같은 지점
                item("한국산업은행 영동합숙소", "은행 > 은행지점 > 산업은행"),
                item("서울강남분원", "공공기관"),
                item("서울역삼1동우체국", "공공기관", x=5),
            ]}, ensure_ascii=False), encoding="utf-8")
            found = {name: details for name, _, details in _place_anchors(path)}
        self.assertEqual(set(found), {"신한은행 강남역금융센터지점", "서울강남분원", "서울역삼1동우체국"})
        self.assertNotEqual(found["서울강남분원"]["org"], found["서울역삼1동우체국"]["org"])

    def test_places_with_service_counters_come_before_office_type_tenants(self):
        # 강남빌딩: 신한은행 지점이 신용보증기금보다, 건보공단(민원)이 기업은행 WM센터보다 앞
        buildings = [("같은 쪽 건물", box(1, -14, 8, -8).exterior, "B1")]
        place = lambda name, org, kind: (name, Point(4, -12), {"kind": "place", "org": org, "place_kind": kind})
        for places, first in [
            ([place("신용보증기금 강남지점", "신용보증기금", "public"),
              place("신한은행 강남역금융센터지점", "신한은행", "bank")], "신한은행 강남역금융센터지점"),
            ([place("기업은행 역삼WM센터지점", "기업은행", "bank"),
              place("국민건강보험공단 강남서부지사", "국민건강보험공단", "public")], "국민건강보험공단 강남서부지사"),
        ]:
            index = PoiIndex(self.source, self.layers, [], building_boundaries=buildings, places=places)
            ranked, _ = index.suggest((0, -1), 180, (0, 0))
            self.assertEqual(ranked[0]["name"], first)

    def test_roadside_stalls_are_not_landmarks(self):
        from pudo.datasets import _building_name

        row = lambda name, kind="04402": {"BDTYP_CD": kind, "BULD_NM": name, "POS_BUL_NM": ""}
        self.assertEqual(_building_name(row("구두수선대", "90002")), "")
        self.assertEqual(_building_name(row("가로판매대", "90001")), "")
        self.assertEqual(_building_name(row("천막으로된창고")), "")
        self.assertEqual(_building_name(row("삼원타워")), "삼원타워")

    def test_shop_csv_filters_radius_and_uses_latest_seoul_snapshot(self):
        import csv
        from pathlib import Path
        from tempfile import TemporaryDirectory

        from pudo.datasets import SBIZ_SEOUL_CSV, _shop_anchors

        with TemporaryDirectory() as folder:
            directory = Path(folder)
            (directory / SBIZ_SEOUL_CSV.replace("*", "202606")).write_text("이전 판", encoding="utf-8")
            with (directory / SBIZ_SEOUL_CSV.replace("*", "202609")).open(
                "w", encoding="utf-8-sig", newline=""
            ) as stream:
                writer = csv.writer(stream)
                writer.writerow(["상호명", "지점명", "경도", "위도"])
                writer.writerow(["가게", "강남점", *to_lonlat(0, 0)])
                writer.writerow(["범위 밖", "", *to_lonlat(550, 0)])
                writer.writerow(["잘못된 좌표", "", "nan", ""])
            self.assertEqual([name for name, _, _ in _shop_anchors(directory)], ["가게 강남점"])

    def test_shop_names_repair_broken_branch_split(self):
        from pudo.datasets import _shop_name

        self.assertEqual(_shop_name("교촌치킨", "강남역점"), "교촌치킨 강남역점")
        self.assertEqual(_shop_name("커먼위켄드강", "남지점"), "커먼위켄드 강남지점")
        self.assertEqual(_shop_name("빽다방CGV점", "강남역"), "빽다방CGV점")
        self.assertEqual(_shop_name("공차강남역점", "코리아"), "공차강남역점")
        self.assertEqual(_shop_name("가게", ""), "가게")

    def test_similar_distances_use_type_priority_and_structures_come_last(self):
        options = [(priority, distance, name, 0, 0, None) for priority, distance, name in [
            (2, 44.5, "먼 정류장"),
            (3, 10.6, "가까운 건물"),
            (2, 14, "비슷한 거리의 정류장"),
            (1, 18, "지하철 출구"),
            (7, 2, "소화전"),
        ]]
        self.assertEqual([option[2] for option in _rank_options(options)],
                         ["비슷한 거리의 정류장", "가까운 건물", "지하철 출구", "먼 정류장", "소화전"])
