"""Textová vrstva PDF, render stránek na obrázky a přílohy PDF.

pdfplumber a pypdfium2 jsou v jádru, pdf2image (poppler) je jen záloha
renderu. Importují se líně, aby jádro šlo použít i bez nich.
"""

from __future__ import annotations

import io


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
                    bitmap = doc[index].render(scale=dpi / 72, grayscale=grayscale)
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
            out.extend(convert_from_bytes(content, dpi=dpi, first_page=index + 1,
                                          last_page=index + 1, grayscale=grayscale))
        except Exception:
            return []
    return out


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
