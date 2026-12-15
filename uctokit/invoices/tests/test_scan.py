"""Sken z fotky a kontrola čitelnosti (v0.21.0). Jen vyrobené obrázky."""

import functools
import hashlib
import io
import math
import random
import unittest

from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageFont

from uctokit.invoices import images, scan

SIZE = (1200, 1600)
# Rohy účtenky na fotce (podíly): mírně šikmo, pootočená, zdálky.
TILTED = ((.25, .08), (.74, .11), (.79, .93), (.19, .90))
ROTATED = ((.33, .07), (.80, .17), (.62, .94), (.13, .82))
FAR = ((.42, .38), (.56, .39), (.555, .60), (.41, .59))
WOOD, DARK, WHITE = (150, 105, 70), (62, 60, 64), (232, 231, 228)
MARKS = {"red": (.06, .03), "lime": (.94, .03), "blue": (.94, .97), "magenta": (.06, .97)}


@functools.lru_cache
def _grain(size, strength):
    return Image.merge("RGB", (Image.effect_noise(size, strength),) * 3)


def receipt(width=700, height=1500, paper=(246, 246, 243), ink=40, marks=False, text=True):
    """Vymyšlená účtenka; ``marks`` = barevné značky u rohů."""
    image = Image.new("RGB", (width, height), paper)
    draw = ImageDraw.Draw(image)
    rnd = random.Random(1)
    font = ImageFont.load_default(26)
    y = 90
    while text and y < height - 120:
        draw.text((40, y), f"Polozka {rnd.randint(100, 999)}", font=font, fill=(ink,) * 3)
        draw.text((width - 170, y), f"{rnd.randint(10, 999)},{rnd.randint(10, 99)}",
                  font=font, fill=(ink,) * 3)
        y += 42
    if marks:
        for color, (x, y) in MARKS.items():
            cx, cy = x * width, y * height
            draw.ellipse((cx - 14, cy - 14, cx + 14, cy + 14), fill=color)
    return image


def place(photo, paper, quad):
    """Položí papír do fotky na dané rohy (opačná úloha než srovnání)."""
    corners = [(x * photo.width, y * photo.height) for x, y in quad]
    target = [(0, 0), (paper.width, 0), (paper.width, paper.height), (0, paper.height)]
    matrix = _solve(corners, target)
    layer = paper.transform(photo.size, Image.Transform.PERSPECTIVE, matrix, Image.Resampling.BICUBIC)
    mask = Image.new("L", paper.size, 255).transform(
        photo.size, Image.Transform.PERSPECTIVE, matrix, Image.Resampling.BICUBIC)
    photo.paste(layer, (0, 0), mask)
    return photo


def _solve(points, targets):
    rows = []
    for (x, y), (u, v) in zip(points, targets):
        rows.append([x, y, 1, 0, 0, 0, -u * x, -u * y, u])
        rows.append([0, 0, 0, x, y, 1, -v * x, -v * y, v])
    for i in range(8):
        pivot = max(range(i, 8), key=lambda r: abs(rows[r][i]))
        rows[i], rows[pivot] = rows[pivot], rows[i]
        rows[i] = [value / rows[i][i] for value in rows[i]]
        for r in range(8):
            if r != i:
                rows[r] = [a - rows[r][i] * b for a, b in zip(rows[r], rows[i])]
    return [row[8] for row in rows]


def jpeg(image, noise=6):
    """Fotka se zrněním, jak ji uloží telefon."""
    if noise:
        image = ImageChops.add(image, _grain(image.size, noise), 1, -128)
    out = io.BytesIO()
    image.save(out, "JPEG", quality=90)
    return out.getvalue()


def photo(quad=TILTED, background=WOOD, paper=None):
    return place(Image.new("RGB", SIZE, background), paper or receipt(), quad)


def opened(result):
    return Image.open(io.BytesIO(result.content)).convert("RGB")


