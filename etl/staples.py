"""How many branches of each chain sell each staple, to see when its codes need an update.

    python3 -m etl.staples data
"""
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path
from statistics import median

from etl.build import open_db, staples

RECENT_DAYS = 14


def coverage(out: Path) -> tuple[Counter, dict]:
    """Branches by chain, and the lowest price in each branch by (staple, chain)."""
    branches, prices = Counter(), defaultdict(list)
    rows = [(name, keys.split(",")) for name, _, _, keys in staples()]
    for path in sorted((out / "stores").glob("*.sqlite.gz")):
        chain = path.name.split("-")[0]
        db = open_db(path)
        day = db.execute("SELECT file_time FROM meta").fetchone()[0][:10]
        oldest = (date.fromisoformat(day) - timedelta(days=RECENT_DAYS)).isoformat()
        sold = dict(db.execute("SELECT key,price FROM prices WHERE price IS NOT NULL"
                               " AND (last_sale IS NULL OR last_sale >= ?)", (oldest,)))
        db.close()
        branches[chain] += 1
        for name, keys in rows:
            here = [sold[k] for k in keys if k in sold]
            if here:
                prices[name, chain].append(min(here))
    return branches, prices


if __name__ == "__main__":
    total, found = coverage(Path(sys.argv[1]))
    for staple, *_ in staples():
        cells = [f"{chain} {100 * len(p) // n}% {median(p) / 100:.2f}" if (p := found[staple, chain])
                 else f"{chain} 0%" for chain, n in total.items()]
        print(staple, "|", " | ".join(cells))
