"""Účtenky z fotky: pokyn, DPH, kontrola součtu, druhé čtení zblízka – bez sítě."""

import io
import unittest
from datetime import date, timedelta
from decimal import Decimal
from unittest import mock

from PIL import Image

from uctokit.invoices import ExtractionConfig, LLMInvoiceExtractor, OwnIdentity, SourceDocument, extract
from uctokit.invoices import receipts
from uctokit.invoices.llm.prompts import RECEIPT_SYSTEM, SYSTEM_PROMPT

TODAY = date.today()
GOOD = {
    "document_kind": "receipt", "supplier_name": "Vymyšlená benzina s.r.o.", "supplier_ico": "12345679",
    "supplier_dic": "CZ12345679", "total_amount": "1500.00", "currency": "CZK", "invoice_number": "884512",
    "issue_date": TODAY.isoformat(), "payment_method": "card", "description": "Natural 95, 41,20 l",
    "vat_lines": [{"rate": "21", "base": "1239.67", "vat": "260.33"}],
    "variable_symbol": "884512", "due_date": None,
}


def photo(size=(1500, 2000), name="uctenka.jpg"):
    out = io.BytesIO()
    Image.new("RGB", size, "white").save(out, format="JPEG")
    return SourceDocument(content=out.getvalue(), filename=name)


class Provider:
    """Vrací podvržené odpovědi po řadě a pamatuje si, na co se kdo ptal."""

    supports_vision = True

    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def complete_json(self, *, system, user, images=None):
        self.calls.append((system, len(images or [])))
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, Exception):
            raise answer
        return dict(answer)


def read(*answers, document=None, ocr="", **config):
    from uctokit.invoices.ocr import OcrPage, OcrResult

    prov = Provider(*answers)
    page = OcrResult(pages=[OcrPage(ocr, None, confidence=40, words=20)] if ocr else [])
    with mock.patch("uctokit.invoices.ocr.ocr_document", return_value=page):
        result = extract(document or photo(), ExtractionConfig(
            **{"read_receipts": True, "vision_retry_delay": 0, **config}), llm=LLMInvoiceExtractor(prov))
    return result, prov


