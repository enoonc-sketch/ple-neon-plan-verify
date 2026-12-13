"""P3-D4 vision pipeline tests (ple/quality/vision.py).

Written by Edison locally for P3-D4 step 2 (Gemini login expired; noted in the
D4 report). Real PIL-generated PNG fixtures via ``tmp_path``; no mocks of core
logic. Covers: read-only probing, ROI geometry, overview downscale (navigation
only), full-resolution crops, mild enhancement, dual-view reading comparison
(disputed/single_view never usable), multimodal content parts, the capability
probe payload, and exact-match scoring.
"""

from __future__ import annotations

import base64
import hashlib
import io
from pathlib import Path
from typing import Any

import pytest
from PIL import Image, ImageDraw

from ple.quality.vision import (
    CAPABILITY_PROBE_EXPECTED,
    RoiBox,
    VisionReading,
    capability_probe_messages,
    compare_readings,
    crop_roi,
    image_content_part,
    make_overview,
    normalize_value,
    probe_image,
    score_readings,
    usable_values,
)


def _write_png(path: Path, size: tuple[int, int], *, gradient: bool = False) -> Path:
    """Write a deterministic RGB PNG: white sheet, black border, red block.

    With ``gradient=True`` the sheet is a horizontal grey ramp so mild
    contrast/sharpness enhancement measurably changes pixel values.
    """
    width, height = size
    if gradient:
        img = Image.new("RGB", size)
        draw = ImageDraw.Draw(img)
        for x in range(width):
            level = int(255 * x / max(1, width - 1))
            draw.line([(x, 0), (x, height - 1)], fill=(level, level, level))
    else:
        img = Image.new("RGB", size, color=(255, 255, 255))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, width - 1, height - 1], outline=(0, 0, 0), width=2)
        draw.rectangle(
            [width // 4, height // 4, 3 * width // 4, 3 * height // 4],
            fill=(200, 30, 30),
        )
    img.save(path, format="PNG")
    return path


def _decode(png_bytes: bytes) -> Any:
    img = Image.open(io.BytesIO(png_bytes))
    img.load()
    return img


def test_probe_dims_sha256_and_original_unchanged(tmp_path: Path) -> None:
    src = _write_png(tmp_path / "sheet.png", (320, 240))
    before = src.read_bytes()

    info = probe_image(src)
    assert info.format == "PNG"
    assert (info.width, info.height) == (320, 240)
    assert info.mode == "RGB"
    assert info.sha256 == hashlib.sha256(before).hexdigest()
    assert info.size_bytes == len(before)

    make_overview(src, max_edge=100)
    crop_roi(src, RoiBox(0.25, 0.25, 0.75, 0.75))
    crop_roi(src, RoiBox(0.25, 0.25, 0.75, 0.75), enhanced=True)

    assert src.read_bytes() == before
    assert probe_image(src).sha256 == info.sha256


def test_probe_missing_and_non_image_raise(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        probe_image(tmp_path / "does-not-exist.png")

    not_image = tmp_path / "notes.txt"
    not_image.write_text("this is not an image", encoding="utf-8")
    with pytest.raises(ValueError):
        probe_image(not_image)


def test_roibox_invalid_bounds_raise() -> None:
    with pytest.raises(ValueError):  # degenerate width
        RoiBox(0.5, 0.1, 0.5, 0.9)
    with pytest.raises(ValueError):  # degenerate height
        RoiBox(0.1, 0.5, 0.9, 0.5)
    with pytest.raises(ValueError):  # x0 below range
        RoiBox(-0.1, 0.1, 0.9, 0.9)
    with pytest.raises(ValueError):  # x1 above range
        RoiBox(0.1, 0.1, 1.1, 0.9)
    with pytest.raises(ValueError):  # reversed y
        RoiBox(0.1, 0.9, 0.9, 0.1)


def test_roibox_to_pixels_floor_ceil_and_clamp() -> None:
    roi = RoiBox(0.1005, 0.2019, 0.9001, 0.9999)
    # left/top floor, right/bottom ceil: full coverage of the ROI.
    assert roi.to_pixels(1000, 500) == (100, 100, 901, 500)
    assert RoiBox(0.0, 0.0, 1.0, 1.0).to_pixels(640, 480) == (0, 0, 640, 480)
    with pytest.raises(ValueError):
        roi.to_pixels(0, 500)


def test_roibox_expanded_clamps_and_rejects_negative_margin() -> None:
    assert RoiBox(0.05, 0.1, 0.95, 0.9).expanded(0.1) == RoiBox(0.0, 0.0, 1.0, 1.0)
    inner = RoiBox(0.4, 0.4, 0.6, 0.6).expanded(0.05)
    assert inner.x0 == pytest.approx(0.35)
    assert inner.y0 == pytest.approx(0.35)
    assert inner.x1 == pytest.approx(0.65)
    assert inner.y1 == pytest.approx(0.65)
    with pytest.raises(ValueError):
        RoiBox(0.4, 0.4, 0.6, 0.6).expanded(-0.01)


def test_overview_downscales_long_edge_to_1600(tmp_path: Path) -> None:
    src = _write_png(tmp_path / "big-sheet.png", (6800, 4400))
    result = make_overview(src)
    assert result.width == 1600
    assert result.height == round(4400 * 1600 / 6800)
    assert result.scale == pytest.approx(1600 / 6800)
    assert (result.source.width, result.source.height) == (6800, 4400)
    decoded = _decode(result.image_bytes)
    assert decoded.size == (result.width, result.height)
    assert decoded.format == "PNG"


def test_overview_small_image_no_upscale_and_bad_max_edge(tmp_path: Path) -> None:
    src = _write_png(tmp_path / "small.png", (800, 600))
    result = make_overview(src)
    assert result.scale == 1.0
    assert (result.width, result.height) == (800, 600)
    with pytest.raises(ValueError):
        make_overview(src, max_edge=0)
    with pytest.raises(ValueError):
        make_overview(src, max_edge=-5)


def test_crop_full_resolution_pixels_match_original_region(tmp_path: Path) -> None:
    src = _write_png(tmp_path / "sheet.png", (400, 300))
    roi = RoiBox(0.25, 0.25, 0.75, 0.75)
    result = crop_roi(src, roi)
    assert result.pixel_box == (100, 75, 300, 225)
    assert (result.width, result.height) == (200, 150)
    assert result.roi == roi
    assert result.enhanced is False

    cropped = _decode(result.image_bytes)
    with Image.open(src) as original:
        expected = original.crop((100, 75, 300, 225))
        assert cropped.mode == expected.mode
        assert cropped.tobytes() == expected.tobytes()


def test_crop_enhanced_differs_but_same_size(tmp_path: Path) -> None:
    src = _write_png(tmp_path / "gradient.png", (400, 300), gradient=True)
    roi = RoiBox(0.1, 0.1, 0.9, 0.9)
    plain = crop_roi(src, roi)
    enhanced = crop_roi(src, roi, enhanced=True)
    assert enhanced.enhanced is True
    assert (enhanced.width, enhanced.height) == (plain.width, plain.height)
    assert enhanced.pixel_box == plain.pixel_box
    assert enhanced.image_bytes != plain.image_bytes
    assert _decode(enhanced.image_bytes).tobytes() != _decode(plain.image_bytes).tobytes()


def test_normalize_value_whitespace_only() -> None:
    assert normalize_value(" -1.60  MPa ") == "-1.60 MPa"
    assert normalize_value("\tDN100\n  PN16 ") == "DN100 PN16"
    assert normalize_value("AbC dEf") == "AbC dEf"  # case preserved
    assert normalize_value("") == ""


def test_compare_confirmed_disputed_single_and_usable() -> None:
    original = [
        VisionReading(field="pressure", value=" -1.60 ", unit="MPa"),
        VisionReading(field="flow", value="12.5", unit="m3/h"),
        VisionReading(field="temp", value="80", unit="degC"),
    ]
    enhanced = [
        VisionReading(field="pressure", value="-1.60", unit="MPa"),
        VisionReading(field="flow", value="12.6", unit="m3/h"),
        VisionReading(field="level", value="3.2", unit="m"),
    ]
    verdicts = compare_readings(original, enhanced)
    by_field = {v.field: v for v in verdicts}
    assert [v.field for v in verdicts] == sorted(by_field)
    assert by_field["pressure"].status == "confirmed"
    assert by_field["flow"].status == "disputed"
    assert by_field["temp"].status == "single_view"
    assert by_field["temp"].enhanced_value is None
    assert by_field["level"].status == "single_view"
    assert by_field["level"].original_value is None
    # Only confirmed readings may enter downstream calculations.
    assert usable_values(verdicts) == {"pressure": "-1.60"}


def test_compare_duplicate_field_and_unit_mismatch() -> None:
    with pytest.raises(ValueError):
        compare_readings(
            [VisionReading(field="pressure", value="1.6"), VisionReading(field="pressure", value="1.6")],
            [],
        )
    with pytest.raises(ValueError):
        compare_readings(
            [],
            [VisionReading(field="pressure", value="1.6"), VisionReading(field="pressure", value="1.6")],
        )
    verdicts = compare_readings(
        [VisionReading(field="pressure", value="1.6", unit="MPa")],
        [VisionReading(field="pressure", value="1.6", unit="kPa")],
    )
    assert verdicts[0].status == "disputed"
    assert usable_values(verdicts) == {}


def test_image_content_part_data_url_and_empty() -> None:
    payload = b"\x89PNG-fake-bytes"
    part = image_content_part(payload)
    assert part["type"] == "image_url"
    url = part["image_url"]["url"]
    assert url == "data:image/png;base64," + base64.b64encode(payload).decode("ascii")
    assert image_content_part(payload, mime="image/jpeg")["image_url"]["url"].startswith(
        "data:image/jpeg;base64,"
    )
    with pytest.raises(ValueError):
        image_content_part(b"")


def test_capability_probe_messages_structure() -> None:
    assert CAPABILITY_PROBE_EXPECTED == "7"
    messages = capability_probe_messages()
    assert len(messages) == 1
    assert messages[0]["role"] == "user"
    content = messages[0]["content"]
    assert content[0]["type"] == "text"
    assert content[1]["type"] == "image_url"
    url = content[1]["image_url"]["url"]
    prefix = "data:image/png;base64,"
    assert url.startswith(prefix)
    decoded = _decode(base64.b64decode(url[len(prefix) :]))
    assert decoded.format == "PNG"
    assert decoded.size == (200, 80)


def test_score_readings_exact_mismatch_missing_and_empty() -> None:
    result = score_readings(
        {"pressure": "-1.60 MPa", "flow": "12.5", "temp": "80"},
        {"pressure": " -1.60  MPa ", "flow": "12.6"},
    )
    assert result["total"] == 3
    assert result["exact"] == 1
    assert result["accuracy"] == pytest.approx(1 / 3)
    assert result["mismatches"] == [
        {"field": "flow", "expected": "12.5", "actual": "12.6"},
        {"field": "temp", "expected": "80", "actual": None},
    ]

    empty = score_readings({}, {"pressure": "1.6"})
    assert empty["total"] == 0
    assert empty["exact"] == 0
    assert empty["accuracy"] is None
    assert empty["mismatches"] == []
