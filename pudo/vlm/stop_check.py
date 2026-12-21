"""정차 판독 (순서형): 보도 → 고정 장애물 → 주차장 입구 → 연석 앞 차선.

보도에 점을 찍지 않습니다. 지도로 계산한 판독 범위 밖을 어둡게 처리한 사진을 씁니다 (선은 그리지 않음). 카카오 후보 마커는 사진에서 숨깁니다.
장애물은 '연석에 붙어 이어진 시설이 승객을 막는가'만 묻습니다 (pudo). 정차와 상관없는 보도 뒤 건물 쪽 시설의
위치를 모델에게 따로 분류시키지 않습니다. 생각을 끄면 보도 뒤 화단·벽을 blocking으로 잘못 골랐음 (P0453).
모델은 한 번 호출(pudo: 생각 끔)로 먼저 scene(밝은 범위에 보이는 물체 나열)을 쓰고 네 항목을 순서대로 답하며,
판정은 Python이 이 순서대로 합니다. 생각을 끄면 근거에 질문의 단서 목록을 받아 적고 차단기를 놓쳤음 (P0740).

  1. 보도가 없으면 → 불가
  2. 연석에 붙어 이어진, 사람이 넘을 수 없는 고정 장애물(관목·화단 띠·난간·펜스·벽·가드레일)이 있고 개구부가 없으면 → 불가
     띄엄띄엄 선 가로수·기둥·볼라드, 보도 뒤 건물 쪽 화단·벽·난간, 사람·차량·콘은 장애물이 아님 (보지 않음)
  3. 후보 앞이 주차장·건물 차량 출입구면 → 불가
  4. 연석 앞 황색 실선·복선이면 → 불가 (점선·선 없음은 통과). 노란 칠은 Python 색 측정을 우선
  가려져 확인 못 한 항목이 있으면 → 판단 불가. 불가 사유가 하나라도 있으면 불가가 우선
"""
from .photo_decision import IMPOSSIBLE, POSSIBLE, UNDECIDABLE
from .vlm_policy import CURB_LINES, AssessmentError, VLMError, _bool_or_none, _enum, _evidence, extract_json_object

CHECK_VERSION = "pudo-stop-check.v4"   # v2: 장애물을 연석에 붙은 시설 하나로 물음, v3: 맨 앞 scene(보이는 물체 나열), v4: 이동식 차단대는 고정 장애물 아님
DECISION_VERSION = "pudo-stop-decision.v1"
SIDEWALK_VALUES = {"present", "absent", "not_visible"}
BARRIER_KO = {"metal_railing": "금속 난간", "fence": "펜스", "wall": "벽", "planter": "화단(관목 띠)",
              "guardrail": "가드레일", "other_fixed": "고정 시설", "none": "없음"}
# 종류별 질문 항목 → 판정에 쓰는 장애물 종류
BARRIER_ITEMS = {"hedge_strip": "planter", "railing_fence": "fence", "wall": "wall", "guardrail": "guardrail"}
BARRIER_ITEM_KO = {"hedge_strip": "관목·화단 띠", "railing_fence": "난간·펜스", "wall": "벽·담장", "guardrail": "가드레일"}
POSITIONS = {"blocking", "behind_sidewalk", "none", "not_visible"}
LINE_KO = {"white": "흰색 선", "yellow_dashed": "황색 점선", "yellow_solid": "황색 실선",
           "yellow_double": "황색 복선", "none": "규제선 없음", None: "확인 못함"}
LABELS = {"sidewalk": "1. 보도", "barrier": "2. 연석에 붙은 고정 장애물", "parking_entrance": "3. 주차장 입구",
          "curb_line": "4. 연석 앞 차선"}
SCOPE = "후보 정면 판독 범위(밝게 남긴 부분)의 사진 관측만 판정. GIS 거리·구역 판정이나 최종 운영 승인을 대체하지 않음"


