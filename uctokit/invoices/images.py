"""Obrázky dokladů: otevření, narovnání, pracovní kopie fotky (v0.13.0).

Fotka paragonu z telefonu je nejtěžší vstup: telefon ukládá snímek „bokem"
a otočení jen jako EXIF značku, iPhone posílá HEIC, termopapír je vybledlý
a snímek má 12 Mpx. OCR i vision model čtou SUROVÉ pixely — EXIF ignorují,
takže by četly text naležato.

Původně ve stavisu (``doklady/obrazy.py``), přesunuto sem, aby z toho měly
užitek všechny aplikace. Pillow je v jádru; HEIC jen s volitelným
``pillow-heif`` (bez něj se HEIC prostě neotevře).
"""

from __future__ import annotations

import io
import logging

logger = logging.getLogger(__name__)

PHOTO_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".heic", ".heif", ".tif", ".tiff")

# Delší strana pracovní kopie fotky. Účtenka má na 2000 px písmo pořád dost
# velké pro OCR i vision model; víc jen prodlužuje čtení a dotaz do AI.
PHOTO_MAX_SIDE = 2000
PHOTO_JPEG_QUALITY = 85

# Strop obrázku v bodech: fotky telefonů (48–50 Mpx) projdou celé. Větší JPEG se načte rovnou
# zmenšený, ostatní formáty zmenšit při čtení nejde – mají proto strop (A3 na 600 dpi projde).
MAX_IMAGE_PIXELS = 52_000_000
MAX_LOADED_PIXELS = 80_000_000
MAX_JPEG_PIXELS = 170_000_000

_ORIENTATION = 0x0112              # EXIF značka otočení

_heif_registered = False


def register_heif() -> None:
    """Naučí Pillow otevírat HEIC/HEIF (iPhone). Bez ``pillow-heif`` nic."""
    global _heif_registered
    if _heif_registered:
        return
    _heif_registered = True
    try:
        from pillow_heif import register_heif_opener

        register_heif_opener()
    except ImportError:
        pass


def is_photo(filename: str) -> bool:
    return (filename or "").lower().endswith(PHOTO_SUFFIXES)


def to_rgb(image):
    """Průhlednost na bílé pozadí, vše ostatní do RGB (JPEG jinak neumí)."""
    from PIL import Image

    if image.mode in ("RGBA", "LA") or (image.mode == "P" and "transparency" in image.info):
        rgba = image.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.getchannel("A"))
        return background
    if image.mode != "RGB":
        return image.convert("RGB")
    return image


def open_image(content: bytes):
    """Načtený obrázek nejvýš o :data:`MAX_IMAGE_PIXELS`. Vyhazuje, když otevřít nejde.

    Rozměry se kontrolují z hlavičky, dřív než se obrázek rozbalí: pár kilobajtů PNG
    může mít stovky megapixelů.
    """
    from PIL import Image, JpegImagePlugin

    register_heif()
    image = Image.open(io.BytesIO(content or b""))
    pixels = image.width * image.height
    # Progresivní JPEG drží při čtení celý snímek, zmenšené načtení mu paměť neušetří.
    shrinks = isinstance(image, JpegImagePlugin.JpegImageFile) and not image.info.get("progressive")
    if pixels > (MAX_JPEG_PIXELS if shrinks else MAX_LOADED_PIXELS):
        raise ValueError(f"obrázek je moc velký ({image.width} × {image.height} bodů)")
    if pixels > MAX_IMAGE_PIXELS and shrinks:
        image.draft(None, (image.width // 2, image.height // 2))
    image.load()
    if pixels > MAX_IMAGE_PIXELS and not shrinks:
        orientation = image.getexif().get(_ORIENTATION)      # až po načtení: TIFF se tam otáčí sám
        if image.mode == "P":
            image = to_rgb(image)
        elif image.mode == "1":
            image = image.convert("L")
        image = image.reduce(2)
        if orientation:
            image.getexif()[_ORIENTATION] = orientation
    return image


def open_upright(content: bytes):
    """Obrázek otevřený a narovnaný podle EXIF, nebo ``None``.

    Nikdy nevyhazuje: rozbitý nebo podvržený soubor je běžný provozní stav.
    """
    from PIL import ImageOps

    try:
        return ImageOps.exif_transpose(open_image(content))
    except Exception as exc:  # DecompressionBombError, poškozený soubor…
        logger.warning("Obrázek dokladu nejde otevřít: %s: %s", type(exc).__name__, exc)
        return None


def prepare_photo(content: bytes, *, max_side: int = PHOTO_MAX_SIDE) -> bytes | None:
    """Fotka → JPEG pracovní kopie (narovnaná, zmenšená, s kontrastem).

    ``None`` = obrázek nejde otevřít. Originál se nemění — je to účetní
    doklad; pracovní kopie slouží jen ke čtení a náhledu.
    """
    from PIL import Image, ImageOps

    image = open_upright(content)
    if image is None:
        return None
    try:
        image = to_rgb(image)
        image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
        # cutoff ořízne 1 % nejsvětlejších a nejtmavších bodů (odlesk, stín
        # prstu) — jinak by roztažení kontrastu skoro nic neudělalo.
        image = ImageOps.autocontrast(image, cutoff=1)
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=PHOTO_JPEG_QUALITY, optimize=True)
        return out.getvalue()
    except Exception as exc:
        logger.warning("Fotku dokladu se nepodařilo zpracovat: %s: %s", type(exc).__name__, exc)
        return None


def to_png(image) -> bytes:
    out = io.BytesIO()
    image.save(out, format="PNG")
    return out.getvalue()


def to_jpeg(image, quality: int = PHOTO_JPEG_QUALITY) -> bytes:
    out = io.BytesIO()
    to_rgb(image).save(out, format="JPEG", quality=quality)
    return out.getvalue()
