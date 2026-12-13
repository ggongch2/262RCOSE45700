"""정차 판독 설정: 결과 저장 위치, Qwen3.5 모델 경로. API 키는 pudo.config를 씁니다."""

import json
import os
from pathlib import Path

from ..config import ROOT, api_key  # noqa: F401  (roadview가 카카오 키를 읽음)

RUNTIME_DIR = ROOT / "runtime" / "vlm"     # 판독 기록·색인·진단 이미지·로그 (git 제외)

DEFAULT_MODEL_ID = "Qwen/Qwen3.5-9B"
DEFAULT_MODEL_PATH = ROOT / "models" / "Qwen3.5-9B"
MODEL_PATH_ENV = "PUDO_VLM_MODEL_PATH"


class ModelNotFoundError(FileNotFoundError):
    """로컬 모델 디렉터리가 없을 때. 자동 다운로드는 하지 않습니다."""


def resolve_model_path(cli_path=None, environ=None):
    """모델 경로 우선순위: CLI > 환경변수 PUDO_VLM_MODEL_PATH > 기본 경로(models/Qwen3.5-9B)."""
    environ = os.environ if environ is None else environ
    if cli_path:
        return Path(cli_path).expanduser().resolve()
    if environ.get(MODEL_PATH_ENV):
        return Path(environ[MODEL_PATH_ENV]).expanduser().resolve()
    return DEFAULT_MODEL_PATH


def require_model_dir(path):
    """모델 폴더와 config.json이 있는지만 확인합니다. 네트워크를 쓰지 않습니다."""
    path = Path(path)
    if not path.is_dir() or not (path / "config.json").is_file():
        raise ModelNotFoundError(f"Qwen3.5 모델을 찾을 수 없습니다: {path}. 모델을 먼저 다운로드하세요.")
    return path


def require_vision_model(path):
    """config.json에 이미지 입력부(vision_config)가 있는지 확인합니다."""
    path = require_model_dir(path)
    config = json.loads((Path(path) / "config.json").read_text(encoding="utf-8"))
    if "vision_config" not in config:
        raise ModelNotFoundError(f"이 모델에는 이미지 입력부(vision_config)가 없어 사진을 판독할 수 없습니다: {path}")
    return config