class ReceiptTests(unittest.TestCase):
    def test_reads_vat_payment_and_drops_bank_fields(self):
        result, prov = read(GOOD)
        inv = result.invoice
        self.assertEqual(inv.total_amount.value, Decimal("1500.00"))
        self.assertEqual([(l.rate, l.base, l.vat) for l in inv.vat_breakdown],
                         [(Decimal("21"), Decimal("1239.67"), Decimal("260.33"))])
        self.assertTrue(inv.payment_in_cash)
        self.assertFalse(inv.variable_symbol.is_present)        # číslo účtenky není VS
        self.assertEqual(result.notes["receipt"], {
            "kind": "receipt", "payment_method": "card", "description": "Natural 95, 41,20 l"})
        self.assertEqual(result.notes["vat_check"]["issues"], [])
        self.assertEqual(prov.calls, [(RECEIPT_SYSTEM, 1)])     # jedno čtení, žádný další dotaz
        self.assertGreaterEqual(result.overall_confidence, 0.8)

    def test_image_beats_bad_ocr(self):
        """OCR z termopapíru nic nedalo – údaje z obrázku se nesmí zahodit."""
        result, prov = read(GOOD, ocr="8ENZ1NA\n|C0 l2E45G7\nCELKEM l5OO,0")
        self.assertEqual(result.invoice.supplier_ico.value, "12345679")
        self.assertEqual(result.invoice.invoice_number.value, "884512")
        self.assertEqual(result.method, "ocr+vision")
        self.assertEqual(len(prov.calls), 1)

    def test_wrong_sum_triggers_second_reading_in_parts(self):
        wrong = {**GOOD, "total_amount": "1600.00"}
        result, prov = read(wrong, GOOD)
        self.assertEqual([c[0] for c in prov.calls], [RECEIPT_SYSTEM, RECEIPT_SYSTEM])
        self.assertGreater(prov.calls[1][1], 1)
        self.assertEqual(result.invoice.total_amount.value, Decimal("1500.00"))
        self.assertEqual(result.notes["vat_check"]["issues"], [])

    def test_undecided_amount_gets_low_confidence_and_warning(self):
        plain = {**GOOD, "vat_lines": [], "issue_date": None}
        result, _ = read({**plain, "total_amount": "500.00"}, {**plain, "total_amount": "560.00"})
        self.assertLess(result.invoice.total_amount.confidence, 0.5)
        self.assertTrue(any("Částka není jistá" in w for w in result.warnings))

    def test_still_wrong_sum_is_reported(self):
        result, _ = read({**GOOD, "total_amount": "1600.00"})
        self.assertTrue(result.notes["vat_check"]["issues"])
        self.assertTrue(any("DPH nesedí" in w for w in result.warnings))

    def test_rounded_cash_total_is_fine(self):
        result, prov = read({**GOOD, "total_amount": "100.00",
                             "vat_lines": [{"rate": "21 %", "base": "82,40", "vat": "17,30"}]})
        self.assertEqual(result.notes["vat_check"]["issues"], [])
        self.assertEqual(len(prov.calls), 1)

    def test_ico_from_dic_when_misread(self):
        result, _ = read({**GOOD, "supplier_ico": "12345678"})
        self.assertEqual(result.invoice.supplier_ico.value, "12345679")

    def test_ico_from_ocr_but_never_ours(self):
        no_ico = {**GOOD, "supplier_ico": None, "supplier_dic": None}
        result, _ = read(no_ico, ocr="Stavebniny IČO: 12345679 děkujeme za nákup")
        self.assertEqual(result.invoice.supplier_ico.value, "12345679")
        result, _ = read(no_ico, ocr="Odběr IČO: 12345679 děkujeme za nákup",
                         own_identity=OwnIdentity.build(icos=["12345679"], names=["My s.r.o."]))
        self.assertFalse(result.invoice.supplier_ico.is_present)

    def test_fleet_card_warns_about_invoice_to_come(self):
        result, _ = read({**GOOD, "payment_method": "fleet_card"})
        self.assertIn(receipts.FLEET_CARD_WARNING, result.warnings)

    def test_card_slip_is_told_apart(self):
        result, _ = read({**GOOD, "document_kind": "card_slip", "vat_lines": []})
        self.assertEqual(result.notes["receipt"]["kind"], "card_slip")

    def test_future_date_is_doubted(self):
        result, prov = read({**GOOD, "issue_date": (TODAY + timedelta(days=200)).isoformat()})
        self.assertEqual(len(prov.calls), 2)
        self.assertTrue(any("v budoucnu" in w for w in result.warnings))

    def test_invoice_on_photo_goes_the_old_way_without_another_vision_call(self):
        invoice = {**GOOD, "document_kind": "invoice", "supplier_account": "1111111111/0100",
                   "due_date": (TODAY + timedelta(days=14)).isoformat()}
        result, prov = read(invoice, ocr="FAKTURA 884512 Dodavatel Vymyšlená benzina s.r.o. IČO 12345679 "
                                        "variabilní symbol 884512 splatnost celkem 1500,00 Kč")
        self.assertEqual([c for c in prov.calls if c[1]], [(RECEIPT_SYSTEM, 1)])
        self.assertIn((SYSTEM_PROMPT, 0), prov.calls)
        self.assertNotIn("receipt", result.notes)

    def test_unavailable_ai_falls_back_to_ocr_and_is_not_asked_twice(self):
        result, prov = read(TimeoutError("spí"), ocr="Paragon hotově celkem 100,00 Kč IČO: 12345679")
        self.assertEqual(len([c for c in prov.calls if c[1]]), 2)     # pokus + opakování, víc ne
        self.assertTrue(any("Čtení fotky přes AI selhalo" in w for w in result.warnings))

    def test_off_by_default(self):
        _, prov = read(GOOD, read_receipts=False)
        self.assertEqual(prov.calls, [(SYSTEM_PROMPT, 1)])


class TolerantParsingTests(unittest.TestCase):
    """Vlastní server nehlídá schéma – odpověď může být jakákoli."""

    def test_nonsense_is_survived(self):
        for extra in ({"vat_lines": "21 %"}, {"vat_lines": [None, {"rate": "x"}, {"rate": "21", "base": "0", "vat": "0"}]},
                      {"document_kind": 5, "payment_method": None, "description": ["a"]}):
            result, _ = read({**GOOD, **extra})
            self.assertEqual(result.invoice.total_amount.value, Decimal("1500.00"))

    def test_missing_kind_is_guessed_from_payment_fields(self):
        without = {k: v for k, v in GOOD.items() if k not in ("document_kind", "variable_symbol")}
        result, _ = read(without)
        self.assertEqual(result.notes["receipt"]["kind"], "receipt")
        result, _ = read({**without, "supplier_account": "1111111111/0100"})
        self.assertNotIn("receipt", result.notes)


