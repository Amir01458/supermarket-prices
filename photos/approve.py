"""Leave in the folder only the photos that a person saw and found good enough for the app.

python -m photos.approve site/v1/photos
"""
import sys
from pathlib import Path

LIST = Path(__file__).with_name("approved.txt")


def keep(folder: Path, approved: set) -> tuple:
    photos = list(folder.glob("*.webp"))
    for p in photos:
        if p.stem not in approved:
            p.unlink()
    return len(photos), sum(p.exists() for p in photos)


if __name__ == "__main__":
    print("%d photos, %d approved" % keep(Path(sys.argv[1]), set(LIST.read_text().split())))
