"""Ochrany vytěžování společné pro všechny aplikace (v0.13.0).

Do v0.12.0 je měl každý konzument vlastní — HUB v ``extraction.py``
a ``risk.py``, stavis jejich port v ``doklady/ochrany.py`` — a opisy se
začínaly rozcházet. Tady jsou jednou, bez vazby na framework:

* **Dodavatel jsme my.** Odběratel bývá v hlavičce velkým písmem, dodavatel
  v patičce malým — a model vytěží nás. Kdo jsme „my", říká volající přes
  :class:`OwnIdentity` (IČO, názvy, účty všech vlastních firem).
* **Vymyšlený účet.** Vision model místo „účet tu není" vrátí vzor
  (``1234567890/1234``). Účet z obrázku, který neprojde kontrolní číslicí,
  se zahodí; chybějící se doptá dvěma různými otázkami a bere se jen shoda.
* **Strhává se samo.** Doklad zaplacený kartou/inkasem účet nemá — neptat se.
* **Pojistka proti zhoršení.** Opakované vytěžení, kterému vypadl krok (AI),
  nesmí přepsat dobrá data horšími.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field

from . import validators as V
from .types import Field

logger = logging.getLogger(__name__)

SUPPLIER_FIELDS = ("supplier_name", "supplier_ico", "supplier_dic",
                   "supplier_iban", "supplier_account")

# --- Porovnání názvů a účtů ----------------------------------------------------

# Právní forma a interpunkce nerozhodují, jestli jde o tutéž firmu.
_LEGAL_FORM = re.compile(
    r"\b(s\.?\s?r\.?\s?o\.?|a\.?\s?s\.?|spol\.?|v\.?\s?o\.?\s?s\.?|k\.?\s?s\.?|"
    r"družstvo|z\.?\s?s\.?|gmbh|ltd\.?|inc\.?|sp\.?\s?z\s?o\.?\s?o\.?)(?!\w)",
    re.IGNORECASE,
)


def strip_accents(text: str) -> str:
    norm = unicodedata.normalize("NFKD", text or "")
    return "".join(c for c in norm if not unicodedata.combining(c))


def norm_name(name: str) -> str:
    """Název firmy na porovnatelný tvar: bez právní formy, diakritiky, interpunkce."""
    bare = _LEGAL_FORM.sub(" ", (name or "").lower())
    return re.sub(r"[\W_]+", "", strip_accents(bare))


def names_match(a: str, b: str) -> bool:
    """Jde o tutéž firmu? (diakritika, právní forma, zkrácení nevadí)"""
    na, nb = norm_name(a), norm_name(b)
    if not na or not nb:
        return False
    return na == nb or na in nb or nb in na


def account_key(value) -> str:
    """Tuzemský účet i CZ IBAN na jeden tvar ``[předčíslí-]číslo/banka``."""
    text = re.sub(r"\s", "", str(value or "")).upper()
    if not text:
        return ""
    if text.startswith("CZ") and len(text) == 24 and text[2:].isdigit():
        prefix, number = text[8:14].lstrip("0"), text[14:].lstrip("0")
        return f"{prefix}-{number}/{text[4:8]}" if prefix else f"{number}/{text[4:8]}"
    m = re.fullmatch(r"(?:(\d{1,6})-)?(\d{1,10})/(\d{4})", text)
    if not m:
        return text
    prefix = (m.group(1) or "").lstrip("0")
    number = m.group(2).lstrip("0")
    return f"{prefix}-{number}/{m.group(3)}" if prefix else f"{number}/{m.group(3)}"


def _digits(value) -> str:
    return re.sub(r"\D", "", str(value or ""))


def _value(inv, name) -> str:
    f = getattr(inv, name)
    return str(f.value) if f.is_present else ""


# --- Automatické stržení -------------------------------------------------------

_AUTO_CHARGE = (
    "automaticky strzen", "automatically charged", "charged automatically",
    "automatically debited", "will be charged to your", "bude strzena z",
    "strhneme z vasi karty", "uhrazeno kartou", "zaplaceno kartou", "paid by card",
)
# Věta s podmínkou („pokud máte nastavenou platbu kartou…") se nepočítá.
_AUTO_CHARGE_VETO = (
    "pokud", "jestli", "v pripade", "doporuc", "muzete",
    "if ", "unless", "recommend", "you can",
)


def says_auto_charge(text: str) -> bool:
    """Říká doklad, že se částka strhne/strhla sama (karta, inkaso)?"""
    flat = " ".join(strip_accents(text or "").lower().split())
    for sentence in re.split(r"[.!?]\s", flat):
        if (any(n in sentence for n in _AUTO_CHARGE)
                and not any(v in sentence for v in _AUTO_CHARGE_VETO)):
            return True
    return False


# --- Vlastní identita ------------------------------------------------------------

@dataclass(frozen=True)
class OwnIdentity:
    """Kdo jsme „my" — odběratel na přijatých dokladech.

    ``icos`` a ``accounts`` se normalizují (účty na :func:`account_key`),
    takže volající může předat, co má v databázi.
    """

    icos: frozenset = field(default_factory=frozenset)
    names: tuple = ()
    accounts: frozenset = field(default_factory=frozenset)

    @classmethod
    def build(cls, icos=(), names=(), accounts=()) -> "OwnIdentity":
        return cls(
            icos=frozenset(V.normalize_ico(i) for i in icos if _digits(i)),
            names=tuple(n for n in names if (n or "").strip()),
            accounts=frozenset(account_key(a) for a in accounts if account_key(a)),
        )

    def __bool__(self) -> bool:
        return bool(self.icos or self.names)

    def is_own_ico(self, ico) -> bool:
        return bool(_digits(ico)) and V.normalize_ico(_digits(ico)) in self.icos

    def is_own_name(self, name) -> bool:
        return any(names_match(own, name) for own in self.names)

    def is_own_account(self, value) -> bool:
        return bool(account_key(value)) and account_key(value) in self.accounts


def supplier_looks_like_us(inv, own: OwnIdentity) -> bool:
    """Vytěžený „dodavatel" jsme my: naše IČO, nebo bez IČO a náš název."""
    if not own:
        return False
    ico = _value(inv, "supplier_ico")
    if ico:
        return own.is_own_ico(ico)
    name = _value(inv, "supplier_name")
    return bool(name) and own.is_own_name(name)


