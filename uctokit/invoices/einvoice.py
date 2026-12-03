"""Strojová faktura vložená do PDF: ISDOC a Factur-X/ZUGFeRD (v0.13.0).

Účetní programy k PDF faktuře přikládají její XML podobu jako přílohu PDF
(ISDOC u tuzemských programů, Factur-X/ZUGFeRD = UN/CEFACT CII u evropských).
Údaje v ní jsou přesné — není co hádat ani ověřovat proti obrázku. Dřív se
příloha přehlížela a doklad šel přes text a AI jako každé jiné PDF.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from decimal import Decimal

from . import validators as V
from .isdoc import ISDOC_CONFIDENCE, parse_isdoc
from .types import ExtractedInvoice, Field, SOURCE_ISDOC

# Factur-X: hodnoty jsou strojové, jistota jako u ISDOCu.
CII_CONFIDENCE = ISDOC_CONFIDENCE
SOURCE_FACTURX = "facturx"


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _find(node, *path):
    """První potomek po cestě lokálních jmen (bez ohledu na jmenné prostory)."""
    current = [node]
    for name in path:
        nxt = []
        for n in current:
            nxt.extend(c for c in n if _local(c.tag) == name)
        if not nxt:
            return None
        current = nxt
    return current[0]


def _text(node, *path) -> str:
    el = _find(node, *path) if path else node
    return (el.text or "").strip() if el is not None and el.text else ""


def _cii_date(raw: str):
    raw = (raw or "").strip()
    if len(raw) == 8 and raw.isdigit():  # formát 102 = RRRRMMDD
        return V.normalize_date(f"{raw[:4]}-{raw[4:6]}-{raw[6:]}")
    return V.normalize_date(raw)


def _f(value, raw=None) -> Field:
    if value in (None, ""):
        return Field()
    return Field(value, CII_CONFIDENCE, SOURCE_FACTURX, raw if raw is not None else str(value))


def parse_cii(content: bytes) -> ExtractedInvoice | None:
    """Factur-X / ZUGFeRD (CrossIndustryInvoice) → :class:`ExtractedInvoice`."""
    try:
        root = ET.fromstring(content)
    except ET.ParseError:
        return None
    if _local(root.tag) != "CrossIndustryInvoice":
        return None
    trade = _find(root, "SupplyChainTradeTransaction")
    if trade is None:
        return None
    agreement = _find(trade, "ApplicableHeaderTradeAgreement")
    settlement = _find(trade, "ApplicableHeaderTradeSettlement")
    delivery = _find(trade, "ApplicableHeaderTradeDelivery")
    seller = _find(agreement, "SellerTradeParty") if agreement is not None else None

    inv = ExtractedInvoice()
    inv.invoice_number = _f(_text(root, "ExchangedDocument", "ID"))
    inv.issue_date = _f(_cii_date(_text(root, "ExchangedDocument", "IssueDateTime", "DateTimeString")))
    from .kinds import CII_TYPES

    inv.document_kind = CII_TYPES.get(_text(root, "ExchangedDocument", "TypeCode") or "", "")
    if seller is not None:
        inv.supplier_name = _f(_text(seller, "Name"))
        ico = _text(seller, "SpecifiedLegalOrganization", "ID")
        if ico and V.valid_ico(ico):
            inv.supplier_ico = _f(V.normalize_ico(ico), ico)
        for reg in seller:
            if _local(reg.tag) != "SpecifiedTaxRegistration":
                continue
            id_el = _find(reg, "ID")
            if id_el is not None and (id_el.get("schemeID") or "").upper() == "VA":
                dic = V.normalize_dic(id_el.text or "")
                if dic:
                    inv.supplier_dic = _f(dic, id_el.text)
                    if not inv.supplier_ico.is_present and dic.startswith("CZ") \
                            and V.valid_ico(dic[2:]):
                        inv.supplier_ico = _f(dic[2:], id_el.text)
    if delivery is not None:
        inv.taxable_date = _f(_cii_date(_text(
            delivery, "ActualDeliverySupplyChainEvent", "OccurrenceDateTime", "DateTimeString")))
    if settlement is not None:
        inv.currency = _f(_text(settlement, "InvoiceCurrencyCode").upper()[:3])
        vs = V.normalize_vs(_text(settlement, "PaymentReference"))
        if vs:
            inv.variable_symbol = _f(vs)
        means = _find(settlement, "SpecifiedTradeSettlementPaymentMeans")
        if means is not None:
            iban = V.normalize_iban(_text(means, "PayeePartyCreditorFinancialAccount", "IBANID"))
            if iban:
                inv.supplier_iban = _f(iban)
            if _text(means, "TypeCode") == "10":
                inv.payment_in_cash = True
        inv.due_date = _f(_cii_date(_text(
            settlement, "SpecifiedTradePaymentTerms", "DueDateDateTime", "DateTimeString")))
        from .types import VatLine

        for tax in settlement:
            if _local(tax.tag) != "ApplicableTradeTax":
                continue
            base = V.normalize_amount(_text(tax, "BasisAmount"))
            vat = V.normalize_amount(_text(tax, "CalculatedAmount"))
            rate_text = _text(tax, "RateApplicablePercent")
            try:
                rate = Decimal(rate_text) if rate_text else None
            except Exception:
                rate = None
            if base is not None and vat is not None:
                inv.vat_breakdown.append(VatLine(rate, base, vat, SOURCE_FACTURX))
        summation = _find(settlement, "SpecifiedTradeSettlementHeaderMonetarySummation")
        if summation is not None:
            grand = V.normalize_amount(_text(summation, "GrandTotalAmount"))
            due = V.normalize_amount(_text(summation, "DuePayableAmount"))
            total = grand if grand is not None else due
            inv.total_amount = _f(total)
            inv.lines_total = V.normalize_amount(_text(summation, "LineTotalAmount"))
            if grand is not None and due is not None and due != grand:
                inv.amount_due = due
    if not any(f.is_present for _, f in inv.items()):
        return None
    return inv


def from_pdf(content: bytes) -> tuple[ExtractedInvoice | None, str]:
    """Strojová faktura z přílohy PDF: ``(faktura, druh)``.

    ``druh`` je ``"isdoc"`` nebo ``"facturx"``; ``(None, "")`` když PDF
    žádnou nenese. Nikdy nevyhazuje.
    """
    from .pdf_text import embedded_files

    try:
        files = embedded_files(content)
    except Exception:
        return None, ""
    # ISDOC přednostně: tuzemský standard nese i VS a tuzemský účet.
    ordered = sorted(files, key=lambda f: 0 if f[0].lower().endswith(".isdoc") else 1)
    for name, data in ordered:
        lowered = name.lower()
        if lowered.endswith(".isdocx"):
            continue  # ZIP v PDF se v praxi nevyskytuje
        if not (lowered.endswith((".isdoc", ".xml")) or data.lstrip()[:1] == b"<"):
            continue
        inv = parse_isdoc(data)
        if inv is not None and any(f.is_present for _, f in inv.items()):
            return inv, SOURCE_ISDOC
        inv = parse_cii(data)
        if inv is not None:
            return inv, SOURCE_FACTURX
    return None, ""
