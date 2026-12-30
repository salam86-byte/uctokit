"""Zahraniční faktury (v0.17.0). Firmy, DIČ a účty jsou vymyšlené."""
import unittest
from datetime import date
from decimal import Decimal

from uctokit.invoices import foreign, heuristics, totals
from uctokit.invoices.currency import currency_from_text
from uctokit.invoices.guards import OwnIdentity
from uctokit.invoices.llm.base import LLMInvoiceExtractor
from uctokit.invoices.pipeline import ExtractionConfig, _finish, _Context, _from_text, _vision_rescue
from uctokit.invoices.scoring import mentions_tax_point
from uctokit.invoices.types import ExtractedInvoice, Field, SourceDocument
from uctokit.invoices.validators import valid_iban

OWN = OwnIdentity.build(icos=["12345679"], names=["Vzorová stavební s.r.o."])


def iban(country, bban):
    """Vymyšlený IBAN s platným kontrolním součtem."""
    digits = "".join(str(int(c, 36)) for c in bban + country + "00")
    return f"{country}{98 - int(digits) % 97:02d}{bban}"


PL_IBAN = iban("PL", "111111111111111111111111")
DE_IBAN = iban("DE", "111111111111111111")

POLISH = f"""Faktura VAT nr FV/11/2026/0042
Data wystawienia: 05.11.2026
Data sprzedaży: 31.10.2026
Termin płatności: 19.11.2026

Sprzedawca:
Budowa Wzorcowa Sp. z o.o.
ul. Przykładowa 5, 00-001 Warszawa
NIP: 111-111-11-11

Nabywca:
Vzorová stavební s.r.o.
Testovací 1, 110 00 Praha
NIP: CZ12345679

Lp. Nazwa                 Ilość   Cena     Wartość
1   Rusztowanie           10      100,00   1 000,00
Stawka 23%   Netto 1 000,00   VAT 230,00   Brutto 1 230,00
Razem do zapłaty: 1 230,00 EUR
Kurs: 1 EUR = 4,3120 PLN
Konto: {PL_IBAN[2:]}
"""

GERMAN = f"""Muster Bau GmbH
Musterstraße 1, 10115 Berlin
USt-IdNr.: DE111111117

Rechnung Nr. RE-2026-118
Rechnungsdatum: 5. November 2026
Leistungsdatum: 31.10.2026
Fällig am: 19.11.2026
Kunde: Vzorová stavební s.r.o., CZ12345679

Nettobetrag 100,00 €
MwSt. 19 % 19,00 €
Gesamtbetrag 119,00 €
IBAN {DE_IBAN}
"""

ENGLISH = """INVOICE
Seller: Example Tools Ltd
VAT No: GB111111111
Invoice number: INV-778
Invoice date: Nov 5, 2026
Due date: 19/11/2026
Bill to: Vzorová stavební s.r.o.
Total due: £1,234.50
"""


class FakeProvider:
    supports_vision = False

    def __init__(self, payload):
        self.payload, self.asked = payload, []

    def complete_json(self, *, system, user, images=None):
        self.asked.append(user)
        return self.payload


def read(text, payload=None):
    extractor = LLMInvoiceExtractor(FakeProvider(payload), OWN) if payload is not None else None
    config = ExtractionConfig(own_identity=OWN, enable_llm=payload is not None)
    result = _from_text(text, extractor, config, heur_source="heuristic",
                        method_with_llm="pdf-text+llm", method_plain="pdf-text")
    return _finish(result, _Context(SourceDocument(b"", "a.pdf"), config, extractor))


PAYLOAD = {
    "supplier_name": "Budowa Wzorcowa Sp. z o.o.", "supplier_ico": None, "supplier_dic": None,
    "supplier_iban": PL_IBAN, "supplier_account": None, "total_amount": "1230.00", "currency": "EUR",
    "variable_symbol": None, "invoice_number": "FV/11/2026/0042", "issue_date": "2026-11-05",
    "taxable_date": "2026-10-31", "due_date": "2026-11-19"}


