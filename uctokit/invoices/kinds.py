"""Co je to za dokument: faktura, záloha, dobropis, dodací list, objednávka… (v0.19.0).

Rozhoduje o penězích: dodací list ani objednávka se neplatí ani neúčtují,
zálohová faktura není náklad (náklad je až konečná faktura) a když se splete,
započte se nákup dvakrát. Proto dva nezávislé hlasy:

* **nadpis dokladu** – deterministicky z textu (``from_title``),
* **AI** – model druh vrací při čtení dokladu tak jako tak (``document_kind``).

Elektronická faktura (ISDOC, Factur-X) druh nese strojově a rozhoduje sama.
Shodnou-li se nadpis a AI, je výsledek jistý; když ne, výsledek jistý není
a aplikace to má ukázat člověku. Nic se tu neschovává ani nemaže.

Zmínka „Dodací list č. 15“ nebo „Objednávka č. 7“ v hlavičce faktury je
odkaz, ne nadpis – proto má finanční nadpis (faktura, záloha, dobropis)
přednost před dodacím listem a ten před objednávkou a nabídkou.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .heuristics import strip_diacritics

INVOICE = "invoice"
DEPOSIT = "deposit_invoice"          # zálohová faktura, proforma, výzva k platbě
DEPOSIT_VAT = "deposit_vat_doc"      # daňový doklad k přijaté platbě (záloze)
CREDIT_NOTE = "credit_note"          # opravný daňový doklad, dobropis, vrubopis
DELIVERY_NOTE = "delivery_note"      # dodací list, výdejka
ORDER = "order"                      # objednávka, potvrzení objednávky
QUOTE = "quote"                      # nabídka
REMINDER = "reminder"                # upomínka
RECEIPT = "receipt"                  # účtenka, paragon
CARD_SLIP = "card_slip"              # útržek z platebního terminálu
OTHER = "other"                      # smlouva, podmínky, výpis, soupis prací…

KINDS = (INVOICE, DEPOSIT, DEPOSIT_VAT, CREDIT_NOTE, DELIVERY_NOTE, ORDER, QUOTE,
         REMINDER, RECEIPT, CARD_SLIP, OTHER)

LABELS = {
    INVOICE: "faktura", DEPOSIT: "zálohová faktura", DEPOSIT_VAT: "daňový doklad k záloze",
    CREDIT_NOTE: "opravný doklad (dobropis)", DELIVERY_NOTE: "dodací list",
    ORDER: "objednávka", QUOTE: "nabídka", REMINDER: "upomínka", RECEIPT: "účtenka",
    CARD_SLIP: "útržek z karty", OTHER: "jiný dokument (ne doklad)",
}

# Pro věty „AI to čte jako …“.
ACCUSATIVE = {**LABELS, INVOICE: "fakturu", DEPOSIT: "zálohovou fakturu", ORDER: "objednávku",
              QUOTE: "nabídku", REMINDER: "upomínku", RECEIPT: "účtenku"}

# Účetní doklady, které spolu mohou splývat (dobropis je faktura se zápornou
# částkou, zjednodušený daňový doklad je účtenka i faktura). Spor mezi nimi
# není spor o to, CO to je.
_ACCOUNTING = {INVOICE, CREDIT_NOTE, RECEIPT}
_NOT_DOCUMENTS = {ORDER, QUOTE, OTHER}
# Druhy, u kterých se platí podle dokladu (účet, VS, splatnost dávají smysl).
_PAYABLE = {INVOICE, DEPOSIT, CREDIT_NOTE, REMINDER}

# Nadpisy podle druhu, bez diakritiky a malými. U jednoho řádku se zkouší
# v tomhle pořadí – konkrétní dřív než obecné („Zálohová faktura“ před „Faktura“).
_TITLES: tuple[tuple[str, tuple[str, ...]], ...] = (
    (DEPOSIT_VAT, (
        "danovy doklad k prijate platbe", "danovy doklad k prijatej platbe",
        "danovy doklad k prijate zaloze", "danovy doklad k prijatej zalohe",
        "danovy doklad k zaloze", "danovy doklad o prijeti platby",
        "danovy doklad o prijate platbe", "danovy doklad k platbe", "danovy zalohovy list",
        "doklad k prijate platbe", "doklad k prijatej platbe", "faktura zaliczkowa",
    )),
    (DEPOSIT, (
        "zalohova faktura", "faktura zalohova", "nedanovy zalohovy list", "zalohovy list",
        "proforma faktura", "faktura proforma", "proforma invoice", "proforma", "pro forma",
        "vyzva k platbe", "vyzva k uhrade", "platebni vyzva", "predfaktura",
        "vorauszahlungsrechnung", "anzahlungsrechnung", "vorkasserechnung",
        "advance invoice", "prepayment invoice",
    )),
    (CREDIT_NOTE, (
        "opravny danovy doklad", "opravny doklad", "opravna faktura", "dobropis", "vrubopis",
        "faktura korygujaca", "korekta faktury", "gutschrift", "rechnungskorrektur",
        "stornorechnung", "credit note",
    )),
    (REMINDER, (
        "upominka", "upomienka", "mahnung", "zahlungserinnerung", "payment reminder",
        "wezwanie do zaplaty",
    )),
    (RECEIPT, (
        "zjednoduseny danovy doklad", "uctenka", "paragon", "pokladni blok", "kassenbon",
    )),
    (INVOICE, (
        "vyuctovaci faktura", "konecna faktura", "faktura", "faktura vat", "danovy doklad",
        "vyuctovani sluzeb", "vyuctovani", "invoice", "tax invoice", "rechnung",
        "factura", "fattura", "facture",
    )),
    (DELIVERY_NOTE, (
        "dodaci a montazni list", "dodaci list", "vydejka", "vydejni list", "lieferschein",
        "delivery note", "packing slip", "packing list", "wydanie zewnetrzne", "dowod dostawy",
    )),
    (ORDER, (
        "potvrzeni objednavky", "potvrdenie objednavky", "souhrn objednavky",
        "rekapitulace objednavky", "objednavka", "auftragsbestatigung",
        "bestellbestatigung", "bestellung", "order confirmation", "purchase order",
        "zamowienie",
    )),
    (QUOTE, (
        "cenova nabidka", "cenova ponuka", "nabidka", "ponuka", "kostenvoranschlag",
        "angebot", "quotation", "oferta",
    )),
    (OTHER, (
        "vseobecne obchodni podminky", "obchodni podminky", "reklamacni rad",
        "kupni smlouva", "smlouva o dilo", "smlouva", "predavaci protokol",
        "zjistovaci protokol", "soupis provedenych praci", "vypis z uctu", "bankovni vypis",
        "cenik", "zarucni list", "jednostranny zapocet", "dohoda o zapoctu", "zapocet pohledavek",
        "montazni vykaz", "vykaz prace", "soupis praci",
    )),
)
# Přednost mezi nadpisy z různých řádků: finanční nadpis vyhrává (faktura
# odkazuje na dodací list a objednávku, obráceně skoro nikdy). Mezi finančními
# rozhoduje pořadí – vyúčtovací faktura dole odečítá „Zálohovou fakturu č. 5“,
# ale nadpis „Faktura“ má nahoře.
_FINANCIAL = (REMINDER, DEPOSIT_VAT, DEPOSIT, CREDIT_NOTE, INVOICE, RECEIPT)
_PRIORITY = (DELIVERY_NOTE, ORDER, QUOTE, OTHER)

# Kolik prvních neprázdných řádků se prohledá (nadpis bývá nahoře; text PDF
# ale může dát nahoru nejdřív blok dodavatele).
_TITLE_LINES = 40
_MAX_TITLE_LINE = 120
# Co smí za nadpisem stát, aby to byl nadpis, ne věta („Faktura bude vystavena…“).
_TITLE_REST = re.compile(
    r"^(?:$|[^a-z0-9\s]|\d|c\.|c\s*\d|cislo|cis\.|no\b|nr\b|number|num\b|danovy|dph|vat\b|tax\b"
    r"|invoice|rechnung|faktura|doklad|ze\s+dne|z\s+\d|k\s+(?:faktu|objed|doklad))"
)


def _pattern(words: str) -> re.Pattern:
    """Nadpis i rozepsaný po písmenech („F A K T U R A“), jako celé slovo."""
    parts = [r"\s?".join(re.escape(ch) for ch in word) for word in words.split()]
    return re.compile(r"(?<![a-z0-9])" + r"\s*[-–]?\s*".join(parts) + r"(?![a-z])")


_COMPILED = tuple((kind, tuple(_pattern(w) for w in words)) for kind, words in _TITLES)
# Před nadpisem nestojí předložka ani přivlastnění: „dle objednávky“, „k faktuře“
# se chytí už tvarem slova, „Vaše objednávka č.“ tady.
_NOT_BEFORE = {"k", "ke", "dle", "podle", "na", "ze", "z", "do", "vase", "nase", "vasi", "nasi",
               "cislo", "c", "c.", "za", "pro", "o", "s", "se", "your", "our", "ihre", "unsere"}


def _fold(line: str) -> str:
    """Bez diakritiky, mezery sjednocené, velikost písmen zachovaná (pozice sedí)."""
    return re.sub(r"[ \t\u00a0]+", " ", strip_diacritics(line or "")).strip()


def _line_kinds(line: str) -> list[str]:
    """Druhy, jejichž nadpis na řádku stojí (text PDF slepuje sloupce do řádku)."""
    original = _fold(line)
    text = original.lower()
    if not text or len(text) > _MAX_TITLE_LINE or len(original) != len(text):
        return []
    kinds, taken = [], []
    for kind, patterns in _COMPILED:
        for pattern in patterns:
            for match in pattern.finditer(text):
                start, end = match.span()
                if any(start < b and a < end for a, b in taken):
                    continue       # „faktura“ uvnitř „Zálohové faktury“
                if _is_title(original, text, start, end):
                    taken.append((start, end))
                    if kind not in kinds:
                        kinds.append(kind)
    return kinds


def _is_title(original: str, text: str, start: int, end: int) -> bool:
    span = original[start:end]
    letters = [ch for ch in span if ch.isalpha()]
    upper = len(letters) >= 4 and all(ch.isupper() for ch in letters)
    rest_original = original[end:].strip()
    rest = text[end:].strip()
    if rest.startswith(":") and rest[1:].strip():
        return False       # „Dodací list: DL-15“ – popisek s hodnotou, odkaz
    if upper:
        return True        # NADPIS velkými, klidně za slepeným sloupcem
    before = text[:start].rstrip()
    if before.endswith(":") or (before.split() or [""])[-1] in _NOT_BEFORE:
        return False       # „Způsob úhrady: faktura“, „dle objednávky“
    rest = rest.lstrip(":").strip()
    if _TITLE_REST.match(rest):
        return True
    if before:
        return False
    # Víceslovný nadpis na začátku řádku je dost určitý („Jednostranný zápočet
    # pohledávek“); jednoslovný jen se jménem za sebou („Faktura Půjčovna lešení“
    # ze slepeného sloupce), ne s větou („Faktura bude vystavena“).
    return " " in text[start:end] or rest_original[:1].isupper()


def from_title(text: str) -> tuple[str, str]:
    """Druh podle nadpisu → ``(druh, řádek s nadpisem)``, nebo ``("", "")``."""
    found: dict[str, str] = {}
    lines = [row for row in (text or "").splitlines() if row.strip()][:_TITLE_LINES]
    for row in lines:
        for kind in _line_kinds(row):
            if kind in found:
                continue
            found[kind] = " ".join(row.split())[:80]
            if kind in _FINANCIAL:
                return kind, found[kind]       # první finanční nadpis rozhoduje
    for kind in _PRIORITY:
        if kind in found:
            return kind, found[kind]
    return "", ""


# --- ISDOC a Factur-X -------------------------------------------------------------

# ISDOC DocumentType: 1 faktura, 2 dobropis, 3 vrubopis, 4 zálohová faktura
# (nedaňový zálohový list), 5 daňový doklad k přijaté platbě, 6 jeho dobropis,
# 7 zjednodušený daňový doklad.
ISDOC_TYPES = {"1": INVOICE, "2": CREDIT_NOTE, "3": CREDIT_NOTE, "4": DEPOSIT,
               "5": DEPOSIT_VAT, "6": DEPOSIT_VAT, "7": INVOICE}
# UNTDID 1001 (Factur-X TypeCode): 380 faktura, 381 dobropis, 383 vrubopis,
# 384 opravná faktura, 386 zálohová faktura, 389 samofaktura.
CII_TYPES = {"380": INVOICE, "381": CREDIT_NOTE, "383": CREDIT_NOTE, "384": CREDIT_NOTE,
             "386": DEPOSIT, "389": INVOICE, "326": INVOICE}


# --- Rozhodnutí ------------------------------------------------------------------

@dataclass
class KindGuess:
    kind: str = ""                 # "" = nevíme
    sure: bool = False
    reason: str = ""
    title: str = ""                # druh podle nadpisu
    title_text: str = ""           # řádek s nadpisem
    ai: list = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"kind": self.kind, "sure": self.sure, "reason": self.reason,
                "title": self.title, "title_text": self.title_text, "ai": list(self.ai)}


def _family(kind: str) -> str:
    if kind in _ACCOUNTING:
        return "accounting"
    if kind in _NOT_DOCUMENTS:
        return "not_document"
    return kind


def _pays_later(invoice) -> bool:
    """Doklad nese, kam a kdy platit – faktura nebo záloha, ne dodací list."""
    if invoice is None:
        return False
    return (invoice.total_amount.is_present
            and (invoice.due_date.is_present or invoice.variable_symbol.is_present)
            and (invoice.supplier_account.is_present or invoice.supplier_iban.is_present))


def classify(text: str = "", *, ai=(), structured: str = "", invoice=None) -> KindGuess:
    """Spojí elektronickou fakturu, nadpis a AI do jednoho odhadu.

    ``ai``: druhy, které vrátila jednotlivá čtení modelu (text, obrázky).
    ``structured``: druh z ISDOC/Factur-X – ten rozhoduje sám.
    """
    if structured in KINDS:
        return KindGuess(structured, True, "elektronická faktura to nese přímo",
                         ai=[k for k in ai if k in KINDS])
    title, title_text = from_title(text)
    votes = [k for k in ai if k in KINDS]
    ai_kind = votes[0] if votes and len(set(votes)) == 1 else ""
    if len(set(votes)) > 1:
        # Dvě čtení modelu se neshodla – bere se to, co sedí s nadpisem.
        ai_kind = title if title in votes else votes[-1]
    guess = KindGuess(title=title, title_text=title_text, ai=votes)
    pays = _pays_later(invoice)
    quoted = f"nadpis „{title_text}“" if title_text else ""

    if title and ai_kind:
        if title == ai_kind or _family(title) == _family(ai_kind):
            guess.kind, guess.sure = title, len(set(votes)) == 1
            guess.reason = f"{quoted}, AI souhlasí" if guess.sure else (
                f"{quoted}; čtení AI se rozcházejí ({', '.join(LABELS[k] for k in dict.fromkeys(votes))})")
            return guess
        # Spor. Finanční nadpis je spolehlivý (odkazy na dodací list mají
        # dvojtečku a hodnotu); nefinanční nadpis přebije AI jen tam, kde
        # dokladu chybí, kam a kdy platit.
        if title in _PAYABLE or title == DEPOSIT_VAT or not (pays and ai_kind in _PAYABLE):
            guess.kind = title
        else:
            guess.kind = ai_kind
        guess.reason = f"{quoted}, ale AI to čte jako {ACCUSATIVE[ai_kind]}"
        return guess
    if title:
        guess.kind = title
        guess.sure = title in _PAYABLE or title in (DEPOSIT_VAT, RECEIPT) or not pays
        guess.reason = quoted if guess.sure else f"{quoted}, ale nese účet a splatnost jako faktura"
        return guess
    if ai_kind:
        guess.kind = ai_kind
        # Dodací list nebo objednávka s účtem a splatností – to spíš faktura je.
        guess.sure = not (pays and ai_kind in (DELIVERY_NOTE, *_NOT_DOCUMENTS))
        guess.reason = "podle AI (nadpis v textu není)"
        return guess
    return guess
