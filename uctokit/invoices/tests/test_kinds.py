"""Co je to za dokument (v0.19.0): nadpis, AI, elektronická faktura.

Firmy, IČO a čísla jsou vymyšlené.
"""

import unittest

from uctokit.invoices import kinds
from uctokit.invoices.isdoc import parse_isdoc
from uctokit.invoices.llm.base import LLMInvoiceExtractor
from uctokit.invoices.llm.prompts import INVOICE_KINDS, INVOICE_SCHEMA
from uctokit.invoices.pipeline import ExtractionConfig, _Context, _finish, _from_text
from uctokit.invoices.types import ExtractedInvoice, Field, SourceDocument

K = kinds


class TitleTests(unittest.TestCase):
    def assertTitle(self, text, expected):
        self.assertEqual(kinds.from_title(text)[0], expected, text)

    def test_invoice_with_references_to_delivery_note_and_order(self):
        self.assertTitle("Dodavatel: Vymyšlená s.r.o.\nFAKTURA - DAŇOVÝ DOKLAD č. 2026001\n"
                         "Dodací list: DL-15\nObjednávka č. 55\nSplatnost 1. 2. 2026", K.INVOICE)
        # Odkaz na dodací list stojí v textu před nadpisem faktury.
        self.assertTitle("Dodací list č.: 2026-15\nObjednávka: 77\nFaktura č. 2026001", K.INVOICE)

    def test_title_inside_merged_columns(self):
        self.assertTitle("Petr Vymyšlený FAKTURA - DAŇOVÝ DOKLAD č. 26990001\nDodavatel:", K.INVOICE)
        self.assertTitle("Dodavatel: FAKTURA - DAŇOVÝ DOKLAD č. 26990002", K.INVOICE)
        self.assertTitle("Stavby Vymyšlené s.r.o. Faktura\nČíslo faktury: 20260215", K.INVOICE)
        self.assertTitle("Faktura Půjčovna lešení Pokusná\nDokument byl podepsán.", K.INVOICE)
        self.assertTitle("F A K T U R A - DAŇOVÝ DOKLAD č ís lo 26990003", K.INVOICE)
        self.assertTitle("Vyúčtování služeb\nza období 1. 3. – 31. 3. 2026", K.INVOICE)

    def test_delivery_note(self):
        self.assertTitle("DODACÍ LIST č. 2026-15\nStavebniny Pokusné\nObjednávka č. 55\n"
                         "Faktura bude vystavena po dodání\nPřevzal:", K.DELIVERY_NOTE)
        self.assertTitle("D O D A C Í   L I S T\nčíslo 15", K.DELIVERY_NOTE)
        self.assertTitle("Výdejka č. 4411\nmateriál na stavbu", K.DELIVERY_NOTE)
        self.assertTitle("Lieferschein Nr. 4711\nBestellung: 55", K.DELIVERY_NOTE)
        self.assertTitle("WZ 15/2026\nWydanie zewnętrzne", K.DELIVERY_NOTE)

    def test_deposits_and_corrections(self):
        self.assertTitle("Zálohová faktura č. ZF2026001\nnedaňový doklad", K.DEPOSIT)
        self.assertTitle("Dodavatel Odběratel Předfaktura 26990004", K.DEPOSIT)
        self.assertTitle("PROFORMA INVOICE No. 12", K.DEPOSIT)
        self.assertTitle("Daňový doklad k přijaté platbě č. 7\nk zálohové faktuře ZF1", K.DEPOSIT_VAT)
        self.assertTitle("Opravný daňový doklad (dobropis) č. 5\nk faktuře č. 2026001", K.CREDIT_NOTE)
        # Vyúčtovací faktura odečítá zálohu – nadpis „Faktura“ je ale nahoře.
        self.assertTitle("FAKTURA - daňový doklad\nČíslo 2026010\nOdpočet zálohy\n"
                         "Zálohová faktura č. ZF2026001 -5 000,00\n"
                         "Daňový doklad k přijaté platbě č. 7", K.INVOICE)

    def test_not_documents(self):
        self.assertTitle("Potvrzení objednávky č. 123456\nDěkujeme za nákup\n"
                         "Fakturační adresa: Pokusná 1", K.ORDER)
        self.assertTitle("Cenová nabídka č. 12/2026\nNabídka platí 30 dní", K.QUOTE)
        self.assertTitle("Jednostranný zápočet pohledávek a závazků\nČíslo 1", K.OTHER)
        self.assertTitle("UPOMÍNKA\nFaktura č. 2026001 ze dne 1. 1. 2026 je po splatnosti", K.REMINDER)

    def test_sentences_and_labels_are_not_titles(self):
        for text in ("Faktura bude vystavena do 15 dnů.", "Způsob úhrady: faktura",
                     "Číslo faktury: 2026001", "Fakturační adresa", "Dle objednávky č. 5 dodáváme",
                     "Vaše objednávka č. 5", "Fakturujeme Vám:", "Dodací list: DL-15"):
            self.assertEqual(kinds.from_title(text), ("", ""), text)


