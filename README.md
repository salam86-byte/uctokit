# uctokit

Frameworkově neutrální jádro business logiky pro zpracování faktur, plateb a
firemních registrů v ČR. **Čistý Python, bez závislosti na web frameworku**
(Django, FastAPI, …) – vstupy a výstupy jsou dataclassy, takže se dá jádro použít
v libovolné aplikaci.

## Moduly

- **`uctokit.invoices`** – extrakce údajů z přijatých faktur: ISDOC (XML),
  text z PDF, QR Platba/Faktura (SPAYD/SID), XLSX, OCR skenů a AI/LLM extrakce.
  Heuristiky, validátory a scoring spolehlivosti.
- **`uctokit.payments`** – Fio bankovní API: parsování výpisů a generování
  tuzemského importu příkazů (importIB XML), IBAN ↔ tuzemský účet; bankovní
  soubory pro libovolnou banku: dávka ABO/KPC a XML pain.001, výpis GPC, camt.053
  a CSV z Fio banky.
- **`uctokit.registry`** – ARES (ověření IČO), MFČR (nespolehlivý plátce DPH,
  zveřejněné bankovní účty) a VIES (platnost DIČ v EU + komu patří, tedy
  jediné ověření zahraničního dodavatele, který IČO nemá).

## Bankovní soubory (v0.20.0)

Dávku plateb a výpis jde s bankou vyměnit souborem i bez API. Moduly jen skládají
a čtou soubory – nic neposílají; bez podpisu v bance peníze neodejdou.

- `payments.orders` – `PaymentOrder` (účet příjemce tuzemsky nebo CZ IBAN, částka,
  splatnost, VS/KS/SS, zpráva), kontrola s českými důvody (`order_problems`),
  `split_account` s kontrolou mod 11 / mod 97. Vadný příkaz se odmítne, nic se
  tiše neopraví ani nezkrátí.
- `payments.abo.build_abo` – dávka úhrad ABO (KPC): skupina za každé datum
  splatnosti, částky v haléřích, CR LF, Windows-1250; komitent a pevný/tajný kód
  jen tam, kde je banka přiděluje.
- `payments.pain001.build_pain001` – XML `pain.001.001.03`: znaky SWIFT bez
  diakritiky, symboly na začátku zprávy `/VS/…/SS/…/KS/…`, chybějící BIC
  a reference `NOTPROVIDED`. `batch_booking=False` (v0.22.0) = každá platba zaúčtovaná zvlášť.
- `payments.gpc.parse_gpc` a `payments.camt053.parse_camt053` → `Statement`
  s řádky `StatementLine` (částka se znaménkem, protiúčet, symboly, zpráva,
  storno). camt.053 se čte podle místních jmen (verze .02 až .08); symboly se
  hledají ve zprávě i referencích (`symbols_from_text`); XML s DTD se odmítne.
- `payments.fio_csv.parse_fio_csv` (v0.22.0) → `Statement` z CSV výpisu Fio banky (z API
  i z internetového bankovnictví; sloupce podle názvů v hlavičce).

## Přesnější částka, číslo dokladu a účet (v0.22.2)

- Částka: čte se i zápis `12,345.67` a rekapitulace s řádkem bez daně (0 %, přenesená daň).
  Částku od modelu nahradí heuristika jen při skutečném rozporu s rekapitulací, ne když si
  kontrola není jistá. Za „K úhradě“ stačí celé koruny bez haléřů.
- Číslo dokladu: když ho model vynechá, vezme se z „… Faktura FV26000123“ na konci řádku;
  dodací list a výkaz mají přednostně číslo z nadpisu.
- Účet: tuzemské číslo, které model opsal špatně (vynechaná nebo jiná číslice), nahradí účet
  z IBANu na dokladu nebo podobné číslo z textu, vždy s varováním `supplier_account: přečteno …`.
  Platný účet, který na dokladu stojí, zůstává.

## Odolnost vůči vadným vstupům (v0.22.1)

- `invoices.mailbox.fetch_invoice_messages`: zpráva, kterou nejde rozebrat, čtení schránky
  nezastaví. Vrátí se s textem v poli `error` a čte se dál. Nové pole `auth_failed` říká, že
  poštovní server u zprávy zapsal neúspěšné ověření odesílatele (hlavička
  `Authentication-Results`); co s tím, rozhoduje konzument.
- Vykreslení stránky PDF a otevření obrázku mají strop velikosti (`pdf_text.capped_scale`,
  `images.open_image`); běžné formáty A4 a A3 se nemění.
- Hledání částek a čísla dokladu v dlouhém textu běží v lineárním čase, výsledky jsou stejné.

## AI: vlastní server, Claude, OpenAI (v0.15.0, v0.16.0)

`LLMEndpoint(api=…)`:

