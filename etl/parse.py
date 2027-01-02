"""Parse the chains' price-transparency files into plain rows. No I/O here."""
import gzip
import io
import re
import xml.etree.ElementTree as ET
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

MAX_BYTES = 300 * 1024 * 1024


class BadFile(Exception):
    """The file is empty, corrupt, or not what its name says."""


def unpack(raw: bytes) -> bytes:
    if not raw:
        raise BadFile("empty file")
    if raw[:2] != b"\x1f\x8b":
        return raw
    try:
        with gzip.open(io.BytesIO(raw)) as f:
            data = f.read(MAX_BYTES + 1)
    except (OSError, EOFError) as e:
        raise BadFile(f"bad gzip: {e}") from e
    if len(data) > MAX_BYTES:
        raise BadFile("file too large")
    return data


def parse_xml(raw: bytes | ET.Element) -> ET.Element:
    """Parse, whatever the encoding, with lower-case tags and no namespaces."""
    if isinstance(raw, ET.Element):
        return raw
    data = unpack(raw)
    try:
        root = ET.fromstring(data)
    except (ET.ParseError, ValueError, LookupError) as first:
        root = _parse_with_fallback(data, first)
    for el in root.iter():
        el.tag = el.tag.rsplit("}", 1)[-1].lower()
    return root


def _parse_with_fallback(data, first):
    # Some files declare one encoding and are written in another.
    for enc in ("utf-8-sig", "windows-1255", "utf-16"):
        try:
            text = data.decode(enc)
            return ET.fromstring(re.sub(r"^\s*<\?xml[^>]*\?>", "", text))
        except (UnicodeError, ET.ParseError, ValueError):
            continue
    raise BadFile(f"bad xml: {first}")


def text(el, tag):
    child = el.find(tag)
    return (child.text or "").strip() if child is not None else ""


def decimal(value):
    try:
        d = Decimal(value)
    except (InvalidOperation, TypeError):
        return None
    return d if d.is_finite() else None


def agorot(value):
    """Shekels as text to whole agorot. Missing, zero or invalid is None, never 0."""
    d = decimal(value)
    if d is None or d <= 0:
        return None
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP)) or None


# --- product codes -----------------------------------------------------------

def valid_barcode(code: str) -> bool:
    if not code.isdigit() or not 8 <= len(code) <= 13:
        return False
    digits = [int(c) for c in code.zfill(13)]
    total = sum(d * (3 if i % 2 else 1) for i, d in enumerate(digits[:12]))
    return (10 - total % 10) % 10 == digits[12]


def product_key(chain: str, code: str, weighted: bool) -> str:
    """A barcode shared by all chains, or "chain:code" when it is only internal.

    Codes starting 729000000 look like real barcodes but each chain assigns
    them itself: the same code is a pepper in one chain and a zucchini in another.
    """
    code = code.strip()
    bare = code.lstrip("0")
    # Some branches write the code of weighed goods in short: 691 for 7290000000691.
    if weighted and 0 < len(bare) <= 7:
        return f"{chain}:729{bare:0>10}"
    internal = (
        weighted
        or not valid_barcode(bare)
        or bare.startswith("729000000")
        or (len(bare) == 13 and bare.startswith("2"))
    )
    return f"{chain}:{code}" if internal else bare


# --- files -------------------------------------------------------------------

def parse_prices(raw: bytes, chain: str) -> dict:
    root = parse_xml(raw)
    out = {}
    for el in root.iter("item"):
        code = text(el, "itemcode")
        if not code:
            continue
        weighted = text(el, "bisweighted") == "1"
        key = product_key(chain, code, weighted)
        out[key] = {
            "key": key,
            "code": code,
            "name": text(el, "itemname") or text(el, "itemnm"),
            "qty": text(el, "quantity"),
            "unit": text(el, "unitqty"),
            "weighted": int(weighted),
            "price": agorot(text(el, "itemprice")),
            "last_sale": text(el, "lastsaledatetime")[:10] or None,
        }
    if not out:
        raise BadFile("no items")
    return out


def known(value: str) -> str:
    """Some chains write "unknown" or 0 where they have nothing to say, or a link."""
    value = " ".join(re.sub(r"https?\S*", "", value).split())
    return "" if value.lower() in ("unknown", "0") else value


