"""Картинка электронного сертификата: макет без QR, номер в белом поле."""

from __future__ import annotations

from io import BytesIO
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

_BLANK = Path(__file__).resolve().parents[2] / "фото" / "cert_electronic_blank.jpg"
_NUMBER_BOX = (382, 70, 556, 112)
_FONTS = (
    Path(__file__).resolve().parents[2] / "fonts" / "segoeuib.ttf",
    Path("C:/Windows/Fonts/segoeuib.ttf"),
    Path("C:/Windows/Fonts/arialbd.ttf"),
    Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
)


def blank_path() -> Path | None:
    return _BLANK if _BLANK.is_file() else None


def _font(size: int) -> ImageFont.ImageFont:
    for path in _FONTS:
        try:
            return ImageFont.truetype(str(path), size)
        except Exception:
            continue
    return ImageFont.load_default()


def render_electronic_certificate(code: str) -> bytes | None:
    path = blank_path()
    if not path:
        return None
    image = Image.open(path).convert("RGB")
    draw = ImageDraw.Draw(image)
    text = (code or "").strip().upper() or "E-001"
    left, top, right, bottom = _NUMBER_BOX
    font = _font(28)
    bbox = draw.textbbox((0, 0), text, font=font)
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    x = left + (right - left - tw) / 2 - bbox[0]
    y = top + (bottom - top - th) / 2 - bbox[1]
    draw.text((x, y), text, font=font, fill=(18, 140, 196))
    buf = BytesIO()
    image.save(buf, format="JPEG", quality=90)
    return buf.getvalue()
