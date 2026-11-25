"""Paměť dodavatelů: co víme z dříve schválených dokladů (v0.13.0).

Převzato z HUBu (``risk.reconcile_with_known_supplier``,
``boost_known_supplier``). Aplikace si dodavatele drží ve své databázi;
sem je předá jako :class:`KnownSupplier` přes vyhledávací funkci.

* Dodavatel se pozná podle **platného IČO**, a když to nejde (IČO
  nevytěžené nebo špatně přečtené ze skenu), **podle účtu** z historie.
* U známého dodavatele se upřednostní uložené IČO a název (rozdíl se
  zapíše jako upozornění), chybějící DIČ se doplní.
* Účet ani částka se NEPŘEPISUJÍ — změnu účtu hlídá aplikace jako riziko
  (může jít o podvrženou fakturu).
* Pole, která s pamětí sedí, jsou jistá bez ohledu na to, jak čitelný byl
  sken — jistota se jim zvedne (HUB: šest faktur jednoho dodavatele svítilo
  „ke kontrole" jen proto, že model četl název a IČO z papíru).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from . import validators as V
from .guards import account_key, names_match
from .types import ExtractedInvoice, Field

# Ne 1,0: člověk má pořád vidět, že je to odvozené, ne přečtené.
KNOWN_SUPPLIER_CONFIDENCE = 0.97
SOURCE_MEMORY = "memory"


@dataclass(frozen=True)
class KnownSupplier:
    ico: str
    name: str = ""
    dic: str = ""
    accounts: tuple = ()


# lookup(ico, account_key) -> KnownSupplier | None. Jedno z nich může být "".
# U zahraničního dodavatele přijde místo IČO jeho DIČ („PL1111111111“).
SupplierLookup = Callable[[str, str], "KnownSupplier | None"]


def _norm_dic(value) -> str:
    return "".join(str(value or "").split()).upper()


def find_known(inv: ExtractedInvoice, lookup: SupplierLookup) -> KnownSupplier | None:
    """Známý dodavatel podle platného IČO, jinak podle účtu (IBAN i tuzemský)."""
    ico = V.normalize_ico(str(inv.supplier_ico.value)) if inv.supplier_ico.is_present else ""
    if ico and V.valid_ico(ico):
        known = lookup(ico, "")
        if known is not None:
            return known
    # Zahraniční dodavatel IČO nemá – pozná se podle DIČ (v0.17.0).
    dic = _norm_dic(inv.supplier_dic.value)
    if inv.foreign_supplier and dic:
        known = lookup(dic, "")
        if known is not None:
            return known
    for name in ("supplier_account", "supplier_iban"):
        f = getattr(inv, name)
        if f.is_present:
            known = lookup("", account_key(f.value))
            if known is not None:
                return known
    return None


def reconcile_with_known(inv: ExtractedInvoice, known: KnownSupplier | None) -> dict:
    """Sladí vytěžené s pamětí (na místě). Vrací ``{"warnings", "known"}``.

    ``known`` = pole, která s pamětí sedí (a dostala vyšší jistotu).
    """
    out = {"warnings": [], "known": []}
    if known is None:
        return out
    ico = V.normalize_ico(str(inv.supplier_ico.value)) if inv.supplier_ico.is_present else ""
    stored_ico = V.normalize_ico(known.ico) if known.ico else ""

    if stored_ico and ico and stored_ico != ico:
        out["warnings"].append(
            f"Vytěžené IČO '{ico}' se liší od uloženého '{stored_ico}' "
            f"(dodavatel schválený dříve, poznaný podle účtu) — použito uložené.")
        inv.supplier_ico = Field(stored_ico, KNOWN_SUPPLIER_CONFIDENCE, SOURCE_MEMORY, ico)
    elif stored_ico and not ico:
        inv.supplier_ico = Field(stored_ico, KNOWN_SUPPLIER_CONFIDENCE, SOURCE_MEMORY)
        out["warnings"].append(f"IČO doplněno z paměti dodavatele: '{stored_ico}'.")

    name = str(inv.supplier_name.value or "") if inv.supplier_name.is_present else ""
    if known.name and name and not names_match(known.name, name):
        out["warnings"].append(
            f"Vytěžený název '{name}' se liší od uloženého '{known.name}' — použit uložený.")
        inv.supplier_name = Field(known.name, KNOWN_SUPPLIER_CONFIDENCE, SOURCE_MEMORY, name)
    elif known.name and not name:
        inv.supplier_name = Field(known.name, KNOWN_SUPPLIER_CONFIDENCE, SOURCE_MEMORY)

    stored_dic = _norm_dic(known.dic)
    if stored_dic and not inv.supplier_dic.is_present:
        inv.supplier_dic = Field(stored_dic, KNOWN_SUPPLIER_CONFIDENCE, SOURCE_MEMORY)
        out["warnings"].append(f"DIČ doplněno z paměti dodavatele: '{stored_dic}'.")

    matching = []
    if stored_ico and inv.supplier_ico.is_present and \
            V.normalize_ico(str(inv.supplier_ico.value)) == stored_ico:
        matching.append("supplier_ico")
    if known.name and inv.supplier_name.is_present and \
            names_match(known.name, str(inv.supplier_name.value)):
        matching.append("supplier_name")
    if stored_dic and _norm_dic(inv.supplier_dic.value) == stored_dic:
        matching.append("supplier_dic")
    known_accounts = {account_key(a) for a in known.accounts}
    for name in ("supplier_account", "supplier_iban"):
        f = getattr(inv, name)
        if f.is_present and account_key(f.value) in known_accounts:
            matching.append(name)
    for name in matching:
        f = getattr(inv, name)
        f.confidence = max(f.confidence, KNOWN_SUPPLIER_CONFIDENCE)
    out["known"] = matching
    return out


def boost_known_supplier(confidences: dict, known) -> dict:
    """Zvedne jistotu polí (slovník), která sedí s pamětí dodavatele."""
    out = dict(confidences or {})
    for name in known or ():
        out[name] = max(float(out.get(name) or 0.0), KNOWN_SUPPLIER_CONFIDENCE)
    return out
