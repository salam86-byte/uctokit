"""Dávka příkazů k úhradě v XML ISO 20022 ``pain.001.001.03`` – zápis souboru.

Formát přijímají banky k importu dávek (u tuzemských plateb v Kč i u SEPA). Prvky
a pravidla podle veřejné dokumentace bank (např. KB „Klientský formát XML SEPA
plateb“, Implementation Guidelines EPC):

- jmenný prostor ``urn:iso:std:iso:20022:tech:xsd:pain.001.001.03`` je povinný,
- texty jen ze znakové sady SWIFT (bez diakritiky): písmena, číslice
  a ``/ - ? : ( ) . , ' +`` a mezera,
- identifikátory nesmí začínat ani končit lomítkem ani obsahovat ``//``,
- tuzemský variabilní, specifický a konstantní symbol jdou na začátek zprávy
  pro příjemce ve tvaru ``/VS/123/SS/456/KS/0308``,
- chybějící reference = ``NOTPROVIDED``.

Jeden ``PmtInf`` = jedno datum splatnosti. Soubor jen skládá – nic neposílá.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal
from xml.sax.saxutils import escape

from uctokit.payments.orders import PaymentOrder, check_orders, group_by_due_date, split_account, to_halere

NAMESPACE = "urn:iso:std:iso:20022:tech:xsd:pain.001.001.03"
NOT_PROVIDED = "NOTPROVIDED"
_SWIFT_DISALLOWED = re.compile(r"[^A-Za-z0-9/\-?:().,'+ ]")


def swift_text(value: str, length: int) -> str:
    """Text do znakové sady SWIFT: bez diakritiky, nepovolené znaky → mezera."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = _SWIFT_DISALLOWED.sub(" ", text)
    return re.sub(r"\s+", " ", text).strip()[:length].strip()


def swift_id(value: str, length: int = 35) -> str:
    """Identifikátor: SWIFT znaky, bez mezer, bez lomítka na kraji a bez ``//``."""
    text = swift_text(value, 200).replace(" ", "")
    text = re.sub(r"/{2,}", "/", text).strip("/")
    return text[:length].rstrip("/") or NOT_PROVIDED


def remittance(order: PaymentOrder) -> str:
    """Zpráva pro příjemce se symboly na začátku (``/VS/…/SS/…/KS/…``)."""
    symbols = "".join(f"/{label}/{value}" for label, value in
                      (("VS", order.vs), ("SS", order.ss), ("KS", order.ks)) if value)
    message = swift_text(order.message, 140)
    if symbols and message:
        return f"{symbols} {message}"[:140].rstrip()
    return symbols or message


def _amount(halere: int) -> str:
    return f"{Decimal(halere) / 100:.2f}"


def _agent(bic: str) -> str:
    bic = re.sub(r"\s", "", bic or "").upper()
    if bic:
        if not re.fullmatch(r"[A-Z0-9]{8}([A-Z0-9]{3})?", bic):
            raise ValueError(f"BIC {bic} není platný (8 nebo 11 znaků).")
        return f"<FinInstnId><BIC>{bic}</BIC></FinInstnId>"
    return f"<FinInstnId><Othr><Id>{NOT_PROVIDED}</Id></Othr></FinInstnId>"


def build_pain001(orders: list[PaymentOrder], *, payer_account: str, payer_name: str,
                  message_id: str, created: datetime, payer_bic: str = "",
                  currency: str = "CZK", batch_booking: bool = True) -> str:
    """Sestaví XML dávky (UTF-8). Vadný příkaz → ``ValueError`` se všemi důvody.

    ``message_id`` musí být v rámci banky jedinečné (max. 35 znaků) – použijte
    třeba číslo dávky s datem. ``payer_account`` je účet, ze kterého se platí.
    ``batch_booking=False`` žádá banku, ať každou platbu zaúčtuje zvlášť – jen tak jdou
    pohyby na výpisu spárovat s jednotlivými příkazy.
    """
    check_orders(orders)
    payer = split_account(payer_account)
    payer_iban = payer.iban
    if not re.fullmatch(r"[A-Z]{3}", currency or ""):
        raise ValueError("Měna musí být třípísmenný kód (CZK, EUR).")
    name = swift_text(payer_name, 70)
    if not name:
        raise ValueError("Chybí název plátce.")
    for order in orders:
        if not swift_text(order.recipient_name, 70):
            raise ValueError(f"Platba na účet {order.account_to}: chybí název příjemce.")

    msg_id = swift_id(message_id)
    if msg_id == NOT_PROVIDED:
        raise ValueError("Chybí identifikace dávky.")
    all_halere = [to_halere(order.amount) for order in orders]
    parts = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        f'<Document xmlns="{NAMESPACE}" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">',
        "<CstmrCdtTrfInitn>",
        "<GrpHdr>",
        f"<MsgId>{escape(msg_id)}</MsgId>",
        f"<CreDtTm>{created.replace(microsecond=0).isoformat()}</CreDtTm>",
        f"<NbOfTxs>{len(orders)}</NbOfTxs>",
        f"<CtrlSum>{_amount(sum(all_halere))}</CtrlSum>",
        f"<InitgPty><Nm>{escape(name)}</Nm></InitgPty>",
        "</GrpHdr>",
    ]
    for index, (due, group) in enumerate(group_by_due_date(orders), start=1):
        halere = [to_halere(order.amount) for order in group]
        parts += [
            "<PmtInf>",
            f"<PmtInfId>{escape(swift_id(f'{msg_id}-{index}'))}</PmtInfId>",
            "<PmtMtd>TRF</PmtMtd>",
            f"<BtchBookg>{'true' if batch_booking else 'false'}</BtchBookg>",
            f"<NbOfTxs>{len(group)}</NbOfTxs>",
            f"<CtrlSum>{_amount(sum(halere))}</CtrlSum>",
            f"<ReqdExctnDt>{_iso_date(due)}</ReqdExctnDt>",
            f"<Dbtr><Nm>{escape(name)}</Nm></Dbtr>",
            f"<DbtrAcct><Id><IBAN>{payer_iban}</IBAN></Id></DbtrAcct>",
            f"<DbtrAgt>{_agent(payer_bic)}</DbtrAgt>",
        ]
        for order, amount in zip(group, halere):
            parts.append(_transaction(order, amount, currency))
        parts.append("</PmtInf>")
    parts += ["</CstmrCdtTrfInitn>", "</Document>"]
    return "\n".join(parts) + "\n"


def _iso_date(value: date) -> str:
    return value.isoformat()


def _transaction(order: PaymentOrder, halere: int, currency: str) -> str:
    account = split_account(order.account_to)
    end_to_end = swift_id(order.end_to_end_id) if order.end_to_end_id else NOT_PROVIDED
    info = remittance(order)
    agent = f"<CdtrAgt>{_agent(order.bic)}</CdtrAgt>" if order.bic else ""
    rmt = f"<RmtInf><Ustrd>{escape(info)}</Ustrd></RmtInf>" if info else ""
    return (
        "<CdtTrfTxInf>"
        f"<PmtId><EndToEndId>{escape(end_to_end)}</EndToEndId></PmtId>"
        f'<Amt><InstdAmt Ccy="{currency}">{_amount(halere)}</InstdAmt></Amt>'
        f"{agent}"
        f"<Cdtr><Nm>{escape(swift_text(order.recipient_name, 70))}</Nm></Cdtr>"
        f"<CdtrAcct><Id><IBAN>{account.iban}</IBAN></Id></CdtrAcct>"
        f"{rmt}"
        "</CdtTrfTxInf>"
    )
