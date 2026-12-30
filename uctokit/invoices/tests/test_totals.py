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
        rescore(bad, DVE_SAZBY)  # hlášku „DPH nesedí" dává pipeline, tady jen jistota
        self.assertGreater(good.total_amount.confidence, bad.total_amount.confidence)

    def test_merge_prefers_total_that_fits_vat_breakdown(self):
        from uctokit.invoices import pipeline

        llm = ExtractedInvoice(total_amount=Field(Decimal("8590.40"), 0.72, "llm"))
        heur = heuristics.extract_from_text(DVE_SAZBY)
        merged, warnings = pipeline._merge(llm, heur, text=DVE_SAZBY)
        self.assertEqual(merged.total_amount.value, Decimal("11009.19"))
        self.assertTrue(any("rekapitulaci" in w for w in warnings))


# Přenesená daň (0 %) a 21 % na jednom dokladu, anglický zápis částek,
# „Celkem k úhradě“ slité s řádkem rekapitulace. Vymyšlené hodnoty.
PRENESENA_DAN = """Dodavatel: Vzor s.r.o.
Prenesena danova povinnost
Celkem: 20,000.00 0.00 20,000.00
Celkem: 100.00 21.00 121.00
Rekapitulace DPH:
0.00 20,000.00 0.00 20,000.00 Celkem k úhradě 20,121.00
21.00 100.00 21.00 121.00 Zálohy 0.00
Celkem 20,121.00
"""


class ZeroRateTests(unittest.TestCase):
    def test_thousands_with_comma(self):
        self.assertEqual(totals.amounts_in_text("a 12,345.67 b 1,234,567.89 c 1 234,50 d 54,321"),
                         {Decimal("12345.67"), Decimal("1234567.89"), Decimal("1234.50")})

    def test_total_is_confirmed_with_the_zero_rate_row(self):
        for text in (PRENESENA_DAN, PRENESENA_DAN.replace("20,", "20 ").replace(".", ",")):
            self.assertEqual(totals.check_total(text, Decimal("20121.00")), ("ok", Decimal("20121.00")))
            self.assertEqual(totals.check_total(text, Decimal("121.00")), ("rozpor", Decimal("20121.00")))

    def test_breakdown_lists_the_zero_rate_row(self):
        self.assertEqual(
            [(l.rate, l.base, l.vat) for l in totals.breakdown_from_text(PRENESENA_DAN)],
            [(Decimal(21), Decimal("100.00"), Decimal("21.00")),
             (Decimal(0), Decimal("20000.00"), Decimal("0.00"))])
        self.assertEqual(totals.check_vat(totals.breakdown_from_text(PRENESENA_DAN), Decimal("20121.00")), [])

    def test_two_rates_and_a_row_marked_zero_percent(self):
        text = ("Základ 0 % 500,00\nZáklad 12 % 1 000,00 DPH 120,00\n"
                "Základ 21 % 2 000,00 DPH 420,00\nCelkem 4 040,00 Kč")
        self.assertEqual(totals.check_total(text, Decimal("4040.00"))[0], "ok")

    def test_zero_rate_alone_says_nothing(self):
        text = "Základ 0 % 500,00 0,00 500,00\nCelkem 500,00 Kč"
        self.assertEqual(totals.check_total(text, Decimal("500.00")), ("nevim", None))

    def test_twenty_percent_is_not_zero_percent(self):
        self.assertEqual(totals._zero_rate_bases("Základ 20 % 500,00\nZáklad 10 % 300,00"), [])

    def test_total_in_whole_crowns_is_in_the_text(self):
        # Rekapitulace jen s jednou sazbou; celek na dokladu stojí bez haléřů.
        text = "Materiál 20 000 Kč\n21 % 100,00 21,00 121,00\nK úhradě 20 121 Kč"
        self.assertEqual(totals.check_total(text, Decimal("20121.00")), ("nevim", None))
        self.assertEqual(totals.check_total(text, Decimal("20122.00"))[0], "rozpor")


class KeyedTotalTests(unittest.TestCase):
    def total(self, text):
        inv = heuristics.extract_from_text(text)
        return inv.total_amount.value, inv.currency.value

    def test_payable_total_in_english_format(self):
        self.assertEqual(self.total(PRENESENA_DAN)[0], Decimal("20121.00"))

    def test_whole_crowns(self):
        for text in ("K úhradě celkem:\t750\tKč", "Celkem k úhradě: 750 Kč", "K úhradě: 750",
                     "Celkem: 750,- Kč", "Celkem CZK 750", "K úhradě celkem\t\t750,–"):
            self.assertEqual(self.total(text), (Decimal("750.00"), "CZK"), text)

    def test_whole_thousands(self):
        self.assertEqual(self.total("K úhradě: 12 750 Kč")[0], Decimal("12750.00"))
        self.assertEqual(self.total("K úhradě: 12.750 Kč")[0], Decimal("12750.00"))

    def test_whole_number_elsewhere_is_not_the_total(self):
        for text in ("Položka\tCelkem\n3x2,5 kabel", "Celkem 3 ks", "Celkem: 3", "K úhradě do 14 dnů",
                     "K úhradě do 15. 1. 2026", "Částka k úhradě 500 Kč za upomínku", "K úhradě 0 Kč"):
            self.assertIsNone(self.total(text)[0], text)

    def test_long_gap_behind_the_label_is_read_fast(self):
        import time

        start = time.perf_counter()
        for gap in (" ", "\t", ": ", "1 "):
            heuristics._keyed_total("K úhradě" + gap * 100_000 + "x")
        self.assertLess(time.perf_counter() - start, 2)

    def test_amount_with_cents_wins_over_whole_crowns(self):
        self.assertEqual(self.total("K úhradě: 1 234,50 Kč\nK úhradě: 5 Kč")[0], Decimal("1234.50"))


if __name__ == "__main__":
    unittest.main()
