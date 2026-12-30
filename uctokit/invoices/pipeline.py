"""Orchestrace extrakce – žebřík ISDOC → text+LLM → sken (OCR+LLM, vision)+LLM.

Čisté funkce nad dataclassami. LLM se předává jako :class:`LLMInvoiceExtractor`
(v testech falešný), nebo se sestaví z konfigurace.

v0.13.0 (logika převzatá z HUBu, viz ``vision.py`` a ``guards.py``):

* sken a fotka se čtou OCR (otočení, narovnání) A vision modelem; vision
  doplňuje a ověřuje, nepřebíjí — a ``raw_text`` je OCR text, takže nad
  skenem fungují i textové kontroly a vzory dodavatelů,
* textové PDF s nízkou jistotou zachrání vision (``vision_fallback_threshold``),
* vision vidí první stránky A POSLEDNÍ (součet dlouhé faktury), po selhání
  se zkusí znovu (studený start modelu),
* ISDOC / Factur-X vložený v PDF má přednost před textem,
* rekapitulace DPH ověřuje částku (``totals.py``),
* volitelně: vlastní identita (dodavatel jsme my), paměť dodavatelů,
  doptání chybějícího účtu.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field, replace
from decimal import Decimal
from typing import Callable

from . import einvoice as _einvoice
from . import foreign as _foreign
from . import guards as _guards
from . import images as _images
from . import ocr as _ocr
from . import pdf_text as _pdf
from . import qr as _qr
from . import receipts as _receipts
from . import validators as _V
from . import buyer as _buyer
from . import kinds as _kinds
from . import reverse_charge as _reverse_charge
from . import vision as _vision
from . import xlsx_text as _xlsx
from .guards import OwnIdentity
from .heuristics import cz_accounts, extract_from_text, looks_like_cash_receipt, prepaid_total
from .isdoc import parse_isdoc
from .memory import SupplierLookup, find_known, reconcile_with_known
from .llm.base import LLMConfig, LLMInvoiceExtractor, build_provider
from .scoring import overall_confidence, rescore
from .types import (
    ExtractedInvoice,
    ExtractionResult,
    Field,
    SOURCE_HEURISTIC,
    SOURCE_ISDOC,
    SOURCE_OCR,
    SOURCE_QR,
    SOURCE_VISION,
    SourceDocument,
)


@dataclass(frozen=True)
class ExtractionConfig:
    """Nastavení běhu extrakce (frameworkově neutrální; Django slupka ho sestaví)."""

    llm: LLMConfig = field(default_factory=LLMConfig)
    enable_llm: bool = True
    enable_ocr: bool = True
    min_text_chars: int = 40
    # Kolik stránek ukázat vision modelu: prvních N-1 a poslední.
    vision_max_pages: int = 3
    # Textové PDF pod touhle celkovou jistotou dostane druhé čtení obrázkem
    # (rozbitý font, podpis místo textu…). None = nikdy.
    vision_fallback_threshold: float | None = 0.6
    # Sken/fotka: vision čte vedle OCR vždy (doplní a ověří), ne jen místo něj.
    scan_vision: bool = True
    vision_retries: int = 1
    vision_retry_delay: float = 2.0
    ocr_lang: str = _ocr.DEFAULT_LANG
    ocr_max_pages: int = _ocr.OCR_MAX_PAGES
    # Vlastní identita („my" = odběratel): oprava dodavatele, který vyšel
    # jako my, a výmaz našeho DIČ/účtu z polí dodavatele. None = nekontroluje se.
    own_identity: OwnIdentity | None = None
    # IČO → název z rejstříku (ARES) pro dodavatele opraveného z textu.
    supplier_name_lookup: Callable[[str], str] | None = None
    # Paměť dodavatelů: (ičo, klíč_účtu) → KnownSupplier | None.
    known_suppliers: SupplierLookup | None = None
    # Chybí-li účet a doklad ho mít má, zeptat se vision modelu dvakrát.
    ask_missing_account: bool = False
    # Fotky a skeny číst nejdřív pokynem pro účtenky (DPH, způsob platby, druh
    # dokladu; v0.16.0, ``receipts.py``). Faktura na fotce jde dál jako dřív.
    read_receipts: bool = False


# Nejvýš kolik obrázků jednoho dokladu dostane AI (hlavní fotka + další strany).
MAX_PHOTOS = 6


class _Context:
    """Co se během jednoho vytěžení spočítá jednou a sdílí: OCR, obrázky."""

    def __init__(self, document, config, extractor, more_pages=()):
        self.document = document
        self.config = config
        self.extractor = extractor
        # Další fotky téhož dokladu (dlouhá účtenka na víc snímků, v0.18.0). Jen
        # u fotky; PDF má strany v sobě.
        self.more_pages = [p for p in more_pages if p.looks_like_image][:MAX_PHOTOS - 1] \
            if document.looks_like_image else []
        self.more_ocr: list = []
        self.ocr: _ocr.OcrResult | None = None
        self._images: list[bytes] | None = None
        self._vision: ExtractedInvoice | None = None
        self.vision_tried = False

    @property
    def vision_available(self) -> bool:
        return bool(self.extractor and self.config.enable_llm
                    and getattr(self.extractor, "supports_vision", False))

    def images(self) -> list[bytes]:
        """Stránky pro vision: narovnané z OCR, jinak render (první + poslední)."""
        if self._images is None:
            max_pages = self.config.vision_max_pages
            if self.ocr is not None and self.ocr.pages:
                self._images = _ocr.page_images_for_vision(self.ocr, max_pages=max_pages)
            elif self.document.looks_like_image:
                self._images = [_images.prepare_photo(page.content) or page.content
                                for page in [self.document, *self.more_pages]]
            elif _is_pdf(self.document):
                self._images = _pdf.render_page_images(
                    self.document.content, max_pages=max_pages, include_last=True)
            else:
                self._images = []
        return self._images

    def read_vision(self) -> tuple[ExtractedInvoice | None, str]:
        """Jedno čtení vision modelem na celé vytěžení (s opakováním)."""
        if self.vision_tried:
            return self._vision, ""
        self.vision_tried = True
        images = self.images()
        if not images:
            return None, ""
        vis, error = _vision.call_vision(
            self.extractor, images, retries=self.config.vision_retries,
            delay=self.config.vision_retry_delay)
        if vis is not None and not any(f.is_present for _, f in vis.items()):
            vis = None
        self._vision = vis
        return vis, error


    def read_receipt(self):
        """Doklad z obrázku pokynem pro účtenky → ``(čtení | None, varování, chyba)``.

        Nesedí-li čtení samo se sebou, přečte se snímek ještě jednou po částech
        v plném rozlišení. Přečtená faktura poslouží dál jako vision čtení.
        """
        image = None
        if self.document.looks_like_image:
            rotation = self.ocr.pages[0].rotation if self.ocr is not None and self.ocr.pages else 0
            image = _receipts.photo(self.document.content, rotation)
        pictures, split = _receipts.whole(image) if image is not None else (self.images(), False)
        if image is not None and self.more_pages:
            # Víc fotek = části jednoho dokladu za sebou; čte se všechno najednou.
            pictures, split = list(pictures), True
            for page, ocr in zip(self.more_pages, self.more_ocr or [None] * len(self.more_pages)):
                rotation = ocr.pages[0].rotation if ocr is not None and ocr.pages else 0
                more = _receipts.photo(page.content, rotation)
                if more is not None:
                    pictures += _receipts.whole(more)[0]
            pictures = pictures[:_receipts.MAX_PARTS * 2]
        if not pictures:
            return None, [], ""
        reading, error = self._call_receipt(pictures, split)
        if reading is None:
            return None, [], error
        warnings: list[str] = []
        if (reading.is_receipt and not split and image is not None
                and _receipts.has_detail(image) and _receipts.problems(reading)):
            detail, _ = self._call_receipt(_receipts.parts(image), True)
            if detail is not None and detail.is_receipt:
                reading, warnings = _receipts.combine(reading, detail)
        self.vision_tried, self._vision = True, reading.invoice
        if not any(f.is_present for _, f in reading.invoice.items()):
            self._vision = None
        return reading, warnings, ""

    def _call_receipt(self, pictures, split):
        return _vision.call_with_retry(
            lambda: self.extractor.from_receipt_images(pictures, parts=split), self.extractor,
            retries=self.config.vision_retries, delay=self.config.vision_retry_delay)


def _is_pdf(document) -> bool:
    return document.looks_like_pdf or (document.content or b"").lstrip()[:5] == b"%PDF-"


def extract(
    document: SourceDocument,
    config: ExtractionConfig | None = None,
    *,
    llm: LLMInvoiceExtractor | None = None,
    more_pages=(),
) -> ExtractionResult:
    """Hlavní vstupní bod. Vždy vrátí :class:`ExtractionResult` (i prázdný).

    ``more_pages``: další fotky téhož dokladu (:class:`SourceDocument`), když je
    dlouhá účtenka vyfocená na víc snímků. Bere se jen u fotky.
    """
    config = config or ExtractionConfig()
    content = document.content or b""

    # 1) ISDOC (podle přípony i podle obsahu – XML začíná '<').
    if document.looks_like_isdoc or content.lstrip()[:1] == b"<":
        inv = parse_isdoc(content)
        if inv is not None:
            warnings = rescore(inv, None)
            result = ExtractionResult(
                invoice=inv,
                method=SOURCE_ISDOC,
                overall_confidence=overall_confidence(inv),
                warnings=warnings,
            )
            return _finish(result, _Context(document, config, None))

    # 2) QR Platba / QR Faktura (deterministické) – nejjistější zdroj po ISDOCu.
    #    Běžné QR Platba ale neobsahuje dodavatele, IČO ani datum vystavení,
    #    proto AI přeskakujeme jen u skutečně kompletního QR Faktura (SID).
    qr_inv = None
    try:
        qr_inv = _qr.extract_from_qr(document)
    except Exception:
        qr_inv = None

    # 3) ISDOC / Factur-X vložený v PDF (v0.13.0) — přesný jako samotný ISDOC.
    embedded, embedded_kind = None, ""
    if _is_pdf(document):
        embedded, embedded_kind = _einvoice.from_pdf(content)

    run_config = config
    if (qr_inv is not None and _qr_covers_invoice(qr_inv)) or (
            embedded is not None and _structured_covers_invoice(embedded)):
        run_config = replace(config, enable_llm=False)

    ctx = _Context(document, config, _resolve_llm(config, llm), more_pages)
    result = _run_ladder(document, run_config, ctx)
    if embedded is not None:
        result = _apply_structured(result, embedded, embedded_kind)
    if qr_inv is not None:
        result = _apply_qr(result, qr_inv)
    return _finish(result, ctx)


def _run_ladder(document, config, ctx) -> ExtractionResult:
    """Zbytek žebříčku pod QR: text+LLM → sken (OCR+LLM, vision)."""
    content = document.content or b""
    extractor = ctx.extractor

    # PDF s textovou vrstvou.
    if document.looks_like_pdf:
        raw_text = _pdf.extract_text(content)
        if not _pdf.is_scanned(raw_text, min_chars=config.min_text_chars):
            result = _from_text(
                raw_text, extractor, config,
                heur_source=SOURCE_HEURISTIC,
                method_with_llm="pdf-text+llm", method_plain="pdf-text",
            )
            return _vision_rescue(result, config, ctx)
        return _from_pixels(document, raw_text, extractor, config, ctx, is_pdf=True)

    # Tabulková faktura (XLSX) – sešit zploštíme na text a jedeme textovou cestou.
    if document.looks_like_xlsx or document.looks_like_xls:
        raw_text = (_xlsx.extract_text_xls(content) if document.looks_like_xls
                    else _xlsx.extract_text(content))
        return _from_text(
            raw_text, extractor, config,
            heur_source=SOURCE_HEURISTIC,
            method_with_llm="xlsx+llm", method_plain="xlsx",
        )

    # Obrázek (sken jako PNG/JPG, fotka účtenky).
    if document.looks_like_image:
        return _from_pixels(document, "", extractor, config, ctx, is_pdf=False)

    # Neznámý typ: zkus text (pdfplumber si někdy poradí), jinak prázdné.
    raw_text = _pdf.extract_text(content)
    return _from_text(
        raw_text, extractor, config,
        heur_source=SOURCE_HEURISTIC,
        method_with_llm="text+llm", method_plain="text",
    )


def _qr_covers_payment(qr: ExtractedInvoice) -> bool:
    """QR nese to podstatné k zaplacení (účet/IBAN + částka) → AI netřeba."""
    has_account = qr.supplier_account.is_present or qr.supplier_iban.is_present
    return has_account and qr.total_amount.is_present


def _qr_covers_invoice(qr: ExtractedInvoice) -> bool:
    """QR má platbu i identitu dokladu, takže AI už nemá co podstatného doplnit.

    Jen skutečná QR Faktura (SID). Hlavička vnořená v QR Platbě + F
    (`X-INV`, v0.12.0) údaje doplní, ale AI se kvůli ní nevynechává: dokud
    se nečetla, model u takových dokladů běžel vždy — a dodával název
    v plném znění (QR ho nese oříznutý verzálkami) a číslo faktury z papíru.
    """
    if getattr(qr, "qr_nested_fields", None):
        return False
    has_supplier = qr.supplier_name.is_present or qr.supplier_ico.is_present
    return (
        _qr_covers_payment(qr)
        and has_supplier
        and qr.invoice_number.is_present
        and qr.issue_date.is_present
        and qr.due_date.is_present
    )


# Pole, která QR NESMÍ přepsat, když už mají hodnotu z bohatšího zdroje.
# QR/SPD nese jen oříznutý název příjemce (verzálky, bez diakritiky).
_QR_NAME_KEEP = {"supplier_name"}


def _apply_qr(result: ExtractionResult, qr: ExtractedInvoice) -> ExtractionResult:
    """Přiloží QR pole navrch (deterministická, nejvyšší priorita)."""
    inv = result.invoice
    warnings = list(result.warnings)
    contributed = False
    for name, qf in qr.items():
        if not qf.is_present:
            continue
        existing = getattr(inv, name)
        # Název dodavatele z QR/SPD je verzálkami, bez diakritiky a oříznutý na
        # délku — pokud už název máme z bohatšího zdroje (text/LLM/ISDOC),
        # NEPŘEPISUJ ho. QR název slouží jen jako záloha, když jinde není.
        if name in _QR_NAME_KEEP and existing.is_present:
            continue
        # Údaj z hlavičky vnořené v platbě (QR Platba + F) jen DOPLŇUJE —
        # hodnotu z textu nepřebije. Do v0.12.0 se vnořená hlavička nečetla
        # a u těchhle dokladů se bral vždy text; číslo faktury v ní navíc
        # bývá interní („VF12-262026000123" proti „2026000123" na papíře).
        # Samotná QR Faktura (SID) přebíjí dál, jako dřív.
        if existing.is_present and name in getattr(qr, "qr_nested_fields", ()):
            continue
        if existing.is_present and not _values_agree(name, existing.value, qf.value):
            warnings.append(
                f"{name}: údaj z QR '{qf.value}' se liší od '{existing.value}' "
                f"- použit QR (jistější)."
            )
        setattr(inv, name, Field(qf.value, qf.confidence, SOURCE_QR, qf.raw))
        contributed = True
    if qr.vat_breakdown and not inv.vat_breakdown:
        inv.vat_breakdown = list(qr.vat_breakdown)
    if not contributed:
        return result
    # QR se povedl přečíst – zahoď matoucí „nepodařilo přečíst" hlášky.
    warnings = [w for w in warnings if "nepodařilo přečíst" not in w]
    base = result.method
    result.method = SOURCE_QR if (not base or base == SOURCE_QR) else f"{SOURCE_QR}+{base}"
    result.overall_confidence = overall_confidence(inv)
    result.warnings = warnings
    return result


# --- Dílčí cesty -------------------------------------------------------------

def describe_llm_failure(extractor, exc: Exception) -> str:
    """Proč AI nedojela – i s modelem a adresou endpointu.

    Bez tohohle zbyde po výpadku modelu jen „selhalo“ a nikdo nepozná, jestli
    restartovat server, prodloužit timeout, nebo opravit název modelu. Doklad
    se přitom uloží vytěžený jen heuristikami a tváří se hotově.
    """
    endpoint = getattr(extractor, "endpoint", None)
    if endpoint is None:
        endpoint = getattr(getattr(extractor, "provider", None), "endpoint", None)
    where = ""
    if endpoint is not None:
        model = getattr(endpoint, "model", "") or "?"
        url = getattr(endpoint, "base_url", "") or {
            "claude": "Claude API", "openai-cloud": "OpenAI API"}.get(getattr(endpoint, "api", ""), "?")
        where = f" ({model} na {url})"
    detail = str(exc).strip() or type(exc).__name__
    return f"{type(exc).__name__}{where}: {detail[:200]}"


def _from_text(
    raw_text, extractor, config, *, heur_source, method_with_llm, method_plain,
) -> ExtractionResult:
    warnings: list[str] = []
    own = getattr(config, "own_identity", None)
    heur = extract_from_text(raw_text, source=heur_source,
                             own_icos=own.icos if own else (),
                             own_names=own.names if own else ())

    llm_inv, llm_used = None, False
    if extractor and config.enable_llm and (raw_text or "").strip():
        try:
            llm_inv = extractor.from_text(raw_text)
            llm_used = any(f.is_present for _, f in llm_inv.items())
        except Exception as exc:
            warnings.append(
                "LLM extrakce z textu selhala – použity heuristiky. "
                + describe_llm_failure(extractor, exc)
            )

    merged, merge_warnings = _merge(llm_inv, heur, text=raw_text or "")
    warnings.extend(merge_warnings)
    _apply_prepaid(merged, raw_text or "")
    warnings.extend(_foreign.finish(merged, raw_text or "", own.icos if own else ()))
    if (not merged.supplier_account.is_present and not merged.supplier_iban.is_present
            and looks_like_cash_receipt(raw_text or "")):
        merged.payment_in_cash = True
    warnings.extend(rescore(merged, raw_text))

    method = method_with_llm if llm_used else method_plain
    if not any(f.is_present for _, f in merged.items()):
        method = ""
    return ExtractionResult(
        invoice=merged,
        method=method,
        overall_confidence=overall_confidence(merged),
        warnings=warnings,
        raw_text=raw_text or None,
    )


def _apply_prepaid(inv: ExtractedInvoice, text: str) -> None:
    """Doklad celý uhrazený zálohou: částka = cena vč. DPH, k úhradě 0.

    Přepisuje se jen nula (nebo prázdno) — tu na takovém dokladu vytěžilo
    „k úhradě". Jinou nenulovou částku od modelu nechává být: tři řádky,
    které na sebe sedí, jsou silný doklad, ale ne silnější než rozpor,
    na který se má podívat člověk.
    """
    total = prepaid_total(text)
    if total is None:
        return
    current = inv.total_amount.value if inv.total_amount.is_present else None
    if current not in (None, Decimal("0.00"), total):
        return
    if current != total:
        inv.total_amount = Field(total, 0.75, SOURCE_HEURISTIC, str(total))
    inv.amount_due = Decimal("0.00")


def _from_pixels(document, layer_text, extractor, config, ctx, *, is_pdf) -> ExtractionResult:
    """Sken (PDF bez textové vrstvy) nebo fotka: OCR + LLM, vision doplní.

    Do v0.12.0 vyhrál buď vision, NEBO OCR — a po vision zůstal ``raw_text``
    prázdný, takže nad skenem nefungovalo nic, co čte text dokladu (vzory
    dodavatelů, kontrola DUZP, rekapitulace DPH, „jiné IČO v textu").
    Teď se čte obojí a vision jen doplní a ověří (HUB, ``vision.py``).
    """
    warnings: list[str] = []
    what = "Naskenovaný doklad" if is_pdf else "Obrázek"

    if config.enable_ocr:
        ctx.ocr = _ocr.ocr_document(document.content, is_pdf=is_pdf, lang=config.ocr_lang,
                                    max_pages=config.ocr_max_pages)
    ocr_text = ctx.ocr.text if ctx.ocr is not None else ""
    if ctx.more_pages and config.enable_ocr:
        ctx.more_ocr = [_ocr.ocr_document(page.content, is_pdf=False, lang=config.ocr_lang,
                                          max_pages=1) for page in ctx.more_pages]
        ocr_text = "\n".join(t for t in [ocr_text, *(o.text for o in ctx.more_ocr)] if t.strip())

    if (config.read_receipts and config.enable_llm and ctx.vision_available
            and hasattr(extractor, "from_receipt_images")):
        reading, notes, error = ctx.read_receipt()
        if reading is not None and reading.is_receipt and ctx.read_vision()[0] is not None:
            return _from_receipt(reading, notes, layer_text, ocr_text, config)
        if error:
            # Vision model neodpovídá – druhý pokus by jen čekal na tutéž chybu.
            ctx.vision_tried = True
            warnings.append("Čtení fotky přes AI selhalo"
                            + (" – použit jen OCR text. " if ocr_text.strip() else ". ") + error)

    if ocr_text.strip():
        result = _from_text(
            ocr_text, extractor, config,
            heur_source=SOURCE_OCR,
            method_with_llm="ocr+llm", method_plain="ocr",
        )
        if layer_text and layer_text.strip():
            # Textová vrstva skenu (podpis, razítko) — ať se dá taky číst.
            result.raw_text = layer_text.strip() + "\n" + (result.raw_text or "")
        if config.enable_llm and ctx.vision_available and config.scan_vision:
            vis, error = ctx.read_vision()
            if vis is not None:
                _vision.merge_vision(result, vis, text_is_ocr=True,
                                     ocr_confidence=ctx.ocr.confidence)
            elif error:
                warnings.append("Vision extrakce selhala – použit jen OCR text. " + error)
        result.warnings = warnings + result.warnings
        return result

    # Bez OCR textu (OCR není nainstalované nebo nic nepřečetlo): jen vision.
    if config.enable_llm and ctx.vision_available:
        vis, error = ctx.read_vision()
        if vis is not None:
            warnings.extend(rescore(vis, layer_text or None))
            return ExtractionResult(
                invoice=vis,
                method=SOURCE_VISION,
                overall_confidence=overall_confidence(vis),
                warnings=warnings,
                raw_text=layer_text or None,
            )
        if error:
            warnings.append(f"Vision extrakce selhala. {error}")

    if is_pdf:
        hint = "Naskenovaný doklad se nepodařilo přečíst (chybí vision model i OCR)."
    else:
        hint = "Obrázek se nepodařilo přečíst (chybí vision model i OCR)."
    if config.enable_ocr and _ocr_installed():
        hint = f"{what} se nepodařilo přečíst – OCR v něm nenašlo text."
    return ExtractionResult(
        invoice=ExtractedInvoice(),
        method="",
        overall_confidence=0.0,
        warnings=warnings + [hint],
        raw_text=layer_text or None,
    )


def _from_receipt(reading, notes, layer_text, ocr_text, config) -> ExtractionResult:
    """Účtenka: platí čtení z obrázku, OCR text jen potvrzuje."""
    own = config.own_identity
    warnings = notes + _receipts.finish(reading, ocr_text, own.icos if own else ())
    inv = reading.invoice
    raw_text = "\n".join(t.strip() for t in (layer_text, ocr_text) if t and t.strip())
    return ExtractionResult(
        invoice=inv,
        method="ocr+vision" if ocr_text.strip() else SOURCE_VISION,
        overall_confidence=overall_confidence(inv),
        warnings=warnings,
        raw_text=raw_text or None,
        notes={"receipt": {"kind": reading.kind, "payment_method": reading.payment_method,
                           "description": reading.description}},
    )


def _ocr_installed() -> bool:
    return _ocr.tesseract_available()


def _vision_rescue(result: ExtractionResult, config, ctx) -> ExtractionResult:
    """Textové PDF s nízkou jistotou: druhé čtení obrázkem (HUB, práh 0,6).

    Textová vrstva bývá rozbitá (font bez mapování na znaky, „(cid:12)"),
    nebo nese jen podpis a údaje jsou v obrázku. Obrázek pak doplní, co
    text nedal — ověřené proti textu, kde to jde.
    """
    threshold = config.vision_fallback_threshold
    if threshold is None or not (config.enable_llm and ctx.vision_available):
        return result
    if (result.overall_confidence or 0) >= threshold:
        return result
    vis, error = ctx.read_vision()
    if vis is None:
        if error:
            result.warnings = list(result.warnings) + [
                "Doklad se z textu přečíst nepodařilo a vision extrakce selhala. " + error]
        return result
    if not any(f.is_present for _, f in result.invoice.items()):
        warnings = list(result.warnings) + rescore(vis, result.raw_text or None)
        return ExtractionResult(
            invoice=vis, method=SOURCE_VISION, overall_confidence=overall_confidence(vis),
            warnings=warnings, raw_text=result.raw_text)
    _vision.merge_vision(result, vis, text_is_ocr=False)
    return result


def _structured_covers_invoice(inv: ExtractedInvoice) -> bool:
    """Vložený ISDOC/Factur-X má vše podstatné — AI se nemusí ptát."""
    has_payment = (inv.supplier_account.is_present or inv.supplier_iban.is_present
                   or inv.payment_in_cash)
    return (has_payment and inv.total_amount.is_present
            and (inv.supplier_ico.is_present or inv.supplier_dic.is_present)
            and inv.invoice_number.is_present and inv.issue_date.is_present)


def _apply_structured(result: ExtractionResult, embedded: ExtractedInvoice,
                      kind: str) -> ExtractionResult:
    """Pole z vloženého ISDOCu/Factur-X navrch — přesnější než text i obrázek."""
    inv = result.invoice
    warnings = list(result.warnings)
    for name, ef in embedded.items():
        if not ef.is_present:
            continue
        existing = getattr(inv, name)
        if existing.is_present and not _values_agree(name, existing.value, ef.value) \
                and name != "supplier_name":
            warnings.append(
                f"{name}: přiložený {kind.upper()} uvádí '{ef.value}', text '{existing.value}' "
                f"- použit {kind.upper()}.")
        setattr(inv, name, ef)
    # Strojová faktura se přečetla — „nepodařilo přečíst" ze skenu neplatí.
    warnings = [w for w in warnings if "nepodařilo přečíst" not in w]
    if embedded.payment_in_cash:
        inv.payment_in_cash = True
    if embedded.amount_due is not None:
        inv.amount_due = embedded.amount_due
    if embedded.vat_breakdown:
        inv.vat_breakdown = list(embedded.vat_breakdown)
    if embedded.lines_total is not None:
        inv.lines_total = embedded.lines_total
    if embedded.document_kind:
        inv.document_kind = embedded.document_kind
    if embedded.buyer:
        inv.buyer = embedded.buyer
    base = result.method
    result.method = kind if not base else f"{kind}+{base}"
    result.overall_confidence = overall_confidence(inv)
    result.warnings = warnings
    result.notes["embedded"] = kind
    return result


def _finish(result: ExtractionResult, ctx) -> ExtractionResult:
    """Ochrany nad hotovým výsledkem (guards.py) a paměť dodavatelů.

    Do ``result.notes`` zapíše, co udělaly: ``guard_warnings`` (varování
    ochran, ať je aplikace umí ukázat zvlášť), ``cleared`` (pole, která
    vytěžení našlo a ochrana zahodila — aplikace je při přepsání má smazat
    i u sebe) a ``guards_applied`` (ochrany proběhly, druhé kolo netřeba).
    """
    config = ctx.config
    inv = result.invoice
    before = {name for name, f in inv.items() if f.is_present}
    guard_warnings: list[str] = []
    own = config.own_identity

    if own:
        def from_image():
            if not ctx.vision_available:
                return None
            vis, _ = ctx.read_vision()
            return vis

        fixed, is_us = _guards.fix_own_identity(
            result, own, read_images=from_image, name_lookup=config.supplier_name_lookup)
        guard_warnings += fixed
        if is_us:
            result.notes["supplier_is_us"] = _guards.SUPPLIER_IS_US
        guard_warnings += _guards.clear_own_details(inv, own)

    guard_warnings += _guards.drop_invented_account(inv)
    # I po čtení z obrázku a po výmazu našeho DIČ: kdo je zahraniční dodavatel.
    guard_warnings += [w for w in _foreign.finish(inv, result.raw_text or "", own.icos if own else ())
                       if w not in result.warnings]

    if config.ask_missing_account and ctx.vision_available and _guards.should_ask_account(result):
        images = ctx.images()
        if images:
            provider = getattr(ctx.extractor, "provider", ctx.extractor)
            account, notes = _guards.ask_account(provider, images)
            if account:
                inv.supplier_account = Field(account, 0.7, SOURCE_VISION, account)
            guard_warnings += notes

    warnings = list(result.warnings) + guard_warnings
    if config.known_suppliers is not None:
        try:
            known = find_known(inv, config.known_suppliers)
        except Exception:
            known = None
        recon = reconcile_with_known(inv, known)
        warnings += recon["warnings"]
        if recon["known"]:
            result.notes["known_fields"] = recon["known"]

    warnings += _check_vat(result)

    # Co je to za dokument (v0.19.0): elektronická faktura, nadpis a AI.
    result.notes["kind"] = _kinds.classify(
        result.raw_text or "", ai=getattr(ctx.extractor, "kinds", None) or (),
        structured=inv.document_kind, invoice=inv).as_dict()
    # Je doklad na nás? (v0.19.0) – text, AI a e-faktura; co s tím, řekne aplikace.
    buyer = _buyer.find_buyer(
        result.raw_text or "", own,
        ai=[*(getattr(ctx.extractor, "buyers", None) or ()), *([inv.buyer] if inv.buyer else [])],
        supplier_ico=str(inv.supplier_ico.value or ""), supplier_name=str(inv.supplier_name.value or ""))
    if buyer:
        result.notes["buyer"] = buyer
    # Stavební práce a přenesení daňové povinnosti (v0.19.0) – jen co říká text.
    if result.raw_text:
        result.notes["reverse_charge"] = _reverse_charge.detect(result.raw_text)

    if ctx.more_pages:
        result.notes["pages"] = 1 + len(ctx.more_pages)
    provider = getattr(ctx.extractor, "provider", None)
    usage = getattr(provider, "usage", None)
    if isinstance(usage, dict) and usage.get("calls"):
        result.notes["llm_usage"] = dict(usage)      # co čtení stálo (tokeny; Claude a OpenAI)
        by_model = getattr(provider, "usage_by_model", None)
        if isinstance(by_model, dict):
            result.notes["llm_usage_by_model"] = {m: dict(u) for m, u in by_model.items()}
    failures = getattr(provider, "failures", None)
    if isinstance(failures, list) and failures:
        result.notes["llm_failures"] = list(failures)   # kdo selhal (i když ho někdo zastoupil)
    result.notes["guards_applied"] = bool(own) or config.ask_missing_account
    result.notes["guard_warnings"] = guard_warnings
    result.notes["cleared"] = sorted(before - {n for n, f in inv.items() if f.is_present})
    result.warnings = warnings
    result.overall_confidence = overall_confidence(inv)
    return result


def _check_vat(result: ExtractionResult) -> list[str]:
    """Rozpis DPH a jeho kontrola (v0.14.0) → ``notes["vat_check"]`` + varování.

    Rozpis ze strojového zdroje (ISDOC, Factur-X, QR Faktura), jinak
    z rekapitulace v textu. Varování, ne zákaz: o schválení rozhoduje člověk.
    """
    from .totals import breakdown_from_text, check_vat

    inv = result.invoice
    if not inv.vat_breakdown and result.raw_text:
        inv.vat_breakdown = breakdown_from_text(result.raw_text)
    if not inv.vat_breakdown:
        return []
    total = inv.total_amount.value if inv.total_amount.is_present else None
    deposit = inv.amount_due is not None and total is not None and inv.amount_due != total
    issues = check_vat(inv.vat_breakdown, total, lines_total=inv.lines_total, deposit=deposit,
                       currency=str(inv.currency.value or "CZK"))
    result.notes["vat_check"] = {
        "breakdown": [[None if l.rate is None else str(l.rate), str(l.base), str(l.vat), l.source]
                      for l in inv.vat_breakdown],
        "lines_total": None if inv.lines_total is None else str(inv.lines_total),
        "deposit": deposit,
        "issues": [i.message for i in issues],
    }
    return [i.message for i in issues]


# --- Slučování LLM + heuristik ----------------------------------------------

def _values_agree(name: str, a, b) -> bool:
    if name == "total_amount":
        return isinstance(a, Decimal) and isinstance(b, Decimal) and a == b
    if name in ("issue_date", "taxable_date", "due_date"):
        return a == b
    if name == "supplier_account":
        # „000019-0001111119/0800“ a „19-1111119/0800“ je týž účet.
        return _guards.account_key(a) == _guards.account_key(b)
    return str(a).strip().upper() == str(b).strip().upper()


# Pole, u nichž umíme rozhodnout platnost tvrdým validátorem (checksum). Když
# se zdroje neshodnou a jen jedna hodnota projde, vyhraje ta platná.
_FIELD_VALIDATORS = {
    "supplier_ico": _V.valid_ico,
    "supplier_iban": _V.valid_iban,
}

_CZ_ACCOUNT = re.compile(r"(?:\d{1,6}-)?\d{1,10}/\d{4}")


def _one_digit_off(a: str, b: str) -> bool:
    """Liší se dvě čísla účtu u téže banky jednou vynechanou nebo jinou číslicí?"""
    (a, bank_a), (b, bank_b) = a.split("/"), b.split("/")
    if bank_a != bank_b:
        return False
    if len(a) == len(b):
        return sum(x != y for x, y in zip(a, b)) == 1
    short, long = sorted((a, b), key=len)
    return len(long) - len(short) == 1 and any(long[:i] + long[i + 1:] == short for i in range(len(long)))


def _reconcile_account(inv: ExtractedInvoice, heur: Field, text: str) -> list[str]:
    """Opraví číslo účtu, které model opsal špatně. Vrací varování.

    Model občas vynechá číslici („200143/0800“ místo „2000143/0800“) a špatný
    účet = platba cizímu. Číslo, které může existovat (kontrolní číslice) a na
    dokladu stojí, zůstává – i když je na něm účtů víc, vybral model. Jinak ho
    nahradí v tomhle pořadí:

    1. účet z platného IBANu, který na dokladu stojí,
    2. účet z textu lišící se jedinou číslicí,
    3. jediný účet, který na dokladu je (jen když číslo od modelu neexistuje).

    Rozhoduje se jen mezi tuzemskými čísly; cizí tvar účtu se ověřit neumí.
    """
    current = str(inv.supplier_account.value or "")
    if not _CZ_ACCOUNT.fullmatch(current) or not text:
        return []
    key, valid = _guards.account_key(current), _V.valid_cz_account(current)
    printed = {_guards.account_key(a): a for a in cz_accounts(text)}
    if heur.is_present and _V.valid_cz_account(str(heur.value)):
        printed.setdefault(_guards.account_key(heur.value), str(heur.value))
    if valid and (key in printed or _vision.value_in_text(current, text)):
        return []

    iban = str(inv.supplier_iban.value or "") if inv.supplier_iban.is_present else ""
    from_iban = _guards.account_key(iban) if iban.startswith("CZ") and _V.valid_iban(iban) else ""
    if from_iban and not (_V.valid_cz_account(from_iban)
                          and (from_iban in printed or _vision.value_in_text(iban, text))):
        from_iban = ""
    near = [k for k in printed if _one_digit_off(k, key)]
    if from_iban and from_iban != key and (not valid or _one_digit_off(from_iban, key)):
        chosen, why = from_iban, "odpovídá IBANu na dokladu"
    elif len(near) == 1:
        chosen, why = near[0], "stojí na dokladu"
    elif not valid and len(printed) == 1:
        chosen, why = next(iter(printed)), "je na dokladu jediné"
    else:
        return []
    value = printed.get(chosen, chosen)
    inv.supplier_account = Field(value, 0.5, heur.source or SOURCE_HEURISTIC, value)
    return [f"supplier_account: přečteno '{current}', použito '{value}' – {why}. Zkontrolujte."]


def _merge(llm_inv: ExtractedInvoice | None, heur: ExtractedInvoice, text: str = ""):
    """Sloučí LLM a heuristiku po polích. LLM vyhrává hodnotou; shoda zvedá důvěru.

    Výjimka (v0.8.1): identita ODBĚRATELE z modelu se nebere. Když model
    dá jako IČO dodavatele číslo, které doklad v návěští označuje jako
    odběratelovo („IČO zákazníka : …"), vzal blok odběratele — a s ním
    skoro jistě i název a DIČ. Ty se zahodí (název raději prázdný, HUB si
    ho doplní z rejstříku podle IČO) a IČO/DIČ se vezmou z heuristiky,
    která návěští zná. KB SmartPay / Worldline: zákazník v hlavičce vedle
    čísla faktury, dodavatel jen v patičce malým písmem.
    """
    result = ExtractedInvoice()
    warnings: list[str] = []

    if llm_inv is not None and text:
        from .heuristics import customer_icos

        cizi = customer_icos(text)
        llm_ico = _V.normalize_ico(str(llm_inv.supplier_ico.value or "")) \
            if llm_inv.supplier_ico.is_present else ""
        llm_dic = str(llm_inv.supplier_dic.value or "").upper() \
            if llm_inv.supplier_dic.is_present else ""
        dic_digits = _V.normalize_ico(llm_dic[2:]) if llm_dic[:2].isalpha() else ""
        if cizi and (llm_ico in cizi or dic_digits in cizi):
            warnings.append(
                "Model vzal identitu odběratele (IČO/DIČ s popiskem zákazníka) "
                "jako dodavatele — název, IČO i DIČ dodavatele se berou "
                "z heuristiky, chybějící název doplní rejstřík."
            )
            llm_inv = replace_fields(llm_inv, supplier_name=Field(),
                                     supplier_ico=Field(), supplier_dic=Field())

    for name, _ in result.items():
        lf = getattr(llm_inv, name) if llm_inv is not None else Field()
        hf = getattr(heur, name)

        if lf.is_present and hf.is_present:
            if _values_agree(name, lf.value, hf.value):
                chosen = Field(lf.value, min(0.95, lf.confidence + 0.15), lf.source, lf.raw)
            else:
                # Pole s tvrdým validátorem (IČO/IBAN checksum): když projde jen
                # jedna z hodnot, vyhraje PLATNÁ — neplatná hodnota (typicky
                # halucinace LLM) nikdy není správně, i kdyby ji dala „jistější"
                # cesta. Jen jedna z hodnot neplatná → vezmi tu druhou.
                # Částka: rozhodne rekapitulace DPH (v0.13.0) — model občas
                # vezme řádek jedné sazby nebo mezisoučet.
                if name == "total_amount" and text:
                    from .totals import check_total

                    # Jen při rozporu: „nevím“ znamená, že částka od modelu na
                    # dokladu stojí a je vyšší než přečtená rekapitulace. Ta pak
                    # bývá neúplná (řádek bez daně, další sazba), ne částka špatná.
                    if (check_total(text, hf.value)[0] == "ok"
                            and check_total(text, lf.value)[0] == "rozpor"):
                        setattr(result, name, Field(hf.value, max(0.5, hf.confidence),
                                                    hf.source, hf.raw))
                        warnings.append(
                            f"{name}: LLM '{lf.value}' nesedí na rekapitulaci DPH, "
                            f"použita '{hf.value}', která sedí.")
                        continue
                validator = _FIELD_VALIDATORS.get(name)
                if validator is not None:
                    lf_ok, hf_ok = validator(str(lf.value)), validator(str(hf.value))
                    if hf_ok and not lf_ok:
                        setattr(result, name, Field(hf.value, max(0.4, hf.confidence), hf.source, hf.raw))
                        warnings.append(
                            f"{name}: hodnota z LLM '{lf.value}' neprošla kontrolou, "
                            f"použita platná '{hf.value}'."
                        )
                        continue
                    if lf_ok and not hf_ok:
                        setattr(result, name, Field(lf.value, max(0.4, lf.confidence), lf.source, lf.raw))
                        warnings.append(
                            f"{name}: hodnota z heuristiky '{hf.value}' neprošla kontrolou, "
                            f"použita platná '{lf.value}'."
                        )
                        continue
                chosen = Field(lf.value, max(0.4, lf.confidence - 0.15), lf.source, lf.raw)
                warnings.append(
                    f"{name}: heuristika '{hf.value}' != LLM '{lf.value}' - zkontrolujte."
                )
        elif lf.is_present:
            chosen = lf
        elif hf.is_present:
            chosen = hf
        else:
            chosen = Field()
        setattr(result, name, chosen)

    # Účet až nakonec: rozhoduje i IBAN, a ten musí být už vybraný.
    account_warnings = _reconcile_account(result, heur.supplier_account, text)
    if account_warnings:
        warnings = [w for w in warnings if not w.startswith("supplier_account:")] + account_warnings
    return result, warnings


def replace_fields(inv: ExtractedInvoice, **fields) -> ExtractedInvoice:
    """Kopie výsledku s přepsanými poli — původní objekt se nemění."""
    out = ExtractedInvoice()
    for name, f in inv.items():
        setattr(out, name, fields.get(name, f))
    return out


def _resolve_llm(config: ExtractionConfig, override):
    if override is not None:
        return override
    if not config.enable_llm:
        return None
    provider = build_provider(config.llm)
    return LLMInvoiceExtractor(provider, config.own_identity) if provider else None
