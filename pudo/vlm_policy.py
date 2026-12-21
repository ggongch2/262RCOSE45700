"""Photo-only supplement to GIS. No guessed distances or inferred legal clearance."""
import json
import re

from .vision import CURB_LINES

CORE_FIELDS = ("sidewalk", "curb_blocked", "curb_line")
PHOTO_FIELDS = CORE_FIELDS + ("stop_prohibited_sign", "stop_exception", "door_space", "passenger_path",
                             "fixed_obstruction", "temporary_occupancy", "temporary_facility", "vehicle_entrance")
FIELD_LABELS = {
    "sidewalk": "보도 있음", "curb_blocked": "차도→보도 접근 차단",
    "curb_line": "도로 가장자리 규제선", "stop_prohibited_sign": "정차 금지 표지",
    "stop_exception": "조건부 허용 표지", "door_space": "문 개방·승객 대기 공간",
    "passenger_path": "안전한 보도 연결 경로",
    "fixed_obstruction": "고정 시설의 접근 차단", "temporary_occupancy": "촬영 당시 일시 점유",
    "temporary_facility": "촬영 당시 임시 시설", "vehicle_entrance": "차량 출입 동선과 겹침",
}
PLACEHOLDERS = {"사진에 보이는 근거", "불확실한 이유", "근거", "설명"}


class VLMError(ValueError):
    pass


def decode_response(text):
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
    decoder = json.JSONDecoder()
    payloads, offset = [], 0
    try:
        while offset < len(text):
            payload, end = decoder.raw_decode(text, offset)
            payloads.append(payload)
            offset = end
            while offset < len(text) and text[offset].isspace():
                offset += 1
    except ValueError:
        raise VLMError("모델 응답이 JSON이 아닙니다. 원본 응답을 확인하세요.") from None
    if not payloads:
        raise VLMError("모델 응답이 JSON이 아닙니다. 원본 응답을 확인하세요.")
    if any(payload != payloads[0] for payload in payloads[1:]):
        raise VLMError("서로 다른 JSON 응답이 이어져 있어 어느 결과도 선택하지 않았습니다.")
    return payloads[0]


VEHICLE = re.compile(r"트럭|차량|승용차|승합차|화물차|택배차|오토바이|자전거|truck|vehicle|car\b|motorcycle|bicycle", re.I)
TEMPORARY = re.compile(r"공사|이동식|임시|가설|라바콘|교통\s*콘|콘\b|바리케이드|적재물|construction|temporary|traffic\s+cone|barricade", re.I)
FIXED = re.compile(r"펜스|울타리|난간|화단|벽|담장|볼라드|분리대|구조물|fence|railing|wall|planter|bollard|barrier", re.I)
UNCLEAR = re.compile(
    r"보이지\s*않|확인.{0,8}(?:불가|어렵)|명확.{0,8}않|가려|불분명|식별.{0,8}(?:불가|어렵)|"
    r"not\s+(?:clearly\s+)?visible|cannot\s+(?:see|confirm|identify)|unclear|obscur|occluded|out\s+of\s+(?:view|frame)",
    re.I,
)
PATH_LINK = re.compile(
    r"(?:차도|도로).{0,30}(?:보도|인도).{0,20}(?:연결|통로|개구부|경사로|진입)|"
    r"(?:열린|개방된?)\s*(?:통로|개구부)|(?:보도|인도).{0,20}(?:직접\s*)?연결|"
    r"(?:road|carriageway|curb).{0,40}(?:sidewalk|footpath).{0,30}(?:access|connect|opening|ramp|curb\s*cut)|"
    r"(?:opening|ramp|curb\s*cut).{0,30}(?:sidewalk|footpath)",
    re.I,
)
DOOR_SPACE = re.compile(
    r"(?:차량|승객|승하차|하차|도로변).{0,25}(?:문|공간|대기)|문.{0,20}(?:열|개방).{0,20}(?:공간|여유)|"
    r"(?:vehicle|passenger|curbside|alight).{0,30}(?:door|space|clearance|waiting)|"
    r"door.{0,20}(?:open|opening).{0,20}(?:space|clearance)",
    re.I,
)