def stop_question():
    return """이 사진은 카카오 로드뷰를 후보 도로변 정면(도로에 수직인 방향)으로 캡처한 것입니다.
사진에서 밝게 남겨 둔 부분이 판독 범위이고, 그 바깥은 일부러 어둡게 처리했습니다.
밝은 부분에 보이는 '가까운 차도 → 연석 → 보도' 부분만 보고 답하세요.
어두운 부분, 반대편 도로, 멀리 작게 보이는 것은 판단에 쓰지 마세요.

아래 순서대로 확인하세요.

0. scene (먼저 보기): 다른 항목을 답하기 전에, 밝은 범위에 실제로 보이는 물체와 바닥을 가까운 것부터 짧게 나열하세요.
   예: "아스팔트 차도, 연석, 회색 타일 보도, 가로수 1그루" / "아스팔트 진입로, 주차 차단기, 정산 부스, 라바콘"
   질문에 나온 단어를 옮기지 말고, 사진에 보이는 것만 적으세요. 아래 1~5는 이 목록을 보고 답하세요.

1. sidewalk (보도): 밝은 범위에서 차도 다음에 사람이 서서 걸을 수 있는 보도 바닥(타일·포장면)이 있는가?
   present = 있음
   absent = 차도 옆이 바로 벽·건물·화단·비탈 등이라 사람이 설 보도가 없음
   not_visible = 주차 차량 등에 가려 확인할 수 없음 (가려진 것은 absent가 아닙니다)

2. barrier (연석에 붙은 고정 장애물): 정차에서는 차에서 내린 사람이 연석을 넘자마자 보도 바닥에 올라설 수 있는지만 봅니다.
   연석 바로 위(보도 쪽으로 약 1m 안)에, 사람이 넘을 수 없는 시설이 연석을 따라 이어져 있는지만 확인하세요.
   대상 시설(type): hedge_strip = 낮은 관목·화단·풀 띠, railing_fence = 금속 난간·펜스, wall = 벽·담장·화단 벽, guardrail = 가드레일
   value:
     true  = 그런 시설이 연석에 붙어 이어져 있어, 연석을 넘자마자 보도 바닥을 디딜 수 없음
     false = 연석을 넘으면 바로 보도 바닥(타일·포장면)을 디딜 수 있음
     null  = 연석 바로 위가 차량 등에 가려 확인할 수 없음
   보도 바닥을 지나 그 뒤(건물 쪽)에 있는 화단·벽·난간·계단은 정차와 상관없으니 보지 마세요. 그런 것만 있으면 false입니다.
   띄엄띄엄 선 가로수·가로등·표지 기둥·볼라드는 사이로 지나갈 수 있으므로 장애물이 아닙니다.
   땅에 박혀 고정된 시설만 대상입니다. 옮길 수 있는 것은 장애물이 아닙니다 (일시적인 것):
     사람·차량, 라바콘, 이동식 바리케이드(노란색-검은색 A형 차단대, '진입금지'·'주차금지' 표지대), 입간판, 화분, 적재물.
     이런 것만 있으면 value는 false이고, temporary_occupancy에 적으세요.
   type = value가 true일 때 그 시설 종류 (hedge_strip | railing_fence | wall | guardrail), 아니면 none
   opening (개구부) = value가 true일 때만 답하고, 아니면 null.
     개구부는 막는 시설 자체가 끊기고, 그 자리로 보도 포장면이 연석까지 이어져 사람이 걸어 들어갈 수 있는 길입니다.
     true  = 밝은 범위 가운데 근처에 그런 끊긴 길(통로·출입구)이 보임
     false = 막는 시설이 밝은 범위 가운데를 지나 끊김 없이 이어짐
     null  = 차량 등에 가려 확인할 수 없음
     가로수 줄기 사이, 기둥 사이, 낮은 관목 위로 넘어갈 수 있는 곳은 개구부가 아닙니다.
     evidence에는 끊긴 곳이 어디인지(또는 어디서 어디까지 끊김 없이 이어지는지) 적으세요.

3. parking_entrance (주차장 입구): 밝은 범위 가운데 근처 보도가 주차장·건물·차고로 들어가는 차량 출입구(진출입로)인가?
   단서: 차단기, 주차 정산 부스, '입구'·'출구'·'IN'·'OUT'·'P' 표시, 건물로 들어가거나 내려가는 경사로,
         보도 턱을 낮춘 넓은 차량 통로, 진출입로 양옆의 줄무늬 경계석
   value = true(출입구임) / false(아님). 위 단서가 보이지 않으면 false로 답하세요.

4. curb_line (연석 앞 차선): 연석 바로 앞 도로 가장자리 선을 사진 왼쪽 끝부터 오른쪽 끝까지 따라가며 판단하세요.
   칠해진 구간과 빈 구간이 번갈아 나오면 yellow_dashed, 끊김 없이 이어지면 yellow_solid, 두 줄이면 yellow_double,
   흰 선이면 white, 선이 없으면 none, 도로 가장자리가 가려져 안 보이면 null

5. temporary_occupancy (참고): 밝은 범위의 연석 앞·위에 주차 차량·사람·적재물·라바콘·이동식 바리케이드가 있으면 true, 없으면 false

각 항목의 evidence에는 사진에서 실제로 본 것을 한국어 한두 문장으로 적고, 그 관찰에 맞게 값을 정하세요.
evidence에 이 질문의 단서 목록(예: '차단기, 주차 정산 부스, 입구 표시…')을 그대로 되풀이하지 마세요. 본 물체의 이름을 쓰세요.
다른 설명 없이 아래 키 순서의 JSON 하나만 출력하세요.
{"scene": {"objects": "..."},
 "sidewalk": {"evidence": "...", "value": "present | absent | not_visible"},
 "barrier": {"evidence": "...", "value": "true | false | null",
             "type": "hedge_strip | railing_fence | wall | guardrail | none",
             "opening": {"evidence": "...", "value": "true | false | null"}},
 "parking_entrance": {"evidence": "...", "value": "true | false"},
 "curb_line": {"evidence": "...", "value": "..."},
 "temporary_occupancy": {"evidence": "...", "value": "true | false"}}"""


