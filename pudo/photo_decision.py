"""Photo suitability conclusion, separate from map distances and operating approval."""

LABELS = {
    "sidewalk": "후보 바로 앞에 사람이 설 수 있는 보도가 있는지",
    "curb_blocked": "차도에서 후보 쪽 보도로 들어가는 길이 막혔는지",
    "curb_line": "도로 가장자리 규제선", "stop_prohibited_sign": "정차 금지 표지",
    "stop_exception": "조건부 허용 표지", "door_space": "문 개방·승객 대기 공간",
    "passenger_path": "안전한 보도 연결 경로",
    "fixed_obstruction": "난간·벽·화단·펜스가 차도→보도 진입을 막는지",
    "vehicle_entrance": "후보가 주차장·차고 입구 바로 앞인지",
}

UNVERIFIED_REASONS = {
    "sidewalk": "후보 바로 앞 보도 유무를 확인하지 못함 — 사람이 설 수 있는 보도가 확인되어야 가능",
    "curb_blocked": "차도에서 보도로 들어가는 길이 막혔는지 확인하지 못함 — 막히지 않은 진입 경로가 확인되어야 가능",
    "curb_line": "도로 가장자리 규제선을 확인하지 못함 — 정차를 금지하는 선인지 추가 확인 필요",
    "stop_prohibited_sign": "후보 구간의 정차 금지 표지 유무를 확인하지 못함 — 적용되는 금지 표지가 없어야 가능",
    "door_space": "문 개방·승객 대기 공간을 확인하지 못함 — 승객이 안전하게 내릴 공간이 확인되어야 가능",
    "passenger_path": "차도에서 보도로 이어지는 안전한 경로를 확인하지 못함 — 차로 우회 없는 연결 경로가 확인되어야 가능",
    "fixed_obstruction": "난간·벽·화단·펜스와 개구부를 확인하지 못함 — 진입을 막는 고정 시설이 없거나 열린 개구부가 확인되어야 가능",
    "vehicle_entrance": "후보가 주차장·차고 출입구와 겹치는지 확인하지 못함 — 차량 진출입을 막지 않는 위치인지 추가 확인 필요",
}


def judge_photo(observations, *, min_confidence=None, required_fields=None):
    """Use photo evidence only. A positive conclusion is not GIS/legal clearance."""
    requested = set(required_fields) if required_fields is not None else None

    def value(name):
        if requested is not None and name not in requested:
            return None
        item = observations.get(name, {})
        v = item.get("value")
        if name == "curb_line":
            if v not in {"white", "yellow_dashed", "yellow_solid", "yellow_double", "none"}:
                return None
        elif not isinstance(v, bool):
            return None
        if min_confidence is not None:
            confidence = item.get("confidence")
            if confidence is None or confidence < min_confidence:
                return None
        return v

    reasons = []
    def fail(field, message):
        reasons.append({"field": field, "reason": message,
                        "evidence": observations.get(field, {}).get("evidence", "")})

    if value("sidewalk") is False:
        fail("sidewalk", "후보 쪽 보도가 없는 것으로 판독됨")
    categorized = "fixed_obstruction" in observations
    if categorized:
        if value("fixed_obstruction") is True:
            fail("fixed_obstruction", "후보 바로 앞의 난간·벽·화단·펜스 등 고정 시설 때문에 승객이 내릴 수 없어 정차 불가")
        if value("vehicle_entrance") is True:
            fail("vehicle_entrance", "후보가 주차장·차고 출입구 앞과 겹쳐 정차 시 차량 진출입을 막음")
    elif value("curb_blocked") is True:
        fail("curb_blocked", "차도에서 보도로 가는 경로가 막힌 것으로 판독됨 (고정·일시 구분 재확인 필요)")
    if value("door_space") is False:
        fail("door_space", "승객이 문을 열고 내릴 공간을 확보할 수 없음")
    if value("passenger_path") is False:
        fail("passenger_path", "승객이 보도로 이동할 안전한 경로가 없음")
    if value("stop_prohibited_sign") is True:
        fail("stop_prohibited_sign", "해당 승하차 구간에 정차 금지 표지가 관찰됨")
    line, exception = value("curb_line"), value("stop_exception")
    if line == "yellow_double":
        fail("curb_line", "도로 가장자리에 황색 복선이 관찰됨")
    if line == "yellow_solid" and exception is not True:
        fail("curb_line", "황색 실선이 관찰됐으며 적용 가능한 허용 조건을 확인하지 못함")

    if required_fields is None:
        required = ("sidewalk", "curb_blocked", "curb_line", "stop_prohibited_sign", "door_space", "passenger_path")
        if categorized:
            required = ("sidewalk", "fixed_obstruction", "vehicle_entrance", "curb_line",
                        "stop_prohibited_sign", "door_space", "passenger_path")
    else:
        # In the narrow web workflow a driveway is an optional blocker:
        # confirmed overlap rejects, but uncertainty does not hold the site.
        required = ("sidewalk", "fixed_obstruction", "passenger_path", "curb_line") if categorized \
            else ("sidewalk", "curb_blocked", "curb_line")
        required = tuple(name for name in required if name in requested)
    unverified = []
    for name in required:
        if value(name) is not None:
            continue
        evidence = observations.get(name, {}).get("evidence", "")
        unverified.append({
            "field": name,
            "reason": UNVERIFIED_REASONS.get(name, f"{LABELS[name]} 확인 필요"),
            "evidence": evidence if isinstance(evidence, str) else "",
        })
    if line == "yellow_solid" and exception is True:
        unverified.append({
            "field": "stop_exception",
            "reason": "조건부 허용 표지는 있으나 현재 구간·시간·요일·차종에 실제로 적용되는지 확인하지 못함",
            "evidence": observations.get("stop_exception", {}).get("evidence", ""),
        })
    scene_conditions = []
    for field, label in (("temporary_occupancy", "촬영 당시 차량·물건의 일시 점유"),
                         ("temporary_facility", "촬영 당시 공사·이동식 임시 시설")):
        if value(field) is True:
            scene_conditions.append({"field": field, "label": label,
                                     "evidence": observations[field].get("evidence", ""),
                                     "note": "장소의 상시 탈락 사유와 분리. 현재 상태·철거 여부 확인 필요"})
    # An exception sign is not a required absence on an otherwise unrestricted curb.
    if reasons:
        verdict, label = "불가", "사진상 채택 불가"
    elif unverified:
        verdict, label = "판단 불가", "사진으로 채택 여부 판단 불가"
    else:
        verdict, label = "가능", "사진상 채택 가능"
        reasons.append({"field": "photo_conditions", "reason": "사진에서 확인할 규제·승객 접근성 조건이 충족됨", "evidence": ""})
    pending_reason = (f"{unverified[0]['reason']}"
                      if len(unverified) == 1
                      else f"필수 조건 {len(unverified)}개를 확인하지 못해 판단 보류")
    return {"verdict": verdict, "label": label, "can_adopt": verdict == "가능",
            "decision": "가능" if verdict == "가능" else "판단 보류" if verdict == "판단 불가" else "불가",
            "decision_reason": pending_reason if verdict == "판단 불가"
                               else reasons[0]["reason"] if verdict == "불가" else "사진의 필수 조건이 충족됨",
            "reasons": reasons, "unverified": unverified, "scene_conditions": scene_conditions,
            "scope": "사진에서 관측한 조건의 적합성. GIS 거리·구역 판정이나 최종 운영 승인을 대체하지 않음"}
