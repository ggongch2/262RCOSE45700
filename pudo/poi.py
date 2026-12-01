"""승하차 지점과 도로 중심선의 같은 쪽에 있는 이름 기준점."""
import math
import re

import shapely
from shapely.geometry import LineString, Point, Polygon
from shapely.ops import nearest_points, substring
from shapely.strtree import STRtree

from .geo import to_lonlat, to_meters

OSM_POI_FILE = "osm_poi_gangnam.json"
SEARCH_M = 60
CURB_PROBE_M = 4
BUILDING_SIDE_M = 25  # 먼 건물까지 “옆”으로 안내하지 않도록 외곽선 검색 반경을 제한합니다.
SHOP_SEARCH_M = 25
SHOP_PRIORITY = 4
SHOP_LIMIT = 2   # 추천 목록에 넣을 입주자(가게·기관) 수
PLACE_SNAP_M = 2   # 기관·은행 점이 건물 외곽선에서 이 거리 안이면 그 건물 입주자로 봄 (좌표 오차 여유)
PLACE_PRIORITY = 2   # 기관·은행·사옥은 "○○빌딩 옆"(3)보다 앞에 둡니다.
STRUCTURE_PRIORITY = 7
SIMILAR_DISTANCE_M = 5
GEOMETRY_TOLERANCE_M = 0.05
CENTER_MATCH_M = 2
LEGACY_CENTER_MATCH_M = 25
CENTER_ANGLE_DEG = 30


def _subway_anchors(elements):
    for node in elements:
        tags = node.get("tags", {})
        ref = tags.get("ref")
        if (node["type"] != "node" or tags.get("railway") != "subway_entrance" or not ref
                or tags.get("access") in {"private", "no", "customers"}
                or tags.get("entrance") in {"no", "exit", "service", "emergency", "garage"}):
            continue
        name = tags.get("name:ko") or tags.get("name") or ""
        label = next((label for label in (name, tags.get("description:ko", ""), tags.get("description", ""))
                      if re.search(rf"(?<!\d){re.escape(ref)}\s*번\s*출구", label)), None)
        station = tags.get("station") or name or "지하철"
        yield 1, label or f"{station} {ref}번 출구", Point(to_meters(node["lon"], node["lat"]))


def _anchors(layers, buses, junctions, buildings, osm_elements):
    yield from _subway_anchors(osm_elements)
    yield from buildings
    for name, point in junctions:
        yield 6, name, point
    for position, props in buses:
        if props.get("정류소"):
            label = f"{props['정류소']} 버스정류장"
            if props.get("번호"):
                label += f" ({props['번호']})"
            yield 2, label, Point(position)
    for layer, label in (("C 소화전", "소화전"), ("C 횡단보도", "횡단보도")):
        for feature in layers[layer]["features"]:
            props = feature["properties"]
            detail = props.get("주소") or props.get("관리번호")
            yield STRUCTURE_PRIORITY, f"{detail} {label}" if detail else label, Point(to_meters(*feature["geometry"]["coordinates"]))


def _floor_label(floor):
    if not floor:
        return "층 모름"
    if floor.upper().startswith("B"):
        return f"지하{floor[1:]}층"
    return f"{floor}층"


def _shop_order(shop):
    """입주자 순서: 기관·은행·사옥 → 1층 가게 → 층 모름 → 2층·지하1층 → 그 위. 같은 층이면 체인(지점명 있음) 먼저."""
    name, details = shop
    if details.get("kind") == "place":
        return -1, _place_rank(name, details), name
    floor = details.get("floor", "")
    rank = 0 if floor == "1" else 1 if not floor else 2 if floor.upper() in ("2", "B1") else 3
    return rank, not details.get("chain"), name


