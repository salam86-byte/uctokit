"""Stropy: velká stránka, velký obrázek ani dlouhé řady číslic nesmí vzít paměť a čas."""

from __future__ import annotations

import io
import sys
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from uctokit.invoices import heuristics, images, ocr, pdf_text, qr
from uctokit.invoices.types import SourceDocument


def blank_pdf(width, height, pages=1) -> bytes:
    import pypdfium2 as pdfium

    pdf = pdfium.PdfDocument.new()
    for _ in range(pages):
        pdf.new_page(width, height)
    out = io.BytesIO()
    pdf.save(out)
    return out.getvalue()


def picture(size, fmt="PNG", mode="RGB", orientation=None, **options) -> bytes:
    exif = Image.Exif()
    if orientation:
        exif[0x0112] = orientation
    out = io.BytesIO()
    Image.new(mode, size).save(out, fmt, exif=exif, **options)
    return out.getvalue()


@pytest.mark.parametrize("size", [(3000, 3000), (72, 14400), (14400, 14400)])
def test_oversized_page_is_rendered_smaller(size):
    content = blank_pdf(*size)
    for image in (*pdf_text.render_pages(content, [0], dpi=300, grayscale=True),
                  *qr._render_pdf(content)):
        assert image.width * image.height <= pdf_text.MAX_PAGE_PIXELS * 1.01
        assert image.width / image.height == pytest.approx(size[0] / size[1], rel=0.05)


def test_more_oversized_pages_share_one_limit():
    images_ = pdf_text.render_pages(blank_pdf(5000, 5000, pages=10), list(range(10)), dpi=300, grayscale=True)
    assert len(images_) == 10
    assert sum(i.width * i.height for i in images_) <= pdf_text.MAX_TOTAL_PIXELS * 1.01


@pytest.mark.parametrize("size, pages", [((595, 842), 10), ((842, 1191), 3)])
def test_a4_and_a3_keep_full_resolution(size, pages):
    for dpi in (200, 300):
        assert pdf_text.capped_scale(*size, dpi / 72, pages=pages) == dpi / 72
    assert pdf_text.capped_scale(*size, qr._RENDER_SCALE) == qr._RENDER_SCALE


def test_poppler_fallback_has_the_same_limit(monkeypatch):
    pdf2image = SimpleNamespace(
        pdfinfo_from_bytes=lambda *a, **k: {"Pages": 1, "Page    1 size": "7200 x 7200 pts"})
    monkeypatch.setitem(sys.modules, "pdf2image", pdf2image)
    dpi = pdf_text._poppler_dpi(b"%PDF", 0, 300, pages=1)
    assert (7200 / 72 * dpi) ** 2 <= pdf_text.MAX_PAGE_PIXELS
    pdf2image.pdfinfo_from_bytes = lambda *a, **k: {"Pages": 1, "Page size": "595.28 x 841.89 pts (A4)"}
    assert pdf_text._poppler_dpi(b"%PDF", 0, 300, pages=1) == 300


@pytest.mark.filterwarnings("ignore::PIL.Image.DecompressionBombWarning")
def test_huge_picture_is_refused_before_loading(monkeypatch):
    content = picture((12000, 12000), mode="1")
    monkeypatch.setattr(Image.Image, "load", lambda self: pytest.fail("obrázek se rozbalil"))
    with pytest.raises(ValueError):
        images.open_image(content)
    assert images.open_upright(content) is None
    assert images.prepare_photo(content) is None
    assert qr._document_images(SourceDocument(content=content, filename="velky.png")) == []


@pytest.mark.parametrize("fmt, mode", [("JPEG", "RGB"), ("PNG", "RGB"), ("PNG", "P"), ("PNG", "1"),
                                       ("TIFF", "L")])
def test_big_photo_is_read_smaller_and_upright(fmt, mode):
    image = images.open_upright(picture((8200, 7000), fmt, mode, orientation=6))
    assert image.size == (3500, 4100)


def test_phone_photo_keeps_its_size():
    assert images.open_upright(picture((8160, 6144), "JPEG")).size == (8160, 6144)


@pytest.mark.parametrize("read", [
    heuristics.extract_from_text,
    ocr.plausibility,
])
@pytest.mark.parametrize("pattern", ["1", "1 ", "12345678 ", "\n", " \n"])
def test_long_runs_are_read_in_linear_time(read, pattern):
    text = "Faktura č. 20260001\n" + pattern * (200_000 // len(pattern))
    start = time.perf_counter()
    read(text)
    assert time.perf_counter() - start < 5        # dřív minuty


def test_amounts_are_found_as_before():
    assert heuristics._amounts("1 234,50 a 12.345,00; 7 bez haléřů, 1,2 3,45 x 100.5") == \
        ["1 234,50", "12.34", "5,00", "2 3,45"]
