import importlib
from unittest.mock import patch

import torch
from transformers import AutoProcessor
from transformers.dynamic_module_utils import get_class_from_dynamic_module

MODEL_ID = "kakaocorp/kanana-1.5-v-3b-instruct"
REVISION = "2e00ef13ccec2e99459a8eada18a1bfd05bff44b"


def main():
    if not torch.cuda.is_available():
        raise RuntimeError("PyTorch에서 GPU를 사용할 수 없습니다.")

    print("GPU:", torch.cuda.get_device_name(0))

    processor = AutoProcessor.from_pretrained(
        MODEL_ID,
        revision=REVISION,
        trust_remote_code=True,
    )

    model_class = get_class_from_dynamic_module(
        "modeling.KananaVForConditionalGeneration",
        MODEL_ID,
        revision=REVISION,
    )

    module = importlib.import_module(model_class.__module__)
    vision_class = module.CustomQwen2VLVE
    original_loader = vision_class._from_config

    def load_vision_eager(config, **kwargs):
        kwargs["attn_implementation"] = "eager"
        return original_loader(config, **kwargs)

    print("T4용 일반 연산 방식으로 모델 로딩 중...")

    with patch.object(
        vision_class,
        "_from_config",
        side_effect=load_vision_eager,
    ):
        model = model_class.from_pretrained(
            MODEL_ID,
            revision=REVISION,
            torch_dtype=torch.float16,
            attn_implementation="eager",
            device_map={"": 0},
        )

    model.eval()
    print("모델 로딩 성공!")
    print("사용 장치:", next(model.parameters()).device)


if __name__ == "__main__":
    main()