| `api` | co to je |
|---|---|
| `"openai"` (výchozí) | cokoli s `/chat/completions` – SGLang, Ollama, vLLM, vlastní server |
| `"claude"` | přímo Claude API (`model="claude-haiku-5-5"`, `base_url=""`) |
| `"openai-cloud"` | přímo OpenAI (`model="gpt-6-luna"`, `base_url=""`; EU: `https://eu.api.openai.com`) |

Přímá napojení hlídají výstup schématem, obrázky čte tentýž model (nebo `vision_model`),
`effort` řídí přemýšlení a klíč odejde jen po https. Endpointy se skládají:
`purpose="text"` / `"images"` rozdělí práci (text na vlastním serveru, fotky Claude),
další endpoint v řadě je záloha. Spotřeba tokenů je v `result.notes["llm_usage"]`
a `["llm_usage_by_model"]`, výpadek zastoupený zálohou v `["llm_failures"]`.

## Účtenky z fotky (v0.16.0)

`ExtractionConfig(read_receipts=True)` čte fotky a skeny pokynem pro účtenky
(`receipts.py`): prodejce, IČO, datum, zaplaceno, **DPH po sazbách**, **způsob platby**,
co se koupilo a druh dokladu (účtenka / faktura / útržek z terminálu) –
`result.notes["receipt"]`. Kontroluje základ + DPH = zaplaceno, IČO proti DIČ a datum;
když něco nesedí, přečte snímek znovu po částech v plném rozlišení. Dlouhá účtenka se
dělí rovnou. Faktura na fotce jde původní cestou.

## Co je to za dokument (v0.19.0)

`invoices.kinds` pozná, jestli je to faktura, zálohová faktura (proforma), daňový
doklad k záloze, dobropis, dodací list, objednávka, nabídka, upomínka nebo účtenka.
Rozhodují dva nezávislé hlasy – **nadpis** dokladu (i uprostřed slepených sloupců
textu PDF, i rozepsaný „F A K T U R A“) a **AI**, která druh vrací při čtení
(`document_kind`). ISDOC (`DocumentType`) a Factur-X (`TypeCode`) rozhodují samy.
Odkaz „Dodací list: DL-15“ v hlavičce faktury nadpis není; první finanční nadpis
má přednost (vyúčtovací faktura odečítá „Zálohovou fakturu č. 5“ až dole).
Výsledek je v `result.notes["kind"]`: `kind`, `sure` (nadpis a AI se shodnou),
`reason` česky pro člověka. Spor není nikdy „jistý“.

`invoices.buyer` řekne, jestli je doklad **vystavený na nás**: naše IČO, DIČ nebo název
v textu, odběratel podle AI (`buyer_name`, `buyer_ico`) a ISDOC `AccountingCustomerParty`.
`result.notes["buyer"]["status"]`: `ours` / `other` (s názvem a IČO) / `missing`. Co s tím
(varování, limit zjednodušeného dokladu), rozhoduje aplikace.

`invoices.reverse_charge.detect(text)` řekne, jestli doklad sám uvádí **přenesení daňové
povinnosti** (`stated`) a jestli jde o **stavební práce** (`construction`: kód CZ-CPA 41–43
nebo druh prací). Je v `result.notes["reverse_charge"]`. `registry.mfcr` nově rozliší jistou
odpověď „není plátce“ (`not_registered`) od výpadku sítě.

## Sken z fotky a kontrola čitelnosti (v0.21.0)

Volitelné, samo se nic nevolá a `images.prepare_photo()` se nemění. Jen Pillow z jádra.

```python
from uctokit.invoices import images, scan

result = scan.make_scan(content, with_quality=True)
copy = result.content or images.prepare_photo(content)   # bez jistých okrajů celá fotka
result.reason            # "", "no_edges", "cut_off", "text_outside", "no_text", "unreadable"
result.quality.problem   # "", "too_far", "blurry", "bad_light"
```

- **Sken:** najde okraje papíru, ořízne, srovná do obdélníku, vyrovná stín a kontrast. Jen
  geometrie a světlo – nic se nedokresluje ani nedoostřuje, barvy razítek zůstávají.
- **Radši neoříznuto než uříznutá částka:** nejisté okraje, papír přes okraj fotky, text vedle
  papíru nebo hrana stínu místo hrany papíru → sken nevznikne. Bílý papír na bílém stole ve stínu
  proto často zůstane celý.
- **Kontrola** hlásí jen jasně špatné fotky. Prahy jsou pohromadě na začátku `scan.py`; nastavené
  jsou na vyrobených obrázcích, na skutečných fotkách je potřeba je ověřit.
- Fotka 12 Mpx trvá na běžném počítači 1–2 s (sken i kontrola) a potřebuje asi 180 MB paměti.

## Víc fotek jednoho dokladu (v0.18.0)

`extract(doklad, config, more_pages=[…])`: dlouhá účtenka vyfocená na víc snímků se čte
najednou jako části jednoho dokladu (OCR všech, AI vidí všechny, nejvýš 6 fotek).
`result.notes["pages"]` řekne kolik. Bere se jen u fotky; PDF má strany v sobě.

