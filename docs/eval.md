# Přesnost vytěžování: v0.12.0 → v0.13.0

Měřeno 29. 10. 2026 sadou [`eval/`](../eval/README.md): 81 vstupů z 24 vymyšlených
dokladů, 10 polí na doklad (810 hodnot). Buňka = % správně (včetně „správně prázdné"),
horní index ✗ = počet **špatných** hodnot (vytěženo něco jiného – horší než prázdné,
protože se přehlédne). Vrstva „stavis": uctokit + ochrany tak, jak je stavis volá
(v0.12.0 s emulací tehdejšího `doklady/ochrany.py`, v0.13.0 s `own_identity`
a `ask_missing_account`).

## Souhrn

| sada | v0.12.0 | v0.13.0 |
|---|---|---|
| syntetická, se simulovanou AI (810 polí) | 78,8 % (80 špatně) | **96,4 %** (15 špatně) |
| syntetická, bez AI – OCR + heuristiky (810) | 38,8 % (56 špatně) | **76,3 %** (35 špatně)* |
| 16 skutečných dokladů ze zlaté sady HUBu, bez AI (jen lokálně, 128 polí) | 53,9 % (23 špatně) | **64,1 %** (18 špatně) |

\* Poslední zpřísnění heuristiky názvu a čísla dokladu (šum OCR, „Dodavatel není
plátcem DPH") proběhlo po tomto měření a cílí právě na 19 špatných názvů a 6 čísel
dokladu z tohoto běhu – přeměřit.

## Se simulovanou AI (před → po)

| vstup | dodavatel | IČO | DIČ | účet/IBAN | VS | č. dokladu | částka | vystaveno | DUZP | splatnost | celkem |
|---|---|---|---|---|---|---|---|---|---|---|---|
| text | 92 → 92 | 100 → 100 | 92 → 92 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 98 → 98 |
| sken | 100 → 100 | 77<sup>3✗</sup> → 100 | 92<sup>1✗</sup> → 100 | 77 → 100 | 62<sup>2✗</sup> → 100 | 100 → 100 | 69<sup>1✗</sup> → 100 | 77 → 92<sup>1✗</sup> | 62<sup>2✗</sup> → 100 | 77 → 100 | 79<sup>9✗</sup> → 99<sup>1✗</sup> |
| sken_spatny | 90 → 60<sup>3✗</sup> | 70<sup>3✗</sup> → 100 | 90<sup>1✗</sup> → 90 | 100 → 100 | 80<sup>2✗</sup> → 80<sup>2✗</sup> | 80<sup>2✗</sup> → 80<sup>2✗</sup> | 100 → 90<sup>1✗</sup> | 100 → 100 | 90<sup>1✗</sup> → 100 | 100 → 100 | 90<sup>9✗</sup> → 90<sup>8✗</sup> |
| sken_rot90 | 80 → 70 | 60<sup>2✗</sup> → 100 | 60<sup>3✗</sup> → 80 | 80 → 100 | 10<sup>7✗</sup> → 100 | 50<sup>3✗</sup> → 100 | 60<sup>2✗</sup> → 100 | 80 → 100 | 90 → 100 | 80 → 100 | 65<sup>17✗</sup> → 95 |
| sken_rot180 | 90 → 80 | 30<sup>6✗</sup> → 100 | 40<sup>5✗</sup> → 90 | 70<sup>1✗</sup> → 100 | 30<sup>6✗</sup> → 100 | 40<sup>5✗</sup> → 100 | 40<sup>5✗</sup> → 100 | 90 → 90<sup>1✗</sup> | 80<sup>1✗</sup> → 100 | 90 → 90<sup>1✗</sup> | 60<sup>29✗</sup> → 95<sup>2✗</sup> |
| sken_sikmo | 90<sup>1✗</sup> → 90 | 80<sup>2✗</sup> → 100 | 90<sup>1✗</sup> → 100 | 100 → 100 | 100 → 100 | 90<sup>1✗</sup> → 100 | 100 → 100 | 100 → 100 | 90<sup>1✗</sup> → 100 | 100 → 100 | 94<sup>6✗</sup> → 99 |
| foto | 100 → 75<sup>1✗</sup> | 75<sup>1✗</sup> → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 50<sup>2✗</sup> → 100 | 100 → 100 | 92<sup>3✗</sup> → 98<sup>1✗</sup> |
| foto_exif | 75 → 100 | 50<sup>1✗</sup> → 100 | 25<sup>2✗</sup> → 100 | 100 → 100 | 75<sup>1✗</sup> → 100 | 50<sup>1✗</sup> → 100 | 50<sup>1✗</sup> → 100 | 75 → 100 | 75<sup>1✗</sup> → 100 | 100 → 100 | 68<sup>7✗</sup> → 100 |
| isdoc_v_pdf | 67 → 100 | 100 → 100 | 67 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 93 → 100 |
| rozbity_text | 100 → 100 | 0 → 75 | 25 → 100 | 0 → 100 | 0 → 75<sup>1✗</sup> | 0 → 75<sup>1✗</sup> | 0 → 100 | 0 → 100 | 25 → 75<sup>1✗</sup> | 0 → 100 | 15 → 90<sup>3✗</sup> |
| vše | 90<sup>1✗</sup> → 85<sup>4✗</sup> | 68<sup>18✗</sup> → 99 | 74<sup>13✗</sup> → 94 | 85<sup>1✗</sup> → 100 | 65<sup>18✗</sup> → 96<sup>3✗</sup> | 75<sup>12✗</sup> → 96<sup>3✗</sup> | 75<sup>9✗</sup> → 99<sup>1✗</sup> | 86 → 98<sup>2✗</sup> | 80<sup>8✗</sup> → 99<sup>1✗</sup> | 88 → 99<sup>1✗</sup> | 79<sup>80✗</sup> → 96<sup>15✗</sup> |

## Bez AI (před → po)

| vstup | dodavatel | IČO | DIČ | účet/IBAN | VS | č. dokladu | částka | vystaveno | DUZP | splatnost | celkem |
|---|---|---|---|---|---|---|---|---|---|---|---|
| text | 0 → 92<sup>1✗</sup> | 100 → 100 | 15 → 100 | 100 → 100 | 69 → 69 | 38 → 77 | 0<sup>13✗</sup> → 100 | 100 → 100 | 77 → 77 | 100 → 100 | 60<sup>13✗</sup> → 92<sup>1✗</sup> |
| sken | 0 → 62<sup>3✗</sup> | 100 → 100 | 15 → 100 | 100 → 100 | 54 → 46 | 38 → 69<sup>1✗</sup> | 8<sup>12✗</sup> → 100 | 85<sup>1✗</sup> → 92<sup>1✗</sup> | 62 → 46 | 54<sup>1✗</sup> → 77 | 52<sup>14✗</sup> → 79<sup>5✗</sup> |
| sken_spatny | 0 → 30<sup>7✗</sup> | 100 → 70 | 20 → 100 | 100 → 90 | 10 → 0<sup>1✗</sup> | 40 → 60<sup>1✗</sup> | 0<sup>10✗</sup> → 70<sup>3✗</sup> | 90<sup>1✗</sup> → 80<sup>2✗</sup> | 20 → 30 | 10 → 20 | 39<sup>11✗</sup> → 55<sup>14✗</sup> |
| sken_rot90 | 0 → 50<sup>3✗</sup> | 0 → 100 | 20 → 100 | 0 → 100 | 0 → 40 | 0 → 70<sup>2✗</sup> | 0<sup>1✗</sup> → 100 | 0 → 100 | 20 → 50 | 0 → 80 | 4<sup>1✗</sup> → 79<sup>5✗</sup> |
| sken_rot180 | 0 → 60<sup>2✗</sup> | 0 → 100 | 20 → 100 | 0 → 100 | 0<sup>1✗</sup> → 30 | 0 → 90<sup>1✗</sup> | 0<sup>1✗</sup> → 100 | 0 → 90<sup>1✗</sup> | 20 → 50 | 0 → 60 | 4<sup>2✗</sup> → 78<sup>4✗</sup> |
| sken_sikmo | 0 → 50<sup>3✗</sup> | 90<sup>1✗</sup> → 90 | 20 → 100 | 100 → 100 | 40 → 40 | 50 → 70<sup>1✗</sup> | 0<sup>10✗</sup> → 100 | 100 → 100 | 50 → 40 | 70 → 80 | 52<sup>11✗</sup> → 77<sup>4✗</sup> |
| foto | 0 → 75 | 100 → 100 | 100 → 100 | 100 → 100 | 100 → 100 | 0 → 75 | 75<sup>1✗</sup> → 75<sup>1✗</sup> | 100 → 100 | 100 → 100 | 100 → 100 | 78<sup>1✗</sup> → 92<sup>1✗</sup> |
| foto_exif | 0 → 100 | 0 → 100 | 0 → 100 | 100 → 100 | 100 → 100 | 0 → 100 | 0 → 75<sup>1✗</sup> | 0 → 75 | 100 → 100 | 100 → 100 | 40 → 95<sup>1✗</sup> |
| isdoc_v_pdf | 0 → 100 | 100 → 100 | 67 → 100 | 100 → 100 | 67 → 100 | 100 → 100 | 0<sup>3✗</sup> → 100 | 100 → 100 | 67 → 100 | 100 → 100 | 70<sup>3✗</sup> → 100 |
| rozbity_text | 0 → 0 | 0 → 0 | 25 → 25 | 0 → 0 | 0 → 0 | 0 → 0 | 0 → 0 | 0 → 0 | 25 → 25 | 0 → 0 | 5 → 5 |
| vše | 0 → 60<sup>19✗</sup> | 64<sup>1✗</sup> → 90 | 23 → 96 | 70 → 94 | 38<sup>1✗</sup> → 46<sup>1✗</sup> | 27 → 72<sup>6✗</sup> | 5<sup>51✗</sup> → 89<sup>5✗</sup> | 62<sup>2✗</sup> → 89<sup>4✗</sup> | 49 → 56 | 48<sup>1✗</sup> → 72 | 39<sup>56✗</sup> → 76<sup>35✗</sup> |


## v0.14.0

Přidává rozpis DPH po sazbách a kontrolu součtů (`totals.check_vat`, `VatLine`);
přesnost polí se nemění (kontrola jen varuje a u nesedící částky snižuje jistotu,
což dělala už v0.13.0).

## Co se převzalo z HUBu (a odkud)

| v uctokitu | z HUBu / stavisu |
|---|---|
| `vision.merge_vision` – vision doplňuje, nepřebíjí; čísla z obrázku musí stát v textu | `extraction._merge_vision` |
| `vision.obviously_wrong` (+ nově účet mod 11), `value_in_text`, `nul_damaged` | `_obviously_wrong`, `_value_in_text`, `_nul_damaged` |
| `vision.call_vision` – opakování po selhání / studeném startu | `_maybe_vision_fallback` (2 pokusy) |
| `pipeline._vision_rescue` – textové PDF pod jistotou 0,6 dostane obrázek | `_maybe_vision_fallback` (práh) |
| `guards.fix_own_identity`, `other_supplier_ico`, `take_supplier_from`, `clear_own_details` | `_supplier_looks_like_us`, `_take_supplier_from_vision`, `_other_valid_ico`; stavis `ochrany.py` |
| `guards.drop_invented_account`, `ask_account` (dva dotazy, jen shoda + mod 11) | `_drop_invented_account`, `_maybe_payment_fallback`; stavis `ochrany.py` |
| `guards.says_auto_charge`, `names_match`, `account_key` | `services.says_auto_charge`, `risk._names_match`; stavis `ochrany.py` |
| `memory.find_known`, `reconcile_with_known`, `boost_known_supplier` | `risk.reconcile_with_known_supplier`, `boost_known_supplier` |
| `guards.degraded` – pojistka proti zhoršení při opakovaném vytěžení | `run_extraction` (ztracený zdroj + nižší jistota) |
| `images.prepare_photo` (EXIF, HEIC, zmenšení, kontrast) | stavis `doklady/obrazy.py` |

Nové (nebylo nikde): OCR s otočením (OSD ověřené věrohodností textu), narovnáním
a `ces+eng`; OCR + vision u skenu najednou s `raw_text` z OCR; jistota OCR rozhoduje
spor text × obrázek; vision vidí první i poslední stránku; rekapitulace DPH
(`totals.py`); ISDOC/Factur-X přiložený v PDF (`einvoice.py`); poznání paragonu
placeného hotově; heuristika částky bez záhlaví sloupce, IČO ve slitých sloupcích
a název dodavatele bez AI.

## Co se vědomě nepřevzalo

| co | proč |
|---|---|
| Zápočty, self-billing, `reclassify_settlement` | Specifické pro HUB (MX-NET); stavis je nemá. uctokit má `offset.py` pro rozbor zápočtu, rozhodování o druhu dokladu je věc aplikace. |
| Učení z oprav (`learn_from_correction`, `STABLE_FIELDS`) | Vázané na HUB model `Supplier` s počty oprav; stavis má vlastní vzory dodavatelů (`uceni.py`). Kandidát na sjednocení, až budou oba přístupy porovnané. |
| `_useful_warnings` (filtr šumu varování) | Rozhodnutí UI aplikace, co ukázat; uctokit varování jen vrací. |
| Render přes sandbox (`apps/core/pdf.py`), `extract_runner` | Bezpečnostní infrastruktura HUBu (izolace nativních knihoven). uctokit renderuje přes pypdfium2; HUB si vlastní render nechává. |
| `_supplier_looks_like_us` podle názvu z ARES | uctokit nevolá rejstříky sám; názvy „nás" předává aplikace v `OwnIdentity`, název dodavatele dohledává přes `supplier_name_lookup`. |
| Číslo objednávky, `isdoc_totals` v `run_extraction` | Mimo vytěžovaná pole; `isdoc.parse_amounts` už v uctokitu je. |

## Dopad na HUB

HUB volá `extract()` bez vision modelu (vision je u něj až vlastní fallback), bez
`own_identity` a bez `known_suppliers` – nové volitelné kroky se ho netýkají.
Mění se pro něj: OCR skenů (otočení, narovnání, `ces+eng`, 300 dpi přes pypdfium2),
heuristiky (částka, IČO ve slitých sloupcích, název), kontrola rekapitulace DPH
(nové varování), poznání paragonu (`payment_in_cash`) a ISDOC/Factur-X v PDF
(metoda `isdoc+…`). Testy HUBu proti v0.13.0: viz výsledek níže.

HUB `apps.invoices` proti v0.13.0 i v0.14.0 (včetně posledního zpřísnění heuristik): **2316 testů OK**. hcbruntal `accounting payments` nad SQLite: 1246/1247 OK, jediný pád (`test_search_by_supplier_number_and_vs`) padá stejně i s v0.12.0 – se změnou nesouvisí.
