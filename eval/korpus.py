"""Syntetický korpus pro měření vytěžování (eval/README.md).

Všechno je VYMYŠLENÉ: firmy, IČO, účty i částky generuje seedovaný náhodný
generátor, IČO a účty jen tak, aby prošly kontrolním součtem (mod 11 / 97).
Do gitu jde jen tenhle generátor, ne vyrobené soubory (eval/out/).

Z každé faktury vznikne víc VSTUPŮ — stejný obsah, jiná cesta pipeline:

    text        PDF s textovou vrstvou (z účetního programu)
    sken        rasterizované PDF bez textu, 200 dpi, lehký šum
    sken_spatny 150 dpi, šum, rozmazání, silná JPEG komprese
    sken_rot90  sken otočený o 90° (podavač vzal papír bokem)
    sken_rot180 sken vzhůru nohama
    sken_sikmo  sken pootočený o pár stupňů
    foto        fotka účtenky z telefonu: EXIF otočení, nízký kontrast, šikmo
    isdoc_v_pdf textové PDF s přiloženým ISDOC (jako dělají účetní programy)
    rozbity_text PDF, jehož textová vrstva nese jen hlavičku (rozbitý font,
                 podpis…) — čísla jsou jen v obrázku

Spuštění (v kontejneru eval/Dockerfile)::

    python eval/korpus.py --out eval/out/korpus
"""

from __future__ import annotations

import argparse
import io
import json
import random
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"
FONT_BOLD = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"

# --- Vymyšlené identity ------------------------------------------------------

_JMENA = ["Dvořák", "Šťastný", "Kubíček", "Ševčík", "Hrubý", "Žáček", "Řezníček",
          "Bělohlávek", "Novotný", "Čermák", "Horák", "Pokorný", "Kříž", "Malý"]
_OBORY = ["Kamenictví", "Elektro", "Stavebniny", "Tesařství", "Instalatérství",
          "Klempířství", "Zámečnictví", "Pila", "Půjčovna lešení", "Doprava",
          "Betonárna", "Izolace", "Okna a dveře", "Střechy"]
_FORMY = ["s.r.o.", "spol. s r.o.", "a.s.", "", "s.r.o."]
_ULICE = ["Lipová", "Na Výsluní", "Průmyslová", "Okružní", "U Pily", "Zahradní",
          "Polní", "Školní", "Nádražní", "K Lomu"]
_MESTA = [("Horní Lhota", "793 01"), ("Dolní Ves", "794 01"), ("Mlýnec", "792 01"),
          ("Kamenná", "788 15"), ("Nové Pole", "783 91"), ("Zálesí", "790 01")]
_BANKY = ["0100", "0300", "0800", "2010", "5500", "6100", "2700"]
_POLOZKY = [("Cement 25 kg", "ks", 189), ("Písek praný 0-4", "t", 640),
            ("Lešení – pronájem", "den", 450), ("Kabel CYKY 3x2,5", "m", 38),
            ("Trubka PPR 20", "m", 29), ("Hranol 100x100", "m", 145),
            ("Doprava", "km", 32), ("Montážní práce", "hod", 590),
            ("Tvárnice 30 P+D", "ks", 96), ("Lepidlo flex", "ks", 312),
            ("Okapový žlab", "m", 210), ("Hydroizolace", "m2", 268)]

# „My" = odběratel na všech dokladech (vymyšlená stavební firma).
ODBERATEL = {
    "nazev": "Stavby Vymyšlené s.r.o.",
    "ulice": "Testovací 1", "mesto": "Pokusov", "psc": "700 00",
}


def ico_s_kontrolou(rng: random.Random) -> str:
    while True:
        zaklad = [rng.randint(0, 9) for _ in range(7)]
        if zaklad[0] == 0:
            continue
        soucet = sum(c * w for c, w in zip(zaklad, (8, 7, 6, 5, 4, 3, 2)))
        kontrola = (11 - soucet % 11) % 10
        return "".join(map(str, zaklad)) + str(kontrola)


_VAHY_UCTU = (6, 3, 7, 9, 10, 5, 8, 4, 2, 1)


