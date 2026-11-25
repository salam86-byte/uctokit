"""Zahraniční doklad bez AI a doplnění po AI (v0.17.0).

Čeští dodavatelé mají IČO, VS a popisky, které čte ``heuristics``. Polská,
německá, rakouská nebo slovenská faktura nic z toho nemá, takže bez modelu
končila na 14 % a i dokonale přečtená na 52 %, když na ní bylo NIP bez „PL“:
bez kódu země se DIČ zahodilo a dodavatel se nepoznal jako zahraniční.

Spouští se jen nad dokladem, na kterém není platné IČO tuzemského dodavatele,
takže české doklady se čtou přesně jako dřív. Hodnota se bere jen z místa
s popiskem; DIČ musí mít tvar své země (u PL, DE, SK a AT i kontrolní číslici).
"""

from __future__ import annotations

import re
import unicodedata
from datetime import date
from decimal import Decimal

from . import validators as V
from .currency import currency_from_text
from .types import ExtractedInvoice, Field, SOURCE_HEURISTIC

# --- DIČ podle země --------------------------------------------------------------

_FORMATS = {
    "AT": r"U\d{8}", "BE": r"[01]\d{9}", "BG": r"\d{9,10}", "CH": r"E\d{9}",
    "CY": r"\d{8}[A-Z]", "CZ": r"\d{8,10}", "DE": r"\d{9}", "DK": r"\d{8}",
    "EE": r"\d{9}", "EL": r"\d{9}", "ES": r"[0-9A-Z]\d{7}[0-9A-Z]", "FI": r"\d{8}",
    "FR": r"[0-9A-Z]{2}\d{9}", "GB": r"\d{9}(?:\d{3})?", "HR": r"\d{11}", "HU": r"\d{8}",
    "IE": r"\d[0-9A-Z]\d{5}[A-Z]{1,2}", "IT": r"\d{11}", "LT": r"(?:\d{12}|\d{9})",
    "LU": r"\d{8}", "LV": r"\d{11}", "MT": r"\d{8}", "NL": r"\d{9}B\d{2}",
    "PL": r"\d{10}", "PT": r"\d{9}", "RO": r"\d{2,10}", "SE": r"\d{12}",
    "SI": r"\d{8}", "SK": r"\d{10}", "XI": r"\d{9}(?:\d{3})?",
}


def _valid_nip(digits: str) -> bool:
    total = sum(int(c) * w for c, w in zip(digits, (6, 5, 7, 2, 3, 4, 5, 6, 7)))
    return total % 11 == int(digits[9])


def _valid_de(digits: str) -> bool:
    product = 10
    for c in digits[:8]:
        total = (int(c) + product) % 10 or 10
        product = (2 * total) % 11
    return (11 - product) % 10 == int(digits[8])


