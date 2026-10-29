"""Kontrola součtu: základ + DPH = celkem (v0.13.0)."""
import unittest
from decimal import Decimal

from uctokit.invoices import heuristics, totals
from uctokit.invoices.scoring import rescore
from uctokit.invoices.types import ExtractedInvoice, Field

# Tvar: tabulka položek se záhlavím „Celkem", pod ní rekapitulace DPH
# se dvěma sazbami. Vymyšlené hodnoty.
DVE_SAZBY = """FAKTURA – daňový doklad č. 20260001
Položka Množ. MJ Cena/MJ Celkem
Kabel 3x2,5 32 m 38,00 1 216,00
Trubka 20 27 m 29,00 783,00
Montážní práce 13 hod 590,00 7 670,00
Sazba Základ DPH Celkem
21 % 1 999,00 419,79 2 418,79
12 % 7 670,00 920,40 8 590,40
Celkem k úhradě: 11 009,19 Kč
"""

JEDNA_SAZBA = """Faktura 2026002
Základ daně 21 %   10 000,00
DPH 21 %            2 100,00
Celkem s DPH       12 100,00 Kč
"""


class ConsistentTotalsTests(unittest.TestCase):
    def test_amounts_in_text_read_czech_formats(self):
        self.assertIn(Decimal("11009.19"), totals.amounts_in_text(DVE_SAZBY))
        self.assertIn(Decimal("1234.50"), totals.amounts_in_text("celkem 1.234,50 Kč"))

    def test_single_rate(self):
        self.assertEqual(totals.check_total(JEDNA_SAZBA, Decimal("12100.00"))[0], "ok")

    def test_two_rates_sum(self):
        self.assertIn(Decimal("11009.19"), totals.consistent_totals(DVE_SAZBY))
        self.assertEqual(totals.check_total(DVE_SAZBY, Decimal("11009.19")), ("ok", Decimal("11009.19")))

    def test_column_header_amount_is_a_conflict(self):
        status, podle = totals.check_total(DVE_SAZBY, Decimal("3.00"))
        self.assertEqual(status, "rozpor")
        self.assertEqual(podle, Decimal("11009.19"))

    def test_rounded_to_crowns_is_ok(self):
        text = ("Základ 21 % 10 000,33\nDPH 21 % 2 100,07\nCelkem 12 100,40\n"
                "Zaokrouhleno 12 100,00")
        self.assertEqual(totals.check_total(text, Decimal("12100.00"))[0], "ok")

    def test_without_vat_breakdown_says_nothing(self):
        self.assertEqual(totals.check_total("Celkem 500,00 Kč\nNejsme plátci DPH",
                                            Decimal("500.00")), ("nevim", None))

    def test_item_lines_smaller_than_total_do_not_alarm(self):
        # Řádky položek s DPH bez rekapitulace — součet faktury v nich není.
        text = ("Položka A 100,00 21,00 121,00\nPoložka B 200,00 42,00 242,00\n"
                "Celkem k úhradě 363,00")
        self.assertNotEqual(totals.check_total(text, Decimal("363.00"))[0], "rozpor")


class HeuristicsTotalTests(unittest.TestCase):
    def test_column_header_is_not_the_total(self):
        inv = heuristics.extract_from_text(DVE_SAZBY)
        self.assertEqual(inv.total_amount.value, Decimal("11009.19"))

    def test_rescore_rewards_and_warns(self):
        good = ExtractedInvoice(total_amount=Field(Decimal("11009.19"), 0.5, "llm"))
        bad = ExtractedInvoice(total_amount=Field(Decimal("8590.40"), 0.5, "llm"))
        self.assertEqual(rescore(good, DVE_SAZBY), [])
        warnings = rescore(bad, DVE_SAZBY)
        self.assertTrue(any("rekapitulaci DPH" in w for w in warnings))
        self.assertGreater(good.total_amount.confidence, bad.total_amount.confidence)

    def test_merge_prefers_total_that_fits_vat_breakdown(self):
        from uctokit.invoices import pipeline

        llm = ExtractedInvoice(total_amount=Field(Decimal("8590.40"), 0.72, "llm"))
        heur = heuristics.extract_from_text(DVE_SAZBY)
        merged, warnings = pipeline._merge(llm, heur, text=DVE_SAZBY)
        self.assertEqual(merged.total_amount.value, Decimal("11009.19"))
        self.assertTrue(any("rekapitulaci" in w for w in warnings))


if __name__ == "__main__":
    unittest.main()