class PictureTests(unittest.TestCase):
    def test_long_receipt_is_split_at_once_and_covers_everything(self):
        for size in ((600, 3000), (3000, 600)):
            image = Image.new("RGB", size)
            pictures, split = receipts.whole(image)
            self.assertTrue(split)
            sides = [max(Image.open(io.BytesIO(p)).size) for p in pictures]
            self.assertGreater(sum(sides), 3000)                # překryv
            self.assertLessEqual(len(pictures), receipts.MAX_PARTS)
            self.assertTrue(all(min(Image.open(io.BytesIO(p)).size) == 600 for p in pictures))
        _, prov = read(GOOD, document=photo((600, 3000)))
        self.assertEqual(len(prov.calls), 1)

    def test_ordinary_photo_is_whole_and_small_one_has_no_second_reading(self):
        pictures, split = receipts.whole(Image.new("RGB", (3000, 4000)))
        self.assertEqual((len(pictures), split), (1, False))
        self.assertEqual(max(Image.open(io.BytesIO(pictures[0])).size), receipts.WHOLE_MAX_SIDE)
        _, prov = read({**GOOD, "total_amount": None}, document=photo((600, 800)))
        self.assertEqual(len(prov.calls), 1)


class MorePhotosTests(unittest.TestCase):
    """Dlouhá účtenka na víc fotkách (v0.18.0): čte se najednou, OCR ze všech."""

    def run_with(self, *more, answer=GOOD, **config):
        from uctokit.invoices.ocr import OcrPage, OcrResult

        prov = Provider(answer)
        texts = iter(["Benzina s.r.o.\nNatural 95", "CELKEM 1500,00", "", "", "", "", ""])
        with mock.patch("uctokit.invoices.ocr.ocr_document",
                        side_effect=lambda *a, **k: OcrResult(pages=[OcrPage(next(texts), None, 60, 5)])):
            result = extract(photo(), ExtractionConfig(read_receipts=True, vision_retry_delay=0, **config),
                             llm=LLMInvoiceExtractor(prov), more_pages=more)
        return result, prov

    def test_all_photos_are_read_together(self):
        result, prov = self.run_with(photo(name="2.jpg"))
        self.assertEqual(prov.calls, [(RECEIPT_SYSTEM, 2)])
        self.assertIn("CELKEM 1500,00", result.raw_text)
        self.assertEqual(result.notes["pages"], 2)
        self.assertEqual(result.invoice.total_amount.value, Decimal("1500.00"))

    def test_parts_prompt_is_used(self):
        from uctokit.invoices.llm.prompts import RECEIPT_USER_PARTS

        prov = Provider(GOOD)
        users = []
        original = prov.complete_json
        prov.complete_json = lambda **kw: users.append(kw["user"]) or original(**kw)
        with mock.patch("uctokit.invoices.ocr.ocr_document", return_value=__import__(
                "uctokit.invoices.ocr", fromlist=["OcrResult"]).OcrResult()):
            extract(photo(), ExtractionConfig(read_receipts=True, vision_retry_delay=0),
                    llm=LLMInvoiceExtractor(prov), more_pages=[photo(name="2.jpg")])
        self.assertEqual(users, [RECEIPT_USER_PARTS])

    def test_at_most_six_photos(self):
        result, prov = self.run_with(*[photo(name=f"{i}.jpg") for i in range(8)])
        self.assertEqual(result.notes["pages"], 6)

    def test_invoice_photos_go_to_vision_together(self):
        answer = {**GOOD, "document_kind": "invoice", "due_date": TODAY.isoformat()}
        result, prov = self.run_with(photo(name="2.jpg"), answer=answer)
        # Faktura na fotkách: přečetlo ji už čtení všech fotek, další dotaz s obrázky není.
        self.assertEqual(prov.calls[0], (RECEIPT_SYSTEM, 2))
        self.assertEqual([n for _, n in prov.calls[1:]], [0] * (len(prov.calls) - 1))

    def test_more_pages_need_a_photo(self):
        from uctokit.invoices.pipeline import _Context

        pdf = SourceDocument(content=b"%PDF-1.4", filename="a.pdf")
        self.assertEqual(_Context(pdf, ExtractionConfig(), None, [photo()]).more_pages, [])

    def test_without_more_pages_nothing_changes(self):
        result, prov = self.run_with()
        self.assertEqual(prov.calls, [(RECEIPT_SYSTEM, 1)])
        self.assertNotIn("pages", result.notes)