def _valid_at(number: str) -> bool:
    digits = [int(c) for c in number[1:]]
    total = sum(d if i % 2 == 0 else d * 2 // 10 + d * 2 % 10 for i, d in enumerate(digits[:7]))
    return (10 - (total + 4) % 10) % 10 == digits[7]


_CHECKS = {
    "PL": _valid_nip,
    "DE": _valid_de,
    "AT": _valid_at,
    "SK": lambda digits: int(digits) % 11 == 0,
}


def valid_vat_id(value) -> bool | None:
    """Může DIČ existovat? ``None`` = zemi neznáme, neumíme posoudit."""
    text = V.normalize_dic(value)
    country, number = text[:2], text[2:]
    if country not in _FORMATS:
        return None
    if not re.fullmatch(_FORMATS[country], number):
        return False
    check = _CHECKS.get(country)
    return check(number) if check else True


# Popisek musí stát hned před číslem. „VAT“ samotné je i sazba („VAT 23 %“) –
# proto číslo musí mít tvar DIČ některé země.
_NIP = re.compile(r"\bNIP\b", re.IGNORECASE)
_VAT_LABEL = re.compile(
    r"\bNIP\b|\bVAT\b|\bUID\b|\bUSt\b|\bMwSt\b|Umsatzsteuer|\bTVA\b|\bP\.?\s?IVA\b|\bBTW\b|"
    r"\bI[ČC]\s*DPH\b|\bDI[ČC]\b|\bNIF\b|\bTax\s+ID\b", re.IGNORECASE)
# Mezi popiskem a číslem smí být jen výplň („-IdNr.:“, „ EU (UE): “, „ no. “).
_FILL = re.compile(
    r"^(?:[\s:.#/()\-–]|Id(?:ent)?(?:ifikations)?|Nr|No|Number|nummer|Reg(?:istration)?|"
    r"EU|UE|DPH|Dostawcy|Sprzedawcy|ID|code)*", re.IGNORECASE)


def vat_ids_in(text: str) -> list[str]:
    """DIČ s popiskem v pořadí výskytu, na tvar „PL1111111111“, bez opakování."""
    out: list[str] = []
    for label in _VAT_LABEL.finditer(text or ""):
        line_end = text.find("\n", label.end())
        rest = text[label.end():line_end if line_end != -1 else len(text)][:60]
        rest = rest[_FILL.match(rest).end():]
        value = _read_vat_id(rest, polish=bool(_NIP.fullmatch(label.group(0))))
        if not value:
            # Výplň mohla spolknout začátek kódu země („… ID“, „EU …“) – zkus bez ní.
            value = _read_vat_id(text[label.end():label.end() + 60].lstrip(" :.#/()-–\t"),
                                 polish=bool(_NIP.fullmatch(label.group(0))))
        if value and value not in out:
            out.append(value)
    return out


def _read_vat_id(rest: str, *, polish: bool) -> str:
    chars = re.sub(r"[  .\-]", "", rest[:40].split("\n")[0]).upper()
    country, number = chars[:2], chars[2:]
    if country == "GR":
        country = "EL"
    if country in _FORMATS:
        m = re.match(_FORMATS[country], number)
        if m and not number[m.end():m.end() + 1].isdigit() \
                and valid_vat_id(country + m.group(0)) is not False:
            return country + m.group(0)
        return ""
    if polish:
        m = re.match(r"\d{10}(?!\d)", chars)
        if m and _valid_nip(m.group(0)):
            return "PL" + m.group(0)
    return ""


def _is_own(vat_id: str, own_icos) -> bool:
    return vat_id[:2] in ("CZ", "SK") and vat_id[2:] in own_icos


def supplier_vat_id(text: str, own_icos=()) -> str:
    """DIČ zahraničního dodavatele, nebo ``""``. Česká (naše) se nepočítají."""
    own = {V.normalize_ico(i) for i in own_icos if i}
    for vat_id in vat_ids_in(text):
        if vat_id[:2] != "CZ" and not _is_own(vat_id, own):
            return vat_id
    return ""


# --- Data ------------------------------------------------------------------------

_MONTHS = {}
for _number, _names in enumerate((
        "jan sty led", "feb lut uno", "mar mär maer marz bre", "apr kwi dub",
        "may mai maj kve", "jun cze cer", "jul lip cvc", "aug sie srp",
        "sep wrz zar", "oct okt paz rij", "nov lis", "dec dez gru pro"), start=1):
    for _name in _names.split():
        _MONTHS[_name] = _number
# „cer/cze“ je polsky i česky červen, „lis“ listopad, „lip“ polsky červenec,
# „maj“ polsky i slovensky květen – česky psané doklady jdou jinou cestou.
_MONTHS["júl"] = _MONTHS["jul"]

_DATE = (r"(?:\d{4}[-./]\d{1,2}[-./]\d{1,2}|\d{1,2}\s?[-./]\s?\d{1,2}\s?[-./]\s?\d{4}|"
         r"\d{1,2}\.?\s+[^\W\d_]{3,12}\.?,?\s+\d{4}|[^\W\d_]{3,12}\.?\s+\d{1,2},?\s+\d{4})")
_DATE_RE = re.compile(_DATE)


def _plain(text: str) -> str:
    """Malá písmena bez diakritiky; „ł“ a „ß“ se samy nerozloží."""
    text = (text or "").lower().replace("ł", "l").replace("ß", "ss")
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def parse_date(value: str) -> date | None:
    """Datum, jak ho píšou v zahraničí. „03/04/2026“ je 3. dubna (Evropa)."""
    value = (value or "").strip()
    m = re.fullmatch(r"(\d{4})[-./](\d{1,2})[-./](\d{1,2})", value)
    if m:
        return _date(m.group(1), m.group(2), m.group(3))
    m = re.fullmatch(r"(\d{1,2})\s?[-./]\s?(\d{1,2})\s?[-./]\s?(\d{4})", value)
    if m:
        return _date(m.group(3), m.group(2), m.group(1)) or _date(m.group(3), m.group(1), m.group(2))
    m = re.fullmatch(r"(\d{1,2})\.?\s+([^\W\d_]+)\.?,?\s+(\d{4})", value)
    if m:
        return _date(m.group(3), _month(m.group(2)), m.group(1))
    m = re.fullmatch(r"([^\W\d_]+)\.?\s+(\d{1,2}),?\s+(\d{4})", value)
    if m:
        return _date(m.group(3), _month(m.group(1)), m.group(2))
    return None


def _month(name: str) -> int:
    return _MONTHS.get(_plain(name)[:3], 0)


def _date(year, month, day) -> date | None:
    try:
        return date(int(year), int(month), int(day))
    except ValueError:
        return None


_ISSUE = ("data wystawienia", "wystawiono", "rechnungsdatum", "belegdatum", "invoice date",
          "date of issue", "issue date", "date issued", "datum vystavenia", "szamla kelte")
TAX_POINT_LABELS = (
    "data sprzedazy", "data dostawy", "data wykonania", "data dokonania",
    "data zakonczenia dostawy", "leistungsdatum", "lieferdatum", "leistungszeitpunkt",
    "liefer-/leistungsdatum", "datum der lieferung", "datum der leistung",
    "date of sale", "sale date", "date of supply", "supply date", "delivery date",
    "tax point", "datum dodania", "datum vzniku danovej povinnosti")
_DUE = ("termin platnosci", "platne do", "termin zaplaty", "zahlbar bis", "fallig am", "fallig bis",
        "falligkeit", "falligkeitsdatum", "zahlungsziel", "due date", "payment due", "pay by",
        "date due", "datum splatnosti", "splatnost", "fizetesi hatarido")


def _labeled_date(text: str, labels) -> date | None:
    """Datum za popiskem (na řádku, jinak na začátku dalšího)."""
    lines = (text or "").split("\n")
    for i, line in enumerate(lines):
        plain = _plain(line)
        for label in labels:
            at = plain.find(label)
            if at < 0:
                continue
            # `_plain` může délku řádku změnit – hledá se v něm, data jsou stejná.
            m = _DATE_RE.search(plain[at + len(label):at + len(label) + 45])
            if m is None and i + 1 < len(lines) and len(plain) - at - len(label) < 4:
                m = re.match(r"\s*(" + _DATE + ")", _plain(lines[i + 1]))
                m = m and re.search(_DATE, m.group(0))
            found = parse_date(m.group(0)) if m else None
            if found:
                return found
    return None


# --- Částka, číslo, název, účet ---------------------------------------------------

_AMOUNT = re.compile(r"(?<![\d.,])(?:\d{1,3}(?:[   .,']\d{3})+|\d+)[.,]\d{2}(?!\d)")
_TOTAL = (
    ("razem do zaplaty", "do zaplaty", "kwota do zaplaty", "pozostalo do zaplaty",
     "zu zahlen", "zahlbetrag", "zahlungsbetrag", "amount due", "total due", "balance due",
     "total to pay", "amount payable", "celkom k uhrade", "k uhrade", "suma na uhradu", "na uhradu",
     "fizetendo"),
    ("naleznosc ogolem", "razem brutto", "wartosc brutto", "kwota brutto", "gesamtbetrag",
     "rechnungsbetrag", "endbetrag", "gesamtsumme", "bruttobetrag", "grand total", "invoice total",
     "total amount", "total incl", "total gross", "celkova suma", "spolu s dph"),
    ("razem", "summe", "gesamt", "total", "spolu"),
)


def foreign_total(text: str) -> tuple[Decimal | None, str]:
    """(celková částka, řádek, kde stojí). Nula („uhrazeno“) se přeskakuje."""
    lines = [(line, _plain(line)) for line in (text or "").split("\n")]
    for labels in _TOTAL:
        found, where = None, ""
        for line, plain in lines:
            at = max((m.end() for label in labels
                      for m in re.finditer(r"\b" + re.escape(label) + r"\b", plain)), default=-1)
            if at < 0:
                continue
            values = [V.normalize_amount(v.replace("'", "")) for v in _AMOUNT.findall(plain[at:])]
            values = [v for v in values if v]
            if values:
                found, where = values[-1], line
        if found is not None:
            return found, where
    return None, ""


_NUMBER = re.compile(
    r"(?:faktura(?:\s+vat)?\s+(?:nr|numer)|numer\s+faktury|nr\s+faktury|rechnungs-?\s?(?:nr|nummer)|"
    r"rechnung\s+(?:nr|nummer)|beleg-?\s?nr|invoice\s+(?:no|number|nr|#)|invoice\s*#|"
    r"faktura\s+(?:cislo|c)|cislo\s+faktury)\.?\s*[:#]?\s*([A-Za-z0-9][A-Za-z0-9./_-]{1,40})",
    re.IGNORECASE)

_SELLER = re.compile(
    r"^\W*(?:sprzedawca|sprzedaj[aą]cy|wystawca|seller|vendor|supplier|verk[aä]ufer|lieferant|"
    r"rechnungssteller|pred[aá]vaj[uú]ci|dod[aá]vate[lľ])\b\s*:?\s*(.*)$", re.IGNORECASE)
_BUYER = re.compile(
    r"\b(?:nabywca|kupuj[aą]cy|buyer|bill\s+to|customer|k[aä]ufer|kunde|rechnungsempf[aä]nger|"
    r"kupuj[uú]ci|odberate[lľ])\b", re.IGNORECASE)
_COMPANY = re.compile(
    r"\b(?:gmbh(?:\s*&\s*co\.?\s*kg)?|ag|kg|ohg|ug|e\.?\s?k\.?|sp\.?\s?z\s?o\.?\s?o\.?|"
    r"sp\.?\s?[kj]\.?|s\.\s?a\.?|ltd\.?|limited|llc|inc\.?|b\.?v\.?|s\.?r\.?l\.?|s\.?p\.?a\.?|sas|kft\.?|"
    r"s\.\s?r\.\s?o\.|spol\.\s+s\s+r\.\s?o\.|a\.\s?s\.)(?!\w)", re.IGNORECASE)
_NOT_COMPANY = re.compile(r"@|www\.|https?:|\biban\b|\bbic\b|\bswift\b|\bnip\b|\bvat\b|bank|\d{5}",
                          re.IGNORECASE)


def _own_line(line: str, own_names) -> bool:
    from .guards import norm_name

    flat = norm_name(line)
    return any(norm_name(own) and norm_name(own) in flat for own in own_names or ())


def _name(candidate: str) -> str:
    candidate = re.split(r"\s{3,}|\t|\s+[|•·]\s+", (candidate or "").strip())[0].strip(" :,;-–")
    if not candidate or len(candidate) > 80 or _NOT_COMPANY.search(candidate):
        return ""
    return candidate if sum(c.isalpha() for c in candidate) >= 3 else ""


def foreign_supplier_name(text: str, own_names=()) -> str:
    """Název: pod popiskem prodávajícího, jinak první řádek s právní formou (ne náš)."""
    lines = (text or "").split("\n")
    for i, line in enumerate(lines):
        m = _SELLER.match(line)
        if not m or _BUYER.search(line):
            continue
        for candidate in [m.group(1)] + [x for x in lines[i + 1:i + 3] if x.strip()][:1]:
            name = _name(candidate)
            if name and not _own_line(candidate, own_names):
                return name
    for line in lines:
        if _COMPANY.search(line) and not _own_line(line, own_names):
            name = _name(line)
            if name and not _SELLER.match(line) and not _BUYER.search(line):
                return name
    return ""


_ANY_IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?:[  ]?[A-Z0-9]{2,4}){3,8})\b")
_NRB = re.compile(r"(?<!\d)(\d{2}(?:[  ]?\d{4}){6})(?!\d)")