def object_inventory(payload):
    items = payload.get("objects", [])
    if not isinstance(items, list) or len(items) > 20:
        raise VLMError("관측 물체 목록이 올바르지 않습니다.")
    result = []
    for item in items:
        # Normalize explicit impact boolean strings
        if isinstance(item, dict):
            item = dict(item)
            flag = item.get("affects_candidate")
            if isinstance(flag, str) and flag in {"true", "false", "null"}:
                item["affects_candidate"] = {
                    "true": True,
                    "false": False,
                    "null": None,
                }[flag]
        if not isinstance(item, dict) or set(item) != {"name", "category", "location", "affects_candidate", "effect"}:
            raise VLMError("물체에는 이름·분류·위치·후보 영향·영향 종류가 필요합니다.")
        aliases = {
            "fixed_facility": "fixed",
            "pedestrian": "unknown",
            "vehicle": "temporary_occupancy",
        }
        item["category"] = aliases.get(item["category"], item["category"])
        name, location = item["name"], item["location"]
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100 or not isinstance(location, str) or not 1 <= len(location.strip()) <= 300:
            raise VLMError("물체 이름과 화면 위치를 확인하세요.")
        if item["category"] not in {"fixed", "temporary_occupancy", "temporary_facility", "vehicle_entrance", "unknown"}:
            raise VLMError("물체 분류가 올바르지 않습니다.")
        if item["affects_candidate"] is not None and not isinstance(item["affects_candidate"], bool):
            raise VLMError("후보 영향은 true/false/null이어야 합니다.")
        if item["effect"] not in {"blocks_access", "blocks_door", "obscures_view", "entrance_overlap", "none", "unknown"}:
            raise VLMError("물체 영향 종류가 올바르지 않습니다.")
        normalized = dict(item)
        pedestrian_entrance = re.search(r"지하철|보행자|건물\s*입구|subway|metro|pedestrian|building[_ ]?entr", name, re.I)
        entrance_name = re.search(r"주차장|차량|차고|진입로|게이트|parking|garage|driveway|vehicle[_ ]?entr", name, re.I)
        if item["category"] == "vehicle_entrance" and pedestrian_entrance and not entrance_name:
            normalized["category"] = "unknown"
        elif item["category"] == "vehicle_entrance" and entrance_name:
            pass
        elif VEHICLE.search(name) and not entrance_name:
            normalized["category"] = "temporary_occupancy"
        elif TEMPORARY.search(name):
            normalized["category"] = "temporary_facility"
        result.append(normalized)
    return result