def branch_name(value: str, number: str = "") -> str:
    """The name on the sign, without the chain's own marks: "זכיין - קדימה ת." is קדימה."""
    value = re.sub(rf"^\s*{number.lstrip('0') or '-'}\s|\(\d+\)|[#@]", " ", value)
    before, _, after = value.partition("זכיין")
    value = re.sub(r"(?i)\bam\s?-?\s?pm(?![a-z])-?", "AM:PM ", before.strip(" -*/") or after)
    value = re.sub(r"\*|(?<=\s)(?:ת\.|ס\.מ)(?=\s|$)", " ", value).replace("נטו ח.", "נטו חיסכון ")
    return " ".join(value.split()).strip("- ")


# The small shops in Dor Alon's petrol stations, 1,600 products each. AM:PM, the village
# shops and the large "סופר אלונית" stay.
NOT_SUPERMARKETS = {"doralon": {"002"}}
# Restaurants publish no prices at all. Wolt's couriers have a price list of their own, next
# to the one of the same shop. The rest are warehouses and the chain's own bookkeeping.
NOT_A_SHOP = re.compile("מסעדה|פודטראק|קיטש|וולט|פארם פלוס|ספירות|ספירת|חברה ראשית|(?<![א-ת])מחסן(?![א-ת])")


ONLINE = re.compile("^אונליין|אינטרנט")
TYPE_IS_WRONG = ("mahsanei",)  # it marks two shops, in Lehavim and Ein Yahav, as online


# Shufersal's Be pharmacies, which the app leaves out by their name. These five are listed without it:
# like the other 93, they sell no fruit, vegetables, eggs, chicken or meat at all.
BE_TOO = {"shufersal": ("322", "631", "656", "660", "672")}


def parse_stores(raw: bytes, chain: str) -> list:
    root = parse_xml(raw)
    skip = {id(el) for sub in root.iter("subchain") for el in sub.iter("store")
            if text(sub, "subchainid") in NOT_SUPERMARKETS.get(chain, ())}
    out = {}
    for el in root.iter("store"):
        sid = text(el, "storeid")
        if sid and id(el) not in skip and not NOT_A_SHOP.search(text(el, "storename")):
            branch = {
                "chain": chain,
                "store": sid.zfill(3),
                "name": branch_name(text(el, "storename"), sid),
                "address": known(text(el, "address")),
                "city": known(text(el, "city")),
                "online": int(bool(ONLINE.search(text(el, "storename")))
                              or text(el, "storetype") == "2" and chain not in TYPE_IS_WRONG),
            }
            if branch["store"] in BE_TOO.get(chain, ()):
                branch["name"] = f"BE {branch['name']}"
            # Some lists have a branch several times, and only one of them in full.
            old = out.get(branch["store"])
            if not old or sum(map(bool, branch.values())) > sum(map(bool, old.values())):
                out[branch["store"]] = branch
    if not out:
        raise BadFile("no stores")
    return list(out.values())


COUPON = re.compile("קופון|פיצוי")
# "ת.קצר" is stock about to expire: the price is for the marked packs only.
# "קיזוז אריזה" takes the tray off the scales. The price of a kilo of food does not change.
CONDITION = re.compile(r"בקני|בהזמנה|ת\.\s?קצר|תוקף קצר|(?:קיזוז|זיכוי) אריזה")
SPEND = re.compile(r"(?<![א-ת])(?:מעל|מע|מות(?:נה)?)\s*(?:ב-?\s*)?(\d+)")
DEPOSIT = re.compile(r"(?:(\d+(?:\.\d{1,2})?)\s*)?פי?קדון")
BOTTLE = 30  # agorot
PACKS = (1, 4, 6, 12, 24)  # bottles in one item. 1.20 is also the deposit of a returnable bottle.
# These leave the deposit out of the number, and only the text has it: 19.40 for "2 ב20".
DEPOSIT_APART = ("zolvebegadol", "bareket")
RATE_OF_ONE = ("victory", "mahsanei", "hcohen")
# Their own rates show that the deposit is in the shelf price too, so there is nothing to take off.
DEPOSIT_INSIDE = (*RATE_OF_ONE, "hazihinam")
N_FOR_P = re.compile(r"(?<![\d.])(\d+)\s*-?\s*ב-?\s*(\d+(?:\.\d+)?)")
WEIGHT_FOR_P = re.compile(r'(?<![\d.])(\d+(?:\.\d+)?)\s*(ק"?ג|גרם|גר|ג)?\s*-?\s*ב\s*-?\s*(\d+(?:\.\d+)?)')
PER_100_GRAMS = re.compile(r"100\s*גר?ם?|ל\s*100\b")
AT_PRICE = re.compile(r"(?:^|[\s.])ב-?\s?(\d+\.\d{1,2})|^(\d+\.\d{1,2})\s")
PLUS = re.compile(r"(?<!\d)1\+1(?!\d)")


