"""Pohyby z bankovního výpisu – společný výstup čtení souborů.

Výstup :mod:`uctokit.payments.gpc` a :mod:`uctokit.payments.camt053`. Částka je
se znaménkem (+ připsáno, − odepsáno), symboly bez vodících nul, účet protistrany
v tuzemském tvaru ``[předčíslí-]číslo/kód`` nebo jako IBAN. Párování s doklady
dělá aplikace nad tímhle výstupem.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

# Číselné kódy měn ISO 4217, které se ve výpisech běžně objeví.
CURRENCY_CODES = {"203": "CZK", "978": "EUR", "840": "USD", "826": "GBP",
                  "985": "PLN", "348": "HUF", "756": "CHF"}


@dataclass
class StatementLine:
    """Jeden pohyb na účtu."""

    transaction_id: str        # identifikace pohybu v bance (prázdné, když ji soubor nemá)
    booking_date: date | None
    value_date: date | None
    amount: Decimal            # + připsáno na účet, − odepsáno
    currency: str
    counter_account: str = ""  # účet protistrany
    counter_name: str = ""
    vs: str = ""
    ks: str = ""
    ss: str = ""
    message: str = ""
    reversal: bool = False     # storno položka


@dataclass
class Statement:
    """Výpis jednoho účtu za období."""

    account: str               # účet, ke kterému výpis patří
    number: str = ""           # pořadové číslo výpisu
    date: date | None = None
    opening_balance: Decimal | None = None
    closing_balance: Decimal | None = None
    currency: str = ""
    lines: list[StatementLine] = field(default_factory=list)


_SYMBOL = re.compile(r"(?<![A-Z])(VS|SS|KS)\s*[:/=]?\s*(\d{1,10})(?!\d)", re.IGNORECASE)


def symbols_from_text(text: str) -> dict[str, str]:
    """Najde variabilní, specifický a konstantní symbol v textu zprávy či reference.

    Bere zápisy ``/VS/123/SS/456/KS/0308``, ``VS:123``, ``VS 123`` i ``VS123``.
    Vrací jen nalezené klíče ``vs``/``ss``/``ks``, hodnoty bez vodících nul.
    """
    found: dict[str, str] = {}
    for label, value in _SYMBOL.findall(str(text or "")):
        key = label.lower()
        if key not in found:
            found[key] = value.lstrip("0") or "0"
    return found


def strip_zeros(value: str) -> str:
    """Symbol bez vodících nul; samé nuly = prázdný (symbol nebyl zadán)."""
    digits = re.sub(r"\D", "", str(value or ""))
    return digits.lstrip("0")


def domestic_account(prefix: str, number: str, bank_code: str = "") -> str:
    """Složí ``[předčíslí-]číslo[/kód]`` z částí s vodícími nulami. Nulové číslo = „“."""
    prefix, number = strip_zeros(prefix), strip_zeros(number)
    if not number:
        return ""
    body = f"{prefix}-{number}" if prefix else number
    code = re.sub(r"\D", "", str(bank_code or ""))
    return f"{body}/{code}" if code and int(code) else body
