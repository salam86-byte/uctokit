"""Vision model jako DRUHÝ čtenář dokladu: doplní a ověří, nepřebíjí (v0.13.0).

Převzato z HUBu (``apps/invoices/extraction.py``: ``_merge_vision``,
``_obviously_wrong``, ``_value_in_text``, ``_nul_damaged``, opakování po
studeném startu), kde se to ladilo na provozu. Zásady:

* Co přečetl text (textová vrstva, OCR, QR, ISDOC), ZŮSTÁVÁ. Z obrázku se
  bere jen to, co chybí, nebo co je zjevně špatně (nulová částka, IČO/IBAN/
  účet, které neprojdou kontrolní číslicí). Pole „navíc" z obrázku bývají
  vymyšlená (VS u dokladu, který VS nemá) a za ně se dřív zahazovala lepší
  data — IBAN z textu za opsaný s chybějící číslicí.
* Čísla z obrázku (IČO, účet, IBAN, VS, číslo dokladu) musí v textu dokladu
  STÁT — co tam není, si model domyslel. U OCR textu s tolerancí jednoho
  dvou přečtených znaků (OCR samo chybuje).
* DUZP z obrázku jen když doklad o plnění vůbec mluví.
* Shoda textu a obrázku zvedá jistotu (dvě nezávislá čtení), neshoda u OCR
  textu ji snižuje a řekne to člověku.
"""

from __future__ import annotations

import logging
import re
import time
from decimal import Decimal

from . import validators as V
from .types import ExtractedInvoice, Field

logger = logging.getLogger(__name__)

# Údaje, které musí na dokladu stát DOSLOVA — dají se proti textu ověřit.
# Data a názvy se píšou mnoha způsoby, ty ne.
CHECKED_IN_TEXT = ("supplier_ico", "supplier_iban", "supplier_account",
                   "variable_symbol", "invoice_number")
# Zdroje polí, která vznikla z textu dokladu (ne z QR, ISDOCu…).
TEXT_SOURCES = ("llm", "heuristic", "ocr", "pdf-text")
# Pod touhle průměrnou jistotou slov OCR (0–100) se při neshodě věří obrázku:
# zašuměný sken nebo fotka účtenky, kde tesseract plete číslice víc než
# vision model. Nad ní vyhrává text (jako u textové vrstvy).
POOR_OCR_CONFIDENCE = 75.0
# Pole, která na hotovostním dokladu (paragon) nejsou — z obrázku se neberou.
_NOT_ON_CASH = ("variable_symbol", "due_date", "supplier_account", "supplier_iban")


def obviously_wrong(name: str, fld: Field) -> bool:
    """Pole, které je zjevně špatně: nulová částka, kontrolní číslice nesedí.

    Takové pole z textu smí obrázek nahradit; z obrázku se takové nebere
    (z „VAT IE3668997OH" udělal vision IČO 03668997).
    """
    if not fld.is_present:
        return False
    if name == "total_amount":
        return fld.value == Decimal("0")
    if name == "supplier_ico":
        return not V.valid_ico(str(fld.value))
    if name == "supplier_iban":
        return not V.valid_iban(str(fld.value))
    if name == "supplier_account":
        # Jen tuzemský tvar — cizí formát účtu se kontrolní číslicí neověří.
        value = V.normalize_account(str(fld.value))
        if re.fullmatch(r"(?:\d{1,6}-)?\d{2,10}/\d{4}", value):
            return not V.valid_cz_account(value)
    return False


def value_in_text(value, raw_text: str, *, nul_separators: bool = False) -> bool:
    """Stojí hodnota v textu dokladu? Mezery uvnitř se tolerují — IBAN po
    čtveřicích, „IČO 077 38 315", „2552410218/ 2600".

    ``nul_separators``: oddělovač z hodnoty („-", „/") smí v textu stát jako
    NUL — tak vypadá glyf bez převodu na znak (viz :func:`nul_damaged`).
    """
    chars = [c for c in str(value or "") if not c.isspace()]
    if not chars:
        return False
    pattern = r"\s?".join(
        f"(?:{re.escape(c)}|\x00)" if nul_separators and not c.isalnum() else re.escape(c)
        for c in chars)
    return re.search(rf"(?<![0-9A-Za-z]){pattern}(?![0-9A-Za-z])", raw_text or "") is not None


def _compact(text: str) -> str:
    return re.sub(r"[^0-9A-Za-z]", "", text or "").upper()


