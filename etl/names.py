"""One name, size and pack for a product, out of the different ones the chains give the same barcode.

Some names count what a supplier's carton holds, such as "קרקר זהב 12*150גרם" for a single box of
150 grams, and some are cut after 20 letters. Next to a price, either of them misleads.
"""
import re
from collections import Counter

SIZES = (  # what the chains write, the unit, and how much of it
    (r'קילוגרמים|קילוגרם|קילו|ק"ג|קג|ק\'ג', "גרם", 1000), (r"גרמים|גרם|גר|ג", "גרם", 1),
    (r'מיליליטר|מ"ל|מל|מ\'ל', "מיליליטר", 1), (r"ליטרים|ליטר|לי|ל", "מיליליטר", 1000))
UNIT = "|".join(words for words, _, _ in SIZES)
NUMBER = r"\d+(?:\.\d+)?"
PIECES = r"יחידות|יחידה|יחי|יח"
END = r"(?![א-ת])['\"׳]?"
SIZE = re.compile(rf"({NUMBER})\s*({UNIT}){END}")
TIMES = re.compile(rf"(?<!\d)(?<!\d\.)({NUMBER})\s*(?:({UNIT}|{PIECES}){END})?\s*[*xX×]\s*({NUMBER})\s*(?:({UNIT}|{PIECES}){END})?")
COUNT = re.compile(rf"(?<!\d)(?<!\d\.)(\d+)\s*(?:{PIECES}){END}")
#: Said of several packs sold as one.
# "בייגלה שמיניות" is a shape.
PACKS = {2: r"זוג|זוגי", 3: r"שלישי\S*", 4: r"רביעי\S*", 5: r"חמישי\S*", 6: r"ש?שישי\S*", 8: r"שמיני(?!ות)\S*", 10: r"עשירי\S*", 12: r"תריסר"}
PACK = re.compile(rf"(?<![א-ת])(?:מארז|מאגדת|מולטיפק|{'|'.join(PACKS.values())})(?![א-ת])")
#: Notes of the supplier or the chain to itself.
NOTES = re.compile(r"^\d{6,}(?!\d)|\(\s*\d{1,3}\s*\)|(?<!\S)1/\d+(?!\S)|\((?:מחיר לארגז|פסח)\)|יצרן\s*/\s*מותג.*|יצרן/מות\S*.*|\(?אין חזרות\)?|(?<!\d)20[12]\d(?!\d)|(?<![א-ת])(?:חדש|בארגז|בקרטון|פיקוח|מבצע)(?![א-ת])")
KOSHER = {"כלפ", "כשלפ", "בדצ", "כשר", "לפסח"}  # true of much, and chosen by no one as a name
MOST = 60  # of anything in one pack


def base(number: str, unit: str) -> tuple | None:
    """("גרם" or "מיליליטר", how much)."""
    for words, name, times in SIZES:
        if re.fullmatch(words, unit.strip()):
            n = float(number)
            # Some write 250 litres of cheese.
            return name, round(n if times > 1 and n >= 50 else n * times, 3)
    return None


def size_of(qty: str, unit: str) -> tuple | None:
    """From the chain's own fields. "1 unit" says nothing."""
    if not re.fullmatch(NUMBER, qty or "") or float(qty) <= 0:
        return None
    if unit in ("יחידות", "יחידה", "מטרים"):
        return ("מטרים" if unit == "מטרים" else "יחידות", float(qty)) if float(qty) > 1 else None
    return base(qty, unit)


def is_guess(name: str, qty: str, unit: str) -> bool:
    """A kilo or a litre is also what some write when they do not know."""
    stated = size_of(qty, unit)
    return bool(stated) and stated[1] == 1000 and float(qty) == 1 and stated not in [base(*m) for m in SIZE.findall(name)]


def multiples(name: str) -> list:
    """Every "10*25 גרם", either way round, as (how many, how much)."""
    out = []
    for a, first, b, second in TIMES.findall(name):
        for many, its, much, unit in ((a, first, b, second), (b, second, a, first)):
            if re.fullmatch(UNIT, its or "") or not re.fullmatch(r"\d+", many) or int(many) < 2:
                continue
            unit = unit if re.fullmatch(UNIT, unit or "") else its if re.fullmatch(UNIT, its or "") else first if re.fullmatch(UNIT, first or "") else second
            size = base(much, unit) if re.fullmatch(UNIT, unit or "") else None
            if size:
                # "39x3 גר" is three of 39 grams, and "140X4 גרם" is four of 140.
                small = size[1] == int(size[1]) and 2 <= size[1] <= MOST and not re.fullmatch(PIECES, its or "")
                if small and (int(many) > MOST or size[1] < 10 and int(many) > 12):
                    out.append((int(size[1]), float(many)))
                elif int(many) <= MOST:
                    out.append((int(many), size[1]))
    return out


