"""Dávka tuzemských příkazů k úhradě ve formátu ABO (KPC) – zápis souboru.

ABO je textový formát, který k importu do internetového bankovnictví přijímá
většina tuzemských bank. Struktura podle veřejné dokumentace „Struktura formátu
ABO souboru pro platby v měně CZK v rámci ČR“ (Fio banka):

1. ``UHL1`` – uživatelské návěští: datum DDMMRR, název (20 znaků), číslo
   komitenta (10, kde ho banka nepřiděluje, nuly), interval čísel souborů 001–999;
   některé banky za ním chtějí ještě pevný a tajný kód (6 + 6 číslic),
2. ``1 1501 SSSPPB BBBB`` – hlavička účetního souboru (1501 = úhrady),
3. ``2 účet částka datum`` – hlavička skupiny (účet příkazce, součet, splatnost),
4. položky ``účet částka VS kódbankyKS SS AV:zpráva``,
5. ``3 +`` – konec skupiny, ``5 +`` – konec souboru.

Částky jsou v haléřích, řádky končí CR LF, znaková sada Windows-1250. Jedna
skupina = jedno datum splatnosti, účet příkazce je v hlavičce skupiny (v položkách
se pak neuvádí). Soubor jen skládá – nic neposílá; bez podpisu v bance neodejde
ani koruna.
"""

from __future__ import annotations

import re
from datetime import date

from uctokit.payments.orders import PaymentOrder, check_orders, group_by_due_date, split_account, to_halere

ENCODING = "cp1250"
CRLF = "\r\n"
PAYMENTS = "1501"  # druh dat: příkazy k úhradě


def _ddmmyy(value: date) -> str:
    return value.strftime("%d%m%y")


def _text(value: str, length: int | None = None) -> str:
    """Jeden řádek textu ve Windows-1250: bez konců řádků, co nejde, nahradí „?“."""
    text = re.sub(r"[\r\n\t]+", " ", str(value or "")).strip()
    text = text.encode(ENCODING, errors="replace").decode(ENCODING)
    return text[:length] if length else text


def build_abo(orders: list[PaymentOrder], *, payer_account: str, payer_name: str,
              created: date, file_number: int = 1, client_number: str = "",
              fixed_code: str = "", secret_code: str = "") -> str:
    """Sestaví ABO soubor s dávkou úhrad. Vrací text; zapisuje se jako :data:`ENCODING`.

    ``payer_account`` je účet, ze kterého se platí (tuzemský tvar nebo CZ IBAN) –
    jeho kód banky jde do hlavičky účetního souboru. ``fixed_code``
    a ``secret_code`` vyplňte jen tam, kde je banka přidělila. Vadný příkaz
    → ``ValueError`` se všemi důvody (nic se nezapíše napůl).
    """
    check_orders(orders)
    payer = split_account(payer_account)
    if not 1 <= int(file_number) <= 999:
        raise ValueError("Číslo souboru musí být 1–999.")
    for label, code in (("Pevný", fixed_code), ("Tajný", secret_code)):
        if code and not re.fullmatch(r"\d{6}", code):
            raise ValueError(f"{label} kód musí mít 6 číslic.")
    if bool(fixed_code) != bool(secret_code):
        raise ValueError("Pevný a tajný kód se vyplňují oba, nebo ani jeden.")
    client = re.sub(r"\D", "", client_number or "")
    if len(client) > 10:
        raise ValueError("Číslo komitenta má nejvýš 10 číslic.")

    lines = [
        f"UHL1{_ddmmyy(created)}{_text(payer_name, 20):<20}{client:0>10}001999"
        f"{fixed_code}{secret_code}",
        f"1 {PAYMENTS} {int(file_number):03d}000 {payer.bank_code}",
    ]
    for due, group in group_by_due_date(orders):
        total = sum(to_halere(order.amount) for order in group)
        lines.append(f"2 {payer.domestic} {total} {_ddmmyy(due)}")
        for order in group:
            lines.append(_item(order))
        lines.append("3 +")
    lines.append("5 +")
    return CRLF.join(lines) + CRLF


def _item(order: PaymentOrder) -> str:
    account = split_account(order.account_to)
    message = _text(order.message, 140)
    return " ".join((
        account.domestic,
        str(to_halere(order.amount)),
        order.vs or "0",
        f"{account.bank_code}{(order.ks or '0'):0>4}",
        order.ss or " ",
        f"AV:{message}" if message else " ",
    ))


def encode_abo(text: str) -> bytes:
    """Text z :func:`build_abo` na bajty souboru (Windows-1250)."""
    return text.encode(ENCODING, errors="replace")
