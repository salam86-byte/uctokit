"""Testy zápisu dávek (ABO, pain.001) a společného platebního příkazu.

Jen vymyšlené účty postavené na 1111111111 / 2222222222 (projdou mod 11 i mod 97).
"""

import unittest
import xml.etree.ElementTree as ET
from datetime import date, datetime
from decimal import Decimal

from uctokit.payments.abo import build_abo, encode_abo
from uctokit.payments.orders import PaymentOrder, check_orders, order_problems, split_account, to_halere
from uctokit.payments.pain001 import NAMESPACE, build_pain001, remittance, swift_id, swift_text

PAYER = "1111111111/0100"


def order(**kw):
    base = dict(account_to="2222222222/0800", amount=Decimal("1500.50"), due_date=date(2026, 12, 15),
                vs="20260001", recipient_name="Vymyšlené stavebniny s.r.o.")
    base.update(kw)
    return PaymentOrder(**base)


class OrderTests(unittest.TestCase):
    def test_split_domestic_and_iban(self):
        account = split_account("19-1111111111/0800")
        self.assertEqual((account.prefix, account.number, account.bank_code), ("19", "1111111111", "0800"))
        self.assertEqual(account.domestic, "19-1111111111")
        again = split_account(account.iban)
        self.assertEqual(again, account)
        self.assertEqual(str(split_account("CZ" + account.iban[2:])), "19-1111111111/0800")

    def test_leading_zeros_are_dropped(self):
        self.assertEqual(str(split_account("000019-1111111111/0800")), "19-1111111111/0800")
        self.assertEqual(str(split_account(" 2222 222 222/0800 ")), "2222222222/0800")

    def test_bad_accounts_say_why(self):
        for value, text in (("", "Chybí"), ("1111111112/0800", "není platné"),
                            ("CZ0000000000000000000000", "IBAN"), ("DE89370400440532013000", "zahraniční")):
            with self.assertRaises(ValueError) as ctx:
                split_account(value)
            self.assertIn(text, str(ctx.exception))

    def test_halere(self):
        self.assertEqual(to_halere(Decimal("1500.5")), 150050)
        self.assertEqual(to_halere("0.01"), 1)
        for bad in ("0", "-1", "1.001", "abc"):
            with self.assertRaises(ValueError):
                to_halere(bad)

    def test_problems_list_every_issue(self):
        problems = order_problems(order(account_to="1111111112/0800", amount=Decimal("0"),
                                        vs="12A", ks="12345", message="x" * 141))
        self.assertEqual(len(problems), 5)
        self.assertEqual(order_problems(order()), [])

    def test_check_orders_rejects_empty_and_numbers_payments(self):
        with self.assertRaises(ValueError):
            check_orders([])
        with self.assertRaises(ValueError) as ctx:
            check_orders([order(), order(vs="X")])
        self.assertIn("Platba 2:", str(ctx.exception))


class AboTests(unittest.TestCase):
    def build(self, orders, **kw):
        return build_abo(orders, payer_account=PAYER, payer_name="Stavby Vymyšlené s.r.o.",
                         created=date(2026, 12, 13), **kw)

    def test_structure_matches_documentation(self):
        text = self.build([
            order(),
            order(account_to="19-1111111111/0800", amount=Decimal("99"), vs="", ks="308", ss="77",
                  message="Faktura 2026/15"),
        ])
        self.assertTrue(text.endswith("\r\n"))
        lines = text.split("\r\n")[:-1]
        self.assertEqual(lines[0], "UHL1131226Stavby Vymyšlené s.r0000000000001999")
        self.assertEqual(len(lines[0]), 46)
        self.assertEqual(lines[1], "1 1501 001000 0100")
        self.assertEqual(lines[2], "2 1111111111 159950 151226")
        self.assertEqual(lines[3], "2222222222 150050 20260001 08000000    ")
        self.assertEqual(lines[4], "19-1111111111 9900 0 08000308 77 AV:Faktura 2026/15")
        self.assertEqual(lines[5:], ["3 +", "5 +"])

    def test_group_per_due_date_sums_to_the_haler(self):
        orders = [order(due_date=date(2026, 12, 20), amount=Decimal("0.01")),
                  order(amount=Decimal("100.10")), order(amount=Decimal("200.20"))]
        lines = self.build(orders).split("\r\n")
        groups = [line for line in lines if line.startswith("2 ")]
        self.assertEqual(groups, ["2 1111111111 30030 151226", "2 1111111111 1 201226"])
        items = sum(int(line.split()[1]) for line in lines
                    if line and line[0].isdigit() and not line.startswith(("1 ", "2 ", "3 ", "5 ")))
        self.assertEqual(items, 30031)

    def test_message_is_one_line_cp1250(self):
        text = self.build([order(message="Řádek\r\njedna ✓ " + "x" * 125)])
        item = text.split("\r\n")[3]
        message = item.split("AV:", 1)[1]
        self.assertEqual(message, "Řádek jedna ? " + "x" * 125)
        self.assertIn("Ř".encode("cp1250"), encode_abo(text))

    def test_long_message_is_refused_not_cut(self):
        with self.assertRaises(ValueError) as ctx:
            self.build([order(message="x" * 141)])
        self.assertIn("140", str(ctx.exception))

    def test_codes_and_client_number(self):
        header = self.build([order()], client_number="123", fixed_code="111111",
                            secret_code="222222", file_number=7).split("\r\n")[:2]
        self.assertEqual(header[0][30:], "0000000123001999111111222222")
        self.assertEqual(header[1], "1 1501 007000 0100")
        for kw in (dict(fixed_code="111111"), dict(fixed_code="1", secret_code="2"), dict(file_number=1000)):
            with self.assertRaises(ValueError):
                self.build([order()], **kw)

    def test_bad_order_writes_nothing(self):
        with self.assertRaises(ValueError):
            self.build([order(), order(account_to="1111111112/0800")])