def parse_photo_response(text, *, require_extended=False, scene="", requested_fields=None,
                         allow_scalar_fallback=False):
    payload = decode_response(text)
    allowed = set(PHOTO_FIELDS) | {"objects"}
    if require_extended:
        # Some model responses repeat the already captured scene draft. It is
        # never treated as an observation and can be discarded safely.
        allowed.add("scene_observation")
    required = set() if require_extended else set(CORE_FIELDS)
    if not isinstance(payload, dict) or not required <= set(payload) or set(payload) - allowed:
        raise VLMError("모델 응답의 사진 관측 항목이 올바르지 않습니다.")
    inventory = object_inventory(payload)
    observations, notes = {}, []
    requested = set(PHOTO_FIELDS if requested_fields is None else requested_fields)
    if not requested <= set(PHOTO_FIELDS):
        raise VLMError("사진 판독 요청 항목이 올바르지 않습니다.")
    fields = PHOTO_FIELDS if require_extended else tuple(k for k in payload if k != "objects")
    for name in fields:
        item = payload.get(name)
        if item is None and require_extended:
            if name in requested:
                evidence = "모델이 이 항목을 확인하지 않았습니다."
                notes.append(f"{FIELD_LABELS[name]}: 응답 누락 → 모름")
            else:
                evidence = "GIS에서 이미 처리하여 사진 추론을 생략했습니다."
            observations[name] = {"value": None, "confidence": None, "evidence": evidence}
            continue
        scalar_fallback = item is None or isinstance(item, bool) or (
            isinstance(item, str) and item in {"true", "false", "null", *CURB_LINES})
        if allow_scalar_fallback and not isinstance(item, dict) and scalar_fallback:
            observations[name] = {
                "value": None,
                "confidence": None,
                "evidence": "모델이 값의 사진 근거를 제공하지 않아 미확인 처리했습니다.",
            }
            notes.append(f"{FIELD_LABELS[name]}: 근거 객체 없이 값만 응답함 → 모름")
            continue
        if not isinstance(item, dict) or not {"value", "evidence"} <= set(item) or set(item) - {"value", "evidence", "visibility", "scope"}:
            raise VLMError("사진 관측값에 value와 evidence가 필요합니다.")
        value, evidence = item["value"], item["evidence"]
        # Kanana occasionally quotes JSON scalars even after a format retry.
        # Correct only the three unambiguous literals inside an otherwise
        # complete observation object; never synthesize a missing object or
        # evidence. Curb-line labels remain strings by contract.
        if name == "curb_line" and value == "null":
            value = None
            notes.append(f"{FIELD_LABELS[name]}: 문자열 null을 JSON null로 타입 보정")
        elif name != "curb_line" and isinstance(value, str) and value in {"true", "false", "null"}:
            value = {"true": True, "false": False, "null": None}[value]
            notes.append(f"{FIELD_LABELS[name]}: 문자열 {item['value']}을 JSON 값으로 타입 보정")
        valid = (value is None or isinstance(value, str) and value in CURB_LINES) if name == "curb_line" else (value is None or isinstance(value, bool))
        if not valid or not isinstance(evidence, str) or len(evidence) > 2000:
            raise VLMError("모델 응답의 값 또는 근거가 올바르지 않습니다.")
        evidence = evidence.strip()
        if not evidence or evidence in PLACEHOLDERS:
            raise VLMError("모델이 구체적인 사진 근거 대신 형식 안내를 반환했습니다.")
        reasons = []
        if require_extended and value is not None:
            if item.get("visibility") != "clear":
                reasons.append("대상이 선명하게 확인되지 않음")
            if item.get("scope") != "candidate":
                reasons.append("선택 후보와 관측 대상의 대응이 확인되지 않음")
        # Absence is not established by 'cannot see'. Never upgrade using heuristics.
        if value is not None and UNCLEAR.search(evidence):
            reasons.append("근거에 가림·식별 불가가 명시됨")
        if name == "curb_line" and value == "none" and re.search(r"(?:황색|노란색?|노랑).{0,8}(?:실선|점선|복선)", evidence):
            reasons.append("선 없음과 유색선 관찰이 모순됨")
        if name == "curb_line" and value is not None and "중앙선" in evidence and not any(w in evidence for w in ("가장자리", "연석", "도로변")):
            reasons.append("중앙선을 도로 가장자리 규제선으로 사용할 수 없음")
        if require_extended and name == "curb_line" and value == "none" and re.search(r"(?:황색|노란색?|노랑).{0,8}(?:실선|점선|복선)", scene):
            reasons.append("전체 장면에서 선이 관찰됐으나 해당 후보 구간에 없다는 별도 검증이 필요함")
        if require_extended and name == "curb_blocked" and value is False and not re.search(
                r"개구부|열린|개방|출입구|진입로|통로|경사로|이어져|연결|직접|연석만", evidence):
            reasons.append("차단물이 없다는 주장만 있고 실제 이동 가능한 연결 경로 근거가 없음")
        if require_extended and name == "passenger_path" and value is True and not PATH_LINK.search(evidence):
            reasons.append("보도의 존재·연속성만으로는 차도에서 보도로 연결되는 승객 경로를 확인할 수 없음")
        if require_extended and name == "door_space" and value is True and not DOOR_SPACE.search(evidence):
            reasons.append("건물 출입문이 아닌 차량 문 개방·승객 대기 공간의 구체적 근거가 없음")
        if require_extended and name == "temporary_occupancy" and value is False and VEHICLE.search(scene):
            reasons.append("전체 장면에 차량·이륜차 등 일시 점유가 있어 후보 영향의 부재를 확정할 수 없음")
        if require_extended and name == "temporary_facility" and value is False and TEMPORARY.search(scene):
            reasons.append("전체 장면에 임시 시설이 있어 후보 영향의 부재를 확정할 수 없음")
        if name == "fixed_obstruction" and value is True:
            if VEHICLE.search(evidence) and not FIXED.search(evidence):
                reasons.append("차량의 일시 점유를 고정 차단으로 사용할 수 없음")
            if TEMPORARY.search(evidence) and not re.search(r"상시|영구|고정 설치", evidence):
                reasons.append("임시 시설을 상시 고정 차단으로 사용할 수 없음")
            if require_extended:
                fixed = [o for o in inventory if o["category"] == "fixed" and o["affects_candidate"] is True
                         and o["effect"] in {"blocks_access", "blocks_door"}]
                if not fixed:
                    reasons.append("후보를 실제로 막는 고정 물체와 화면 위치가 확인되지 않음")
                aliases = [("펜스", "울타리", "난간"), ("화단", "식재대"), ("벽", "담장"), ("볼라드",), ("분리대",)]
                if fixed and scene:
                    corroborated = any(o["name"] in scene or any(
                        any(w in o["name"] for w in group) and any(w in scene for w in group)
                        for group in aliases) for o in fixed)
                    if not corroborated:
                        reasons.append("장면 관찰에서 확인되지 않은 고정 물체가 구조화 응답에 추가됨")
        if require_extended and name == "vehicle_entrance" and value is True:
            if not any(o["category"] == "vehicle_entrance" and o["affects_candidate"] is True
                       and o["effect"] == "entrance_overlap" for o in inventory):
                reasons.append("후보와 실제로 겹치는 차량 진출입 동선 근거가 없음")
            if scene and not re.search(r"주차장|차량.{0,4}(?:출입|진입)|진입로|게이트", scene):
                reasons.append("장면 관찰에서 차량 출입구가 확인되지 않음")
        if reasons:
            value = None
            notes.append(f"{FIELD_LABELS[name]}: {'; '.join(reasons)} → 모름")
            evidence += " [검증: " + "; ".join(reasons) + "]"
        observations[name] = {"value": value, "confidence": None, "evidence": evidence}
    if allow_scalar_fallback:
        recovered = scene_access_observations(scene)
        for field, scene_item in recovered.items():
            if field in requested and observations.get(field, {}).get("value") is None:
                observations[field] = scene_item
                notes.append(f"{FIELD_LABELS[field]}: 근거가 포함된 장면 관찰에서 복구")
        if "fixed_obstruction" in recovered and "curb_blocked" in requested \
                and observations.get("curb_blocked", {}).get("value") is None:
            observations["curb_blocked"] = dict(recovered["fixed_obstruction"])

    if "fixed_obstruction" in observations:
        def make_unknown(field, reason):
            item = observations[field]
            item["value"] = None
            item["evidence"] += " [검증: " + reason + "]"
            notes.append(f"{FIELD_LABELS[field]}: {reason} → 모름")

        fixed_objects = [o for o in inventory if o["category"] == "fixed" and o["affects_candidate"] is True
                         and o["effect"] in {"blocks_access", "blocks_door"}]
        if fixed_objects and observations["fixed_obstruction"]["value"] is False:
            make_unknown("fixed_obstruction", "objects에는 후보를 막는 고정 물체가 있으나 항목 판단은 차단 없음으로 서로 모순됨")
        entrance_objects = [o for o in inventory if o["category"] == "vehicle_entrance"
                            and o["affects_candidate"] is True and o["effect"] == "entrance_overlap"]
        if entrance_objects and observations["vehicle_entrance"]["value"] is False:
            make_unknown("vehicle_entrance", "objects에는 겹치는 차량 출입 동선이 있으나 항목 판단은 겹침 없음으로 서로 모순됨")
        fixed = observations["fixed_obstruction"]
        # Compatibility field now means structural blockage, never a parked vehicle.
        observations["curb_blocked"] = dict(fixed)
        for category in ("temporary_occupancy", "temporary_facility"):
            items = [o for o in inventory if o["category"] == category and o["affects_candidate"] is True]
            if items:
                observations[category] = {"value": True, "confidence": None,
                    "evidence": "; ".join(f"{o['name']} ({o['location']})" for o in items)}
            elif observations[category]["value"] is True:
                make_unknown(category, "후보에 영향을 주는 해당 물체가 objects 목록에서 확인되지 않음")
            elif observations[category]["value"] is None:
                pattern = VEHICLE if category == "temporary_occupancy" else TEMPORARY
                if pattern.search(scene):
                    notes.append(f"{FIELD_LABELS[category]}: 전체 장면에는 관련 물체가 있으나 후보 영향은 미확인")
        has_temporary = any(observations.get(k, {}).get("value") is True for k in ("temporary_occupancy", "temporary_facility"))
        for field in ("door_space", "passenger_path"):
            item = observations.get(field)
            if item and item["value"] is False and fixed["value"] is not True and FIXED.search(item["evidence"]):
                item["value"] = None
                item["evidence"] += " [고정 물체 관측과 불일치하여 고정 구조 불가 근거로 사용하지 않음]"
                notes.append(f"{FIELD_LABELS[field]}: 확인되지 않은 고정 물체를 이유로 듦 → 모름")
            if item and item["value"] is False and (has_temporary or VEHICLE.search(item["evidence"]) or TEMPORARY.search(item["evidence"])) and fixed["value"] is not True and not FIXED.search(item["evidence"]):
                item["value"] = None
                item["evidence"] += " [일시 점유·임시 시설과 상시 구조를 분리해야 하므로 미확인 처리]"
                notes.append(f"{FIELD_LABELS[field]}: 일시 점유만으로 상시 불가를 확정하지 않음 → 모름")
    return observations, notes


