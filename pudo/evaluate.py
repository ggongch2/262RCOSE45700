"""정답 지점으로 판정 성능 평가: 카카오 가능 지점(로드뷰 검증)과 판정 결과를 비교합니다.

정답 파일(기본 data/kakao_ok_points.geojson)의 지점마다 가까운 후보(점 7m·선 5m 안)를 찾아
판정이 얼마나 맞는지, 막는 규칙이 무엇인지, 규칙 하나를 끄면 얼마나 풀리는지를 보여 줍니다.
  - 후보 매칭은 좌표로 다시 합니다. 후보를 새로 만들어 ID가 바뀌어도 평가할 수 있습니다.
  - 분석 구역(반경 RADIUS_M) 밖 지점은 '구역 밖'으로 따로 셉니다.
  - 정답 파일의 user_check(사용자 로드뷰 확인)가 '가능'인 후보만 후보 단위 정답으로 씁니다.
"""

import argparse
import json
from collections import Counter
from pathlib import Path

from .config import DATA_DIR, RADIUS_M, SV_DIR
from .geo import distance_to_segment, to_meters
from .rules import RULE_NAMES, evaluate_all, rule_code

REFERENCE_FILE = "kakao_ok_points.geojson"
MATCH_M = {"Point": 7.0, "LineString": 5.0}   # 정답 지점에서 이 거리 안의 후보를 같은 지점으로 봄
RANK = {"가능": 3, "확인 필요": 2, "불가": 1}
OUTCOMES = ("가능", "확인 필요", "불가", "후보 없음", "구역 밖")


def _distance(point, geometry):
    """미터 좌표 후보 점 → 정답 도형(점·선) 거리."""
    coordinates = geometry["coordinates"]
    if geometry["type"] == "Point":
        coordinates = [coordinates, coordinates]
    return distance_to_segment(point, [to_meters(*xy) for xy in coordinates])


def load_reference(path):
    """정답 GeoJSON → 지점 목록. user_check가 있는 후보 ID는 labels로 모읍니다."""
    collection = json.loads(Path(path).read_text(encoding="utf-8"))
    spots = []
    for feature in collection["features"]:
        props = feature["properties"]
        labels = {c["id"]: c.get("user_check") for c in props.get("candidates", []) if c.get("user_check")}
        spots.append({"id": props.get("id"), "spot": props.get("spot", ""), "kind": props.get("kind", ""),
                      "in_range": props.get("in_range", True), "geometry": feature["geometry"], "labels": labels})
    return spots


def compare(result, spots):
    """판정 FeatureCollection과 정답 지점을 비교 → 지점별 결과 목록."""
    features = [(f["properties"], to_meters(*f["geometry"]["coordinates"])) for f in result["features"]]
    rows = []
    for spot in spots:
        limit = MATCH_M.get(spot["geometry"]["type"], MATCH_M["Point"])
        matched = sorted(
            ((round(_distance(xy, spot["geometry"]), 1), props) for props, xy in features
             if _distance(xy, spot["geometry"]) <= limit),
            key=lambda item: item[0])
        if not spot["in_range"]:
            outcome = "구역 밖"
        elif not matched:
            outcome = "후보 없음"
        else:
            outcome = max((props["verdict"] for _, props in matched), key=RANK.get)
        blockers = Counter(rule_code(reason) for _, props in matched for reason in props["fail_reasons"])
        rows.append({
            "id": spot["id"], "spot": spot["spot"], "kind": spot["kind"], "outcome": outcome,
            "candidates": [{"id": props["id"], "dist_m": distance, "verdict": props["verdict"],
                            "fail_reasons": props["fail_reasons"], "check_reasons": props["check_reasons"],
                            "user_check": spot["labels"].get(props["id"])} for distance, props in matched],
            "blockers": dict(blockers),
        })
    return rows


def summarize(rows):
    """지점·후보 단위 집계."""
    in_range = [row for row in rows if row["outcome"] != "구역 밖"]
    spot_counts = Counter(row["outcome"] for row in rows)
    labelled = [c for row in in_range for c in row["candidates"] if c["user_check"] == "가능"]
    blocked_by = Counter()
    for row in in_range:
        if row["outcome"] == "불가":
            blocked_by.update(row["blockers"].keys())
    return {
        "spots": len(rows), "spots_in_range": len(in_range),
        "spot_outcomes": {name: spot_counts.get(name, 0) for name in OUTCOMES},
        # 지점에 가능 후보가 하나라도 있으면 찾은 것, 확인 필요까지 넣으면 운영자 검토로 찾을 수 있는 것
        "spot_found": spot_counts.get("가능", 0),
        "spot_reviewable": spot_counts.get("가능", 0) + spot_counts.get("확인 필요", 0),
        "labelled_candidates": len(labelled),
        "labelled_verdicts": dict(Counter(c["verdict"] for c in labelled)),
        "blocked_spots_by_rule": dict(blocked_by.most_common()),
    }


