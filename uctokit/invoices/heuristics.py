"""Regexové heuristiky nad textem faktury.

Levná záloha (běží vždy, zdarma) a zároveň křížová kontrola LLM výsledku. Není
to hlavní tahoun – od toho je LLM –, ale u jednoduchých faktur si poradí sama a
u složitých dá aspoň částku/VS/IČO k porovnání.
"""

from __future__ import annotations

import re
import unicodedata

from . import validators as V
from .currency import currency_from_text
from .types import Field, ExtractedInvoice, SOURCE_HEURISTIC

BASE_CONFIDENCE = 0.5

_ICO_RE = re.compile(r"I[ČC](?:O)?[:\s]*?(\d{8})", re.IGNORECASE)
# IČO s popiskem ODBĚRATELE přímo v návěští: „IČO zákazníka : 27800334",
# „IČ odběratele: …". Platební služby a telekomunikace (KB SmartPay /
# Worldline) tak píší identitu zákazníka do hlavičky vedle čísla faktury,
# zatímco sebe mají jen v patičce malým písmem — a model pak vezme za
# dodavatele ten blok nahoře (v0.8.1). `_ICO_RE` tenhle tvar nechytá
# (mezi „IČO" a číslem je slovo), takže heuristika ho nikdy za dodavatele
# nevzala; tady se ale musí poznat, že hodnota je odběratelova, aby se
# dala odmítnout, když ji přinese model nebo ji někdo hledá jako „jiné IČO".
_CUSTOMER_ICO_RE = re.compile(
    r"I[ČC](?:O)?\s*(?:z[áa]kazn[íi]ka|odb[ěe]ratele|kupuj[íi]c[íi]ho|"
    r"pl[áa]tce|klienta)\s*:?\s*(\d{8})",
    re.IGNORECASE,
)
# DIČ: dvoupísmenný kód země + identifikátor. České je „CZ" + 8 až 10 číslic
# (u fyzické osoby rodné číslo), zahraniční mívá i písmena. Hranice slova
# vpředu, ať se „DIČ" nechytne uprostřed jiného slova.
#
# `IČ DPH` je slovenský popisek téhož a musí se brát taky: na faktuře
# Phobosstudia (TONEZO 1009980368) stálo u dodavatele „DIČ 1073812245"
# BEZ kódu země a „IČ DPH SK1073812245" s ním. Jediné, co starý vzor
# našel, bylo „DIČ CZ27800334" — DIČ ODBĚRATELE, tedy naše.
_DIC_RE = re.compile(
    r"\b(?:DI[ČC]|I[ČC]\s*DPH)[:\s]*([A-Z]{2}[0-9A-Z]{6,14})", re.IGNORECASE)
_VS_RE = re.compile(r"(?:variabiln\w*\s*symbol|\bVS)\D{0,4}(\d{1,10})", re.IGNORECASE)
_IBAN_RE = re.compile(r"\bCZ\d{2}(?:\s?[0-9]){20}\b")
_ACCOUNT_RE = re.compile(r"\b(?:\d{1,6}-)?\d{3,10}/\d{4}\b")
_SEPARATE_ACCOUNT_RE = re.compile(
    r"číslo\s+účtu\D{0,30}(\d{1,10})[^\n]*\n"
    r"[^\n]*(?:identifikace\s+banky|kód\s+banky)\D{0,30}(\d{4})",
    re.IGNORECASE,
)
# Celá řada číslic a mezer naráz, haléře až za ní a nepovinně: text se tak projde jednou.
# S povinnými haléři by se dlouhá řada bez nich zkoušela znovu od každé číslice.
_AMOUNT_RE = re.compile(r"(\d[\d ]*)([.,]\d{2})?")
_AMOUNT_TOKEN = r"((?:\d{1,3}(?:[ .]\d{3})+|\d+)(?:[.,]\d{2})?)"
_AMOUNT_KEYED_RE = re.compile(
    r"(?:celkem\s+k\s+úhrad\w*|k\s+úhrad\w*|celkem)\D{0,30}" + _AMOUNT_TOKEN,
    re.IGNORECASE,
)
_DATE_VALUE = r"(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}\.\s*\d{1,2}\.\s*\d{2,4})"
_ISSUE_DATE_RE = re.compile(
    r"(?:datum\s+vystavení|datum\s+vystavení\s+faktury|\bdatum\s*:)\D{0,12}" + _DATE_VALUE,
    re.IGNORECASE,
)
_DUE_DATE_RE = re.compile(
    r"(?:datum\s+splatnosti|splatnost(?:\s+faktury)?)\D{0,12}" + _DATE_VALUE,
    re.IGNORECASE,
)
def strip_diacritics(text: str) -> str:
    """„plnění" → „plneni". Část dodavatelů fakturuje bez diakritiky."""
    norm = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in norm if not unicodedata.combining(c))


