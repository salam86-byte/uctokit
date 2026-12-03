"""Datové kontrakty extrakce přijatých faktur.

Všechno je čistý Python (dataclassy, ``Decimal``, ``date``) – žádná vazba na
Django ani konkrétní úložiště. Django slupka si výsledek namapuje na modely.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from .validators import dic_country

# Kanonický seznam polí, která z faktury vytěžujeme. Pořadí = pořadí v UI.
FIELD_NAMES: tuple[str, ...] = (
    "supplier_name",
    "supplier_ico",
    "supplier_dic",
    "supplier_iban",
    "supplier_account",
    "total_amount",
    "currency",
    "variable_symbol",
    "invoice_number",
    "issue_date",
    "taxable_date",
    "due_date",
)

# Zdroj hodnoty (řadí se od nejdůvěryhodnějšího). Slouží i jako `method`.
SOURCE_ISDOC = "isdoc"
SOURCE_QR = "qr"
SOURCE_PDF_TEXT = "pdf-text"
SOURCE_OCR = "ocr"
SOURCE_LLM = "llm"
SOURCE_VISION = "vision"
SOURCE_HEURISTIC = "heuristic"
SOURCE_MANUAL = "manual"


# --- Vstup -------------------------------------------------------------------

@dataclass(frozen=True)
class SourceDocument:
    """Jeden nahraný doklad k extrakci.

    ``content`` jsou syrové bajty souboru, ``filename`` původní název (kvůli
    příponě) a ``media_type`` volitelně MIME z HTTP uploadu.
    """

    content: bytes
    filename: str
    media_type: str | None = None

    @property
    def suffix(self) -> str:
        name = (self.filename or "").lower()
        _, _, ext = name.rpartition(".")
        return ext if "." in name else ""

    @property
    def looks_like_isdoc(self) -> bool:
        return self.suffix in {"isdoc", "xml"} or (
            self.media_type or ""
        ).endswith(("xml", "isdoc"))

    @property
    def looks_like_pdf(self) -> bool:
        return self.suffix == "pdf" or (self.media_type or "") == "application/pdf"

    @property
    def looks_like_image(self) -> bool:
        return self.suffix in {"png", "jpg", "jpeg", "webp", "tiff", "tif"} or (
            self.media_type or ""
        ).startswith("image/")

    @property
    def looks_like_xlsx(self) -> bool:
        return self.suffix == "xlsx" or "spreadsheetml" in (self.media_type or "")

    @property
    def looks_like_xls(self) -> bool:
        """Starý binární Excel (97–2003). Čte se jinou knihovnou než xlsx."""
        return self.suffix == "xls" or "ms-excel" in (self.media_type or "")


# --- Výstup ------------------------------------------------------------------

@dataclass(frozen=True)
class VatLine:
    """Jeden řádek rozpisu DPH: sazba (%), základ a daň (v0.14.0).

    ``rate`` může být ``None``, když doklad sazbu neuvádí (QR bez data).
    ``source`` říká, odkud řádek je (isdoc / facturx / qr / text) —
    strojový rozpis je přesný, z textu jen to, co na sebe sedí.
    """

    rate: Decimal | None
    base: Decimal
    vat: Decimal
    source: str = ""


# Normalizovaná hodnota pole může být řetězec, částka nebo datum (nebo nic).
FieldValue = str | Decimal | date | None


@dataclass
class Field:
    """Jedno vytěžené pole i s mírou jistoty a původem.

    ``confidence`` je 0.0–1.0. ``raw`` je původní podoba tak, jak byla v dokladu
    nalezena (pro audit / vysvětlení účetnímu).
    """

    value: FieldValue = None
    confidence: float = 0.0
    source: str = ""
    raw: str | None = None

    @property
    def is_present(self) -> bool:
        return self.value not in (None, "")


def empty_field() -> Field:
    return Field()


@dataclass
class ExtractedInvoice:
    """Sada vytěžených polí. Každé pole nese vlastní jistotu."""

    supplier_name: Field = field(default_factory=empty_field)
    supplier_ico: Field = field(default_factory=empty_field)
    supplier_iban: Field = field(default_factory=empty_field)
    supplier_account: Field = field(default_factory=empty_field)
    # DIČ dodavatele. Na párování se NEPOUŽÍVÁ — klíčem je IČO. Cenu má jako
    # křížová kontrola: české DIČ právnické osoby je „CZ" + IČO, takže rozpor
    # mezi nimi na jednom dokladu je levný signál překlepu i podvrhu. A
    # u zahraničního plátce bez českého IČO je to jediný daňový identifikátor,
    # který doklad nese.
    supplier_dic: Field = field(default_factory=empty_field)
    total_amount: Field = field(default_factory=empty_field)
    currency: Field = field(default_factory=empty_field)
    variable_symbol: Field = field(default_factory=empty_field)
    invoice_number: Field = field(default_factory=empty_field)
    issue_date: Field = field(default_factory=empty_field)
    # DUZP — datum uskutečnění zdanitelného plnění. Rozhoduje o tom, do
    # kterého období spadne DPH, a od data vystavení se běžně liší (typicky
    # u služeb fakturovaných zpětně). Účetní systém si bez něj doplní datum
    # pořízení, což přes přelom měsíce znamená daň ve špatném období.
    taxable_date: Field = field(default_factory=empty_field)
    due_date: Field = field(default_factory=empty_field)

    # Metadata dokladu (NE vytěžované pole – neiteruje se v ``items()``):
    # platba v hotovosti podle ISDOC ``PaymentMeansCode`` (10 = v hotovosti).
    # Takový doklad legitimně nemá účet, VS ani splatnost – ať se to nehodnotí
    # jako chybějící data ani nesráží jistotu.
    payment_in_cash: bool = False

    # Kolik po odpočtu zaplacené zálohy zbývá uhradit (metadata, ne pole).
    # ``None`` = doklad o odpočtu nic neříká a platí se celá částka. Plní se
    # jen tam, kde to doklad ŘÍKÁ — celková cena, zaplacená záloha a „k úhradě"
    # na sebe sedí (viz ``heuristics.prepaid_total``).
    amount_due: Decimal | None = None

    # Rozpis DPH po sazbách (metadata, v0.14.0) — jen z dokladu, nikdy
    # dopočtený. Prázdný = doklad rozpis nenese nebo se nedal přečíst.
    vat_breakdown: list = field(default_factory=list)
    # Součet řádků bez DPH, když je doklad nese strojově (ISDOC). ``None`` = neznámo.
    lines_total: Decimal | None = None
    # Druh dokladu z elektronické faktury (metadata, v0.19.0) – ISDOC
    # ``DocumentType``, Factur-X ``TypeCode``; viz ``kinds.py``. Prázdný = neuvádí.
    document_kind: str = ""
    # Odběratel z elektronické faktury ``(název, IČO)`` (metadata, v0.19.0).
    buyer: tuple = ()

    @property
    def fully_paid(self) -> bool:
        """Celý doklad pokryla zaplacená záloha — k úhradě nezbývá nic.

        Jako u hotovosti: VS ani splatnost na takovém dokladu nechybí,
        nejsou potřeba, protože se nic neplatí.
        """
        total = self.total_amount.value if self.total_amount.is_present else None
        return (self.amount_due is not None and self.amount_due == 0
                and isinstance(total, Decimal) and total > 0)

    # Zahraniční dodavatel — podle kódu země v DIČ (DE…, PL…, SK…). Není to
    # pole, ale odpověď na otázku, která pole od dokladu vůbec čekat: IČO je
    # český identifikátor a variabilní symbol česká platební konvence, takže
    # na německé faktuře NECHYBÍ — nejsou tam. Bez DIČ se původ dodavatele
    # nepozná a doklad se hodnotí jako tuzemský.
    @property
    def foreign_supplier(self) -> bool:
        country = dic_country(self.supplier_dic.value)
        if country:
            return country != "CZ"
        # Bez DIČ (v0.17.0): zahraniční IBAN a žádné IČO. Britská nebo švýcarská
        # firma DIČ pro EU nemá a česká má na faktuře vždycky IČO.
        iban = str(self.supplier_iban.value or "")[:2].upper()
        return (iban.isalpha() and len(iban) == 2 and iban != "CZ"
                and not self.supplier_ico.is_present)

    def items(self):
        """Iteruje ``(název_pole, Field)`` v kanonickém pořadí."""
        for name in FIELD_NAMES:
            yield name, getattr(self, name)

    def values(self) -> dict[str, FieldValue]:
        """Ploché ``{pole: hodnota}`` (bez jistoty)."""
        return {name: f.value for name, f in self.items()}

    def confidences(self) -> dict[str, float]:
        return {name: round(f.confidence, 3) for name, f in self.items()}


@dataclass
class ExtractionResult:
    """Výsledek extrakce: pole + přehledová metadata."""

    invoice: ExtractedInvoice = field(default_factory=ExtractedInvoice)
    method: str = ""
    overall_confidence: float = 0.0
    warnings: list[str] = field(default_factory=list)
    raw_text: str | None = None
    # Poznámky pro aplikaci (v0.13.0), např. ``supplier_is_us`` (text pro
    # člověka: dodavatel vyšel jako my a jiný se nenašel), ``known_fields``
    # (pole potvrzená pamětí dodavatele), ``embedded`` (isdoc/facturx v PDF).
    notes: dict = field(default_factory=dict)

    def to_legacy_dict(self) -> dict:
        """Zpětně kompatibilní plochý dict ve tvaru původního extraktoru.

        Používá tenká Django slupka i staré testy. Datové typy jsou stejné jako
        dřív (Decimal / date / str), prázdné řetězce místo ``None`` u textů.
        """
        inv = self.invoice
        return {
            "supplier_name": inv.supplier_name.value or "",
            "supplier_ico": inv.supplier_ico.value or "",
            "supplier_dic": inv.supplier_dic.value or "",
            "supplier_iban": inv.supplier_iban.value or "",
            "supplier_account": inv.supplier_account.value or "",
            "total_amount": inv.total_amount.value,
            "currency": inv.currency.value or "",
            "variable_symbol": inv.variable_symbol.value or "",
            "invoice_number": inv.invoice_number.value or "",
            "issue_date": inv.issue_date.value,
            "taxable_date": inv.taxable_date.value,
            "due_date": inv.due_date.value,
            "payment_in_cash": inv.payment_in_cash,
            "method": self.method,
        }
