"""Název dodavatele a IČO bez AI (v0.13.0) — jen tam, kde ho layout prozradí."""
import unittest
from decimal import Decimal

from uctokit.invoices import heuristics

SLITE_SLOUPCE = """FAKTURA – daňový doklad č. 20260204
Dodavatel: Odběratel:
Tesařství Novotný Stavby Vymyšlené s.r.o.
Zahradní 472 Testovací 1
792 01 Mlýnec 700 00 Pokusov
IČO: 27614425 IČO: 12345679
DIČ: CZ27614425 DIČ: CZ12345679
Bankovní účet: 1111111111/0100
Položka Množ. MJ Cena/MJ Celkem
Kabel CYKY 3x2,5 32 m 38,00 1 216,00
Celkem k úhradě: 1 471,36 Kč
"""

PATICKA = """Stavby Vymyšlené s.r.o. Faktura
IČO: 12345679
Číslo faktury: 20260215
Celkem k úhradě: 1 000,00 Kč
Pila Kříž s.r.o. · Zahradní 707, 794 01 Dolní Ves · IČO 27614425 · zapsán v OR
"""

UCTENKA = """Elektro Šťastný
Průmyslová 861
794 01 Dolní Ves
IČO: 27614425 DIČ: CZ27614425
Účtenka č. 881
CELKEM Kč 99,00
"""


class SupplierNameTests(unittest.TestCase):
    def test_merged_columns_pick_supplier_ico_by_header_order(self):
        inv = heuristics.extract_from_text(SLITE_SLOUPCE)
        self.assertEqual(inv.supplier_ico.value, "27614425")
        self.assertEqual(inv.supplier_dic.value, "CZ27614425")
        self.assertEqual(inv.total_amount.value, Decimal("1471.36"))

    def test_merged_columns_name_only_with_own_name(self):
        self.assertFalse(heuristics.extract_from_text(SLITE_SLOUPCE).supplier_name.is_present)
        inv = heuristics.extract_from_text(SLITE_SLOUPCE, own_names=["Stavby Vymyšlené s.r.o."])
        self.assertEqual(inv.supplier_name.value, "Tesařství Novotný")

    def test_footer_and_own_ico(self):
        inv = heuristics.extract_from_text(PATICKA, own_icos=["12345679"])
        self.assertEqual(inv.supplier_ico.value, "27614425")
        self.assertEqual(inv.supplier_name.value, "Pila Kříž s.r.o.")

    def test_receipt_name_above_address(self):
        self.assertEqual(heuristics.extract_from_text(UCTENKA).supplier_name.value, "Elektro Šťastný")
        self.assertTrue(heuristics.looks_like_cash_receipt(UCTENKA + "Hotově"))
        self.assertFalse(heuristics.looks_like_cash_receipt(SLITE_SLOUPCE))

    def test_invoice_number_inside_line(self):
        self.assertEqual(heuristics.extract_from_text(SLITE_SLOUPCE).invoice_number.value, "20260204")
        self.assertEqual(heuristics.extract_from_text(UCTENKA).invoice_number.value, "881")

    def test_labels_and_two_companies_are_not_names(self):
        self.assertEqual(heuristics._clean_name("Objednávka číslo"), "")
        self.assertEqual(heuristics._clean_name("černá/šedá"), "")
        self.assertEqual(heuristics._clean_name("Pila Kříž s.r.o. Stavby Vymyšlené s.r.o."), "")


if __name__ == "__main__":
    unittest.main()