# DUZP. Na fakturách stojí pod hromadou různých názvů, zkracuje se kde kdo
# kde chce a část dodavatelů píše bez diakritiky. Ověřeno na skutečných
# fakturách, každá varianta se opravdu vyskytla:
#
#     Datum zdanit. plnění                  — zkrácený přívlastek
#     Datum uskutečnění plnění              — bez „zdanitelného"
#     Datum uskutecneni zdanitelneho plneni — bez diakritiky
#     Datum usk. zd. plně                   — popisek uříznutý políčkem
#     DUZP / Dat. usk. zdan. plnění
#     Datum UZP                             — PPL: zkratka BEZ vedoucího D
#
# Proto se hledá nad textem BEZ diakritiky, „zdanitelného" je nepovinné
# a podstatné jméno smí být uříznuté (`pln` + zbytek do hranice slova).
# Samotné „plnění" bez uvozujícího „datum" se nechytá — to je i ve větách
# typu „plnění dle smlouvy".
#
# `UZP` se bere jen s uvozujícím „datum": samotná trojice písmen je i
# zkratka pro ledacos jiného (územní plán, ÚZP jako útvar), kdežto
# „Datum UZP" nic jiného znamenat nemůže. `DUZP`/`DUPZ` uvození nepotřebují,
# ty jsou jednoznačné samy o sobě.
_TAXABLE_DATE_RE = re.compile(
    r"(?:dat(?:um)?\.?\s*(?:usk(?:utecneni)?\.?\s*)?(?:zd(?:an\w*)?\.?\s*)?"
    r"pln(?:eni|en|e)\b"
    r"|dat(?:um)?\.?\s*UZP\b"
    r"|\bDUZP\b|\bDUPZ\b)"
    r"\D{0,12}" + _DATE_VALUE,
    re.IGNORECASE,
)
_INVOICE_NUMBER_RE = re.compile(
    r"(?:č\.?\s*faktury|(?:číslo|doklad)\s+faktury|daňový\s+doklad\s+(?:číslo|č\.)"
    # v0.13.0: „Faktura – daňový doklad č. X", „Účtenka č. X" uprostřed řádku.
    r"|(?:účtenka|paragon|faktura)[ \t]+(?:číslo|č\.))"
    r"[ \t]*:?[ \t]*([A-Z0-9][A-Z0-9./_-]{0,59})",
    re.IGNORECASE,
)
_LEADING_INVOICE_NUMBER_RE = re.compile(
    r"^[^\S\n]*faktura\s+(?:č(?:íslo|\.)?\s*)?([A-Z0-9][A-Z0-9./_-]{0,59})\s*$",
    re.IGNORECASE | re.MULTILINE,
)
# Dodací list, montážní výkaz a spol.: vlastní číslo stojí v nadpisu. Dál na dokladu
# bývá i „Faktura č.“, to je ale číslo faktury, ke které papír patří.
_DELIVERY_TITLE_NUMBER_RE = re.compile(
    r"\b(?:list|v[ýy]kaz|v[ýy]dejka|protokol)[ \t]+(?:(?:číslo|č\.)[ \t]*:?[ \t]*)?"
    r"([A-Z]{0,4}\d{4,}[A-Z0-9./_-]{0,20})[ \t]*$", re.IGNORECASE)
# „Faktura FV26000123“ na konci řádku, za adresou nebo názvem ze sousedního
# sloupce. Bez slova „číslo“, proto jen dlouhé číslo a ne odkaz na jiný doklad
# („Zálohová faktura 2026000111“, „k faktuře“). Až když jiný popisek nic nedal.
_TRAILING_INVOICE_NUMBER_RE = re.compile(
    r"^(?P<before>.*?)\bfaktura[ \t]+(?!\d{1,4}[./-]\d{1,2}[./-])([A-Z]{0,4}\d[A-Z0-9./_-]{5,30})[ \t]*$",
    re.IGNORECASE | re.MULTILINE)