def _item(data, name):
    item = data.get(name)
    if not isinstance(item, dict) or "value" not in item:
        raise AssessmentError(f"{name}: value와 evidence가 있는 객체가 필요합니다.")
    return item


def _norm(value):
    return value.strip().lower().replace(" ", "_").replace("-", "_") if isinstance(value, str) else value


# 질문에서 개구부가 아니라고 한 경우를 모델이 근거에 쓰면 개구부로 받지 않음 (P0943: "관목 사이와 가로수 줄기 사이")
NOT_OPENING_WORDS = ("관목 사이", "줄기 사이", "가로수 사이", "나무 사이", "기둥 사이", "넘어")
# 장애물 근거에 이어진 시설을 뜻하는 말이 없고 가로수·나무만 나오면 장애물 아님 (띄엄띄엄 선 가로수는 사이로 지나감)
CONTINUOUS_WORDS = ("관목", "화단", "풀 띠", "덤불", "난간", "펜스", "울타리", "벽", "담장", "가드레일")
TREE_WORDS = ("가로수", "나무")
MOVABLE_WORDS = ("이동식", "라바콘", "A형", "a형", "바리케이드", "입간판", "화분")


def _parse_barrier(block):
    """연석에 붙은 장애물 답 → 요약 {value, type, blocking, opening, evidence, items}. 판정은 요약값으로."""
    if not isinstance(block, dict):
        raise AssessmentError("barrier: value와 evidence가 있는 객체가 필요합니다.")
    if "value" not in block:   # value를 빠뜨리고 type만 쓴 경우 (P1228): 시설 종류가 있으면 막음, none이면 없음
        guess = _norm(block.get("type"))
        guess = {"hedge": "hedge_strip", "planter": "hedge_strip", "railing": "railing_fence", "fence": "railing_fence"}.get(guess, guess)
        if guess in BARRIER_ITEMS:
            block = {**block, "value": True}
        elif guess == "none":
            block = {**block, "value": False}
        else:
            raise AssessmentError("barrier: value와 evidence가 있는 객체가 필요합니다.")
    value = block["value"]
    if isinstance(value, str) and _norm(value) in POSITIONS:          # 혹시 예전 위치 답을 쓴 경우
        value = {"blocking": True, "behind_sidewalk": False, "none": False, "not_visible": None}[_norm(value)]
    value = _bool_or_none(value, "barrier.value", AssessmentError)
    evidence = _evidence(block.get("evidence"), "barrier.evidence", AssessmentError)
    key = _norm(block.get("type"))
    key = {"hedge": "hedge_strip", "planter": "hedge_strip", "railing": "railing_fence", "fence": "railing_fence"}.get(key, key)
    blocking = [key] if value is True and key in BARRIER_ITEMS else []
    kind = BARRIER_ITEMS[key] if blocking else ("other_fixed" if value is True else "none")
    opening = block.get("opening")
    opening_evidence = ""
    if isinstance(opening, dict):
        opening_evidence = _evidence(opening.get("evidence"), "barrier.opening.evidence", AssessmentError, required=False)
        opening = opening.get("value")
    opening = _bool_or_none(opening, "barrier.opening", AssessmentError)
    movable = value is True and any(word in evidence for word in MOVABLE_WORDS)
    if movable:   # 모델이 스스로 '이동식'이라 쓴 시설은 고정 장애물이 아님 → 통과, 일시 점유로 기록
        value, blocking, kind, opening = False, [], "none", None
    trees_only = (value is True and any(w in evidence for w in TREE_WORDS)
                  and not any(w in evidence for w in CONTINUOUS_WORDS))
    if trees_only:   # 가로수만 있으면 사이로 지나갈 수 있음 → 장애물 아님
        value, blocking, kind, opening = False, [], "none", None
    opening_rejected = value is True and opening is True and any(w in opening_evidence for w in NOT_OPENING_WORDS)
    if opening_rejected:
        opening = False
        opening_evidence += " (관목·가로수·기둥 사이나 넘어가는 곳은 개구부로 보지 않음)"
    if value is True and opening_evidence:
        evidence += f" / 개구부: {opening_evidence}"
    return {"value": value, "type": kind, "blocking": blocking, "opening": opening, "movable": movable, "trees_only": trees_only, "opening_rejected": opening_rejected,
            "opening_evidence": opening_evidence, "evidence": evidence, "items": {}}


