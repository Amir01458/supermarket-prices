"""Find where each branch is, once. The chains publish an address and no coordinates.

python -m etl.locate --catalog data/catalog.sqlite.gz    needs: pip install pyarrow requests shapely

Reads the open Overture map (places, towns and streets of Israel only, about 60 MB)
and updates etl/places.json. Run it again when a chain or a branch is added.
Every position says how it was found: "place" the shop itself is on the map, "address"
its neighbours on the street are, "street" the middle of its street, "city" only the town.
"""
import argparse
import difflib
import functools
import io
import json
import math
import re
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from .build import open_db

HOST = "https://overturemaps-us-west-2.s3.us-west-2.amazonaws.com"
BOX = (34.2, 29.4, 35.95, 33.45)
COUNTRIES = ("IL", "XW", "XH")  # as this map divides the area
OUT = Path(__file__).with_name("places.json")
BRANDS = {
    "shufersal": r"שופרסל|יש חסד|יש בשכונה|shufersal|super-?sol|supersal",
    "ramilevy": r"רמי לוי|rami ?lev",
    "osherad": r"אושר עד\b|osher ?ad\b",
    "yohananof": r"יוחננוף|yo[c]?hanan?off?\b",
    "tivtaam": r"טיב טעם|tiv ?ta'?am\b",
    "freshmarket": r"פרש ?מרקט|fresh ?market|מחסני מזון(?! לחיות)|טיפ טוב|סופר יודה|super ?yuda",
    "keshet": r"קשת טעמים|keshet ?te'?amim|קולינריק|kulinarik",
    "doralon": r"\bam ?[:.-]? ?pm\b|אלונית",
    "politzer": r"פוליצר|polit?zer",
    "dabach": r"סאלח דבאח|דבאח (?:מול|ביג|שופ|זול)|(?:^|\s)דבאח\s*$|dabb?ah (?:mall|shop)",
    "kingstore": r"קינג ?סטור|king ?store|יום ביום",
    "maayan": r"מעיין? ?(?:2000|אלפיים)|ma'?ayan ?2000",
    "zolvebegadol": r"זול ובגדול|זול בגדול|zol ?(?:ve|v|u)?-?be?gadol",
    "supersapir": r"סופר ספיר|super ?sapir|נטו חיסכון|המכולת שלנו",
    "shukhair": r"שוק העיר|shuk ?ha'?ir",
    "shefa": r"שפע ברכת השם|שפע ברכת ה\b|shefa ?bir[ck]hat",
    "bareket": r"סופר ברקת|super ?bareket",
    "citymarket": r"סיטי ?מרקט|city ?market",
    "ktmarket": r"קיי ?טי מרקט|קי?טי מרקט|kt ?market",
    "carrefour": r"קרפור|carr?ef+our|יינות ביתן|(?:yei?not|yayno) ?bitan|מגה בעיר|mega ba.?ir",
    "victory": r"ויקטורי(?!ה)|victory (?:super|city|market)|super ?victory",
    "mahsanei": r"מחסני השוק|ma[ck]?h?s[ae]?nei? ?ha.?shuk",
    "hazihinam": r"חצי חינם|[ck]?hat?zi ?[ck]?hinn?am",
    "netivhased": r"נתיב החסד|(?<![א-ת])בר[- ]?כל(?:ית)?(?![א-ת])|שירה מרקט|netiv ?ha.?[ck]?hes+ed",
    "hcohen": r"(?<![א-ת])ח\.? ?כהן (?:סיטונ|שיווק|מרכול|סופר|מזון)",
}


# --- reading the map ---------------------------------------------------------

class Remote(io.RawIOBase):
    """A file on the web, read in pieces."""
    def __init__(self, session, key, size):
        self.session, self.url, self.length, self.at = session, f"{HOST}/{key}", size, 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.at

    def seek(self, offset, whence=0):
        self.at = offset + (0, self.at, self.length)[whence]
        return self.at

    def read(self, n=-1):
        end = self.length if n < 0 else min(self.at + n, self.length)
        if end <= self.at:
            return b""
        r = self.session.get(self.url, headers={"Range": f"bytes={self.at}-{end - 1}"}, timeout=60)
        r.raise_for_status()
        self.at += len(r.content)
        return r.content


