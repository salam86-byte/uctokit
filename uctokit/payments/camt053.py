"""Bankovní výpis v XML ISO 20022 ``camt.053`` – čtení souboru.

Čte se podle místních jmen prvků, takže projde verze 001.02 i novější
(``camt.053.001.02`` až ``.08``) i různé jmenné prostory. Z výpisu (``Stmt``):
účet (``Acct/Id/IBAN`` nebo ``Othr/Id``), číslo (``ElctrncSeqNb``/``LglSeqNb``),
datum, počáteční (``OPBD``) a konečný (``CLBD``) zůstatek; z každého pohybu
(``Ntry``) částka a měna, ``CdtDbtInd`` (CRDT připsáno, DBIT odepsáno),
``RvslInd`` (storno), datum zaúčtování a valuty, reference banky
a z podrobností (``NtryDtls/TxDtls``) protistrana, její účet a zpráva.

Tuzemské symboly nemají v ISO 20022 vlastní prvek a banky je dávají na různá
místa (zpráva ``Ustrd``, ``EndToEndId``, ``CdtrRefInf/Ref``) – hledají se ve
všech přes :func:`uctokit.payments.statement.symbols_from_text`; čistě číselná
``CdtrRefInf/Ref`` bez označení se bere jako variabilní symbol.

Pohyb s víc transakcemi v ``NtryDtls`` (hromadná položka) se rozdělí, když má
každá transakce svou částku; jinak zůstane jedním řádkem.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from datetime import date
from decimal import Decimal, InvalidOperation

from uctokit.payments.statement import Statement, StatementLine, domestic_account, symbols_from_text


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _child(element, *path):
    """První potomek po cestě místních jmen (``None``, když chybí)."""
    for name in path:
        if element is None:
            return None
        element = next((c for c in element if _local(c.tag) == name), None)
    return element


def _children(element, name):
    return [c for c in element if _local(c.tag) == name] if element is not None else []


def _text(element, *path) -> str:
    found = _child(element, *path)
    return (found.text or "").strip() if found is not None and found.text else ""


def _date(element, *path) -> date | None:
    node = _child(element, *path)
    if node is None:
        return None
    own = (node.text or "").strip() if len(node) == 0 else ""
    raw = (own or _text(node, "Dt") or _text(node, "DtTm"))[:10]
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _decimal(raw: str) -> Decimal | None:
    try:
        return Decimal(raw) if raw else None
    except InvalidOperation:
        return None


def _account(account_node, agent_node=None) -> str:
    """IBAN, nebo tuzemské číslo z ``Othr/Id`` doplněné kódem banky z agenta."""
    if account_node is None:
        return ""
    iban = _text(account_node, "Id", "IBAN")
    if iban:
        return re.sub(r"\s", "", iban).upper()
    other = re.sub(r"\s", "", _text(account_node, "Id", "Othr", "Id"))
    if not other:
        return ""
    if "/" in other:
        return other
    bank_code = ""
    if agent_node is not None:
        for candidate in (_text(agent_node, "FinInstnId", "ClrSysMmbId", "MmbId"),
                          _text(agent_node, "FinInstnId", "Othr", "Id")):
            if re.fullmatch(r"\d{4}", candidate):
                bank_code = candidate
                break
    prefix, _, number = other.rpartition("-")
    if not number.isdigit() or (prefix and not prefix.isdigit()):
        return other
    return domestic_account(prefix, number, bank_code)


def _check_xml(text: str) -> None:
    """Výpis nikdy nemá DTD – soubor s ní se odmítne (ochrana proti rozbalovacím entitám)."""
    if re.search(r"<!DOCTYPE|<!ENTITY", text[:4096], re.IGNORECASE):
        raise ValueError("Soubor obsahuje DTD – výpis z banky ji nemá, soubor nejde načíst.")


def parse_camt053(data: bytes | str) -> list[Statement]:
    """Rozparsuje camt.053 na výpisy. Neplatné XML → ``ValueError`` s českým důvodem."""
    text = data.decode("utf-8", errors="replace") if isinstance(data, bytes) else data
    text = text.lstrip("﻿")
    _check_xml(text)
    try:
        root = ET.fromstring(text)
    except ET.ParseError:
        raise ValueError("Soubor není platné XML výpisu (camt.053).") from None
    statements = []
    for stmt in root.iter():
        if _local(stmt.tag) != "Stmt":
            continue
        account_node = _child(stmt, "Acct")
        statement = Statement(
            account=_account(account_node),
            number=_text(stmt, "ElctrncSeqNb") or _text(stmt, "LglSeqNb") or _text(stmt, "Id"),
            date=_date(stmt, "FrToDt", "ToDtTm") or _created(stmt),
            currency=_text(account_node, "Ccy"),
        )
        for balance in _children(stmt, "Bal"):
            code = _text(balance, "Tp", "CdOrPrtry", "Cd")
            amount = _decimal(_text(balance, "Amt"))
            if amount is not None and _text(balance, "CdtDbtInd") == "DBIT":
                amount = -amount
            if code == "OPBD":
                statement.opening_balance = amount
            elif code == "CLBD":
                statement.closing_balance = amount
            amount_node = _child(balance, "Amt")
            if not statement.currency and amount_node is not None:
                statement.currency = amount_node.get("Ccy", "")
        for entry in _children(stmt, "Ntry"):
            statement.lines.extend(_entry_lines(entry))
        statements.append(statement)
    return statements


def _created(stmt) -> date | None:
    raw = _text(stmt, "CreDtTm")[:10]
    try:
        return date.fromisoformat(raw) if raw else None
    except ValueError:
        return None


def _entry_lines(entry) -> list[StatementLine]:
    credit = _text(entry, "CdtDbtInd") == "CRDT"
    amount_node = _child(entry, "Amt")
    amount = _decimal(_text(entry, "Amt")) or Decimal("0")
    currency = amount_node.get("Ccy", "") if amount_node is not None else ""
    base = dict(
        booking_date=_date(entry, "BookgDt"),
        value_date=_date(entry, "ValDt"),
        currency=currency,
        reversal=_text(entry, "RvslInd").lower() == "true",
    )
    entry_ref = _text(entry, "AcctSvcrRef") or _text(entry, "NtryRef")
    details = [tx for d in _children(entry, "NtryDtls") for tx in _children(d, "TxDtls")]
    with_amounts = [tx for tx in details if _tx_amount(tx) is not None]
    if len(details) > 1 and len(with_amounts) == len(details):
        return [_line(tx, _tx_amount(tx), credit, entry_ref, index, **base)
                for index, tx in enumerate(details, start=1)]
    return [_line(details[0] if details else None, amount, credit, entry_ref, 0, **base)]


def _tx_amount(tx) -> Decimal | None:
    return (_decimal(_text(tx, "AmtDtls", "TxAmt", "Amt"))
            or _decimal(_text(tx, "Amt")))


def _line(tx, amount: Decimal, credit: bool, entry_ref: str, index: int, **base) -> StatementLine:
    signed = amount if credit else -amount
    if tx is None:
        return StatementLine(transaction_id=entry_ref, amount=signed, **base)
    refs = _child(tx, "Refs")
    tx_ref = _text(refs, "AcctSvcrRef") or _text(refs, "TxId")
    transaction_id = tx_ref or (f"{entry_ref}-{index}" if index and entry_ref else entry_ref)
    parties, agents = _child(tx, "RltdPties"), _child(tx, "RltdAgts")
    # Protistrana: u připsané platby plátce, u odepsané příjemce.
    side, agent = ("Dbtr", "DbtrAgt") if credit else ("Cdtr", "CdtrAgt")
    name = _text(parties, side, "Nm") or _text(parties, side, "Pty", "Nm")
    account = _account(_child(parties, f"{side}Acct"), _child(agents, agent))
    unstructured = " ".join(
        (u.text or "").strip() for r in _children(tx, "RmtInf") for u in _children(r, "Ustrd") if u.text)
    references = [_text(refs, "EndToEndId"), _text(refs, "InstrId")]
    structured_refs = [
        _text(s, "CdtrRefInf", "Ref") for r in _children(tx, "RmtInf") for s in _children(r, "Strd")]
    symbols: dict[str, str] = {}
    for source in (unstructured, *references, *structured_refs):
        for key, value in symbols_from_text(source).items():
            symbols.setdefault(key, value)
    if "vs" not in symbols:
        for ref in structured_refs:
            if re.fullmatch(r"\d{1,10}", ref):
                symbols["vs"] = ref.lstrip("0") or "0"
                break
    return StatementLine(
        transaction_id=transaction_id, amount=signed, counter_account=account,
        counter_name=name, vs=symbols.get("vs", ""), ks=symbols.get("ks", ""),
        ss=symbols.get("ss", ""), message=unstructured, **base,
    )
