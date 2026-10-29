"""Měření přesnosti vytěžování po polích a typech vstupů (eval/README.md).

    python eval/mereni.py --uctokit <kořen zdrojáku> --rezim bez_ai|ai_sim \
        [--korpus eval/out/korpus] [--out vysledek.json] [--procesu 4]

``--uctokit`` je složka, ve které leží balík ``uctokit`` — tak se dají
změřit dvě verze vedle sebe (rozbalený tag a pracovní strom).

Každé pole dokladu skončí jako ``ok`` (správně, včetně „správně prázdné"),
``chybi`` (nevytěženo) nebo ``spatne`` (vytěžena JINÁ hodnota). ``spatne`` je
horší než ``chybi``: prázdné pole člověk doplní, špatné přehlédne — a u účtu
to znamená platbu cizímu.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import unicodedata
from collections import defaultdict
from dataclasses import fields as dc_fields
from multiprocessing import Pool
from pathlib import Path

POLE = ("supplier_name", "supplier_ico", "supplier_dic", "ucet", "variable_symbol",
        "invoice_number", "total_amount", "issue_date", "taxable_date", "due_date")
POPISY = {"supplier_name": "dodavatel", "supplier_ico": "IČO", "supplier_dic": "DIČ",
          "ucet": "účet/IBAN", "variable_symbol": "VS", "invoice_number": "č. dokladu",
          "total_amount": "částka", "issue_date": "vystaveno", "taxable_date": "DUZP",
          "due_date": "splatnost"}

_FORMA = re.compile(r"\b(s\.?\s?r\.?\s?o\.?|spol\.?(\s?s\s?r\.?\s?o\.?)?|a\.?\s?s\.?|v\.?o\.?s\.?|k\.?s\.?)",
                    re.IGNORECASE)


def _jmeno(n: str) -> str:
    n = "".join(c for c in unicodedata.normalize("NFKD", n or "") if not unicodedata.combining(c))
    return re.sub(r"\W", "", _FORMA.sub(" ", n.lower()))


def _klic_uctu(ucet: str, iban: str) -> str:
    ucet = re.sub(r"\s", "", ucet or "")
    iban = re.sub(r"\s", "", iban or "").upper()
    if not ucet and iban.startswith("CZ") and len(iban) == 24:
        predcisli, cislo = iban[8:14].lstrip("0"), iban[14:].lstrip("0")
        ucet = f"{predcisli + '-' if predcisli else ''}{cislo}/{iban[4:8]}"
    m = re.fullmatch(r"(?:(\d{1,6})-)?(\d{1,10})/(\d{4})", ucet)
    if not m:
        return ucet or iban
    predcisli = (m.group(1) or "").lstrip("0")
    return f"{predcisli + '-' if predcisli else ''}{m.group(2).lstrip('0')}/{m.group(3)}"


def _hodnota(inv, pole):
    if pole == "ucet":
        u = inv.supplier_account.value if inv.supplier_account.is_present else ""
        i = inv.supplier_iban.value if inv.supplier_iban.is_present else ""
        return _klic_uctu(str(u or ""), str(i or "")) if (u or i) else ""
    f = getattr(inv, pole)
    if not f.is_present:
        return ""
    v = f.value
    if pole == "total_amount":
        return f"{v:.2f}"
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


def porovnej(pole, vytezeno: str, pravda: dict) -> str:
    if pole == "ucet":
        cil = _klic_uctu(pravda.get("supplier_account", ""), pravda.get("supplier_iban", ""))
    else:
        cil = str(pravda.get(pole) or "")
    if pole in ("supplier_ico",):
        cil, vytezeno = re.sub(r"\D", "", cil).zfill(8) if cil else "", \
            re.sub(r"\D", "", vytezeno).zfill(8) if vytezeno else ""
    if pole == "supplier_name":
        cil, vytezeno = _jmeno(cil), _jmeno(vytezeno)
    if pole in ("supplier_dic", "invoice_number", "variable_symbol"):
        cil, vytezeno = re.sub(r"\s", "", cil).upper(), re.sub(r"\s", "", vytezeno).upper()
    if pole == "total_amount" and cil:
        cil = f"{float(cil):.2f}"
    if not vytezeno:
        return "ok" if not cil else "chybi"
    return "ok" if vytezeno == cil else "spatne"


# --- Běh ----------------------------------------------------------------------

_ARGS = {}
# Odběratel na všech dokladech korpusu („my") — eval/korpus.py.
NASE_ICO = "12345679"
NAS_NAZEV = "Stavby Vymyšlené s.r.o."


def _init(args):
    _ARGS.update(args)
    sys.path.insert(0, args["uctokit"])
    sys.path.insert(1, str(Path(__file__).parent))


def _cisty_pdf(korpus: Path, pripad: dict) -> bytes | None:
    if pripad["vstup"].startswith("foto"):
        return None
    cisty = korpus / f"{pripad['faktura']}_text.pdf"
    if cisty.exists():
        return cisty.read_bytes()
    return (korpus / pripad["soubor"]).read_bytes()


def jeden(pripad: dict) -> dict:
    from uctokit.invoices import ExtractionConfig, SourceDocument, extract
    from uctokit.invoices.llm.base import LLMInvoiceExtractor

    korpus = Path(_ARGS["korpus"])
    cesta = Path(pripad["soubor"]) if Path(pripad["soubor"]).is_absolute() else korpus / pripad["soubor"]
    obsah = cesta.read_bytes()
    doc = SourceDocument(content=obsah, filename=cesta.name)

    nastaveni = {"enable_llm": _ARGS["rezim"] != "bez_ai", "enable_ocr": True}
    znama = {f.name for f in dc_fields(ExtractionConfig)}
    nova_verze = "own_identity" in znama
    # Novější verze: v měření se na opakování nečeká.
    if "vision_retry_delay" in znama:
        nastaveni["vision_retry_delay"] = 0.0
    if _ARGS["vrstva"] == "stavis" and nova_verze:
        # Tak, jak uctokit volá stavis od v0.13.0: vlastní identita
        # (odběratel korpusu) a doptání chybějícího účtu.
        from uctokit.invoices.guards import OwnIdentity

        nastaveni["own_identity"] = OwnIdentity.build(
            icos=[NASE_ICO], names=[NAS_NAZEV])
        nastaveni["ask_missing_account"] = True
    config = ExtractionConfig(**nastaveni)

    llm, model = None, None
    if _ARGS["rezim"] == "ai_sim":
        from simulace import SimulovanyModel

        model = SimulovanyModel(pripad, _cisty_pdf(korpus, pripad))
        llm = LLMInvoiceExtractor(model)
    zacatek = time.time()
    try:
        vysledek = extract(doc, config, llm=llm)
        if _ARGS["vrstva"] == "stavis" and not nova_verze:
            # Stará verze: ochrany dělal stavis sám (doklady/ochrany.py).
            from ochrany_v012 import aplikuj

            aplikuj(vysledek, obsah, cesta.name, nase_ica={NASE_ICO}, poskytovatel=model)
        chyba = ""
    except Exception as exc:  # pád pipeline je taky výsledek měření
        vysledek, chyba = None, f"{type(exc).__name__}: {exc}"
    doba = time.time() - zacatek

    radek = {"soubor": pripad["soubor"], "vstup": pripad["vstup"], "sablona": pripad.get("sablona", ""),
             "doba": round(doba, 2), "chyba": chyba, "pole": {}, "hodnoty": {}}
    if vysledek is not None:
        radek["metoda"] = vysledek.method
        radek["jistota"] = vysledek.overall_confidence
        radek["varovani"] = len(vysledek.warnings)
        radek["text_znaku"] = len(vysledek.raw_text or "")
        for pole in POLE:
            if pole not in pripad["pravda"] and pole != "ucet":
                continue
            v = _hodnota(vysledek.invoice, pole)
            radek["hodnoty"][pole] = v
            radek["pole"][pole] = porovnej(pole, v, pripad["pravda"])
    if model is not None:
        radek["volani"] = model.volani
    return radek


def souhrn(radky: list[dict]) -> dict:
    """{vstup: {pole: {ok, chybi, spatne}}} + řádek „vše"."""
    tab = defaultdict(lambda: defaultdict(lambda: defaultdict(int)))
    for r in radky:
        for skupina in (r["vstup"], "vše"):
            for pole, stav in r["pole"].items():
                tab[skupina][pole][stav] += 1
            if r["chyba"]:
                tab[skupina]["_pad"]["spatne"] += 1
    return json.loads(json.dumps(tab))


