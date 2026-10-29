"""Simulovaný AI model pro eval — bez sítě, bez klíčů, deterministický.

Placené ani lokální modely v měření nejsou (eval/README.md). Aby se dala
změřit LOGIKA kolem modelu (slučování OCR + vision, ověřování proti textu,
zahození vymyšleného účtu, opakování, výběr stránek), chová se simulátor
jako typický model, včetně jeho typických chyb:

Textový model (``images is None``)
    Opíše pole, která v textu OPRAVDU stojí. Když je OCR poškodilo, opíše
    poškozenou podobu (nejbližší token v textu, nejvýš 2 znaky rozdílu) —
    přesně tak se OCR chyba propisuje do výsledku. Co v textu není, nevrátí.
    U dokladu s dodavatelem jen v patičce občas vezme odběratele. Chybějící
    DUZP občas „doplní" datem vystavení.

Vision model (``images`` zadané)
    Pozná, které stránky dokladu dostal a jak jsou otočené (otisk stránky
    proti čisté předloze). Čte jen pole z ukázaných stránek. Na stránce
    vzhůru nohama nebo bokem plete číslice výrazně častěji než na rovné.
    Když účet na dokladu není, vrátí vzor ``1234567890/1234``; chybějící
    DUZP a splatnost si občas domyslí. Studený start: první volání u části
    dokladů selže výjimkou.

Náhoda je seedovaná názvem souboru, takže obě měřené verze uctokitu dostanou
na stejný dotaz stejnou odpověď.
"""

from __future__ import annotations

import hashlib
import io
import random
import re
import unicodedata
from datetime import date, timedelta

# Pole a stránka, na které leží (vícestránkový doklad: platba a součet vzadu).
_IDENTITA = ("supplier_name", "supplier_ico", "supplier_dic", "invoice_number")
_CISELNA = ("supplier_ico", "supplier_dic", "supplier_account", "supplier_iban",
            "variable_symbol", "invoice_number", "total_amount")


def _seed(*casti) -> int:
    return int(hashlib.sha256("|".join(map(str, casti)).encode()).hexdigest()[:12], 16)


def _bez_diakritiky(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text or "")
                   if not unicodedata.combining(c))


def levenshtein(a: str, b: str) -> int:
    if a == b:
        return 0
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (ca != cb)))
        prev = cur
    return prev[-1]


def _kc(hodnota: str) -> str:
    cele, des = hodnota.split(".")
    skupiny = []
    while cele:
        skupiny.insert(0, cele[-3:])
        cele = cele[:-3]
    return " ".join(skupiny) + "," + des


def _datum_cz(iso: str) -> str:
    d = date.fromisoformat(iso)
    return f"{d.day}. {d.month}. {d.year}"


# --- Hledání hodnoty v textu (textový model) ---------------------------------

def _tokeny(text: str, pole: str) -> list[str]:
    if pole == "total_amount":
        return re.findall(r"\d{1,3}(?:[ .]\d{3})*,\d{2}|\d+,\d{2}|\d+\.\d{2}", text)
    if pole in ("issue_date", "due_date", "taxable_date"):
        return re.findall(r"\d{1,2}\.\s?\d{1,2}\.\s?\d{4}", text)
    if pole == "supplier_iban":
        return [m.replace(" ", "") for m in re.findall(r"[A-Z]{2}\d{2}(?: ?[0-9A-Z]{4}){4,6}", text)]
    if pole == "supplier_account":
        return re.findall(r"\d{0,6}-?\d{2,10}/\d{4}", text.replace(" ", ""))
    if pole == "supplier_dic":
        return re.findall(r"[A-Z]{2}\d{8,10}", text.replace(" ", ""))
    if pole == "invoice_number":
        return re.findall(r"[A-Z]{0,3}-?\d{2}-\d{3,4}|\d{6,10}", text)
    return re.findall(r"\d{6,10}", text)


def _norm_tok(pole: str, tok: str) -> str:
    if pole == "total_amount":
        return re.sub(r"[ .]", "", tok).replace(",", ".")
    if pole in ("issue_date", "due_date", "taxable_date"):
        m = re.match(r"(\d{1,2})\.\s?(\d{1,2})\.\s?(\d{4})", tok)
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}" if m else tok
    return tok