def deposit(item: dict) -> int:
    """Bottle deposit per unit. A promotion's price includes it, and the shelf price does not.

    Where the discount rate has two decimals it was worked out from the shelf price
    plus the deposit, and that is exact enough to tell how many bottles there are.
    """
    rate, qty, price = decimal(item["rate"]), decimal(item["min_qty"]), agorot(item["price"])
    if item["deposit_inside"] or "." not in item["rate"] or not (item["shelf"] and price and qty) or qty < 1 or not 0 < rate < 100:
        return 0
    paid = 1 - rate / 100
    extra = price / (qty * paid) - item["shelf"]
    slack = price / (qty * paid * paid) * Decimal("0.00005") + 1
    bottles = round(extra / BOTTLE)
    exact = 1 <= bottles <= 24 and slack < 10 and abs(extra - BOTTLE * bottles) <= slack
    return BOTTLE * bottles if exact else 0


def fits_rate(items: list, qty: int, price: int, within=5) -> bool:
    """Whether the discount the chain itself worked out matches ours, for most products."""
    gaps = []
    for i in items:
        rate, bottle = decimal(i["rate"]), deposit(i)
        if i["shelf"] and rate:
            paid = Decimal(price + qty * bottle) / (qty * (i["shelf"] + bottle))
            gaps.append(abs(100 - 100 * paid - rate))
    return sum(gap <= within for gap in gaps) * 2 >= len(gaps)


def has_exact_rates(items: list) -> bool:
    """A discount with decimals on every product: enough to prove what a price is for."""
    return all("." in i["rate"] and decimal(i["rate"]) and i["shelf"] for i in items)


def weight_for_price(desc: str, items: list, qty: Decimal, price: int) -> tuple | None:
    """Kilos and their price in agorot, for "3 ב 110" on goods sold by weight.

    The file has 91.65 from 2.5 kg for it, which is the same 36.66 a kilo: packs are
    never exactly 3 kg, so a little less is enough. "300 ב 22" is in grams.
    """
    for m in WEIGHT_FOR_P.finditer(desc):
        kilos, total = Decimal(m[1]), agorot(m[3])
        if (m[2] or "").startswith("ג") or kilos >= 50:
            kilos /= 1000
        if (total and 0 <= kilos - qty <= Decimal("0.5") and abs(price / qty - total / kilos) <= 1
                and fits_rate(items, 1, round(total / kilos))):
            return kilos, total
    # The text is cut or written another way, but the exact discount leaves one reading.
    if has_exact_rates(items) and fits_rate(items, 1, round(price / qty), Decimal("0.1")):
        return qty, price
    return None