class VatIdTests(unittest.TestCase):
    def test_check_digits(self):
        for good in ("PL1111111111", "DE111111117", "ATU11111116", "SK1111111111"):
            self.assertTrue(foreign.valid_vat_id(good), good)
        for bad in ("PL1111111112", "DE111111118", "ATU11111117", "SK1111111112", "PL123456"):
            self.assertIs(foreign.valid_vat_id(bad), False, bad)
        self.assertIsNone(foreign.valid_vat_id("ZZ12345678"))

    def test_labels(self):
        for text, expected in (
                ("NIP: 111-111-11-11", "PL1111111111"),
                ("NIP 111 111 11 11 Bank", "PL1111111111"),
                ("NIP (UE): PL 111-111-11-11", "PL1111111111"),
                ("VAT EU: PL1111111111", "PL1111111111"),
                ("USt-IdNr.: DE 111 111 117", "DE111111117"),
                ("USt-ID: DE111111117", "DE111111117"),
                ("UID-Nr.: ATU11111116", "ATU11111116"),
                ("IČ DPH: SK1111111111", "SK1111111111"),
                ("VAT ID No. NL111111111B01", "NL111111111B01")):
            self.assertEqual(foreign.supplier_vat_id(text), expected, text)

    def test_rates_and_numbers_are_not_vat_ids(self):
        for text in ("VAT 23 %", "MwSt. 19 % 19,00", "VAT: 230,00", "NIP: 1234567890", "VAT PL",
                     "Tel. 1111111111", "IBAN DE00111111111111111111"):
            self.assertEqual(foreign.supplier_vat_id(text), "", text)

    def test_own_vat_id_is_skipped(self):
        self.assertEqual(foreign.supplier_vat_id("NIP: CZ12345679", ["12345679"]), "")


class DateTests(unittest.TestCase):
    def test_formats(self):
        for text in ("2026-11-05", "05.11.2026", "5-11-2026", "05/11/2026", "5 listopada 2026",
                     "5. November 2026", "Nov 5, 2026", "5 lis 2026"):
            self.assertEqual(foreign.parse_date(text), date(2026, 11, 5), text)
        self.assertEqual(foreign.parse_date("11/25/2026"), date(2026, 11, 25))
        self.assertEqual(foreign.parse_date("1 wrz 2026"), date(2026, 9, 1))
        self.assertEqual(foreign.parse_date("3. März 2026"), date(2026, 3, 3))
        self.assertIsNone(foreign.parse_date("5 něco 2026"))


class CurrencyTests(unittest.TestCase):
    def test_total_line_decides(self):
        self.assertEqual(currency_from_text("PLN PLN PLN", ["Do zapłaty 10,00 EUR"], domestic=False), "EUR")

    def test_domestic_without_mark_is_czk(self):
        self.assertEqual(currency_from_text("Celkem 100,00"), "CZK")

    def test_foreign_without_mark_is_not_guessed(self):
        self.assertEqual(currency_from_text("Do zapłaty 100,00", domestic=False), "")

    def test_euro_account_does_not_make_czech_invoice_euro(self):
        self.assertEqual(currency_from_text("Celkem 100,00 Kč\nÚčet EUR: 1\n"), "CZK")

    def test_czech_invoice_in_euro(self):
        inv = heuristics.extract_from_text(
            "Faktura 20260042\nDodavatel: Vzor Dodavatel s.r.o.\nIČO: 12345679\nDIČ: CZ12345679\n"
            "Celkem k úhradě 1 210,00 EUR\n")
        self.assertEqual(inv.currency.value, "EUR")

    def test_unclear_is_empty(self):
        self.assertEqual(currency_from_text("10 EUR 20 PLN", domestic=False), "")