def value_near_text(value, raw_text: str, *, max_errors: int | None = None) -> bool:
    """Stojí hodnota v OCR textu, až na pár špatně přečtených znaků?

    OCR čte „0" jako „O", „1" jako „l", „8" jako „B". Hodnota z obrázku,
    kterou OCR přečetlo s jednou dvěma chybami, je pořád z dokladu; hodnota,
    která v textu není ani přibližně, je vymyšlená.
    """
    needle = _compact(str(value or ""))
    if len(needle) < 4:
        return value_in_text(value, raw_text)
    if max_errors is None:
        max_errors = 1 if len(needle) < 10 else 2
    hay = _compact(raw_text)
    n = len(needle)
    for i in range(0, max(0, len(hay) - n) + 1):
        window = hay[i:i + n]
        errors = 0
        for a, b in zip(window, needle):
            if a != b:
                errors += 1
                if errors > max_errors:
                    break
        else:
            return True
    return False


def nul_damaged(text_value, vision_value, raw_text: str) -> bool:
    """Hodnotu z textu poškodil znak NUL a obrázek ji přečetl celou.

    Textová vrstva s NUL místo pomlčky („4179D7C5␀513533"): model z textu
    vrátí „4179D7C5513533" nebo jen „4179D7C5", obrázek správně
    „4179D7C5-513533". Obrázek vyhraje jen když (1) text NUL opravdu
    obsahuje, (2) hodnota z obrázku v textu stojí s NUL na místě oddělovače
    a (3) hodnota z textu je jejím začátkem po odmazání oddělovačů.
    """
    if "\x00" not in (raw_text or ""):
        return False

    def bare(v):
        return re.sub(r"[^0-9A-Za-z]", "", str(v or "")).upper()

    from_text, from_image = bare(text_value), bare(vision_value)
    if (not from_text or str(text_value) == str(vision_value)
            or not from_image.startswith(from_text)):
        return False
    return value_in_text(vision_value, raw_text, nul_separators=True)


def call_vision(extractor, images: list[bytes], *, retries: int = 1,
                delay: float = 2.0) -> tuple[ExtractedInvoice | None, str]:
    """Zavolá vision model, po selhání to zkusí znovu. ``(výsledek, chyba)``.

    Vision model po studeném startu první volání někdy odmítne nebo
    nestihne, než se nahraje (HUB, ollama). Bez opakování se prázdný
    výsledek uložil natrvalo a sken se „nedal analyzovat".
    """
    return call_with_retry(lambda: extractor.from_images(images), extractor,
                           retries=retries, delay=delay)


def call_with_retry(call, extractor, *, retries: int = 1, delay: float = 2.0):
    """``(výsledek, chyba)`` – po selhání to zkusí znovu."""
    last = ""
    for attempt in range(retries + 1):
        try:
            return call(), ""
        except Exception as exc:
            from .pipeline import describe_llm_failure

            last = describe_llm_failure(extractor, exc)
            logger.warning("Vision pokus %d/%d selhal: %s", attempt + 1, retries + 1, last)
            if attempt < retries and delay > 0:
                time.sleep(delay)
    return None, last


def _text_is_usable(result, raw: str) -> bool:
    """Má doklad čitelný text, ze kterého vytěžení něco vzalo?

    Rozbitý font („(cid:12)…") ani sken, kde je ve vrstvě jen podpis, nic
    nedají — ověřovat proti nim by zahodilo i správné hodnoty z obrázku.
    """
    from_text = sum(1 for _, f in result.invoice.items()
                    if f.is_present and f.source in TEXT_SOURCES)
    return len(raw.strip()) >= 40 and from_text >= 3