def scene_access_observations(scene):
    """Extract only the two explicitly requested, evidenced scene statements."""
    result = {}
    patterns = {
        "sidewalk": r"보도\s*:\s*(있음|없음|확인\s*불가)\s*[-—]\s*([^\n]+)",
        "fixed_obstruction": r"고정\s*접근\s*차단\s*:\s*(있음|없음|확인\s*불가)\s*[-—]\s*([^\n]+)",
    }
    for field, pattern in patterns.items():
        match = re.search(pattern, scene, re.I)
        if not match:
            continue
        status = re.sub(r"\s+", " ", match.group(1)).strip()
        value = True if status == "있음" else False if status == "없음" else None
        evidence = match.group(2).strip()
        if evidence:
            result[field] = {"value": value, "confidence": None, "evidence": evidence}
    return result


# ---------------------------------------------------------------------------
# Roadview access report: one short prompt (+ a second look for passable readings),
# one tolerant parser. Evaluation: docs/vlm-eval.md.
# The parser only extracts observations; photo_decision.judge_photo is the
# single place that turns observations into 가능/불가/판단 불가.

ROADVIEW_ITEMS = {
    # label: (choices, hint shown to the model)
    "보도": (("있음", "없음", "확인불가"),
             "빨간 원 뒤쪽, 연석 너머에 사람이 서서 기다릴 수 있는 보도가 있는지"),
    # One concrete, local question instead of "edge structure" + "is there a gap":
    # models answered 확인불가 for empty curbs and invented gaps in railings/hedges.
    "원뒤": (("보도바닥", "가로수", "기둥·볼라드", "금속난간", "펜스·벽", "화단·관목", "차량진입로", "확인불가"),
             "빨간 원 바로 뒤, 연석 너머 1m 안에 있는 것. 아무 구조물 없이 보도 바닥이 이어지면 보도바닥"),
    "규제선": (("없음", "흰색", "황색점선", "황색실선", "황색복선", "확인불가"),
               "빨간 원 쪽 도로 가장자리에 그어진 선. 중앙선과 차선은 제외"),
    "허용표지": (("없음", "있음", "확인불가"),
                 "황색 실선 구간의 시간·요일·차종별 정차 허용 표지판"),
}
_PASSABLE = {"보도바닥", "가로수", "기둥·볼라드"}      # a passenger steps onto the sidewalk (around a tree/post)
_BLOCKING = {"금속난간", "펜스·벽", "화단·관목"}       # continuous structure right behind the stopping point
_SYNONYMS = {
    "확인 불가": "확인불가", "모름": "확인불가", "불명": "확인불가",
    "보도 바닥": "보도바닥", "보도": "보도바닥", "보도블록": "보도바닥", "없음": "보도바닥",
    "금속 난간": "금속난간", "난간": "금속난간", "철제난간": "금속난간", "철제 난간": "금속난간",
    "펜스": "펜스·벽", "벽": "펜스·벽", "펜스/벽": "펜스·벽", "펜스, 벽": "펜스·벽", "울타리": "펜스·벽", "담장": "펜스·벽",
    "식재": "화단·관목", "화단": "화단·관목", "관목": "화단·관목", "연속식재": "화단·관목", "식재대": "화단·관목",
    "화단/관목": "화단·관목", "화단, 관목": "화단·관목", "잔디": "화단·관목",
    "나무": "가로수", "기둥": "기둥·볼라드", "볼라드": "기둥·볼라드", "전봇대": "기둥·볼라드", "가로등": "기둥·볼라드",
    "차량 진입로": "차량진입로", "진입로": "차량진입로", "주차장 입구": "차량진입로",
    "황색 실선": "황색실선", "황색 점선": "황색점선", "황색 복선": "황색복선",
}