## Zahraniční faktury (v0.17.0)

Polská, německá, rakouská, slovenská nebo anglická faktura se přečte i bez AI
(`foreign.py`): DIČ s popiskem NIP / USt-IdNr. / UID / IČ DPH / VAT (kontrolní číslice
PL, DE, SK, AT; NIP bez „PL“ se doplní), data a částka s cizími popisky, IBAN jiné země.
Doklad s platným IČO tuzemského dodavatele se čte přesně jako dřív. **Měna se nehádá**
(`currency.py`) – bere se z dokladu, u zahraničního bez značky zůstane prázdná. Sazby DPH
jsou ty, které na zahraničním dokladu stojí. Model dostane, kdo je odběratel
(`ExtractionConfig.own_identity`), a paměť dodavatelů se ptá i podle DIČ.

## Vytěžování skenů a fotek (v0.13.0, v0.14.0)

Logika, kterou si dřív každá aplikace držela sama (HUB `extraction.py`/`risk.py`,
stavis `doklady/ochrany.py`), je v jádru:

- **Sken a fotka** se čtou OCR (otočení stránky o 90/180° podle OSD ověřené
  věrohodností textu, narovnání o pár stupňů, `ces+eng`) a AI nad textem; vision model
  čte vedle a jen **doplňuje a ověřuje** (`vision.merge_vision`): číslo z obrázku musí
  v textu stát, u špatně čitelného OCR vyhraje obrázek. `raw_text` je i u skenu.
- **Textové PDF s nízkou jistotou** dostane druhé čtení obrázkem (`vision_fallback_threshold`).
- Vision vidí **první stránky i poslední**, po selhání se zkusí znovu.
- **ISDOC / Factur-X přiložený v PDF** má přednost (`einvoice.py`).
- **Rekapitulace DPH** ověřuje částku: základ + DPH = celkem (`totals.py`).
- **Rozpis DPH po sazbách** (v0.14.0): `ExtractedInvoice.vat_breakdown` z ISDOC, Factur-X,
  QR Faktury (`TB0/T0`…) nebo z textu, `lines_total` z řádků; `totals.check_vat()` hlídá
  základ × sazba = DPH, základ + DPH = celkem a součet řádků (s tolerancí zaokrouhlení,
  u zálohy bez součtu). Výsledek v `result.notes["vat_check"]` a varování „DPH nesedí o X Kč“.
- Volitelně (`ExtractionConfig`): `own_identity` – dodavatel vyšlý jako „my", naše
  DIČ/účty pryč; `known_suppliers` – paměť dodavatelů, pozná dodavatele i podle účtu;
  `ask_missing_account` – dvojí dotaz na účet, bere se jen shoda (`guards.py`, `memory.py`).
- `guards.degraded()` – pojistka, aby opakované vytěžení s výpadkem AI nepřepsalo dobrá data.
- `images.prepare_photo()` – pracovní kopie fotky (EXIF, HEIC, zmenšení, kontrast).

Přesnost před/po měří [`eval/`](eval/README.md), výsledky jsou v [`docs/eval.md`](docs/eval.md).

## Instalace

```bash
pip install uctokit
```

Těžké a systémově závislé části jsou volitelné extras (importy v balíku jsou líné –
funkce se aktivují, jen když si extra nainstaluješ):

```bash
pip install "uctokit[ocr]"          # OCR skenů  – vyžaduje systémový tesseract (+ces, eng, osd)
pip install "uctokit[qr-fallback]"  # záložní QR dekodéry – pyzbar vyžaduje systémový zbar
```

Primární čtení QR (`pypdfium2` + `zxing-cpp`) je v jádře a nepotřebuje žádné
systémové knihovny.

## Vývoj a testy

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
pytest
```

Testy jsou čistě `unittest`/`pytest` a běží **bez** jakéhokoli web frameworku.

### Testovací data: žádné reálné doklady

Repo je veřejné a knihovna se vyvíjí nad skutečnými fakturami. Do testů, fixtur,
komentářů ani commit zpráv proto **nesmí** nic z nich:

- názvy firem a jména osob (ani jako „ukázka, jak to píše dodavatel X“),
- IČO, DIČ, čísla účtů, IBANy, variabilní symboly a čísla dokladů,
- adresy, telefony, e-maily,
- celé PDF/ISDOC soubory přijaté od dodavatelů.

Použij vymyšlené hodnoty. Když test potřebuje **platné** IČO nebo IBAN, vygeneruj
si takové, které projde kontrolním součtem – v repu se drží `12345679` (IČO,
mod 11) a účty postavené na `1111111111` (mod 11 i mod 97 IBAN).

Když je potřeba zaznamenat, že nějaký tvar zápisu se v praxi opravdu vyskytl,
popiš **tvar**, ne dodavatele: `# bez diakritiky`, ne `# takhle to píše firma X`.
