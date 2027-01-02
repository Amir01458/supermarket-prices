"""Cut the photos that photos.choose found.

python -m photos.make jobs.json --out FOLDER --part 0 --of 4
"""
import argparse
import json
import sys
import time
from io import BytesIO
from multiprocessing import Pool
from pathlib import Path
from urllib.request import urlopen

from PIL import Image

from .clean import Cutter, best, prepare, webp
from .finish import finish, outlined

BUCKET = "https://openfoodfacts-images.s3.eu-west-3.amazonaws.com/"  # the AWS open data programme
cutter = None


def start():
    global cutter
    cutter = Cutter()


def photos(tries: list):
    """Turned and cropped. One that was outlined by hand is cut as well."""
    raw = {}
    for path, part in tries:
        if path not in raw:
            # The sister sites have no bucket: a few hundred photos, from their site.
            with urlopen(path if path.startswith("https:") else BUCKET + path, timeout=30) as r:
                raw[path] = Image.open(BytesIO(r.read()))
        angle, *rest = part
        if rest and isinstance(rest[0], list):
            yield outlined(prepare(raw[path], [angle]), rest[0])
        else:
            yield prepare(raw[path], part)


def one(job: tuple) -> tuple:
    key, tries = job
    try:
        ready = list(photos(tries))
        found = finish(ready[0]) if ready[0].mode == "RGBA" else best(cutter, ready)
        return key, found and webp(found), None
    except Exception as e:  # one bad photo must not stop the rest
        return key, None, f"{type(e).__name__}: {e}"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("jobs", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--part", type=int, default=0)
    ap.add_argument("--of", type=int, default=1)
    ap.add_argument("--processes", type=int, default=4)
    ap.add_argument("--minutes", type=float, default=300)
    a = ap.parse_args()
    jobs = sorted(json.loads(a.jobs.read_text()).items())[a.part::a.of]
    a.out.mkdir(parents=True, exist_ok=True)
    end, clean, failed, done = time.time() + a.minutes * 60, 0, [], 0
    with Pool(a.processes, start) as pool:
        for key, data, problem in pool.imap_unordered(one, jobs):
            done += 1
            if data:
                (a.out / f"{key}.webp").write_bytes(data)
                clean += 1
            if problem:
                failed.append(f"{key} {problem}")
            if time.time() > end:
                break
    print(f"{done} of {len(jobs)} products, {clean} clean photos, {len(failed)} failed", *failed[:5], sep="\n")
    sys.exit(1 if len(failed) > max(5, done // 20) else 0)


if __name__ == "__main__":
    main()