def ucet_s_kontrolou(rng: random.Random) -> tuple[str, str]:
    """(tuzemský účet, IBAN) — mod 11 číslo účtu, mod 97 IBAN."""
    while True:
        delka = rng.choice([8, 9, 10])
        cislice = [0] * (10 - delka) + [rng.randint(1, 9)] + [rng.randint(0, 9) for _ in range(delka - 2)]
        soucet = sum(c * w for c, w in zip(cislice, _VAHY_UCTU[:9]))
        posledni = (-soucet) % 11
        if posledni == 10:
            continue
        cislo = "".join(map(str, cislice + [posledni])).lstrip("0")
        banka = rng.choice(_BANKY)
        bban = banka + "000000" + cislo.zfill(10)
        kontrola = 98 - int(bban + "123500") % 97
        return f"{cislo}/{banka}", f"CZ{kontrola:02d}{bban}"


def _iban_mezery(iban: str) -> str:
    return " ".join(iban[i:i + 4] for i in range(0, len(iban), 4))


def _kc(castka: Decimal) -> str:
    cele, des = f"{castka:.2f}".split(".")
    skupiny = []
    while cele:
        skupiny.insert(0, cele[-3:])
        cele = cele[:-3]
    return " ".join(skupiny) + "," + des


def _datum(d: date) -> str:
    return f"{d.day}. {d.month}. {d.year}"


def _r2(x: Decimal) -> Decimal:
    return x.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass
class Faktura:
    klic: str
    sablona: str               # klasicka | paticka | vicestrankova | uctenka
    dodavatel: str
    ulice: str
    mesto: str
    ico: str
    dic: str
    ucet: str
    iban: str
    vs: str
    cislo: str
    vystaveno: date
    duzp: date | None
    splatnost: date | None
    polozky: list = field(default_factory=list)  # (popis, mj, mnozstvi, cena)
    sazby: dict = field(default_factory=dict)    # sazba → (základ, DPH)
    celkem: Decimal = Decimal("0")
    hotove: bool = False

    def pravda(self) -> dict:
        """Správné hodnoty polí (to, co má extrakce vrátit)."""
        return {
            "supplier_name": self.dodavatel,
            "supplier_ico": self.ico,
            "supplier_dic": self.dic,
            "supplier_account": self.ucet,
            "supplier_iban": self.iban,
            "variable_symbol": self.vs,
            "invoice_number": self.cislo,
            "total_amount": f"{self.celkem:.2f}",
            "issue_date": self.vystaveno.isoformat(),
            # Účtenka DUZP netiskne (je to datum prodeje) — „správně" je prázdné:
            # uctokit DUZP, o kterém doklad mlčí, schválně nevrací.
            "taxable_date": self.duzp.isoformat() if self.duzp and self.sablona != "uctenka" else "",
            "due_date": self.splatnost.isoformat() if self.splatnost else "",
        }


def vymysli(rng: random.Random, klic: str, sablona: str) -> Faktura:
    jmeno = rng.choice(_JMENA)
    forma = rng.choice(_FORMY)
    nazev = f"{rng.choice(_OBORY)} {jmeno}" + (f" {forma}" if forma else "")
    ulice = f"{rng.choice(_ULICE)} {rng.randint(1, 999)}"
    mesto, psc = rng.choice(_MESTA)
    ico = ico_s_kontrolou(rng)
    platce = sablona != "uctenka" and rng.random() < 0.85 or sablona == "uctenka"
    dic = f"CZ{ico}" if platce else ""
    hotove = sablona == "uctenka"
    ucet, iban = ("", "") if hotove else ucet_s_kontrolou(rng)
    if not hotove and rng.random() < 0.3:
        iban = ""   # část dokladů nese jen tuzemský účet
    vystaveno = date(2026, rng.randint(1, 9), rng.randint(1, 28))
    rok = vystaveno.year
    cislo = (f"{rok}{rng.randint(1, 999):04d}" if rng.random() < 0.5
             else f"FV-{rok % 100:02d}-{rng.randint(100, 9999)}")
    vs = "" if hotove else "".join(c for c in cislo if c.isdigit())[:10]
    if not hotove and rng.random() < 0.25:
        vs = str(rng.randint(10_000_000, 99_999_999))
    duzp = vystaveno - timedelta(days=rng.choice([0, 0, 0, 3, 7])) if platce else None
    splatnost = None if hotove else vystaveno + timedelta(days=rng.choice([14, 14, 21, 30]))
    n = {"uctenka": rng.randint(2, 5), "vicestrankova": rng.randint(70, 95)}.get(
        sablona, rng.randint(2, 7))
    polozky = []
    for _ in range(n):
        popis, mj, cena = rng.choice(_POLOZKY)
        mnozstvi = rng.randint(1, 40) if mj != "t" else rng.randint(1, 8)
        polozky.append((popis, mj, mnozstvi, Decimal(cena)))
    sazby: dict[int, list] = {}
    for i, (popis, mj, mnozstvi, cena) in enumerate(polozky):
        sazba = 21 if (not platce or i % 4 != 3 or sablona == "uctenka") else 12
        zaklad = _r2(cena * mnozstvi)
        sazby.setdefault(sazba, [Decimal("0"), Decimal("0")])[0] += zaklad
    vysledne = {}
    for sazba, (zaklad, _) in sazby.items():
        dph = _r2(zaklad * sazba / 100) if platce else Decimal("0.00")
        vysledne[sazba] = (zaklad, dph)
    celkem = sum(z + d for z, d in vysledne.values())
    return Faktura(klic, sablona, nazev, ulice, f"{psc} {mesto}", ico, dic, ucet, iban,
                   vs, cislo, vystaveno, duzp, splatnost, polozky, vysledne, celkem, hotove)