_OTHER_INVOICE_RE = re.compile(r"z[áa]loh|proform|p[ůu]vodn|opravovan|uhrazen", re.IGNORECASE)
_XLSX_HEADER_SUPPLIER_RE = re.compile(
    r"^[^\S\n]*([^\t\n]{2,200})\t+FAKTURA(?:\t|$)", re.IGNORECASE | re.MULTILINE,
)


# Doklad vystavený AŽ PO zaplacení předem (servis Tesla placený v aplikaci,
# e-shop s platbou předem, vyúčtování celé pokryté zálohou):
#
#     Celková cena vč. DPH (CZK)   1,815.00
#     Zaplacená záloha             1,815.00
#     Celkem k úhradě                  0.00
#
#     Celkem za fakturu:           500,00   105,00   605,00 Kč
#     Přijatá úplata v.s.: 2026000999  21  500,00  105,00  605,00 Kč
#     Celkem k úhradě                                    0,00 Kč
#
# „K úhradě" je nula, a tu bere heuristika i model jako částku faktury —
# doklad na 1 815 Kč pak vypadá jako prázdný a jistota padá na „nulovou
# částku" (model přitom mezi dvěma běhy vrátil u e-shopu jednou celou
# částku a jednou 0). Částka se proto bere z řádku celkové ceny, ale JEN když
# se všechny tři řádky shodnou (zaplaceno = celkem, k úhradě = 0): jediný
# z nich nic nedokazuje, „celkem vč. DPH" mívá každá faktura.
#
# Řádky bývají tabulkové (základ, DPH, s DPH vedle sebe), takže se berou
# VŠECHNY částky z řádku a hledá se ta, která stojí na obou: sloučení
# sazby se základem („21 500,00") nebo VS z řádku zálohy na druhém řádku
# nebude. Smí mít i anglické oddělovače (1,815.00) — Tesla, Stripe a spol.
# Tisíce dělí i nezlomitelné mezery (U+00A0 z českého formátování, úzká
# U+202F a U+2009): neznámý oddělovač by „1 815,00" rozdělil na „1"
# a „815,00" na OBOU řádcích a průnik by vrátil 815,00.
_LINE_AMOUNT_RE = re.compile(
    r"-?(?:\d{1,3}(?:[ .,\u00a0\u202f\u2009]\d{3})+|\d+)(?:[.,]\d{2})?")
_GROSS_TOTAL_RE = re.compile(
    r"(?:celkov[áa]\s+(?:cena|částka)|celkem)\s+(?:vč\.?|včetně|s)\s*DPH"
    r"|celkem\s+za\s+(?:fakturu|doklad)", re.IGNORECASE)
_ADVANCE_PAID_RE = re.compile(
    r"(?:zaplacen\w*|uhrazen\w*|přijat\w*)\s+(?:záloh\w*|úplat\w*)"
    r"|odpočet\s+záloh\w*|záloh\w*\s+(?:zaplacen|uhrazen)\w*", re.IGNORECASE)
_PAYABLE_RE = re.compile(
    r"k\s+úhradě|zbývá\s+(?:k\s+)?(?:uhradit|úhradě|zaplatit)", re.IGNORECASE)


def _amounts(text: str) -> list[str]:
    """Všechna čísla s haléři v textu, v pořadí, jak stojí."""
    return [whole + cents for whole, cents in _AMOUNT_RE.findall(text) if cents]


def _line_amounts(rx, text: str) -> set:
    """Všechny částky z řádků s popiskem ``rx`` (za popiskem, bez znaménka)."""
    out = set()
    for line in (text or "").splitlines():
        m = rx.search(line)
        if not m:
            continue
        for token in _LINE_AMOUNT_RE.findall(line[m.end():]):
            value = V.normalize_amount(token)
            if value is not None:
                out.add(abs(value))
    return out


def prepaid_total(text: str):
    """Celková částka dokladu celého uhrazeného zálohou, jinak ``None``.

    Vrací ``Decimal`` jen když doklad říká obojí: že zaplacená záloha
    pokryla celou cenu, a že k úhradě zbývá nula.
    """
    payable = _line_amounts(_PAYABLE_RE, text)
    if not payable or any(a != 0 for a in payable):
        return None
    shoda = sorted((_line_amounts(_GROSS_TOTAL_RE, text)
                    & _line_amounts(_ADVANCE_PAID_RE, text)) - {0})
    return shoda[-1] if shoda else None


