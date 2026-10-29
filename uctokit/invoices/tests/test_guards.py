"""Ochrany společné pro aplikace (v0.13.0): dodavatel jsme my, vymyšlený
účet, dvojí dotaz na účet, automatické stržení, pojistka proti zhoršení."""
import unittest
from datetime import date
from decimal import Decimal

from uctokit.invoices import guards
from uctokit.invoices.types import ExtractedInvoice, ExtractionResult, Field

NASE = guards.OwnIdentity.build(icos=["12345679"], names=["Stavby Vymyšlené s.r.o."],
                                accounts=["1111111111/0100", "CZ6508000000192000145399"])
# Vymyšlený dodavatel s platným IČO (mod 11).
CIZI_ICO = "27614425"


def vysledek(text="", **pole):
    inv = ExtractedInvoice()
    for jmeno, hodnota in pole.items():
        zdroj = "vision" if jmeno == "supplier_account" and str(hodnota).startswith("V:") else "llm"
        hodnota = str(hodnota)[2:] if str(hodnota).startswith("V:") else hodnota
        setattr(inv, jmeno, Field(hodnota, 0.7, zdroj, str(hodnota)))
    return ExtractionResult(invoice=inv, method="pdf-text+llm", raw_text=text)


class NamesAndAccountsTests(unittest.TestCase):
    def test_names_match_ignores_form_and_accents(self):
        self.assertTrue(guards.names_match("Stavby Vymyšlené s.r.o.", "STAVBY VYMYSLENE SRO"))
        self.assertTrue(guards.names_match("Pila Kříž, spol. s r.o.", "Pila Kříž"))
        self.assertFalse(guards.names_match("Pila Kříž", "Pila Novák"))
        self.assertFalse(guards.names_match("", "Pila"))

    def test_account_key_unifies_iban_and_domestic(self):
        self.assertEqual(guards.account_key("CZ65 0800 0000 1920 0014 5399"), "19-2000145399/0800")
        self.assertEqual(guards.account_key("000019-2000145399/0800"), "19-2000145399/0800")
        self.assertEqual(guards.account_key(""), "")

    def test_auto_charge(self):
        self.assertTrue(guards.says_auto_charge("Částka bude automaticky stržena z karty."))
        self.assertTrue(guards.says_auto_charge("This amount will be charged automatically."))
        self.assertFalse(guards.says_auto_charge("Pokud máte nastavenou platbu kartou, "
                                                 "bude částka automaticky stržena."))
        self.assertFalse(guards.says_auto_charge("Zaplaťte převodem na účet."))


class OwnIdentityTests(unittest.TestCase):
    def test_supplier_is_us_fixed_from_text(self):
        text = f"Odběratel IČO: 12345679\nDodavatel v patičce · IČO {CIZI_ICO}"
        r = vysledek(text, supplier_ico="12345679", supplier_name="Stavby Vymyšlené s.r.o.",
                     supplier_dic="CZ12345679")
        warnings, is_us = guards.fix_own_identity(r, NASE, name_lookup=lambda ico: "Pila Kříž s.r.o.")
        self.assertFalse(is_us)
        self.assertEqual(r.invoice.supplier_ico.value, CIZI_ICO)
        self.assertEqual(r.invoice.supplier_name.value, "Pila Kříž s.r.o.")
        self.assertFalse(r.invoice.supplier_dic.is_present)
        self.assertIn(CIZI_ICO, warnings[0])

    def test_supplier_is_us_fixed_from_image(self):
        r = vysledek("Odběratel IČO: 12345679", supplier_ico="12345679")
        z_obrazku = ExtractedInvoice(supplier_ico=Field(CIZI_ICO, 0.65, "vision"),
                                     supplier_name=Field("Pila Kříž", 0.65, "vision"))
        warnings, is_us = guards.fix_own_identity(r, NASE, read_images=lambda: z_obrazku)
        self.assertFalse(is_us)
        self.assertEqual(r.invoice.supplier_name.value, "Pila Kříž")

    def test_image_with_our_ico_is_not_taken(self):
        r = vysledek("IČO: 12345679", supplier_ico="12345679")
        nase_z_obrazku = ExtractedInvoice(supplier_ico=Field("12345679", 0.65, "vision"))
        warnings, is_us = guards.fix_own_identity(r, NASE, read_images=lambda: nase_z_obrazku)
        self.assertTrue(is_us)
        self.assertEqual(warnings, [])

    def test_no_identity_no_change(self):
        r = vysledek("IČO: 12345679", supplier_ico="12345679")
        self.assertEqual(guards.fix_own_identity(r, guards.OwnIdentity()), ([], False))

    def test_name_only_match(self):
        inv = ExtractedInvoice(supplier_name=Field("STAVBY VYMYŠLENÉ", 0.7, "llm"))
        self.assertTrue(guards.supplier_looks_like_us(inv, NASE))

    def test_clear_own_dic_and_accounts(self):
        r = vysledek(supplier_dic="CZ12345679", supplier_account="1111111111/0100",
                     supplier_iban="CZ6508000000192000145399")
        warnings = guards.clear_own_details(r.invoice, NASE)
        self.assertEqual(len(warnings), 3)
        self.assertFalse(r.invoice.supplier_account.is_present)
        self.assertFalse(r.invoice.supplier_iban.is_present)


