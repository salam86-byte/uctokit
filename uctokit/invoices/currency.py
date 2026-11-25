"""Měna dokladu z textu (v0.17.0).

Do v0.16.0 heuristika u každé částky napsala CZK. U zahraniční faktury bez AI
tak z eur vyšly koruny – a to je horší než prázdno: prázdné pole člověk doplní,
špatnou měnu zaplatí. Měna se proto bere jen z toho, co na dokladu stojí.
"""

from __future__ import annotations

import re

_MARKS = {
    "CZK": r"\bCZK\b|\bKč",
    "EUR": r"\bEUR\b|€",
    "PLN": r"\bPLN\b|\bzł\b",
    "USD": r"\bUSD\b|\$",
    "GBP": r"\bGBP\b|£",
    "HUF": r"\bHUF\b|\bFt\b",
    "CHF": r"\bCHF\b",
}
_MARKS = {code: re.compile(rx) for code, rx in _MARKS.items()}
_LABELED = re.compile(
    r"\b(?:měna|mena|waluta|währung|currency)\b(?:\s+(?:dokladu|faktury))?[ \t:]{1,4}"
    r"(CZK|Kč|EUR|€|PLN|USD|GBP|HUF|CHF)", re.IGNORECASE)


def currencies_in(text: str) -> dict[str, int]:
    """Kolikrát která měna v textu stojí (jen ty, které tam jsou)."""
    counts = {code: len(rx.findall(text or "")) for code, rx in _MARKS.items()}
    return {code: n for code, n in counts.items() if n}


def currency_from_text(text: str, amount_lines=(), *, domestic: bool = True) -> str:
    """Kód měny, nebo ``""``, když to doklad jednoznačně neříká.

    ``amount_lines``: řádky, na kterých stojí celková částka – měna vedle částky
    rozhoduje. ``domestic``: tuzemský doklad beze značky měny je v korunách
    (účtenka, OCR s nepřečteným „Kč“); u zahraničního se měna nehádá.
    """
    for line in amount_lines:
        found = currencies_in(line)
        if len(found) == 1:
            return next(iter(found))
    labeled = {_code(m.group(1)) for m in _LABELED.finditer(text or "")}
    if len(labeled) == 1:
        return labeled.pop()
    counts = currencies_in(text)
    if not counts:
        return "CZK" if domestic else ""
    if len(counts) == 1:
        return next(iter(counts))
    best, second = sorted(counts.items(), key=lambda item: -item[1])[:2]
    if domestic and counts.get("CZK", 0) >= best[1]:
        return "CZK"         # eurový účet v patičce z tuzemské faktury eura nedělá
    return best[0] if best[1] >= 2 * second[1] else ""


def _code(mark: str) -> str:
    return next((code for code, rx in _MARKS.items() if rx.search(mark)), mark.upper())