def other_supplier_ico(text: str, own: OwnIdentity) -> str:
    """Skutečný dodavatel v textu, když vyšlo naše IČO. Prázdné = není.

    Napřed IČO s popiskem (i v patičce), bez těch, která doklad označuje
    za odběratelova; teprve pak holá osmimístná čísla s platnou kontrolní
    číslicí. Pořadí je důležité — kontrolním součtem projde zhruba desetina
    náhodných čísel (TID terminálu, číslo objednávky).
    """
    from .heuristics import customer_icos, labeled_icos

    text = text or ""
    for ico in labeled_icos(text):
        if not own.is_own_ico(ico) and V.valid_ico(ico):
            return ico
    foreign = customer_icos(text)
    for m in re.finditer(r"(?<!\d)\d{8}(?!\d)", text):
        ico = m.group()
        if not own.is_own_ico(ico) and ico not in foreign and V.valid_ico(ico):
            return ico
    return ""


def _labeled(text: str) -> list[str]:
    from .heuristics import labeled_icos

    return labeled_icos(text or "")


def take_supplier_from(inv, other, own: OwnIdentity) -> bool:
    """Převezme dodavatele z jiného čtení (obrázku) — jen jiného než nás
    a s platným IČO. Zbytek identity z textu patřil odběrateli: pryč s ním."""
    ico = _digits(_value(other, "supplier_ico"))
    if not ico or own.is_own_ico(ico) or not V.valid_ico(ico):
        return False
    for name in SUPPLIER_FIELDS:
        f = getattr(other, name)
        if f.is_present:
            setattr(inv, name, f)
        elif name in ("supplier_name", "supplier_dic"):
            setattr(inv, name, Field())
    return True


SUPPLIER_IS_US = (
    "Jako dodavatel vyšla vaše vlastní firma a jiný dodavatel se na dokladu "
    "najít nepodařil. Je to vaše vydaná faktura? Jinak doplňte dodavatele "
    "ručně – bývá v patičce dokladu."
)


