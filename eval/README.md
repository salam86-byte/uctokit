# Eval vytěžování

Měří přesnost `uctokit.invoices.extract()` po polích a typech vstupů, aby se
změny daly porovnat **před/po** číslem, ne dojmem. Výsledky jsou v
[`docs/eval.md`](../docs/eval.md).

## Co v sadě je

Všechno je **vymyšlené** (`korpus.py`, seedovaný generátor): firmy, IČO a účty
s platnou kontrolní číslicí, částky, data. Do gitu jde jen generátor, ne vyrobené
soubory (`eval/out/` je v `.gitignore`).

Z každé faktury vznikne víc vstupů – stejný obsah, jiná cesta pipeline:

| vstup | co to je |
|---|---|
| `text` | PDF s textovou vrstvou (účetní program) |
| `sken` | rasterizované PDF, 200 dpi, lehký šum |
| `sken_spatny` | 150 dpi, šum, rozmazání, silná JPEG komprese |
| `sken_rot90`, `sken_rot180` | stránka bokem / vzhůru nohama |
| `sken_sikmo` | pootočená o 1,5–3,5° |
| `foto`, `foto_exif` | fotka účtenky z telefonu (šikmo, vybledlá; druhá s EXIF otočením) |
| `isdoc_v_pdf` | textové PDF s přiloženým ISDOC |
| `rozbity_text` | textová vrstva nese jen hlavičku, údaje jsou jen v obrázku |

Rozložení: klasické (dodavatel vlevo, odběratel vpravo – sloupce se v textu slijí),
dodavatel jen v patičce, vícestránková faktura se součtem a platbou na poslední
straně, účtenka. Odběratel („my") je na všech dokladech stejný.

## AI v měření

Žádné placené ani lokální modely. `simulace.py` je **deterministický simulovaný
model** s typickými chybami modelů: textový model opíše jen to, co v textu stojí
(a chybu OCR opíše taky), vision čte jen ukázané stránky, na otočené stránce plete
číslice, vymýšlí účet `1234567890/1234`, DUZP a splatnost, a první volání občas
selže (studený start). Měří se tím **logika kolem modelu** (slučování, ověřování,
výběr stránek, opakování), ne kvalita konkrétního modelu. Režim `bez_ai` je skutečné
měření (OCR + heuristiky).

## Spuštění

```bash
docker build -t uctokit-eval eval/                         # tesseract ces+eng+osd, poppler
docker run --rm -v "$PWD":/work uctokit-eval python eval/korpus.py
git archive v0.12.0 uctokit | tar -x -C eval/out/v0.12.0   # starší verze vedle sebe
docker run --rm -v "$PWD":/work uctokit-eval \
    python eval/mereni.py --uctokit eval/out/v0.12.0 --rezim ai_sim --out eval/out/stara.json
docker run --rm -v "$PWD":/work uctokit-eval \
    python eval/mereni.py --uctokit . --rezim ai_sim --out eval/out/nova.json
```

`--vrstva stavis` (výchozí) pustí i ochrany tak, jak je volá stavis: u v0.13+
vlastní identitu a doptání účtu v konfiguraci, u starší verze emulaci tehdejšího
`doklady/ochrany.py` (`ochrany_v012.py`). `--vrstva uctokit` měří holý `extract()`.

`--pravda soubor.json` měří jinou sadu případů (stejný formát jako
`pravda.json`) – tak se dá **lokálně** přeměřit i sada skutečných dokladů. Ta do
gitu nikdy nejde, ani výsledky s jejími hodnotami.