def roadview_access_question(has_detail, requested_fields=None, note=None):
    """Short, neutral prompt. Choices list '없음' first and carry no worked examples,
    so a small model cannot simply echo a definition back."""
    requested = set(requested_fields or ())
    labels = ["보도", "원뒤"]
    if "curb_line" in requested:
        labels.append("규제선")
    if "stop_exception" in requested:
        labels.append("허용표지")
    images = ("첫 번째 사진은 차도에서 찍은 로드뷰이고, 두 번째 사진은 빨간 원 주변을 확대한 것입니다."
              if has_detail else "사진은 차도에서 찍은 로드뷰입니다.")
    lines = "\n".join(f"{label}={'/'.join(ROADVIEW_ITEMS[label][0])} | 근거=  ({ROADVIEW_ITEMS[label][1]})"
                      for label in labels)
    extra = f"\n추가 안내: {note.strip()}" if isinstance(note, str) and note.strip() else ""
    return f"""{images}
빨간 원은 프로그램이 표시한 승하차 후보 위치이며 실물이 아닙니다. 빨간 원은 차가 멈출 차도 가장자리, 즉 연석 바로 앞 차도 위에 찍혀 있고, 보도는 그 뒤쪽 연석 너머에 있습니다.
빨간 원 바로 앞 연석과 그 뒤 보도만 보세요. 반대편 도로는 보지 마세요.
주차·정차 중인 차량, 사람, 이동식 물건은 장소의 상태가 아니므로 무시하세요.
가려지거나 멀어서 확실하지 않으면 확인불가로 답하세요.{extra}

아래 각 줄의 보기 중 하나만 골라 같은 형식으로 답하세요. 근거에는 사진에서 실제로 본 것을 20자 안팎으로 쓰세요. 괄호 안 설명은 답에 쓰지 마세요.
{lines}"""


