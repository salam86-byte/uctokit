"""Testy orchestrace (žebřík ISDOC -> text+LLM -> sken). LLM je vždy falešný."""

import unittest
from datetime import date
from decimal import Decimal
from unittest import mock

from uctokit.invoices import (
    ExtractionConfig,
    LLMInvoiceExtractor,
    SourceDocument,
    extract,
)
from uctokit.invoices.tests.test_isdoc import ISDOC_SAMPLE

SAMPLE_TEXT = (
    "Dodavatel: Vzorovy dodavatel s.r.o.\n"
    "IČO: 12345679\n"
    "Variabilní symbol: 55667788\n"
    "Datum vystavení: 1. 9. 2025\n"
    "Celkem k úhradě: 5 000,00 Kč"
)

LLM_PAYLOAD = {
    "supplier_name": "Vzorovy dodavatel s.r.o.",
    "supplier_ico": "12345679",
    "supplier_iban": None,
    "supplier_account": None,
    "total_amount": "5000.00",
    "currency": "CZK",
    "variable_symbol": "55667788",
    "invoice_number": "FV2025-9",
    "issue_date": "2025-09-01",
    "due_date": "2025-09-14",
}


class FakeProvider:
    """Falešný LLM provider – vrací předem daný JSON, žádná síť."""

    def __init__(self, payload, *, supports_vision=False):
        self.payload = payload
        self._vision = supports_vision
        self.calls = []

    @property
    def supports_vision(self):
        return self._vision

    def complete_json(self, *, system, user, images=None):
        self.calls.append({"images": images})
        return self.payload


def fake_extractor(payload, **kw):
    return LLMInvoiceExtractor(FakeProvider(payload, **kw))


class IsdocDispatchTests(unittest.TestCase):
    def test_by_filename(self):
        r = extract(SourceDocument(ISDOC_SAMPLE, "faktura.isdoc"))
        self.assertEqual(r.method, "isdoc")
        self.assertEqual(r.invoice.total_amount.value, Decimal("13000.00"))

    def test_by_content_sniff(self):
        # Přípona neříká nic, ale obsah je XML -> pozná se jako ISDOC.
        r = extract(SourceDocument(ISDOC_SAMPLE, "dokument.txt"))
        self.assertEqual(r.method, "isdoc")

    def test_invalid_ico_lowers_confidence_and_warns(self):
        bad = ISDOC_SAMPLE.replace(b"12345679", b"12345678")
        r = extract(SourceDocument(bad, "faktura.isdoc"))
        self.assertLess(r.invoice.supplier_ico.confidence, 0.8)
        self.assertTrue(any("IČO" in w for w in r.warnings))


class TextPathTests(unittest.TestCase):
    def _run(self, extractor=None):
        with mock.patch("uctokit.invoices.pdf_text.extract_text", return_value=SAMPLE_TEXT):
            doc = SourceDocument(b"%PDF-fake", "faktura.pdf")
            return extract(doc, llm=extractor)

    def test_text_plus_llm(self):
        r = self._run(fake_extractor(LLM_PAYLOAD))
        self.assertEqual(r.method, "pdf-text+llm")
        self.assertEqual(r.invoice.supplier_name.value, "Vzorovy dodavatel s.r.o.")
        self.assertEqual(r.invoice.due_date.value, date(2025, 9, 14))
        # Shoda LLM + heuristiky na IČO -> vysoká jistota.
        self.assertGreaterEqual(r.invoice.supplier_ico.confidence, 0.9)
        self.assertGreater(r.overall_confidence, 0.7)

    def test_text_only_heuristics_when_no_llm(self):
        r = self._run(None)
        self.assertEqual(r.method, "pdf-text")
        self.assertEqual(r.invoice.supplier_ico.value, "12345679")
        self.assertEqual(r.invoice.total_amount.value, Decimal("5000.00"))
        # supplier_name heuristika nezná -> prázdné
        self.assertFalse(r.invoice.supplier_name.is_present)

    def test_disagreement_warns(self):
        # LLM dá NEPLATNÉ IČO, heuristika platné → vyhraje PLATNÉ + varování.
        payload = dict(LLM_PAYLOAD, supplier_ico="00000000")
        r = self._run(fake_extractor(payload))
        self.assertEqual(r.invoice.supplier_ico.value, "12345679")  # platná heuristika vyhrává
        self.assertTrue(any("neprošla" in w or "kontrolou" in w for w in r.warnings))

    def test_keyed_dates_beat_unrelated_footer_date(self):
        text = (
            "Faktura 260133\nDatum splatnosti: 22.06.26\n"
            "Datum vystavení: 08.06.26\nK úhradě v Kč: 6 300.00\n"
            "Firma zapsána dne 04.06.2013 u krajského soudu."
        )
        with mock.patch("uctokit.invoices.pdf_text.extract_text", return_value=text):
            r = extract(SourceDocument(b"%PDF-fake", "faktura.pdf"), llm=None)
        self.assertEqual(r.invoice.invoice_number.value, "260133")
        self.assertEqual(r.invoice.issue_date.value, date(2026, 6, 8))
        self.assertEqual(r.invoice.due_date.value, date(2026, 6, 22))
        self.assertEqual(r.invoice.total_amount.value, Decimal("6300.00"))