def fix_own_identity(result, own: OwnIdentity, *, read_images=None,
                     name_lookup=None) -> tuple[list[str], bool]:
    """Opraví dodavatele, který vyšel jako my. ``(varování, pořád_jsme_my)``.

    Nejdřív jiné IČO v textu (+ název z rejstříku přes ``name_lookup``),
    pak dodavatel z obrázku (``read_images`` vrátí :class:`ExtractedInvoice`
    z vision modelu, nebo None). Když jiný dodavatel není, ``True`` — doklad
    je možná naše vydaná faktura a má to vidět člověk.
    """
    inv = result.invoice
    if not own or not supplier_looks_like_us(inv, own):
        return [], False

    other = other_supplier_ico(result.raw_text or "", own)
    from .foreign import foreign_supplier_name, supplier_vat_id

    # Zahraniční dodavatel (v0.17.0): DIČ s popiskem je jistější než osm číslic,
    # které jen shodou náhod projdou kontrolou IČO (telefon, REGON, objednávka).
    vat_id = supplier_vat_id(result.raw_text or "", own.icos)
    if vat_id and (not other or other not in _labeled(result.raw_text)):
        name = foreign_supplier_name(result.raw_text or "", own.names)
        inv.supplier_ico = Field()
        inv.supplier_dic = Field(vat_id, 0.6, "heuristic", vat_id)
        if own.is_own_name(_value(inv, "supplier_name")):
            inv.supplier_name = Field(name, 0.5, "heuristic", name) if name else Field()
        return [
            f"Jako dodavatel vyšla vaše vlastní firma (odběratel) – opraveno na zahraničního "
            f"dodavatele s DIČ {vat_id}. Zkontrolujte."
        ], False
    if other:
        name = ""
        if name_lookup is not None:
            try:
                name = name_lookup(other) or ""
            except Exception:
                name = ""
        inv.supplier_ico = Field(other, 0.6, "heuristic", other)
        inv.supplier_name = Field(name, 0.7, "registry") if name else Field()
        inv.supplier_dic = Field()
        return [
            f"Jako dodavatel vyšla vaše vlastní firma (odběratel) – opraveno na IČO "
            f"z dokladu: {other}{f' ({name})' if name else ''}. Zkontrolujte."
        ], False

    if read_images is not None:
        try:
            from_image = read_images()
        except Exception:
            logger.warning("Dodavatele se z obrázku přečíst nepodařilo.", exc_info=True)
            from_image = None
        if from_image is not None and take_supplier_from(inv, from_image, own):
            return [
                "Jako dodavatel vyšla vaše vlastní firma (odběratel) – dodavatel "
                "převzat z obrázku dokladu (bývá v patičce). Zkontrolujte."
            ], False
    return [], True


def clear_own_details(inv, own: OwnIdentity) -> list[str]:
    """Naše DIČ a naše účty vytěžené jako dodavatelovy — pryč s nimi.

    Náš účet jako účet dodavatele by poslal peníze nám samým; naše DIČ by
    v křížové kontrole IČO × DIČ dělalo falešný poplach.
    """
    if not own:
        return []
    warnings = []
    dic = _value(inv, "supplier_dic")
    if dic and own.is_own_ico(_digits(dic)):
        inv.supplier_dic = Field()
        warnings.append("Jako DIČ dodavatele vyšlo vaše vlastní – vymazáno.")
    for name, label in (("supplier_account", "Účet"), ("supplier_iban", "IBAN")):
        value = _value(inv, name)
        if value and own.is_own_account(value):
            setattr(inv, name, Field())
            warnings.append(
                f"{label} dodavatele „{value}“ je váš vlastní účet – chybné "
                "vytěžení, pole vyprázdněno.")
    return warnings


# --- Účet z obrázku ----------------------------------------------------------------

def drop_invented_account(inv) -> list[str]:
    """Účet z OBRÁZKU, který nemůže existovat (kontrolní číslice), zahodit.

    Skutečný tuzemský účet kontrolní číslici splní vždy, vymyšlený vzor skoro
    nikdy. Týká se jen hodnoty z obrázku — z textu, QR a ISDOCu se nesahá.
    """
    f = inv.supplier_account
    if not f.is_present or "vision" not in (f.source or ""):
        return []
    if V.valid_cz_account(str(f.value)):
        return []
    inv.supplier_account = Field()
    return [
        f"Číslo účtu „{f.value}“ přečtené z obrázku nemůže existovat (nesedí "
        "kontrolní číslice) – zahozeno. Má-li se platit převodem, doplňte ho ručně."
    ]


