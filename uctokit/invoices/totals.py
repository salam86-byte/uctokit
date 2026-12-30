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
from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

# Sazby DPH, které se na tuzemských dokladech vyskytují (i historické 15/10).
VAT_RATES = (Decimal(21), Decimal(12), Decimal(15), Decimal(10))

# Sazby v jiných zemích EU (v0.17.0). Berou se jen ty, které na dokladu opravdu
# stojí, a jen u dokladu, který není tuzemský – na českém je „5 %“ sleva.
EU_VAT_RATES = frozenset(Decimal(r) for r in (
    "27", "25.5", "25", "24", "23", "22", "21", "20", "19", "18", "17", "16", "15", "14", "13.5", "13",
    "12", "11", "10", "9.5", "9", "8", "7", "6", "5.5", "5", "4.8", "4", "3", "2.1"))
_PERCENT = re.compile(r"(?<![\d.,])(\d{1,2}(?:[.,]\d)?)\s*%")

# Tisíce dělí mezera, tečka, nebo (před desetinnou tečkou) čárka: „12,345.67“.
_AMOUNT = re.compile(
    r"(?<![\d.,])-?(?:\d{1,3}(?:,\d{3})+\.\d{2}|(?:\d{1,3}(?:[ \u00a0\u202f.]\d{3})+|\d+)[.,]\d{2})(?!\d)")
_CENT = Decimal("0.01")


def amounts_in_text(text: str) -> set[Decimal]:
    """Všechny částky s haléři („1 234,50", „1.234,50", „1,234.50", „1234.50")."""
    return set(_amounts(text)) - {Decimal("0.00")}


def _amounts(text: str) -> list[Decimal]:
    """Částky s haléři v pořadí, jak stojí, bez znaménka a včetně nul."""
    out = []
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
        out.append(value.quantize(_CENT))
    return out


def _stands_in(total: Decimal, text: str, amounts: set) -> bool:
    """Stojí částka v textu? Celé koruny i bez haléřů („K úhradě 20 121 Kč“)."""
    if total in amounts:
        return True
    if total != total.to_integral_value():
        return False
    grouped = f"{int(total):,}".replace(",", r"[ \u00a0\u202f.,]?")
    return re.search(rf"(?<![\d.,]){grouped}(?![\d]|[.,]\d)", text or "") is not None


# Řádek bez daně (0 %, přenesená daňová povinnost, osvobozeno): základ, nulová
# daň a tentýž základ jako „celkem“, nebo aspoň sazba „0 %“ před částkou.
_ZERO_RATE = re.compile(r"(?<![\d.,])0(?:[.,]0+)?\s*%")
# Víc řádků bez daně než tolik se nezkouší. Stačí ty nejvyšší: řádek rekapitulace
# je součet položek, takže je aspoň tak vysoký jako kterákoli z nich.
_MAX_ZERO_BASES = 5


def _zero_rate_bases(text: str) -> list[Decimal]:
    """Základy, ze kterých se na dokladu daň nepočítá, od nejvyššího."""
    found = set()
    for line in (text or "").split("\n"):
        values = _amounts(line)
        for i, value in enumerate(values):
            if value and values[i + 1:i + 3] == [Decimal("0.00"), value]:
                found.add(value)
        rate = _ZERO_RATE.search(line)
        if rate:
            found.update(v for v in _amounts(line[rate.end():])[:1] if v)
    return sorted(found, reverse=True)[:_MAX_ZERO_BASES]


def _vat(base: Decimal, rate: Decimal) -> Decimal:
    return (base * rate / 100).quantize(_CENT, rounding=ROUND_HALF_UP)


def vat_rates(text: str) -> tuple:
    """Sazby, které na dokladu přicházejí v úvahu."""
    from .foreign import is_foreign_text

    if not is_foreign_text(text):
        return VAT_RATES
    printed = {Decimal(p.replace(",", ".")) for p in _PERCENT.findall(text or "")}
    return tuple(sorted(printed & EU_VAT_RATES, reverse=True)) or VAT_RATES


def _breakdowns(text: str) -> dict[Decimal, list[tuple]]:
    """{celkem: [(sazba, základ, daň), …]} pro součty, které v textu stojí."""
    amounts = amounts_in_text(text)
    if len(amounts) < 3:
        return {}
    pairs = []  # (sazba, základ, daň)
    rates = vat_rates(text)
    for base in amounts:
        for rate in rates:
            vat = _vat(base, rate)
            if vat <= 0:
                continue
            # Daň se zaokrouhluje různě (na haléře, dolů, po položkách) —
            # tolerance haléře.
            for candidate in (vat, vat - _CENT, vat + _CENT):
                if candidate in amounts:
                    pairs.append((rate, base, candidate))
                    break
    out: dict[Decimal, list[tuple]] = {}
    for pair in pairs:
        total = pair[1] + pair[2]
        if total in amounts:
            out.setdefault(total, [pair])
    # K tomu nejvýš jeden řádek bez daně: teprve s ním dá součet celkovou částku
    # dokladu. Sám o sobě se nebere, nemá se čím ověřit.
    zero = _zero_rate_bases(text) if pairs else []

    def with_zero_rate(rows):
        for base in zero:
            total = sum(b + v for _, b, v in rows) + base
            if total in amounts:
                out.setdefault(total, sorted(rows, reverse=True) + [(Decimal(0), base, Decimal("0.00"))])

    for i, (r1, b1, v1) in enumerate(pairs):
        with_zero_rate([(r1, b1, v1)])
        for r2, b2, v2 in pairs[i + 1:]:
            if r1 == r2:
                continue
            rows = [(r1, b1, v1), (r2, b2, v2)]
            total = b1 + v1 + b2 + v2      # dvě sazby: součet obou řádků rekapitulace
            if total in amounts:
                out.setdefault(total, sorted(rows, reverse=True))
            with_zero_rate(rows)
    return out


