"""Deterministic core for the engineering drawing vision pipeline.

Design invariants:
- 原图不改动：所有探测、缩略总览与裁剪操作均为只读，绝不修改或覆写原始文件。
- 无统一阈值：禁止对工程图纸做统一阈值分割、二值化或反色；增强视图仅做轻度对比度与锐化。
- disputed 不进计算：双视图（原图裁剪 vs 轻度增强裁剪）读数不一致时标记为 ``disputed``，
  ``usable_values()`` 仅返回 ``confirmed`` 字段，``disputed`` 与 ``single_view`` 均不进入下游计算。
- overview 只导航：``make_overview()`` 生成的缩放图仅用于定位与导航，严禁作为数值读数依据。

Pillow (PIL) is imported lazily inside image-processing functions so that pure-logic
utilities and unit tests can import this module without Pillow installed.
"""

from __future__ import annotations

import base64
import hashlib
import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

CAPABILITY_PROBE_EXPECTED: str = "7"
_ENHANCE_CONTRAST_FACTOR: float = 1.15
_ENHANCE_SHARPNESS_FACTOR: float = 1.5
_HASH_CHUNK_SIZE: int = 65536

VerdictStatus = Literal["confirmed", "disputed", "single_view"]


def _import_pil() -> tuple[Any, Any, Any, Any]:
    """Lazily import required Pillow submodules."""
    try:
        from PIL import Image, ImageDraw, ImageEnhance, ImageFont
    except ImportError as exc:
        raise RuntimeError(
            "Pillow (PIL) is required for image operations. "
            "Install it with: pip install Pillow"
        ) from exc
    return Image, ImageDraw, ImageEnhance, ImageFont


def _sha256_and_size(file_path: Path) -> tuple[str, int]:
    """Read file bytes in chunks and return (hex_sha256, size_bytes)."""
    hasher = hashlib.sha256()
    total_bytes = 0
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(_HASH_CHUNK_SIZE)
            if not chunk:
                break
            hasher.update(chunk)
            total_bytes += len(chunk)
    return hasher.hexdigest(), total_bytes


def _open_image_readonly(path: str | Path) -> tuple[Path, Any]:
    """Validate path existence and open image with Pillow without modifying source."""
    file_path = Path(path)
    if not file_path.exists() or not file_path.is_file():
        raise ValueError(f"Image file does not exist or is not a regular file: {file_path}")

    Image, _, _, _ = _import_pil()
    try:
        img = Image.open(file_path)
    except Exception as exc:
        raise ValueError(f"File is not a valid image: {file_path} ({exc})") from exc
    return file_path, img


def _encode_png(img: Any) -> bytes:
    """Encode a Pillow Image into PNG bytes."""
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


@dataclass(frozen=True)
class ImageInfo:
    """Read-only metadata probed from a source image file."""

    path: str
    format: str
    width: int
    height: int
    mode: str
    sha256: str
    size_bytes: int


def probe_image(path: str | Path) -> ImageInfo:
    """Probe image metadata and SHA-256 checksum without modifying the original file.

    Raises:
        ValueError: If ``path`` does not exist, is not a file, or is not a readable image.
        RuntimeError: If Pillow is not installed.
    """
    file_path, img = _open_image_readonly(path)
    try:
        fmt = img.format or ""
        width, height = img.size
        mode = img.mode
    finally:
        img.close()

    try:
        sha256_hex, size_bytes = _sha256_and_size(file_path)
    except OSError as exc:
        raise ValueError(f"Failed to read image file: {file_path} ({exc})") from exc

    return ImageInfo(
        path=str(file_path),
        format=fmt,
        width=width,
        height=height,
        mode=mode,
        sha256=sha256_hex,
        size_bytes=size_bytes,
    )


