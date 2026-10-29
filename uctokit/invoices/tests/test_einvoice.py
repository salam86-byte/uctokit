"""ISDOC a Factur-X vložené do PDF (v0.13.0)."""
import io
import unittest
from datetime import date
from decimal import Decimal

from uctokit.invoices import SourceDocument, extract
from uctokit.invoices.einvoice import from_pdf, parse_cii
from uctokit.invoices.pipeline import ExtractionConfig

ISDOC = """<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="http://isdoc.cz/namespace/2013" version="6.0.1">
  <ID>FV-2026-0042</ID>
  <IssueDate>2026-03-02</IssueDate>
  <TaxPointDate>2026-02-28</TaxPointDate>
  <AccountingSupplierParty><Party>
    <PartyIdentification><ID>12345679</ID></PartyIdentification>
    <PartyName><Name>Vymyšlená Dodávka s.r.o.</Name></PartyName>
  </Party></AccountingSupplierParty>
  <LegalMonetaryTotal><TaxInclusiveAmount>1210.00</TaxInclusiveAmount>
    <PayableAmount>1210.00</PayableAmount></LegalMonetaryTotal>
  <PaymentMeans><Payment><Details>
    <PaymentDueDate>2026-03-16</PaymentDueDate>
    <ID>1111111111</ID><BankCode>0100</BankCode>
    <VariableSymbol>20260042</VariableSymbol>
  </Details></Payment></PaymentMeans>
</Invoice>""".encode()

CII = b"""<?xml version="1.0" encoding="UTF-8"?>
<rsm:CrossIndustryInvoice xmlns:rsm="urn:un:unece:uncefact:data:standard:CrossIndustryInvoice:100"
  xmlns:ram="urn:un:unece:uncefact:data:standard:ReusableAggregateBusinessInformationEntity:100"
  xmlns:udt="urn:un:unece:uncefact:data:standard:UnqualifiedDataType:100">
 <rsm:ExchangedDocument><ram:ID>INV-77</ram:ID>
  <ram:IssueDateTime><udt:DateTimeString format="102">20260405</udt:DateTimeString></ram:IssueDateTime>
 </rsm:ExchangedDocument>
 <rsm:SupplyChainTradeTransaction>
  <ram:ApplicableHeaderTradeAgreement><ram:SellerTradeParty>
   <ram:Name>Fictional Supplies GmbH</ram:Name>
   <ram:SpecifiedTaxRegistration><ram:ID schemeID="VA">DE123456789</ram:ID></ram:SpecifiedTaxRegistration>
  </ram:SellerTradeParty></ram:ApplicableHeaderTradeAgreement>
  <ram:ApplicableHeaderTradeDelivery><ram:ActualDeliverySupplyChainEvent><ram:OccurrenceDateTime>
   <udt:DateTimeString format="102">20260331</udt:DateTimeString></ram:OccurrenceDateTime>
  </ram:ActualDeliverySupplyChainEvent></ram:ApplicableHeaderTradeDelivery>
  <ram:ApplicableHeaderTradeSettlement>
   <ram:PaymentReference>77</ram:PaymentReference>
   <ram:InvoiceCurrencyCode>EUR</ram:InvoiceCurrencyCode>
   <ram:ApplicableTradeTax><ram:CalculatedAmount>19.00</ram:CalculatedAmount>
    <ram:BasisAmount>100.00</ram:BasisAmount><ram:RateApplicablePercent>19</ram:RateApplicablePercent>
   </ram:ApplicableTradeTax>
   <ram:SpecifiedTradeSettlementPaymentMeans><ram:TypeCode>58</ram:TypeCode>
    <ram:PayeePartyCreditorFinancialAccount><ram:IBANID>DE89370400440532013000</ram:IBANID>
    </ram:PayeePartyCreditorFinancialAccount></ram:SpecifiedTradeSettlementPaymentMeans>
   <ram:SpecifiedTradePaymentTerms><ram:DueDateDateTime>
    <udt:DateTimeString format="102">20260505</udt:DateTimeString></ram:DueDateDateTime>
   </ram:SpecifiedTradePaymentTerms>
   <ram:SpecifiedTradeSettlementHeaderMonetarySummation>
    <ram:LineTotalAmount>100.00</ram:LineTotalAmount>
    <ram:GrandTotalAmount>119.00</ram:GrandTotalAmount>
    <ram:DuePayableAmount>119.00</ram:DuePayableAmount>
   </ram:SpecifiedTradeSettlementHeaderMonetarySummation>
  </ram:ApplicableHeaderTradeSettlement>
 </rsm:SupplyChainTradeTransaction>
</rsm:CrossIndustryInvoice>"""