def near(a: float, b: float) -> bool:
    return abs(a - b) <= max(a, b) * 0.02


def measure(offers: list) -> tuple:
    """(how much there is in all, its unit, how many packs it is made of), by what most chains say."""
    votes, units, voters = Counter(), Counter(), {}
    guess = [at for at, (name, qty, unit) in enumerate(offers) if is_guess(name, qty, unit)]
    for at, (name, qty, unit) in enumerate(offers):
        stated = size_of(qty, unit)
        for size in {stated, *(base(*m) for m in SIZE.findall(name))} - {None}:
            weight = 1 if size != stated else 0.5 if at in guess else 2
            votes[size[1]] += weight
            units[size[::-1]] += weight
            voters.setdefault(size[1], set()).add(at)
    if len(offers) > 1:
        for much in [much for much, who in voters.items() if who <= set(guess) and len(who) * 2 <= len(offers)]:
            del votes[much]
    if not votes:
        return None, "", 1
    total = max(votes, key=lambda much: (votes[much], much))
    sizes = lambda much: {at for size, who in voters.items() if size in votes and abs(size - much) <= 0.06 * much for at in who}
    written = {(n, much) for name, _, _ in offers for n, much in multiples(name)}

    def multiplied(n: int, much: float) -> bool:
        """"חמישייה 102.5 גרם" may be the five together. Then hardly anyone states more, or someone writes "5*20 גרם"."""
        whole = sizes(n * much)
        one = sizes(much) - whole
        return any(n == m and abs(n * each - much) <= 0.06 * much for m, each in written) or len(one) >= 4 and len(whole) * 3 < len(one)

    for n, much in sorted(written):
        # One wrong total can win where the right one is rounded to 102, 103 and 104.
        if near(n * much, total) and multiplied(n, much):
            total = max((size for size in votes if abs(size - much) <= 0.06 * much), key=lambda size: (votes[size], size), default=total)
            break
    kind = max((u for much, u in units if much == total), key=lambda u: units[total, u])
    # 25 tea bags of 2 grams are one box.
    tea = total < 200 and any(re.search(r"(?<![א-ת])תה(?![א-ת])", name) for name, _, _ in offers)
    if kind not in ("גרם", "מיליליטר") or tea or any("בודד" in name for name, _, _ in offers):
        return total, kind, 1
    grouped = sum(bool(PACK.search(name)) for name, _, _ in offers) * 3 >= len(offers)
    called_pack = any(PACK.search(name) for name, _, _ in offers)
    many = Counter()
    counts = {n for n, said in PACKS.items() if any(re.search(rf"(?<![א-ת])(?:{said})(?![א-ת])", name) for name, _, _ in offers)}
    sure = set()
    for at, (name, _, _) in enumerate(offers):
        pairs = set(multiples(name))
        for n, words in PACKS.items():
            if re.search(rf"(?<![א-ת])(?:{words})(?![א-ת])", name):
                # Of the whole, or of each: "שישייה 1.5 ליטר" is 9 litres when another chain says so.
                pairs |= {(n, much) for _, much in (base(*m) for m in SIZE.findall(name)) if votes[n * much]}
        if called_pack:  # "מארז 330 מל" of 1320
            pairs |= {(round(total / much), much) for its, much in (base(*m) for m in SIZE.findall(name)) if its == kind and 2 <= total / much <= 12 and near(round(total / much) * much, total)}
        for n, much in pairs:
            if much in counts and n not in counts:  # "35*10 גרם" of what others call ten
                n, much = int(much), float(n)
            if near(n * much, total):
                many[n, total] += 1
            elif grouped and near(much, total):
                # Most give the size of one of them.
                if multiplied(n, much):
                    continue
                many[n, n * much] += 1
                if sizes(n * much) - {at}:
                    sure.add((n, n * much))
    # One chain alone may have multiplied what is already the whole.
    many = {p: times for p, times in many.items() if (near(p[1], total) or times > 1 or p in sure or len(offers) == 1) and p[1] >= 5 * p[0]}
    if not many:
        return total, kind, 1
    n, whole = max(many, key=lambda p: (near(p[1], total), many[p] + (p[0] in counts), -p[0]))
    return whole, kind, n


