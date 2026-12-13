"""Testy čtení výpisů (GPC, camt.053) a hledání symbolů.

Ukázkové soubory jsou složené tady podle veřejné dokumentace formátů,
s vymyšlenými účty a názvy.
"""

import unittest
from datetime import date
from decimal import Decimal

from uctokit.payments.camt053 import parse_camt053
from uctokit.payments.gpc import parse_gpc
from uctokit.payments.statement import domestic_account, strip_zeros, symbols_from_text


def gpc_header(account="0000001111111111", name="Stavby Vymyslene", old="0000000100000", old_sign="+",
               new="0000000250050", new_sign="+", number="012", day="131226"):
    line = ("074" + account + f"{name:<20}" + "121226" + old.zfill(14) + old_sign + new.zfill(14) + new_sign
            + "0".zfill(14) + "0" + "0".zfill(14) + "0" + number + day + " " * 14)
    assert len(line) == 128, len(line)
    return line


def gpc_item(counter="0000192222222222", doc="1234567890123", amount="150050", code="2", vs="20260001",
             bank="0800", ks="0308", ss="77", value="131226", name="Vymyslene stavebniny", currency="0203",
             day="131226"):
    line = ("075" + "0000001111111111" + counter + doc + amount.zfill(12) + code + vs.zfill(10)
            + "00" + bank + ks + ss.zfill(10) + value + f"{name:<20}" + "0" + currency + day)
    assert len(line) == 128, len(line)
    return line


class SymbolTests(unittest.TestCase):
    def test_forms(self):
        self.assertEqual(symbols_from_text("/VS/0020260001/SS/77/KS/0308 Faktura"),
                         {"vs": "20260001", "ss": "77", "ks": "308"})
        self.assertEqual(symbols_from_text("VS:123 ks 0308"), {"vs": "123", "ks": "308"})
        self.assertEqual(symbols_from_text("platba VS123456"), {"vs": "123456"})
        self.assertEqual(symbols_from_text("ZVS 5 / ABCVS7"), {})
        self.assertEqual(symbols_from_text("VS 12345678901"), {})  # 11 číslic není symbol
        self.assertEqual(symbols_from_text(""), {})

    def test_helpers(self):
        self.assertEqual(strip_zeros("0000000000"), "")
        self.assertEqual(domestic_account("000019", "2222222222", "0800"), "19-2222222222/0800")
        self.assertEqual(domestic_account("000000", "0000000000", "0800"), "")
        self.assertEqual(domestic_account("0", "1111111111", "0000"), "1111111111")


class GpcTests(unittest.TestCase):
    def test_header_and_items(self):
        data = "\r\n".join([
            gpc_header(),
            gpc_item(),
            gpc_item(counter="0000002222222222", amount="9900", code="1", vs="0", ks="0000", ss="0",
                     value="000000", name="Pujcovna strojů"),
            gpc_item(amount="500", code="4"),
            gpc_item(amount="700", code="5"),
            "076 doplňující záznam, přeskočí se",
        ]) + "\r\n"
        [statement] = parse_gpc(data.encode("cp1250"))
        self.assertEqual(statement.account, "1111111111")
        self.assertEqual(statement.number, "12")
        self.assertEqual(statement.date, date(2026, 12, 13))
        self.assertEqual(statement.opening_balance, Decimal("1000.00"))
        self.assertEqual(statement.closing_balance, Decimal("2500.50"))
        first, second, third, fourth = statement.lines
        self.assertEqual(first.amount, Decimal("1500.50"))
        self.assertEqual(first.counter_account, "19-2222222222/0800")
        self.assertEqual((first.vs, first.ks, first.ss), ("20260001", "308", "77"))
        self.assertEqual(first.transaction_id, "1234567890123")
        self.assertEqual(first.currency, "CZK")
        self.assertEqual(first.booking_date, date(2026, 12, 13))
        self.assertEqual(first.counter_name, "Vymyslene stavebniny")
        self.assertFalse(first.reversal)
        self.assertEqual(second.amount, Decimal("-99.00"))
        self.assertEqual((second.vs, second.ks, second.ss, second.value_date), ("", "", "", None))
        self.assertEqual(second.counter_name, "Pujcovna strojů")
        self.assertEqual((third.amount, third.reversal), (Decimal("5.00"), True))
        self.assertEqual((fourth.amount, fourth.reversal), (Decimal("-7.00"), True))

    def test_negative_balance_and_no_crlf(self):
        data = gpc_header(old_sign="-") + "\n" + gpc_item(currency="0978")
        [statement] = parse_gpc(data)
        self.assertEqual(statement.opening_balance, Decimal("-1000.00"))
        self.assertEqual(statement.lines[0].currency, "EUR")

    def test_item_without_header_and_empty(self):
        [statement] = parse_gpc(gpc_item())
        self.assertEqual(statement.account, "1111111111")
        self.assertEqual(len(statement.lines), 1)
        self.assertEqual(parse_gpc(b""), [])


