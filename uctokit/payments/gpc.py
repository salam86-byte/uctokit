"""Bankovní výpis ve formátu GPC (ABO) – čtení souboru.

Struktura podle veřejné dokumentace „Struktura GPC formátu (pro elektronické
výpisy)“ (Fio banka). Záznamy mají pevnou délku 128 znaků + CR LF, bez
oddělovačů, čísla zleva doplněná nulami:

- ``074`` – hlavička výpisu: účet (4–19), název (20–39), datum starého zůstatku
  (40–45), starý zůstatek v haléřích + znaménko (46–60), nový zůstatek + znaménko
  (61–75), obraty debet (76–90) a kredit (91–105), číslo výpisu (106–108),
  datum účtování (109–114),
- ``075`` – pohyb: účet (4–19), účet protistrany (20–35), číslo dokladu (36–48),
  částka v haléřích (49–60), kód účtování (61: 1 debet, 2 kredit, 4 storno
  debetu, 5 storno kreditu), VS (62–71), ``00`` + kód banky protistrany + KS
  (72–81), SS (82–91), valuta (92–97), název protistrany (98–117), kód měny
  (119–122, 0203 = Kč), datum splatnosti (123–128).

Ostatní záznamy (doplňkové 076, 078, 079 některých bank) se přeskočí. Znaková
sada Windows-1250. Banky se v drobnostech liší (valuta bývá ``000000``), proto se
prázdná pole čtou jako „nevyplněno“, ne jako chyba.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

from uctokit.payments.statement import (
    CURRENCY_CODES,
    Statement,
    StatementLine,
    domestic_account,
    strip_zeros,
)

ENCODING = "cp1250"


def _date(text: str) -> date | None:
    text = text.strip()
    if len(text) != 6 or not text.isdigit() or text == "000000":
        return None
    day, month, year = int(text[0:2]), int(text[2:4]), int(text[4:6])
    try:
        return date(2000 + year, month, day)
    except ValueError:
        return None


def _halere(digits: str, sign: str = "+") -> Decimal:
    value = Decimal(int(digits.strip() or "0")) / 100
    return -value if sign == "-" else value


def _field(line: str, start: int, end: int) -> str:
    """Pole podle pozic z dokumentace (počítáno od 1, včetně obou konců)."""
    return line[start - 1:end]


def _account16(digits: str, bank_code: str = "") -> str:
    digits = digits.strip().zfill(16)
    return domestic_account(digits[:6], digits[6:], bank_code)


def parse_gpc(data: bytes | str) -> list[Statement]:
    """Rozparsuje GPC soubor na výpisy. Neznámé řádky přeskočí, pohyb bez hlavičky
    výpisu dostane výpis s účtem z řádku pohybu."""
    text = data.decode(ENCODING, errors="replace") if isinstance(data, bytes) else data
    statements: list[Statement] = []
    current: Statement | None = None
    for raw in text.splitlines():
        line = raw.rstrip("\r\n")
        kind = line[:3]
        if kind == "074":
            line = line.ljust(114)
            current = Statement(
                account=_account16(_field(line, 4, 19)),
                number=strip_zeros(_field(line, 106, 108)),
                date=_date(_field(line, 109, 114)),
                opening_balance=_halere(_field(line, 46, 59), _field(line, 60, 60)),
                closing_balance=_halere(_field(line, 61, 74), _field(line, 75, 75)),
                currency="CZK",
            )
            statements.append(current)
        elif kind == "075":
            line = line.ljust(128)
            if current is None:
                current = Statement(account=_account16(_field(line, 4, 19)), currency="CZK")
                statements.append(current)
            current.lines.append(_transaction(line))
    return statements


def _transaction(line: str) -> StatementLine:
    code = _field(line, 61, 61)
    amount = _halere(_field(line, 49, 60))
    if code in ("1", "5"):          # debet, storno kreditu → z účtu odešlo
        amount = -amount
    ks_field = _field(line, 72, 81).strip().zfill(10)
    bank_code, ks = ks_field[2:6], ks_field[6:10]
    currency_code = _field(line, 119, 122).strip().lstrip("0")
    return StatementLine(
        transaction_id=strip_zeros(_field(line, 36, 48)),
        booking_date=_date(_field(line, 123, 128)),
        value_date=_date(_field(line, 92, 97)),
        amount=amount,
        currency=CURRENCY_CODES.get(currency_code, currency_code or "CZK"),
        counter_account=_account16(_field(line, 20, 35), bank_code),
        counter_name=_field(line, 98, 117).strip(),
        vs=strip_zeros(_field(line, 62, 71)),
        ks=strip_zeros(ks),
        ss=strip_zeros(_field(line, 82, 91)),
        reversal=code in ("4", "5"),
    )