class ScanPathTests(unittest.TestCase):
    def test_vision_when_available(self):
        extractor = fake_extractor(LLM_PAYLOAD, supports_vision=True)
        with mock.patch("uctokit.invoices.pdf_text.extract_text", return_value=""), \
             mock.patch("uctokit.invoices.pdf_text.render_page_images", return_value=[b"imgbytes"]):
            r = extract(SourceDocument(b"%PDF-scan", "sken.pdf"), llm=extractor)
        self.assertEqual(r.method, "vision")
        self.assertEqual(r.invoice.supplier_name.value, "Vzorovy dodavatel s.r.o.")
        self.assertTrue(extractor.provider.calls[0]["images"])

    def test_unreadable_scan_returns_empty_with_warning(self):
        with mock.patch("uctokit.invoices.pdf_text.extract_text", return_value=""), \
             mock.patch("uctokit.invoices.ocr.ocr_pdf", return_value=""):
            r = extract(SourceDocument(b"%PDF-scan", "sken.pdf"), llm=None)
        self.assertEqual(r.method, "")
        self.assertFalse(r.invoice.total_amount.is_present)
        self.assertTrue(r.warnings)


class LegacyDictTests(unittest.TestCase):
    def test_shape(self):
        r = extract(SourceDocument(ISDOC_SAMPLE, "faktura.isdoc"))
        d = r.to_legacy_dict()
        self.assertEqual(d["supplier_ico"], "12345679")
        self.assertEqual(d["total_amount"], Decimal("13000.00"))
        self.assertEqual(d["method"], "isdoc")
        self.assertIn("supplier_iban", d)


class MergeValidatorTests(unittest.TestCase):
    """Slučování LLM+heuristika: u polí s checksumem vyhraje PLATNÁ hodnota."""

    def _ico(self, llm_val, heur_val):
        from uctokit.invoices import pipeline as P
        from uctokit.invoices.types import ExtractedInvoice, Field
        llm, heur = ExtractedInvoice(), ExtractedInvoice()
        llm.supplier_ico = Field(llm_val, 0.7, "llm")
        heur.supplier_ico = Field(heur_val, 0.5, "heuristic")
        merged, warnings = P._merge(llm, heur)
        return merged.supplier_ico.value, warnings

    def test_valid_heuristic_beats_invalid_llm(self):
        val, warnings = self._ico("00000000", "12345679")  # LLM neplatné
        self.assertEqual(val, "12345679")
        self.assertTrue(any("neprošla" in w for w in warnings))

    def test_valid_llm_beats_invalid_heuristic(self):
        val, warnings = self._ico("12345679", "00000000")  # heuristika neplatná
        self.assertEqual(val, "12345679")
        self.assertTrue(any("neprošla" in w for w in warnings))

    def test_generic_field_llm_wins_with_warning(self):
        # Pole bez validátoru (invoice_number) → dnešní chování: LLM vyhrává + varuje.
        from uctokit.invoices import pipeline as P
        from uctokit.invoices.types import ExtractedInvoice, Field
        llm, heur = ExtractedInvoice(), ExtractedInvoice()
        llm.invoice_number = Field("FA-AI", 0.7, "llm")
        heur.invoice_number = Field("FA-TXT", 0.5, "heuristic")
        merged, warnings = P._merge(llm, heur)
        self.assertEqual(merged.invoice_number.value, "FA-AI")
        self.assertTrue(any("zkontrolujte" in w for w in warnings))


class ModelTotalTests(unittest.TestCase):
    """Správná částka od modelu se nesmí přepsat neúplnou rekapitulací."""

    def read(self, text, total):
        from uctokit.invoices import pipeline

        return pipeline._from_text(
            text, fake_extractor({"total_amount": total, "currency": "CZK"}), ExtractionConfig(),
            heur_source="heuristic", method_with_llm="pdf-text+llm", method_plain="pdf-text").invoice

    def test_reverse_charge_next_to_standard_rate(self):
        from uctokit.invoices.tests.test_totals import PRENESENA_DAN

        for text in (PRENESENA_DAN, PRENESENA_DAN.replace("20,", "20 ").replace(".", ",")):
            self.assertEqual(self.read(text, "20121.00").total_amount.value, Decimal("20121.00"))

    def test_incomplete_recap_does_not_override_amount_from_the_document(self):
        # Druhá sazba v rekapitulaci chybí: 121 „sedí“, ale celek dokladu to není.
        text = ("Rekapitulace\n21 % 100,00 21,00 121,00\nPoplatky mimo DPH 879,00\n"
                "Uhraďte prosím 1 000,00 Kč")
        self.assertEqual(self.read(text, "1000.00").total_amount.value, Decimal("1000.00"))

    def test_amount_that_is_not_on_the_document_still_loses(self):
        text = "21 % 100,00 21,00 121,00\nCelkem 121,00 Kč"
        self.assertEqual(self.read(text, "210.00").total_amount.value, Decimal("121.00"))