def foreign_iban(text: str, country: str = "") -> str:
    """Platný zahraniční IBAN (kontrolní součet); polský účet i bez „PL“."""
    for m in _ANY_IBAN.finditer(text or ""):
        iban = V.normalize_iban(m.group(1).replace(" ", ""))
        # Za IBANem může hned stát další slovo – zkus ukousnout konec.
        for end in range(len(iban), 14, -1):
            if V.valid_iban(iban[:end]) and len(iban[:end]) == _IBAN_LENGTH.get(iban[:2], end) \
                    and iban[:2] != "CZ":
                return iban[:end]
    if country == "PL":
        for m in _NRB.finditer(text or ""):
            iban = "PL" + re.sub(r"\D", "", m.group(1))
            if V.valid_iban(iban):
                return iban
    return ""


_IBAN_LENGTH = {"PL": 28, "DE": 22, "AT": 20, "SK": 24, "HU": 28, "NL": 18, "BE": 16, "IT": 27,
                "FR": 27, "ES": 24, "LU": 20, "SI": 19, "HR": 21, "RO": 24, "LT": 20, "LV": 21,
                "EE": 20, "IE": 22, "GB": 22, "CH": 21, "DK": 18, "SE": 24, "FI": 18, "PT": 25,
                "BG": 22, "CY": 28, "MT": 31, "GR": 27}

