"""Účtenky a paragony z fotky (v0.16.0) – čte vision model, text jen ověřuje.

U faktury má navrch text a obrázek doplňuje (:mod:`.vision`). U účtenky je to
naopak: zmačkaný termopapír přečte dnešní vision model líp než tesseract, takže
podmínka „číslo z obrázku musí stát v OCR textu“ by zahazovala správné údaje.
Místo toho se čtení ověřuje tím, co účtenka sama nese:

* základ + DPH přes sazby = zaplacená částka,
* kontrolní číslice IČO a shoda s DIČ,
* OCR text, když se něco přečetlo (shoda zvedá jistotu, nikdy nepřebíjí).

Když kontrola nevyjde nebo chybí podstatný údaj, přečte se doklad ještě jednou
po částech v plném rozlišení. Dvě čtení se srovnají – co se liší a nejde
rozhodnout, dostane nízkou jistotu a upozornění.

Zapíná se ``ExtractionConfig.read_receipts``; bez něj se nic nemění.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation

from . import validators as V
from .heuristics import labeled_icos
from .totals import check_vat
from .types import SOURCE_OCR, SOURCE_VISION, ExtractedInvoice, Field, VatLine

logger = logging.getLogger(__name__)

RECEIPT = "receipt"
INVOICE = "invoice"
CARD_SLIP = "card_slip"

# Účtenka nemá účet, VS ani splatnost – zaplaceno na místě.
NOT_ON_RECEIPT = ("variable_symbol", "due_date", "supplier_iban", "supplier_account")

FLEET_CARD_WARNING = (
    "Účtenka je na tankovací kartu nebo na fakturu – přijde k ní souhrnná faktura. "
    "Hlídejte, ať se nákup nezapočítá dvakrát."
)

# Delší strana celého snímku / jedné části; od poměru stran se dlouhá účtenka dělí rovnou.
WHOLE_MAX_SIDE = 2000
LONG_RATIO = 2.2
DETAIL_MIN_SIDE = 1200          # menší snímek už víc detailu nemá
MAX_PARTS = 4
OVERLAP = 0.12


@dataclass
class ReceiptReading:
    """Jedno čtení dokladu z obrázku. DPH je v ``invoice.vat_breakdown``."""

    invoice: ExtractedInvoice
    kind: str = ""                 # receipt / invoice / card_slip / other
    payment_method: str = "unknown"
    description: str = ""

    @property
    def is_receipt(self) -> bool:
        return self.kind in (RECEIPT, CARD_SLIP)


# --- Odpověď modelu -------------------------------------------------------------

def reading_from_payload(payload: dict, invoice: ExtractedInvoice) -> ReceiptReading:
    """Odpověď modelu → čtení. Vlastní server schéma nehlídá, proto shovívavě."""
    from .llm.prompts import DOCUMENT_KINDS, PAYMENT_METHODS

    payload = payload if isinstance(payload, dict) else {}
    invoice.vat_breakdown = _vat_lines(payload.get("vat_lines"))
    kind = str(payload.get("document_kind") or "").strip().lower()
    if kind not in DOCUMENT_KINDS:
        # Model druh neřekl: fakturu prozradí splatnost nebo účet.
        pays_later = any(getattr(invoice, n).is_present for n in NOT_ON_RECEIPT)
        kind = INVOICE if pays_later else RECEIPT
    method = str(payload.get("payment_method") or "").strip().lower()
    description = " ".join(str(payload.get("description") or "").split())[:120]
    return ReceiptReading(invoice, kind, method if method in PAYMENT_METHODS else "unknown", description)


def _rate(value) -> Decimal | None:
    text = str(value if value is not None else "").replace("%", "").replace(",", ".").strip()
    try:
        rate = Decimal(text)
    except InvalidOperation:
        return None
    return rate if rate.is_finite() and 0 <= rate <= 30 else None


def _vat_lines(value) -> list[VatLine]:
    lines = []
    for item in value if isinstance(value, list) else []:
        if not isinstance(item, dict):
            continue
        rate = _rate(item.get("rate"))
        base, vat = V.normalize_amount(item.get("base")), V.normalize_amount(item.get("vat"))
        if rate is None or base is None or vat is None or (base == 0 and vat == 0):
            continue
        lines.append(VatLine(rate, base, vat, SOURCE_VISION))
    return lines


# --- Kontrola jednoho čtení -------------------------------------------------------

def _total(inv: ExtractedInvoice) -> Decimal | None:
    value = inv.total_amount.value if inv.total_amount.is_present else None
    return value if isinstance(value, Decimal) and value != 0 else None


def vat_agrees(inv: ExtractedInvoice) -> bool | None:
    """Sedí rekapitulace s částkou? ``None`` = není s čím srovnat."""
    total = _total(inv)
    if total is None or not inv.vat_breakdown:
        return None
    return not check_vat(inv.vat_breakdown, total)


def ico_from_dic(inv: ExtractedInvoice) -> str:
    """IČO z českého DIČ firmy (CZ + 8 číslic), když projde kontrolní číslicí."""
    dic = str(inv.supplier_dic.value or "") if inv.supplier_dic.is_present else ""
    digits = dic[2:] if dic.upper().startswith("CZ") else ""
    return digits if len(digits) == 8 and V.valid_ico(digits) else ""


def date_ok(value) -> bool:
    """Datum nákupu: ne v budoucnu a ne staré roky (přehlédnutá číslice roku)."""
    return (V.date_sane(value)
            and date.today() - timedelta(days=730) <= value <= date.today() + timedelta(days=1))


def problems(reading: ReceiptReading) -> list[str]:
    """Co na čtení nesedí – důvod přečíst doklad znovu zblízka."""
    inv, out = reading.invoice, []
    if _total(inv) is None:
        out.append("total")
    if vat_agrees(inv) is False:
        out.append("vat")
    if not inv.issue_date.is_present or not date_ok(inv.issue_date.value):
        out.append("date")
    if reading.kind == RECEIPT and not ico_from_dic(inv):
        ico = str(inv.supplier_ico.value or "") if inv.supplier_ico.is_present else ""
        if not V.valid_ico(ico):
            out.append("ico")
    return out


# --- Dvě čtení --------------------------------------------------------------------

def combine(first: ReceiptReading, detail: ReceiptReading) -> tuple[ReceiptReading, list[str]]:
    """Celek + čtení zblízka. Vrací výsledek a varování k tomu, co nejde rozhodnout."""
    warnings: list[str] = []
    inv, other = first.invoice, detail.invoice

    # Částka a DPH patří k sobě – berou se jako celek z toho čtení, kde sedí.
    if _total(inv) is not None and _total(inv) == _total(other):
        inv.total_amount.confidence += 0.1
        if vat_agrees(inv) is not True and vat_agrees(other):
            inv.vat_breakdown = other.vat_breakdown
    elif _total(inv) is None or (vat_agrees(other) and not vat_agrees(inv)):
        if _total(other) is not None:
            inv.total_amount, inv.vat_breakdown = other.total_amount, other.vat_breakdown
    elif _total(other) is not None and not vat_agrees(inv):
        inv.total_amount.confidence = 0.35
        warnings.append(f"Částka není jistá: jedno čtení {_total(inv)}, druhé {_total(other)} – "
                        f"zkontrolujte podle fotky.")

    for name, theirs in other.items():
        if name == "total_amount" or not theirs.is_present:
            continue
        mine = getattr(inv, name)
        if not mine.is_present:
            setattr(inv, name, theirs)
        elif str(mine.value).upper() == str(theirs.value).upper():
            mine.confidence += 0.1
        elif name == "supplier_ico":
            if not V.valid_ico(str(mine.value)) or (
                    ico_from_dic(inv) != str(mine.value) and V.valid_ico(str(theirs.value))
                    and ico_from_dic(other) == str(theirs.value)):
                setattr(inv, name, theirs)
            elif V.valid_ico(str(theirs.value)):
                mine.confidence = 0.35
                warnings.append(f"IČO není jisté: jedno čtení {mine.value}, druhé {theirs.value} – "
                                f"zkontrolujte podle fotky.")
        elif name == "issue_date":
            if not date_ok(mine.value) and date_ok(theirs.value):
                setattr(inv, name, theirs)
            else:
                mine.confidence = 0.35
                warnings.append("Datum není jisté – dvě čtení se liší, zkontrolujte podle fotky.")
    if first.payment_method == "unknown":
        first.payment_method = detail.payment_method
    first.description = first.description or detail.description
    return first, warnings


def finish(reading: ReceiptReading, ocr_text: str = "", own_icos=()) -> list[str]:
    """Doplní IČO, spočítá jistoty a vrátí varování. Upravuje ``reading.invoice``."""
    inv, warnings = reading.invoice, []
    for name in NOT_ON_RECEIPT:
        setattr(inv, name, Field())
    inv.payment_in_cash = reading.payment_method != "transfer"     # zaplaceno na místě

    _finish_ico(inv, ocr_text, set(own_icos), warnings)
    total = _total(inv)
    for name, field in inv.items():
        if not field.is_present:
            field.confidence = 0.0
            continue
        score = field.confidence
        if name == "total_amount":
            agrees = vat_agrees(inv)
            score += 0.25 if agrees else (-0.25 if agrees is False else 0)
            if total is None:
                score = 0.1
                warnings.append("Částka je nulová nebo nečitelná – zkontrolujte.")
            elif ocr_text and V.amount_in_text(abs(total), ocr_text):
                score += 0.1
        elif name == "supplier_ico":
            if V.valid_ico(str(field.value)):
                score += 0.25 if not ico_from_dic(inv) or ico_from_dic(inv) == str(field.value) else 0
            else:
                score -= 0.35
                warnings.append(f"IČO '{field.value}' neprošlo kontrolní číslicí.")
        elif name in ("issue_date", "taxable_date"):
            good = date_ok(field.value)
            score += 0.15 if good else -0.3
            if not good:
                day = field.value
                warnings.append(f"Datum {day.day}. {day.month}. {day.year} je v budoucnu nebo moc staré – "
                                f"zkontrolujte.")
        field.confidence = max(0.05, min(0.97, score))
    if total is None and not any("Částka je nulová" in w for w in warnings):
        warnings.append("Zaplacenou částku se z účtenky nepodařilo přečíst – doplňte ji.")
    if reading.payment_method == "fleet_card":
        warnings.append(FLEET_CARD_WARNING)
    return warnings


def _finish_ico(inv, ocr_text: str, own: set, warnings: list[str]) -> None:
    ico = str(inv.supplier_ico.value or "") if inv.supplier_ico.is_present else ""
    if V.valid_ico(ico) and ico not in own:
        return
    by_dic = ico_from_dic(inv)
    if by_dic and by_dic not in own:
        inv.supplier_ico = Field(by_dic, 0.65, SOURCE_VISION, str(inv.supplier_dic.value))
        return
    found = [i for i in labeled_icos(ocr_text or "") if V.valid_ico(i) and i not in own]
    if len(found) == 1:
        inv.supplier_ico = Field(found[0], 0.5, SOURCE_OCR, found[0])
        warnings.append(f"IČO prodejce {found[0]} je z textu fotky (OCR) – zkontrolujte.")


# --- Obrázky ----------------------------------------------------------------------

def photo(content: bytes, rotation: int = 0):
    """Fotka narovnaná podle EXIF (a podle OCR), barevně, v plném rozlišení."""
    from PIL import ImageOps

    from .images import open_upright, to_rgb

    image = open_upright(content)
    if image is None:
        return None
    image = to_rgb(image)
    if rotation:
        image = image.rotate(rotation, expand=True)
    return ImageOps.autocontrast(image, cutoff=1)


def whole(image) -> tuple[list[bytes], bool]:
    """Celý snímek; dlouhá úzká účtenka (výřez, sken) rovnou po částech."""
    long_side, short_side = max(image.size), max(1, min(image.size))
    if long_side / short_side >= LONG_RATIO and long_side > DETAIL_MIN_SIDE:
        return parts(image), True
    return [_jpeg(image)], False


def parts(image) -> list[bytes]:
    """Části podél delší strany s překryvem, každá v plném rozlišení originálu."""
    width, height = image.size
    long_side, short_side = max(width, height), max(1, min(width, height))
    count = max(2, min(MAX_PARTS, round(long_side / short_side / 1.4)))
    size = long_side / (count - (count - 1) * OVERLAP)
    out = []
    for i in range(count):
        start = round(i * size * (1 - OVERLAP))
        end = long_side if i == count - 1 else min(long_side, round(start + size))
        box = (0, start, width, end) if height >= width else (start, 0, end, height)
        out.append(_jpeg(image.crop(box)))
    return out


def has_detail(image) -> bool:
    return max(image.size) > DETAIL_MIN_SIDE


def _jpeg(image) -> bytes:
    from PIL import Image

    from .images import to_jpeg

    image = image.copy()
    image.thumbnail((WHOLE_MAX_SIDE, WHOLE_MAX_SIDE), Image.Resampling.LANCZOS)
    return to_jpeg(image, quality=90)
