"""Sken a fotka v pipeline (v0.13.0): OCR + LLM, vision doplní, raw_text
z OCR, vision po selhání znovu, záchrana textového PDF, ochrany v _finish.

Tesseract v testech není — OCR se podvrhne (``ocr.ocr_document``).
"""
import io
import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

from uctokit.invoices import SourceDocument, extract, ocr, pdf_text
from uctokit.invoices.guards import OwnIdentity
from uctokit.invoices.memory import KnownSupplier
from uctokit.invoices.pipeline import ExtractionConfig
from uctokit.invoices.types import ExtractedInvoice, Field

OCR_TEXT = """FAKTURA - daňový doklad č. 20260007
Dodavatel: Pila Kříž s.r.o.
IČO: 27614425
Bankovní účet: 1111111111/0100
Variabilní symbol: 20260007
Datum vystavení: 2. 3. 2026
Datum splatnosti: 16. 3. 2026
Základ 21 % 1 000,00 DPH 210,00 Celkem 1 210,00
Celkem k úhradě: 1 210,00 Kč
"""


def fake_ocr(text=OCR_TEXT, confidence=90.0):
    from PIL import Image

    page = ocr.OcrPage(text=text, image=Image.new("L", (100, 140), 255),
                       confidence=confidence, words=50)
    return mock.patch.object(ocr, "ocr_document",
                             return_value=ocr.OcrResult(pages=[page], page_indexes=[0], total_pages=1))


def scan_pdf() -> bytes:
    """PDF bez textové vrstvy (prázdná stránka)."""
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument.new()
    doc.new_page(595, 842)
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


class Model:
    """Falešný LLM: text vrací, co mu dáme; vision taky (a umí selhat)."""

    def __init__(self, text=None, vision=None, vision_failures=0, supports_vision=True):
        self.text = text or {}
        self.vision = vision or {}
        self.failures = vision_failures
        self.supports_vision = supports_vision
        self.vision_calls = 0
        self.text_calls = 0

    def from_text(self, text):
        self.text_calls += 1
        return _inv(self.text, "llm", 0.72)

    def from_images(self, images):
        self.vision_calls += 1
        if self.failures:
            self.failures -= 1
            raise TimeoutError("studený start")
        return _inv(self.vision, "vision", 0.65)


def _inv(values, source, conf):
    inv = ExtractedInvoice()
    for k, v in values.items():
        setattr(inv, k, Field(v, conf, source, str(v)))
    return inv


CONFIG = ExtractionConfig(vision_retry_delay=0)
TEXT_VALUES = {"supplier_name": "Pila Kříž s.r.o.", "supplier_ico": "27614425",
               "total_amount": Decimal("1210.00"), "variable_symbol": "20260007",
               "invoice_number": "20260007", "issue_date": date(2026, 3, 2),
               "due_date": date(2026, 3, 16), "supplier_account": "1111111111/0100"}


class ScanTests(unittest.TestCase):
    def test_scan_reads_ocr_and_vision_and_keeps_raw_text(self):
        model = Model(text=TEXT_VALUES, vision={**TEXT_VALUES, "supplier_dic": "CZ27614425"})
        with fake_ocr():
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), CONFIG, llm=model)
        self.assertEqual(result.method, "ocr+llm+vision")
        self.assertIn("IČO: 27614425", result.raw_text)
        self.assertEqual(result.invoice.supplier_dic.value, "CZ27614425")  # doplnil obrázek
        self.assertEqual(model.vision_calls, 1)
        # Text i obrázek se shodly → vysoká jistota.
        self.assertGreater(result.overall_confidence, 0.85)

    def test_vision_retried_after_cold_start(self):
        model = Model(text=TEXT_VALUES, vision={"supplier_dic": "CZ27614425"}, vision_failures=1)
        with fake_ocr():
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), CONFIG, llm=model)
        self.assertEqual(model.vision_calls, 2)
        self.assertEqual(result.invoice.supplier_dic.value, "CZ27614425")

    def test_vision_failure_keeps_ocr_result(self):
        model = Model(text=TEXT_VALUES, vision_failures=5)
        with fake_ocr():
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), CONFIG, llm=model)
        self.assertEqual(result.method, "ocr+llm")
        self.assertEqual(result.invoice.total_amount.value, Decimal("1210.00"))
        self.assertTrue(any("Vision extrakce selhala" in w for w in result.warnings))

    def test_poor_ocr_lets_image_win(self):
        bad_text = OCR_TEXT.replace("20260007", "20260001")
        model = Model(text={**TEXT_VALUES, "variable_symbol": "20260001"},
                      vision={"variable_symbol": "20260007"})
        with fake_ocr(bad_text + "\nVS 2026O007", confidence=55):
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), CONFIG, llm=model)
        self.assertEqual(result.invoice.variable_symbol.value, "20260007")

    def test_without_ocr_vision_alone_as_before(self):
        model = Model(vision=TEXT_VALUES)
        with mock.patch.object(ocr, "ocr_document", return_value=ocr.OcrResult()):
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), CONFIG, llm=model)
        self.assertEqual(result.method, "vision")
        self.assertEqual(result.invoice.total_amount.value, Decimal("1210.00"))

    def test_nothing_readable_says_why(self):
        with mock.patch.object(ocr, "ocr_document", return_value=ocr.OcrResult()):
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"),
                             ExtractionConfig(enable_llm=False))
        self.assertEqual(result.method, "")
        self.assertTrue(result.warnings)

    def test_photo_receipt_is_cash_and_vision_cannot_add_vs(self):
        from PIL import Image

        buf = io.BytesIO()
        Image.new("RGB", (300, 600), "white").save(buf, "JPEG")
        receipt = ("Pila Kříž s.r.o.\nIČO: 27614425\nÚčtenka č. 881\n"
                   "CELKEM Kč 1 210,00\nHotově 2. 3. 2026")
        model = Model(text={"total_amount": Decimal("1210.00"), "supplier_ico": "27614425"},
                      vision={"variable_symbol": "881", "due_date": date(2026, 3, 16)})
        with fake_ocr(receipt):
            result = extract(SourceDocument(buf.getvalue(), "uctenka.jpg"), CONFIG, llm=model)
        self.assertTrue(result.invoice.payment_in_cash)
        self.assertFalse(result.invoice.variable_symbol.is_present)
        self.assertFalse(result.invoice.due_date.is_present)


