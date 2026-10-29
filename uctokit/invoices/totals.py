"""Kontrola součtu: základ + DPH = celkem (v0.13.0).

Rekapitulace DPH je na dokladu jediné místo, kde se částka dá OVĚŘIT, ne
jen přečíst: základ × sazba = daň a základ + daň = celkem. Když vytěžená
částka do rekapitulace nezapadá, je skoro jistě špatně — typicky vzala
záhlaví sloupce („Celkem" nad položkami → „3,00"), řádek položky, nebo OCR
přečetlo jednu číslici vedle.

Pracuje jen nad textem dokladu, bez znalosti layoutu: ze všech částek
v textu hledá dvojice (základ, daň) pro běžné sazby, kde základ + daň
v textu také stojí (řádek rekapitulace), a u dvou sazeb jejich součet.
"""

from __future__ import annotations

import re
from decimal import Decimal, ROUND_HALF_UP

# Sazby DPH, které se na tuzemských dokladech vyskytují (i historické 15/10).
VAT_RATES = (Decimal(21), Decimal(12), Decimal(15), Decimal(10))

_AMOUNT = re.compile(r"(?<![\d.,])-?(?:\d{1,3}(?:[   .]\d{3})+|\d+)[.,]\d{2}(?![\d])")
_CENT = Decimal("0.01")


def amounts_in_text(text: str) -> set[Decimal]:
    """Všechny částky s haléři („1 234,50", „1.234,50", „1234.50")."""
    out = set()
    for token in _AMOUNT.findall(text or ""):
        token = re.sub(r"[   ]", "", token)
        if token.count(".") + token.count(",") > 1:
            head, tail = token[:-3], token[-3:]
            token = re.sub(r"[.,]", "", head) + tail
        token = token.replace(",", ".")
        try:
            value = abs(Decimal(token))
        except Exception:
            continue
        if value > 0:
            out.add(value.quantize(_CENT))
    return out


def _vat(base: Decimal, rate: Decimal) -> Decimal:
    return (base * rate / 100).quantize(_CENT, rounding=ROUND_HALF_UP)


def consistent_totals(text: str) -> set[Decimal]:
    """Částky s DPH, které na dokladu sedí s rekapitulací (základ + daň).

    Bere se jen součet, který v textu opravdu STOJÍ — jinak by kdejaká
    dvojice čísel „vytvořila" celkovou částku, která na dokladu není.
    """
    amounts = amounts_in_text(text)
    if len(amounts) < 3:
        return set()
    pairs = []  # (sazba, základ, daň)
    for base in amounts:
        for rate in VAT_RATES:
            vat = _vat(base, rate)
            if vat <= 0:
                continue
            # Daň se zaokrouhluje různě (na haléře, dolů, po položkách) —
            # tolerance haléře.
            for candidate in (vat, vat - _CENT, vat + _CENT):
                if candidate in amounts:
                    pairs.append((rate, base, candidate))
                    break
    out = set()
    for _rate, base, vat in pairs:
        if base + vat in amounts:
            out.add(base + vat)
    # Dvě sazby: součet obou řádků rekapitulace.
    for i, (r1, b1, v1) in enumerate(pairs):
        for r2, b2, v2 in pairs[i + 1:]:
            if r1 == r2:
                continue
            total = b1 + v1 + b2 + v2
            if total in amounts:
                out.add(total)
    return out


def _rounded_match(total: Decimal, candidate: Decimal) -> bool:
    """Celkem zaokrouhlené na koruny (hotovost, „Zaokrouhlení")."""
    return total == total.to_integral_value() and abs(total - candidate) < 1


def check_total(text: str, total) -> tuple[str, Decimal | None]:
    """Sedí částka na rekapitulaci DPH?

    Vrací ``("ok", částka)``, ``("rozpor", částka_podle_rekapitulace)``
    nebo ``("nevim", None)`` (rekapitulace v textu není — neplátce DPH,
    doklad bez rozpisu, nečitelný text).
    """
    if total is None or not text:
        return "nevim", None
    try:
        total = abs(Decimal(total)).quantize(_CENT)
    except Exception:
        return "nevim", None
    candidates = consistent_totals(text)
    if not candidates:
        return "nevim", None
    # Celkem dokladu je NEJVYŠŠÍ součet, který na rekapitulaci sedí — menší
    # bývá jeden řádek sazby (u dvou sazeb) nebo řádek položky.
    top = max(candidates)
    if total == top or _rounded_match(total, top):
        return "ok", top
    # Rozpor jen když je rekapitulace „větší" než vytěžená částka (vzala se
    # položka, řádek jedné sazby, záhlaví, číslo vedle), nebo částka v textu
    # vůbec není. Menší součty bývají řádky položek s DPH u dokladu bez
    # rekapitulace — tam mlčet, ne poplašit.
    if top > total or total not in amounts_in_text(text):
        return "rozpor", top
    return "nevim", None