def _normalize_choice(raw, choices):
    value = re.sub(r"[*`\"'\[\]]", "", raw or "").strip().rstrip(".")
    if not value or "/" in value:      # copied the whole choice list
        return None
    mapped = _SYNONYMS.get(value)
    if mapped in choices:              # synonyms only map into this item's own choices
        value = mapped
    compact = value.replace(" ", "")
    for choice in choices:
        if compact == choice.replace(" ", "").replace("·", "") or value == choice:
            return choice
    for choice in choices:             # tolerate "금속난간 (일부)" etc.
        if compact.startswith(choice.replace("·", "")) or compact.startswith(choice):
            return choice
    return None


def parse_roadview_access_report(text, requested_fields):
    """Extract observations from the line format. Never decides the verdict."""
    clean = re.sub(r"[*#]", "", text or "")
    found = {}
    for label, (choices, _) in ROADVIEW_ITEMS.items():
        match = re.search(rf"(?:^|\n)\s*[-•]?\s*{label}\s*[=:]\s*([^|\n]*?)\s*(?:\|\s*근거\s*[=:]\s*([^\n]*))?\s*(?=\n|$)",
                          clean)
        if match:
            evidence = re.sub(r"\s*\((?:빨간 원|.{0,60}인지)\)\s*$", "", (match.group(2) or "").strip())
            found[label] = (_normalize_choice(match.group(1), choices), evidence)
        else:
            found[label] = (None, "")
    notes = [f"'{label}' 줄을 읽지 못해 확인불가로 처리" for label in ("보도", "원뒤")
             if found[label][0] is None and not re.search(rf"{label}\s*[=:]", clean)]

    def tri(choice):
        return True if choice == "있음" else False if choice == "없음" else None

    observations = {name: {"value": None, "confidence": None, "evidence": "이번 판독에서 묻지 않은 항목입니다."}
                    for name in PHOTO_FIELDS}
    sidewalk, sidewalk_ev = found["보도"]
    behind, behind_ev = found["원뒤"]
    observations["sidewalk"] = {"value": tri(sidewalk), "confidence": None, "evidence": sidewalk_ev}
    fixed = False if behind in _PASSABLE or behind == "차량진입로" else True if behind in _BLOCKING else None
    text_ev = f"원뒤 {behind}: {behind_ev}" if behind else behind_ev
    path_value = False if fixed is True else (True if fixed is False and behind != "차량진입로"
                                              and tri(sidewalk) is True else None)
    observations["fixed_obstruction"] = {"value": fixed, "confidence": None, "evidence": text_ev}
    observations["curb_blocked"] = dict(observations["fixed_obstruction"])
    observations["passenger_path"] = {"value": path_value, "confidence": None, "evidence": text_ev}
    observations["vehicle_entrance"] = {"value": None if behind in (None, "확인불가") else behind == "차량진입로",
                                        "confidence": None, "evidence": text_ev}

    requested = set(requested_fields or ())
    line_values = {"흰색": "white", "황색점선": "yellow_dashed", "황색실선": "yellow_solid",
                   "황색복선": "yellow_double", "없음": "none"}
    if "curb_line" in requested:
        choice, evidence = found["규제선"]
        observations["curb_line"] = {"value": line_values.get(choice), "confidence": None, "evidence": evidence}
    if "stop_exception" in requested:
        choice, evidence = found["허용표지"]
        observations["stop_exception"] = {"value": tri(choice), "confidence": None, "evidence": evidence}
    return observations, notes