class WithoutAiTests(unittest.TestCase):
    def test_polish(self):
        result = read(POLISH)
        inv = result.invoice
        self.assertEqual(inv.supplier_name.value, "Budowa Wzorcowa Sp. z o.o.")
        self.assertEqual(inv.supplier_dic.value, "PL1111111111")
        self.assertFalse(inv.supplier_ico.is_present)
        self.assertEqual(inv.total_amount.value, Decimal("1230.00"))
        self.assertEqual(inv.currency.value, "EUR")
        self.assertEqual(inv.invoice_number.value, "FV/11/2026/0042")
        self.assertEqual(inv.issue_date.value, date(2026, 11, 5))
        self.assertEqual(inv.taxable_date.value, date(2026, 10, 31))
        self.assertEqual(inv.due_date.value, date(2026, 11, 19))
        self.assertEqual(inv.supplier_iban.value, PL_IBAN)
        self.assertGreaterEqual(result.overall_confidence, 0.6)
        self.assertEqual([(l.rate, l.vat) for l in inv.vat_breakdown],
                         [(Decimal(23), Decimal("230.00"))])

    def test_german(self):
        inv = read(GERMAN).invoice
        self.assertEqual(inv.supplier_name.value, "Muster Bau GmbH")
        self.assertEqual(inv.supplier_dic.value, "DE111111117")
        self.assertEqual(inv.total_amount.value, Decimal("119.00"))
        self.assertEqual(inv.currency.value, "EUR")
        self.assertEqual(inv.invoice_number.value, "RE-2026-118")
        self.assertEqual(inv.issue_date.value, date(2026, 11, 5))
        self.assertEqual(inv.taxable_date.value, date(2026, 10, 31))
        self.assertEqual(inv.due_date.value, date(2026, 11, 19))
        self.assertEqual(inv.supplier_iban.value, DE_IBAN)

    def test_english(self):
        inv = read(ENGLISH).invoice
        self.assertEqual(inv.supplier_name.value, "Example Tools Ltd")
        self.assertEqual(inv.total_amount.value, Decimal("1234.50"))
        self.assertEqual(inv.currency.value, "GBP")
        self.assertEqual(inv.invoice_number.value, "INV-778")
        self.assertEqual(inv.due_date.value, date(2026, 11, 19))

    def test_missing_currency_is_said(self):
        result = read(POLISH.replace(" EUR", "").replace("EUR", "").replace("PLN", ""))
        self.assertFalse(result.invoice.currency.is_present)
        self.assertTrue(any("měna se nepřečetla" in w for w in result.warnings))

    def test_domestic_invoice_with_foreign_words_is_untouched(self):
        text = ("Invoice / Faktura – daňový doklad č. 20260042\nDodavatel: Vzor s.r.o.\n"
                "IČO: 11111119 DIČ: CZ11111119\nDue date / Splatnost: 19.11.2026\n"
                "VAT 21 %\nCelkem k úhradě 1 210,00 Kč\n")
        inv = read(text).invoice
        self.assertEqual(inv.supplier_ico.value, "11111119")
        self.assertEqual(inv.currency.value, "CZK")
        self.assertFalse(inv.foreign_supplier)


class WithAiTests(unittest.TestCase):
    def test_nip_without_country_is_completed_from_text(self):
        for dic in (None, "1111111111", "PL1111111111"):
            result = read(POLISH, {**PAYLOAD, "supplier_dic": dic})
            self.assertEqual(result.invoice.supplier_dic.value, "PL1111111111", dic)
            self.assertGreaterEqual(result.overall_confidence, 0.85, dic)

    def test_tax_point_and_currency_are_kept_without_warning(self):
        result = read(POLISH, dict(PAYLOAD))
        self.assertEqual(result.invoice.taxable_date.value, date(2026, 10, 31))
        self.assertEqual(result.invoice.currency.value, "EUR")
        self.assertFalse([w for w in result.warnings if "currency" in w or "plnění" in w], result.warnings)

    def test_our_own_identity_taken_as_supplier(self):
        result = read(POLISH, {**PAYLOAD, "supplier_name": "Vzorová stavební s.r.o.",
                               "supplier_ico": "12345679", "supplier_dic": "CZ12345679"})
        inv = result.invoice
        self.assertEqual(inv.supplier_dic.value, "PL1111111111")
        self.assertEqual(inv.supplier_name.value, "Budowa Wzorcowa Sp. z o.o.")
        self.assertFalse(inv.supplier_ico.is_present)

    def test_invalid_ico_of_foreign_supplier_is_dropped(self):
        result = read(POLISH, {**PAYLOAD, "supplier_ico": "14672345"})
        self.assertFalse(result.invoice.supplier_ico.is_present)

    def test_wrong_vat_id_is_said(self):
        result = read("Rechnung\nMuster GmbH\n", {**PAYLOAD, "supplier_dic": "DE111111118"})
        self.assertTrue(any("DIČ 'DE111111118'" in w for w in result.warnings))

    def test_model_is_told_who_the_buyer_is(self):
        provider = FakeProvider(dict(PAYLOAD))
        LLMInvoiceExtractor(provider, OWN).from_text("text")
        self.assertIn("Vzorová stavební s.r.o., IČO 12345679", provider.asked[0])
        provider = FakeProvider(dict(PAYLOAD))
        LLMInvoiceExtractor(provider).from_text("text")
        self.assertNotIn("Odběratel (my", provider.asked[0])