# Formulace převzatá z HUBu, kde se vision model ukázal na znění extrémně
# citlivý: dlouhé schéma vracelo účet z jiné faktury, dovětek „když tam není,
# napiš nenalezeno" zase „nenalezeno" i tam, kde účet byl. Krátké a přímé
# otázky čtou správně.
ACCOUNT_SYSTEM = (
    "Odpovídej stručně, jen požadovaný údaj. "
    'Odpověď vrať jako JSON ve tvaru {"ucet": "..."}.'
)
ACCOUNT_QUESTIONS = (
    "Jaké je číslo bankovního účtu dodavatele na této faktuře? "
    "Odpověz POUZE číslo účtu ve tvaru cislo/kodbanky.",
    "Na jaký bankovní účet se má tato faktura zaplatit? "
    "Odpověz POUZE číslo účtu ve tvaru cislo/kodbanky.",
)
_ACCOUNT_RE = re.compile(r"\d{1,6}-?\d{2,10}/\d{4}")


def account_from_answer(answer) -> str:
    if isinstance(answer, dict):
        answer = " ".join(str(v) for v in answer.values())
    m = _ACCOUNT_RE.search(str(answer or "").replace(" ", ""))
    return m.group(0) if m else ""


def should_ask_account(result) -> bool:
    """Má smysl se na účet doptávat? Jen kde účet na dokladu být má.

    Doklad má VS nebo splatnost, není placený hotově ani uhrazený zálohou
    a dodavatel si částku nestrhává sám. Paragony tak na zbytečné dotazy
    do AI nechodí.
    """
    inv = result.invoice
    if inv.supplier_account.is_present or inv.supplier_iban.is_present:
        return False
    if inv.payment_in_cash or inv.fully_paid:
        return False
    if not (inv.variable_symbol.is_present or inv.due_date.is_present):
        return False
    return not says_auto_charge(result.raw_text or "")


def ask_account(provider, images: list[bytes]) -> tuple[str, list[str]]:
    """Dvě různě formulované otázky na účet; bere se jen shoda a platný účet.

    ``provider`` je :class:`~uctokit.invoices.llm.base.LLMProvider` s vision.
    Vrací ``(účet nebo "", varování)``. Špatný účet = platba cizímu, proto
    radši nic než nejistá hodnota.
    """
    answers = []
    for question in ACCOUNT_QUESTIONS:
        try:
            answer = provider.complete_json(system=ACCOUNT_SYSTEM, user=question, images=images)
        except Exception:
            logger.warning("Cílený dotaz na číslo účtu selhal.", exc_info=True)
            return "", []
        answers.append(account_from_answer(answer))
    if answers[0] and answers[0] == answers[1] and V.valid_cz_account(answers[0]):
        return answers[0], ["Číslo účtu doplněno z obrázku dokladu (dva dotazy se shodly) – zkontrolujte."]
    return "", ["Číslo účtu se z dokladu nepodařilo spolehlivě přečíst – doplňte ho ručně."]


# --- Pojistka proti zhoršení -----------------------------------------------------

def degraded(old_method: str, old_confidence: float, new_result) -> str:
    """Dopadlo opakované vytěžení hůř, protože mu vypadl krok? ``""`` = ne.

    Poznávací znak výpadku KROKU není nižší jistota sama o sobě (ta legitimně
    klesne, když nové pravidlo zahodí vymyšlené pole), ale ZTRACENÝ ZDROJ:
    stejný soubor musí projít stejnými kroky, takže když z metody zmizel
    ``llm`` nebo ``vision`` A výsledek je horší, krok selhal (HUB, nález
    27. 8. 2026: výpadek AI brány při hromadné přeanalýze smazal dodavatele
    u celé fronty). Vrací text pro člověka.
    """
    old_sources = set((old_method or "").split("+")) - {""}
    new_sources = set((getattr(new_result, "method", "") or "").split("+")) - {""}
    lost = old_sources - new_sources
    new_confidence = getattr(new_result, "overall_confidence", 0) or 0
    if not old_confidence or not lost or new_confidence >= old_confidence:
        return ""
    return (
        f"Nové vytěžení dopadlo hůř (chyběl krok {'+'.join(sorted(lost))}, jistota "
        f"{new_confidence:.0%} < {old_confidence:.0%}) – ponechán původní výsledek. "
        "Nejspíš výpadek AI; zkuste to později."
    )