def _field(value, raw=None) -> Field:
    if value in (None, ""):
        return Field()
    return Field(value=value, confidence=BASE_CONFIDENCE, source=SOURCE_HEURISTIC, raw=raw)


def extract_from_text(text: str, source: str = SOURCE_HEURISTIC, *,
                      own_icos=(), own_names=()) -> ExtractedInvoice:
    """Vytěží co jde regexy. ``source`` umožní přeznačit původ (např. OCR).

    ``own_icos``/``own_names`` (v0.13.0): kdo je odběratel („my"). Jeho IČO
    se za dodavatele nebere a jeho název se z řádku sloučených sloupců
    (``Dodavatel: Odběratel:`` vedle sebe) odstraní.
    """
    inv = ExtractedInvoice()
    if not text:
        return inv

    own = {V.normalize_ico(i) for i in own_icos if i}
    ico = _supplier_ico_match(text, own)
    if ico:
        inv.supplier_ico = _field(V.normalize_ico(ico.group(1)), raw=ico.group(1))

    dic = _supplier_dic_match(text, ico)
    if dic:
        hodnota = V.normalize_dic(dic.group(1))
        if hodnota:
            inv.supplier_dic = _field(hodnota, raw=dic.group(1))

    vs = _VS_RE.search(text)
    if vs:
        inv.variable_symbol = _field(V.normalize_vs(vs.group(1)), raw=vs.group(1))

    iban = _IBAN_RE.search(text)
    if iban:
        inv.supplier_iban = _field(V.normalize_iban(iban.group(0)), raw=iban.group(0))

    separate_account = _SEPARATE_ACCOUNT_RE.search(text)
    if separate_account:
        raw_account = f"{separate_account.group(1)}/{separate_account.group(2)}"
        inv.supplier_account = _field(V.normalize_account(raw_account), raw=raw_account)
    else:
        # Jen číslo, které projde kontrolní číslicí: tvar „číslo/čtyři
        # číslice" má i odkaz na předpis — „vyhláška 358/2013 Sb." se na
        # dokladu ČÚZK vytěžila jako účet.
        account = next((m for m in _ACCOUNT_RE.finditer(text)
                        if V.valid_cz_account(m.group(0))), None)
        if account:
            inv.supplier_account = _field(V.normalize_account(account.group(0)), raw=account.group(0))

    issue = _ISSUE_DATE_RE.search(text)
    issue_raw = issue.group(1) if issue else text
    issue_date = V.normalize_date(issue_raw)
    if issue_date:
        inv.issue_date = _field(issue_date, raw=issue.group(1) if issue else None)

    due = _DUE_DATE_RE.search(text)
    if due:
        due_date = V.normalize_date(due.group(1))
        if due_date:
            inv.due_date = _field(due_date, raw=due.group(1))

    # Nad textem bez diakritiky — datum samo diakritiku nemá, takže se dá
    # vzít rovnou z shody.
    taxable = _TAXABLE_DATE_RE.search(strip_diacritics(text))
    if taxable:
        taxable_date = V.normalize_date(taxable.group(1))
        if taxable_date:
            inv.taxable_date = _field(taxable_date, raw=taxable.group(1))

    # Číslo dokladu obsahuje číslici — „Faktura" nad „Číslo faktury: …" by
    # jinak dalo slovo „faktury".
    title = next((line for line in text.split("\n") if line.strip()), "")
    number = _DELIVERY_TITLE_NUMBER_RE.search(title) or next(
        (m for rx in (_LEADING_INVOICE_NUMBER_RE, _INVOICE_NUMBER_RE)
         for m in rx.finditer(text) if re.search(r"\d", m.group(1))), None)
    if number:
        inv.invoice_number = _field(number.group(1).strip(), raw=number.group(0))
    else:
        trailing = next((m for m in _TRAILING_INVOICE_NUMBER_RE.finditer(text)
                         if not _OTHER_INVOICE_RE.search(m["before"])), None)
        if trailing:
            inv.invoice_number = _field(trailing.group(2).strip(), raw=trailing.group(0).strip())

    supplier = _XLSX_HEADER_SUPPLIER_RE.search(text)
    if supplier:
        inv.supplier_name = _field(supplier.group(1).strip(), raw=supplier.group(1))
    else:
        name = supplier_name_guess(text, ico, own_names)
        if name:
            inv.supplier_name = _field(name, raw=name)

    keyed = _keyed_total(text)
    if keyed is not None:
        inv.total_amount = _field(V.normalize_amount(keyed), raw=keyed)
    else:
        amounts = [V.normalize_amount(m) for m in _amounts(text)]
        amounts = [a for a in amounts if a is not None]
        if amounts:
            biggest = max(amounts)
            inv.total_amount = _field(biggest, raw=str(biggest))
    # Rekapitulace DPH rozhodne (v0.13.0): částka, která na ni nesedí, je
    # skoro jistě záhlaví sloupce, řádek položky nebo jiné číslo.
    if inv.total_amount.is_present:
        from .totals import check_total

        status, podle_rekapitulace = check_total(text, inv.total_amount.value)
        if status == "rozpor":
            inv.total_amount = _field(podle_rekapitulace, raw=str(podle_rekapitulace))

    # Zahraniční doklad (v0.17.0): doplní, co český čtenář nepřečetl, a měnu
    # u něj nehádá. Měna se bere z dokladu; jen tuzemský beze značky je v Kč.
    from .foreign import complete_heuristics

    if not complete_heuristics(inv, text, own_icos=own_icos, own_names=own_names, field=_field) \
            and inv.total_amount.is_present:
        currency = currency_from_text(text, _total_lines(text, inv.total_amount.value))
        inv.currency = _field(currency) if currency else Field()

    # Přeznačit původ (např. při OCR) a případně snížit důvěru.
    if source != SOURCE_HEURISTIC:
        for _, f in inv.items():
            if f.is_present:
                f.source = source
    return inv