def invoice(*, pays=True):
    inv = ExtractedInvoice()
    inv.total_amount = Field("1210.00", 0.9, "llm")
    if pays:
        inv.due_date = Field("2026-02-01", 0.9, "llm")
        inv.supplier_account = Field("1111111111/0800", 0.9, "llm")
    return inv


class ClassifyTests(unittest.TestCase):
    def test_title_and_ai_agree(self):
        guess = kinds.classify("DODACÍ LIST č. 15", ai=["delivery_note"], invoice=invoice(pays=False))
        self.assertEqual((guess.kind, guess.sure), (K.DELIVERY_NOTE, True))
        self.assertIn("AI souhlasí", guess.reason)

    def test_receipt_titled_tax_document_is_not_a_dispute(self):
        guess = kinds.classify("DAŇOVÝ DOKLAD č. 55\nCelkem 120,00", ai=["receipt"])
        self.assertEqual((guess.kind, guess.sure), (K.INVOICE, True))

    def test_dispute_is_never_sure(self):
        guess = kinds.classify("Faktura č. 1", ai=["delivery_note"], invoice=invoice())
        self.assertEqual((guess.kind, guess.sure), (K.INVOICE, False))
        self.assertIn("AI to čte jako dodací list", guess.reason)
        guess = kinds.classify("Faktura č. 1", ai=["deposit_invoice"], invoice=invoice())
        self.assertEqual((guess.kind, guess.sure), (K.INVOICE, False))
        self.assertIn("zálohovou fakturu", guess.reason)

    def test_delivery_note_title_with_payment_details_and_ai_invoice(self):
        # Nadpis faktury je v PDF obrázkem; v textu zbyl jen odkaz na dodací list.
        guess = kinds.classify("Dodací list č. 15\nSplatnost 1. 2. 2026", ai=["invoice"], invoice=invoice())
        self.assertEqual((guess.kind, guess.sure), (K.INVOICE, False))
        guess = kinds.classify("Dodací list č. 15", ai=["invoice"], invoice=invoice(pays=False))
        self.assertEqual((guess.kind, guess.sure), (K.DELIVERY_NOTE, False))

    def test_only_title_or_only_ai(self):
        self.assertTrue(kinds.classify("Zálohová faktura č. 5", invoice=invoice()).sure)
        guess = kinds.classify("Dodací list č. 15", invoice=invoice())
        self.assertEqual((guess.kind, guess.sure), (K.DELIVERY_NOTE, False))
        guess = kinds.classify("", ai=["delivery_note"], invoice=invoice(pays=False))
        self.assertEqual((guess.kind, guess.sure), (K.DELIVERY_NOTE, True))
        self.assertEqual(kinds.classify("", ai=["nesmysl"]).kind, "")

    def test_structured_decides(self):
        guess = kinds.classify("Faktura č. 1", ai=["invoice"], structured=K.DEPOSIT)
        self.assertEqual((guess.kind, guess.sure), (K.DEPOSIT, True))