def read_map(theme, columns):
    import pyarrow.parquet as pq
    import requests
    session = requests.Session()
    session.mount("https://", requests.adapters.HTTPAdapter(pool_maxsize=16, max_retries=3))

    def listing(prefix, extra=""):
        r = session.get(f"{HOST}/?list-type=2&prefix={prefix}{extra}", timeout=30)
        r.raise_for_status()
        return r.text
    release = max(re.findall(r"release/\d[^/<]+", listing("release/", "&delimiter=/")))
    text = listing(f"{release}/{theme}/")
    files = zip(re.findall(r"<Key>([^<]+)", text), map(int, re.findall(r"<Size>(\d+)", text)))

    def parts(file):
        """Row groups whose box touches Israel."""
        meta = pq.ParquetFile(Remote(session, *file)).metadata
        names = [meta.row_group(0).column(i).path_in_schema for i in range(meta.num_columns)]
        side = {c: names.index("bbox." + c) for c in ("xmin", "ymin", "xmax", "ymax")}
        for g in range(meta.num_row_groups):
            s = {c: meta.row_group(g).column(i).statistics for c, i in side.items()}
            if (s["xmin"].min <= BOX[2] and s["xmax"].max >= BOX[0]
                    and s["ymin"].min <= BOX[3] and s["ymax"].max >= BOX[1]):
                yield file, meta, g

    def rows(part):
        file, meta, g = part
        table = pq.ParquetFile(Remote(session, *file), metadata=meta).read_row_group(
            g, columns=["bbox", "names", *columns])
        return [r for r in table.to_pylist() if r["names"] and r["names"]["primary"]
                and BOX[0] <= r["bbox"]["xmin"] <= BOX[2] and BOX[1] <= r["bbox"]["ymin"] <= BOX[3]]

    with ThreadPoolExecutor(8) as pool:
        todo = [p for ps in pool.map(lambda f: list(parts(f)), files) for p in ps]
        return [r for rs in pool.map(rows, todo) for r in rs]


def hebrew(row):
    return dict(row["names"].get("common") or []).get("he") or row["names"]["primary"]


def middle(row):
    b = row["bbox"]
    return (b["ymin"] + b["ymax"]) / 2, (b["xmin"] + b["xmax"]) / 2


def all_names(row):
    names = row["names"]
    return [names["primary"], *dict(names.get("common") or []).values()]


# --- matching ----------------------------------------------------------------

def km(a, b):
    """Close enough at the size of Israel."""
    x = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371 * math.hypot(x, math.radians(b[0] - a[0]))


FINALS = str.maketrans("ךםןףץ", "כמנפצ")
SKIP = {"שדרות", "שד", "רחוב", "רח", "דרך", "סמטת", "פינת", "כיכר", "ככר", "מרכז", "מסחרי", "קניון", "אזור", "תעשיה",
        "התעשיה", "איזור", "את", "פארק", "צומת", "מתחם", "סנטר", "שכונה", "שכונת", "שכ",
        "שופרסל", "שלי", "דיל", "אקספרס", "יוניברס", "סניף", "יש", "חסד", "גוד", "מרקט", "סופר",
        "רמי", "לוי", "שיווק", "השקמה", "בשכונה", "אושר", "עד", "בית", "הפירות"}
SKIP = {w.translate(FINALS).replace("יי", "י").replace("וו", "ו") for w in SKIP}
# The chains' short names for towns, as the map spells them; and branches listed without a town.
ALIASES = {"תל אביב": "תל אביב יפו", "מודיעין": "מודיעין מכבים רעות", "דרורים": "בני דרור",
           "דאלית אל-כרמל": "דלית אל-כרמל", "עמק חפר": "מועצה אזורית עמק חפר", "צור יגאל": "כוכב יאיר צור יגאל",
           # Trading estates that are not towns: the village next door.
           "שילת": "מתתיהו", "שער בנימין": "גבע בנימין", "גוש עציון": "אלון שבות",
           "איירפורט סיטי": "כפר טרומן", "דגניה א": "דגניה א'", "צמח": "דגניה ב'", "אשדות יעקב": "אשדות יעקב איחוד"}

def words(text):
    text = re.sub(r"[\"'׳״’`]", "", text or "").translate(FINALS).replace("יי", "י").replace("וו", "ו")
    text = text.replace("קינג גורג", "המלכ גורג").replace("הילל", "הלל").replace("סלמה", "שלמה")
    return [w for w in re.findall(r"[א-ת]{2,}", text) if w not in SKIP]