def cz_accounts(text: str) -> list[str]:
    """Tuzemská čísla účtu v textu, která můžou existovat (kontrolní číslice)."""
    return [V.normalize_account(m.group(0)) for m in _ACCOUNT_RE.finditer(text or "")
            if V.valid_cz_account(m.group(0))]


def _supplier_dic_match(text: str, ico_match):
    """DIČ dodavatele — ze stejného bloku jako jeho IČO.

    Na dokladu jsou DIČ zpravidla DVĚ: dodavatele a naše. Vzít „první"
    by u layoutu s odběratelem nahoře sebralo to naše. Kotvou je proto už
    vybrané IČO dodavatele (`_supplier_ico_match`) — ta funkce ten problém
    řeší a je otestovaná, takže se tu neřeší podruhé jinak.

    Bez IČO (nebo když je DIČ jen jedno) se bere první nález: víc informace
    nemáme a mlčet by bylo horší než nabídnout hodnotu ke kontrole.
    """
    matches = list(_DIC_RE.finditer(text))
    if not matches:
        return None

    # Zahodit DIČ, jehož číslice sedí na JINÉ IČO z dokladu než dodavatelovo.
    # České (i slovenské) DIČ právnické osoby je kód země + IČO, takže
    # „CZ27800334" u dokladu, kde je i „IČO 27800334" odběratele, je DIČ
    # protistrany — a to naše. Na proformě od Phobosstudia to byl JEDINÝ
    # nález, takže samotné „když je jeden, vezmi ho" sáhlo vedle.
    dodavatel = V.normalize_ico(ico_match.group(1)) if ico_match else ""
    ciziZaznamy = {
        V.normalize_ico(m.group(1))
        for m in _ICO_RE.finditer(text)
        if V.normalize_ico(m.group(1)) != dodavatel
    }
    matches = [m for m in matches
               if V.normalize_ico(re.sub(r"^[A-Z]{2}", "", m.group(1).upper()))
               not in ciziZaznamy]
    # Když po vyřazení nic nezbude, vrací se PRÁZDNO, ne původní nález:
    # cizí DIČ je horší než žádné. Doklad, kde je jen DIČ odběratele
    # (dodavatel je zahraniční a má „VAT", ne „DIČ"), tak nechá pole
    # modelu — ten popisek „VAT #" přečte.
    if not matches:
        return None
    if len(matches) == 1 or ico_match is None:
        return matches[0]
    return min(matches, key=lambda m: abs(m.start() - ico_match.start()))