@dataclass(frozen=True)
class RoiBox:
    """Normalized region-of-interest bounding box in [0.0, 1.0] coordinates."""

    x0: float
    y0: float
    x1: float
    y1: float

    def __post_init__(self) -> None:
        coords = (self.x0, self.y0, self.x1, self.y1)
        if not all(isinstance(c, (int, float)) and math.isfinite(c) for c in coords):
            raise ValueError(f"RoiBox coordinates must be finite numbers, got {coords}")
        if not (0.0 <= self.x0 < self.x1 <= 1.0):
            raise ValueError(
                f"Invalid horizontal bounds: require 0 <= x0 < x1 <= 1, "
                f"got x0={self.x0}, x1={self.x1}"
            )
        if not (0.0 <= self.y0 < self.y1 <= 1.0):
            raise ValueError(
                f"Invalid vertical bounds: require 0 <= y0 < y1 <= 1, "
                f"got y0={self.y0}, y1={self.y1}"
            )

    def to_pixels(self, width: int, height: int) -> tuple[int, int, int, int]:
        """Convert normalized coordinates to pixel box (left, top, right, bottom).

        Floors top-left and ceils bottom-right to guarantee full coverage of the ROI,
        clamped to ``[0, width]`` and ``[0, height]``.
        """
        if width <= 0 or height <= 0:
            raise ValueError(f"Image dimensions must be positive, got {width}x{height}")

        left = max(0, min(width, math.floor(self.x0 * width)))
        top = max(0, min(height, math.floor(self.y0 * height)))
        right = max(0, min(width, math.ceil(self.x1 * width)))
        bottom = max(0, min(height, math.ceil(self.y1 * height)))
        return (left, top, right, bottom)

    def expanded(self, margin: float) -> RoiBox:
        """Return a new RoiBox expanded outward by ``margin`` on all four sides, clamped to [0, 1]."""
        if not isinstance(margin, (int, float)) or not math.isfinite(margin) or margin < 0.0:
            raise ValueError(f"margin must be a finite number >= 0, got {margin}")
        return RoiBox(
            x0=max(0.0, self.x0 - margin),
            y0=max(0.0, self.y0 - margin),
            x1=min(1.0, self.x1 + margin),
            y1=min(1.0, self.y1 + margin),
        )

    @property
    def area_fraction(self) -> float:
        """Fraction of total image area covered by this ROI."""
        return (self.x1 - self.x0) * (self.y1 - self.y0)


@dataclass(frozen=True)
class OverviewResult:
    """Downscaled overview image for navigation only (never for value reading)."""

    image_bytes: bytes
    width: int
    height: int
    scale: float
    source: ImageInfo


def make_overview(path: str | Path, max_edge: int = 1600) -> OverviewResult:
    """Generate a proportionally downscaled PNG overview image.

    只作导航、不作读数依据：输出图像用于定位 ROI，严禁直接用于读取工程图纸上的数值、
    符号或单位。原图长边小于等于 ``max_edge`` 时不放大（``scale = 1.0``），且永不改动原图。

    Raises:
        ValueError: If ``max_edge <= 0`` or the file is missing/invalid.
        RuntimeError: If Pillow is not installed.
    """
    if max_edge <= 0:
        raise ValueError(f"max_edge must be > 0, got {max_edge}")

    source = probe_image(path)
    Image, _, _, _ = _import_pil()
    resampling = getattr(Image, "Resampling", Image).LANCZOS

    _, img = _open_image_readonly(path)
    try:
        long_edge = max(source.width, source.height)
        if long_edge <= max_edge:
            scale = 1.0
            out_img = img
        else:
            scale = max_edge / long_edge
            new_w = max(1, min(max_edge, round(source.width * scale)))
            new_h = max(1, min(max_edge, round(source.height * scale)))
            out_img = img.resize((new_w, new_h), resample=resampling)

        png_bytes = _encode_png(out_img)
        out_w, out_h = out_img.size
    finally:
        img.close()

    return OverviewResult(
        image_bytes=png_bytes,
        width=out_w,
        height=out_h,
        scale=scale,
        source=source,
    )


