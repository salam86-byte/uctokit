"""Sken z fotky dokladu a kontrola čitelnosti fotky (v0.21.0).

Volitelný doplněk k ``images.prepare_photo`` – nic v balíku ho nevolá samo::

    from uctokit.invoices import scan

    result = scan.make_scan(content)       # ořez + srovnání + světlo
    copy = result.content or images.prepare_photo(content)

    quality = scan.photo_quality(content)  # "too_far" / "blurry" / "bad_light"
    if quality.problem:
        ...

Zásady:

* **Věrnost.** Jen geometrie, světlo a kontrast. Nic se nedokresluje ani
  nedoostřuje – u dokladu by změněná číslice byla horší než nečitelná.
* **Radši neoříznuto než uříznutá částka.** Kde okraje nejsou jisté, papír
  přesahuje fotku nebo by za okrajem zůstal text, sken nevznikne a volající
  použije celou fotku. Důvod je v ``ScanResult.reason``.
* **Mírná kontrola.** ``photo_quality`` hlásí jen jasně špatné fotky; zbytečné
  hlášky se lidé naučí odklikávat.

Jen Pillow (je v jádru), bez NumPy a OpenCV.
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field

from . import images

logger = logging.getLogger(__name__)

# --- Nálezy kontroly fotky ---------------------------------------------------

TOO_FAR = "too_far"
BLURRY = "blurry"
BAD_LIGHT = "bad_light"

# --- Proč sken nevznikl (``reason``) -----------------------------------------

UNREADABLE = "unreadable"      # obrázek nejde otevřít
NO_EDGES = "no_edges"          # okraje papíru se nenašly, nebo nejsou jisté
CUT_OFF = "cut_off"            # papír přesahuje okraj fotky
TEXT_OUTSIDE = "text_outside"  # za okrajem by zůstal text (i druhá účtenka)
NO_TEXT = "no_text"            # světlá plocha bez textu – nejspíš to není doklad

# --- Prahy: jediné místo, kde se ladí ----------------------------------------

# Okraje se hledají na malém obrázku, text na větším (delší strana v bodech).
_EDGE_SIDE = 400
_TEXT_SIDE = 900

_MIN_PAGE_AREA = 0.01       # menší světlá plocha není doklad
_MIN_FILL = 0.88            # jak dobře papír vyplní nalezený čtyřúhelník
_ANGLES = (55.0, 125.0)     # rohy papíru foceného zešikma
_EDGE_STEP = (4, 0.08, 12)  # o kolik je papír světlejší než okolí: aspoň 4 úrovně
                            # (zrnění), jinak 8 % úrovně papíru, víc než 12 netřeba
_EDGE_SHARE = 0.70          # na jaké části každé strany to musí platit
_INK_STEP = 18              # o kolik je písmo tmavší než papír kolem
_MIN_INK = 0.002            # podíl písma na dokladu
_MAX_INK_OUTSIDE = 0.03     # písmo za okrajem vůči písmu na dokladu
_PAPER_LIKE = 0.35          # okolí světlé jako papír (i papír ve stínu)
_INK_ALIKE = 0.5            # písmo vedle má aspoň půlku kontrastu toho na dokladu…
_INK_RATIO = (0.10, 0.40)   # …v těchto mezích; léta dřeva bývají slabší

_FAR_AREA = 0.10            # doklad zabírá méně než desetinu fotky…
_FAR_SIDE = 0.60            # …a na délku by se dalo jít blíž
_BLUR_SIDE = 1000           # na jakou šířku dokladu se měří ostrost
_STROKE = 36                # nejširší tah písma při té šířce (i rozmazaný)
_MIN_SHARPNESS = 0.15       # nejprudší přechod ku kontrastu písma
_MIN_BLUR_TILES = 8         # z méně míst s písmem se ostrost nesoudí
_DARK_LEVEL = 60            # nejsvětlejší místa dokladu (0–255)
_GLARE_SHARE = 0.12         # podíl vypálené plochy dokladu…
_GLARE_PAPER = 205          # …když zbytek papíru vypálený není

_TARGET_PAPER = 246         # jak světlý je papír ve skenu
_MAX_BLACK = 140            # nejvyšší úroveň, která se ještě stáhne na černou


@dataclass(frozen=True)
class PageSearch:
    """Kde je na fotce papír. ``corners`` jsou podíly šířky a výšky (0–1)
    v pořadí vlevo nahoře, vpravo nahoře, vpravo dole, vlevo dole."""

    corners: tuple = ()
    reason: str = ""
    area: float = 0.0  # podíl plochy fotky

    @property
    def found(self) -> bool:
        return bool(self.corners) and not self.reason


@dataclass(frozen=True)
class ScanResult:
    """``content`` = JPEG skenu, nebo ``None`` a v ``reason`` proč."""

    content: bytes | None = None
    reason: str = ""
    corners: tuple = ()
    quality: PhotoQuality | None = None  # jen s ``with_quality=True``

    @property
    def ok(self) -> bool:
        return self.content is not None


@dataclass(frozen=True)
class PhotoQuality:
    """``problem`` je nejvážnější nález, nebo prázdný text. ``problems``
    všechny, ``measured`` naměřené hodnoty (pro ladění prahů)."""

    problem: str = ""
    problems: tuple = ()
    measured: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.problem


# --- Veřejné funkce ----------------------------------------------------------


def find_page(image) -> PageSearch:
    """Najde na otevřeném (narovnaném) obrázku okraje papíru."""
    from PIL import Image

    rgb = images.to_rgb(image)
    small = _shrink(rgb, _EDGE_SIDE, Image.Resampling.BOX)
    quad, reason = _best_quad(small)
    if quad is None:
        return PageSearch(reason=reason)
    width, height = small.size
    quad = _grown(quad)
    corners = tuple((min(1.0, max(0.0, x / width)), min(1.0, max(0.0, y / height))) for x, y in quad)
    area = _area(quad) / (width * height)
    return PageSearch(corners=corners, reason=_text_check(rgb, corners), area=area)


def make_scan(content: bytes, *, max_side: int = images.PHOTO_MAX_SIDE,
              quality: int = images.PHOTO_JPEG_QUALITY,
              with_quality: bool = False) -> ScanResult:
    """Fotka → oříznutý, do obdélníku srovnaný JPEG se světlým papírem.

    Nikdy nevyhazuje. Bez jistých okrajů vrátí ``content=None`` a důvod –
    volající pak použije ``images.prepare_photo`` (celou fotku).
    ``with_quality`` přidá i výsledek :func:`photo_quality`, bez druhého
    otevírání fotky.
    """
    image = images.open_upright(content)
    if image is None:
        return ScanResult(reason=UNREADABLE)
    try:
        image = images.to_rgb(image)
        page = find_page(image)
        checked = _quality(image, page) if with_quality else None
        if not page.found:
            return ScanResult(reason=page.reason, corners=page.corners, quality=checked)
        flat = _even_light(_straighten(image, page.corners, max_side))
        return ScanResult(content=images.to_jpeg(flat, quality), corners=page.corners,
                          quality=checked)
    except Exception as exc:
        logger.warning("Sken z fotky se nepodařil: %s: %s", type(exc).__name__, exc)
        return ScanResult(reason=UNREADABLE)


def photo_quality(content: bytes) -> PhotoQuality:
    """Je fotka dokladu čitelná? Nikdy nevyhazuje; co nejde posoudit, projde."""
    image = images.open_upright(content)
    if image is None:
        return PhotoQuality()
    try:
        image = images.to_rgb(image)
        return _quality(image, find_page(image))
    except Exception as exc:
        logger.warning("Čitelnost fotky nejde posoudit: %s: %s", type(exc).__name__, exc)
        return PhotoQuality()


# --- Hledání papíru ----------------------------------------------------------


def _shrink(image, side: int, resample):
    """Zmenšená kopie (nikdy nezvětšuje)."""
    scale = side / max(image.size)
    if scale >= 1:
        return image.copy()
    size = tuple(max(1, round(s * scale)) for s in image.size)
    return image.resize(size, resample, reducing_gap=2.0)


def _whiteness(rgb):
    """Nejtmavší z barevných složek. Bílý papír má všechny vysoko, světlé
    dřevo nebo kůže mají málo modré – v šedé by s papírem splynuly."""
    from PIL import ImageChops

    r, g, b = rgb.split()
    return ImageChops.darker(ImageChops.darker(r, g), b)


def _close(gray, size: int):
    """Zaplní tmavé tahy (písmo) okolní úrovní papíru."""
    return _lowest(_highest(gray, size), size)


def _highest(gray, size: int):
    """Nejsvětlejší bod čtverce ``size`` × ``size`` kolem každého bodu.

    Totéž co ``MaxFilter(size)``, jen po krocích 3 × 3 – velké okno je
    v Pillow několikrát pomalejší.
    """
    from PIL import ImageFilter

    for _ in range(size // 2):
        gray = gray.filter(ImageFilter.MaxFilter(3))
    return gray


def _lowest(gray, size: int):
    """Nejtmavší bod čtverce (viz :func:`_highest`)."""
    from PIL import ImageFilter

    for _ in range(size // 2):
        gray = gray.filter(ImageFilter.MinFilter(3))
    return gray


def _otsu(histogram, start: int = 0, stop: int = 256) -> int | None:
    """Práh mezi tmavou a světlou částí histogramu (Otsu) v rozsahu úrovní."""
    total = sum(histogram[start:stop])
    if not total:
        return None
    overall = sum(i * histogram[i] for i in range(start, stop))
    best, threshold, count, summed = 0.0, None, 0, 0
    for i in range(start, stop - 1):
        count += histogram[i]
        summed += i * histogram[i]
        rest = total - count
        if not count or not rest:
            continue
        between = count * rest * (summed / count - (overall - summed) / rest) ** 2
        if between > best:
            best, threshold = between, i
    return threshold


def _best_quad(small):
    """Nejlepší čtyřúhelník papíru v bodech malého obrázku, nebo důvod proč ne."""
    from PIL import ImageFilter

    quads = []
    cut_area = 0.0
    channels = [_close(channel, 7).filter(ImageFilter.GaussianBlur(1))
                for channel in (_whiteness(small), small.convert("L"))]
    # Stín přes půl stolu je větší rozdíl než papír proti stolu – totéž
    # ještě jednou s vyrovnaným světlem.
    for plain in channels + [_leveled(channel) for channel in channels]:
        histogram = plain.histogram()
        first = _otsu(histogram)
        if first is None:
            continue
        # Vyšší práh: papír na světlém stole vedle tmavé podlahy. Nižší:
        # papír zčásti ve stínu (přehyb) – vyhraje větší, celá plocha.
        higher = _otsu(histogram, first + 1)
        lower = _otsu(histogram, 0, first + 1)
        for threshold in {first, higher, lower} - {None}:
            mask = plain.point([255 if i > threshold else 0 for i in range(256)])
            mask = _highest(_lowest(mask, 5), 5)
            for rows, pixels, touches in _components(mask):
                if touches:
                    cut_area = max(cut_area, pixels)
                    continue
                quad = _paper_quad(rows, pixels, plain)
                if quad is not None:
                    quads.append(quad)
    if not quads:
        cut = cut_area > 0.15 * small.width * small.height
        return None, CUT_OFF if cut else NO_EDGES
    # Největší nález, aby nechyběl kus ve stínu. Z těch, co se liší jen
    # o rozmazanou hranu, ten nejtěsnější – ve skenu nezbude proužek stolu.
    largest = max(quads, key=_area)
    same = [q for q in quads if all(math.dist(a, b) <= 5 for a, b in zip(q, largest))]
    return min(same, key=_area), ""


def _leveled(gray):
    """Úroveň každého bodu vůči širokému okolí (128 = stejná)."""
    from PIL import Image, ImageFilter

    around = gray.filter(ImageFilter.GaussianBlur(max(gray.size) / 6))
    data = bytes(min(255, 128 * (value + 2) // (wide + 2))
                 for value, wide in zip(gray.tobytes(), around.tobytes()))
    return Image.frombytes("L", gray.size, data)


def _components(mask, smallest: float | None = None):
    """Souvislé světlé plochy: (krajní body řádků, počet bodů, dotýká se okraje)."""
    width, height = mask.size
    data = bytearray(mask.tobytes())
    if smallest is None:
        smallest = _MIN_PAGE_AREA * width * height
    found = []
    position = data.find(255)
    while position != -1:
        data[position] = 0
        stack = [position]
        rows: dict[int, list[int]] = {}
        pixels = edge = 0
        while stack:
            p = stack.pop()
            y, x = divmod(p, width)
            pixels += 1
            span = rows.get(y)
            if span is None:
                rows[y] = [x, x]
            elif x < span[0]:
                span[0] = x
            elif x > span[1]:
                span[1] = x
            if x == 0 or y == 0 or x == width - 1 or y == height - 1:
                edge += 1
            if x and data[p - 1]:
                data[p - 1] = 0
                stack.append(p - 1)
            if x < width - 1 and data[p + 1]:
                data[p + 1] = 0
                stack.append(p + 1)
            if y and data[p - width]:
                data[p - width] = 0
                stack.append(p - width)
            if y < height - 1 and data[p + width]:
                data[p + width] = 0
                stack.append(p + width)
        if pixels >= smallest:
            found.append((rows, pixels, edge > 0))
        position = data.find(255, position)
    return found


def _paper_quad(rows, pixels, plain):
    """Čtyřúhelník kolem plochy, pokud vypadá jako list papíru; jinak ``None``."""
    # Body jsou čtverečky, ne tečky: pravý a dolní okraj je o bod dál.
    points = [(x + dx, y + dy) for y, (left, right) in rows.items()
              for x, dx in ((left, 0), (right, 1)) for dy in (0, 1)]
    quad = _enclosing_quad(_hull(points))
    if quad is None or pixels < _MIN_FILL * _area(quad):
        return None
    if not all(_ANGLES[0] <= angle <= _ANGLES[1] for angle in _quad_angles(quad)):
        return None
    width, height = plain.size
    slack = 0.02 * max(width, height)
    if any(not (-slack <= x <= width + slack and -slack <= y <= height + slack) for x, y in quad):
        return None
    quad = _ordered(quad)
    return quad if _clear_edges(quad, plain) else None


def _hull(points):
    """Konvexní obal (Andrew), proti směru i po směru jedním průchodem."""
    points = sorted(set(points))
    if len(points) < 3:
        return points

    def half(sequence):
        chain = []
        for p in sequence:
            while len(chain) >= 2 and _cross(chain[-2], chain[-1], p) <= 0:
                chain.pop()
            chain.append(p)
        return chain[:-1]

    return half(points) + half(reversed(points))


def _cross(o, a, b) -> float:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _area(polygon) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1]
                   for a, b in zip(polygon, polygon[1:] + polygon[:1]))) / 2


def _enclosing_quad(hull):
    """Obal zjednodušený na čtyři strany. Strany se jen odebírají a sousední
    prodlužují, takže čtyřúhelník obal vždy **obsahuje** – nic neuřízne."""
    polygon = list(hull)
    if len(polygon) < 4:
        return None
    while len(polygon) > 4:
        best = None
        n = len(polygon)
        for i in range(n):
            a, b, c, d = (polygon[(i + k) % n] for k in range(4))
            corner = _meeting(a, b, c, d)
            if corner is None:
                continue
            extra = abs(_cross(b, c, corner)) / 2
            if best is None or extra < best[0]:
                best = (extra, i, corner)
        if best is None:
            return None
        _, i, corner = best
        drop = {(i + 1) % n, (i + 2) % n}
        polygon = [corner if k == (i + 1) % n else p
                   for k, p in enumerate(polygon) if k not in drop or k == (i + 1) % n]
    return polygon


def _meeting(a, b, c, d):
    """Průsečík prodloužení stran ab a dc za stranou bc (``None`` = nesbíhají se)."""
    ux, uy = b[0] - a[0], b[1] - a[1]
    vx, vy = c[0] - d[0], c[1] - d[1]
    denominator = ux * vy - uy * vx
    if abs(denominator) < 1e-9:
        return None
    t = ((d[0] - a[0]) * vy - (d[1] - a[1]) * vx) / denominator
    s = ((d[0] - a[0]) * uy - (d[1] - a[1]) * ux) / denominator
    if t < 1 - 1e-9 or s < 1 - 1e-9:
        return None
    return a[0] + t * ux, a[1] + t * uy


def _quad_angles(quad):
    for i in range(4):
        before, here, after = quad[i - 1], quad[i], quad[(i + 1) % 4]
        a = math.atan2(before[1] - here[1], before[0] - here[0])
        b = math.atan2(after[1] - here[1], after[0] - here[0])
        angle = abs(math.degrees(a - b)) % 360
        yield min(angle, 360 - angle)


def _ordered(quad):
    """Rohy po směru hodin od levého horního (podle pootočení do 45°)."""
    cx = sum(p[0] for p in quad) / 4
    cy = sum(p[1] for p in quad) / 4
    quad = sorted(quad, key=lambda p: math.atan2(p[1] - cy, p[0] - cx))

    def tilt(start):
        a, b = quad[start], quad[(start + 1) % 4]
        d, c = quad[(start + 3) % 4], quad[(start + 2) % 4]
        # Horní i dolní strana mají mířit doprava.
        return abs(math.atan2(b[1] - a[1] + c[1] - d[1], b[0] - a[0] + c[0] - d[0]))

    start = min(range(4), key=tilt)
    return [quad[(start + k) % 4] for k in range(4)]


def _grown(quad, margin: float = 1.0):
    """Rohy posunuté o bod ven: radši proužek stolu než uříznutý okraj."""
    cx = sum(p[0] for p in quad) / 4
    cy = sum(p[1] for p in quad) / 4
    return [(x + math.copysign(margin, x - cx), y + math.copysign(margin, y - cy)) for x, y in quad]


def _clear_edges(quad, plain) -> bool:
    """Je papír po celé délce každé strany zřetelně světlejší než okolí –
    a končí ta hrana v rozích? Hrana stínu běží dál po stole."""
    width, height = plain.size
    pixels = plain.load()
    cx = sum(p[0] for p in quad) / 4
    cy = sum(p[1] for p in quad) / 4
    lowest, share, enough = _EDGE_STEP

    def lighter(points, nx, ny, depth) -> tuple[int, int]:
        """(kolik míst je uvnitř světlejších, kolik se jich dalo změřit)"""
        good = total = 0
        for x, y in points:
            inner = int(x + nx * depth), int(y + ny * depth)
            outer = int(x - nx * 4), int(y - ny * 4)
            if not all(0 <= px < width and 0 <= py < height for px, py in (inner, outer)):
                continue
            total += 1
            level = pixels[inner]
            good += level - pixels[outer] >= max(lowest, min(enough, share * level))
        return good, total

    for i in range(4):
        (x1, y1), (x2, y2) = quad[i], quad[(i + 1) % 4]
        dx, dy = x2 - x1, y2 - y1
        length = math.hypot(dx, dy)
        if length < 8:
            return False
        nx, ny = dy / length, -dx / length
        if nx * (cx - x1) + ny * (cy - y1) < 0:
            nx, ny = -nx, -ny  # dovnitř
        depth = 3 + 0.02 * length
        steps = max(10, int(length / 3))
        along = [0.05 + 0.9 * k / (steps - 1) for k in range(steps)]
        good, total = lighter([(x1 + t * dx, y1 + t * dy) for t in along], nx, ny, depth)
        if total < steps / 2 or good < _EDGE_SHARE * total:
            return False
        for x, y, sign in ((x1, y1, -1), (x2, y2, 1)):
            beyond = [(x + sign * dx / length * k, y + sign * dy / length * k) for k in range(8, 33)]
            good, total = lighter(beyond, nx, ny, depth)
            if total >= 10 and good > 0.8 * total:
                return False
    return True


def _text_check(rgb, corners) -> str:
    """Je písmo na papíru a není žádné vedle něj? Vrací důvod proti, nebo „“."""
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageStat

    small = _shrink(rgb, _TEXT_SIDE, Image.Resampling.BOX)
    size = small.size
    # Písmo v šedé (léta dřeva jsou v modré složce mnohem výraznější),
    # „je to papír?“ podle bělosti.
    gray = small.convert("L").filter(ImageFilter.GaussianBlur(0.8))  # zrnění není písmo
    plain = _close(gray, 9)
    white = _close(_whiteness(small), 9)
    ink = ImageChops.subtract(plain, gray).point([255 if i >= _INK_STEP else 0 for i in range(256)])

    area = Image.new("L", size, 0)
    ImageDraw.Draw(area).polygon([(x * size[0], y * size[1]) for x, y in corners], fill=255)
    # Samotná hrana papíru není písmo: pár bodů kolem ní se vynechá.
    inside, around = _lowest(area, 9), _highest(area, 13)
    inside_pixels = inside.histogram()[255]
    if not inside_pixels:
        return NO_EDGES
    level = ImageStat.Stat(plain, inside).median[0]
    ink_inside = ImageChops.multiply(ink, inside).histogram()[255]
    if ink_inside:
        depth = ImageStat.Stat(ImageChops.subtract(plain, gray), ImageChops.multiply(ink, inside))
        ratio = min(_INK_RATIO[1], max(_INK_RATIO[0], _INK_ALIKE * depth.median[0] / max(1, level)))
        # Vedle se kontrast měří vůči místnímu světlu – papír může být ve stínu.
        darker = ImageChops.subtract(plain.point(
            [max(0, int(min(i * (1 - ratio), i - 10))) for i in range(256)]), gray)
        paper = ImageStat.Stat(white, inside).median[0]
        paper_like = white.point([255 if i >= _PAPER_LIKE * paper else 0 for i in range(256)])
        outside = ImageChops.multiply(darker.point([255 if i else 0 for i in range(256)]), paper_like)
        outside = _letters(ImageChops.multiply(outside, ImageChops.invert(around)))
        if outside > max(_MAX_INK_OUTSIDE * ink_inside, 0.0002 * size[0] * size[1]):
            return TEXT_OUTSIDE
    if ink_inside < _MIN_INK * inside_pixels and not _ink_in_detail(rgb, corners):
        return NO_TEXT
    return ""


def _letters(mask) -> int:
    """Kolik bodů masky tvoří písmena a slova. Dlouhé tenké čáry (léta dřeva,
    spáry) a osamocené tečky text nejsou."""
    count = 0
    for rows, pixels, _ in _components(mask, smallest=5):
        tall = max(rows) - min(rows) + 1
        wide = max(r[1] for r in rows.values()) - min(r[0] for r in rows.values()) + 1
        short, long = sorted((tall, wide))
        if short >= 3 and long <= 8 * short and long <= 0.15 * max(mask.size):
            count += pixels
    return count


def _ink_in_detail(rgb, corners) -> bool:
    """Písmo na dokladu foceném z dálky je vidět až v plném rozlišení."""
    from PIL import ImageChops, ImageFilter

    gray = _whiteness(_straighten(rgb, corners, max(rgb.size), _TEXT_SIDE))
    # Bez okrajů (proužek stolu není písmo) a bez zrnění.
    edge = round(0.04 * min(gray.size))
    gray = gray.crop((edge, edge, gray.width - edge, gray.height - edge)).filter(ImageFilter.GaussianBlur(1.2))
    ink = ImageChops.subtract(_close(gray, 9), gray).histogram()
    return sum(ink[_INK_STEP:]) >= _MIN_INK * gray.width * gray.height


# --- Sken --------------------------------------------------------------------


def _perspective(size, quad):
    """Koeficienty ``Image.transform(PERSPECTIVE)``: obdélník ``size`` ← ``quad``."""
    width, height = size
    matrix, right = [], []
    for (x, y), (u, v) in zip(((0, 0), (width, 0), (width, height), (0, height)), quad):
        matrix.append([x, y, 1, 0, 0, 0, -u * x, -u * y])
        right.append(u)
        matrix.append([0, 0, 0, x, y, 1, -v * x, -v * y])
        right.append(v)
    n = 8
    for i in range(n):
        pivot = max(range(i, n), key=lambda r: abs(matrix[r][i]))
        matrix[i], matrix[pivot] = matrix[pivot], matrix[i]
        right[i], right[pivot] = right[pivot], right[i]
        for r in range(i + 1, n):
            factor = matrix[r][i] / matrix[i][i]
            right[r] -= factor * right[i]
            for c in range(i, n):
                matrix[r][c] -= factor * matrix[i][c]
    solution = [0.0] * n
    for i in reversed(range(n)):
        rest = sum(matrix[i][c] * solution[c] for c in range(i + 1, n))
        solution[i] = (right[i] - rest) / matrix[i][i]
    return solution


def _straighten(image, corners, max_side: int, short_side: int = 0):
    """Vyřízne papír z fotky v plném rozlišení a srovná ho do obdélníku."""
    from PIL import Image

    def measure(quad):
        a, b, c, d = quad
        return (max(math.dist(a, b), math.dist(d, c)), max(math.dist(a, d), math.dist(b, c)))

    quad = [(x * image.width, y * image.height) for x, y in corners]
    width, height = measure(quad)
    if short_side:
        max_side = min(max_side, round(short_side * max(width, height) / max(1, min(width, height))))
    # Převzorkování samo nevyhlazuje: velkou fotku nejdřív zmenšit průměrem.
    factor = int(max(width, height) // max_side)
    if factor > 1:
        image = image.reduce(factor)
        quad = [(x / factor, y / factor) for x, y in quad]
        width, height = width / factor, height / factor
    size = (max(1, round(width)), max(1, round(height)))
    flat = image.transform(size, Image.Transform.PERSPECTIVE, _perspective(size, quad),
                           Image.Resampling.BICUBIC, fillcolor="white")
    flat.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return flat


def _percentile(histogram, share: float) -> int:
    limit, count = share * sum(histogram), 0
    for level, pixels in enumerate(histogram):
        count += pixels
        if count >= limit and count:
            return level
    return 255


def _even_light(image):
    """Vyrovná stín přes doklad, zesvětlí papír a ztmaví písmo.

    Zesílení je pro všechny barvy stejné (razítko zůstane modré) a omezené:
    velká tmavá plocha (logo, inverzní řádek) nesmí zmizet jako stín.
    """
    from PIL import Image, ImageChops, ImageFilter

    gray = image.convert("L")
    small = _shrink(gray, 200, Image.Resampling.BOX)
    light = _highest(small, 9).filter(ImageFilter.GaussianBlur(6))
    floor = max(40, _percentile(light.histogram(), 0.75) // 2)
    light = light.resize(image.size, Image.Resampling.BILINEAR)
    # Pillow neumí dělit: výsledek = fotka + fotka × (zesílení − 1) po částech 0–1.
    gain = [max(0.0, min(3.0, _TARGET_PAPER / max(i, floor) - 1)) for i in range(256)]
    result = image
    for part in range(math.ceil(max(gain))):
        share = light.point([round(255 * max(0.0, min(1.0, g - part))) for g in gain])
        result = ImageChops.add(result, ImageChops.multiply(image, Image.merge("RGB", (share,) * 3)))
    black = min(_MAX_BLACK, _percentile(result.convert("L").histogram(), 0.01))
    scale = 255 / (255 - black)
    return result.point([max(0, min(255, round((i - black) * scale))) for i in range(256)] * 3)


# --- Čitelnost fotky ---------------------------------------------------------


def _tile_peak(gray, levels: int, brightest: bool):
    """Nejvyšší (nejnižší) hodnota v dlaždicích 2**levels bodů."""
    from PIL import Image, ImageFilter

    peak = ImageFilter.MaxFilter(3) if brightest else ImageFilter.MinFilter(3)
    for _ in range(levels):
        gray = gray.filter(peak)
        gray = gray.resize((max(1, gray.width // 2), max(1, gray.height // 2)), Image.Resampling.NEAREST)
    return gray.tobytes()


def _sharpness(gray) -> float | None:
    """Nejprudší přechod sousedních bodů ku kontrastu, v obou směrech.

    Ostré písmo přejde z papíru do černé během bodu či dvou, rozmazané
    pozvolna. Bere se horší ze směrů – pohyb rozmaže jen jeden. ``None`` =
    písma je málo na to, aby šlo soudit.
    """
    from PIL import Image, ImageChops, ImageFilter

    levels = 5
    width, height = gray.size
    if min(width, height) < 2 ** levels * 2:
        return None
    # Zrnění ze šera je samo o sobě „ostré“ a rozmazané písmo by schovalo.
    gray = gray.filter(ImageFilter.GaussianBlur(1.2))
    # Jen tmavé tahy na světlém: pozvolná hrana stínu není rozmazané písmo.
    # Úroveň papíru stačí ve čtvrtinovém rozlišení – je mnohem rychlejší.
    paper = _close(gray.resize((width // 4, height // 4), Image.Resampling.BOX), _STROKE // 4 | 1)
    gray = ImageChops.subtract(paper.resize(gray.size, Image.Resampling.BILINEAR), gray)
    low = _tile_peak(gray, levels, brightest=False)
    high = _tile_peak(gray, levels, brightest=True)
    results = []
    for dx, dy in ((1, 0), (0, 1)):
        shifted = gray.crop((dx, dy, width, height))
        step = ImageChops.difference(gray.crop((0, 0, width - dx, height - dy)), shifted)
        whole = gray.copy()
        whole.paste(0, (0, 0, width, height))
        whole.paste(step, (0, 0))
        steep = _tile_peak(whole, levels, brightest=True)
        ratios = sorted(s / (h - l) for s, h, l in zip(steep, high, low) if h - l >= 2 * _INK_STEP)
        if len(ratios) < _MIN_BLUR_TILES:
            return None
        results.append(ratios[int(0.75 * (len(ratios) - 1))])
    return min(results)


def _quality(rgb, page: PageSearch) -> PhotoQuality:
    from PIL import Image

    # Text vedle papíru ořez zakáže, ale poloha papíru známá je.
    known = bool(page.corners) and page.reason != NO_TEXT
    if known:
        flat = _straighten(rgb, page.corners, max(rgb.size), _BLUR_SIDE)
    else:
        flat = _shrink(rgb, round(_BLUR_SIDE * max(rgb.size) / min(rgb.size)), Image.Resampling.BOX)
    gray = flat.convert("L")
    histogram = gray.histogram()
    pixels = gray.width * gray.height
    measured = {
        "area": round(page.area, 3) if known else None,
        "light": _percentile(histogram, 0.95),
        "paper": _percentile(histogram, 0.5),
        "burnt": round(sum(histogram[252:]) / pixels, 3),
        "sharpness": None,
    }
    problems = []
    if measured["light"] < _DARK_LEVEL:
        problems.append(BAD_LIGHT)
    elif known and measured["burnt"] >= _GLARE_SHARE and measured["paper"] < _GLARE_PAPER:
        problems.append(BAD_LIGHT)
    # Více papírů na fotce: malý kus nic neříká o vzdálenosti.
    if page.found and page.area < _FAR_AREA:
        xs, ys = zip(*((x * rgb.width, y * rgb.height) for x, y in page.corners))
        if max(max(xs) - min(xs), max(ys) - min(ys)) < _FAR_SIDE * max(rgb.size):
            problems.append(TOO_FAR)
    sharpness = _sharpness(gray)
    if sharpness is not None:
        measured["sharpness"] = round(sharpness, 3)
        if sharpness < _MIN_SHARPNESS:
            problems.append(BLURRY)
    return PhotoQuality(problems[0] if problems else "", tuple(problems), measured)