class AccountTests(unittest.TestCase):
    def test_invented_account_from_image_dropped(self):
        r = vysledek(supplier_account="V:1234567890/1234")
        self.assertEqual(len(guards.drop_invented_account(r.invoice)), 1)
        self.assertFalse(r.invoice.supplier_account.is_present)

    def test_valid_or_text_account_kept(self):
        r = vysledek(supplier_account="V:1111111111/0100")
        self.assertEqual(guards.drop_invented_account(r.invoice), [])
        r = vysledek(supplier_account="1234567890/1234")  # z textu se nesahá
        self.assertEqual(guards.drop_invented_account(r.invoice), [])

    def test_should_ask_only_when_account_belongs_there(self):
        self.assertTrue(guards.should_ask_account(vysledek(variable_symbol="2026001")))
        self.assertFalse(guards.should_ask_account(vysledek()))  # paragon bez VS a splatnosti
        hotove = vysledek(variable_symbol="2026001")
        hotove.invoice.payment_in_cash = True
        self.assertFalse(guards.should_ask_account(hotove))
        self.assertFalse(guards.should_ask_account(
            vysledek("Bude automaticky stržena z karty.", variable_symbol="1")))

    def test_ask_takes_only_agreement(self):
        class Model:
            def __init__(self, odpovedi):
                self.odpovedi = list(odpovedi)

            def complete_json(self, *, system, user, images=None):
                return {"ucet": self.odpovedi.pop(0)}

        self.assertEqual(guards.ask_account(Model(["1111111111/0100"] * 2), [b"x"])[0],
                         "1111111111/0100")
        self.assertEqual(guards.ask_account(Model(["1111111111/0100", "1111111112/0100"]),
                                            [b"x"])[0], "")
        # Vzor z otázky se shodne, ale neprojde kontrolní číslicí.
        self.assertEqual(guards.ask_account(Model(["1234567890/1234"] * 2), [b"x"])[0], "")


class DegradedTests(unittest.TestCase):
    def test_lost_step_and_worse_keeps_old(self):
        new = ExtractionResult(method="pdf-text", overall_confidence=0.4)
        self.assertIn("llm", guards.degraded("pdf-text+llm", 0.8, new))

    def test_better_or_same_steps_is_fine(self):
        self.assertEqual(guards.degraded("pdf-text+llm", 0.8,
                                         ExtractionResult(method="pdf-text+llm", overall_confidence=0.5)), "")
        self.assertEqual(guards.degraded("ocr+llm+vision", 0.6,
                                         ExtractionResult(method="ocr+llm", overall_confidence=0.7)), "")
        self.assertEqual(guards.degraded("", 0.0,
                                         ExtractionResult(method="ocr", overall_confidence=0.1)), "")


if __name__ == "__main__":
    unittest.main()