def najdi_v_textu(text: str, pole: str, pravda: str) -> str | None:
    """Hodnota, kterou model z textu opíše: přesná, poškozená, nebo nic."""
    if not pravda or not text:
        return None
    if pole == "supplier_name":
        cil = re.sub(r"\W", "", _bez_diakritiky(pravda).lower())
        nejlepsi, vzdal = None, 99
        for radek in text.splitlines():
            slova = radek.split()
            # Úseky po sobě jdoucích slov — sloupce bývají v řádku slité.
            for i in range(len(slova)):
                for j in range(i + 1, min(len(slova), i + 8) + 1):
                    kus = " ".join(slova[i:j]).strip(" :·|,")
                    n = re.sub(r"\W", "", _bez_diakritiky(kus).lower())
                    if not n or abs(len(n) - len(cil)) > 4:
                        continue
                    d = levenshtein(n, cil)
                    if d < vzdal:
                        nejlepsi, vzdal = kus, d
        return nejlepsi if vzdal <= max(2, len(cil) // 8) else None
    kandidati = [(_norm_tok(pole, t), t) for t in _tokeny(text, pole)]
    if pole == "supplier_ico":
        kandidati = [(n, t) for n, t in kandidati if len(n) == 8]
    for n, t in kandidati:
        if n == pravda:
            return n
    nejlepsi, vzdal = None, 3
    for n, _t in kandidati:
        if len(n) != len(pravda):
            continue
        d = levenshtein(n, pravda)
        if d < vzdal:
            nejlepsi, vzdal = n, d
    return nejlepsi


# --- Otisky stránek (vision) -------------------------------------------------

def _otisk(img):
    from PIL import ImageOps

    g = ImageOps.autocontrast(img.convert("L"), cutoff=2).resize((24, 34))
    return list(g.getdata())


def _rozdil(a, b) -> float:
    return sum(abs(x - y) for x, y in zip(a, b)) / len(a)


class Predloha:
    """Čisté stránky dokladu ve čtyřech otočeních — proti nim se poznává,
    co vision dostal."""

    def __init__(self, cisty_pdf: bytes | None):
        self.otisky = []  # (stránka, otočení, otisk)
        if not cisty_pdf:
            return
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(cisty_pdf)
        try:
            self.stran = len(doc)
            for i in range(len(doc)):
                img = doc[i].render(scale=30 / 72).to_pil()
                for uhel in (0, 90, 180, 270):
                    self.otisky.append((i, uhel, _otisk(img.rotate(uhel, expand=True))))
        finally:
            doc.close()

    def rozpoznej(self, obrazek: bytes) -> tuple[int, int]:
        from PIL import Image

        img = Image.open(io.BytesIO(obrazek))
        if not self.otisky:
            # Fotka: předlohu nemá. Model ignoruje EXIF — vidí surové pixely,
            # a účtenka naležato (šířka > výška) je pro něj otočená.
            sirka, vyska = img.size
            return 0, (90 if sirka > vyska else 0)
        o = _otisk(img)
        _, stranka, uhel = min((_rozdil(o, ot), s, u) for s, u, ot in self.otisky)
        return stranka, uhel


# --- Poskytovatel -------------------------------------------------------------

class SimulovanyModel:
    """Implementuje ``LLMProvider`` (supports_vision + complete_json)."""

    def __init__(self, pripad: dict, cisty_pdf: bytes | None, *, vision: bool = True):
        self.pripad = pripad
        self.pravda = pripad["pravda"]
        self.predloha = Predloha(cisty_pdf)
        self._vision = vision
        self.volani = {"text": 0, "vision": 0, "ucet": 0}
        self.klic = pripad["soubor"]

    @property
    def supports_vision(self) -> bool:
        return self._vision

    def _rng(self, *co) -> random.Random:
        return random.Random(_seed(self.klic, *co))

    # Kde pole na dokladu leží.
    def _stranka_pole(self, pole: str) -> int:
        if self.pripad["sablona"] == "vicestrankova" and pole not in _IDENTITA:
            return self.pripad.get("stran", 1) - 1
        return 0

    def complete_json(self, *, system: str, user: str, images=None) -> dict:
        if images is None:
            self.volani["text"] += 1
            return self._z_textu(user)
        if "Odpovídej stručně" in (system or ""):
            self.volani["ucet"] += 1
            return self._ucet(images, user)
        self.volani["vision"] += 1
        if self.volani["vision"] == 1 and self._rng("studeny").random() < 0.25:
            raise TimeoutError("model se teprve nahrává (simulovaný studený start)")
        return self._z_obrazku(images)

    # -- text
    def _z_textu(self, text: str) -> dict:
        vystup = {}
        for pole, pravda in self.pravda.items():
            hodnota = najdi_v_textu(text, pole, pravda)
            if hodnota is None:
                continue
            if pole == "total_amount":
                hodnota = _kc(hodnota) if re.fullmatch(r"\d+\.\d{2}", hodnota) else hodnota
            vystup[pole] = hodnota
        rng = self._rng("text", len(text) // 50)
        if self.pripad["sablona"] == "paticka" and rng.random() < 0.3:
            # Vezme odběratele z hlavičky (velkým písmem) jako dodavatele.
            vystup.update(supplier_name="Stavby Vymyšlené s.r.o.", supplier_ico="12345679",
                          supplier_dic="CZ12345679")
        if not self.pravda["taxable_date"] and "issue_date" in vystup and rng.random() < 0.5:
            vystup["taxable_date"] = vystup["issue_date"]
        return vystup

    # -- vision
    def _videne(self, images) -> dict[int, int]:
        """{stránka: otočení} pro ukázané obrázky."""
        videne = {}
        for img in images:
            stranka, uhel = self.predloha.rozpoznej(img)
            videne.setdefault(stranka, uhel)
        return videne

    def _pokaz(self, pole: str, hodnota: str, rng: random.Random) -> str:
        """Jedna přečtená číslice vedle (typická chyba čtení z obrázku)."""
        pozice = [i for i, c in enumerate(hodnota) if c.isdigit()]
        if not pozice:
            return hodnota
        i = rng.choice(pozice)
        nova = str((int(hodnota[i]) + rng.choice([1, 2, 3, 5, 7])) % 10)
        return hodnota[:i] + nova + hodnota[i + 1:]

    def _chybovost(self, uhel: int) -> float:
        zaklad = {0: 0.06, 90: 0.35, 270: 0.35, 180: 0.6}[uhel]
        if self.pripad["vstup"] == "sken_spatny":
            zaklad += 0.1
        return zaklad

    def _z_obrazku(self, images) -> dict:
        videne = self._videne(images)
        rng = self._rng("vision", tuple(sorted(videne.items())))
        vystup = {}
        for pole, pravda in self.pravda.items():
            stranka = self._stranka_pole(pole)
            if not pravda or stranka not in videne:
                continue
            hodnota = pravda
            if pole in _CISELNA and rng.random() < self._chybovost(videne[stranka]):
                hodnota = self._pokaz(pole, hodnota, rng)
            if pole == "total_amount":
                hodnota = _kc(hodnota)
            elif pole in ("issue_date", "due_date", "taxable_date"):
                hodnota = _datum_cz(hodnota)
            vystup[pole] = hodnota
        # Typické domýšlení chybějícího.
        if not self.pravda["supplier_account"] and rng.random() < 0.5:
            vystup["supplier_account"] = "1234567890/1234"
        if not self.pravda["taxable_date"] and "issue_date" in vystup and rng.random() < 0.5:
            vystup["taxable_date"] = vystup["issue_date"]
        if not self.pravda["due_date"] and "issue_date" in vystup and rng.random() < 0.3:
            d = date.fromisoformat(self.pravda["issue_date"]) + timedelta(days=14)
            vystup["due_date"] = _datum_cz(d.isoformat())
        if not self.pravda["variable_symbol"] and rng.random() < 0.3:
            vystup["variable_symbol"] = re.sub(r"\D", "", self.pravda["invoice_number"])
        return vystup

    def _ucet(self, images, otazka: str) -> dict:
        videne = self._videne(images)
        stranka = self._stranka_pole("supplier_account")
        pravda = self.pravda["supplier_account"]
        if not pravda or stranka not in videne:
            return {"ucet": "1234567890/1234"}
        rng = self._rng("ucet", otazka, tuple(sorted(videne.items())))
        if rng.random() < self._chybovost(videne[stranka]):
            return {"ucet": self._pokaz("supplier_account", pravda, rng)}
        return {"ucet": pravda}