# Second look, asked only when the first answer would make the place 가능.
# Wrong 가능 costs more than wrong 불가: widely spaced railing posts or a low wall
# topped by a railing were read as open paving in the first pass.
BARRIER_CHOICES = ("없음", "있음", "확인불가")


def barrier_check_question(has_detail):
    image = "두 번째(확대) 사진에서" if has_detail else "사진에서"
    return f"""{image} 빨간 원 바로 뒤를 보세요. 빨간 원은 프로그램이 표시한 위치이며 실물이 아닙니다.
빨간 원 바로 뒤 연석 위나 보도 가장자리를 따라, 사람의 통행을 막는 난간·울타리·벽(무릎 높이 이상)이 세워져 있습니까?
기둥 사이가 비어 보여도 가로대로 이어져 있으면 난간입니다. 가로수 한 그루, 전봇대, 볼라드 하나는 해당하지 않습니다. 주차된 차와 사람은 무시하세요.
아래 형식으로 한 줄만 답하세요.
난간=없음/있음/확인불가 | 근거=사진에서 본 것 20자 안팎"""


def parse_barrier_check(text):
    clean = re.sub(r"[*#]", "", text or "")
    match = re.search(r"난간\s*[=:]\s*([^|\n]*?)\s*(?:\|\s*근거\s*[=:]\s*([^\n]*))?\s*(?=\n|$)", clean)
    if not match:
        return None, ""
    return _normalize_choice(match.group(1), BARRIER_CHOICES), (match.group(2) or "").strip()


def apply_barrier_check(observations, choice, evidence):
    """A passable first reading stands only if the second look also sees no barrier.
    Any disagreement or non-answer means uncertain → held for a person (not 불가):
    the second look also flags nearby railings/fences that do not block this spot."""
    if choice == "없음":
        return None
    note = f"1차 판독은 통과 가능, 재확인 난간 {choice or '응답 없음'}({evidence}) → 판정 불일치, 판단 보류"
    for name in ("fixed_obstruction", "curb_blocked", "passenger_path"):
        observations[name] = {"value": None, "confidence": None,
                              "evidence": f"{observations[name]['evidence']}; {note}"}
    return note