# --- Sazba PDF (fpdf2) -------------------------------------------------------

def _pdf():
    from fpdf import FPDF

    pdf = FPDF(format="A4", unit="mm")
    pdf.add_font("DV", "", FONT)
    pdf.add_font("DV", "B", FONT_BOLD)
    pdf.set_auto_page_break(False)
    return pdf


def _blok_odberatele(pdf, x, y, velky=False):
    pdf.set_xy(x, y)
    pdf.set_font("DV", "B", 14 if velky else 10)
    pdf.cell(80, 6, "Odběratel:" if not velky else ODBERATEL["nazev"], new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DV", "", 10)
    radky = ([ODBERATEL["nazev"]] if not velky else []) + [
        ODBERATEL["ulice"], f'{ODBERATEL["psc"]} {ODBERATEL["mesto"]}',
        "IČO: 12345679", "DIČ: CZ12345679"]
    for r in radky:
        pdf.set_x(x)
        pdf.cell(80, 5, r, new_x="LMARGIN", new_y="NEXT")


def _rekapitulace(pdf, f: Faktura, x, y):
    pdf.set_xy(x, y)
    pdf.set_font("DV", "B", 10)
    if f.dic:
        pdf.cell(30, 6, "Sazba"); pdf.cell(35, 6, "Základ", align="R")
        pdf.cell(30, 6, "DPH", align="R"); pdf.cell(35, 6, "Celkem", align="R")
        pdf.ln(6)
        pdf.set_font("DV", "", 10)
        for sazba, (zaklad, dph) in sorted(f.sazby.items(), reverse=True):
            pdf.set_x(x)
            pdf.cell(30, 5, f"{sazba} %"); pdf.cell(35, 5, _kc(zaklad), align="R")
            pdf.cell(30, 5, _kc(dph), align="R"); pdf.cell(35, 5, _kc(zaklad + dph), align="R")
            pdf.ln(5)
    else:
        pdf.set_font("DV", "", 10)
        pdf.cell(130, 5, "Dodavatel není plátcem DPH.")
        pdf.ln(5)
    pdf.ln(2)
    pdf.set_x(x)
    pdf.set_font("DV", "B", 13)
    pdf.cell(80, 8, "Celkem k úhradě:")
    pdf.cell(50, 8, f"{_kc(f.celkem)} Kč", align="R")


def _polozky(pdf, polozky, x, y, do_y=270):
    pdf.set_xy(x, y)
    pdf.set_font("DV", "B", 9)
    for w, t, a in ((80, "Položka", "L"), (20, "Množ.", "R"), (15, "MJ", "L"),
                    (30, "Cena/MJ", "R"), (35, "Celkem", "R")):
        pdf.cell(w, 5, t, align=a)
    pdf.ln(5)
    pdf.set_font("DV", "", 9)
    zbytek = []
    for i, (popis, mj, mnozstvi, cena) in enumerate(polozky):
        if pdf.get_y() > do_y:
            zbytek = polozky[i:]
            break
        pdf.set_x(x)
        pdf.cell(80, 4.5, popis); pdf.cell(20, 4.5, str(mnozstvi), align="R")
        pdf.cell(15, 4.5, mj); pdf.cell(30, 4.5, _kc(cena), align="R")
        pdf.cell(35, 4.5, _kc(cena * mnozstvi), align="R")
        pdf.ln(4.5)
    return zbytek


def _platebni_udaje(pdf, f: Faktura, x, y, styl="klasicka"):
    pdf.set_xy(x, y)
    pdf.set_font("DV", "", 10)
    if styl == "klasicka":
        radky = [("Bankovní účet:", f.ucet)]
        if f.iban:
            radky.append(("IBAN:", _iban_mezery(f.iban)))
        radky += [("Variabilní symbol:", f.vs), ("Datum vystavení:", _datum(f.vystaveno))]
        if f.duzp:
            radky.append(("DUZP:", _datum(f.duzp)))
        radky.append(("Datum splatnosti:", _datum(f.splatnost)))
    else:
        radky = [("Číslo účtu", f.ucet)]
        if f.iban:
            radky.append(("IBAN", f.iban))
        radky += [("Var. symbol", f.vs), ("Vystaveno", _datum(f.vystaveno))]
        if f.duzp:
            radky.append(("Datum uskut. zdan. plnění", _datum(f.duzp)))
        radky.append(("Splatnost", _datum(f.splatnost)))
    for popisek, hodnota in radky:
        pdf.set_x(x)
        pdf.cell(55, 5.5, popisek)
        pdf.cell(60, 5.5, hodnota)
        pdf.ln(5.5)


def sazba_pdf(f: Faktura, *, isdoc: bytes | None = None) -> bytes:
    pdf = _pdf()
    if f.sablona == "uctenka":
        return _uctenka(f)
    pdf.add_page()
    if f.sablona == "klasicka":
        pdf.set_font("DV", "B", 16)
        pdf.set_xy(15, 15)
        pdf.cell(180, 8, f"FAKTURA – daňový doklad č. {f.cislo}" if f.dic else f"FAKTURA č. {f.cislo}")
        pdf.set_xy(15, 30)
        pdf.set_font("DV", "B", 10)
        pdf.cell(80, 6, "Dodavatel:", new_x="LMARGIN", new_y="NEXT")
        pdf.set_font("DV", "", 10)
        for r in [f.dodavatel, f.ulice, f.mesto, f"IČO: {f.ico}"] + ([f"DIČ: {f.dic}"] if f.dic else []):
            pdf.set_x(15)
            pdf.cell(80, 5, r, new_x="LMARGIN", new_y="NEXT")
        _blok_odberatele(pdf, 110, 30)
        _platebni_udaje(pdf, f, 15, 70)
        zbytek = _polozky(pdf, f.polozky, 15, 115, do_y=215)
        _rekapitulace(pdf, f, 15, max(pdf.get_y() + 8, 225))
    elif f.sablona == "paticka":
        # Odběratel velký nahoře, dodavatel jen v patičce malým písmem.
        _blok_odberatele(pdf, 15, 15, velky=True)
        pdf.set_xy(120, 15)
        pdf.set_font("DV", "B", 14)
        pdf.cell(75, 8, "Faktura", align="R")
        pdf.set_xy(120, 24)
        pdf.set_font("DV", "", 10)
        pdf.cell(75, 5, f"Číslo faktury: {f.cislo}", align="R")
        _platebni_udaje(pdf, f, 15, 55, styl="paticka")
        _polozky(pdf, f.polozky, 15, 100, do_y=220)
        _rekapitulace(pdf, f, 15, max(pdf.get_y() + 8, 228))
        pdf.set_font("DV", "", 7)
        pdf.set_xy(15, 282)
        pdf.cell(180, 3.5, f"{f.dodavatel} · {f.ulice}, {f.mesto} · IČO {f.ico}"
                 + (f" · DIČ {f.dic}" if f.dic else "") + " · zapsán v obchodním rejstříku")
    elif f.sablona == "vicestrankova":
        pdf.set_font("DV", "B", 16)
        pdf.set_xy(15, 15)
        pdf.cell(180, 8, f"Faktura – daňový doklad {f.cislo}")
        pdf.set_xy(15, 28)
        pdf.set_font("DV", "", 10)
        for r in [f"Dodavatel: {f.dodavatel}", f.ulice + ", " + f.mesto,
                  f"IČO: {f.ico}   DIČ: {f.dic or '—'}"]:
            pdf.set_x(15)
            pdf.cell(100, 5, r, new_x="LMARGIN", new_y="NEXT")
        _blok_odberatele(pdf, 120, 28)
        zbytek = _polozky(pdf, f.polozky, 15, 60, do_y=275)
        strana = 1
        while zbytek:
            pdf.add_page()
            strana += 1
            zbytek = _polozky(pdf, zbytek, 15, 20, do_y=275)
        # Platební údaje a součet až na poslední straně.
        pdf.add_page()
        pdf.set_xy(15, 20)
        pdf.set_font("DV", "B", 12)
        pdf.cell(180, 6, "Rekapitulace a platební údaje")
        _platebni_udaje(pdf, f, 15, 32)
        _rekapitulace(pdf, f, 15, 80)
    if isdoc:
        pdf.embed_file(basename="faktura.isdoc", bytes=isdoc, desc="ISDOC")
    return bytes(pdf.output())


def _uctenka(f: Faktura) -> bytes:
    from fpdf import FPDF

    vyska = 120 + 6 * len(f.polozky)
    pdf = FPDF(format=(80, vyska), unit="mm")
    pdf.add_font("DV", "", FONT)
    pdf.add_font("DV", "B", FONT_BOLD)
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.set_margins(4, 4)
    pdf.set_xy(4, 6)
    pdf.set_font("DV", "B", 11)
    pdf.multi_cell(72, 5, f.dodavatel, align="C")
    pdf.set_font("DV", "", 8)
    for r in [f.ulice, f.mesto, f"IČO: {f.ico}  DIČ: {f.dic}"]:
        pdf.set_x(4)
        pdf.cell(72, 4, r, align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    pdf.set_x(4)
    pdf.cell(72, 4, f"Účtenka č. {f.cislo}", align="C", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    for popis, mj, mnozstvi, cena in f.polozky:
        pdf.set_x(4)
        pdf.cell(44, 4, popis[:24])
        pdf.cell(28, 4, _kc(cena * mnozstvi), align="R", new_x="LMARGIN", new_y="NEXT")
        pdf.set_x(8)
        pdf.cell(40, 3.5, f"{mnozstvi} {mj} × {_kc(cena)}", new_x="LMARGIN", new_y="NEXT")
    pdf.ln(2)
    for sazba, (zaklad, dph) in f.sazby.items():
        pdf.set_x(4)
        pdf.cell(72, 4, f"Základ {sazba} %: {_kc(zaklad)}   DPH: {_kc(dph)}", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DV", "B", 11)
    pdf.set_x(4)
    pdf.cell(36, 6, "CELKEM Kč")
    pdf.cell(36, 6, _kc(f.celkem), align="R", new_x="LMARGIN", new_y="NEXT")
    pdf.set_font("DV", "", 8)
    pdf.set_x(4)
    pdf.cell(72, 4, f"Hotově   {_datum(f.vystaveno)} 14:{f.vystaveno.day + 10:02d}",
             new_x="LMARGIN", new_y="NEXT")
    pdf.set_x(4)
    pdf.cell(72, 4, "Děkujeme za nákup", align="C")
    return bytes(pdf.output())


def isdoc_xml(f: Faktura) -> bytes:
    """Minimální ISDOC 6 — jen to, co parser čte."""
    ucet, banka = f.ucet.split("/")
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<Invoice xmlns="http://isdoc.cz/namespace/2013" version="6.0.1">
  <DocumentType>1</DocumentType>
  <ID>{f.cislo}</ID>
  <IssueDate>{f.vystaveno.isoformat()}</IssueDate>
  {f"<TaxPointDate>{f.duzp.isoformat()}</TaxPointDate>" if f.duzp else ""}
  <LocalCurrencyCode>CZK</LocalCurrencyCode>
  <AccountingSupplierParty><Party>
    <PartyIdentification><ID>{f.ico}</ID></PartyIdentification>
    <PartyName><Name>{f.dodavatel}</Name></PartyName>
    {f"<PartyTaxScheme><CompanyID>{f.dic}</CompanyID></PartyTaxScheme>" if f.dic else ""}
  </Party></AccountingSupplierParty>
  <AccountingCustomerParty><Party>
    <PartyIdentification><ID>12345679</ID></PartyIdentification>
    <PartyName><Name>{ODBERATEL['nazev']}</Name></PartyName>
  </Party></AccountingCustomerParty>
  <LegalMonetaryTotal>
    <TaxInclusiveAmount>{f.celkem:.2f}</TaxInclusiveAmount>
    <PayableAmount>{f.celkem:.2f}</PayableAmount>
  </LegalMonetaryTotal>
  <PaymentMeans><Payment><PaidAmount>{f.celkem:.2f}</PaidAmount>
    <PaymentMeansCode>42</PaymentMeansCode>
    <Details><PaymentDueDate>{f.splatnost.isoformat()}</PaymentDueDate>
      <ID>{ucet}</ID><BankCode>{banka}</BankCode>
      {f"<IBAN>{f.iban}</IBAN>" if f.iban else ""}
      <VariableSymbol>{f.vs}</VariableSymbol></Details>
  </Payment></PaymentMeans>
</Invoice>""".encode()


# --- Skeny a fotky -----------------------------------------------------------

def rasterizuj(pdf_bytes: bytes, dpi: int) -> list:
    import pypdfium2 as pdfium

    doc = pdfium.PdfDocument(pdf_bytes)
    try:
        return [doc[i].render(scale=dpi / 72, grayscale=True).to_pil().convert("L")
                for i in range(len(doc))]
    finally:
        doc.close()


def _sum(img, rng: random.Random, sila: float):
    import numpy as np
    from PIL import Image

    a = np.asarray(img, dtype=np.float32)
    nr = np.random.default_rng(rng.randint(0, 2**31))
    a = a + nr.normal(0, sila, a.shape)
    # Šedý podklad recyklovaného papíru + tečky prachu.
    a = a * 0.93 + 8
    prach = nr.random(a.shape) < 0.0008 * (sila / 10)
    a[prach] = 30
    return Image.fromarray(np.clip(a, 0, 255).astype("uint8"))


def zkaz(stranky, rng: random.Random, druh: str):
    from PIL import Image, ImageFilter

    vystup = []
    for s in stranky:
        if druh == "sken_spatny":
            s = s.filter(ImageFilter.GaussianBlur(0.9))
            s = _sum(s, rng, 22)
            buf = io.BytesIO()
            s.save(buf, "JPEG", quality=30)
            s = Image.open(io.BytesIO(buf.getvalue())).convert("L")
        else:
            s = _sum(s, rng, 8)
        if druh == "sken_rot90":
            s = s.rotate(90, expand=True)
        elif druh == "sken_rot180":
            s = s.rotate(180, expand=True)
        elif druh == "sken_sikmo":
            uhel = rng.choice([-1, 1]) * rng.uniform(1.5, 3.5)
            s = s.rotate(uhel, expand=True, fillcolor=235, resample=Image.Resampling.BICUBIC)
        vystup.append(s)
    return vystup


def obrazky_do_pdf(stranky, dpi: int) -> bytes:
    buf = io.BytesIO()
    stranky[0].save(buf, "PDF", resolution=dpi, save_all=True, append_images=stranky[1:])
    return buf.getvalue()


def foto_uctenky(pdf_bytes: bytes, rng: random.Random, *, exif_otoceni: bool) -> bytes:
    """Účtenka „z telefonu": šikmo na šedém stole, vybledlá, JPEG, EXIF otočení."""
    from PIL import Image, ImageFilter

    stranka = rasterizuj(pdf_bytes, 220)[0]
    # Vybledlý termopapír: nízký kontrast.
    stranka = stranka.point(lambda v: int(120 + v * 0.45))
    stranka = stranka.rotate(rng.uniform(-4, 4), expand=True, fillcolor=110,
                             resample=Image.Resampling.BICUBIC)
    sirka, vyska = stranka.size
    stul = Image.new("L", (int(sirka * 1.25), int(vyska * 1.12)), 105)
    stul.paste(stranka, (int(sirka * 0.12), int(vyska * 0.06)))
    stul = _sum(stul.filter(ImageFilter.GaussianBlur(0.6)), rng, 9).convert("RGB")
    buf = io.BytesIO()
    if exif_otoceni:
        # Telefon uloží snímek „bokem" a otočení jen jako značku (Orientation 6).
        bokem = stul.rotate(90, expand=True)
        exif = Image.Exif()
        exif[0x0112] = 6
        bokem.save(buf, "JPEG", quality=70, exif=exif)
    else:
        stul.save(buf, "JPEG", quality=70)
    return buf.getvalue()


def rozbity_text(f: Faktura, pdf_bytes: bytes) -> bytes:
    """Celá faktura jako obrázek + textová vrstva jen s hlavičkou.

    Tak vypadá PDF s rozbitým fontem (čísla jako „(cid:12)") nebo sken
    s doplněným podpisem: textu je dost na to, aby se netvářil jako sken,
    ale potřebné údaje v něm nejsou.
    """
    from fpdf import FPDF
    from fpdf.enums import TextMode

    stranka = rasterizuj(pdf_bytes, 150)[0]
    buf = io.BytesIO()
    stranka.save(buf, "PNG")
    pdf = FPDF(format="A4", unit="mm")
    pdf.add_font("DV", "", FONT)
    pdf.set_auto_page_break(False)
    pdf.add_page()
    pdf.image(io.BytesIO(buf.getvalue()), x=0, y=0, w=210, h=297)
    pdf.text_mode = TextMode.INVISIBLE
    pdf.set_font("DV", "", 10)
    pdf.set_xy(15, 15)
    pdf.multi_cell(180, 5, f"Faktura {f.dodavatel}\nDokument byl elektronicky podepsán. "
                   "Podpis je platný. Ověřeno certifikační autoritou.")
    return bytes(pdf.output())


# --- Sestavení korpusu -------------------------------------------------------

VSTUPY_A4 = ("text", "sken", "sken_spatny", "sken_rot90", "sken_rot180", "sken_sikmo")


def vyrob(out: Path, seed: int = 20261029) -> list[dict]:
    rng = random.Random(seed)
    out.mkdir(parents=True, exist_ok=True)
    pripady = []

    def uloz(f: Faktura, vstup: str, obsah: bytes, pripona: str, **extra):
        nazev = f"{f.klic}_{vstup}.{pripona}"
        (out / nazev).write_bytes(obsah)
        pripady.append({"soubor": nazev, "faktura": f.klic, "sablona": f.sablona,
                        "vstup": vstup, "pravda": f.pravda(), **extra})

    plan = ([("klasicka", VSTUPY_A4)] * 6 + [("paticka", VSTUPY_A4)] * 4
            + [("vicestrankova", ("text", "sken"))] * 3
            + [("uctenka", ("foto", "foto_exif"))] * 4)
    for i, (sablona, vstupy) in enumerate(plan, 1):
        f = vymysli(rng, f"F{i:02d}", sablona)
        pdf = sazba_pdf(f)
        stran = len(rasterizuj(pdf, 20))
        for vstup in vstupy:
            if vstup == "text":
                uloz(f, vstup, pdf, "pdf", stran=stran)
            elif vstup.startswith("sken"):
                dpi = 150 if vstup == "sken_spatny" else 200
                stranky = zkaz(rasterizuj(pdf, dpi), rng, vstup)
                uloz(f, vstup, obrazky_do_pdf(stranky, dpi), "pdf", stran=stran)
            elif vstup.startswith("foto"):
                uloz(f, vstup, foto_uctenky(pdf, rng, exif_otoceni=vstup == "foto_exif"),
                     "jpg", stran=1)

    # Účetní program přiloží k PDF i ISDOC (gap 8).
    for j in range(3):
        f = vymysli(rng, f"I{j + 1:02d}", "paticka" if j % 2 else "klasicka")
        uloz(f, "isdoc_v_pdf", sazba_pdf(f, isdoc=isdoc_xml(f)), "pdf", stran=1)

    # Textová vrstva bez čísel (gap 2: vision jako záchrana textového PDF).
    for j in range(4):
        f = vymysli(rng, f"R{j + 1:02d}", "klasicka" if j % 2 else "paticka")
        uloz(f, "rozbity_text", rozbity_text(f, sazba_pdf(f)), "pdf", stran=1)

    # Stránky v podobě, jakou vidí vision simulátor (otisky stránek).
    (out / "pravda.json").write_text(json.dumps(pripady, ensure_ascii=False, indent=1))
    return pripady


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="eval/out/korpus")
    ap.add_argument("--seed", type=int, default=20261029)
    a = ap.parse_args()
    p = vyrob(Path(a.out), a.seed)
    print(f"{len(p)} vstupů v {a.out}")