@dataclass(frozen=True)
class CropResult:
    """Full-resolution ROI crop from the original image."""

    image_bytes: bytes
    roi: RoiBox
    pixel_box: tuple[int, int, int, int]
    width: int
    height: int
    enhanced: bool


def crop_roi(path: str | Path, roi: RoiBox, *, enhanced: bool = False) -> CropResult:
    """Crop an ROI at full resolution from the original image and return PNG bytes.

    When ``enhanced=True``, applies only mild contrast (1.15) and sharpness (1.5)
    enhancement. Never applies thresholding, binarization, or inversion, and never
    modifies the source file.
    """
    _, _, ImageEnhance, _ = _import_pil()
    _, img = _open_image_readonly(path)
    try:
        pixel_box = roi.to_pixels(img.width, img.height)
        cropped = img.crop(pixel_box)

        if enhanced:
            # ImageEnhance requires a non-paletted/non-1-bit mode (e.g. L, RGB, RGBA).
            if cropped.mode in ("1", "P"):
                cropped = cropped.convert("RGB")
            cropped = ImageEnhance.Contrast(cropped).enhance(_ENHANCE_CONTRAST_FACTOR)
            cropped = ImageEnhance.Sharpness(cropped).enhance(_ENHANCE_SHARPNESS_FACTOR)

        png_bytes = _encode_png(cropped)
        out_w, out_h = cropped.size
    finally:
        img.close()

    return CropResult(
        image_bytes=png_bytes,
        roi=roi,
        pixel_box=pixel_box,
        width=out_w,
        height=out_h,
        enhanced=enhanced,
    )


@dataclass(frozen=True)
class VisionReading:
    """A single field reading extracted from one cropped view."""

    field: str
    value: str
    unit: str = ""
    roi: RoiBox | None = None


def normalize_value(value: str) -> str:
    """Strip leading/trailing whitespace and collapse internal whitespace runs to a single space.

    Preserves minus signs, decimal points, case, subscripts, and all non-whitespace characters.
    """
    return " ".join(value.split())


@dataclass(frozen=True)
class FieldVerdict:
    """Dual-view reconciliation verdict for a single field."""

    field: str
    status: VerdictStatus
    original_value: str | None
    enhanced_value: str | None
    unit: str


def _index_readings(readings: Sequence[VisionReading], view_name: str) -> dict[str, VisionReading]:
    """Index readings by field name, raising ValueError on duplicate fields within a view."""
    indexed: dict[str, VisionReading] = {}
    for item in readings:
        if item.field in indexed:
            raise ValueError(f"Duplicate field {item.field!r} in {view_name} readings")
        indexed[item.field] = item
    return indexed


def compare_readings(
    original: Sequence[VisionReading],
    enhanced: Sequence[VisionReading],
) -> list[FieldVerdict]:
    """Compare original-view and enhanced-view readings field-by-field with exact match.

    Rules:
    - Duplicate ``field`` within the same view raises ``ValueError``.
    - Both views present and normalized ``value`` and normalized ``unit`` are equal -> ``confirmed``.
    - Both views present and either normalized ``value`` or ``unit`` differs -> ``disputed``.
    - Only one view present -> ``single_view``.
    - Returned list is sorted by ``field``.
    """
    orig_map = _index_readings(original, "original")
    enh_map = _index_readings(enhanced, "enhanced")

    verdicts: list[FieldVerdict] = []
    for field in sorted(set(orig_map) | set(enh_map)):
        orig = orig_map.get(field)
        enh = enh_map.get(field)

        if orig is not None and enh is not None:
            orig_val = normalize_value(orig.value)
            enh_val = normalize_value(enh.value)
            orig_unit = normalize_value(orig.unit)
            enh_unit = normalize_value(enh.unit)
            status: VerdictStatus = (
                "confirmed" if (orig_val == enh_val and orig_unit == enh_unit) else "disputed"
            )
            verdicts.append(
                FieldVerdict(
                    field=field,
                    status=status,
                    original_value=orig_val,
                    enhanced_value=enh_val,
                    unit=orig_unit,
                )
            )
        elif orig is not None:
            verdicts.append(
                FieldVerdict(
                    field=field,
                    status="single_view",
                    original_value=normalize_value(orig.value),
                    enhanced_value=None,
                    unit=normalize_value(orig.unit),
                )
            )
        else:
            assert enh is not None
            verdicts.append(
                FieldVerdict(
                    field=field,
                    status="single_view",
                    original_value=None,
                    enhanced_value=normalize_value(enh.value),
                    unit=normalize_value(enh.unit),
                )
            )

    return verdicts