def _lines_with_offsets(text: str):
    offset = 0
    for line in text.split("\n"):
        yield offset, line
        offset += len(line) + 1


def _column_order(text: str) -> str | None:
    """Hlavička se sloupci ``Dodavatel`` a ``Odběratel`` na jednom řádku."""
    for _, line in _lines_with_offsets(text):
        low = strip_diacritics(line).lower()
        d, o = low.find("dodavatel"), low.find("odberatel")
        if d >= 0 and o >= 0:
            return "dodavatel-first" if d < o else "odberatel-first"
    return None


# Řádky, které nejsou názvem firmy (adresa, popisky, kontakty).
_NOT_NAME_RE = re.compile(
    r"\d|@|www\.|https?:|faktur|doklad|dodavatel|odb.?ratel|ú[čc]tenka|"
    r"celkem|z[áa]klad|\bdph\b|sazba|splatnost|[úu]hrad|pl[áa]tc|datum|vystaven|"
    r"tel\.|telefon|e-?mail|banka|bankovn|iban|swift|spisov|zaps[áa]n|rejst|"
    r"republi|slovensk|česko|czechia|deutschland|germany|polska|austria|"
    r"objedn|[čc][íi]slo|/",
    re.IGNORECASE)
_LEGAL_FORM_RE = re.compile(
    r"(?:s\.\s?r\.\s?o\.|spol\.|a\.\s?s\.|v\.\s?o\.\s?s\.|k\.\s?s\.|z\.\s?s\.|"
    r"gmbh|ltd|inc\.|sp\.\s?z\s?o\.\s?o|družstvo|příspěvková)", re.IGNORECASE)
# Krátký text = účtenka/paragon: tam název bez právní formy (živnostník)
# nad IČO stojí skoro vždy.
_SHORT_DOC = 2500
_SEPARATORS_RE = re.compile(r"\s+[·|•]\s+|\s{3,}")


def _clean_name(candidate: str, own_names=()) -> str:
    candidate = (candidate or "").strip(" :,-–;")
    for own in own_names or ():
        if own and own.lower() in candidate.lower():
            i = candidate.lower().index(own.lower())
            candidate = (candidate[:i] + candidate[i + len(own):]).strip(" :,-–;")
    letters = sum(c.isalpha() for c in candidate)
    if letters < 3 or len(candidate) > 80 or _NOT_NAME_RE.search(candidate):
        return ""
    # Šum z OCR: název začíná velkým písmenem, je to hlavně písmo a nemá
    # v sobě svislítka, pomlčky z tabulek ani ©.
    if not candidate[0].isupper() or letters < 0.6 * len(candidate.replace(" ", "")) \
            or any(c in candidate for c in "|©—_=~<>[]{}\"«»"):
        return ""
    if len(_LEGAL_FORM_RE.findall(candidate)) > 1:
        return ""  # dvě firmy v jednom řádku = slité sloupce, hranice se nepozná
    return candidate