ISDOC = b"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="http://isdoc.cz/namespace/2013" version="6.0.1">
  <DocumentType>%s</DocumentType>
  <ID>ZF-1</ID>
  <IssueDate>2026-01-15</IssueDate>
  <AccountingSupplierParty><Party>
    <PartyIdentification><ID>11111119</ID></PartyIdentification>
    <PartyName><Name>Vymyslena s.r.o.</Name></PartyName>
  </Party></AccountingSupplierParty>
  <InvoiceSummary><PayableAmount>1000.00</PayableAmount></InvoiceSummary>
</Invoice>"""


class StructuredTests(unittest.TestCase):
    def test_isdoc_document_type(self):
        for code, expected in (("1", K.INVOICE), ("2", K.CREDIT_NOTE), ("4", K.DEPOSIT),
                               ("5", K.DEPOSIT_VAT), ("99", "")):
            self.assertEqual(parse_isdoc(ISDOC % code.encode()).document_kind, expected, code)


class FakeProvider:
    supports_vision = False

    def __init__(self, payload):
        self.payload = payload

    def complete_json(self, *, system, user, images=None):
        return self.payload


class PipelineTests(unittest.TestCase):
    def read(self, text, kind):
        payload = {"supplier_name": "Stavebniny Pokusné s.r.o.", "total_amount": "1210.00",
                   "document_kind": kind}
        extractor = LLMInvoiceExtractor(FakeProvider(payload))
        config = ExtractionConfig()
        result = _from_text(text, extractor, config, heur_source="heuristic",
                            method_with_llm="pdf-text+llm", method_plain="pdf-text")
        return _finish(result, _Context(SourceDocument(b"", "a.pdf"), config, extractor))

    def test_kind_lands_in_notes(self):
        notes = self.read("DODACÍ LIST č. 15\nStavebniny Pokusné s.r.o.\nCelkem 1 210,00 Kč",
                          "delivery_note").notes["kind"]
        self.assertEqual((notes["kind"], notes["sure"], notes["ai"]),
                         (K.DELIVERY_NOTE, True, ["delivery_note"]))

    def test_without_ai_title_still_counts(self):
        config = ExtractionConfig(enable_llm=False)
        result = _from_text("Zálohová faktura č. 5\nCelkem 1 210,00 Kč", None, config,
                            heur_source="heuristic", method_with_llm="x", method_plain="pdf-text")
        notes = _finish(result, _Context(SourceDocument(b"", "a.pdf"), config, None)).notes["kind"]
        self.assertEqual((notes["kind"], notes["ai"]), (K.DEPOSIT, []))

    def test_schema_asks_for_kind(self):
        self.assertIn("document_kind", INVOICE_SCHEMA["required"])
        self.assertEqual(set(INVOICE_KINDS) - set(kinds.KINDS), set())


if __name__ == "__main__":
    unittest.main()


# --- Je doklad na nás? (buyer.py) ---------------------------------------------------

from uctokit.invoices import buyer as B  # noqa: E402
from uctokit.invoices.guards import OwnIdentity  # noqa: E402

OWN = OwnIdentity.build(icos=["12345679"], names=["Stavby Vymyšlené s.r.o."])


class BuyerTests(unittest.TestCase):
    def test_our_ico_or_name_in_text(self):
        for text in ("Odběratel: Stavby Vymyšlené s.r.o.\nIČO: 12345679",
                     "Odběratel\nIČ 123 45 679", "DIČ: CZ12345679",
                     "STAVBY VYMYŠLENÉ, s. r. o.\nPokusná 1"):
            self.assertEqual(B.find_buyer(text, OWN)["status"], B.OURS, text)

    def test_other_buyer_from_ai(self):
        found = B.find_buyer("Faktura č. 1\nOdběratel: Jan Pokusný", OWN,
                             ai=[("Jan Pokusný", None)], supplier_ico="11111119")
        self.assertEqual((found["status"], found["name"]), (B.OTHER, "Jan Pokusný"))
        found = B.find_buyer("Faktura", OWN, ai=[("Jiná Firma s.r.o.", "22222227")])
        self.assertEqual((found["status"], found["ico"]), (B.OTHER, "22222227"))
        self.assertIn("Jiná Firma s.r.o., IČO 22222227", found["reason"])

    def test_ai_reading_us_wins(self):
        found = B.find_buyer("nečitelná fotka", OWN, ai=[("Stavby Vymyšlené", "")])
        self.assertEqual(found["status"], B.OURS)

    def test_supplier_is_not_the_other_buyer(self):
        found = B.find_buyer("Faktura č. 1", OWN, ai=[("Stavebniny Pokusné", "11111119")],
                             supplier_ico="11111119", supplier_name="Stavebniny Pokusné s.r.o.")
        self.assertEqual(found["status"], B.MISSING)

    def test_customer_ico_label_in_text(self):
        found = B.find_buyer("IČO zákazníka: 22222227\nKB SmartPay", OWN)
        self.assertEqual((found["status"], found["ico"]), (B.OTHER, "22222227"))

    def test_nothing_known(self):
        self.assertEqual(B.find_buyer("Faktura", None), {})
        self.assertEqual(B.find_buyer("", OWN), {})
        self.assertEqual(B.find_buyer("Účtenka\nCelkem 120,00", OWN)["status"], B.MISSING)

    def test_isdoc_customer(self):
        xml = (ISDOC % b"1").replace(
            b"<InvoiceSummary>", b"<AccountingCustomerParty><Party><PartyIdentification><ID>12345679"
            b"</ID></PartyIdentification><PartyName><Name>Stavby</Name></PartyName></Party>"
            b"</AccountingCustomerParty><InvoiceSummary>")
        self.assertEqual(parse_isdoc(xml).buyer, ("Stavby", "12345679"))

    def test_pipeline_note(self):
        payload = {"supplier_name": "Stavebniny Pokusné s.r.o.", "total_amount": "1210.00",
                   "buyer_name": "Jan Pokusný", "buyer_ico": None}
        extractor = LLMInvoiceExtractor(FakeProvider(payload), OWN)
        config = ExtractionConfig(own_identity=OWN)
        result = _from_text("Faktura č. 1\nOdběratel: Jan Pokusný", extractor, config,
                            heur_source="heuristic", method_with_llm="pdf-text+llm", method_plain="pdf-text")
        notes = _finish(result, _Context(SourceDocument(b"", "a.pdf"), config, extractor)).notes
        self.assertEqual(notes["buyer"]["status"], B.OTHER)


# --- Přenesená daňová povinnost (reverse_charge.py) ----------------------------------

from uctokit.invoices import reverse_charge as RC  # noqa: E402


class ReverseChargeTests(unittest.TestCase):
    def test_stated(self):
        for text in ("Daň odvede zákazník", "Přenesená daňová povinnost dle § 92e",
                     "Režim přenesení daňové povinnosti", "podle §92e zákona o DPH"):
            self.assertTrue(RC.detect(text)["stated"], text)
        self.assertFalse(RC.detect("Faktura č. 1292e")["stated"])

    def test_construction(self):
        self.assertEqual(RC.detect("Fakturujeme Vám zednické práce na stavbě")["construction"],
                         "zednické práce")
        self.assertEqual(RC.detect("Kód CZ-CPA 43.31 Omítkářské práce")["construction"], "kód CZ-CPA 43")
        self.assertEqual(RC.detect("CPA: 41")["construction"], "kód CZ-CPA 41")

    def test_material_is_not_construction(self):
        for text in ("Baumit omítky 25 kg, 40 ks", "Cement CEM II 32,5, paleta", "Doprava materiálu"):
            self.assertEqual(RC.detect(text)["construction"], "", text)
