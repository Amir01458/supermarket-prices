"""The published copy of the data is also the memory between updates.

python -m etl.site restore https://OWNER.github.io/REPO/v1 --out site/v1
python -m etl.site report --out site/v1
"""
import argparse
import hashlib
import json
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from . import build
from .sources import CHAINS, COPIED, Http

FRESH = timedelta(hours=36)
FRESH_COPY = timedelta(hours=60)  # a nightly copy is a day old when it comes; one missed night is not news
ENOUGH_FRESH_PERCENT = 90


def restore(url: str, out: Path, get=None, wait=20):
    """Bring back the published files. Anything missing or damaged stops the update,
    because publishing without it would lose branches and the record of what left the shelf."""
    get = get or Http().get
    manifest = json.loads(get(f"{url}/manifest.json"))
    files = {"catalog.sqlite.gz": manifest["catalog"]["sha256"]}
    files |= {f"stores/{s}.sqlite.gz": e["sha256"] for s, e in manifest["stores"].items() if "sha256" in e}

    def one(file):
        name, sha = file
        for attempt in range(3):
            data = get(f"{url}/{name}")
            if hashlib.sha256(data).hexdigest() == sha:
                return build.write_atomic(out / name, data)
            time.sleep(wait * attempt)
        raise RuntimeError(f"{name} does not match the manifest")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(one, files.items()))
    build.save_manifest(out, manifest)
    return len(files)


def report(manifest: dict, now: datetime) -> tuple:
    """(status page, what the owner has to look at). now is Israel time, like the files."""
    rows, old, held, problems = [], [], [], []
    chains = defaultdict(list)
    for sid, e in sorted(manifest["stores"].items()):
        chains[sid.split("-")[0]].append((sid, e))
    for chain, (name, _) in CHAINS.items():
        branches, limit = chains[chain], FRESH_COPY if chain in COPIED else FRESH
        fresh = [s for s, e in branches
                 if e.get("file_time") and now - datetime.fromisoformat(e["file_time"]) <= limit]
        none = [s for s, e in branches if not e.get("file_time")]
        old += [f"{s}: {e.get('file_time') or 'אין קובץ'}" for s, e in branches if s not in fresh]
        held += [f"{s}: {e['note']}" for s, e in branches if e["status"] == "held"]
        rows.append(f"| {name}{' *' if chain in COPIED else ''} | {len(branches)} | {len(fresh)} | {len(none)} |")
        # Chains list some branches that never had prices: closed, not open yet, or only for pickup.
        priced = len(branches) - len(none)
        if len(fresh) * 100 < priced * ENOUGH_FRESH_PERCENT or not priced:
            problems.append(f"- {name}: רק ל-{len(fresh)} מתוך {priced} סניפים יש מחירים מ-{limit // timedelta(hours=1)} השעות האחרונות.")
    if held:
        problems.append("- סניפים שנעצרו כי מספר המוצרים ירד ביותר מ-30%. הם ממשיכים להציג את המחירים הקודמים:")
        problems += [f"  - {h}" for h in held]
        problems.append("  - אם הירידה אמיתית: Actions, ואז Update prices, ואז Run workflow, ולכתוב את מספרי הסניפים בשדה approve.")
    page = ["# מצב הנתונים", "", f"עדכון אחרון: {now:%d.%m.%Y %H:%M}", "",
            "מחירים עדכניים הם מ-36 השעות האחרונות, וברשתות שמגיעות דרך עותק לילי (*) מ-60.", "",
            "| רשת | סניפים | עם מחירים עדכניים | בלי קובץ מחירים |", "|---|---|---|---|", *rows]
    if old:
        page += ["", "## סניפים בלי מחירים עדכניים", "", *[f"- {o}" for o in old]]
    if problems:
        page += ["", "## דורש בדיקה", "", *problems]
    return "\n".join(page) + "\n", "\n".join(problems)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=("restore", "report"))
    ap.add_argument("url", nargs="?")
    ap.add_argument("--out", type=Path, required=True)
    a = ap.parse_args()
    if a.action == "restore":
        print("restored", restore(a.url.rstrip("/"), a.out), "files")
        return
    page, problems = report(build.load_manifest(a.out),
                            datetime.now(ZoneInfo("Asia/Jerusalem")).replace(tzinfo=None))
    Path("STATUS.md").write_text(page, "utf-8")
    Path("problems.md").write_text(problems, "utf-8")
    print(page)


if __name__ == "__main__":
    main()
