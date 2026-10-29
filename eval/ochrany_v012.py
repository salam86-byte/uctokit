"""Emulace ochran stavisu 0.5.1 (``doklady/ochrany.py``) nad uctokitem v0.12.0.

Stavis do 0.5.1 pouštěl nad výsledkem uctokitu vlastní port ochran z HUBu
(dodavatel jsme my, výmaz našeho DIČ/účtu, zahození vymyšleného účtu,
dvojí dotaz na účet). Aby srovnání „stavis před / po" bylo férové, eval
pro starou verzi pustí totéž — bez Djanga, se stejnými pravidly.
"""

from __future__ import annotations

import re

_UCET_SYSTEM = ("Odpovídej stručně, jen požadovaný údaj. "
                'Odpověď vrať jako JSON ve tvaru {"ucet": "..."}.')
_UCET_OTAZKY = (
    "Jaké je číslo bankovního účtu dodavatele na této faktuře? "
    "Odpověz POUZE číslo účtu ve tvaru cislo/kodbanky.",
    "Na jaký bankovní účet se má tato faktura zaplatit? "
    "Odpověz POUZE číslo účtu ve tvaru cislo/kodbanky.",
)


def aplikuj(vysledek, obsah: bytes, nazev: str, *, nase_ica: set, poskytovatel) -> None:
    from uctokit.invoices import SourceDocument, pdf_text
    from uctokit.invoices.heuristics import customer_icos, labeled_icos
    from uctokit.invoices.llm.base import LLMInvoiceExtractor
    from uctokit.invoices.scoring import overall_confidence
    from uctokit.invoices.types import Field
    from uctokit.invoices.validators import valid_cz_account, valid_ico

    f = vysledek.invoice
    cache = []

    def obrazky():
        if not cache:
            doc = SourceDocument(content=obsah, filename=nazev)
            if doc.looks_like_image:
                cache.append([obsah])
            else:
                cache.append(pdf_text.render_page_images(obsah, max_pages=2))
        return cache[0]

    ico = re.sub(r"\D", "", str(f.supplier_ico.value or "")) if f.supplier_ico.is_present else ""
    if ico and ico in nase_ica:
        text = vysledek.raw_text or ""
        jiny = next((i for i in labeled_icos(text) if i not in nase_ica and valid_ico(i)), "")
        if not jiny:
            cizi = customer_icos(text)
            jiny = next((m for m in re.findall(r"\b\d{8}\b", text)
                         if m not in nase_ica and m not in cizi and valid_ico(m)), "")
        if jiny:
            f.supplier_ico = Field(jiny, 0.6, "heuristic", jiny)
            f.supplier_name = Field()
            f.supplier_dic = Field()
        elif poskytovatel is not None and obrazky():
            try:
                z = LLMInvoiceExtractor(poskytovatel).from_images(obrazky())
                zi = re.sub(r"\D", "", str(z.supplier_ico.value or ""))
                if zi and zi not in nase_ica and valid_ico(zi):
                    for pole in ("supplier_name", "supplier_ico", "supplier_dic",
                                 "supplier_iban", "supplier_account"):
                        h = getattr(z, pole)
                        if h.is_present:
                            setattr(f, pole, h)
                        elif pole in ("supplier_name", "supplier_dic"):
                            setattr(f, pole, Field())
            except Exception:
                pass
    dic = str(f.supplier_dic.value or "") if f.supplier_dic.is_present else ""
    if dic and re.sub(r"\D", "", dic) in nase_ica:
        f.supplier_dic = Field()
    u = f.supplier_account
    if u.is_present and "vision" in (u.source or "") and not valid_cz_account(str(u.value)):
        f.supplier_account = Field()
    if (poskytovatel is not None and not f.supplier_account.is_present
            and not f.supplier_iban.is_present and not f.payment_in_cash
            and (f.variable_symbol.is_present or f.due_date.is_present) and obrazky()):
        odpovedi = []
        for otazka in _UCET_OTAZKY:
            try:
                o = poskytovatel.complete_json(system=_UCET_SYSTEM, user=otazka, images=obrazky())
            except Exception:
                odpovedi = []
                break
            o = " ".join(str(v) for v in o.values()) if isinstance(o, dict) else str(o)
            m = re.search(r"\d{1,6}-?\d{2,10}/\d{4}", o.replace(" ", ""))
            odpovedi.append(m.group(0) if m else "")
        if len(odpovedi) == 2 and odpovedi[0] and odpovedi[0] == odpovedi[1] \
                and valid_cz_account(odpovedi[0]):
            f.supplier_account = Field(odpovedi[0], 0.7, "vision", odpovedi[0])
    vysledek.overall_confidence = overall_confidence(f)