def consistent_totals(text: str) -> set[Decimal]:
    """Částky s DPH, které na dokladu sedí s rekapitulací (základ + daň).

    Bere se jen součet, který v textu opravdu STOJÍ — jinak by kdejaká
    dvojice čísel „vytvořila" celkovou částku, která na dokladu není.
    """
    return set(_breakdowns(text))


def breakdown_from_text(text: str) -> list:
    """Rozpis DPH z textu dokladu (v0.14.0): řádky rekapitulace, které na
    sebe sedí a dávají nejvyšší součet. Prázdné, když rekapitulace není."""
    from .types import VatLine

    found = _breakdowns(text)
    if not found:
        return []
    return [VatLine(rate, base, vat, "text") for rate, base, vat in found[max(found)]]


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
    if top > total or not _stands_in(total, text, amounts_in_text(text)):
        return "rozpor", top
    return "nevim", None


# --- Kontrola rozpisu DPH (v0.14.0) ----------------------------------------------

# Tolerance podle běžné praxe:
# - DPH jedné sazby proti základ × sazba: do 1 Kč. Daň se počítá z položek
#   a zaokrouhluje po položkách, takže se od základ × sazba legitimně liší
#   o haléře až desítky haléřů.
# - Součet základ + DPH proti částce: celá koruna = doklad zaokrouhlený na
#   koruny (hotovost, „Zaokrouhlení") → do 1 Kč; jinak do 5 haléřů (drift
#   systémů, které celkem sčítají z řádků s DPH).
# - Součet řádků bez DPH proti základu: do 1 Kč.
VAT_TOLERANCE = Decimal("1.00")
SUM_TOLERANCE = Decimal("0.05")
ROUNDED_SUM_TOLERANCE = Decimal("0.99")
LINES_TOLERANCE = Decimal("1.00")


@dataclass(frozen=True)
class VatIssue:
    kind: str            # "dph" | "soucet" | "radky"
    difference: Decimal  # o kolik (kladné číslo)
    message: str


def czk(value) -> str:
    """1234.5 → „1 234,50" (bez měny)."""
    value = Decimal(value).quantize(_CENT)
    sign = "-" if value < 0 else ""
    whole, cents = f"{abs(value):.2f}".split(".")
    groups = []
    while whole:
        groups.insert(0, whole[-3:])
        whole = whole[:-3]
    return f"{sign}{' '.join(groups)},{cents}"


def _rate_label(rate) -> str:
    return f"{Decimal(rate).normalize():f} %".replace(".", ",")


def check_vat(breakdown, total=None, *, lines_total=None, deposit: bool = False,
              currency: str = "CZK") -> list:
    """Sedí rozpis DPH sám se sebou, s částkou a s řádky? Vrací :class:`VatIssue`.

    Varování, ne zákaz: záloha (``deposit``) a zaokrouhlení legitimně
    nesedí, proto se součet s částkou u dokladu s odečtenou zálohou
    nekontroluje a zaokrouhlení má toleranci.
    """
    unit = "Kč" if (currency or "CZK") == "CZK" else currency
    issues = []
    lines = [l for l in breakdown or () if l is not None]
    if not lines:
        return issues
    for line in lines:
        if line.rate is None:
            continue
        expected = _vat(line.base, Decimal(line.rate))
        diff = abs(expected - line.vat)
        if diff > VAT_TOLERANCE:
            issues.append(VatIssue("dph", diff, (
                f"DPH nesedí o {czk(diff)} {unit}: sazba {_rate_label(line.rate)}, základ "
                f"{czk(line.base)} → DPH má být {czk(expected)}, na dokladu {czk(line.vat)}.")))
    base_sum = sum((l.base for l in lines), Decimal("0"))
    gross = base_sum + sum((l.vat for l in lines), Decimal("0"))
    if total is not None and not deposit:
        total = Decimal(total).quantize(_CENT)
        diff = abs(abs(total) - gross)
        rounded = total == total.to_integral_value()
        if diff > (ROUNDED_SUM_TOLERANCE if rounded else SUM_TOLERANCE):
            issues.append(VatIssue("soucet", diff, (
                f"DPH nesedí o {czk(diff)} {unit}: základ + DPH = {czk(gross)}, "
                f"celková částka dokladu {czk(total)}.")))
    if lines_total is not None:
        diff = abs(Decimal(lines_total) - base_sum)
        if diff > LINES_TOLERANCE:
            issues.append(VatIssue("radky", diff, (
                f"Součet řádků bez DPH ({czk(lines_total)}) nesedí se základem daně "
                f"({czk(base_sum)}) – rozdíl {czk(diff)} {unit}.")))
    return issues