def merge_vision(result, vis: ExtractedInvoice, *, text_is_ocr: bool = False,
                 ocr_confidence: float | None = None) -> list[str]:
    """Doplní ``result`` (na místě) poli z obrázku. Vrací převzatá pole.

    ``text_is_ocr``: text dokladu je z OCR, ne z textové vrstvy — číslům
    se pak v textu toleruje pár špatně přečtených znaků a neshoda textu
    s obrázkem sníží jistotu (u textové vrstvy text vyhrává bez debat).
    ``ocr_confidence`` (0–100): u špatně čitelného OCR (pod
    :data:`POOR_OCR_CONFIDENCE`) vyhraje při neshodě obrázek — ale číslo
    z obrázku musí v OCR textu aspoň přibližně stát.
    """
    from .scoring import mentions_tax_point, overall_confidence, rescore
    from .totals import check_total

    base = result.invoice
    raw = result.raw_text or ""
    text_ok = _text_is_usable(result, raw)
    poor_ocr = text_is_ocr and ocr_confidence is not None and ocr_confidence < POOR_OCR_CONFIDENCE

    def in_text(value) -> bool:
        if text_is_ocr:
            return value_near_text(value, raw)
        return value_in_text(value, raw, nul_separators=True)

    taken, replaced, agreed, disagreed, warnings_poor = [], [], [], [], []
    for name, vf in vis.items():
        if not vf.is_present or obviously_wrong(name, vf):
            continue
        if base.payment_in_cash and name in _NOT_ON_CASH:
            continue  # paragon VS, splatnost ani účet nemá — model si je domyslel
        bf = getattr(base, name)
        if bf.is_present and not obviously_wrong(name, bf):
            if _same(name, bf.value, vf.value):
                agreed.append(name)
                continue
            better = False
            if text_ok and name in CHECKED_IN_TEXT and nul_damaged(bf.value, vf.value, raw):
                better = True
            elif name == "total_amount" and text_ok:
                # Rozhodne rekapitulace DPH: částka, která na ni sedí, vyhrává.
                text_status, _ = check_total(raw, bf.value)
                vis_status, _ = check_total(raw, vf.value)
                better = text_status == "rozpor" and vis_status == "ok"
                if poor_ocr and text_status != "ok":
                    better = True
            elif poor_ocr:
                better = True
            if not better:
                if text_is_ocr:
                    disagreed.append((name, bf.value, vf.value))
                continue
        if text_ok and name in CHECKED_IN_TEXT and not in_text(vf.value):
            logger.info("%s „%s“ z obrázku v textu dokladu není — nepoužito.", name, vf.value)
            continue
        # Doklad, který o plnění neříká ani slovo, DUZP nemá (model opíše
        # datum vystavení). Jen nad čitelným textem.
        if name == "taxable_date" and text_ok and not mentions_tax_point(raw):
            continue
        if bf.is_present:
            replaced.append(str(bf.value))
            if poor_ocr:
                warnings_poor.append(
                    f"{name}: OCR přečetlo '{bf.value}', obrázek '{vf.value}' — doklad "
                    f"je špatně čitelný, použit obrázek. Zkontrolujte podle náhledu.")
        setattr(base, name, vf)
        taken.append(name)

    warnings = list(result.warnings or [])
    # Dvě nezávislá čtení se shodla → jistější. Neshoda u OCR → méně jisté.
    for name in agreed:
        f = getattr(base, name)
        f.confidence = min(0.97, f.confidence + 0.1)
    for name, text_value, image_value in disagreed:
        f = getattr(base, name)
        f.confidence = max(0.3, f.confidence - 0.15)
        warnings.append(
            f"{name}: z textu (OCR) '{text_value}', z obrázku '{image_value}' — "
            f"použit text, zkontrolujte podle náhledu.")

    if taken:
        # Varování k nahrazeným hodnotám už neplatí („Částka je nulová",
        # „IČO 'x' neprošlo…"). Z obrázku jen ta k převzatým polím.
        warnings = [w for w in warnings
                    if not any(f"'{v}'" in w for v in replaced)
                    and not ("total_amount" in taken and w.startswith("Částka je nulová"))]
        only_taken = ExtractedInvoice()
        for n in taken:
            f = getattr(base, n)
            setattr(only_taken, n, Field(f.value, f.confidence, f.source, f.raw))
        new = rescore(only_taken, raw if text_ok else None)
        for n in taken:
            setattr(base, n, getattr(only_taken, n))
        if raw.strip():
            new = [w.replace("doklad nemá textovou vrstvu, takže se to nedá ověřit",
                             "z textu dokladu se ho přečíst nepodařilo") for w in new]
        warnings += new + warnings_poor
    result.warnings = warnings
    if taken or agreed:
        result.method = f"{result.method}+vision" if result.method else "vision"
    result.overall_confidence = overall_confidence(base)
    return taken


def _same(name: str, a, b) -> bool:
    if name in ("supplier_name",):
        from .guards import names_match

        return names_match(str(a), str(b))
    if name in ("supplier_account", "supplier_iban"):
        from .guards import account_key

        return account_key(a) == account_key(b)
    if isinstance(a, Decimal) or isinstance(b, Decimal):
        return a == b
    return str(a).strip().upper() == str(b).strip().upper()
