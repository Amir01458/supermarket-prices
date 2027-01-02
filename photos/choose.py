"""Which photos in Open Food Facts show the front of each of our products.

python -m photos.choose catalog.sqlite.gz data_keys.gz beauty.csv.gz products.csv.gz < openfoodfacts-products.jsonl > jobs.json
The last two are its sister sites, for toiletries and for household goods.
Products that already have a photo are left out: --done FOLDER
"""
import argparse
import csv
import gzip
import json
import re
import sys
from pathlib import Path

from etl.build import open_db

CODE = re.compile(rb'"_id":"(\d+)"')  # "code" is also the name of other things in the line
csv.field_size_limit(10**8)
OURS_FIRST = ("he", "iw")  # the same product can have another pack abroad
SOLD_IN = 20  # branches
# What a person saw: {barcode: [photo number, and then as crop() returns], or [photo number, angle, outline],
# or null when none is good}.
BY_HAND = json.loads(Path(__file__).with_name("by_hand.json").read_text())


def plain(code: str) -> str:
    """Barcodes are written with and without zeros in front."""
    return code.lstrip("0")


def code_of(line: bytes) -> str:
    """Without reading the rest of the line: there are millions, and few are ours."""
    m = CODE.search(line)
    return plain(m[1].decode()) if m else ""


def raw_photos(lines, wanted: dict) -> dict:
    """{barcode: {photo number: path}} from the list of files, for the wanted products."""
    found = {}
    for line in lines:
        m = re.fullmatch(r"data/([\d/]+)/(\d+)\.400\.jpg", line.strip())
        if m and (code := plain(m[1].replace("/", ""))) in wanted:
            found.setdefault(code, {})[m[2]] = line.strip()
    return found


def crop(front: dict, original: dict) -> list:
    """What the volunteers marked: [angle], or [angle, left, top, right, bottom] in the 400 pixel photo."""
    g = {**front, **(front.get("generation") or {})}
    try:
        angle = int(float(g.get("angle") or 0)) % 360
        box = [float(g.get(k) or 0) for k in ("x1", "y1", "x2", "y2")]
    except ValueError:
        return [0]
    if angle % 90:
        return [0]
    if g.get("coordinates_image_size") == "full":
        box = [x * 400 / max(original["w"], original["h"]) for x in box]
    return [angle, *(map(round, box) if box[2] - box[0] > 40 and box[3] - box[1] > 40 else ())]


def fronts(product: dict) -> list:
    """Photo numbers and crops, the likeliest first."""
    images = product.get("images") or {}
    if "selected" in images or "uploaded" in images:
        marked, uploaded = (images.get("selected") or {}).get("front") or {}, images.get("uploaded") or {}
    else:  # products that nobody touched lately have the older form
        marked, uploaded = {k[6:]: v for k, v in images.items() if k.startswith("front_")}, images
    order = [*OURS_FIRST, product.get("lang")]
    found = []
    for _, front in sorted(marked.items(), key=lambda x: order.index(x[0]) if x[0] in order else len(order)):
        n = str(int(float(front.get("imgid") or 0)))
        if n in uploaded:
            part = crop(front, uploaded[n]["sizes"]["full"])
            # With what is around it, the pack is sometimes easier to tell apart.
            found += [[n, part]] if len(part) == 1 else [[n, part], [n, part[:1]]]
    return [f for i, f in enumerate(found) if f not in found[:i]]


def sister(lines, wanted: dict) -> dict:
    """{barcode: [[address of the finished front photo, [0]]]} from the table of a sister site."""
    found = {}
    for row in csv.DictReader(lines, delimiter="\t", quoting=csv.QUOTE_NONE):
        if (code := plain(row["code"] or "")) in wanted and (row.get("image_url") or "").startswith("https://images."):
            found[code] = [[row["image_url"], [0]]]
    return found


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("catalog", type=Path)
    ap.add_argument("keys", type=Path)
    ap.add_argument("sisters", type=Path, nargs="*")
    ap.add_argument("--done", type=Path)
    a = ap.parse_args()
    done = {p.stem for p in a.done.glob("*.webp")} if a.done else set()
    wanted = {plain(key): key for key, in open_db(a.catalog).execute(
        "SELECT key FROM products WHERE sold >= ? AND key NOT LIKE '%:%'", (SOLD_IN,))
              if BY_HAND.get(key, key not in done)}
    with gzip.open(a.keys, "rt") as lines:
        raw = raw_photos(lines, wanted)
    jobs = {wanted[code]: [[raw[code][str(BY_HAND[wanted[code]][0])], BY_HAND[wanted[code]][1:]]]
            for code in raw if wanted[code] in BY_HAND}
    for line in sys.stdin.buffer:
        if (code := code_of(line)) in raw and wanted[code] not in jobs:
            tries = [[raw[code][n], part] for n, part in fronts(json.loads(line)) if n in raw[code]]
            if tries:
                jobs[wanted[code]] = tries[:6]
    for path in a.sisters:
        with gzip.open(path, "rt", encoding="utf-8", errors="replace") as lines:
            for code, tries in sister(lines, wanted).items():
                if wanted[code] not in BY_HAND:
                    jobs.setdefault(wanted[code], tries)
    json.dump(jobs, sys.stdout)
    print(len(wanted), "products,", len(raw), "have photos,", len(jobs), "to cut", file=sys.stderr)


if __name__ == "__main__":
    main()
