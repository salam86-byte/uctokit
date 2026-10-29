"""Paměť dodavatelů a slučování s vision (v0.13.0)."""
import unittest
from datetime import date
from decimal import Decimal

from uctokit.invoices import vision
from uctokit.invoices.memory import KnownSupplier, find_known, reconcile_with_known
from uctokit.invoices.types import ExtractedInvoice, ExtractionResult, Field

ZNAMY = KnownSupplier(ico="27614425", name="Pila Kříž s.r.o.", dic="CZ27614425",
                      accounts=("1111111111/0100",))


def lookup(ico, ucet):
    if ico == ZNAMY.ico or ucet in ZNAMY.accounts:
        return ZNAMY
    return None


class MemoryTests(unittest.TestCase):
    def test_found_by_account_when_ico_misread(self):
        inv = ExtractedInvoice(supplier_ico=Field("27614426", 0.5, "ocr"),
                               supplier_iban=Field("CZ2001000000001111111111", 0.6, "ocr"))
        self.assertIs(find_known(inv, lookup), ZNAMY)
        out = reconcile_with_known(inv, ZNAMY)
        self.assertEqual(inv.supplier_ico.value, "27614425")
        self.assertIn("supplier_ico", out["known"])
        self.assertTrue(any("liší od uloženého" in w for w in out["warnings"]))

    def test_fills_missing_and_boosts_matching(self):
        inv = ExtractedInvoice(supplier_ico=Field("27614425", 0.6, "ocr"),
                               supplier_name=Field("PILA KRIZ", 0.5, "ocr"))
        out = reconcile_with_known(inv, find_known(inv, lookup))
        self.assertEqual(inv.supplier_dic.value, "CZ27614425")
        self.assertEqual(inv.supplier_name.value, "PILA KRIZ")  # stejná firma — nepřepisuje
        self.assertGreaterEqual(inv.supplier_ico.confidence, 0.97)
        self.assertGreaterEqual(inv.supplier_name.confidence, 0.97)
        self.assertEqual(set(out["known"]), {"supplier_ico", "supplier_name", "supplier_dic"})

    def test_unknown_supplier_untouched(self):
        inv = ExtractedInvoice(supplier_ico=Field("12345679", 0.6, "ocr"))
        self.assertIsNone(find_known(inv, lookup))
        self.assertEqual(reconcile_with_known(inv, None), {"warnings": [], "known": []})


TEXT = """Faktura 20260001
IČO: 27614425
Bankovní účet: 1111111111/0100
Variabilní symbol: 20260001
Datum vystavení: 2. 3. 2026
Celkem k úhradě: 1 210,00 Kč
"""


def text_result(**pole):
    inv = ExtractedInvoice()
    for name, value in pole.items():
        setattr(inv, name, Field(value, 0.7, "llm", str(value)))
    return ExtractionResult(invoice=inv, method="pdf-text+llm", raw_text=TEXT)


class MergeVisionTests(unittest.TestCase):
    def test_text_wins_vision_fills_missing(self):
        r = text_result(supplier_ico="27614425", total_amount=Decimal("1210.00"),
                        variable_symbol="20260001")
        vis = ExtractedInvoice(supplier_ico=Field("27614425", 0.65, "vision"),
                               total_amount=Field(Decimal("1219.00"), 0.65, "vision"),
                               supplier_account=Field("1111111111/0100", 0.65, "vision"),
                               issue_date=Field(date(2026, 3, 2), 0.65, "vision"))
        taken = vision.merge_vision(r, vis)
        self.assertEqual(r.invoice.total_amount.value, Decimal("1210.00"))
        self.assertEqual(set(taken), {"supplier_account", "issue_date"})
        self.assertTrue(r.method.endswith("+vision"))

    def test_invented_values_not_in_text_are_dropped(self):
        r = text_result(supplier_ico="27614425", total_amount=Decimal("1210.00"),
                        variable_symbol="20260001")
        vis = ExtractedInvoice(invoice_number=Field("99999", 0.65, "vision"),
                               taxable_date=Field(date(2026, 3, 2), 0.65, "vision"))
        self.assertEqual(vision.merge_vision(r, vis), [])

    def test_obviously_wrong_text_value_replaced(self):
        r = text_result(supplier_ico="27614426", total_amount=Decimal("1210.00"),
                        variable_symbol="20260001")  # IČO s chybnou číslicí
        vis = ExtractedInvoice(supplier_ico=Field("27614425", 0.65, "vision"))
        self.assertEqual(vision.merge_vision(r, vis), ["supplier_ico"])

    def test_ocr_text_tolerates_misread_digit(self):
        ocr = TEXT.replace("1111111111/0100", "1111111l11/0100")
        r = text_result(supplier_ico="27614425", total_amount=Decimal("1210.00"),
                        variable_symbol="20260001")
        r.raw_text = ocr
        vis = ExtractedInvoice(supplier_account=Field("1111111111/0100", 0.65, "vision"))
        self.assertEqual(vision.merge_vision(r, vis, text_is_ocr=True), ["supplier_account"])
        r2 = text_result(supplier_ico="27614425", total_amount=Decimal("1210.00"),
                         variable_symbol="20260001")
        r2.raw_text = ocr
        vymyslene = ExtractedInvoice(supplier_account=Field("2222222222/0300", 0.65, "vision"))
        self.assertEqual(vision.merge_vision(r2, vymyslene, text_is_ocr=True), [])

    def test_ocr_disagreement_lowers_confidence(self):
        r = text_result(variable_symbol="20260001", supplier_ico="27614425",
                        total_amount=Decimal("1210.00"))
        before = r.invoice.variable_symbol.confidence
        vision.merge_vision(r, ExtractedInvoice(variable_symbol=Field("20260007", 0.65, "vision")),
                            text_is_ocr=True)
        self.assertLess(r.invoice.variable_symbol.confidence, before)
        self.assertTrue(any("z obrázku" in w for w in r.warnings))

    def test_value_helpers(self):
        self.assertTrue(vision.value_in_text("CZ6508000000192000145399",
                                             "IBAN CZ65 0800 0000 1920 0014 5399"))
        self.assertFalse(vision.value_in_text("1920", "x 19200 y"))
        self.assertTrue(vision.value_near_text("27614425", "IC0: 276I4425"))
        self.assertTrue(vision.nul_damaged("4179D7C5513533", "4179D7C5-513533",
                                           "Číslo 4179D7C5\x00513533"))

    def test_call_vision_retries(self):
        class Model:
            calls = 0

            def from_images(self, images):
                Model.calls += 1
                if Model.calls == 1:
                    raise TimeoutError("studený start")
                return ExtractedInvoice(total_amount=Field(Decimal("1"), 0.6, "vision"))

        inv, error = vision.call_vision(Model(), [b"x"], retries=1, delay=0)
        self.assertIsNotNone(inv)
        self.assertEqual(Model.calls, 2)


if __name__ == "__main__":
    unittest.main()