class AccountTests(unittest.TestCase):
    """Neshoda v čísle účtu: kontrolní číslice, pak IBAN dokladu."""

    IBAN = "CZ7708000000000002000143"            # = 2000143/0800, vymyšlený
    SPACED = "CZ77 0800 0000 0000 0200 0143"

    def read(self, text, account, iban=None):
        from uctokit.invoices import pipeline

        return pipeline._from_text(
            text, fake_extractor({"supplier_account": account, "supplier_iban": iban}), ExtractionConfig(),
            heur_source="heuristic", method_with_llm="pdf-text+llm", method_plain="pdf-text")

    def test_dropped_digit_loses_to_the_number_in_text(self):
        res = self.read(f"Číslo účtu: 2000143/0800\nIBAN: {self.SPACED}", "200143/0800", self.IBAN)
        self.assertEqual(res.invoice.supplier_account.value, "2000143/0800")
        # O změně účtu se člověk vždycky dozví, a jen jednou.
        self.assertEqual(sum("supplier_account" in w for w in res.warnings), 1)

    def test_check_digit_decides_without_iban(self):
        res = self.read("Účet 2000143/0800", "200143/0800")
        self.assertEqual(res.invoice.supplier_account.value, "2000143/0800")

    def test_the_similar_number_is_taken_not_the_first_one(self):
        # První účet v textu patří někomu jinému; model vynechal číslici ve druhém.
        res = self.read("Účet odběratele 1000010/0100\nÚčet dodavatele 2000143/0800", "200143/0800")
        self.assertEqual(res.invoice.supplier_account.value, "2000143/0800")

    def test_unclear_number_is_not_replaced(self):
        res = self.read("Účty 1000010/0100 a 2000151/2010", "200143/0800")
        self.assertEqual(res.invoice.supplier_account.value, "200143/0800")
        self.assertTrue(any("supplier_account" in w for w in res.warnings))

    def test_model_chooses_from_more_accounts_on_the_document(self):
        text = f"EUR účet 2000143/0800 IBAN {self.SPACED}\nCZK účet 2000151/0800"
        for iban in (None, self.IBAN):
            res = self.read(text, "2000151/0800", iban)
            self.assertEqual(res.invoice.supplier_account.value, "2000151/0800")

    def test_existing_number_in_another_layout_is_kept(self):
        # Kontrolní číslice sedí, jen je na dokladu zapsané jinak.
        for text in ("Účet 2000143/ 0800", "Číslo účtu 2000143, kód banky 0800, jiný účet 1000010/0100"):
            self.assertEqual(self.read(text, "2000143/0800").invoice.supplier_account.value, "2000143/0800")

    def test_number_is_taken_from_the_printed_iban(self):
        # Účet je v textu rozdělený, takže ho text nepřečte; IBAN na dokladu stojí.
        res = self.read(f"Účet 2000143 kód 0800\nIBAN: {self.SPACED}", "200143/0800", self.IBAN)
        self.assertEqual(res.invoice.supplier_account.value, "2000143/0800")

    def test_iban_that_is_not_on_the_document_decides_nothing(self):
        res = self.read("Účet 2000143 kód 0800", "200143/0800", self.IBAN)
        self.assertEqual(res.invoice.supplier_account.value, "200143/0800")

    def test_same_account_written_with_leading_zeros_agrees(self):
        res = self.read("Účet 000000-0002000143/0800", "2000143/0800")
        self.assertEqual(res.invoice.supplier_account.value, "2000143/0800")
        self.assertFalse(any("supplier_account" in w for w in res.warnings))

    def test_foreign_account_format_is_left_alone(self):
        res = self.read("Konto 12 3456 7890, účet odběratele 2000143/0800", "12 3456 7890")
        self.assertEqual(res.invoice.supplier_account.value, "1234567890")


if __name__ == "__main__":
    unittest.main()


class DescribeLlmFailureTests(unittest.TestCase):
    """Když AI vypadne, musí být z hlášky poznat CO opravit."""

    class _Endpoint:
        model = "qwen-text"
        base_url = "http://10.0.0.1:8000/v1"

    class _Extractor:
        endpoint = None

    def _extractor(self, endpoint):
        ex = self._Extractor()
        ex.endpoint = endpoint
        return ex

    def test_names_model_and_endpoint(self):
        from uctokit.invoices.pipeline import describe_llm_failure

        msg = describe_llm_failure(
            self._extractor(self._Endpoint()), TimeoutError("read timed out")
        )
        self.assertIn("qwen-text", msg)
        self.assertIn("10.0.0.1:8000", msg)
        self.assertIn("read timed out", msg)
        self.assertIn("TimeoutError", msg)

    def test_survives_extractor_without_endpoint(self):
        from uctokit.invoices.pipeline import describe_llm_failure

        msg = describe_llm_failure(self._extractor(None), ValueError("bum"))
        self.assertIn("ValueError", msg)
        self.assertIn("bum", msg)

    def test_exception_without_message(self):
        from uctokit.invoices.pipeline import describe_llm_failure

        self.assertIn("RuntimeError", describe_llm_failure(None, RuntimeError()))