def tabulka(souhrny: dict[str, dict], poradi_vstupu) -> str:
    """Markdown: řádek = vstup, sloupec = pole, buňka „před → po" v % správně."""
    verze = list(souhrny)
    radky = ["| vstup | " + " | ".join(POPISY[p] for p in POLE) + " | celkem |",
             "|---|" + "---|" * (len(POLE) + 1)]

    def pct(d):
        n = sum(d.values()) if d else 0
        return (100 * d.get("ok", 0) / n) if n else None

    for vstup in poradi_vstupu:
        bunky = []
        for pole in POLE + ("_vse",):
            hodnoty = []
            for v in verze:
                skup = souhrny[v].get(vstup, {})
                if pole == "_vse":
                    d = defaultdict(int)
                    for p, x in skup.items():
                        if p.startswith("_"):
                            continue
                        for k, n in x.items():
                            d[k] += n
                else:
                    d = skup.get(pole, {})
                p = pct(d)
                spatne = d.get("spatne", 0) if d else 0
                hodnoty.append("–" if p is None else f"{p:.0f}" + (f"<sup>{spatne}✗</sup>" if spatne else ""))
            bunky.append(" → ".join(hodnoty))
        radky.append(f"| {vstup} | " + " | ".join(bunky) + " |")
    return "\n".join(radky)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--uctokit", required=True)
    ap.add_argument("--rezim", choices=("bez_ai", "ai_sim"), default="bez_ai")
    ap.add_argument("--korpus", default="eval/out/korpus")
    ap.add_argument("--pravda", default="", help="jiný seznam případů (JSON) než korpus/pravda.json")
    ap.add_argument("--out", default="")
    ap.add_argument("--procesu", type=int, default=4)
    ap.add_argument("--vrstva", choices=("uctokit", "stavis"), default="stavis",
                    help="stavis = uctokit + ochrany tak, jak je volá stavis")
    ap.add_argument("--jen", default="", help="regex na název souboru")
    a = ap.parse_args()

    pripady = json.loads(Path(a.pravda or Path(a.korpus) / "pravda.json").read_text())
    if a.jen:
        pripady = [p for p in pripady if re.search(a.jen, p["soubor"])]
    args = {"uctokit": str(Path(a.uctokit).resolve()), "rezim": a.rezim, "korpus": a.korpus,
            "vrstva": a.vrstva}
    with Pool(a.procesu, initializer=_init, initargs=(args,)) as pool:
        radky = pool.map(jeden, pripady, chunksize=1)
    vystup = {"rezim": a.rezim, "uctokit": args["uctokit"], "radky": radky, "souhrn": souhrn(radky)}
    if a.out:
        Path(a.out).write_text(json.dumps(vystup, ensure_ascii=False, indent=1))
    s = vystup["souhrn"]["vše"]
    ok = sum(d.get("ok", 0) for p, d in s.items() if not p.startswith("_"))
    n = sum(sum(d.values()) for p, d in s.items() if not p.startswith("_"))
    spatne = sum(d.get("spatne", 0) for p, d in s.items() if not p.startswith("_"))
    print(f"{a.rezim}: {ok}/{n} polí správně ({100 * ok / max(n, 1):.1f} %), špatně {spatne}, "
          f"doba {sum(r['doba'] for r in radky):.0f} s")


if __name__ == "__main__":
    main()