@functools.cache
def alike(a, b):
    return a == b or (min(len(a), len(b)) >= 4 and abs(len(a) - len(b)) <= 1 + (a[0] == b[0])
                      and len(set(a) & set(b)) >= 3 and difflib.SequenceMatcher(None, a, b).ratio() >= 0.82)


def overlap(a, b):
    """0 to 1: how much of the longer name the two share."""
    if not a or not b:
        return 0
    return sum(any(alike(x, y) for y in b) for x in a) / max(len(a), len(b))


def split(address):
    """Street words and house number. What follows the number is a quarter or a centre."""
    first = re.split(r"[,/]", address or "")[0]
    number = re.search(r"\d+", first)
    street = words(re.split(r"\d", first)[0]) or words(first) or words(address)
    # "The" comes and goes in street names.
    return tuple(w[1:] if w[0] == "ה" and len(w) > 3 else w for w in street), number and int(number[0])


def likeness(a, b):
    """1 for the same street name, and less when a word is missing or spelled another way."""
    if a == b:
        return 1
    short, long = sorted((a, b), key=len)
    if short and all(any(alike(x, y) for y in long) for x in short) and (len(short) > 1 or alike(a[-1], b[-1])):
        return 0.6 + 0.2 * len(short) / len(long) + 0.1 * ({*short} <= {*long})
    # One common word, when each has quite another one of its own, is another street.
    rest = [[x for x in one if not any(alike(x, y) for y in two)] for one, two in ((a, b), (b, a))]
    if len(a) - len(rest[0]) < 2 and all(rest) and difflib.SequenceMatcher(
            None, " ".join(rest[0]), " ".join(rest[1])).ratio() < 0.7:
        return 0
    return min(overlap(a, b), 0.6)


