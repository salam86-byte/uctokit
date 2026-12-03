"""Je doklad vystavený na nás? (v0.19.0)

Faktura na jinou firmu (soukromá osoba, sesterská firma, omylem přeposlaná
pošta) do našich nákladů nepatří a účetní ji nezaúčtuje. Faktura bez
odběratele nad limit zjednodušeného dokladu zase nestačí – plný daňový
doklad musí nést, komu je vystavený.

Dva zdroje, jako u druhu dokladu: **text** (naše IČO, DIČ nebo název; IČO
s popiskem odběratele) a **AI**, která odběratele vrací při čtení
(``buyer_name``, ``buyer_ico``). Rozhodnutí, co s tím, je na aplikaci –
tady se jen říká, co na dokladu stojí.
"""

from __future__ import annotations

import re

from . import validators as V
from .guards import OwnIdentity, names_match, norm_name

OURS = "ours"          # na dokladu jsme my
OTHER = "other"        # na dokladu je jiný odběratel
MISSING = "missing"    # odběratel na dokladu není (nebo se nenašel)

_MIN_NAME = 4          # kratší jádro názvu by se v textu „našlo“ náhodou


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def ours_in_text(text: str, own: OwnIdentity) -> str:
    """Čím se v textu prozradilo, že doklad je na nás – nebo prázdno."""
    text = text or ""
    for match in re.finditer(r"(?<!\d)(\d[\d ]{6,10}\d)(?!\d)", text):
        digits = _digits(match.group(1))
        if len(digits) == 8 and own.is_own_ico(digits):
            return f"IČO {digits}"
    for name in own.names:
        core = norm_name(name)
        if len(core) < _MIN_NAME:
            continue
        if any(core in norm_name(line) for line in text.splitlines()):
            return f"název {name}"
    return ""


def find_buyer(text: str, own: OwnIdentity | None, *, ai=(), supplier_ico: str = "",
               supplier_name: str = "") -> dict:
    """``{"status", "name", "ico", "reason"}``; prázdný slovník = nevíme, kdo jsme my.

    ``ai``: dvojice ``(název, IČO)`` odběratele z jednotlivých čtení modelu.
    """
    from .heuristics import customer_icos

    if not own:
        return {}
    supplier = V.normalize_ico(_digits(supplier_ico)) if _digits(supplier_ico) else ""
    found = ours_in_text(text, own)
    if found:
        return {"status": OURS, "name": "", "ico": "", "reason": f"na dokladu je {found}"}
    other_ico, other_name = "", ""
    for name, ico in ai:
        ico = V.normalize_ico(_digits(ico)) if _digits(ico) else ""
        name = " ".join(str(name or "").split())[:120]
        if (ico and own.is_own_ico(ico)) or (name and own.is_own_name(name)):
            return {"status": OURS, "name": "", "ico": "", "reason": "AI čte jako odběratele vás"}
        if ico and ico != supplier and V.valid_ico(ico):
            other_ico, other_name = other_ico or ico, other_name or name
        elif name and not (supplier_name and names_match(name, supplier_name)):
            other_name = other_name or name
    if not other_ico:
        for ico in sorted(customer_icos(text)):
            if ico and ico != supplier and not own.is_own_ico(ico) and V.valid_ico(ico):
                other_ico = ico
                break
    if other_ico or other_name:
        who = ", ".join(x for x in (other_name, f"IČO {other_ico}" if other_ico else "") if x)
        return {"status": OTHER, "name": other_name, "ico": other_ico,
                "reason": f"odběratel na dokladu je {who}"}
    if not (text or "").strip() and not ai:
        return {}
    return {"status": MISSING, "name": "", "ico": "", "reason": "odběratel na dokladu není"}