CAMT = """<?xml version="1.0" encoding="UTF-8"?>
<Document xmlns="urn:iso:std:iso:20022:tech:xsd:camt.053.001.02">
 <BkToCstmrStmt>
  <GrpHdr><MsgId>M1</MsgId><CreDtTm>2026-12-13T08:00:00</CreDtTm></GrpHdr>
  <Stmt>
   <Id>S1</Id><ElctrncSeqNb>12</ElctrncSeqNb><CreDtTm>2026-12-13T08:00:00</CreDtTm>
   <Acct><Id><IBAN>{iban}</IBAN></Id><Ccy>CZK</Ccy></Acct>
   <Bal><Tp><CdOrPrtry><Cd>OPBD</Cd></CdOrPrtry></Tp><Amt Ccy="CZK">1000.00</Amt><CdtDbtInd>CRDT</CdtDbtInd>
        <Dt><Dt>2026-12-12</Dt></Dt></Bal>
   <Bal><Tp><CdOrPrtry><Cd>CLBD</Cd></CdOrPrtry></Tp><Amt Ccy="CZK">50.00</Amt><CdtDbtInd>DBIT</CdtDbtInd>
        <Dt><Dt>2026-12-13</Dt></Dt></Bal>
   <Ntry>
    <NtryRef>N1</NtryRef><Amt Ccy="CZK">1500.50</Amt><CdtDbtInd>CRDT</CdtDbtInd><Sts>BOOK</Sts>
    <BookgDt><Dt>2026-12-13</Dt></BookgDt><ValDt><Dt>2026-12-13</Dt></ValDt><AcctSvcrRef>B-100</AcctSvcrRef>
    <NtryDtls><TxDtls>
     <Refs><EndToEndId>/VS/20260001/SS/77/KS/0308</EndToEndId></Refs>
     <RltdPties><Dbtr><Nm>Vymyslena firma s.r.o.</Nm></Dbtr>
      <DbtrAcct><Id><Othr><Id>19-2222222222</Id></Othr></Id></DbtrAcct></RltdPties>
     <RltdAgts><DbtrAgt><FinInstnId><Othr><Id>0800</Id></Othr></FinInstnId></DbtrAgt></RltdAgts>
     <RmtInf><Ustrd>Faktura 2026/1</Ustrd></RmtInf>
    </TxDtls></NtryDtls>
   </Ntry>
   <Ntry>
    <Amt Ccy="CZK">99.00</Amt><CdtDbtInd>DBIT</CdtDbtInd><RvslInd>false</RvslInd>
    <BookgDt><DtTm>2026-12-13T10:00:00</DtTm></BookgDt><AcctSvcrRef>B-101</AcctSvcrRef>
    <NtryDtls><TxDtls>
     <RltdPties><Cdtr><Nm>Pujcovna</Nm></Cdtr><CdtrAcct><Id><IBAN>{other}</IBAN></Id></CdtrAcct></RltdPties>
     <RmtInf><Strd><CdtrRefInf><Ref>0000004321</Ref></CdtrRefInf></Strd></RmtInf>
    </TxDtls></NtryDtls>
   </Ntry>
   <Ntry>
    <Amt Ccy="CZK">300.00</Amt><CdtDbtInd>CRDT</CdtDbtInd><RvslInd>true</RvslInd>
    <BookgDt><Dt>2026-12-13</Dt></BookgDt><AcctSvcrRef>B-102</AcctSvcrRef>
    <NtryDtls>
     <TxDtls><Refs><AcctSvcrRef>B-102-a</AcctSvcrRef></Refs><AmtDtls><TxAmt><Amt Ccy="CZK">100.00</Amt></TxAmt></AmtDtls>
      <RmtInf><Ustrd>VS:11</Ustrd></RmtInf></TxDtls>
     <TxDtls><AmtDtls><TxAmt><Amt Ccy="CZK">200.00</Amt></TxAmt></AmtDtls>
      <RmtInf><Ustrd>VS 22</Ustrd></RmtInf></TxDtls>
    </NtryDtls>
   </Ntry>
  </Stmt>
 </BkToCstmrStmt>
</Document>
"""