def what_if(measurements, spots, codes, *, thresholds=None, base_rules_off=()):
    """규칙을 하나씩 더 끄면 정답 지점 결과가 어떻게 바뀌는지 → {코드: summary}."""
    report = {}
    for code in codes:
        result = evaluate_all(measurements, thresholds=thresholds, rules_off=set(base_rules_off) | {code})
        report[code] = summarize(compare(result, spots))
    return report


def _percent(part, whole):
    return f"{part}/{whole} ({part / whole:.0%})" if whole else f"{part}/0"


def format_report(rows, summary, scenarios=None, *, rules_off=()):
    """사람이 읽는 평가 보고서 (Markdown)."""
    n = summary["spots_in_range"]
    lines = ["# 판정 성능 평가 (정답: 카카오 가능 지점)", ""]
    if rules_off:
        lines += [f"끈 규칙: {', '.join(sorted(rules_off))}", ""]
    lines += [
        f"- 정답 지점 {summary['spots']}곳 중 분석 구역(반경 {RADIUS_M}m) 안 {n}곳",
        f"- 가능으로 찾음: {_percent(summary['spot_found'], n)}",
        f"- 가능 또는 확인 필요 (운영자 검토로 찾을 수 있음): {_percent(summary['spot_reviewable'], n)}",
        "- 지점 결과: " + ", ".join(f"{name} {count}" for name, count in summary["spot_outcomes"].items()),
        f"- 사용자가 로드뷰로 가능 확인한 후보 {summary['labelled_candidates']}개의 판정: "
        + (", ".join(f"{verdict} {count}" for verdict, count in summary["labelled_verdicts"].items()) or "없음"),
    ]
    if summary["blocked_spots_by_rule"]:
        lines.append("- 불가 지점을 막은 규칙 (지점 수, 중복 포함): " + ", ".join(
            f"{code} {RULE_NAMES.get(code, '')} {count}" for code, count in summary["blocked_spots_by_rule"].items()))
    lines += ["", "## 지점별", "", "| 지점 | 이름 | 결과 | 후보 (판정 · 불가 사유) |", "|---|---|---|---|"]
    for row in rows:
        detail = "<br>".join(
            f"{c['id']} {c['verdict']}" + (f" · {'; '.join(c['fail_reasons'])}" if c["fail_reasons"] else "")
            for c in row["candidates"]) or "-"
        lines.append(f"| {row['id']} | {row['spot']} ({row['kind']}) | {row['outcome']} | {detail} |")
    if scenarios:
        lines += ["", "## 규칙 하나를 더 끄면", "",
                  "| 끈 규칙 | 가능으로 찾음 | 가능+확인 필요 | 불가 |", "|---|---|---|---|"]
        for code, item in scenarios.items():
            lines.append(f"| {code} {RULE_NAMES.get(code, '')} | {_percent(item['spot_found'], n)} | "
                         f"{_percent(item['spot_reviewable'], n)} | {item['spot_outcomes']['불가']} |")
    return "\n".join(lines) + "\n"


def run(*, data_dir, sv_dir, reference, rules_off=(), out=None):
    from .measure import load_prepared
    measurements, _ = load_prepared(data_dir, sv_dir)
    spots = load_reference(reference)
    rows = compare(evaluate_all(measurements, rules_off=rules_off), spots)
    summary = summarize(rows)
    # 실제로 지점을 막거나 확인 필요로 만든 규칙만 하나씩 꺼 봅니다.
    codes = sorted({rule_code(reason) for row in rows if row["outcome"] != "구역 밖" for c in row["candidates"]
                    for reason in c["fail_reasons"] + c["check_reasons"]} - set(rules_off))
    scenarios = what_if(measurements, spots, codes, base_rules_off=rules_off)
    report = format_report(rows, summary, scenarios, rules_off=rules_off)
    print(report)
    if out:
        Path(out).write_text(report, encoding="utf-8")
        print("저장:", out)
    return {"rows": rows, "summary": summary, "scenarios": scenarios}


def main(argv=None):
    parser = argparse.ArgumentParser(description="정답 지점(카카오 가능 지점)으로 판정 성능 평가")
    parser.add_argument("--reference", default=str(DATA_DIR / REFERENCE_FILE), help=f"정답 GeoJSON, 기본 data/{REFERENCE_FILE}")
    parser.add_argument("--rules-off", default="", help="끄고 평가할 규칙 코드, 쉼표로 구분 (예: H5,A1)")
    parser.add_argument("--out", help="보고서를 저장할 Markdown 경로 (선택)")
    args = parser.parse_args(argv)
    if not Path(args.reference).is_file():
        parser.error(f"정답 파일이 없습니다: {args.reference} (팀 드라이브의 kakao_ok_points.geojson을 data/에 넣으세요)")
    rules_off = {code.strip() for code in args.rules_off.split(",") if code.strip()}
    unknown = rules_off - RULE_NAMES.keys()
    if unknown:
        parser.error(f"모르는 규칙 코드: {', '.join(sorted(unknown))}")
    return run(data_dir=DATA_DIR, sv_dir=SV_DIR, reference=args.reference, rules_off=rules_off, out=args.out)


if __name__ == "__main__":
    main()
