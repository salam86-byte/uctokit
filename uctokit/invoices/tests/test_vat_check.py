"""Rozpis DPH po sazbách a kontrola součtů (v0.14.0) — na haléř.

Tolerance (totals.py): DPH sazby do 1 Kč, součet základ + DPH do 5 haléřů
(u částky zaokrouhlené na koruny do 99 haléřů), součet řádků do 1 Kč.
Vymyšlené hodnoty.
"""
import unittest
from datetime import date
from decimal import Decimal as D

from uctokit.invoices import SourceDocument, extract
from uctokit.invoices.isdoc import parse_isdoc
from uctokit.invoices.pipeline import ExtractionConfig, _check_vat
from uctokit.invoices.qr import parse_spayd
from uctokit.invoices.totals import breakdown_from_text, check_vat, czk
from uctokit.invoices.types import ExtractedInvoice, ExtractionResult, Field, VatLine


def radek(rate, base, vat):
    return VatLine(None if rate is None else D(rate), D(base), D(vat), "isdoc")


class CheckVatTests(unittest.TestCase):
    def test_spravny_rozpis(self):
        rozpis = [radek(21, "1000.00", "210.00"), radek(12, "500.00", "60.00")]
        self.assertEqual(check_vat(rozpis, D("1770.00"), lines_total=D("1500.00")), [])

    def test_dph_sazby_na_hranici_koruny(self):
        # 1000 × 21 % = 210,00; o korunu víc ještě projde (zaokrouhlení po položkách).
        self.assertEqual(check_vat([radek(21, "1000.00", "211.00")]), [])
        issues = check_vat([radek(21, "1000.00", "211.01")])
        self.assertEqual([i.kind for i in issues], ["dph"])
        self.assertEqual(issues[0].difference, D("1.01"))
        self.assertIn("DPH nesedí o 1,01 Kč", issues[0].message)

    def test_soucet_na_halere(self):
        rozpis = [radek(21, "1000.00", "210.00")]
        self.assertEqual(check_vat(rozpis, D("1210.05")), [])
        issues = check_vat(rozpis, D("1210.06"))
        self.assertEqual([(i.kind, i.difference) for i in issues], [("soucet", D("0.06"))])
        self.assertIn("DPH nesedí o 0,06 Kč", issues[0].message)

    def test_zaokrouhleni_na_koruny(self):
        rozpis = [radek(21, "1000.33", "210.07")]          # 1 210,40
        self.assertEqual(check_vat(rozpis, D("1210.00")), [])
        self.assertEqual(check_vat(rozpis, D("1211.00")), [])  # rozdíl 0,60
        self.assertEqual([i.kind for i in check_vat(rozpis, D("1212.00"))], ["soucet"])

    def test_zaloha_soucet_nekontroluje(self):
        rozpis = [radek(21, "1000.00", "210.00")]
        self.assertEqual(check_vat(rozpis, D("500.00"), deposit=True), [])

    def test_radky_proti_zakladu(self):
        rozpis = [radek(21, "1000.00", "210.00")]
        self.assertEqual(check_vat(rozpis, lines_total=D("1001.00")), [])
        issues = check_vat(rozpis, lines_total=D("1001.01"))
        self.assertEqual([(i.kind, i.difference) for i in issues], [("radky", D("1.01"))])

    def test_bez_sazby_jen_soucet(self):
        self.assertEqual(check_vat([radek(None, "1000.00", "999.00")]), [])

    def test_czk(self):
        self.assertEqual(czk(D("1234567.5")), "1 234 567,50")
        self.assertEqual(czk(D("-0.06")), "-0,06")


ISDOC = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="http://isdoc.cz/namespace/2013" version="6.0.1">
  <ID>2026007</ID><IssueDate>2026-03-02</IssueDate>
  <InvoiceLines>
    <InvoiceLine><LineExtensionAmount>600.00</LineExtensionAmount></InvoiceLine>
    <InvoiceLine><LineExtensionAmount>400.00</LineExtensionAmount></InvoiceLine>
  </InvoiceLines>
  <TaxTotal>
    <TaxSubTotal><TaxableAmount>1000.00</TaxableAmount><TaxAmount>{dph}</TaxAmount>
      <TaxCategory><Percent>21</Percent></TaxCategory></TaxSubTotal>
  </TaxTotal>
  <LegalMonetaryTotal><TaxInclusiveAmount>{celkem}</TaxInclusiveAmount>
    <PayableAmount>{celkem}</PayableAmount></LegalMonetaryTotal>
</Invoice>"""


class SourcesTests(unittest.TestCase):
    def test_isdoc_rozpis_a_radky(self):
        inv = parse_isdoc(ISDOC.format(dph="210.00", celkem="1210.00").encode())
        self.assertEqual(inv.vat_breakdown, [VatLine(D(21), D("1000.00"), D("210.00"), "isdoc")])
        self.assertEqual(inv.lines_total, D("1000.00"))

    def test_isdoc_spatne_dph_varuje_v_pipeline(self):
        doc = SourceDocument(ISDOC.format(dph="250.00", celkem="1250.00").encode(), "f.isdoc")
        result = extract(doc, ExtractionConfig(enable_llm=False, enable_ocr=False))
        self.assertTrue(any("DPH nesedí o 40,00 Kč" in w for w in result.warnings))
        self.assertEqual(len(result.notes["vat_check"]["issues"]), 1)

    def test_isdoc_spravne_bez_varovani(self):
        doc = SourceDocument(ISDOC.format(dph="210.00", celkem="1210.00").encode(), "f.isdoc")
        result = extract(doc, ExtractionConfig(enable_llm=False, enable_ocr=False))
        self.assertEqual(result.notes["vat_check"]["issues"], [])

    def test_qr_faktura_tb0_t0(self):
        inv = parse_spayd("SID*1.0*ID:2026007*DD:20260302*AM:1270.00*TB0:1000.00*T0:210.00"
                          "*TB1:50.00*T1:6.00")
        self.assertEqual([(l.rate, l.base, l.vat) for l in inv.vat_breakdown],
                         [(D(21), D("1000.00"), D("210.00")), (D(12), D("50.00"), D("6.00"))])
        self.assertEqual(inv.issue_date.value, date(2026, 3, 2))

    def test_text_rekapitulace(self):
        text = ("Sazba Základ DPH Celkem\n21 % 1 999,00 419,79 2 418,79\n"
                "12 % 7 670,00 920,40 8 590,40\nCelkem k úhradě: 11 009,19 Kč\n")
        rozpis = breakdown_from_text(text)
        self.assertEqual({(l.rate, l.base, l.vat) for l in rozpis},
                         {(D(21), D("1999.00"), D("419.79")), (D(12), D("7670.00"), D("920.40"))})
        inv = ExtractedInvoice(total_amount=Field(D("8590.40"), 0.7, "llm"))
        result = ExtractionResult(invoice=inv, raw_text=text)
        warnings = _check_vat(result)
        self.assertEqual(len(warnings), 1)
        self.assertIn("DPH nesedí o 2 418,79 Kč", warnings[0])


if __name__ == "__main__":
    unittest.main()
