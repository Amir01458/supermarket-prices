import json
import tempfile
import unittest
from pathlib import Path

from photos.approve import keep
from photos.choose import code_of, crop, fronts, raw_photos, sister


def front(n, **generation):
    return {"imgid": n, "generation": generation, "sizes": {"400": {"w": 300, "h": 400}}}


class Choose(unittest.TestCase):
    def test_raw_photos_by_barcode_without_zeros(self):
        lines = ["data/729/000/007/2623/1.400.jpg\n", "data/729/000/007/2623/1.jpg\n", "data/729/000/007/2623/12.400.jpg\n",
                 "data/000/980/080/0056/5.400.jpg\n", "data/111/222/333/4444/1.400.jpg\n"]
        self.assertEqual(raw_photos(lines, {"7290000072623": "", "9800800056": ""}), {
            "7290000072623": {"1": lines[0].strip(), "12": lines[2].strip()},
            "9800800056": {"5": lines[3].strip()}})

    def test_barcode_of_a_line(self):
        self.assertEqual(code_of(b'{"_id":"0011150040259","packagings":[{"code":"38105"}],"code":"0011150040259"}'), "11150040259")
        self.assertEqual(code_of(b"{}"), "")

    def test_israeli_pack_first_and_each_photo_once(self):
        uploaded = {n: {"sizes": {"full": {"w": 3000, "h": 4000}}} for n in "123"}
        product = {"lang": "fr", "images": {"uploaded": uploaded, "selected": {"front": {
            "en": front("1"), "fr": front(2.0), "he": front(3), "de": front("1"), "it": front("9")}}}}
        self.assertEqual(fronts(product), [["3", [0]], ["2", [0]], ["1", [0]]])

    def test_older_form(self):
        images = {"1": {"sizes": {"full": {"w": 3000, "h": 4000}}}, "front_he": front("1"), "ingredients_he": front("1")}
        self.assertEqual(fronts({"lang": "he", "images": images}), [["1", [0]]])
        self.assertEqual(fronts({"images": None}), [])

    def test_crop_in_the_small_photo(self):
        full = {"w": 3000, "h": 4000}
        self.assertEqual(crop(front(1, x1="46", y1="73", x2="134", y2="322", coordinates_image_size="400"), full), [0, 46, 73, 134, 322])
        self.assertEqual(crop(front(1, x1=1000, y1=500, x2=2000, y2=3500, coordinates_image_size="full"), full), [0, 100, 50, 200, 350])
        self.assertEqual(crop(front(1, x1="-1", y1="-1", x2="-1", y2="-1", angle="270"), full), [270])
        self.assertEqual(crop(front(1, angle="12"), full), [0])

    def test_the_whole_photo_is_tried_after_the_crop(self):
        product = {"images": {"uploaded": {"1": {"sizes": {"full": {"w": 300, "h": 400}}}}, "selected": {"front": {
            "he": front(1, x1=10, y1=10, x2=200, y2=300)}}}}
        self.assertEqual(fronts(product), [["1", [0, 10, 10, 200, 300]], ["1", [0]]])

    def test_sister_sites(self):
        lines = ["code\turl\timage_url\n", '0123\t"x\thttps://images.a.org/1.jpg\n', "456\ty\t\n", "789\tz\thttps://images.a.org/2.jpg\n"]
        self.assertEqual(sister(lines, {"123": "", "456": ""}), {"123": [["https://images.a.org/1.jpg", [0]]]})

    def test_only_approved_photos_are_published(self):
        with tempfile.TemporaryDirectory() as d:
            for name in ("1.webp", "2.webp", "README.md"):
                Path(d, name).touch()
            self.assertEqual(keep(Path(d), {"2", "3"}), (2, 1))
            self.assertEqual({p.name for p in Path(d).iterdir()}, {"2.webp", "README.md"})

    def test_choices_by_hand_are_well_formed(self):
        for key, choice in json.loads(Path("photos/by_hand.json").read_text()).items():
            self.assertTrue(key.isdigit())
            if choice and len(choice) == 3:
                self.assertTrue(len(choice[2]) >= 8 and len(choice[2]) % 2 == 0 and all(0 <= n <= 400 for n in choice[2]), key)
            self.assertTrue(choice is None or (choice[1] in (0, 90, 180, 270) and len(choice) in (2, 3, 6)), key)