class Pain001Tests(unittest.TestCase):
    def build(self, orders, **kw):
        return build_pain001(orders, payer_account=PAYER, payer_name="Stavby Vymyšlené s.r.o.",
                             message_id="DAVKA-2026-12-13-01", created=datetime(2026, 12, 13, 10, 30), **kw)

    def ns(self, path):
        return "/".join(f"{{{NAMESPACE}}}{part}" for part in path.split("/"))

    def test_xml_structure_and_sums(self):
        root = ET.fromstring(self.build([
            order(), order(amount=Decimal("0.49"), vs="", ks="308", ss="77", message="Záloha č. 3"),
            order(due_date=date(2026, 12, 20), amount=Decimal("10")),
        ]))
        self.assertEqual(root.tag, f"{{{NAMESPACE}}}Document")
        header = root.find(self.ns("CstmrCdtTrfInitn/GrpHdr"))
        self.assertEqual(header.find(self.ns("NbOfTxs")).text, "3")
        self.assertEqual(header.find(self.ns("CtrlSum")).text, "1510.99")
        infos = root.findall(self.ns("CstmrCdtTrfInitn/PmtInf"))
        self.assertEqual([i.find(self.ns("ReqdExctnDt")).text for i in infos], ["2026-12-15", "2026-12-20"])
        self.assertEqual([i.find(self.ns("CtrlSum")).text for i in infos], ["1500.99", "10.00"])
        self.assertEqual(infos[0].find(self.ns("DbtrAcct/Id/IBAN")).text, split_account(PAYER).iban)
        self.assertEqual(infos[0].find(self.ns("DbtrAgt/FinInstnId/Othr/Id")).text, "NOTPROVIDED")
        tx = infos[0].findall(self.ns("CdtTrfTxInf"))[1]
        self.assertEqual(tx.find(self.ns("Amt/InstdAmt")).attrib["Ccy"], "CZK")
        self.assertEqual(tx.find(self.ns("Amt/InstdAmt")).text, "0.49")
        self.assertEqual(tx.find(self.ns("PmtId/EndToEndId")).text, "NOTPROVIDED")
        self.assertEqual(tx.find(self.ns("Cdtr/Nm")).text, "Vymyslene stavebniny s.r.o.")
        self.assertEqual(tx.find(self.ns("RmtInf/Ustrd")).text, "/SS/77/KS/308 Zaloha c. 3")

    def test_batch_booking(self):
        path = self.ns("CstmrCdtTrfInitn/PmtInf/BtchBookg")
        self.assertEqual(ET.fromstring(self.build([order()])).find(path).text, "true")
        self.assertEqual(ET.fromstring(self.build([order()], batch_booking=False)).find(path).text, "false")

    def test_remittance_puts_symbols_first(self):
        self.assertEqual(remittance(order(ks="308", ss="5", message="")), "/VS/20260001/SS/5/KS/308")
        self.assertEqual(remittance(order(vs="", message="Díky!")), "Diky")
        long = remittance(order(message="x" * 200))
        self.assertEqual(len(long), 140)
        self.assertTrue(long.startswith("/VS/20260001 x"))

    def test_swift_rules(self):
        self.assertEqual(swift_text("Příliš žluťoučký kůň & <spol>", 70), "Prilis zlutoucky kun spol")
        self.assertEqual(swift_id("//a//b c/"), "a/bc")
        self.assertEqual(swift_id("///"), "NOTPROVIDED")

    def test_bic_and_end_to_end(self):
        root = ET.fromstring(self.build([order(bic="gibaczpx", end_to_end_id="FA/2026/1")], payer_bic="KOMBCZPP"))
        info = root.find(self.ns("CstmrCdtTrfInitn/PmtInf"))
        self.assertEqual(info.find(self.ns("DbtrAgt/FinInstnId/BIC")).text, "KOMBCZPP")
        tx = info.find(self.ns("CdtTrfTxInf"))
        self.assertEqual(tx.find(self.ns("CdtrAgt/FinInstnId/BIC")).text, "GIBACZPX")
        self.assertEqual(tx.find(self.ns("PmtId/EndToEndId")).text, "FA/2026/1")
        with self.assertRaises(ValueError):
            self.build([order(bic="XYZ")])

    def test_needs_names_and_message_id(self):
        with self.assertRaises(ValueError):
            self.build([order(recipient_name="")])
        with self.assertRaises(ValueError):
            build_pain001([order()], payer_account=PAYER, payer_name="Firma", message_id="//",
                          created=datetime(2026, 12, 13))

    def test_text_is_escaped(self):
        xml = self.build([order(recipient_name="A & B <s.r.o.>")])
        ET.fromstring(xml)
        self.assertNotIn("<s.r.o.>", xml)


if __name__ == "__main__":
    unittest.main()