def classify(p: dict, groups: list) -> tuple:
    """Return (kind, min_qty, price in agorot, percent in basis points).

    Anything not fully understood is "text": shown to the user as written and
    never used in a total.
    """
    unknown = ("text", None, None, None)
    desc = p["description"]
    if p["coupon"]:
        return ("coupon", None, None, None)
    spend = SPEND.search(desc)
    if CONDITION.search(desc) or p["restricted"] or (spend and agorot(spend[1]) != p["min_purchase"]):
        return unknown
    if PLUS.search(desc):
        keys = {frozenset(i["key"] for i in items) for items in groups}
        return ("one_plus_one", 2, None, None) if len(keys) == 1 else unknown
    if len(groups) != 1:
        return unknown
    items = groups[0]
    if len({(i["reward"], i["min_qty"]) for i in items}) != 1:
        return unknown
    reward, qty = items[0]["reward"], decimal(items[0]["min_qty"])
    prices = {agorot(i["price"]) for i in items}
    price = prices.pop() if len(prices) == 1 else None
    n_for_p = N_FOR_P.search(desc)
    # Goods sold by weight list a token minimum such as 0.01 kg: any amount counts.
    any_weight = qty is not None and 0 < qty <= Decimal("0.1")
    if not any_weight and (qty is None or qty < 1 or qty != int(qty)):
        found = reward in ("1", "3", "10") and qty and price and weight_for_price(desc, items, qty, price)
        if not found:
            return unknown
        p["from_qty"] = float(qty)
        return ("bundle", float(found[0]), found[1], None)
    qty = None if any_weight or (qty == 1 and p["by_kilo"]) else int(qty)

    if reward == "2":
        rates = {decimal(i["rate"]) for i in items}
        rate = rates.pop() if len(rates) == 1 else None
        if qty not in (None, 1) or rate is None or not 0 < rate < 100:
            return unknown
        return ("percent", qty, None, int(rate * 100))

    if reward not in ("1", "3", "10") or price is None:
        return unknown
    # Neither the chain's own text nor its discount rate may contradict the numbers.
    if qty and qty > 1:
        if n_for_p and int(n_for_p[1]) != qty:
            return unknown
        said = agorot(n_for_p[2]) if n_for_p else None
    else:
        m = AT_PRICE.search(desc)
        said = agorot(m[1] or m[2]) if m else None
        if any_weight:
            # Some chains write the price of the minimum itself: 0.69 for 0.1 kg at 6.90 a kilo.
            part = decimal(items[0]["min_qty"])
            kilo = int(price / part)
            # 0.04 for 0.01 kg is rounded, and the price of a kilo is next to it: 3.90.
            if items[0]["per_unit"] and round(items[0]["per_unit"] * part) == price:
                kilo = items[0]["per_unit"]
            if has_exact_rates(items) and not fits_rate(items, 1, price) and fits_rate(items, 1, kilo, 1):
                price = kilo
        if said and said * 10 == price and PER_100_GRAMS.search(desc):
            said = price
    extra = min(deposit(i) for i in items) * (qty or 1)
    bottle = DEPOSIT.search(desc)
    if bottle and not extra and not items[0]["deposit_inside"]:
        # Shufersal's rates are whole numbers, but its text gives the price without the
        # deposit, right before that word: "ישח 34.60 פקדון יין".
        said = said or agorot(bottle[1])
        extra = price - (said or price)
        if extra <= 0 or extra % (BOTTLE * (qty or 1)):
            return unknown
    if said and p["deposit_apart"] and said - price in [BOTTLE * n * (qty or 1) for n in PACKS]:
        said = price
    # A bundle is sometimes the price of one, rounded and multiplied: 99.88 for "4 ב99.90".
    near = qty if qty and qty > 1 else 0
    if (said is not None and min(abs(said - price), abs(said - price + extra)) > near) or price <= extra:
        return unknown
    # Totals leave the deposit out everywhere, the way a till lists it apart.
    price -= extra
    if not fits_rate(items, qty or 1, price):
        return unknown
    return ("bundle" if qty and qty > 1 else "unit_price", qty, price, None)


def club_name(value: str) -> str | None:
    """Who a promotion is for. None is everyone.

    Chains write "1 - מועדון עובדים", "1=עובדי פז", "(1=מוסדות|1=עובדים)" or "("מוסדות=3" | "עובדים=3")".
    """
    value = value.strip()
    if re.fullmatch(r"0?(\s+-.*)?|0=.*", value):
        return None
    joined = " + " if "&" in value else " / "  # all of them are needed, or any one
    names = [re.sub(r"^\d+\s*(=|-\s)?|\s*=\s*\d+$", "", part.strip('()" ')).strip() for part in re.split(r"[|&]", value)]
    # King Store names every group of customers it has, and the club is one of them.
    if joined == " / " and "מועדון לקוחות" in names:
        return "מועדון לקוחות"
    return joined.join(n for n in names if n) or "מועדון"


# Victory says of almost every promotion that it may stop it without notice. Nobody is left out by that.
NO_RESTRICTION = ("", "הרשת רשאית להפסיק את המבצע בכל עת ללא הודעה מוקדמת")


def whole_rate(rate: str, qty: str, price: str) -> str:
    """The discount on all of a bundle, from the one that Victory's publisher works out.

    "2 ב27" on 15.90 is 15.09% off. It writes 8.16: the 2.40 saved on one, out of 27 + 2.40.
    """
    part, n, paid = decimal(rate), decimal(qty), decimal(price)
    if not part or not n or not paid or not 0 < part < 100 or n == 1 or n < 0 or paid < 0:
        return rate
    saved = n * paid * part / (100 - part)
    return f"{100 * saved / (paid + saved):.2f}"