class Camt053Tests(unittest.TestCase):
    def setUp(self):
        from uctokit.payments.orders import split_account

        self.iban = split_account("1111111111/0100").iban
        self.other = split_account("2222222222/0800").iban
        self.xml = CAMT.format(iban=self.iban, other=self.other)

    def test_statement_and_entries(self):
        [statement] = parse_camt053(self.xml.encode("utf-8"))
        self.assertEqual(statement.account, self.iban)
        self.assertEqual(statement.number, "12")
        self.assertEqual(statement.currency, "CZK")
        self.assertEqual(statement.date, date(2026, 12, 13))
        self.assertEqual(statement.opening_balance, Decimal("1000.00"))
        self.assertEqual(statement.closing_balance, Decimal("-50.00"))
        first, second, split_a, split_b = statement.lines
        self.assertEqual(first.amount, Decimal("1500.50"))
        self.assertEqual(first.transaction_id, "B-100")
        self.assertEqual(first.counter_account, "19-2222222222/0800")
        self.assertEqual(first.counter_name, "Vymyslena firma s.r.o.")
        self.assertEqual((first.vs, first.ss, first.ks), ("20260001", "77", "308"))
        self.assertEqual(first.message, "Faktura 2026/1")
        self.assertEqual(first.value_date, date(2026, 12, 13))
        self.assertEqual(second.amount, Decimal("-99.00"))
        self.assertEqual(second.booking_date, date(2026, 12, 13))
        self.assertEqual(second.counter_account, self.other)
        self.assertEqual(second.vs, "4321")
        self.assertEqual((split_a.amount, split_a.vs, split_a.transaction_id, split_a.reversal),
                         (Decimal("100.00"), "11", "B-102-a", True))
        self.assertEqual((split_b.amount, split_b.vs, split_b.transaction_id),
                         (Decimal("200.00"), "22", "B-102-2"))

    def test_namespace_version_does_not_matter(self):
        xml = self.xml.replace("camt.053.001.02", "camt.053.001.08")
        self.assertEqual(len(parse_camt053(xml)[0].lines), 4)

    def test_rejects_dtd_and_broken_xml(self):
        with self.assertRaises(ValueError) as ctx:
            parse_camt053('<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "b">]><Document/>')
        self.assertIn("DTD", str(ctx.exception))
        with self.assertRaises(ValueError):
            parse_camt053("<Document><Stmt>")

    def test_entry_without_details(self):
        xml = ('<Document><BkToCstmrStmt><Stmt><Acct><Id><Othr><Id>1111111111</Id></Othr></Id></Acct>'
               '<Ntry><Amt Ccy="CZK">5</Amt><CdtDbtInd>DBIT</CdtDbtInd><NtryRef>R9</NtryRef></Ntry>'
               '</Stmt></BkToCstmrStmt></Document>')
        [statement] = parse_camt053(xml)
        self.assertEqual(statement.account, "1111111111")
        [line] = statement.lines
        self.assertEqual((line.amount, line.transaction_id, line.counter_account), (Decimal("-5"), "R9", ""))


if __name__ == "__main__":
    unittest.main()
