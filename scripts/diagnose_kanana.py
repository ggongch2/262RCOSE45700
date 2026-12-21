"""Compare full-scene, foreground crop and blank controls; never apply GIS results."""
import argparse
import hashlib
import io
import json
from datetime import datetime, timezone


def main():
    parser = argparse.ArgumentParser(description="Kanana 실제 이미지 인식 비교 (GIS 판정 변경 없음)")
    parser.add_argument("--candidate", default="P1131")
    args = parser.parse_args()

    import torch
    from PIL import Image
    from pudo.config import DATA_DIR
    from pudo.roadview import KakaoRoadview
    from pudo.photo_session import KananaRunner, MODEL_ID, REVISION

    features = json.loads((DATA_DIR / "candidates_v1.geojson").read_text())["features"]
    feature = next((f for f in features if f["properties"]["id"] == args.candidate), None)
    if feature is None:
        raise SystemExit("후보 ID가 없습니다.")
    candidate = {"id": args.candidate, "coordinates": feature["geometry"]["coordinates"],
                 "heading": feature["properties"]["heading"]}
    print("로드뷰 장면 확보 중…", flush=True)
    image_bytes, capture = KakaoRoadview()(candidate)
    with Image.open(io.BytesIO(image_bytes)) as opened:
        full = opened.convert("RGB")
    width, height = full.size
    foreground = full.crop((0, int(height * 0.45), width, height))
    blank = Image.new("RGB", full.size, (128, 128, 128))
    runner = KananaRunner()
    runner._load()
    runner.model.to(dtype=torch.float16)

    general = (
        "이 사진에서 실제로 보이는 도로와 보도 주변 물체 및 노면 선을 한국어로 묘사하세요. "
        "색상과 형태를 구체적으로 쓰고, 확인할 수 없는 것은 확인 불가라고 쓰세요. "
        "법규나 정차 가능 여부는 판단하지 말고 네 문장 이내로 답하세요."
    )
    boundary = (
        "이 사진의 화면 앞쪽 도로 가장자리와 보도 사이를 살펴보세요. "
        "1. 물리적 차단물은 무엇이 보이나요? 없으면 없다고, 확인이 안 되면 확인 불가라고 답하세요. "
        "2. 도로 가장자리 선의 색과 형태는 무엇인가요? 실선·점선·복선·없음·확인 불가를 구분하세요. "
        "각 답에 실제로 보이는 위치와 모양을 짧게 설명하세요. 후보 마커와의 대응이나 정확한 거리는 판단하지 마세요."
    )
    cases = [("full_description", full, general), ("full_boundary", full, boundary),
             ("foreground_crop_boundary", foreground, boundary), ("blank_control", blank, boundary)]
    report = {"candidate": candidate, "capture": capture, "model": MODEL_ID, "revision": REVISION,
              "image_sha256": hashlib.sha256(image_bytes).hexdigest(), "cases": []}
    for name, image, question in cases:
        print(f"\n=== {name} ===", flush=True)
        batch = [{"image": [image], "conv": [{"role": "user", "content": "<image>"},
                                              {"role": "user", "content": question}]}]
        inputs = runner.processor.batch_encode_collate(
            batch, padding_side="left", add_generation_prompt=True, max_length=4096)
        inputs = {k: v.to(device=runner.model.device,
                          dtype=torch.float16 if v.is_floating_point() else v.dtype)
                  if isinstance(v, torch.Tensor) else v for k, v in inputs.items()}
        pixels = inputs.get("pixel_values")
        info = {"case": name, "image_size": list(image.size),
                "pixel_shape": list(pixels.shape) if isinstance(pixels, torch.Tensor) else None,
                "pixel_dtype": str(pixels.dtype) if isinstance(pixels, torch.Tensor) else None}
        if not isinstance(pixels, torch.Tensor) or pixels.numel() == 0:
            raise RuntimeError("실제 이미지 텐서가 모델 입력에 없습니다.")
        with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
            output = runner.model.generate(**inputs, max_new_tokens=384, do_sample=False, num_beams=1)
        answer = runner.processor.tokenizer.batch_decode(output, skip_special_tokens=True)[0]
        info["response"] = answer
        print("이미지 입력:", info["pixel_shape"], info["pixel_dtype"], flush=True)
        print(answer, flush=True)
        report["cases"].append(info)
        del inputs, output
    directory = DATA_DIR / "vlm" / "diagnostics"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    path = directory / f"kanana-{stamp}.json"
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2))
    print("\n진단 결과 저장:", path, flush=True)
    print("전면 확대 영역은 인식 확인용이며 GIS 후보 대응이나 거리 측정을 보장하지 않습니다.")


if __name__ == "__main__":
    main()