class FinishTests(unittest.TestCase):
    def test_own_identity_and_memory_in_pipeline(self):
        text = OCR_TEXT.replace("Dodavatel: Pila Kříž s.r.o.", "Odběratel: Stavby Vymyšlené s.r.o.\n"
                                "IČO: 12345679")
        model = Model(text={**TEXT_VALUES, "supplier_ico": "12345679",
                            "supplier_name": "Stavby Vymyšlené s.r.o."})
        known = KnownSupplier(ico="27614425", name="Pila Kříž s.r.o.", dic="CZ27614425")
        config = ExtractionConfig(
            vision_retry_delay=0, own_identity=OwnIdentity.build(icos=["12345679"]),
            known_suppliers=lambda ico, ucet: known if ico == "27614425" else None)
        with fake_ocr(text):
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), config,
                             llm=Model(text=model.text, supports_vision=False))
        inv = result.invoice
        self.assertEqual(inv.supplier_ico.value, "27614425")
        self.assertEqual(inv.supplier_name.value, "Pila Kříž s.r.o.")  # z paměti
        self.assertEqual(inv.supplier_dic.value, "CZ27614425")
        self.assertIn("supplier_ico", result.notes["known_fields"])

    def test_supplier_is_us_note(self):
        text = "Faktura 1\nIČO: 12345679\nCelkem 100,00"
        model = Model(text={"supplier_ico": "12345679"}, supports_vision=False)
        config = ExtractionConfig(own_identity=OwnIdentity.build(icos=["12345679"]))
        with fake_ocr(text):
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), config, llm=model)
        self.assertIn("supplier_is_us", result.notes)

    def test_ask_missing_account(self):
        class Provider:
            supports_vision = True

            def complete_json(self, *, system, user, images=None):
                return {"ucet": "1111111111/0100"}

        model = Model(text={**TEXT_VALUES, "supplier_account": None}, vision={})
        model.provider = Provider()
        text = OCR_TEXT.replace("Bankovní účet: 1111111111/0100\n", "")
        config = ExtractionConfig(vision_retry_delay=0, ask_missing_account=True)
        with fake_ocr(text):
            result = extract(SourceDocument(scan_pdf(), "sken.pdf"), config, llm=model)
        self.assertEqual(result.invoice.supplier_account.value, "1111111111/0100")


class PagesTests(unittest.TestCase):
    def test_pick_pages_first_and_last(self):
        self.assertEqual(pdf_text.pick_pages(2, 3), [0, 1])
        self.assertEqual(pdf_text.pick_pages(7, 3), [0, 1, 6])
        self.assertEqual(pdf_text.pick_pages(0, 3), [])

    def test_render_page_images_includes_last(self):
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument.new()
        for _ in range(5):
            doc.new_page(100, 140)
        buf = io.BytesIO()
        doc.save(buf)
        doc.close()
        self.assertEqual(len(pdf_text.render_page_images(buf.getvalue(), max_pages=2, dpi=20,
                                                         include_last=True)), 2)
        self.assertEqual(pdf_text.page_count(buf.getvalue()), 5)


class ImageTests(unittest.TestCase):
    def test_prepare_photo_applies_exif_rotation(self):
        from PIL import Image

        from uctokit.invoices.images import prepare_photo

        sideways = Image.new("RGB", (600, 300), "white")
        exif = Image.Exif()
        exif[0x0112] = 6
        buf = io.BytesIO()
        sideways.save(buf, "JPEG", exif=exif)
        upright = Image.open(io.BytesIO(prepare_photo(buf.getvalue())))
        self.assertEqual(upright.size, (300, 600))
        self.assertIsNone(prepare_photo(b"neni obrazek"))

    def test_detect_skew(self):
        from PIL import Image, ImageDraw

        page = Image.new("L", (1000, 1000), 255)
        draw = ImageDraw.Draw(page)
        for y in range(100, 900, 40):
            draw.rectangle((100, y, 900, y + 12), fill=0)
        tilted = page.rotate(3, fillcolor=255, expand=False)
        self.assertAlmostEqual(ocr.detect_skew(tilted), -3, delta=0.6)
        self.assertAlmostEqual(ocr.detect_skew(page), 0, delta=0.3)

    def test_plausibility(self):
        self.assertGreater(ocr.plausibility(OCR_TEXT), 20)
        self.assertLess(ocr.plausibility("ɐ ʇ ɹ n ʞ ɐ ɟ ' : ., ~~"), 3)


if __name__ == "__main__":
    unittest.main()