# --- Doklad ----------------------------------------------------------------------

# Slova z faktur, která na českém dokladu nestojí (dvě různá = zahraniční doklad
# i bez DIČ dodavatele, třeba Německo mimo EU DPH nebo Británie).
_LANGUAGE = ("sprzedawca", "nabywca", "termin platnosci", "do zaplaty", "wystawienia",
             "rechnung", "rechnungsdatum", "gesamtbetrag", "mwst", "invoice", "due date",
             "amount due", "bill to", "dodavatel ic dph", "datum vystavenia", "k uhrade")


def looks_foreign(text: str) -> bool:
    plain = _plain(text)
    if re.search(r"\bk uhrade\b|\bdanovy doklad\b|\bdph\b", plain) and "ic dph" not in plain \
            and "danovy doklad" in plain:
        return False
    return sum(1 for word in _LANGUAGE if word in plain) >= 2


def is_foreign_text(text: str) -> bool:
    """Nese doklad DIČ jiné země s popiskem, nebo je cizojazyčný a bez českého IČO?"""
    from .heuristics import labeled_icos

    if any(V.valid_ico(i) for i in labeled_icos(text)) and "dph" in _plain(text):
        # Slovenská faktura má IČO i DPH; česká taky – rozhodne „IČ DPH“.
        return "ic dph" in _plain(text)
    return bool(supplier_vat_id(text)) or looks_foreign(text)