class Finder:
    def __init__(self, towns, inside, streets, shops, houses, villages):
        self.towns, self.inside, self.shops = towns, inside, shops
        self.villages = {tuple(words(name)): at for name, at in villages.items() if words(name)}
        self.town_words = {w for name in towns for w in words(name)}
        self.own_words = {at: {*words(name), *split(name)[0]} for name, at in towns.items()}
        self.streets, self.houses = defaultdict(list), defaultdict(list)
        self.cells = defaultdict(set)  # street names by tenth of a degree
        for name, at in streets:
            street = split(name)[0]
            self.streets[street].append(at)
            self.cells[int(at[0] * 10), int(at[1] * 10)].add(street)
        for address, at in houses:
            street, number = split(address)
            if street and number:
                self.houses[street].append((number, at))

    @functools.lru_cache(None)
    def around(self, town):
        x, y = int(town[0] * 10), int(town[1] * 10)
        return sorted(set().union(*(self.cells.get((x + i, y + j), ()) for i in range(-2, 3) for j in range(-2, 3))))

    @functools.lru_cache(None)
    def pieces(self, name, town):
        """A street's pieces that are in the town."""
        return [p for p in self.streets[name] if km(town, p) < 15 and self.inside[town](p, 0.3)]

    def street(self, address, town):
        """The street in this town with the closest name, and its pieces."""
        want, own = split(address)[0], self.own_words[town]
        best, name = 0, ()
        # The name of the town at the end of an address is not its street.
        for want in dict.fromkeys((want, tuple(w for w in want if w not in own))):
            for other in self.around(town) if not name else ():
                score = likeness(want, other)
                if score >= 0.5 and score > best and any(
                        alike(w, x) for w in want if w not in own for x in other) and self.pieces(other, town):
                    best, name = score, other
        if not name:
            return (), []
        found = self.pieces(name, town)
        first = min(found, key=lambda p: km(town, p))
        return name, [p for p in found if km(first, p) <= 4]

    def street_in_name(self, branch, town):
        """"ת"א - אחד העם" of a chain that publishes no address. Only the exact name of a street counts."""
        name = split(" ".join(w for w in words(branch) if w not in self.town_words and w != "תא"))[0]
        return (name, self.pieces(name, town)) if name and name in self.streets else ((), [])

    def house(self, address, town, name, pieces):
        """The middle of the businesses on this street with this number, or up to 6 away from it."""
        want, number = split(address)
        near = [(abs(n - number), at) for key in {want, name} for n, at in self.houses.get(key, ()) if number
                and abs(n - number) <= 6 and any(km(at, p) < 0.3 for p in pieces)]
        points = [at for off, at in near if off == min(near)[0]]
        best = min(points, key=lambda p: sum(km(p, q) for q in points), default=None)
        # Neighbours that do not agree with each other prove nothing.
        return best if best and sum(km(best, p) < 0.25 for p in points) > len(points) / 2 else None

    def score(self, store, pieces, shop):
        said = [w for w in words(store["address"]) if w not in self.town_words]
        named = [w for w in words(store["name"]) if w not in self.town_words]
        by_address = any(alike(w, t) for w in said for t in shop["words"])
        by_name = any(alike(w, t) for w in named for t in shop["words"])
        d = min((km(p, shop["at"]) for p in pieces), default=None)
        name, number = split(store["address"])
        same_number = number in shop["numbers"]
        same = any(number and n == number and likeness(name, other) >= 0.7 for other, n in shop["addresses"])
        if d is not None and d > 1:
            return 2 if same else 0  # only when nothing nearer fits
        # Being near is not enough when the map gives that shop some other address.
        if shop["addresses"] and not (by_address or by_name or (same_number and d is not None and d < 0.5)):
            return 0
        if by_address and number and shop["numbers"] and min(abs(number - n) for n in shop["numbers"]) > 20:
            return 0
        score = 2 * by_address + by_name + (0 if d is None else 3 if d < 0.2 else 2 if d < 0.5 else 1)
        return score + ((by_address or by_name) and same_number) + 2 * same

    def locate(self, stores):
        """{branch id: (position, how)}. A shop on the map stands for one branch at most."""
        out, streets, pairs = {}, {}, []
        for i, s in enumerate(stores):
            town = self.towns.get(s["city"])
            if not town:
                continue
            streets[i] = self.street(s["address"], town) if s["address"] else self.street_in_name(s["name"], town)
            near = [x for x in self.shops[s["chain"]] if km(town, x["at"]) < 15 and self.inside[town](x["at"], 1.5)]
            pairs += [(score, x["sure"], i, x) for x in near if (score := self.score(s, streets[i][1], x)) >= 2]
        taken = set()
        for _, _, i, shop in sorted(pairs, key=lambda p: p[:3], reverse=True):
            pieces = streets[i][1]
            if pieces and min(km(p, shop["at"]) for p in pieces) > 0.5 and self.house(
                    stores[i]["address"], self.towns[stores[i]["city"]], *streets[i]):
                continue  # the map has this shop on the wrong street: two of Victory's are swapped
            if i not in out and id(shop) not in taken:
                taken.add(id(shop))
                out[i] = (shop["at"], "place")
        for i, (name, pieces) in streets.items():
            if i in out:
                continue
            s = stores[i]
            town = self.towns[s["city"]]
            # Some addresses are only the name of the village next to the shop.
            village = self.villages.get(tuple(words(s["address"])))
            if house := self.house(s["address"], town, name, pieces):
                out[i] = (house, "address")
            elif village and village != town and km(town, village) < 12 and not re.search(r"\d", s["address"]):
                out[i] = (village, "city")
            elif pieces:
                out[i] = (min(pieces, key=lambda p: sum(km(p, q) for q in pieces[:80])), "street")
            else:
                # The only shop of the chain around, and the only branch in the town: the same one.
                shops = [x for x in self.shops[s["chain"]] if km(town, x["at"]) <= 3 and id(x) not in taken]
                alone = sum((stores[j]["chain"], stores[j]["city"]) == (s["chain"], s["city"]) for j in streets) == 1
                out[i] = (shops[0]["at"], "place") if len(shops) == 1 and alone else (town, "city")
        return {f"{stores[i]['chain']}-{stores[i]['store']}": v for i, v in out.items()}


def rough(at):
    """Two decimals, about a kilometre: someone marked the town and not the shop."""
    return all(abs(x - round(x, 2)) < 1e-5 for x in at)


def load_shops(places):
    shops = defaultdict(list)
    for p in places:
        brand = ((p.get("brand") or {}).get("names") or {}).get("primary") or ""
        title = " ".join([*all_names(p), brand])
        for chain, pattern in BRANDS.items():
            if re.search(pattern, title, re.I) and p["confidence"] >= 0.3 and not rough(middle(p)):
                address = " ".join(a["freeform"] or "" for a in p["addresses"] or [])
                text = f"{title} {address}"
                new = {"at": middle(p), "sure": p["confidence"],
                       "addresses": {split(a["freeform"]) for a in p["addresses"] or [] if a["freeform"]},
                       "words": set(words(text)), "numbers": {int(n) for n in re.findall(r"\d{1,4}", text)}}
                # Two listings a few steps apart are one shop.
                same = next((s for s in shops[chain] if km(s["at"], new["at"]) < 0.12), None)
                if same:
                    same["words"] |= new["words"]
                    same["numbers"] |= new["numbers"]
                    same["addresses"] |= new["addresses"]
                else:
                    shops[chain].append(new)
    return shops