def parse_stop_check(text):
    """모델 응답 검증 → 정규화된 관측값. 실패하면 AssessmentError."""
    try:
        data = extract_json_object(text)
    except VLMError as error:
        raise AssessmentError(f"판독 응답 형식 오류: {error}") from None
    result = {"version": CHECK_VERSION}
    scene = data.get("scene")
    objects = scene.get("objects") if isinstance(scene, dict) else scene
    if isinstance(objects, list):   # 모델이 목록으로 답하는 경우
        objects = ", ".join(str(item).strip() for item in objects if str(item).strip())
    result["scene"] = {"objects": objects.strip() if isinstance(objects, str) else ""}   # 판정에는 쓰지 않음 (근거 기록)

    def sidewalk():
        item = _item(data, "sidewalk")
        value = _norm(item["value"])
        value = {"true": "present", "false": "absent", "null": "not_visible", None: "not_visible",
                 "occluded": "not_visible", "visible": "present"}.get(value, value)
        if value is True:
            value = "present"
        elif value is False:
            value = "absent"
        if value not in SIDEWALK_VALUES:
            raise AssessmentError("sidewalk.value: present/absent/not_visible 중 하나가 필요합니다.")
        return {"value": value, "evidence": _evidence(item.get("evidence"), "sidewalk.evidence", AssessmentError)}

    def parking():
        item = _item(data, "parking_entrance")
        return {"value": _bool_or_none(item["value"], "parking_entrance.value", AssessmentError),
                "evidence": _evidence(item.get("evidence"), "parking_entrance.evidence", AssessmentError)}

    def curb_line():
        item = _item(data, "curb_line")
        line = _norm(item["value"])
        if line in {"unknown", "not_visible", "null"}:
            line = None
        return {"value": _enum(line, CURB_LINES, "curb_line.value"),
                "evidence": _evidence(item.get("evidence"), "curb_line.evidence", AssessmentError)}

    # 항목 하나의 형식이 틀려도 나머지로 판정 (P1228: barrier.value를 빠뜨려 주차장 입구까지 버려짐). 틀린 항목은 미확인
    errors = {}
    parts = {"sidewalk": sidewalk, "barrier": lambda: _parse_barrier(data.get("barrier")),
             "parking_entrance": parking, "curb_line": curb_line}
    for field, parse in parts.items():
        try:
            result[field] = parse()
        except AssessmentError as error:
            errors[field] = str(error)
            result[field] = {"value": None, "evidence": "", "error": str(error)}
            if field == "barrier":
                result[field].update({"type": "none", "blocking": [], "opening": None, "items": {}})
    if len(errors) == len(parts):
        raise AssessmentError(next(iter(errors.values())))
    if errors:
        result["parse_errors"] = errors

    item = data.get("temporary_occupancy")
    if isinstance(item, dict):
        result["temporary_occupancy"] = {
            "value": _bool_or_none(item.get("value"), "temporary_occupancy.value", AssessmentError),
            "evidence": _evidence(item.get("evidence"), "temporary_occupancy.evidence", AssessmentError, required=False)}
    return result


