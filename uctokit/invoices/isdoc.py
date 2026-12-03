"""ISDOC (XML) – český standard elektronické faktury.

Strukturální parse: co je v ISDOC uvedené, bereme 1:1 s vysokou jistotou.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from decimal import Decimal

from . import validators as V
from .types import Field, ExtractedInvoice, SOURCE_ISDOC

# Jistota strukturálně přečtených polí. Ne 1.0 – i ISDOC může být vyplněný chybně.
ISDOC_CONFIDENCE = 0.98


def _localname(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _field(value, *, raw=None) -> Field:
    if value in (None, ""):
        return Field()
    return Field(value=value, confidence=ISDOC_CONFIDENCE, source=SOURCE_ISDOC, raw=raw)


@dataclass(frozen=True)
class IsdocAmounts:
    """Částky z ``LegalMonetaryTotal``. ``None`` = doklad je neuvádí.

    ``total`` je hodnota dokladu s DPH, ``payable`` to, co se má reálně poslat.
    Liší se ze **dvou různých důvodů** a splést si je stojí peníze:

    * odpočet zálohy (``deposit``) → ``payable`` je nižší, klidně nula;
    * zaokrouhlení (``rounding``) → ``payable`` je o pár haléřů vyšší.

    Kdo bere jen ``payable``, udělá z vyúčtovací faktury prázdný doklad; kdo
    jen ``total``, zaplatí zálohu podruhé; a kdo považuje každý rozdíl za
    zálohu, vyděsí účetní kvůli 34 haléřům zaokrouhlení.
    """

    total: Decimal | None = None
    payable: Decimal | None = None
    deposit: Decimal | None = None
    rounding: Decimal | None = None

    @property
    def has_deposit(self) -> bool:
        """Byla na dokladu odečtena záloha (ne jen zaokrouhleno)?"""
        return bool(self.deposit and self.deposit > 0)

    @property
    def to_pay(self) -> Decimal | None:
        """Částka k odeslání do banky – ``payable``, jinak hodnota dokladu."""
        return self.payable if self.payable is not None else self.total


def parse_amounts(content: bytes) -> IsdocAmounts:
    """Vytáhne z ISDOC částky včetně zálohy a zaokrouhlení."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return IsdocAmounts()

    for el in root.iter():
        if _localname(el.tag) != "LegalMonetaryTotal":
            continue
        values = {_localname(c.tag): (c.text or "").strip() for c in el}

        def amount(name):
            return V.normalize_amount(values.get(name))

        payable = amount("PayableAmount")
        if payable is None:
            # Starší verze ISDOC a část účetních systémů plní jen tohle.
            payable = amount("DifferenceTaxInclusiveAmount")
        deposit = amount("AlreadyClaimedTaxInclusiveAmount")
        if not deposit:
            deposit = amount("PaidDepositsAmount")
        return IsdocAmounts(
            total=amount("TaxInclusiveAmount"),
            payable=payable,
            deposit=deposit,
            rounding=amount("PayableRoundingAmount"),
        )
    return IsdocAmounts()


def parse_totals(content: bytes) -> tuple[Decimal | None, Decimal | None]:
    """Vrátí ``(celkem s DPH, zbývá uhradit)``. Zkratka nad :func:`parse_amounts`."""
    amounts = parse_amounts(content)
    return amounts.total, amounts.payable


