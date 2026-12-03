"""Přenesená daňová povinnost ve stavebnictví (§ 92e zákona o DPH) – co říká text (v0.19.0).

Stavební a montážní práce (CZ-CPA 41–43) mezi dvěma plátci DPH se fakturují bez
daně; daň přizná a odvede odběratel. Faktura subdodavatele s 21 % DPH je pak
chyba, za kterou zaplatí odběratel – daň, kterou má odvést sám, zaplatí ještě
dodavateli.

Tady se jen čte text: ``stated`` = doklad sám uvádí režim přenesení,
``construction`` = čím se prozradilo, že jde o stavební práce. Jestli jsou obě
strany plátci a kolik DPH na dokladu je, ví aplikace – ta rozhodne, co hlásit.
"""

from __future__ import annotations

import re

from .heuristics import strip_diacritics

_STATED = (
    "prenesena danova povinnost", "preneseni danove povinnosti", "prenesenim danove povinnosti",
    "dan odvede zakaznik", "dan odvede odberatel", "dan priznat a odvest je povinen",
    "rezim preneseni", "reverse charge",
)
_PARAGRAPH = re.compile(r"§\s*92\s*e\b|\b92e\b")
# Kód CZ-CPA 41–43 (stavby, inženýrské stavby, specializované stavební práce).
_CPA = re.compile(r"\b(?:cz[- ]?)?cpa[\s:.-]*(4[123])(?:[.\s]|\b)")
_WORKS = (
    "stavební práce", "stavebně montážní práce", "stavební a montážní práce", "montážní práce",
    "zednické práce", "obkladačské práce", "malířské práce", "elektroinstalační práce",
    "elektromontážní práce", "instalatérské práce", "topenářské práce", "tesařské práce",
    "klempířské práce", "pokrývačské práce", "izolační práce", "zemní práce", "výkopové práce",
    "demoliční práce", "bourací práce", "betonářské práce", "omítkářské práce", "podlahářské práce",
    "sádrokartonářské práce", "zateplení fasády", "soupis provedených prací",
)


def _flat(text: str) -> str:
    return " ".join(strip_diacritics(text or "").lower().split())


def detect(text: str) -> dict:
    """``{"stated": bool, "construction": str}`` – prázdný řetězec = nic stavebního."""
    flat = _flat(text)
    stated = any(marker in flat for marker in _STATED) or bool(_PARAGRAPH.search(flat))
    match = _CPA.search(flat)
    if match:
        construction = f"kód CZ-CPA {match.group(1)}"
    else:
        construction = next((words for words in _WORKS if _flat(words) in flat), "")
    return {"stated": stated, "construction": construction}