def complete_heuristics(inv: ExtractedInvoice, text: str, *, own_icos=(), own_names=(),
                        field) -> bool:
    """Doplní do heuristik, co český čtenář nepřečetl. Vrací, zda je doklad zahraniční.

    ``field`` vyrobí pole s jistotou heuristiky. Doklad s platným IČO tuzemského
    dodavatele se nechává být – i když má na sobě cizí slova.
    """
    ico = str(inv.supplier_ico.value or "") if inv.supplier_ico.is_present else ""
    own = {V.normalize_ico(i) for i in own_icos if i}
    dic = str(inv.supplier_dic.value or "") if inv.supplier_dic.is_present else ""
    slovak = V.dic_country(dic) == "SK"
    if ico and ico not in own and V.valid_ico(ico) and not slovak:
        return False
    vat_id = dic if V.dic_country(dic) not in ("", "CZ") else supplier_vat_id(text, own)
    if not vat_id and not looks_foreign(text):
        return False
    if vat_id and V.dic_country(dic) in ("", "CZ"):
        inv.supplier_dic = field(vat_id, raw=vat_id)
    number = _NUMBER.search(_unaccent_same_length(text))
    if number and re.search(r"\d", number.group(1)):
        raw = text[number.start(1):number.end(1)].strip(".,/-_")
        inv.invoice_number = field(raw, raw=raw)
    for name, labels in (("issue_date", _ISSUE), ("taxable_date", TAX_POINT_LABELS), ("due_date", _DUE)):
        found = _labeled_date(text, labels)
        if found:
            setattr(inv, name, field(found, raw=found.isoformat()))
    total, line = foreign_total(text)
    if total is not None:
        inv.total_amount = field(total, raw=str(total))
    currency = currency_from_text(text, [line] if line else (), domestic=False)
    inv.currency = field(currency, raw=currency) if currency else Field()
    if not inv.supplier_name.is_present or _own_line(str(inv.supplier_name.value), own_names):
        name = foreign_supplier_name(text, own_names)
        inv.supplier_name = field(name, raw=name) if name else Field()
    if not inv.supplier_iban.is_present and not inv.supplier_account.is_present:
        iban = foreign_iban(text, vat_id[:2])
        if iban:
            inv.supplier_iban = field(iban, raw=iban)
    return True