class OtherTests(unittest.TestCase):
    def test_tax_point_labels(self):
        for text in ("Data sprzedaży: 1.1.2026", "Leistungsdatum", "Dátum dodania", "Date of supply"):
            self.assertTrue(mentions_tax_point(text), text)
        self.assertFalse(mentions_tax_point("Data wystawienia: 5.11.2026"))

    def test_foreign_by_iban_when_no_vat_id(self):
        inv = ExtractedInvoice()
        inv.supplier_iban = Field(DE_IBAN, 0.9)
        self.assertTrue(inv.foreign_supplier)
        inv.supplier_ico = Field("11111119", 0.9)       # česká firma s účtem v Německu
        self.assertFalse(inv.foreign_supplier)

    def test_discount_is_not_a_vat_rate_on_czech_document(self):
        self.assertEqual(totals.vat_rates("IČO 11111119 Sleva 5 %\nDPH 21 %"), totals.VAT_RATES)

    def test_vat_message_uses_the_currency(self):
        from uctokit.invoices.types import VatLine
        issue = totals.check_vat([VatLine(Decimal(23), Decimal("1000"), Decimal("100"))],
                                 currency="EUR")[0]
        self.assertIn("130,00 EUR", issue.message)
        self.assertNotIn("Kč", issue.message)

    def test_memory_is_asked_by_vat_id(self):
        from uctokit.invoices.memory import KnownSupplier, find_known

        inv = ExtractedInvoice()
        inv.supplier_dic = Field("PL1111111111", 0.9)
        asked = []

        def lookup(ico, account):
            asked.append((ico, account))
            return KnownSupplier(ico="", name="Budowa Wzorcowa", dic=ico)

        self.assertEqual(find_known(inv, lookup).name, "Budowa Wzorcowa")
        self.assertEqual(asked, [("PL1111111111", "")])

    def test_iban_needs_checksum(self):
        self.assertEqual(foreign.foreign_iban("IBAN " + PL_IBAN), PL_IBAN)
        self.assertEqual(foreign.foreign_iban("IBAN PL99" + PL_IBAN[4:]), "")
        self.assertTrue(valid_iban(DE_IBAN))


class NumberAtTheEndOfLineTests(unittest.TestCase):
    """Číslo faktury bez slova „číslo“, za adresou ze sousedního sloupce."""

    def number(self, text):
        return heuristics.extract_from_text(text).invoice_number.value

    def test_number_behind_address(self):
        self.assertEqual(self.number("Vzorová 1\n10000 Vzorov CZ Faktura PL26111222333\nRazem 100,00"),
                         "PL26111222333")

    def test_reference_to_another_document_is_not_the_number(self):
        for text in ("Vzorov Faktura 14.03.2026", "Vzorov Faktura 2026-03-14", "Daňový doklad list 1/10",
                     "Odpočet: Zálohová faktura 2026000111", "Opravný doklad k faktuře 2026000111",
                     "Původní faktura 2026000111", "Celkem za faktura 12"):
            self.assertIsNone(self.number(text), text)

    def test_labelled_number_wins(self):
        self.assertEqual(self.number("Vzorov Faktura 2026000111\nČíslo faktury: 2026000222"), "2026000222")

    def test_delivery_note_has_its_number_in_the_title(self):
        text = "DODACÍ LIST DL2026111\nFaktura č.: FV2026222\nVzorová 1"
        self.assertEqual(self.number(text), "DL2026111")
        self.assertEqual(self.number("MONTÁŽNÍ VÝKAZ Číslo: 202611\nVzorová 1"), "202611")

    def test_delivery_note_mentioned_on_an_invoice_is_not_the_number(self):
        self.assertEqual(self.number("Faktura č. 2026000222\nDodací list č. 2026000111"), "2026000222")

    def test_number_is_filled_in_when_the_model_skips_it(self):
        text = "Dostawca Sp. z o.o.\nVzorová 1\n10000 Vzorov CZ Faktura PL26111222333\nRazem 100,00 PLN"
        extractor = LLMInvoiceExtractor(FakeProvider({"invoice_number": None, "supplier_name": "Dostawca"}))
        inv = _from_text(text, extractor, ExtractionConfig(), heur_source="heuristic",
                         method_with_llm="pdf-text+llm", method_plain="pdf-text").invoice
        self.assertEqual(inv.invoice_number.value, "PL26111222333")


if __name__ == "__main__":
    unittest.main()