def usable_values(verdicts: Sequence[FieldVerdict]) -> dict[str, str]:
    """Return ``{field: normalized_value}`` for ``confirmed`` verdicts only.

    ``disputed`` and ``single_view`` verdicts are excluded so unverified readings
    never enter downstream engineering calculations.
    """
    result: dict[str, str] = {}
    for verdict in verdicts:
        if verdict.status == "confirmed" and verdict.original_value is not None:
            result[verdict.field] = normalize_value(verdict.original_value)
    return result


def image_content_part(image_bytes: bytes, mime: str = "image/png") -> dict[str, Any]:
    """Build an OpenAI-compatible multimodal ``image_url`` content part.

    Raises:
        ValueError: If ``image_bytes`` is empty.
    """
    if not image_bytes:
        raise ValueError("image_bytes must not be empty")
    encoded = base64.b64encode(image_bytes).decode("ascii")
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{encoded}"},
    }


def capability_probe_messages() -> list[dict[str, Any]]:
    """Construct a single-turn user message to probe whether a model can see images.

    Generates a 200x80 white-background, black-text PNG displaying the fixed digit
    ``"7"`` (see ``CAPABILITY_PROBE_EXPECTED``). Expected model reply: ``"7"``.
    This function only builds the message payload and does not send any network request.

    Raises:
        RuntimeError: If Pillow is not installed.
    """
    Image, ImageDraw, _, ImageFont = _import_pil()

    width, height = 200, 80
    img = Image.new("RGB", (width, height), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)

    try:
        font = ImageFont.load_default(size=48)
    except TypeError:
        font = ImageFont.load_default()

    text = CAPABILITY_PROBE_EXPECTED
    bbox = draw.textbbox((0, 0), text, font=font)
    text_w = bbox[2] - bbox[0]
    text_h = bbox[3] - bbox[1]
    x = (width - text_w) // 2 - bbox[0]
    y = (height - text_h) // 2 - bbox[1]
    draw.text((x, y), text, fill=(0, 0, 0), font=font)

    png_bytes = _encode_png(img)
    return [
        {
            "role": "user",
            "content": [
                {
                    "type": "text",
                    "text": "Reply with ONLY the single digit shown in the image.",
                },
                image_content_part(png_bytes, mime="image/png"),
            ],
        }
    ]


def score_readings(
    expected: Mapping[str, str],
    actual: Mapping[str, str],
) -> dict[str, Any]:
    """Score readings with field-level exact match after ``normalize_value``.

    Returns:
        ``{"total": int, "exact": int, "accuracy": float | None, "mismatches": list[dict]}``.
        When ``expected`` is empty, ``accuracy`` is ``None``.
        Each mismatch dict contains ``field``, ``expected``, and ``actual`` (``None`` if missing),
        sorted by ``field``.
    """
    total = len(expected)
    exact = 0
    mismatches: list[dict[str, str | None]] = []

    for field in sorted(expected):
        exp_norm = normalize_value(expected[field])
        if field in actual:
            act_norm: str | None = normalize_value(actual[field])
        else:
            act_norm = None

        if act_norm == exp_norm:
            exact += 1
        else:
            mismatches.append(
                {
                    "field": field,
                    "expected": exp_norm,
                    "actual": act_norm,
                }
            )

    accuracy: float | None = (exact / total) if total > 0 else None
    return {
        "total": total,
        "exact": exact,
        "accuracy": accuracy,
        "mismatches": mismatches,
    }