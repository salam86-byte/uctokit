"""OCR naskenovaných dokladů a fotek (pytesseract), s přípravou stránek.

Do v0.12.0 šel do tesseractu surový render (pdf2image, 200 dpi, jen
``ces``): stránka vložená do podavače bokem nebo vzhůru nohama dala prázdný
text, pootočený sken poloviční a fotka s EXIF otočením četla naležato.
Od v0.13.0 se každá stránka před čtením připraví:

1. render přes pypdfium2 na 300 dpi (bez popplera), fotka narovnaná podle EXIF,
2. **otočení** o násobek 90° podle detekce orientace tesseractu (OSD),
3. **narovnání** o pár stupňů (projekční profil řádků — čistý Pillow),
4. ``ces+eng`` (anglické popisky, IBAN, „VAT", „Invoice") a ``--psm 3``.

Narovnané stránky se vrací i jako obrázky — pipeline je pak posílá vision
modelu, který na otočené stránce plete číslice stejně jako OCR.

Importy jsou líné. Když pytesseract nebo tesseract chybí, vrátí se prázdný
text a pipeline jde jinou cestou.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from functools import lru_cache

logger = logging.getLogger(__name__)

DEFAULT_LANG = "ces+eng"
OCR_DPI = 300
OCR_MAX_PAGES = 10
# Pod tuhle jistotu detekce orientace (tesseract „Orientation confidence")
# se stránka neotáčí — u řídké stránky (pár řádků) OSD hádá.
OSD_MIN_CONFIDENCE = 1.0
# Průměrná jistota slov (0–100), od které je čtení „v pořádku". Pod ní se
# zkouší další orientace stránky a pipeline věří obrázku víc než OCR textu.
GOOD_OCR_CONFIDENCE = 70.0
# Narovnává se jen v tomhle rozsahu; víc už je „bokem" a řeší to OSD.
DESKEW_MAX_ANGLE = 6.0
DESKEW_MIN_ANGLE = 0.4


@dataclass
class OcrPage:
    """Přečtená stránka: text a obrázek tak, jak se četl (narovnaný)."""

    text: str
    image: object = None          # PIL.Image, šedotónový, narovnaný
    rotation: int = 0             # o kolik stupňů se otáčelo (proti směru hodin)
    skew: float = 0.0             # o kolik stupňů se narovnávalo
    confidence: float = 0.0       # průměrná jistota slov podle tesseractu (0–100)
    words: int = 0


@dataclass
class OcrResult:
    pages: list[OcrPage] = field(default_factory=list)
    page_indexes: list[int] = field(default_factory=list)  # původní čísla stránek (od 0)
    total_pages: int = 0

    @property
    def text(self) -> str:
        return "\n".join(p.text for p in self.pages)

    @property
    def confidence(self) -> float:
        """Průměrná jistota slov přes stránky (0–100), vážená počtem slov."""
        words = sum(p.words for p in self.pages)
        if not words:
            return 0.0
        return sum(p.confidence * p.words for p in self.pages) / words

    @property
    def corrected(self) -> bool:
        """Musela se některá stránka otáčet nebo narovnávat?"""
        return any(p.rotation or abs(p.skew) >= DESKEW_MIN_ANGLE for p in self.pages)


@lru_cache(maxsize=1)
def _installed_languages() -> frozenset:
    try:
        import pytesseract

        return frozenset(pytesseract.get_languages(config=""))
    except Exception:
        return frozenset()


@lru_cache(maxsize=1)
def tesseract_available() -> bool:
    """Je nainstalovaný pytesseract i systémový tesseract?"""
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
        return True
    except Exception:
        return False


def resolve_lang(lang: str | None) -> str:
    """Jazyky, které jsou opravdu nainstalované (``ces+eng`` → ``ces``)."""
    wanted = [x for x in (lang or DEFAULT_LANG).split("+") if x]
    installed = _installed_languages()
    if not installed:
        return "+".join(wanted)  # nevíme — necháme na tesseractu
    usable = [x for x in wanted if x in installed]
    if usable:
        return "+".join(usable)
    return "eng" if "eng" in installed else sorted(installed)[0]


# --- Příprava stránky ----------------------------------------------------------

def _grayscale(image):
    from .images import to_rgb

    if image.mode == "L":
        return image
    return to_rgb(image).convert("L")


def detect_rotation(image) -> tuple[int, float]:
    """Tip tesseractu (OSD), o kolik stupňů stránku otočit: ``(úhel, jistota)``.

    Úhel je proti směru hodin (jak otáčí PIL). ``(0, 0.0)`` když OSD nejde.
    Je to jen TIP — u řídké nebo zašuměné stránky se OSD plete i s vysokou
    jistotou, proto ho :func:`read_page` ověřuje jistotou přečtených slov.
    """
    try:
        import pytesseract
    except ImportError:
        return 0, 0.0
    small = image.copy()
    small.thumbnail((1800, 1800))
    try:
        osd = pytesseract.image_to_osd(
            small, config="--psm 0 -c min_characters_to_try=10",
            output_type=pytesseract.Output.DICT)
    except Exception:
        return 0, 0.0
    # Tesseract hlásí, o kolik stupňů otočit PO směru hodin; PIL otáčí proti.
    return (360 - int(osd.get("rotate") or 0)) % 360, float(osd.get("orientation_conf") or 0)


def _profile_score(image, angle: float) -> float:
    """Jak „ostré" jsou řádky textu po otočení o ``angle`` (vyšší = rovněji).

    Řádky průměrné jasnosti (resize na šířku 1 px) — u rovného textu se
    střídají tmavé řádky písma a světlé mezery, u šikmého se slijí.
    """
    from PIL import Image

    rotated = image.rotate(angle, resample=Image.Resampling.BILINEAR, fillcolor=255)
    profile = rotated.resize((1, rotated.height), Image.Resampling.BOX).tobytes()
    return float(sum((a - b) ** 2 for a, b in zip(profile, profile[1:])))


def detect_skew(image) -> float:
    """Úhel (stupně, proti směru hodin), o který stránku narovnat."""
    from PIL import ImageOps

    small = ImageOps.autocontrast(image, cutoff=1)
    small.thumbnail((1000, 1000))
    # Jen písmo: tmavé body černě, zbytek bíle — šum podkladu nerozhoduje.
    small = small.point(lambda v: 0 if v < 140 else 255)
    best, best_angle = _profile_score(small, 0.0), 0.0
    angle = -DESKEW_MAX_ANGLE
    while angle <= DESKEW_MAX_ANGLE + 1e-9:
        score = _profile_score(small, angle)
        if score > best:
            best, best_angle = score, angle
        angle += 0.5
    centre = best_angle
    for i in range(-4, 5):
        angle = centre + i * 0.1
        score = _profile_score(small, angle)
        if score > best:
            best, best_angle = score, angle
    return round(best_angle, 1)


def _upscale(image):
    from PIL import Image

    image = _grayscale(image)
    # Malý obrázek (fotka z levného telefonu, sken 100 dpi): tesseract chce
    # písmo aspoň ~20 px vysoké.
    if max(image.size) < 1600:
        factor = 1600 / max(image.size)
        image = image.resize((int(image.width * factor), int(image.height * factor)),
                             Image.Resampling.LANCZOS)
    return image


def _deskew(image, enabled: bool = True):
    from PIL import Image

    skew = detect_skew(image) if enabled else 0.0
    if abs(skew) >= DESKEW_MIN_ANGLE:
        return image.rotate(skew, resample=Image.Resampling.BICUBIC, expand=True,
                            fillcolor=255), skew
    return image, 0.0


def prepare_page(image, *, rotate: bool = True, deskew: bool = True):
    """Stránka připravená ke čtení podle tipu OSD: ``(obrázek, otočení, narovnání)``."""
    image = _upscale(image)
    rotation = detect_rotation(image)[0] if rotate else 0
    if rotation:
        image = image.rotate(rotation, expand=True)
    image, skew = _deskew(image, deskew)
    return image, rotation, skew


def _read(image, lang: str, psm: int = 3) -> tuple[str, float, int]:
    """Text stránky a průměrná jistota slov: ``(text, jistota, počet_slov)``.

    Jeden průchod tesseractu (``image_to_data``); text se skládá po řádcích
    a odstavcích stejně jako u ``image_to_string``.
    """
    import pytesseract

    data = pytesseract.image_to_data(image, lang=resolve_lang(lang), config=f"--psm {psm}",
                                     output_type=pytesseract.Output.DICT)
    lines: dict = {}
    confidences = []
    for i, word in enumerate(data.get("text", [])):
        word = (word or "").strip()
        if not word:
            continue
        key = (data["block_num"][i], data["par_num"][i], data["line_num"][i])
        lines.setdefault(key, []).append(word)
        try:
            conf = float(data["conf"][i])
        except (TypeError, ValueError):
            conf = -1
        if conf >= 0:
            confidences.append(conf)
    out, previous = [], None
    for key, words in lines.items():
        if previous is not None and key[:2] != previous[:2]:
            out.append("")  # nový odstavec/blok jako u image_to_string
        out.append(" ".join(words))
        previous = key
    mean = sum(confidences) / len(confidences) if confidences else 0.0
    return "\n".join(out), mean, len(confidences)


# Slova, která na dokladu stojí skoro vždy. Text přečtený v ŠPATNÉ orientaci
# je skládka krátkých nesmyslů, ve kterých tahle slova nejsou — a tesseract
# mu přitom umí dát vyšší průměrnou jistotu než zašuměnému správnému čtení.
_DOC_WORDS = re.compile(
    r"\b(?:faktur\w*|doklad\w*|datum|celkem|dph|i[čc]o?|di[čc]|splatnost\w*|"
    r"vystaven\w*|[úu][čc]et|symbol|cena|z[áa]klad|k[čc]|czk|iban|dodavatel|"
    r"odb[ěe]ratel|polo[žz]k\w*|mno[žz]\w*|sazba|[úu]hrad\w*|[úu][čc]tenka|"
    r"hotov\w*|platb\w*|invoice|total|date|amount|vat|due)\b",
    re.IGNORECASE)
_NUMBER_SHAPES = re.compile(r"(?<!\d)\d+[.,]\d{2}\b|\b\d{1,2}\.\s?\d{1,2}\.\s?\d{2,4}\b")


def plausibility(text: str) -> int:
    """Kolik toho v textu vypadá jako doklad (slova dokladu, částky, data)."""
    return 3 * len(_DOC_WORDS.findall(text or "")) + len(_NUMBER_SHAPES.findall(text or ""))


def read_page(image, lang: str, *, prepare: bool = True) -> OcrPage:
    """Přečte stránku v orientaci, ve které dává čtení smysl.

    Nejdřív podle tipu OSD; když je průměrná jistota slov pod
    :data:`GOOD_OCR_CONFIDENCE`, zkusí ostatní otočení a vezme nejlepší.
    Rovná čitelná stránka = jeden průchod, otočená s dobrým tipem taky.
    """
    image = _upscale(image)
    if not prepare:
        text, conf, words = _read(image, lang)
        return OcrPage(text, image, 0, 0.0, conf, words)
    hint, _hint_conf = detect_rotation(image)
    order = [hint] + [r for r in (0, 180, 90, 270) if r != hint]
    best, best_score = None, None
    for rotation in order:
        candidate = image.rotate(rotation, expand=True) if rotation else image
        candidate, skew = _deskew(candidate)
        text, conf, words = _read(candidate, lang)
        page = OcrPage(text, candidate, rotation, skew, conf, words)
        score = (plausibility(text), conf)
        if best is None or score > best_score:
            best, best_score = page, score
        # Čtení dává smysl → další orientace se nezkoušejí (jeden průchod
        # u rovné i u otočené stránky s dobrým tipem OSD).
        if score[0] >= 12 and (conf >= GOOD_OCR_CONFIDENCE or score[0] >= 30):
            break
    return best


# --- Veřejné API ------------------------------------------------------------------

def ocr_document(content: bytes, *, is_pdf: bool, lang: str | None = None,
                 dpi: int = OCR_DPI, max_pages: int = OCR_MAX_PAGES,
                 prepare: bool = True) -> OcrResult:
    """Přečte PDF sken nebo obrázek. Prázdný výsledek, když OCR není.

    U dlouhého PDF se čte prvních ``max_pages - 1`` stránek a poslední
    (tam bývá součet a platební údaje).
    """
    if not tesseract_available():
        return OcrResult()
    lang = lang or DEFAULT_LANG
    result = OcrResult()
    try:
        if is_pdf:
            from .pdf_text import page_count, pick_pages, render_pages

            result.total_pages = page_count(content)
            indexes = pick_pages(result.total_pages, max_pages) if result.total_pages else [0]
            images = render_pages(content, indexes, dpi=dpi, grayscale=True)
        else:
            from .images import open_upright

            image = open_upright(content)
            indexes, images = [0], ([image] if image is not None else [])
            result.total_pages = 1 if images else 0
        for index, image in zip(indexes, images):
            result.pages.append(read_page(image, lang, prepare=prepare))
            result.page_indexes.append(index)
    except Exception as exc:
        logger.warning("OCR dokladu selhalo: %s: %s", type(exc).__name__, exc)
    return result


def ocr_pdf(content: bytes, *, lang: str = DEFAULT_LANG) -> str:
    """Text naskenovaného PDF (zpětně kompatibilní zkratka)."""
    return ocr_document(content, is_pdf=True, lang=lang).text


def ocr_image(content: bytes, *, lang: str = DEFAULT_LANG) -> str:
    """Text obrázku/fotky (zpětně kompatibilní zkratka)."""
    return ocr_document(content, is_pdf=False, lang=lang).text


def page_images_for_vision(ocr: OcrResult, *, max_pages: int, max_side: int = 2000) -> list[bytes]:
    """Narovnané stránky z OCR jako PNG pro vision model (první + poslední)."""
    from .images import to_png
    from .pdf_text import pick_pages

    out = []
    for i in pick_pages(len(ocr.pages), max_pages):
        image = ocr.pages[i].image
        if image is None:
            continue
        image = image.copy()
        image.thumbnail((max_side, max_side))
        out.append(to_png(image))
    return out