def pdf_s_prilohou(nazev: str, data: bytes, text: str = "") -> bytes:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument.new()
    doc.new_page(595, 842)
    doc.new_attachment(nazev).set_data(data)
    out = io.BytesIO()
    doc.save(out)
    doc.close()
    return out.getvalue()


class ParseCiiTests(unittest.TestCase):
    def test_fields(self):
        inv = parse_cii(CII)
        self.assertEqual(inv.invoice_number.value, "INV-77")
        self.assertEqual(inv.supplier_name.value, "Fictional Supplies GmbH")
        self.assertEqual(inv.supplier_dic.value, "DE123456789")
        self.assertFalse(inv.supplier_ico.is_present)
        self.assertEqual(inv.supplier_iban.value, "DE89370400440532013000")
        self.assertEqual(inv.total_amount.value, Decimal("119.00"))
        self.assertEqual(inv.currency.value, "EUR")
        self.assertEqual(inv.issue_date.value, date(2026, 4, 5))
        self.assertEqual(inv.taxable_date.value, date(2026, 3, 31))
        self.assertEqual(inv.due_date.value, date(2026, 5, 5))
        self.assertEqual([(l.rate, l.base, l.vat) for l in inv.vat_breakdown],
                         [(Decimal(19), Decimal("100.00"), Decimal("19.00"))])
        self.assertEqual(inv.lines_total, Decimal("100.00"))

    def test_not_cii(self):
        self.assertIsNone(parse_cii(b"<Invoice/>"))
        self.assertIsNone(parse_cii(b"nic"))


class EmbeddedTests(unittest.TestCase):
    def test_isdoc_in_pdf(self):
        inv, kind = from_pdf(pdf_s_prilohou("faktura.isdoc", ISDOC))
        self.assertEqual(kind, "isdoc")
        self.assertEqual(inv.supplier_account.value, "1111111111/0100")

    def test_facturx_in_pdf(self):
        inv, kind = from_pdf(pdf_s_prilohou("factur-x.xml", CII))
        self.assertEqual(kind, "facturx")
        self.assertEqual(inv.invoice_number.value, "INV-77")

    def test_pdf_without_attachment(self):
        self.assertEqual(from_pdf(pdf_s_prilohou("obrazek.png", b"\x89PNG")), (None, ""))
        self.assertEqual(from_pdf(b"%PDF-rozbite"), (None, ""))

    def test_pipeline_prefers_embedded_and_skips_llm(self):
        class Model:
            supports_vision = False

            def from_text(self, text):
                raise AssertionError("AI se u kompletního vloženého ISDOCu volat nemá")

        doc = SourceDocument(content=pdf_s_prilohou("faktura.isdoc", ISDOC), filename="f.pdf")
        result = extract(doc, ExtractionConfig(enable_ocr=False), llm=Model())
        inv = result.invoice
        self.assertTrue(result.method.startswith("isdoc"))
        self.assertEqual(result.notes.get("embedded"), "isdoc")
        self.assertEqual(inv.total_amount.value, Decimal("1210.00"))
        self.assertEqual(inv.variable_symbol.value, "20260042")
        self.assertEqual(inv.taxable_date.value, date(2026, 2, 28))


if __name__ == "__main__":
    unittest.main()
