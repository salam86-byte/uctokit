"""Výpis z Fio banky ve formátu CSV – čtení souboru.

Sloupce podle veřejné dokumentace „FIO API Bankovnictví“ (kapitola CSV): nejdřív
řádky ``klíč;hodnota`` s údaji o účtu (``accountId``, ``bankId``, ``openingBalance``…),
pak hlavička tabulky a pohyby. Soubor stažený z internetového bankovnictví má jiný
úvod a jiné pořadí sloupců, proto se sloupce hledají podle názvů v hlavičce.

Oddělovač (středník, tabulátor, čárka) a znaková sada (UTF-8, Windows-1250) se
poznají ze souboru. Pohyb, kterému chybí datum nebo částka, je chyba – tiše se
nepřeskočí nic.
"""

from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation

from uctokit.payments.statement import Statement, StatementLine, strip_zeros

BANK_CODE = "2010"

_COLUMNS = {
    "id": ("id pohybu", "id operace"),
    "date": ("datum", "datum pohybu"),
    "amount": ("objem", "částka"),
    "currency": ("měna",),
    "account": ("protiúčet", "číslo protiúčtu"),
    "bank": ("kód banky",),
    "name": ("název protiúčtu", "název protistrany"),
    "vs": ("vs", "variabilní symbol"),
    "ks": ("ks", "konstantní symbol"),
    "ss": ("ss", "specifický symbol"),
    "message": ("zpráva pro příjemce",),
    "user_text": ("uživatelská identifikace",),
}


def _decode(data: bytes | str) -> str:
    if isinstance(data, str):
        return data.lstrip("﻿")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("cp1250", errors="replace")


def _amount(raw: str) -> Decimal | None:
    """``-1 500,00`` i ``-1500.00``; obojí oddělovač = ten poslední je desetinný."""
    text = re.sub(r"\s", "", raw or "").replace("−", "-")
    if "," in text and "." in text:
        thousands = "." if text.rfind(",") > text.rfind(".") else ","
        text = text.replace(thousands, "")
    text = text.replace(",", ".")
    if not re.fullmatch(r"[+-]?\d+(\.\d+)?", text):
        return None
    try:
        return Decimal(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        return None


def _date(raw: str) -> date | None:
    text = (raw or "").strip()
    czech = re.match(r"(\d{1,2})\.\s*(\d{1,2})\.\s*(\d{4})", text)
    iso = re.match(r"(\d{4})-(\d{2})-(\d{2})", text)
    try:
        if czech:
            return date(int(czech[3]), int(czech[2]), int(czech[1]))
        if iso:
            return date(int(iso[1]), int(iso[2]), int(iso[3]))
    except ValueError:
        pass
    return None


def _header_index(lines: list[str]) -> int | None:
    for index, line in enumerate(lines):
        names = {cell.strip().strip('"').lower() for cell in re.split(r"[;\t,]", line)}
        if names & set(_COLUMNS["date"]) and names & set(_COLUMNS["amount"]):
            return index
    return None


def _account(head: list[str]) -> str:
    """Číslo účtu z úvodu: ``accountId;…`` + ``bankId;…``, nebo text „z účtu 123/2010“."""
    values = {}
    for line in head:
        key, _, value = re.sub(r'"', "", line).replace("\t", ";").replace(",", ";").partition(";")
        values[key.strip().lower()] = value.strip(" ;")
    number = values.get("accountid", "")
    if re.fullmatch(r"(\d{1,6}-)?\d{2,10}", number):
        return f"{number}/{values.get('bankid') or BANK_CODE}"
    # Jen kód Fio banky: „výpis č. 12/2026“ číslo účtu není.
    found = re.search(rf"(?<![\d-])((?:\d{{1,6}}-)?\d{{2,10}}/{BANK_CODE})(?!\d)", "\n".join(head))
    return found.group(1) if found else ""


def parse_fio_csv(data: bytes | str) -> Statement:
    """Rozparsuje CSV výpis. Soubor bez tabulky pohybů → ``ValueError`` s českým důvodem."""
    lines = _decode(data).splitlines()
    start = _header_index(lines)
    if start is None:
        raise ValueError("V souboru není tabulka pohybů se sloupci Datum a Objem.")
    delimiter = max(";\t,", key=lines[start].count)
    rows = list(csv.reader(io.StringIO("\n".join(lines[start:])), delimiter=delimiter))
    header = [cell.strip().lower() for cell in rows[0]]
    positions = {field: next((header.index(name) for name in names if name in header), None)
                 for field, names in _COLUMNS.items()}
    statement = Statement(account=_account(lines[:start]), currency="CZK")
    for number, row in enumerate(rows[1:], start=start + 2):
        cell = {field: row[index].strip() if index is not None and index < len(row) else ""
                for field, index in positions.items()}
        booked, amount = _date(cell["date"]), _amount(cell["amount"])
        if booked is None and amount is None:
            continue                       # prázdný řádek nebo součet pod tabulkou
        if booked is None or amount is None:
            raise ValueError(f"Na řádku {number} chybí datum nebo částka pohybu.")
        account = cell["account"].replace(" ", "")
        if account and cell["bank"] and "/" not in account and not account[:2].isalpha():
            account = f"{account}/{cell['bank']}"
        statement.lines.append(StatementLine(
            transaction_id=cell["id"], booking_date=booked, value_date=None, amount=amount,
            currency=cell["currency"].upper() or "CZK", counter_account=account, counter_name=cell["name"],
            vs=strip_zeros(cell["vs"]), ks=strip_zeros(cell["ks"]), ss=strip_zeros(cell["ss"]),
            message=cell["message"] or cell["user_text"]))
    return statement