# 기관 순서: 사람이 찾아가는 창구가 있을 법한 곳(일반 은행 지점·민원기관) → 사옥·본사 → 나머지(사무실형 기관).
# 층·창구 자료가 없어 이름으로 짐작합니다. 예: 강남빌딩은 신한은행 강남역금융센터지점이 신용보증기금보다 앞.
PLACE_BACK_OFFICE = re.compile(r"WM|PB|대기업|기업금융|시그니처")
PLACE_CIVIL = re.compile(r"세무서|건강보험|연금공단|우체국|우편|주민센터|행정복지센터|경찰|지구대|파출소|도서관|구청")


def _place_rank(name, details):
    kind = details.get("place_kind")
    if kind == "bank" and not PLACE_BACK_OFFICE.search(name) or kind == "public" and PLACE_CIVIL.search(name):
        return 0
    return 1 if kind == "corporate" else 2


def _dedupe_places(items):
    """한 건물 안 기관은 기관명당 하나만: 기관명으로 시작하는 짧은 이름을 남기고, 다른 이름에 포함되는 이름은 버립니다."""
    places = [item for item in items if item[1].get("kind") == "place"]
    compact = {name: name.replace(" ", "") for name, _ in places}
    places = [item for item in places
              if not any(other != item[0] and compact[item[0]] in compact[other] for other, _ in places)]
    chosen = {}
    for name, details in sorted(places, key=lambda item: (not item[0].startswith(item[1].get("org", "")), len(item[0]))):
        chosen.setdefault(details.get("org") or name, (name, details))
    return list(chosen.values()) + [item for item in items if item[1].get("kind") != "place"]


def _tenant_label(name, details):
    return name if details.get("kind") == "place" else f"{name} ({_floor_label(details.get('floor', ''))})"


def _option_key(item):
    # 같은 건물 가게는 _shop_order 순서(order)를 유지합니다.
    return item[0], item[1], (item[5] or {}).get("order", 0), item[2], item[3], item[4]


def _rank_options(options):
    """가까운 후보부터 묶고, 거리 차가 작은 묶음 안에서 유형을 우선합니다."""
    by_distance = sorted(options, key=lambda item: (item[0] == STRUCTURE_PRIORITY, item[1]))
    group = []
    for option in by_distance:
        if group and (
            (option[0] == STRUCTURE_PRIORITY) != (group[0][0] == STRUCTURE_PRIORITY)
            or option[1] - group[0][1] > SIMILAR_DISTANCE_M
        ):
            yield from sorted(group, key=_option_key)
            group = []
        group.append(option)
    yield from sorted(group, key=_option_key)


