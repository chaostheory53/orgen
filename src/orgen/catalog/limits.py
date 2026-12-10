"""Reference limits that the catalogue does not publish, each with its source and check date."""
from __future__ import annotations

from datetime import date

from pydantic import BaseModel

CHECKED = date(2026, 12, 10)


class RefLimits(BaseModel):
    images: int | None = None
    videos: int | None = None
    audios: int | None = None
    total: int | None = None
    video_s: tuple[float, float] | None = None
    video_total_s: float | None = None
    fps: tuple[float, float] | None = None
    side: tuple[int, int] | None = None
    video_mb: float | None = None
    src: str
    checked: date = CHECKED


REF_LIMITS: dict[str, RefLimits] = {
    "bytedance/seedance-2.5": RefLimits(images=30, videos=10, audios=10, total=50, video_s=(1.8, 30.2),
                                        video_total_s=30.2, fps=(24, 60), side=(300, 6000), video_mb=200,
                                        src="ByteDance / fal"),
    "bytedance/seedance-2.0": RefLimits(images=9, videos=3, audios=3, total=12, video_s=(2, 15), video_total_s=15,
                                        fps=(24, 60), side=(300, 6000), video_mb=50, src="ByteDance 2.0 docs"),
    "alibaba/happywan": RefLimits(total=50, src="OpenRouter model description"),
    "black-forest-labs/flux-3-1-video": RefLimits(total=8, src="OpenRouter model description"),
}
for _k, _v in (("bytedance/seedance-2.5-flash", "bytedance/seedance-2.5"),
               ("bytedance/seedance-2.0-fast", "bytedance/seedance-2.0"),
               ("bytedance/seedance-2.0-mini", "bytedance/seedance-2.0"),
               ("alibaba/happywan-prime", "alibaba/happywan")):
    REF_LIMITS[_k] = REF_LIMITS[_v]


def ref_limits(model_id: str) -> RefLimits | None:
    return REF_LIMITS.get(model_id)
