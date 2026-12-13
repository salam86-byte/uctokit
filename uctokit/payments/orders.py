"""Platební příkaz pro bankovní soubory (frameworkově neutrální).

Společný vstup zápisu dávek do souboru – :mod:`uctokit.payments.abo` (ABO/KPC)
a :mod:`uctokit.payments.pain001` (ISO 20022 XML). Fio XML import má vlastní
:class:`uctokit.payments.fio_import.DomesticOrder` a zůstává beze změny.

Účet příjemce se zadává tak, jak ho člověk zná: ``1111111111/0800``,
``19-1111111111/0800`` nebo český IBAN. Převod mezi tvary dělá
:func:`split_account`; nic se nedopočítává ani nehádá – špatný účet je chyba,
ne tichá oprava.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation

from uctokit.invoices.validators import valid_cz_account, valid_iban
from uctokit.payments.fio_import import domestic_to_iban, iban_to_domestic

MAX_MESSAGE = 140  # zpráva pro příjemce: 4 × 35 znaků v ABO, Max140Text v XML


@dataclass
class PaymentOrder:
    """Jeden tuzemský příkaz k úhradě."""

    account_to: str            # „[předčíslí-]číslo/kód banky“ nebo CZ IBAN
    amount: Decimal
    due_date: date             # požadované datum splatnosti
    vs: str = ""               # variabilní symbol (max. 10 číslic)
    ks: str = ""               # konstantní symbol (max. 4 číslice)
    ss: str = ""               # specifický symbol (max. 10 číslic)
    message: str = ""          # zpráva pro příjemce (max. 140 znaků)
    recipient_name: str = ""   # název příjemce (XML ho vyžaduje, ABO ho nemá)
    end_to_end_id: str = ""    # vlastní reference (XML); prázdné = „NOTPROVIDED“
    bic: str = ""              # BIC banky příjemce (XML, nepovinné)


@dataclass(frozen=True)
class Account:
    """Tuzemský účet rozložený na části."""

    prefix: str                # bez vodících nul, „“ když není
    number: str                # bez vodících nul
    bank_code: str             # 4 číslice

    @property
    def domestic(self) -> str:
        """``[předčíslí-]číslo`` bez kódu banky (tvar pro ABO)."""
        return f"{self.prefix}-{self.number}" if self.prefix else self.number

    @property
    def iban(self) -> str:
        return domestic_to_iban(self.domestic, self.bank_code)

    def __str__(self) -> str:
        return f"{self.domestic}/{self.bank_code}"


def split_account(value: str) -> Account:
    """Rozloží tuzemský účet nebo český IBAN. ``ValueError`` s českým důvodem.

    Kontroluje tvar i kontrolní číslice (mod 11 u čísla účtu, mod 97 u IBANu).
    """
    raw = re.sub(r"\s", "", str(value or "")).upper()
    if not raw:
        raise ValueError("Chybí číslo účtu.")
    if raw.startswith("CZ"):
        if not valid_iban(raw):
            raise ValueError(f"IBAN {raw} není platný – zkontrolujte ho.")
        domestic = iban_to_domestic(raw)
        if not domestic:
            raise ValueError(f"IBAN {raw} není český účet.")
        number, bank_code = domestic
        raw = f"{number}/{bank_code}"
    elif re.match(r"^[A-Z]{2}\d", raw):
        raise ValueError(f"Účet {raw} je zahraniční – do tuzemské dávky nepatří.")
    if not valid_cz_account(raw):
        raise ValueError(f"Číslo účtu {raw} není platné – zkontrolujte ho i kód banky.")
    body, _, bank_code = raw.partition("/")
    prefix, _, number = body.rpartition("-")
    return Account(prefix=prefix.lstrip("0"), number=number.lstrip("0"), bank_code=bank_code)


def to_halere(amount) -> int:
    """Částka v Kč → celé haléře. ``ValueError`` u záporné, nulové či zlomku haléře."""
    try:
        value = Decimal(str(amount))
    except (InvalidOperation, ValueError):
        raise ValueError(f"Částka {amount!r} není číslo.") from None
    if value <= 0:
        raise ValueError("Částka musí být větší než nula.")
    halere = value * 100
    if halere != halere.to_integral_value():
        raise ValueError(f"Částka {value} má víc než dvě desetinná místa.")
    return int(halere)


def order_problems(order: PaymentOrder) -> list[str]:
    """Co je na příkazu špatně (česky, pro člověka). Prázdný seznam = v pořádku."""
    problems = []
    try:
        split_account(order.account_to)
    except ValueError as exc:
        problems.append(str(exc))
    try:
        to_halere(order.amount)
    except ValueError as exc:
        problems.append(str(exc))
    if not isinstance(order.due_date, date):
        problems.append("Chybí datum splatnosti.")
    for label, value, length in (("Variabilní", order.vs, 10), ("Konstantní", order.ks, 4),
                                 ("Specifický", order.ss, 10)):
        if value and not re.fullmatch(rf"\d{{1,{length}}}", str(value)):
            problems.append(f"{label} symbol smí mít jen číslice, nejvýš {length}.")
    if len(order.message or "") > MAX_MESSAGE:
        problems.append(f"Zpráva pro příjemce je delší než {MAX_MESSAGE} znaků.")
    return problems


def check_orders(orders: list[PaymentOrder]) -> None:
    """Prázdná dávka nebo vadný příkaz → ``ValueError`` se všemi důvody."""
    if not orders:
        raise ValueError("Dávka je prázdná.")
    errors = [f"Platba {index}: {problem}"
              for index, order in enumerate(orders, start=1)
              for problem in order_problems(order)]
    if errors:
        raise ValueError("\n".join(errors))


def group_by_due_date(orders: list[PaymentOrder]) -> list[tuple[date, list[PaymentOrder]]]:
    """Příkazy podle data splatnosti, v pořadí dat; uvnitř skupiny původní pořadí."""
    groups: dict[date, list[PaymentOrder]] = {}
    for order in orders:
        groups.setdefault(order.due_date, []).append(order)
    return sorted(groups.items())
