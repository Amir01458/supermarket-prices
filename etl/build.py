"""Turn parsed rows into the SQLite files the phone downloads."""
import gzip
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path

from etl.names import best, more_words
from etl.parse import NOT_A_SHOP, product_key

MAX_DROP_PERCENT = 30
MIN_ITEMS = 50  # the smallest shops list hundreds, and one file had a single product
FORGET_AFTER_DAYS = 180

# The phone reads files of this format from /v1/. A change that an older app would
# misread goes to a new folder, and the old folder is kept up for the apps that use it.
FORMAT = 1

STORE_SCHEMA = """
CREATE TABLE meta(file_time TEXT, promos_known INTEGER);
CREATE TABLE prices(key TEXT PRIMARY KEY, price INTEGER, last_sale TEXT, gone_since TEXT)
    WITHOUT ROWID;
CREATE TABLE promos(id INTEGER PRIMARY KEY, ext_id TEXT, kind TEXT NOT NULL,
    description TEXT, min_qty NUMERIC, price INTEGER, rate INTEGER, max_qty TEXT,
    redemption_limit TEXT, club TEXT, start TEXT, end TEXT, min_purchase INTEGER,
    from_qty NUMERIC);
CREATE TABLE promo_items(key TEXT, promo INTEGER, PRIMARY KEY(key, promo)) WITHOUT ROWID;
"""
CATALOG_SCHEMA = """
CREATE TABLE products(key TEXT PRIMARY KEY, name TEXT, qty TEXT, unit TEXT,
    weighted INTEGER, sold INTEGER, pack INTEGER, also TEXT) WITHOUT ROWID;
CREATE TABLE stores(chain TEXT, store TEXT, name TEXT, address TEXT, city TEXT,
    online INTEGER, lat REAL, lon REAL, found_by TEXT, PRIMARY KEY(chain, store)) WITHOUT ROWID;
CREATE TABLE towns(name TEXT PRIMARY KEY, lat REAL, lon REAL, size INTEGER) WITHOUT ROWID;
CREATE TABLE chains(chain TEXT PRIMARY KEY, name TEXT) WITHOUT ROWID;
CREATE TABLE staples(name TEXT PRIMARY KEY, also TEXT, weighted INTEGER, keys TEXT);
CREATE TABLE clubs(chain TEXT, id TEXT, name TEXT, card INTEGER, PRIMARY KEY(chain, id)) WITHOUT ROWID;
CREATE TABLE club_promos(chain TEXT, club TEXT, id TEXT, PRIMARY KEY(chain, club, id)) WITHOUT ROWID;
CREATE TABLE benefits(place INTEGER PRIMARY KEY, id TEXT, name TEXT, kind TEXT, about TEXT, link TEXT);
CREATE TABLE benefit_chains(id TEXT, chain TEXT, how TEXT, source TEXT, checked TEXT,
    PRIMARY KEY(id, chain)) WITHOUT ROWID;
CREATE TABLE photos(key TEXT PRIMARY KEY) WITHOUT ROWID;
"""
PRODUCT_COLS = ("key", "name", "qty", "unit", "weighted")
STORE_COLS = ("chain", "store", "name", "address", "city", "online")