FINAL = str.maketrans("ךםןףץ", "כמנפצ")


def words(name: str) -> list:
    """What says something about the product: no sizes, no marks."""
    plain = re.sub(r"[\"'`׳״’]", "", COUNT.sub(" ", SIZE.sub(" ", TIMES.sub(" ", name)))).translate(FINAL).lower()
    plain = re.sub(r"(?<!\d)%\s?(\d+(?:\.\d+)?)", r" \1% ", plain)
    return [w for w in re.findall(r"\d+(?:\.\d+)?%|[^\W\d_]+", plain) if len(w) > 1 and w not in KOSHER]


def best(offers: list) -> tuple:
    """(name, qty, unit, pack). offers: what each chain writes, as (name, qty, unit)."""
    offers = [o for o in offers if o[0]] or offers
    total, unit, pack = measure(offers)
    said = [words(name) for name, _, _ in offers]
    known = Counter(w for ws in said for w in set(ws))

    fat = Counter(w for ws in said for w in set(ws) if w.endswith("%"))
    fat = max(fat, key=lambda w: (fat[w], w)) if fat and max(fat.values()) >= max(2, len(offers) / 4) else None
    grouped = [bool(PACK.search(name)) for name, _, _ in offers]

    def carton(name: str) -> bool:
        pairs = multiples(name)
        return bool(pairs) and (total is None or not any(near(n * much, total) for n, much in pairs))

    def other_size(name: str) -> bool:
        sizes = [base(*m)[1] for m in SIZE.findall(name)]
        return bool(total and sizes) and not any(near(s, total) or near(s * pack, total) for s in sizes)

    def score(at: int) -> tuple:
        name, mine = offers[at][0], said[at]
        points = 0.0
        for w in dict.fromkeys(mine):
            points += 1 if known[w] > 1 else 0.3
        last = mine[-1] if mine else ""
        ends_with_word = bool(re.search(r"[א-ת]$", name.strip("'\"׳ ")))
        longer = max((known[w] for w in known if w != last and w.startswith(last)), default=0)
        cut = ends_with_word and longer >= (1 if known[last] == 1 else known[last] * 2) or bool(re.search(r"\s\d+$|[א-ת]\s+[א-ת]$", name)) or name.count("(") != name.count(")")
        count = COUNT.search(name)
        alone = count and pack == 1 and total and sum(bool(re.search(rf"(?<!\d){count[1]}(?!\d)", n)) for n, _, _ in offers) * 4 <= len(offers)
        points -= 3 * carton(name) + 2 * other_size(name) + 2 * bool(alone) + 1.5 * cut + 0.7 * (len(name) in (19, 20)) + len(NOTES.findall(name)) + 0.5 * len(re.findall(r"[א-ת]\.", name))
        points += 0.4 * (total is not None and bool(SIZE.search(name)))
        if fat:  # 3% and 1% are not the same milk
            points += 1 if fat in mine else -1 if any(w.endswith("%") for w in mine) else 0
        if pack == 1 and sum(grouped) * 3 >= len(offers) and sum(grouped) > 1:
            points += 1.5 * grouped[at]
        return points - max(0, len(name) - 45) / 8, len(name), name

    name = offers[max(range(len(offers)), key=score)][0]
    if carton(name) and pack == 1:
        name = TIMES.sub(lambda m: f" {m[3]} {m[4]}" if re.fullmatch(UNIT, m[4] or "") else f" {m[1]} {m[2]}" if re.fullmatch(UNIT, m[2] or "") else m[0], name)
    name = re.sub(r"(?<=[א-ת]{2})(?=\d)", " ", NOTES.sub(" ", name))
    name = re.sub(r"(?<![\d%])%\s?(\d+(?:\.\d+)?)(?![\d.])", r"\1%", name)
    name = " ".join(name.split()).strip(" -,/*.") or name
    if total is None:
        said = [(qty, unit) for name, qty, unit in offers
                if len(offers) == 1 or not is_guess(name, qty, unit) and re.fullmatch(r"[\d.]+", qty or "") and float(qty) > 1] or [("", "")]
        return name, *Counter(said).most_common(1)[0][0], pack
    return name, f"{total:.10g}", unit, pack


def more_words(name: str, offers: list, most=6) -> str:
    """What several chains write and the chosen name does not, so that a search for it still finds the product."""
    have = words(name)
    known = Counter(w for n, _, _ in offers for w in set(words(n)))
    return " ".join([w for w, times in known.most_common() if times > 1 and (len(w) > 2 or w.endswith("%")) and not any(w in h for h in have)][:most])