def parse_isdoc(content: bytes) -> ExtractedInvoice | None:
    """Vrátí :class:`ExtractedInvoice`, nebo ``None`` když to není ISDOC."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    if _localname(root.tag) != "Invoice":
        return None

    def first(name, within=None):
        node = root if within is None else within
        for el in node.iter():
            if _localname(el.tag) == name and el.text and el.text.strip():
                return el.text.strip()
        return None

    def subtree(name):
        for el in root.iter():
            if _localname(el.tag) == name:
                return el
        return None

    # Číslo faktury = přímý potomek <ID> kořene (ne IČO dodavatele hlouběji).
    invoice_number = ""
    for child in root:
        if _localname(child.tag) == "ID" and child.text:
            invoice_number = child.text.strip()
            break

    supplier = subtree("AccountingSupplierParty")
    raw_ico = first("ID", supplier)
    # DIČ nese ISDOC v `PartyTaxScheme/CompanyID` uvnitř bloku dodavatele.
    # Hledá se JEN v jeho podstromu — v celém dokladu je i DIČ odběratele.
    raw_dic = first("CompanyID", supplier)
    raw_iban = first("IBAN")
    # Celková částka je `TaxInclusiveAmount`, ne `PayableAmount` – to je u
    # vyúčtovací faktury zbytek po odpočtu zálohy (klidně nula). Doklady bez
    # `LegalMonetaryTotal` (starší tvar `InvoiceSummary`) čteme jako dřív.
    raw_amount = first("PayableAmount")
    total, payable = parse_totals(content)
    amount = total if total is not None else payable
    if amount is None:
        amount = V.normalize_amount(raw_amount)

    # Číslo účtu z platebních údajů (Details: <ID> účet + <BankCode>).
    account = ""
    details = subtree("Details")
    if details is None:
        details = subtree("BankAccount")
    if details is not None:
        acc_id = first("ID", details)
        bank_code = first("BankCode", details)
        if acc_id and bank_code:
            account = f"{acc_id}/{bank_code}"
        elif acc_id:
            account = acc_id

    inv = ExtractedInvoice(
        supplier_name=_field(first("Name", supplier)),
        supplier_ico=_field(V.normalize_ico(raw_ico) if raw_ico else None, raw=raw_ico),
        supplier_dic=_field(V.normalize_dic(raw_dic) or None if raw_dic else None,
                            raw=raw_dic),
        supplier_iban=_field(V.normalize_iban(raw_iban) if raw_iban else None, raw=raw_iban),
        supplier_account=_field(V.normalize_account(account) if account else None, raw=account or None),
        total_amount=_field(amount, raw=raw_amount),
        currency=_field(first("CurrencyCode") or ("CZK" if amount is not None else None)),
        variable_symbol=_field(first("VariableSymbol")),
        invoice_number=_field(invoice_number or None),
        issue_date=_field(V.normalize_date(first("IssueDate")), raw=first("IssueDate")),
        # DUZP nese ISDOC jako `TaxPointDate` — strojově a přesně, takže se
        # u elektronické faktury nemusí dohadovat z textu.
        taxable_date=_field(V.normalize_date(first("TaxPointDate")),
                            raw=first("TaxPointDate")),
        due_date=_field(V.normalize_date(first("PaymentDueDate")), raw=first("PaymentDueDate")),
    )
    inv.vat_breakdown, inv.lines_total = vat_breakdown(root)
    # Platba v hotovosti: ISDOC PaymentMeansCode 10 (UN/CEFACT 4461 = „in cash").
    # Takový doklad nemá bankovní účet, VS ani splatnost – schválně, ne chybou.
    inv.payment_in_cash = (first("PaymentMeansCode") or "").strip() == "10"
    customer = subtree("AccountingCustomerParty")
    if customer is not None:
        inv.buyer = (first("Name", customer) or "", first("ID", customer) or "")
    # Druh dokladu (v0.19.0): přímý potomek kořene, ne typ přílohy hlouběji.
    from .kinds import ISDOC_TYPES

    for child in root:
        if _localname(child.tag) == "DocumentType" and child.text:
            inv.document_kind = ISDOC_TYPES.get(child.text.strip(), "")
            break
    return inv


def vat_breakdown(root) -> tuple[list, Decimal | None]:
    """Rozpis DPH (``TaxTotal/TaxSubTotal``) a součet řádků bez DPH (v0.14.0).

    Přesně tak, jak je v XML — nic se nedopočítává, ať kontrola porovnává
    to, co dodavatel opravdu poslal.
    """
    from .types import VatLine

    def child(el, name):
        return next((c for c in el if _localname(c.tag) == name), None)

    lines = []
    for el in root.iter():
        if _localname(el.tag) != "TaxSubTotal":
            continue
        base_el, vat_el = child(el, "TaxableAmount"), child(el, "TaxAmount")
        base = V.normalize_amount(base_el.text) if base_el is not None and base_el.text else None
        vat = V.normalize_amount(vat_el.text) if vat_el is not None and vat_el.text else None
        rate = None
        category = child(el, "TaxCategory")
        if category is not None:
            percent = child(category, "Percent")
            if percent is not None and (percent.text or "").strip():
                try:
                    rate = Decimal(percent.text.strip())
                except Exception:
                    rate = None
        if base is not None and vat is not None and (base or vat):
            lines.append(VatLine(rate, base, vat, SOURCE_ISDOC))
    line_amounts = []
    for el in root.iter():
        if _localname(el.tag) == "InvoiceLine":
            amount_el = child(el, "LineExtensionAmount")
            amount = V.normalize_amount(amount_el.text) if amount_el is not None and amount_el.text else None
            if amount is not None:
                line_amounts.append(amount)
    lines_total = sum(line_amounts, Decimal("0")) if line_amounts else None
    return lines, lines_total
