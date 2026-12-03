"""Prompty a schéma pro LLM extrakci faktury.

Model dostane text (nebo obrázek) faktury a má vrátit *jen* JSON s poli. Formáty
polí držíme strojové (částka s tečkou, datum ISO), normalizaci pak dělá jádro.
"""

from __future__ import annotations

# Klíče, které od modelu čekáme (shodné s uctokit.invoices.types.FIELD_NAMES).
FIELD_KEYS: tuple[str, ...] = (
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

SYSTEM_PROMPT = (
    "Jsi extraktor údajů z přijatých faktur – většinou českých, ale i slovenských, "
    "polských, německých a anglických. Ze vstupu vytěž údaje "
    "DODAVATELE (ne odběratele) a vrať POUZE jeden JSON objekt, nic dalšího.\n"
    "Pole a formáty (co nevíš, dej null):\n"
    "- supplier_name: jen NÁZEV dodavatele bez adresy – nedávej do něj ulici, "
    "číslo popisné, město ani PSČ (např. Střední průmyslová škola a Obchodní "
    "akademie, příspěvková organizace – ne ulici Větrná 1809/18 ani město)\n"
    "- supplier_ico: IČO dodavatele, 8 číslic jako řetězec. IČO má JEN česká "
    "(a slovenská) firma. Je-li dodavatel ZAHRANIČNÍ, dej null — nedělej IČO "
    "z PSČ, telefonu ani z čísla objednávky; jeho identifikátor patří do "
    "supplier_dic\n"
    "- supplier_dic: DIČ DODAVATELE (ne odběratele) — kód země a číslo, "
    "např. CZ25194798. Na dokladu jsou DIČ zpravidla dvě, vezmi to ze stejného "
    "bloku jako IČO dodavatele; slovenský dodavatel ho má u popisku 'IČ DPH', "
    "polský u 'NIP', německý u 'USt-IdNr.', rakouský u 'UID', jiný u 'VAT'. "
    "Stojí-li na dokladu bez kódu země (polské NIP 10 číslic, slovenské DIČ), "
    "doplň kód podle země dodavatele (PL…, SK…). U zahraničního dodavatele je "
    "tohle jediný identifikátor, který má. Když doklad DIČ neuvádí, dej null\n"
    "- supplier_iban: IBAN účtu dodavatele bez mezer, nebo null\n"
    "- supplier_account: číslo účtu ve tvaru cislo/kodbanky, nebo null\n"
    "- total_amount: celková částka k úhradě jako číslo s desetinnou tečkou "
    "(např. 13000.00), bez měny a mezer\n"
    "- currency: měna částky k úhradě, třípísmenný kód (CZK, EUR, PLN…) – podle toho, "
    "co stojí u částky, ne podle země dodavatele; přepočet na jinou měnu nech být\n"
    "- variable_symbol: variabilní symbol, jen číslice\n"
    "- invoice_number: číslo faktury (řetězec)\n"
    "- issue_date: datum vystavení ve formátu YYYY-MM-DD\n"
    "- taxable_date: datum uskutečnění zdanitelného plnění ve formátu "
    "YYYY-MM-DD. Je to SAMOSTATNÝ řádek dokladu s vlastním popiskem: DUZP, "
    "„Datum zdanitelného plnění“, „Datum uskutečnění plnění“, „Datum UZP“, "
    "v cizině „Data sprzedaży“, „Leistungsdatum“, „Lieferdatum“, „Dátum dodania“, "
    "„Date of supply“, nebo zkráceně („Datum usk. zd. plnění“) – popisek bývá i oříznutý nebo "
    "bez diakritiky. "
    "Vezmi datum z TOHOTO řádku, nikdy ne z řádku „Datum vystavení“; ta dvě "
    "data se běžně liší (u služeb bývá DUZP poslední den měsíce, za který se "
    "fakturuje). Když doklad takový řádek nemá, dej null\n"
    "- due_date: datum splatnosti ve formátu YYYY-MM-DD\n"
    "- document_kind: co je to za dokument – řiď se hlavně NADPISEM: invoice = "
    "faktura, daňový doklad (k úhradě i už uhrazená); deposit_invoice = zálohová "
    "faktura, proforma, výzva k platbě (nedaňový doklad); deposit_vat_doc = daňový "
    "doklad k přijaté platbě (záloze); credit_note = opravný daňový doklad, dobropis, "
    "vrubopis; delivery_note = dodací list, výdejka (zboží předané bez faktury, i když "
    "má ceny); order = objednávka nebo její potvrzení; quote = nabídka, rozpočet; "
    "reminder = upomínka; receipt = účtenka, paragon; other = něco jiného (smlouva, "
    "podmínky, výpis, soupis prací). Řádek „Dodací list č.“ nebo „Objednávka č.“ "
    "v hlavičce faktury je jen odkaz – faktura je to pořád\n"
    "- buyer_name, buyer_ico: ODBĚRATEL – komu je doklad vystavený (název a IČO "
    "8 číslic); jen sem, nikdy do supplier_*. Když doklad odběratele neuvádí, null\n"
    "Text z PDF může mít promíchané levé a pravé sloupce. Vždy rozliš "
    "sekci Dodavatel (Sprzedawca, Verkäufer, Seller) od Odběratel/Plátce (Nabywca, "
    "Kunde, Buyer, Bill to) a neber údaje odběratele. "
    "Dodavatel je ta strana, na jejíž bankovní účet se platí (peníze jdou jemu); "
    "odběratel/plátce jsme my – jeho název, IČO, DIČ ani adresu nikam nedávej. "
    # KB SmartPay / Worldline (v0.8.1): odběratel má adresu velkým nahoře
    # a jeho IČO/DIČ stojí u čísla faktury s popiskem „zákazníka";
    # dodavatel je jen v patičce malým písmem a v hlavičce má LOGO.
    "Popisky „IČO zákazníka“, „DIČ zákazníka“, „Číslo zákazníka“, „Odběratel“, "
    "„Plátce“, „Kupující“ označují ODBĚRATELE – ty hodnoty (ani firmu s adresou "
    "nad nimi) nikdy nedávej do supplier_*. Dodavatel (vystavitel) bývá u bank, "
    "platebních služeb a telekomunikací uveden JEN V PATIČCE malým písmem: "
    "obchodní firma, IČ, DIČ, zápis v rejstříku, účet – hledej ho tam, když "
    "v hlavičce žádný blok Dodavatel není. Logo nebo obchodní značka v hlavičce "
    "(např. „KB SmartPay“) NENÍ název dodavatele; použij právní název od IČ. "
    "Datum vystavení nezaměň s datem v patě, rejstříku ani s DUZP — to patří "
    "do taxable_date. U XLSX mohou být číslo účtu a kód banky v oddělených "
    "buňkách.\n"
    "Nevymýšlej hodnoty. Vrať čistý JSON bez markdown ohraničení."
)

# Druh dokumentu (v0.19.0) – vrací se vedle polí, viz ``kinds.py``.
INVOICE_KINDS = ("invoice", "deposit_invoice", "deposit_vat_doc", "credit_note",
                 "delivery_note", "order", "quote", "reminder", "receipt", "other")
INVOICE_KEYS = FIELD_KEYS + ("document_kind", "buyer_name", "buyer_ico")

_USER_TEXT_TEMPLATE = (
    "Text faktury (mezi značkami):\n"
    "<<<\n{text}\n>>>\n"
    "Vrať JSON s poli: " + ", ".join(INVOICE_KEYS) + "."
)

VISION_USER = (
    "Na obrázcích je přijatá faktura. Přečti ji a vrať JSON s poli: "
    + ", ".join(INVOICE_KEYS)
    + ". Co nepřečteš, dej null."
)


def build_user_text(text: str, *, max_chars: int = 12000, buyer: str = "") -> str:
    """Sestaví uživatelskou zprávu z textu faktury (ořízne přebytek).

    ``buyer``: věta, kdo je odběratel (:func:`buyer_note`) – patří sem, ne do
    pokynu, ten je pro všechny stejný.
    """
    snippet = (text or "")[:max_chars]
    return buyer + _USER_TEXT_TEMPLATE.format(text=snippet)


def buyer_note(own) -> str:
    """Kdo jsme „my“ (v0.17.0): bez toho model hádá, která firma je odběratel."""
    if not own:
        return ""
    who = [*own.names, *(f"IČO {ico}" for ico in sorted(own.icos))][:8]
    return f"Odběratel (my, ne dodavatel): {', '.join(who)}.\n" if who else ""


# Schéma odpovědi pro přímá napojení (Claude, OpenAI). Částka jako text („13000.00“),
# ne číslo – peníze nesmí projít přes float.
def _nullable(kind: str = "string") -> dict:
    return {"anyOf": [{"type": kind}, {"type": "null"}]}


INVOICE_SCHEMA = {
    "type": "object",
    "properties": {**{key: _nullable() for key in FIELD_KEYS},
                   "document_kind": {"type": "string", "enum": list(INVOICE_KINDS)},
                   "buyer_name": _nullable(), "buyer_ico": _nullable()},
    "required": list(INVOICE_KEYS),
    "additionalProperties": False,
}


# --- Účtenka z obrázku (v0.16.0) ---------------------------------------------------
#
# Samostatný pokyn, ne úprava SYSTEM_PROMPT: ten je odladěný na faktury. Účtenka
# má jiné nástrahy (celkem po zaokrouhlení, hotovost a vráceno, číslo pokladny,
# tankovací karta, útržek z terminálu) a navíc se z ní čte DPH a způsob platby.

DOCUMENT_KINDS = ("receipt", "invoice", "card_slip", "delivery_note", "other")
PAYMENT_METHODS = ("cash", "card", "fleet_card", "voucher", "transfer", "unknown")
RECEIPT_KEYS = FIELD_KEYS + ("document_kind", "payment_method", "description", "vat_lines")

RECEIPT_SYSTEM = (
    "Čteš fotky českých účtenek a paragonů (benzinky, stavebniny, hobby markety, "
    "obchody, restaurace) a naskenovaných faktur. Papír bývá zmačkaný, vybledlý "
    "a focený šikmo. Čti po znacích to, co na něm OPRAVDU STOJÍ; co nejde "
    "spolehlivě přečíst, dej null – nedomýšlej a nedopočítávej. "
    "Vrať POUZE jeden JSON objekt.\n"
    "- document_kind: receipt = účtenka, paragon, zjednodušený daňový doklad; "
    "invoice = faktura k úhradě převodem (má odběratele a splatnost); "
    "card_slip = jen potvrzení z platebního terminálu (číslo karty s hvězdičkami, "
    "TID/MID, autorizační kód, bez položek a bez DPH); delivery_note = dodací list "
    "nebo výdejka (zboží odebrané na fakturu, nic se na místě neplatilo); "
    "other = něco jiného. "
    "Účtenka, která má údaje o platbě kartou natištěné dole, je pořád receipt.\n"
    "- supplier_name: právní název prodejce (firma, které patří IČO – ne název "
    "pobočky, značky ani čerpací stanice, když je uvedena i firma), bez adresy\n"
    "- supplier_ico: IČO prodejce, 8 číslic. IČO odběratele (zákazníka) sem nepatří. "
    "Nezaměň s číslem pokladny, provozovny, terminálu ani s telefonem\n"
    "- supplier_dic: DIČ prodejce, např. CZ12345679\n"
    "- total_amount: kolik se SKUTEČNĚ zaplatilo – řádek CELKEM / K ÚHRADĚ po "
    "zaokrouhlení a po slevách, s DPH. Nikdy ne přijatá hotovost, vráceno, "
    "mezisoučet, základ daně ani cena za litr. Text s desetinnou tečkou (např. "
    "1499.90)\n"
    "- currency: třípísmenný kód (CZK, EUR)\n"
    "- invoice_number: číslo účtenky / dokladu (popisek „Účtenka č.“, „Doklad“, "
    "„Číslo dokladu“, „Paragon“). Ne FIK, BKP, PKP ani číslo pokladny\n"
    "- issue_date: datum prodeje YYYY-MM-DD. Na účtence je den před měsícem; "
    "dvoumístný rok je 20xx\n"
    "- taxable_date: jen když je na dokladu zvláštní řádek DUZP, jinak null\n"
    "- supplier_iban, supplier_account, variable_symbol, due_date: jen u faktury, "
    "u účtenky null\n"
    "- payment_method: cash = hotově; card = platební karta; fleet_card = tankovací "
    "nebo firemní palivová karta (CCS, Shell Card, Axigon, EuroOil karta, UTA…) či "
    "prodej na fakturu; voucher = stravenky, poukaz; transfer = převodem; "
    "unknown = není uvedeno\n"
    "- description: co se koupilo, nejvýš 80 znaků, podle položek (u paliva druh "
    "a litry, např. „Natural 95, 41,20 l“; jinak 2–4 hlavní položky)\n"
    "- vat_lines: rekapitulace DPH, jeden záznam na sazbu: rate = sazba v % (21, 12, "
    "0…), base = základ daně, vat = daň, vše text s desetinnou tečkou. Jen co je "
    "na dokladu vytištěné; když rekapitulace chybí, prázdný seznam. Sloupec "
    "„celkem s DPH“ sem nepatří.\n"
    "Sedí-li ti čtení: základ + daň přes všechny sazby = celkem (až na zaokrouhlení "
    "na koruny). Když nesedí, přečti číslice znovu; čísla ale neupravuj, aby seděla."
)

RECEIPT_USER = (
    "Na obrázku je doklad. Přečti ho a vrať JSON s poli: " + ", ".join(RECEIPT_KEYS) + "."
)
RECEIPT_USER_PARTS = (
    "Na obrázcích je JEDEN doklad rozdělený na části za sebou, shora dolů (můžou se "
    "překrývat – řádek na přechodu je týž, nepočítej ho dvakrát). Přečti ho celý a vrať JSON s poli: "
    + ", ".join(RECEIPT_KEYS) + "."
)

RECEIPT_SCHEMA = {
    "type": "object",
    "properties": {
        **{key: _nullable() for key in FIELD_KEYS},
        "document_kind": {"type": "string", "enum": list(DOCUMENT_KINDS)},
        "payment_method": {"type": "string", "enum": list(PAYMENT_METHODS)},
        "description": _nullable(),
        "vat_lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"rate": {"type": "string"}, "base": {"type": "string"},
                               "vat": {"type": "string"}},
                "required": ["rate", "base", "vat"],
                "additionalProperties": False,
            },
        },
    },
    "required": list(RECEIPT_KEYS),
    "additionalProperties": False,
}


def schema_for(system: str) -> dict | None:
    """Schéma odpovědi podle pokynu; jiné dotazy (účet dodavatele) mají jiná pole."""
    return {SYSTEM_PROMPT: INVOICE_SCHEMA, RECEIPT_SYSTEM: RECEIPT_SCHEMA}.get(system)
