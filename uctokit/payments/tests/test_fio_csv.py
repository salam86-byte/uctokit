"""Testy čtení CSV výpisu z Fio banky. Soubory jsou složené tady, účty a názvy vymyšlené."""

import unittest
from datetime import date
from decimal import Decimal

from uctokit.payments.fio_csv import parse_fio_csv

API = """accountId;1111111111
bankId;2010
currency;CZK
openingBalance;1000,00

ID pohybu;Datum;Objem;Měna;Protiúčet;Název protiúčtu;Kód banky;Název banky;KS;VS;SS;Uživatelská identifikace;Zpráva pro příjemce;Typ
1147608196;13.12.2026;-12100,00;CZK;19-2222222222;Vymyšlené stavebniny;0800;Banka;0308;0020260001;;;Faktura 20260001;Platba
1147608197;14.12.2026;5000,50;CZK;;"Pokusný; Jan";;;;;;vklad;;Vklad
"""


class FioCsvTests(unittest.TestCase):
    def test_file_from_api(self):
        statement = parse_fio_csv("﻿".encode() + API.encode())
        self.assertEqual(statement.account, "1111111111/2010")
        first, second = statement.lines
        self.assertEqual((first.transaction_id, first.booking_date, first.amount, first.currency),
                         ("1147608196", date(2026, 12, 13), Decimal("-12100.00"), "CZK"))
        self.assertEqual((first.counter_account, first.counter_name, first.vs, first.ks, first.message),
                         ("19-2222222222/0800", "Vymyšlené stavebniny", "20260001", "308", "Faktura 20260001"))
        self.assertEqual((second.amount, second.counter_account, second.counter_name, second.message),
                         (Decimal("5000.50"), "", "Pokusný; Jan", "vklad"))

    def test_file_from_bank_website(self):
        text = ('Výpis č. 12/2026 z účtu "1111111111/2010"\r\n\r\n'
                '"ID operace";"Datum";"Objem";"Měna";"Protiúčet";"Kód banky";"VS"\r\n'
                '"5";"1. 12. 2026";"-1 500,00";"CZK";"3333333333";"0300";"7"\r\n;;;;;;\r\n')
        statement = parse_fio_csv(text.encode("cp1250"))
        self.assertEqual((statement.account, len(statement.lines)), ("1111111111/2010", 1))
        line = statement.lines[0]
        self.assertEqual((line.amount, line.counter_account, line.vs), (Decimal("-1500.00"), "3333333333/0300", "7"))

    def test_other_delimiters_and_amounts(self):
        tab = parse_fio_csv("Datum\tObjem\n2026-12-01\t−1.234,50\n")
        self.assertEqual((tab.account, tab.lines[0].amount, tab.lines[0].transaction_id), ("", Decimal("-1234.50"), ""))
        comma = parse_fio_csv('Datum,Objem\n2026-12-01,"1,234.50"\n')
        self.assertEqual(comma.lines[0].amount, Decimal("1234.50"))

    def test_nothing_is_skipped_silently(self):
        with self.assertRaisesRegex(ValueError, "řádku 2"):
            parse_fio_csv("Datum;Objem\n1.12.2026;sto korun\n")
        with self.assertRaisesRegex(ValueError, "tabulka pohybů"):
            parse_fio_csv("nějaký;jiný soubor\n1;2\n")
        self.assertEqual(parse_fio_csv("Datum;Objem\n").lines, [])


if __name__ == "__main__":
    unittest.main()