class PoiIndex:
    def __init__(self, source, layers, buses, junctions=(), buildings=(), osm_elements=(), *, building_boundaries=(), shops=(), places=()):
        self.source = source
        merged = shapely.union_all([area for area, _ in source.sidewalks])
        self.walks = list(shapely.get_parts(merged)) if not merged.is_empty else []
        self.walk_tree = STRtree(self.walks)
        self.anchors = [(priority, name, point, None)
                        for priority, name, point in _anchors(layers, buses, junctions, buildings, osm_elements)]
        self.building_boundaries = [(item[0], item[1], item[2] if len(item) > 2 else None) for item in building_boundaries]
        self.building_tree = STRtree([boundary for _, boundary, _ in self.building_boundaries])
        # 입주자(가게·기관)는 좌표가 건물 대표점이라 건물에 붙여 찾습니다. 가게는 건물관리번호로,
        # 기관·은행·사옥은 점이 든 건물로 붙이고, 붙일 건물이 없는 것만 점으로 찾습니다.
        self.tenants_by_building = {}
        for name, point, details in shops:
            if details.get("building"):
                self.tenants_by_building.setdefault(details["building"], []).append((name, details))
            else:
                self.anchors.append((SHOP_PRIORITY, name, point, details))
        for name, point, details in places:
            building = self._building_at(point)
            if building:
                self.tenants_by_building.setdefault(building, []).append((name, details))
            else:
                self.anchors.append((SHOP_PRIORITY, name, point, details))
        for building, items in self.tenants_by_building.items():
            # 3층 이상은 길에서 간판으로 찾기 어려워 뺍니다 (1층 → 층 모름 → 2층·지하1층만).
            items = _dedupe_places(items)
            self.tenants_by_building[building] = sorted((item for item in items if _shop_order(item)[0] < 3), key=_shop_order)
        self.anchor_tree = STRtree([point for _, _, point, _ in self.anchors])

    def _building_at(self, point):
        """점이 든(또는 PLACE_SNAP_M 안의) 건물관리번호. 여러 개면 가장 가까운 외곽선."""
        best = None
        for idx in self.building_tree.query(point.buffer(PLACE_SNAP_M)):
            _, boundary, building = self.building_boundaries[idx]
            if not building or len(boundary.coords) < 4:
                continue
            inside = Polygon(boundary).contains(point)
            distance = 0 if inside else boundary.distance(point)
            if distance <= PLACE_SNAP_M and (best is None or distance < best[0]):
                best = distance, building
        return best[1] if best else None

    def _curb(self, point, outward):
        probe = LineString([point, (point.x + CURB_PROBE_M * outward[0], point.y + CURB_PROBE_M * outward[1])])
        cuts = [probe.intersection(self.walks[i]) for i in self.walk_tree.query(probe, predicate="intersects")]
        curb = min((nearest_points(point, cut)[1] for cut in cuts if cut.length), key=point.distance, default=None)
        if curb is not None and not point.equals(curb):
            if LineString([point, curb]).difference(self.source.carriageway).length > GEOMETRY_TOLERANCE_M:
                return None
        return curb

    def _road(self, center, heading, max_distance):
        road_direction = (heading + 90) % 180
        matches = []
        for index in self.source.line_tree.query(center.buffer(max_distance)):
            line = self.source.lines[index][0]
            distance = line.distance(center)
            at = line.project(center)
            a, b = line.interpolate(max(0, at - 2)), line.interpolate(min(line.length, at + 2))
            direction = math.degrees(math.atan2(b.x - a.x, b.y - a.y)) % 180
            diff = abs(direction - road_direction)
            if distance <= max_distance and min(diff, 180 - diff) <= CENTER_ANGLE_DEG:
                matches.append((distance, min(diff, 180 - diff), index))
        return min(matches)[2] if matches else None

    def _same_side(self, start, anchor, road_index, road_name):
        link = LineString([start, anchor])
        if link.length <= 2 * GEOMETRY_TOLERANCE_M:
            return True
        # 끝점은 허용하고, 도엽 경계에서 끊긴 같은 도로의 중심선도 검사합니다.
        interior = substring(link, GEOMETRY_TOLERANCE_M, link.length - GEOMETRY_TOLERANCE_M)
        return not any(i == road_index or (road_name and self.source.lines[i][3] == road_name)
                       for i in self.source.line_tree.query(interior, predicate="intersects"))

    def _building_side(self, origin, start, outward, road_index, road_name):
        """도로 쪽 건물 → [가장 가까운 건물 옆 안내, 입주자(기관·1층 가게)…]. 이름도 입주자도 없는 건물은 건너뜁니다."""
        found = []
        for idx in self.building_tree.query(origin.buffer(BUILDING_SIDE_M).envelope):
            name, boundary, building = self.building_boundaries[idx]
            tenants = self.tenants_by_building.get(building, []) if building else []
            if not name and not tenants:
                continue
            anchor = nearest_points(origin, boundary)[1]
            distance = origin.distance(anchor)
            dx, dy = anchor.x - origin.x, anchor.y - origin.y
            if distance > BUILDING_SIDE_M or dx * outward[0] + dy * outward[1] <= 0:
                continue
            found.append((distance, idx, name, anchor, tenants))
        found.sort(key=lambda item: item[:2])
        found = [item for item in found if self._same_side(start, item[3], road_index, road_name)]
        if not found:
            return []
        distance, _, name, anchor, _ = found[0]
        options = [(3, distance, name, anchor.x, anchor.y, {"kind": "building_side"})] if name else []
        # 입주자는 BUILDING_SIDE_M 안 같은 쪽 건물 전부에서 찾고, 가장 가까운 건물 거리로 묶어 보여줍니다.
        tenants = sorted(((_shop_order(tenant), d, tenant, building_name, point)
                          for d, _, building_name, point, items in found for tenant in items),
                         key=lambda item: (item[0][0], item[1], item[0][1:]))
        seen = set()
        for rank, d, (tenant, details), building_name, point in tenants:
            label = _tenant_label(tenant, details)
            compact = tenant.replace(" ", "")
            if label in seen or (building_name and compact in building_name.replace(" ", "")):
                continue   # 건물 이름과 같은 기관(예: 한동빌딩사옥)은 건물 옆 안내와 겹침
            seen.add(label)
            info = {key: value for key, value in details.items() if key != "building"} | {"order": len(seen)}
            if building_name:
                info["building_name"] = building_name
            priority = PLACE_PRIORITY if details.get("kind") == "place" else SHOP_PRIORITY
            options.append((priority, distance, label, point.x, point.y, info | {"building_distance_m": round(d, 1)}))
            if len(seen) >= SHOP_LIMIT:
                break
        return options

    def suggest(self, position, heading, centerline=None):
        point = Point(position)
        angle = math.radians(heading)
        outward = math.sin(angle), math.cos(angle)
        curb = self._curb(point, outward)
        fallback = None
        if curb is not None:
            fallback = {"name": "승하차 지점 옆 보도", "distance_m": round(point.distance(curb), 1),
                        "bearing": round((heading + 180) % 360),
                        "coordinates": to_lonlat(curb.x, curb.y), "curb": to_lonlat(point.x, point.y)}

        center = Point(centerline) if centerline is not None else point
        road_index = self._road(center, heading, CENTER_MATCH_M if centerline is not None else LEGACY_CENTER_MATCH_M)
        if road_index is None:
            return [], fallback

        road, _, _, road_name, _ = self.source.lines[road_index]
        start = point
        if road.distance(point) <= GEOMETRY_TOLERANCE_M:
            # 좁은 도로에서는 후보와 중심점이 같을 수 있어 후보의 바깥 방향에서 검사합니다.
            start = Point(point.x + 2 * GEOMETRY_TOLERANCE_M * outward[0],
                          point.y + 2 * GEOMETRY_TOLERANCE_M * outward[1])
        origin = curb if curb is not None else point
        options = []
        for idx in self.anchor_tree.query(origin.buffer(SEARCH_M)):
            priority, name, anchor, details = self.anchors[idx]
            distance = origin.distance(anchor)
            if distance > SEARCH_M:
                continue
            if priority == SHOP_PRIORITY:
                dx, dy = anchor.x - origin.x, anchor.y - origin.y
                if distance > SHOP_SEARCH_M or dx * outward[0] + dy * outward[1] <= 0:
                    continue
            if self._same_side(start, anchor, road_index, road_name):
                options.append((priority, distance, name, anchor.x, anchor.y, details))
        options.extend(self._building_side(origin, start, outward, road_index, road_name))
        unique = {}
        shops_added = 0
        for priority, distance, name, x, y, details in _rank_options(options):
            is_shop = priority == SHOP_PRIORITY
            if name in unique or (is_shop and shops_added >= SHOP_LIMIT):
                continue
            is_building_side = details and details["kind"] == "building_side"
            label = f"{name} 옆" if is_building_side else name
            if is_building_side and road_name:
                label += f" · {road_name}"
            item = {"name": label, "priority": priority, "distance_m": round(distance, 1),
                    "coordinates": to_lonlat(x, y), "curb": to_lonlat(origin.x, origin.y)}
            if details:
                item.update({key: value for key, value in details.items() if key != "order"})
            unique[name] = item
            shops_added += is_shop
        return list(unique.values())[:5], fallback
