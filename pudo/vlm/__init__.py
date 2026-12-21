"""정차 판독 (선택 기능): 카카오 로드뷰 캡처 → Qwen3.5 4bit 판독(생각 끔) → Python 판정.

`python -m pudo serve --vlm`일 때만 불러옵니다. 이 기능 없이 실행하면 torch·transformers·playwright가 필요 없습니다.
결과는 저장소 runtime/vlm/ 아래에 저장합니다 (git 제외).
"""