def squeeze(name):
    """One spelling per town: the map writes both forms of some."""
    return re.sub(r"[^א-ת]", "", name).replace("יי", "י").translate(FINALS)


def town_areas():
    """{town: is this spot inside it, or up to so many km outside}."""
    from shapely import Point, dwithin, prepare, unary_union, wkb
    shapes = defaultdict(list)
    for d in read_map("theme=divisions/type=division_area", ["subtype", "country", "geometry"]):
        if d["country"] in COUNTRIES and d["subtype"] == "locality":
            # The map has the two parts of Jerusalem apart.
            shapes[squeeze(hebrew(d).replace("מערב ירושלים", "ירושלים"))].append(wkb.loads(d["geometry"]))
    out = {}
    for name, parts in shapes.items():
        area = unary_union(parts)
        prepare(area)
        out[name] = lambda p, out_by, area=area: bool(dwithin(area, Point(p[1], p[0]), out_by / 100))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--catalog", type=Path, nargs="+", required=True)
    a = ap.parse_args()
    known = json.loads(OUT.read_text("utf-8"))

    towns, size = {}, {}
    for d in read_map("theme=divisions/type=division", ["subtype", "country", "population"]):
        if d["country"] not in COUNTRIES or d["subtype"] not in ("locality", "localadmin"):
            continue
        name = hebrew(d)
        if re.search("[א-ת]", name) and (name not in towns or (d["population"] or 0) > size[name]):
            towns[name], size[name] = middle(d), d["population"] or 0
    by_name = {squeeze(n): n for n in towns}
    stores = {}
    for path in a.catalog:
        for r in open_db(path).execute("SELECT chain, store, name, address, city, online FROM stores"):
            s = dict(zip(("chain", "store", "name", "address", "city", "online"), r))
            # A catalog holds town names, and one from before this file held the chain's codes.
            s["city"] = (known["towns_of"].get(f"{s['chain']}-{s['store']}")
                         or known["cities"].get(s["city"], "" if s["city"].isdigit() else s["city"]))
            # A pharmacy is often in the supermarket's building and would take its place on the map.
            if not s["online"] and not re.match(r"be", s["name"].strip(), re.I):
                stores[r[:2]] = s
    cities = {s["city"] for s in stores.values()} - {""}
    areas = town_areas()
    named, inside = {}, {}
    for city in cities:
        key = squeeze(ALIASES.get(city, city))
        full = by_name.get(key) or next((n for k, n in sorted(by_name.items()) if k.startswith(key)), None)
        if full:
            at = named[city] = towns[full]
            inside[at] = areas.get(squeeze(full)) or (lambda p, out_by, at=at: km(at, p) <= 4 + out_by)
    lost = sorted(cities - set(named))
    places = read_map("theme=places/type=place", ["brand", "addresses", "confidence"])
    streets = [(r["names"]["primary"], middle(r)) for r in
               read_map("theme=transportation/type=segment", ["subtype"]) if r["subtype"] == "road"]
    houses = [(a["freeform"], middle(p)) for p in places if not rough(middle(p)) for a in p["addresses"] or []]
    finder = Finder(named, inside, streets, load_shops(places), houses, towns)

    located = finder.locate(list(stores.values()))
    for sid, (at, how) in located.items():
        known["stores"][sid] = [round(at[0], 4), round(at[1], 4), how]
    known["towns"] = sorted([n, round(p[0], 4), round(p[1], 4), size[n]] for n, p in towns.items()
                            if not n.startswith("מועצה"))
    text = json.dumps(known, ensure_ascii=False, sort_keys=True)
    OUT.write_text(re.sub(r'(\], |\{)(?=["\[])', r"\1\n", text) + "\n", "utf-8")
    print(len(towns), "towns;", Counter((k.split("-")[0], v[2]) for k, v in known["stores"].items()))
    missing = [f"{c}-{n}" for c, n in stores if f"{c}-{n}" not in located]
    if missing:
        print("no position:", missing)
    if lost:
        print("city names not on the map:", lost)


if __name__ == "__main__":
    main()