def _josa(word, with_final, without_final):
    code = ord(word[-1]) - 0xAC00 if word else -1
    return with_final if 0 <= code <= 11171 and code % 28 else without_final


def decide_stop(check, *, curb_line_required=True):
    """순서대로 판정: 1 보도 → 2 고정 장애물 → 3 주차장 입구 → 4 차선. 불가 사유는 앞 순서가 먼저 나옴."""
    fails, unverified, notes, conditions = [], [], [], []

    def add(field, value_text, status, reason=None, note=None):
        evidence = check[field]["evidence"]
        conditions.append({"field": field, "label": LABELS[field], "value": value_text, "status": status,
                           "evidence": evidence})
        entry = {"field": field, "label": LABELS[field], "reason": reason, "evidence": evidence}
        if status == "fail":
            fails.append(entry)
        elif status == "unknown":
            unverified.append(entry)
        if note:
            notes.append({"field": field, "label": LABELS[field], "note": note, "evidence": evidence})

    def broken(field):
        error = check[field].get("error")
        if error:
            add(field, "응답 형식 오류", "unknown", f"모델 답 형식이 틀려 확인하지 못함 ({error})")
        return bool(error)

    sidewalk = check["sidewalk"]["value"]
    if broken("sidewalk"):
        pass
    elif sidewalk == "absent":
        add("sidewalk", "없음", "fail", "후보 앞에 사람이 설 수 있는 보도가 없음")
    elif sidewalk == "not_visible":
        add("sidewalk", "확인 못함", "unknown", "보도가 차량 등에 가려 있는지 확인하지 못함 (보도 없음과 다름)")
    else:
        add("sidewalk", "있음", "pass")

    barrier = check["barrier"]
    name = BARRIER_KO.get(barrier["type"], barrier["type"])
    if len(barrier.get("blocking") or []) > 1:
        name = "·".join(BARRIER_ITEM_KO[k] for k in barrier["blocking"])
    if broken("barrier"):
        pass
    elif barrier["value"] is None:
        add("barrier", "확인 못함", "unknown", "연석 바로 위가 가려져 고정 장애물이 있는지 확인하지 못함")
    elif barrier["value"] is False and barrier.get("trees_only"):
        add("barrier", "가로수만 있음", "pass",
            note="연석 위에 가로수만 있어 사이로 지나갈 수 있으므로 장애물로 보지 않음")
    elif barrier["value"] is False and barrier.get("movable"):
        add("barrier", "이동식 시설만 있음", "pass",
            note="연석 위 시설이 이동식(바리케이드·콘 등)이라 고정 장애물로 보지 않음. 현장 상태 확인 필요")
    elif barrier["value"] is False:
        add("barrier", "없음", "pass")
    elif barrier["opening"] is False:
        add("barrier", f"{name} · 개구부 없음", "fail",
            f"연석에 붙어 {name}{_josa(name, '이', '가')} 이어져 있고 사람이 지나갈 개구부가 없음")
    elif barrier["opening"] is True:
        add("barrier", f"{name} · 개구부 있음", "pass",
            note=f"{name}{_josa(name, '이', '가')} 있지만 후보 앞에 사람이 지나갈 개구부가 있어 막히지 않음")
    else:
        add("barrier", f"{name} · 개구부 확인 못함", "unknown",
            f"연석에 붙은 {name}에 사람이 지나갈 개구부가 있는지 확인하지 못함")

    entrance = check["parking_entrance"]["value"]
    if broken("parking_entrance"):
        pass
    elif entrance is True:
        add("parking_entrance", "출입구", "fail", "후보 앞이 주차장·건물 차량 출입구임")
    else:   # 출입구 단서가 보이지 않으면 '아님' (null도 아님으로 처리)
        add("parking_entrance", "아님", "pass")

    line = check["curb_line"]["value"]
    if broken("curb_line"):
        pass
    elif line == "yellow_solid":
        add("curb_line", LINE_KO[line], "fail", "연석 앞에 황색 실선이 있음 (주정차 금지)")
    elif line == "yellow_double":
        add("curb_line", LINE_KO[line], "fail", "연석 앞에 황색 복선이 있음 (정차·주차 금지)")
    elif line is None and curb_line_required:
        add("curb_line", "확인 못함", "unknown", "연석 앞 차선이 가려져 확인하지 못함")
    elif line is None:
        add("curb_line", "확인 못함 (GIS 자료 사용)", "pass", note="사진에서 차선을 확인하지 못했으나 GIS 규제선 자료로 판정함")
    else:
        add("curb_line", LINE_KO[line], "pass")

    scene = []
    occ = check.get("temporary_occupancy") or {}
    if occ.get("value") is True:
        scene.append({"field": "temporary_occupancy", "label": "촬영 당시 일시 점유",
                      "note": "주차 차량·사람·적재물은 정차 불가 사유가 아님. 현재 상태 확인 필요",
                      "evidence": occ.get("evidence", "")})

    if fails:
        verdict, reason = IMPOSSIBLE, "불가: " + fails[0]["reason"]
    elif unverified:
        verdict = UNDECIDABLE
        reason = ("판단 불가: " + unverified[0]["reason"]) if len(unverified) == 1 else (
            f"판단 불가: 조건 {len(unverified)}개를 확인하지 못함 — " + "; ".join(u["reason"] for u in unverified))
    else:
        verdict = POSSIBLE
        reason = "가능: 후보 앞 보도가 있고 연석에 붙은 고정 장애물·주차장 입구·황색 실선/복선이 없음"
    return {"version": DECISION_VERSION, "verdict": verdict, "reason": reason, "fail_reasons": fails,
            "unverified": unverified, "notes": notes, "scene_conditions": scene, "conditions": conditions,
            "scope": SCOPE}