def write_atomic(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def save_db(path: Path, schema: str, tables: dict) -> dict:
    db = sqlite3.connect(":memory:")
    db.executescript(schema)
    for table, rows in tables.items():
        if rows:
            marks = ",".join("?" * len(rows[0]))
            db.executemany(f"INSERT INTO {table} VALUES({marks})", rows)
    db.commit()
    db.execute("VACUUM")
    data = gzip.compress(db.serialize(), 9, mtime=0)
    db.close()
    write_atomic(path, data)
    return {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}


def open_db(path: Path):
    if not path.exists():
        return None
    db = sqlite3.connect(":memory:")
    db.deserialize(gzip.decompress(path.read_bytes()))
    return db


def dropped_too_far(before: int, now: int) -> bool:
    return (before - now) * 100 > before * MAX_DROP_PERCENT


def merge_gone(items: dict, path: Path, day: str) -> list:
    """Current rows, plus products that used to be here, with the day they left."""
    rows = {k: (k, i["price"], i["last_sale"], None) for k, i in items.items()}
    old = open_db(path)
    if old:
        oldest = (date.fromisoformat(day) - timedelta(days=FORGET_AFTER_DAYS)).isoformat()
        for key, last_sale, gone in old.execute("SELECT key,last_sale,gone_since FROM prices"):
            gone = gone or day
            if key not in rows and gone >= oldest:
                rows[key] = (key, None, last_sale, gone)
        old.close()
    return [rows[k] for k in sorted(rows)]


def save_store(path: Path, items: dict, promos: list | None, file_time: str) -> dict:
    """promos is None when they could not be read, which is not the same as having none."""
    promo_rows, link_rows = [], []
    for n, p in enumerate(promos or [], 1):
        promo_rows.append((n, p["ext_id"], p["kind"], p["description"], p["min_qty"],
                           p["price"], p["rate"], p["max_qty"], p["limit"], p["club"],
                           p["start"], p["end"], p["min_purchase"], p["from_qty"]))
        link_rows += [(k, n) for k in p["keys"]]
    return save_db(path, STORE_SCHEMA, {
        "meta": [(file_time, int(promos is not None))],
        "prices": merge_gone(items, path, file_time[:10]),
        "promos": promo_rows, "promo_items": sorted(link_rows)})


def with_place(row: tuple, places: dict) -> tuple:
    """City code to name, and the position if etl.locate found one."""
    chain, store, name, address, city, online = row[:6]
    sid = f"{chain}-{store}"
    city = places["towns_of"].get(sid) or places["cities"].get(city, "" if city.isdigit() else city)
    return (chain, store, name, address, city, online, *places["stores"].get(sid, (None, None, None)))


def staples() -> list:
    """Goods that each chain, or each supplier, numbers its own way, matched by hand.

    "codes" are barcodes, the same everywhere. Otherwise each chain has its codes for
    goods sold by weight, short ones without the 729000 that they start with. Meat is
    matched only in chains where all of it is kosher: the files do not say which is.
    """
    rows = []
    for s in json.loads(Path(__file__).with_name("staples.json").read_text("utf-8")):
        keys = s.get("codes") or [f"{chain}:{'729000' if len(code) == 7 else ''}{code}" for chain, codes in s.items()
                                  if isinstance(codes, list) for code in codes]
        rows.append((s["name"], s.get("also", ""), int("codes" not in s), ",".join(keys)))
    return rows


def survey(out: Path) -> tuple:
    """In how many branches each product was sold lately, and the (chain, club) of their promotions.

    The search shows the common products first.
    """
    sold, clubs = Counter(), set()
    for path in (out / "stores").glob("*.sqlite.gz"):
        db = open_db(path)
        sold.update(key for key, in db.execute(
            "SELECT key FROM prices WHERE price IS NOT NULL AND gone_since IS NULL AND (last_sale IS NULL"
            " OR last_sale >= (SELECT date(file_time, '-14 day') FROM meta))"))
        clubs |= {(path.name.split("-")[0], club) for club, in db.execute(
            "SELECT DISTINCT club FROM promos WHERE club IS NOT NULL")}
        db.close()
    return sold, clubs


CLUBS = json.loads(Path(__file__).with_name("clubs.json").read_text("utf-8"))
# Consumer clubs and gift vouchers of any shop, kept by hand, and the chains that are known to
# accept them. Their discounts change without notice, so there are none here.
BENEFITS = json.loads(Path(__file__).with_name("benefits.json").read_text("utf-8"))


def members(chain: str, club: str) -> list:
    """The ids of the clubs in clubs.json that are each enough for this promotion. See parse.club_name."""
    groups = {" ".join(g.split()) for g in re.split(r" / | \+ ", club)}
    known = [c for c in CLUBS.get(chain, ()) if groups.intersection(c["groups"])]
    # Rami Levy's "club + credit club + paid by Isracard" is for whoever holds its card.
    return [c["id"] for c in known if c["card"] or " + " not in club]


def names_stay(manifest: dict, offers: dict, now: datetime) -> bool:
    """A name is chosen from all the chains. So that it does not change with every site that is down,
    names stay when a chain that helped to choose them is silent, for a week at most."""
    chains = {chain for said in offers.values() for chain in said}
    last = manifest.get("names")
    if last and set(last["chains"]) - chains and now - datetime.fromisoformat(last["time"]) < timedelta(days=7):
        return True
    manifest["names"] = {"chains": sorted(chains), "time": now.isoformat(timespec="seconds")}
    return False


def save_catalog(path: Path, products: dict, stores: list, chains: dict, sold=Counter(), clubs=(), offers=None, choose=True) -> dict:
    """Add to the existing catalog. A product or shop is never dropped here.
    offers: how each chain writes each product today, {key: {chain: (name, qty, unit)}}.
    choose: otherwise names that were chosen stay. See names_stay."""
    merged, branches, names, extra = {}, {}, {}, {}
    places = json.loads(Path(__file__).with_name("places.json").read_text("utf-8"))
    old = open_db(path)
    if old:
        # A product that is named differently today is there under its new name too.
        merged = {r[0]: r for r in old.execute(f"SELECT {','.join(PRODUCT_COLS)} FROM products")
                  if r[0] == product_key(r[0].split(":")[0], r[0].split(":")[-1], bool(r[4]))}
        if any(c[1] == "pack" for c in old.execute("PRAGMA table_info(products)")):
            extra = {k: (pack, also) for k, pack, also in old.execute("SELECT key,pack,also FROM products WHERE pack")}
        branches = {r[:2]: r for r in old.execute("SELECT * FROM stores") if not NOT_A_SHOP.search(r[2])}
        names = dict(old.execute("SELECT * FROM chains"))
        old.close()
    before = set(merged)
    for key, p in products.items():
        row = tuple(p[c] for c in PRODUCT_COLS)
        merged.setdefault(key, row)
    for key, said in (offers or {}).items():
        if key in extra and not choose:
            continue
        said = [said[chain] for chain in sorted(said)]
        weighted = merged[key][4]
        # So that a name does not change whenever one chain is away. A chain may give its own code to something else.
        if len(said) < 3 and key in before and ":" not in key:
            said.append(merged[key][1:4])
        name, qty, unit, pack = best(said)
        merged[key] = (key, name or merged[key][1], qty, unit, weighted)
        extra[key] = (1 if weighted else pack, more_words(name, said))
    for s in stores:
        branches[(s["chain"], s["store"])] = tuple(s[c] for c in STORE_COLS)
    names.update(chains)
    return save_db(path, CATALOG_SCHEMA, {
        "products": [(*merged[k], sold[k], *extra.get(k, (None, None))) for k in sorted(merged)],
        "stores": [with_place(branches[k], places) for k in sorted(branches)],
        "towns": places["towns"],
        "staples": staples(),
        "chains": sorted(names.items()),
        "clubs": [(chain, c["id"], c["name"], int(c["card"])) for chain, all in CLUBS.items() for c in all],
        "club_promos": [(chain, club, id) for chain, club in sorted(clubs) for id in members(chain, club)],
        "benefits": [(i, *(b[c] for c in ("id", "name", "kind", "about", "link"))) for i, b in enumerate(BENEFITS)],
        "benefit_chains": [(b["id"], chain, *(c[k] for k in ("how", "source", "checked")))
                           for b in BENEFITS for chain, c in b["chains"].items()],
        # Cut by photos.yml, which keeps them in a branch of their own. Update.yml puts them next to the catalog.
        "photos": [(p.stem,) for p in sorted((path.parent / "photos").glob("*.webp"))]})


def load_manifest(out: Path) -> dict:
    path = out / "manifest.json"
    if path.exists():
        return json.loads(path.read_text("utf-8"))
    return {"catalog": None, "stores": {}}


def index(manifest: dict) -> dict:
    """The little that a phone needs: which files there are, and when one has changed."""
    return {"format": FORMAT, "catalog": manifest["catalog"]["sha256"][:12],
            "stores": {s: e["sha256"][:12] for s, e in sorted(manifest["stores"].items()) if "sha256" in e}}


def save_manifest(out: Path, manifest: dict):
    write_atomic(out / "index.json", json.dumps(index(manifest), separators=(",", ":")).encode())
    write_atomic(out / "manifest.json",
                 json.dumps(manifest, ensure_ascii=False, indent=1, sort_keys=True).encode())
