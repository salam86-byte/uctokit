"""Textová vrstva PDF, render stránek na obrázky a přílohy PDF.

pdfplumber a pypdfium2 jsou v jádru, pdf2image (poppler) je jen záloha
renderu. Importují se líně, aby jádro šlo použít i bez nich.
"""

from __future__ import annotations

import io
import math
import re

# Strop vykresleného obrázku. Rozměr stránky si určuje autor PDF – bez stropu by stránka
# velká jako plakát zabrala gigabajty paměti. A4 a A3 se pod strop vejdou celé.
MAX_PAGE_PIXELS = 25_000_000
MAX_TOTAL_PIXELS = 100_000_000     # všechny stránky jednoho vykreslení dohromady


def capped_scale(width: float, height: float, scale: float, *, pages: int = 1) -> float:
    """Měřítko vykreslení, zmenšené tak, aby se stránka (v bodech) vešla pod strop."""
    limit = min(MAX_PAGE_PIXELS, MAX_TOTAL_PIXELS / max(pages, 1))
    pixels = width * height * scale * scale
    return scale if pixels <= limit else scale * math.sqrt(limit / pixels)


def extract_text(content: bytes) -> str:
    """Vrátí textovou vrstvu PDF, nebo prázdný řetězec (sken / bez textu)."""
    try:
        import pdfplumber
    except ImportError:
        return ""
    try:
        with pdfplumber.open(io.BytesIO(content)) as pdf:
            return "\n".join(page.extract_text() or "" for page in pdf.pages)
    except Exception:
        return ""


def is_scanned(text: str, *, min_chars: int = 40) -> bool:
    """Heuristika: pod prahem smysluplného textu jde nejspíš o sken."""
    return len((text or "").strip()) < min_chars


def page_count(content: bytes) -> int:
    """Počet stránek PDF (0 = nejde otevřít)."""
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(content)
    except Exception:
        return 0
    try:
        return len(doc)
    finally:
        doc.close()


def pick_pages(total: int, max_pages: int) -> list[int]:
    """Které stránky (od 0) ukázat, když jich je víc než ``max_pages``.

    Prvních ``max_pages - 1`` a POSLEDNÍ. Součet, rekapitulace DPH a platební
    údaje dlouhé faktury bývají vzadu — prvních N stránek je u ní jen
    položky (v0.13.0; do té doby se vision ptal jen na první tři strany).
    """
    if total <= 0 or max_pages <= 0:
        return []
    if total <= max_pages:
        return list(range(total))
    return list(range(max_pages - 1)) + [total - 1]


def render_pages(content: bytes, pages: list[int], *, dpi: int = 200,
                 grayscale: bool = False) -> list:
    """Vybrané stránky PDF jako PIL obrázky. Prázdné = render nejde.

    Nadměrná stránka se vykreslí v menším rozlišení (:func:`capped_scale`).
    Primárně pypdfium2 (pip wheel, bez systémových knihoven), záložně
    pdf2image (poppler).
    """
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(content)
        try:
            total = len(doc)
            out = []
            for index in pages:
                if 0 <= index < total:
                    page = doc[index]
                    scale = capped_scale(*page.get_size(), dpi / 72, pages=len(pages))
                    bitmap = page.render(scale=scale, grayscale=grayscale)
                    out.append(bitmap.to_pil())
            return out
        finally:
            doc.close()
    except Exception:
        pass
    try:
        from pdf2image import convert_from_bytes
    except ImportError:
        return []
    out = []
    for index in pages:
        try:
            page_dpi = _poppler_dpi(content, index, dpi, pages=len(pages))
            out.extend(convert_from_bytes(content, dpi=page_dpi, first_page=index + 1,
                                          last_page=index + 1, grayscale=grayscale))
        except Exception:
            return []
    return out


def _poppler_dpi(content: bytes, index: int, dpi: int, *, pages: int) -> int:
    """Rozlišení pro poppler se stejným stropem – rozměr stránky řekne pdfinfo."""
    from pdf2image import pdfinfo_from_bytes

    info = pdfinfo_from_bytes(content, first_page=index + 1, last_page=index + 1)
    size = next((str(v) for k, v in info.items() if re.fullmatch(r"Page\s+(?:\d+\s+)?size", k)), "")
    m = re.match(r"([\d.]+)\s*x\s*([\d.]+)", size)
    if m is None:
        raise ValueError("rozměr stránky nejde zjistit")
    return max(1, int(capped_scale(float(m[1]), float(m[2]), dpi / 72, pages=pages) * 72))


def render_page_images(content: bytes, *, max_pages: int = 3, dpi: int = 200,
                       include_last: bool = False) -> list[bytes]:
    """Vyrenderuje stránky PDF na PNG bajty (pro vision LLM).

    Bez ``include_last`` prvních ``max_pages`` stránek (původní chování);
    s ním prvních ``max_pages - 1`` a poslední (:func:`pick_pages`).
    Prázdný seznam, když render není k dispozici.
    """
    total = page_count(content)
    if total == 0:
        pages = list(range(max_pages))
    elif include_last:
        pages = pick_pages(total, max_pages)
    else:
        pages = list(range(min(total, max_pages)))
    out: list[bytes] = []
    for img in render_pages(content, pages, dpi=dpi):
        buffer = io.BytesIO()
        img.save(buffer, format="PNG")
        out.append(buffer.getvalue())
    return out


def embedded_files(content: bytes) -> list[tuple[str, bytes]]:
    """Přílohy vložené do PDF: ``[(název, bajty)]`` (v0.13.0).

    Účetní programy přikládají k PDF faktuře její strojovou podobu —
    ISDOC nebo Factur-X/ZUGFeRD XML. Je přesnější než cokoli, co se dá
    vyčíst z textu nebo obrázku.
    """
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(content)
    except Exception:
        return []
    out = []
    try:
        for i in range(doc.count_attachments()):
            try:
                attachment = doc.get_attachment(i)
                name = attachment.get_name() or ""
                data = bytes(attachment.get_data())
            except Exception:
                continue
            if data:
                out.append((name, data))
    except Exception:
        return out
    finally:
        doc.close()
    return out