def part_time(el) -> bool:
    """Valid only on some days or hours. The hours often just repeat the first and last moment."""
    days = set(re.findall(r"\d", text(el, "promotiondays")))
    if text(el, "additionalrestrictions") not in NO_RESTRICTION or (days and not days >= set("1234567")):
        return True
    start, end = text(el, "promotionstarthour")[:5], text(el, "promotionendhour")[:5]
    if not start or not end:
        return False  # one of them alone is the moment that it all starts or ends
    return (start not in ("", "00:00", "00:01", text(el, "promotionstartdatetime")[11:16])
            or end not in ("", "23:59", text(el, "promotionenddatetime")[11:16]))


def moment(day: str, hour: str, usual: str) -> str:
    """Many chains write the last day alone, as its first moment, and go on selling until it is over."""
    return day[:19] if day[11:19].strip("0:") or not day else f"{day[:10]}T{hour[:8] or usual}"


def most(items: list, limit) -> str | None:
    """How much one purchase can take. By weight it is written in kilos, tenths or grams."""
    amounts = [a for a in (decimal(i["max_qty"]) for i in items) if a and a > 0]
    amount = min(amounts) if amounts else None
    if any(0 < (decimal(i["min_qty"]) or 1) <= Decimal("0.1") for i in items):
        amount = amount or decimal(limit)
        while amount and amount > 10:
            amount /= 10
    return f"{amount.normalize():f}" if amount else None


def parse_promos(raw: bytes, chain: str, products: dict) -> list:
    """products: the branch's rows from parse_prices, by raw item code."""
    root = parse_xml(raw)
    if "promo" not in root.tag and root.find(".//promotions") is None \
            and root.find(".//promotion") is None:
        raise BadFile("not a promotions file")
    out = []
    for el in root.iter("promotion"):
        groups, unclear, least = [], False, None
        desc = text(el, "promotiondescription")
        for g in el.iter("group"):
            rows = list(g.iter("promotionitem"))
            whole = whole_rate if chain in RATE_OF_ONE else lambda rate, qty, price: rate
            items = [{
                "key": products[text(i, "itemcode")]["key"],
                "shelf": products[text(i, "itemcode")]["price"],
                "weighted": products[text(i, "itemcode")]["weighted"],
                "reward": text(i, "rewardtype"),
                "min_qty": text(i, "minqty"),
                "max_qty": text(i, "maxqty"),
                "rate": whole(text(i, "discountrate"), text(i, "minqty"), text(i, "discountedprice")),
                "price": text(i, "discountedprice"),
                "per_unit": agorot(text(i, "discountedpricepermida")),
                "deposit_inside": chain in DEPOSIT_INSIDE,
            } for i in rows if text(i, "itemcode") in products]
            amount = agorot(text(g, "minpurchaseamount"))
            least = max(least or 0, amount or 0) or None
            if items:
                groups.append(items)
                # The amount may be of these products only, unless the text says otherwise.
                unclear |= bool(amount) and not SPEND.search(desc)
            elif any(text(i, "itemcode").strip("0") for i in rows):
                unclear = True  # needs products this branch does not sell
        if not groups:
            continue
        club = club_name(text(el, "clubid"))
        limit = text(el, "redemptionlimit")
        p = {
            "ext_id": text(el, "promotionid"),
            "description": desc,
            "start": moment(text(el, "promotionstartdatetime"), text(el, "promotionstarthour"), "00:00:00"),
            "end": moment(text(el, "promotionenddatetime"), text(el, "promotionendhour"), "23:59:59"),
            "club": club,
            "coupon": text(el, "additionaliscoupon") == "1" or bool(COUPON.search(desc)),
            "restricted": unclear or part_time(el),
            "limit": limit if limit.strip("0") else None,
            "max_qty": most(groups[0], limit),
            "min_purchase": least,
            "from_qty": None,
            "deposit_apart": chain in DEPOSIT_APART,
            # There "1" is only the price of a kilo, and any weight gets it: "בשר טחון ב45ש"ח לק"ג".
            "by_kilo": chain in RATE_OF_ONE and all(i["weighted"] for items in groups for i in items),
        }
        p["kind"], p["min_qty"], p["price"], p["rate"] = classify(p, groups)
        p["keys"] = sorted({i["key"] for items in groups for i in items})
        out.append(p)
    return out
