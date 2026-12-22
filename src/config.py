"""Settings for the standalone Appearance Mini service."""
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class StreamCfg(Settings):
    """The decoder only receives managed local recordings."""
    id: str
    url: str
    is_file: Literal[True] = True
    realtime: Literal[False] = False
    loop: Literal[False] = False


class CvCfg(Settings):
    model_path: str = "models/detector.pt"
    detect_fps: float = Field(default=2.0, gt=0, le=60.0)
    input_size: int = Field(default=640, ge=64, le=1536)
    min_score: float = Field(default=0.35, ge=0.0, le=1.0)
    classes: list[str] = ["person", "car", "truck", "bus", "motorcycle", "bicycle"]
    track_max_age: int = Field(default=10, ge=1)
    track_min_hits: int = Field(default=2, ge=1)
    track_iou: float = Field(default=0.3, ge=0.0, le=1.0)


class ModelCfg(Settings):
    device: Literal["cpu", "cuda", "auto"] = "cuda"


class ClipCfg(Settings):
    window_seconds: float = Field(default=5.0, gt=0)
    stride_seconds: float = Field(default=4.0, gt=0)


class WebCfg(Settings):
    max_upload_bytes: int = Field(default=2 * 2**30, ge=2**20)


class IndexCfg(Settings):
    appearance_cache_ttl_seconds: int = Field(default=86_400, gt=0, le=2_147_483_647, strict=True)
    appearance_cache_max_bytes: int = Field(default=1_000_000_000, gt=0, le=9_223_372_036_854_775_807, strict=True)


class OnDemandCfg(Settings):
    threshold: float | None = Field(default=None, ge=-1, le=1)


class Config(Settings):
    cv: CvCfg = CvCfg()
    model: ModelCfg = ModelCfg()
    clips: ClipCfg = ClipCfg()
    web: WebCfg = WebCfg()
    index: IndexCfg = IndexCfg()
    on_demand: OnDemandCfg = OnDemandCfg()


def load(path: str | Path = "config.yaml") -> Config:
    return Config.model_validate(yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {})