def _unaccent_same_length(text: str) -> str:
    """Bez diakritiky se zachovanou délkou (pozice nálezu sedí v originále)."""
    out = []
    for c in text or "":
        base = unicodedata.normalize("NFKD", c)[0]
        out.append({"ł": "l", "Ł": "L"}.get(c, base))
    return "".join(out)


def finish(inv: ExtractedInvoice, text: str, own_icos=()) -> list[str]:
    """Po sloučení s AI: doplní DIČ dodavatele a řekne, co na něm nesedí."""
    warnings: list[str] = []
    own = {V.normalize_ico(i) for i in own_icos if i}
    ico = V.normalize_ico(str(inv.supplier_ico.value)) if inv.supplier_ico.is_present else ""
    dic = str(inv.supplier_dic.value or "") if inv.supplier_dic.is_present else ""
    domestic = bool(ico) and ico not in own and V.valid_ico(ico)
    if not domestic and (not dic or _is_own(dic, own)):
        found = supplier_vat_id(text, own)
        if found:
            inv.supplier_dic = Field(found, 0.6, SOURCE_HEURISTIC, found)
    if not inv.foreign_supplier:
        return warnings
    dic = str(inv.supplier_dic.value or "")
    if inv.supplier_dic.is_present and valid_vat_id(dic) is False:
        inv.supplier_dic.confidence = min(inv.supplier_dic.confidence, 0.3)
        warnings.append(f"DIČ '{dic}' nemá správný tvar nebo kontrolní číslici – zkontrolujte.")
    if inv.supplier_ico.is_present and not V.valid_ico(ico) and V.dic_country(dic) not in ("SK",):
        warnings.append(f"IČO '{ico}' u zahraničního dodavatele neplatí – nepoužilo se.")
        inv.supplier_ico = Field()
    if inv.total_amount.is_present and not inv.currency.is_present:
        warnings.append("Zahraniční doklad a měna se nepřečetla – doplňte ji, než doklad zaplatíte.")
    return warnings