@unittest.skipUnless(hasattr(ImageFont, "FreeTypeFont"), "písmo v Pillow chybí")
class ScanTest(unittest.TestCase):
    def assert_corners(self, corners, expected):
        for found, real in zip(corners, expected):
            self.assertLess(math.dist(found, real), 0.015)

    def test_receipt_is_cut_out_on_any_background(self):
        for background, quad in ((DARK, TILTED), (WOOD, ROTATED), (WHITE, TILTED),
                                 ((150, 152, 155), ROTATED)):
            with self.subTest(background=background, quad=quad):
                result = scan.make_scan(jpeg(photo(quad, background)))
                self.assertTrue(result.ok, result.reason)
                self.assert_corners(result.corners, quad)

    def test_content_stays_where_it_was(self):
        """Značky u rohů účtenky jsou ve skenu na svém místě a mají svou barvu."""
        result = opened(scan.make_scan(jpeg(photo(ROTATED, DARK, receipt(marks=True)))))
        channels = {"red": (1, 0, 0), "lime": (0, 1, 0), "blue": (0, 0, 1), "magenta": (1, 0, 1)}
        for color, (x, y) in MARKS.items():
            pixel = result.getpixel((round(x * result.width), round(y * result.height)))
            self.assertEqual(tuple(int(v > 128) for v in pixel), channels[color], color)

    def test_shadow_is_evened_out(self):
        image = photo()
        shade = Image.linear_gradient("L").rotate(90).resize(SIZE).point(
            [round(120 + i * 135 / 255) for i in range(256)])
        image = ImageChops.multiply(image, Image.merge("RGB", (shade,) * 3))
        result = opened(scan.make_scan(jpeg(image))).convert("L")
        left = result.crop((10, 300, 30, 700)).resize((1, 1), Image.Resampling.BOX).getpixel((0, 0))
        right = result.crop((result.width - 30, 300, result.width - 10, 700)).resize(
            (1, 1), Image.Resampling.BOX).getpixel((0, 0))
        self.assertGreater(min(left, right), 225)
        self.assertLess(abs(left - right), 20)

    def test_dark_band_is_not_washed_away(self):
        paper = receipt()
        draw = ImageDraw.Draw(paper)
        draw.rectangle((40, 700, 660, 860), fill=(25, 25, 25))
        result = opened(scan.make_scan(jpeg(photo(TILTED, DARK, paper)))).convert("L")
        band = result.getpixel((result.width // 2, round(780 / 1500 * result.height)))
        self.assertLess(band, 90)

    def test_half_in_shadow_is_never_cut_off(self):
        """Přehnutá účtenka: tmavší polovina je taky doklad."""
        for background in (DARK, (205, 178, 140)):
            image = photo(TILTED, background)
            shade = Image.new("L", SIZE, 255)
            ImageDraw.Draw(shade).rectangle((0, 880, *SIZE), fill=140)
            image = ImageChops.multiply(image, Image.merge("RGB", (shade,) * 3))
            result = scan.make_scan(jpeg(image))
            with self.subTest(background=background):
                if result.ok:  # celá, nebo vůbec – nikdy půlka
                    self.assert_corners(result.corners, TILTED)
                else:
                    self.assertIn(result.reason, (scan.TEXT_OUTSIDE, scan.CUT_OFF, scan.NO_EDGES))

    def test_shadow_edge_is_not_a_paper_edge(self):
        """Ostrý stín přes účtenku i stůl: jeho hrana běží dál mimo papír."""
        for points in (((0, 0), (1200, 0), (1200, 420), (0, 700)),       # přes horní část
                       ((0, 0), (430, 0), (330, 1600), (0, 1600)),       # podél levé strany
                       ((840, 0), (1200, 0), (1200, 1600), (900, 1600))):  # podél pravé
            for level in (100, 150):
                shade = Image.new("L", SIZE, 255)
                ImageDraw.Draw(shade).polygon(points, fill=level)
                image = ImageChops.multiply(photo(TILTED, (150, 152, 155)),
                                            Image.merge("RGB", (shade,) * 3))
                result = scan.make_scan(jpeg(image))
                with self.subTest(points=points, level=level):
                    if result.ok:
                        self.assert_corners(result.corners, TILTED)

    def test_wood_grain_is_not_text(self):
        image = photo(TILTED, WOOD)
        grain = Image.new("L", SIZE, 255)
        draw = ImageDraw.Draw(grain)
        rnd = random.Random(2)
        for x in range(0, SIZE[0], 24):
            draw.line((x, 0, x + rnd.randint(-30, 30), SIZE[1]), fill=rnd.randint(195, 250),
                      width=rnd.randint(3, 8))
        image = ImageChops.multiply(image, Image.merge("RGB", (grain,) * 3))
        place(image, receipt(), TILTED)
        result = scan.make_scan(jpeg(image))
        self.assertTrue(result.ok, result.reason)
        self.assert_corners(result.corners, TILTED)

    def test_two_receipts_stay_whole(self):
        image = photo(((.05, .2), (.45, .2), (.45, .75), (.05, .75)))
        place(image, receipt(), ((.55, .22), (.95, .2), (.95, .78), (.56, .75)))
        result = scan.make_scan(jpeg(image))
        self.assertIsNone(result.content)
        self.assertEqual(result.reason, scan.TEXT_OUTSIDE)

    def test_receipt_over_the_edge_stays_whole(self):
        result = scan.make_scan(jpeg(photo(((.2, -.1), (.8, -.1), (.8, .8), (.2, .8)))))
        self.assertIsNone(result.content)
        self.assertEqual(result.reason, scan.CUT_OFF)

    def test_table_and_blank_paper_are_not_documents(self):
        self.assertIsNone(scan.make_scan(jpeg(Image.new("RGB", SIZE, WOOD))).content)
        blank = scan.make_scan(jpeg(photo(paper=receipt(text=False))))
        self.assertEqual((blank.content, blank.reason), (None, scan.NO_TEXT))

    def test_broken_file_does_not_raise(self):
        for content in (b"", b"tohle neni obrazek", None):
            self.assertEqual(scan.make_scan(content).reason, scan.UNREADABLE)
            self.assertTrue(scan.photo_quality(content).ok)

    def test_tiny_image_does_not_raise(self):
        for size in ((1, 1), (3, 200), (40, 40)):
            content = jpeg(Image.new("RGB", size, "white"), noise=0)
            self.assertIsNone(scan.make_scan(content, with_quality=True).content)
            self.assertTrue(scan.photo_quality(content).ok)

    def test_size_limit_and_exif_rotation(self):
        image = photo(TILTED, DARK)
        sideways = io.BytesIO()
        exif = Image.Exif()
        exif[0x0112] = 6  # „otoč o 90° doprava“
        image.transpose(Image.Transpose.ROTATE_90).save(sideways, "JPEG", exif=exif)
        result = scan.make_scan(sideways.getvalue(), max_side=900)
        self.assertTrue(result.ok, result.reason)
        self.assert_corners(result.corners, TILTED)
        self.assertEqual(max(opened(result).size), 900)

    def test_same_photo_gives_same_scan(self):
        content = jpeg(photo())
        self.assertEqual(scan.make_scan(content).content, scan.make_scan(content).content)


@unittest.skipUnless(hasattr(ImageFont, "FreeTypeFont"), "písmo v Pillow chybí")
class PhotoQualityTest(unittest.TestCase):
    def test_good_photos_pass_silently(self):
        cases = {
            "na dřevě": photo(), "na bílém stole": photo(background=WHITE),
            "pootočená": photo(ROTATED, DARK), "vybledlá": photo(paper=receipt(ink=165)),
            "přes celou fotku": photo(((-.05, -.05), (1.05, -.04), (1.06, 1.05), (-.04, 1.04))),
            "dlouhá": photo(((.4, .03), (.56, .04), (.57, .96), (.39, .95)), paper=receipt(400, 2300)),
            "přítmí": photo().point([i * 4 // 10 for i in range(256)] * 3),
        }
        for name, image in cases.items():
            with self.subTest(name):
                quality = scan.photo_quality(jpeg(image))
                self.assertEqual(quality.problem, "", quality.measured)

    def test_far(self):
        self.assertEqual(scan.photo_quality(jpeg(photo(FAR))).problem, scan.TOO_FAR)

    def test_blurry(self):
        image = photo()
        for name, bad in (("mimo zaostření", image.filter(ImageFilter.GaussianBlur(5))),
                          ("pohyb do strany", self._moved(image, 21))):
            with self.subTest(name):
                quality = scan.photo_quality(jpeg(bad))
                self.assertEqual(quality.problem, scan.BLURRY, quality.measured)

    @staticmethod
    def _moved(image, distance):
        result = image
        for step in range(1, distance):
            result = Image.blend(result, ImageChops.offset(image, step, 0), 1 / (step + 1))
        return result

    def test_dark_and_glare(self):
        dark = photo().point([i * 15 // 100 for i in range(256)] * 3)
        self.assertEqual(scan.photo_quality(jpeg(dark, noise=2)).problem, scan.BAD_LIGHT)
        glare = photo(background=DARK, paper=receipt(paper=(190, 190, 188)))
        spot = Image.new("L", SIZE, 0)
        ImageDraw.Draw(spot).ellipse((320, 320, 880, 1000), fill=255)
        glare.paste((255, 255, 255), (0, 0), spot.filter(ImageFilter.GaussianBlur(40)))
        self.assertEqual(scan.photo_quality(jpeg(glare)).problem, scan.BAD_LIGHT)

    def test_nothing_to_judge_passes(self):
        self.assertTrue(scan.photo_quality(jpeg(Image.new("RGB", SIZE, WOOD))).ok)

    def test_quality_together_with_scan(self):
        content = jpeg(photo(FAR))
        result = scan.make_scan(content, with_quality=True)
        self.assertEqual(result.quality, scan.photo_quality(content))
        self.assertIsNone(scan.make_scan(content).quality)


class PreparePhotoUnchangedTest(unittest.TestCase):
    def test_working_copy_is_still_the_whole_photo(self):
        """Sken je volitelný: ``prepare_photo`` nic neořezává."""
        content = jpeg(Image.new("RGB", (1200, 1600), WOOD), noise=0)
        before = hashlib.sha256(content).hexdigest()
        with Image.open(io.BytesIO(images.prepare_photo(content))) as copy:
            self.assertEqual(copy.size, (1200, 1600))
        self.assertEqual(hashlib.sha256(content).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()
