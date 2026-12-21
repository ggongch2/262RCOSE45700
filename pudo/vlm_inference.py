"""One-pass roadview/photo access report: image(s) -> labeled lines -> observations."""
import io
import json

from .vlm_policy import (VLMError, apply_barrier_check, barrier_check_question, parse_barrier_check,
                         parse_roadview_access_report, roadview_access_question)


def target_crop(image, capture):
    # Prefer the zoomed second capture (real detail from the panorama) over
    # cropping the already downscaled front view.
    detail = (capture or {}).get("detail_image")
    if isinstance(detail, (bytes, bytearray)) and detail:
        from PIL import Image
        try:
            with Image.open(io.BytesIO(detail)) as opened:
                zoomed = opened.convert("RGB")
        except OSError:
            zoomed = None
        if zoomed is not None:
            zoomed.thumbnail((960, 960))
            return zoomed

    point = (capture or {}).get("target_pixel")

    if not isinstance(point, dict):
        return None

    try:
        x = (
            float(point["x"])
            * image.width
            / float(point["width"])
        )
        y = (
            float(point["y"])
            * image.height
            / float(point["height"])
        )
    except (KeyError, ValueError, TypeError, ZeroDivisionError):
        return None

    if not (0 <= x < image.width and 0 <= y < image.height):
        return None

    width = image.width * 0.65
    height = image.height * 0.7

    left = max(
        0,
        min(image.width - width, x - width / 2),
    )
    top = max(
        0,
        min(image.height - height, y - height / 2),
    )

    crop = image.crop((
        int(left),
        int(top),
        int(left + width),
        int(top + height),
    ))
    crop.thumbnail((720, 720))

    return crop


def _generate_remote(runner, images, question, max_new_tokens):
    import base64
    import urllib.error
    import urllib.request

    content = []
    for img in images:
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        content.append({"type": "image_url", "image_url": {
            "url": "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()}})
    content.append({"type": "text", "text": question})
    body = {"temperature": 0, "max_tokens": max_new_tokens,
            "chat_template_kwargs": {"enable_thinking": False},
            "messages": [{"role": "user", "content": content}]}
    request = urllib.request.Request(runner.url + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            payload = json.loads(response.read())
        return payload["choices"][0]["message"]["content"]
    except (urllib.error.URLError, TimeoutError, OSError, KeyError, IndexError, ValueError) as error:
        raise VLMError(f"VLM 서버 응답 실패 ({type(error).__name__}). PUDO_VLM_LLAMA_URL 서버를 확인하세요.") from None


def generate(runner, images, question, max_new_tokens):
    if getattr(runner, "url", None):
        return _generate_remote(runner, images, question, max_new_tokens)
    import torch

    # Same conversation layout as the official Kanana example: images first, then the question.
    batch = [{
        "image": images,
        "conv": [
            {"role": "user", "content": " ".join(["<image>"] * len(images))},
            {"role": "user", "content": question},
        ],
    }]
    inputs = runner.processor.batch_encode_collate(
        batch, padding_side="left", add_generation_prompt=True, max_length=8192)
    inputs = {
        key: value.to(device=runner.model.device,
                      dtype=torch.float16 if value.is_floating_point() else value.dtype)
        if isinstance(value, torch.Tensor) else value
        for key, value in inputs.items()
    }
    with torch.inference_mode(), torch.autocast("cuda", dtype=torch.float16):
        generated = runner.model.generate(
            **inputs, max_new_tokens=max_new_tokens, do_sample=False, num_beams=1)
    return runner.processor.tokenizer.batch_decode(generated, skip_special_tokens=True)[0]


def analyze_scene(runner, image_bytes, target, capture=None, requested_fields=None):
    """Ask once and parse observations; photo_decision.judge_photo makes the verdict."""
    import torch
    from PIL import Image, ImageOps, UnidentifiedImageError

    if not requested_fields:
        raise VLMError("판독할 사진 항목이 지정되지 않았습니다.")
    try:
        with Image.open(io.BytesIO(image_bytes)) as opened:
            if opened.format not in {"PNG", "JPEG", "WEBP"} or opened.width * opened.height > 16_000_000:
                raise VLMError("PNG/JPEG/WebP, 1600만 화소 이하 이미지가 필요합니다.")
            image = ImageOps.exif_transpose(opened).convert("RGB")
    except (UnidentifiedImageError, OSError, Image.DecompressionBombError):
        raise VLMError("이미지 파일을 읽을 수 없습니다.") from None

    detail = target_crop(image, capture)
    image.thumbnail((960, 960))

    runner._load()
    runner.model.to(dtype=torch.float16)   # T4: keep every sub-module in FP16

    # Roadview captures carry their own geometry (red circle on the ground), so the
    # free-text target is only passed for user-uploaded photos.
    images = [image, detail] if detail else [image]
    report = generate(
        runner, images,
        roadview_access_question(detail is not None, requested_fields, note=None if capture else target),
        320)
    observations, notes = parse_roadview_access_report(report, requested_fields)
    second_look = None
    passable = (observations["sidewalk"]["value"] is True and observations["fixed_obstruction"]["value"] is False
                and observations["vehicle_entrance"]["value"] is not True)
    if passable:
        second_look = generate(runner, images, barrier_check_question(detail is not None), 80)
        note = apply_barrier_check(observations, *parse_barrier_check(second_look))
        if note:
            notes.append(note)
    raw = json.dumps({
        "report_type": "vlm-observations.v8",
        "scene_observation": report,
        "barrier_check": second_look,
        "structured_response": None,
        "quality_notes": notes,
        "objects": [],
        "format_retry_count": 0,
        "used_target_crop": detail is not None,
        "requested_fields": list(requested_fields),
    }, ensure_ascii=False)
    return observations, raw