def supplier_name_guess(text: str, ico_match=None, own_names=()) -> str:
    """Název dodavatele bez AI (v0.13.0) — jen tam, kde ho layout prozradí.

    1. ``Dodavatel: Název`` na jednom řádku,
    2. řádek pod hlavičkou ``Dodavatel`` (u dvou sloupců vedle sebe jen
       když víme, jak se jmenujeme my — jinak by se slil s odběratelem),
    3. patička ``Název · adresa · IČO …`` (dodavatel jen malým dole),
    4. nad řádkem s IČO dodavatele přes řádky adresy (účtenka, hlavička).

    Prázdné, když si není jistý: název dodá model nebo rejstřík podle IČO.
    """
    lines = (text or "").split("\n")
    short = len(text or "") < _SHORT_DOC

    def plausible(name):
        return bool(name) and (short or _LEGAL_FORM_RE.search(name) is not None)

    for i, line in enumerate(lines):
        # Jen popisek „Dodavatel:" (s dvojtečkou nebo samotný na řádku), ne
        # věta „Dodavatel není plátcem DPH".
        m = re.search(r"\bdodavatel\b\s*(?::|$|(?=\s+odb))", line, re.IGNORECASE)
        if not m:
            continue
        rest = line[m.end():]
        rest = re.split(r"odb[ěe]ratel", rest, flags=re.IGNORECASE)[0]
        name = _clean_name(rest, own_names)
        if plausible(name):
            return name
        two_columns = re.search(r"odb[ěe]ratel", line, re.IGNORECASE) is not None
        if two_columns and not own_names:
            break
        for nxt in lines[i + 1:i + 3]:
            if nxt.strip():
                name = _clean_name(nxt, own_names)
                if two_columns and name and len(name) == len(nxt.strip()):
                    name = ""  # vlastní název se v řádku nenašel → nevíme, kde je hranice
                if plausible(name):
                    return name
                break
        break
    if ico_match is None:
        return ""
    start = text.rfind("\n", 0, ico_match.start()) + 1
    end = text.find("\n", ico_match.end())
    ico_line = text[start:end if end != -1 else len(text)]
    parts = _SEPARATORS_RE.split(ico_line)
    if len(parts) > 1:
        name = _clean_name(parts[0], own_names)
        if plausible(name):
            return name
    if len(_ICO_RE.findall(ico_line)) > 1:
        return ""
    line_no = text.count("\n", 0, ico_match.start())
    for back in range(1, 5):
        if line_no - back < 0:
            break
        candidate = lines[line_no - back].strip()
        if not candidate or re.search(r"\d", candidate):
            continue  # prázdno a adresa: ulice s číslem, PSČ a obec
        name = _clean_name(candidate, own_names)
        if not name:
            continue  # stát, kontakt
        return name if plausible(name) else ""
    return ""


# Celková částka podle popisku, od nejjednoznačnějšího. Bere se POSLEDNÍ
# výskyt na řádku s částkou — souhrn bývá dole. Obecné „celkem" jen s haléři
# a na stejném řádku: dřív sebralo záhlaví sloupce „Celkem" nad položkami
# a za ním první číslici další řádky („3x2,5" → 3,00).
_TOTAL_LABELS = (
    r"celkem\s+k\s+úhrad\w*|k\s+úhrad\w*|celkem\s+k\s+zaplacen\w*|k\s+zaplacen\w*",
    r"celkem\s+(?:vč\.?|včetně|s)\s*DPH|celkov\w+\s+(?:částka|cena)|total\s+(?:due|amount)",
    r"celkem(?:\s+kč)?",
)
_TOTAL_VALUE_RE = re.compile(
    r"(?<![\d,.])(\d{1,3}(?:,\d{3})+\.\d{2}|(?:\d{1,3}(?:[ \u00a0\u202f.]\d{3})+|\d+)[.,]\d{2})(?!\d)")
# Celek bez haléřů („K úhradě celkem:\t750\tKč“, „Celkem: 1 250,- Kč“) jen když
# je číslo to jediné, co za popiskem do konce řádku stojí. Záhlaví sloupce, počet
# kusů, „k úhradě do 14 dnů“ ani pokuta uprostřed věty tak neprojdou.
_CURRENCY = r"(?:Kč|CZK|EUR|€)"
_WHOLE_TOTAL_RE = re.compile(
    rf"(?: ?(?:celkem|částka))? ?:? ?(?P<before>{_CURRENCY})? ?(?P<value>\d{{1,3}}(?:[ .]\d{{3}})+|\d+)"
    rf" ?(?:, ?[-–—]{{1,2}})? ?(?P<after>{_CURRENCY})? ?\.?", re.IGNORECASE)
_WHOLE_TOTAL_MAX = 60


def _whole_total(rest: str, *, need_currency: bool) -> str:
    """Celé koruny za popiskem celku, nebo ``""`` (i pro nulu)."""
    rest = " ".join(rest.split())        # tabulátory a prázdné buňky mezi popiskem a číslem
    m = _WHOLE_TOTAL_RE.fullmatch(rest) if len(rest) <= _WHOLE_TOTAL_MAX else None
    if not m or (need_currency and not (m["before"] or m["after"])):
        return ""
    return re.sub(r"\D", "", m["value"]).lstrip("0")


def _total_lines(text: str, total) -> list[str]:
    """Řádky s popiskem celku, na kterých stojí vytěžená částka (kvůli měně)."""
    labels = re.compile("|".join(_TOTAL_LABELS), re.IGNORECASE)
    return [line for line in (text or "").split("\n")
            if labels.search(line) and total in _line_amounts(labels, line)]


