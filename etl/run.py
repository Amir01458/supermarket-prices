"""Update the data: every chain, or some branches of one.

python -m etl.run --out data
python -m etl.run --chain ramilevy --stores 005,017 --out data
"""
import argparse
import sys
import time
import traceback
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from . import build, parse
from .sources import CHAINS


def iso(stamp):
    """File-name time (Israel local time) as ISO text."""
    return datetime.strptime(stamp[:14], "%Y%m%d%H%M%S").isoformat()


def update_store(source, chain, store, out, previous, approved=False):
    """Return (manifest entry, items). On any problem the old file is kept."""
    entry = dict(previous or {})
    entry["checked_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    def keep(status, note):
        entry.update(status=status, note=note)
        return entry, {}

    try:
        got = source.fetch("PriceFull", store)
        if got is None:
            return keep("missing", "no price file published")
        when, raw = got
        items = parse.parse_prices(raw, chain)
    except Exception as e:  # one bad branch must not stop the others
        return keep("error", f"{type(e).__name__}: {e}"[:200])

    before = entry.get("items", 0)
    if build.dropped_too_far(before, len(items)) and not approved:
        return keep("held", f"items fell from {before} to {len(items)}")

    if len(items) < build.MIN_ITEMS:
        return keep("missing", f"only {len(items)} products in the file")

    promos, promo_note = None, None
    try:
        got = source.fetch("PromoFull", store)
        if got is None:
            promo_note = "no promotions file published"
        else:
            by_code = {i["code"]: i for i in items.values()}
            promos = parse.parse_promos(got[1], chain, by_code)
    except Exception as e:
        promo_note = f"promotions: {type(e).__name__}: {e}"[:200]

    path = out / "stores" / f"{chain}-{store}.sqlite.gz"
    saved = build.save_store(path, items, promos, iso(when))
    entry.update(saved, status="ok" if promo_note is None else "no_promos",
                 note=promo_note, items=len(items), file_time=iso(when),
                 promos=dict(Counter(p["kind"] for p in promos or [])))
    return entry, items


def run(chain, stores, out, approve=(), source=None, workers=4, offers=None):
    name, make = CHAINS[chain]
    source = source or make()
    manifest = build.load_manifest(out)
    got = source.fetch("Stores")
    if got is None:
        raise RuntimeError(f"{chain}: no store list published")
    branches = parse.parse_stores(got[1], chain)
    wanted = stores or [b["store"] for b in branches]

    def job(store):
        sid = f"{chain}-{store}"
        return sid, *update_store(source, chain, store, out,
                                  manifest["stores"].get(sid), sid in approve)

    products = {}
    with ThreadPoolExecutor(workers) as pool:
        for sid, entry, items in pool.map(job, wanted):
            manifest["stores"][sid] = entry
            for k, i in items.items():
                if k not in products or len(i["name"]) > len(products[k]["name"]):
                    products[k] = i
    if offers is not None:
        for k, i in products.items():
            offers.setdefault(k, {})[chain] = (i["name"], i["qty"], i["unit"])
    manifest["catalog"] = build.save_catalog(
        out / "catalog.sqlite.gz", products, branches, {chain: name})
    build.save_manifest(out, manifest)
    return {f"{chain}-{s}": manifest["stores"][f"{chain}-{s}"] for s in wanted}


def worth_another_try(entry, now) -> bool:
    """Not for a branch whose saved prices are from the last day: some sites, such as Osher Ad's,
    are empty from midnight until the first files of the new day, at 07:00 to 08:00."""
    if entry["status"] == "missing" and entry.get("file_time"):
        return now - datetime.fromisoformat(entry["file_time"]) > timedelta(hours=24)
    return entry["status"] != "ok"


def update(chain, stores, out, approve, offers) -> bool:
    """One chain that fails must not stop the others, and its old files stay."""
    try:
        result = run(chain, stores, out, approve, offers=offers)
    except Exception:
        traceback.print_exc()
        return False
    print(chain, dict(Counter(e["status"] for e in result.values())), flush=True)
    bad = [(s, e) for s, e in result.items() if e["status"] != "ok"]
    for sid, e in bad[:10]:
        print(f"  {sid}: {e['status']}: {e['note']}", flush=True)
    now = datetime.now(ZoneInfo("Asia/Jerusalem")).replace(tzinfo=None)
    return sum(worth_another_try(e, now) for e in result.values()) * 2 <= len(result)


def update_all(chains, stores, out, approve, offers, sleep=time.sleep) -> list:
    """The chains that still fail after a few tries: a website can be away for minutes."""
    left = list(chains)
    for minutes in (0, 1, 5, 10):
        if left:
            sleep(minutes * 60)
            left = [c for c in left if not update(c, stores, out, approve, offers)]
    return left


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--chain", choices=CHAINS, help="default all")
    ap.add_argument("--stores", help="comma-separated branch numbers; default all")
    ap.add_argument("--out", type=Path, default=Path("data"))
    ap.add_argument("--approve", default="", help="accept a held branch, e.g. ramilevy-005")
    a = ap.parse_args()
    if a.stores and not a.chain:
        ap.error("--stores needs --chain")
    stores = [s.strip().zfill(3) for s in a.stores.split(",")] if a.stores else None
    offers = {}
    failed = update_all([a.chain] if a.chain else CHAINS, stores, a.out, set(a.approve.split(",")), offers)
    manifest = build.load_manifest(a.out)
    sold, clubs = build.survey(a.out)
    stay = build.names_stay(manifest, offers, datetime.now(ZoneInfo("Asia/Jerusalem")).replace(tzinfo=None))
    print("names:", "as they were, a chain is silent" if stay else "chosen")
    manifest["catalog"] = build.save_catalog(a.out / "catalog.sqlite.gz", {}, [], {}, sold, clubs, offers, not stay)
    print("clubs not in clubs.json:", sorted(c for c in clubs if not build.members(*c)))
    build.save_manifest(a.out, manifest)
    sys.exit(f"failed: {', '.join(failed)}" if failed else 0)


if __name__ == "__main__":
    main()