def _keyed_total(text: str) -> str | None:
    for rank, label in enumerate(_TOTAL_LABELS):
        rx = re.compile(label, re.IGNORECASE)
        found = whole = None
        for line in text.split("\n"):
            m = rx.search(line)
            if not m:
                continue
            rest = line[m.end():]
            values = _TOTAL_VALUE_RE.findall(rest)
            if values:
                found = values[-1]
                continue
            # Za „k úhradě“ stačí samotné číslo, u obecnějšího popisku musí mít měnu.
            whole = _whole_total(rest, need_currency=rank > 0) or whole
        if found is not None or whole is not None:
            return found or whole
    return None


# Paragon / účtenka placená na místě (v0.13.0). Takový doklad nemá účet,
# VS ani splatnost — a model si je u něj rád domyslí. „Kartou" sem nepatří:
# doklad zaplacený kartou předem bývá i řádná faktura se splatností.
_CASH_MARKERS = re.compile(
    r"\b(?:hotov[ěe]|v\s+hotovosti|platba\s+hotov|zaplaceno\s+hotov|placeno\s+hotov|"
    r"[úu][čc]tenka|paragon|pokladn[íi]\s+(?:doklad|blok)|cash)\b", re.IGNORECASE)
_INVOICE_PAYMENT_MARKERS = re.compile(
    r"splatnost|variabiln|bankovn[íi]\s+[úu][čc]et|[čc][íi]slo\s+[úu][čc]tu|\biban\b|"
    r"p[řr]evodem", re.IGNORECASE)


def looks_like_cash_receipt(text: str) -> bool:
    """Doklad zaplacený hotově na místě (paragon), ne faktura k úhradě."""
    return bool(_CASH_MARKERS.search(text or "")) and not _INVOICE_PAYMENT_MARKERS.search(text or "")


def customer_icos(text: str) -> set[str]:
    """IČO označená v návěští jako odběratelova („IČO zákazníka : …")."""
    return {V.normalize_ico(m.group(1)) for m in _CUSTOMER_ICO_RE.finditer(text or "")}


def labeled_icos(text: str) -> list[str]:
    """IČO s popiskem IČ/IČO v pořadí výskytu, bez těch odběratelových.

    Pro volající, kteří hledají „jiné IČO v dokumentu": holé osmimístné číslo
    projde kontrolním součtem v desetině případů (TID terminálu, číslo
    objednávky), kdežto číslo s popiskem je IČO skoro jistě.
    """
    cizi = customer_icos(text)
    out = []
    for m in _ICO_RE.finditer(text or ""):
        v = V.normalize_ico(m.group(1))
        if v and v not in cizi and v not in out:
            out.append(v)
    return out


def _supplier_ico_match(text: str, own=frozenset()):
    """Vybere IČO dodavatele, i když PDF promíchá dva sloupce.

    U layoutu s oběma nadpisy ``Dodavatel``/``Odběratel`` vedle sebe
    (v0.13.0): řádek se dvěma IČO patří oběma sloupcům a pořadí sloupců
    říká hlavička. Jinak bývá IČO dodavatele blíž jeho bankovnímu účtu.
    Mimo tento layout zachováváme bezpečné původní chování a vezmeme první
    IČO. Číslo s návěštím odběratele („IČO zákazníka") ani vlastní IČO
    (``own``) se nebere nikdy.
    """
    cizi = customer_icos(text) | set(own or ())
    matches = [m for m in _ICO_RE.finditer(text)
               if V.normalize_ico(m.group(1)) not in cizi]
    if len(matches) < 2:
        return matches[0] if matches else None
    lowered = text.lower()
    if "dodavatel" not in lowered or "odběratel" not in lowered:
        return matches[0]
    columns = _column_order(text)
    if columns is not None:
        for line_start, line in _lines_with_offsets(text):
            on_line = [m for m in matches if line_start <= m.start() < line_start + len(line)]
            if len(on_line) >= 2:
                return on_line[0] if columns == "dodavatel-first" else on_line[-1]
    anchor = _IBAN_RE.search(text) or _ACCOUNT_RE.search(text)
    if anchor is None:
        return matches[0]
    return min(matches, key=lambda m: abs(m.start() - anchor.start()))
