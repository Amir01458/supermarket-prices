"""All products and prices here are mock data."""
import gzip
import json
import re
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from etl import build, parse, run, sources, staples
from etl.sources import describe

MILK, TUNA, PEPPER = "7290000042015", "7290000304663", "7290000000107"
HAM = "7290000000206"


def item(code, price="5.90", name="מוצר", weighted=0):
    return (f"<Item><ItemCode>{code}</ItemCode><ItemName>{name}</ItemName>"
            f"<bIsWeighted>{weighted}</bIsWeighted><ItemPrice>{price}</ItemPrice>"
            f"<LastSaleDateTime>2026-12-30T10:00:00</LastSaleDateTime></Item>")


def prices(*items):
    return gzip.compress(f"<Root><Items>{''.join(items)}</Items></Root>".encode())


def codes(n):
    """n distinct valid barcodes."""
    out = []
    for i in range(n):
        body = f"72911{i:07d}"
        out.append(next(body + str(d) for d in range(10) if parse.valid_barcode(body + str(d))))
    return out


def group(*items, minimum=""):
    rows = "".join(
        f"<PromotionItem><ItemCode>{c}</ItemCode><RewardType>{r}</RewardType><MinQty>{q}</MinQty>"
        f"<DiscountRate>{rate}</DiscountRate><DiscountedPrice>{p}</DiscountedPrice></PromotionItem>"
        for c, r, q, p, rate in items)
    return (f"<Group><MinPurchaseAmount>{minimum}</MinPurchaseAmount>"
            f"<PromotionItems>{rows}</PromotionItems></Group>")


def promo(desc, *groups, coupon=0, club="0", extra="", chain="a"):
    xml = (f"<Root><Promotions><Promotion><PromotionID>1</PromotionID>"
           f"<PromotionDescription>{desc}</PromotionDescription><ClubID>{club}</ClubID>"
           f"<AdditionalIsCoupon>{coupon}</AdditionalIsCoupon>{extra}"
           f"<Groups>{''.join(groups)}</Groups></Promotion></Promotions></Root>")
    sold = {code: {"key": code, "price": price, "weighted": int(code == HAM)}
            for code, price in ((MILK, 1390), (TUNA, 1390), (HAM, 10000))}
    return parse.parse_promos(xml.encode(), chain, sold)[0]


def kind(p):
    return p["kind"], p["min_qty"], p["price"], p["rate"]


TEXT = ("text", None, None, None)


class Money(unittest.TestCase):
    def test_exact_agorot(self):
        for text, want in (("19.99", 1999), ("0.29", 29), ("1.005", 101), ("7", 700)):
            self.assertEqual(parse.agorot(text), want)

    def test_missing_is_none_never_zero(self):
        for text in ("", "0", "0.00", "-1", "abc", "NaN", None):
            self.assertIsNone(parse.agorot(text))


class Codes(unittest.TestCase):
    def test_real_barcode_is_shared(self):
        self.assertEqual(parse.product_key("a", MILK, False), MILK)

    def test_leading_zero_variants_match(self):
        self.assertEqual(parse.product_key("a", "0064144090051", False),
                         parse.product_key("b", "64144090051", False))

    def test_internal_codes_never_match_between_chains(self):
        for code, weighted in ((PEPPER, False), (MILK, True), ("1234", False)):
            self.assertNotEqual(parse.product_key("a", code, weighted),
                                parse.product_key("b", code, weighted))


    def test_the_two_forms_of_a_weighed_code_are_one_product(self):
        key = "ramilevy:7290002679097"
        for code in ("2679097", "7290002679097"):
            self.assertEqual(parse.product_key("ramilevy", code, True), key)
        self.assertEqual(parse.product_key("ramilevy", "100", True), "ramilevy:7290000000100")
        self.assertEqual(parse.product_key("ramilevy", "2679097", False), "ramilevy:2679097")

    def test_a_product_kept_under_a_former_name_leaves_the_catalog(self):
        row = {"name": "mock", "qty": "1", "unit": "", "weighted": 1}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "catalog.sqlite.gz"
            for key in ("ramilevy:2679097", "ramilevy:7290002679097"):
                build.save_catalog(path, {key: {**row, "key": key}}, [], {})
            keys = build.open_db(path).execute("SELECT key FROM products").fetchall()
        self.assertEqual(keys, [("ramilevy:7290002679097",)])


    def test_the_name_comes_from_what_all_chains_write(self):
        row = {"key": "7290000074375", "name": "אסם קרקר זהב 12*150גרם", "qty": "1", "unit": "יחידה", "weighted": 0}
        offers = {row["key"]: {"a": (row["name"], row["qty"], row["unit"]), "b": ("קרקר זהב אסם 150 גרם", "150.00", "גרם"), "c": ("מארז במבה", "1", "")}}
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "catalog.sqlite.gz"
            build.save_catalog(path, {row["key"]: row}, [], {})
            build.save_catalog(path, {}, [], {}, offers=offers)
            read = lambda: build.open_db(path).execute("SELECT name, qty, unit, pack, also FROM products").fetchall()
            first = read()
            self.assertEqual(first, [("קרקר זהב אסם 150 גרם", "150", "גרם", 1, "")])
            # A day when only one chain has it, and a day when none has.
            build.save_catalog(path, {}, [], {}, offers={row["key"]: {"a": offers[row["key"]]["a"]}})
            self.assertEqual(read(), first)
            build.save_catalog(path, {}, [], {})
            self.assertEqual(read(), first)


class Files(unittest.TestCase):
    def test_windows_1255_with_namespace(self):
        xml = ('<?xml version="1.0" encoding="windows-1255"?><r xmlns="http://x/y"><Items>'
               + item(MILK, name="חלב") + "</Items></r>").encode("windows-1255")
        self.assertEqual(parse.parse_prices(xml, "a")[MILK]["name"], "חלב")

    def test_wrongly_declared_encoding(self):
        xml = ('<?xml version="1.0" encoding="utf-8"?><r>' + item(MILK, name="חלב")
               + "</r>").encode("windows-1255")
        self.assertEqual(parse.parse_prices(xml, "a")[MILK]["name"], "חלב")

    def test_utf16_stores_and_online_flag(self):
        xml = ("<Root><Store><StoreID>39</StoreID><StoreType>2</StoreType>"
               "<StoreName>אתר</StoreName></Store></Root>").encode("utf-16")
        s = parse.parse_stores(xml, "a")[0]
        self.assertEqual((s["store"], s["name"], s["online"]), ("039", "אתר", 1))

    def test_store_list_as_the_smaller_chains_write_it(self):
        def shop(number, name, address="unknown"):
            return (f"<Store><StoreID>{number}</StoreID><StoreType>1</StoreType><StoreName>{name}</StoreName>"
                    f"<Address>{address}</Address><City>0</City></Store>")
        xml = ("<Root><SubChains>"
               f"<SubChain><SubChainID>001</SubChainID><Stores>{shop(1, 'Am-pmאלנבי  69')}{shop(2, 'מסעדה')}</Stores></SubChain>"
               f"<SubChain><SubChainID>002</SubChainID><Stores>{shop(3, 'תחנת דלק')}</Stores></SubChain></SubChains></Root>")
        got = parse.parse_stores(xml.encode(), "doralon")
        self.assertEqual([(s["store"], s["name"], s["address"], s["city"]) for s in got], [("001", "AM:PM אלנבי 69", "", "")])
        self.assertEqual(len(parse.parse_stores(xml.encode(), "politzer")), 2)

    def test_online_and_names_of_the_copied_chains(self):
        def shop(number, name, kind, address=""):
            return (f"<Store><StoreId>{number}</StoreId><StoreName>{name}</StoreName>"
                    f"<StoreType>{kind}</StoreType><Address>{address}</Address></Store>")
        rows = parse.parse_stores(("<Root>" + shop(20, "20 להבים", 2, "מרכז מסחרי http://x 1")
                                   + shop(97, "97 אינטרנט", 1) + shop(400, "קרפור סיטי כפר סבא (1030)", 1)
                                   + "</Root>").encode(), "mahsanei")
        self.assertEqual([(r["name"], r["address"], r["online"]) for r in rows],
                         [("להבים", "מרכז מסחרי 1", 0), ("אינטרנט", "", 1), ("קרפור סיטי כפר סבא", "", 0)])

    def test_branch_names(self):
        for raw, want in (("זכיין - קדימה ת.", "קדימה"), ("קדימה - זכיין", "קדימה"), ("נטו ח. אגמים", "נטו חיסכון אגמים"),
                          ("AMPM אלנבי", "AM:PM אלנבי"), ("*צפת*", "צפת"), ("ת.ז. 5", "ת.ז. 5")):
            self.assertEqual(parse.branch_name(raw), want)

    def test_what_is_not_a_shop_and_a_branch_that_is_listed_twice(self):
        def shop(number, name, city=""):
            return f"<Store><StoreID>{number}</StoreID><StoreType>1</StoreType><StoreName>{name}</StoreName><City>{city}</City></Store>"
        rows = (shop(1, "רהט וולט"), shop(2, "מחסן"), shop(3, "מחסני השוק"), shop(4, "חברה ראשית"),
                shop(5, "צפת"), shop(5, "צפת", "8000"), shop(5, "צפת"), shop(6, "אונליין - רמלה"))
        got = parse.parse_stores(f"<Root>{''.join(rows)}</Root>".encode(), "a")
        self.assertEqual([(s["store"], s["name"], s["city"], s["online"]) for s in got],
                         [("003", "מחסני השוק", "", 0), ("005", "צפת", "8000", 0), ("006", "אונליין - רמלה", "", 1)])

    def test_the_newest_file_of_a_branch(self):
        class Site(sources.Listed):
            read = 0

            def listing(self):
                self.read += 1
                for day in (1, 3, 2):
                    yield f"PriceFull7290058140886-001-005-2027010{day}-120023.gz", day

            def download(self, link):
                return link
        site = Site()
        self.assertEqual(site.fetch("PriceFull", "005"), ("20270103120023", 3))
        self.assertIsNone(site.fetch("PromoFull", "005"))
        self.assertEqual(site.read, 1)

    def test_broken_files_are_rejected(self):
        good = prices(item(MILK))
        for raw in (b"", good[:40], b"<Root><Item>", b"<Root></Root>", b"<html>error</html>"):
            with self.assertRaises(parse.BadFile):
                parse.parse_prices(raw, "a")

    def test_file_names(self):
        self.assertEqual(describe("PriceFull7290058140886-001-005-20270101-120023.gz"),
                         ("PriceFull", "005", "20270101120023"))
        self.assertEqual(describe("Stores7290058140886-000-20270101-050500.xml")[:2],
                         ("Stores", None))
        self.assertIsNone(describe("Price7290058140886-001-001-20270101-070017.gz"))


PRICES = f"""found_folder,file_name,storeid,itemcode,itemname,bisweighted,itemprice,quantity\r
x/A,PriceFull7290696200003-001-205-20261231-050000.xml,205,{MILK},"חלב, 3%",0,5.90,1\r
,,,{TUNA},"טונה
בשמן",,,''\r
x/A,PriceFull7290696200003-001-207-20261231-060000.xml,207,{PEPPER},פלפל,1,5.90,''
,,,{MILK},חלב,0,,
x/A,PriceFull7290696200003-001-205-20261230-050000.xml,205,{MILK},ישן,0,1.00,1
"""
OFFERS = """found_folder,file_name,promotionid,promotiondescription,clubid,groups
x/A,PromoFull7290696200003-001-205-20261231-050000.xml,7,חלב ב5,0,"{""group"": {""minpurchaseamount"": ""NO_BODY"", ""promotionitems"": {""promotionitem"": [{""itemcode"": ""%s"", ""rewardtype"": ""3"", ""minqty"": ""1"", ""discountedprice"": ""5""}, {""itemcode"": ""%s"", ""rewardtype"": ""3"", ""minqty"": ""1"", ""discountedprice"": ""5""}]}}}"
x/A,PromoFull7290696200003-001-207-20261231-060000.xml,7,חלב ב5,0,''
,,8,פלפל ב4,,''
""" % (MILK, TUNA)
SHOPS = """found_folder,file_name,storeid,storename,address,city,storetype
x/A,StoresFull7290696200003-000-20261231-001702.gz.xml,205,לחי,לחי 16,8300,1
,,207,ירקות לחי,,,
"""


class CopiedTables(unittest.TestCase):
    def source(self, make=sources.Copied):
        source = make("folder", "name")
        tables = {"store_file": SHOPS, "price_full_file": PRICES, "promo_full_file": OFFERS}
        source.http = mock.Mock(get=lambda url: next(
            text.encode() for name, text in tables.items() if f"%2F{name}_name.csv" in url))
        return source

    def test_a_file_is_what_it_was(self):
        when, file = self.source().fetch("PriceFull", "205")
        rows = parse.parse_prices(file, "a")
        self.assertEqual(when, "20261231050000")  # and not the older one
        self.assertEqual([(r["name"], r["price"], r["qty"], r["weighted"]) for r in rows.values()],
                         [("חלב, 3%", 590, "1", 0), ("טונה\nבשמן", 590, "", 0)])
        self.assertIsNone(self.source().fetch("PriceFull", "999"))

    def test_promotion(self):
        source = self.source()
        sold = {i["code"]: i for i in parse.parse_prices(source.fetch("PriceFull", "205")[1], "a").values()}
        p, = parse.parse_promos(source.fetch("PromoFull", "205")[1], "a", sold)
        self.assertEqual((kind(p), p["club"], p["min_purchase"], p["keys"]),
                         (("unit_price", 1, 500, None), None, None, sorted([MILK, TUNA])))

    def test_produce_listed_as_another_shop_is_part_of_the_branch(self):
        source = self.source(sources.HaziHinam)
        self.assertEqual([b["store"] for b in parse.parse_stores(source.fetch("Stores")[1], "a")], ["205"])
        when, file = source.fetch("PriceFull", "205")
        rows = parse.parse_prices(file, "a")
        self.assertEqual((when, len(rows), rows[MILK]["name"]), ("20261231050000", 3, "חלב, 3%"))
        ids = [el.findtext("promotionid") for el in source.fetch("PromoFull", "205")[1]]
        self.assertEqual(ids, ["8", "7"])  # the one that both have is there once

    def test_half_a_shop_is_no_shop(self):
        source = self.source(sources.HaziHinam)
        source.fetch("Stores")
        del source.files["PriceFull", "207"]
        self.assertIsNone(source.fetch("PriceFull", "205"))


class Places(unittest.TestCase):
    PLACES = {"cities": {"70": "אשדוד"}, "towns_of": {"a-002": "שדרות"}, "stores": {"a-001": [31.8, 34.6, "place"]}}

    def test_city_name_and_position(self):
        place = lambda store, city: build.with_place(("a", store, "n", "addr", city, 0), self.PLACES)
        self.assertEqual(place("001", "70")[4:], ("אשדוד", 0, 31.8, 34.6, "place"))
        self.assertEqual(place("002", "")[4:], ("שדרות", 0, None, None, None))
        self.assertEqual(place("003", "999")[4], "")
        # A row that was already saved stays the same.
        self.assertEqual(build.with_place(place("001", "70"), self.PLACES), place("001", "70"))

    def test_every_position_is_in_israel_and_marked(self):
        places = json.loads(Path(build.__file__).with_name("places.json").read_text("utf-8"))
        self.assertGreater(len(places["stores"]), 400)
        for lat, lon, how in places["stores"].values():
            self.assertTrue(29.4 < lat < 33.45 and 34.2 < lon < 35.95 and how in ("place", "address", "street", "city"))


class Staples(unittest.TestCase):
    def test_every_code_is_whole_and_belongs_to_one_staple(self):
        rows = build.staples()
        keys = [k for _, _, _, joined in rows for k in joined.split(",")]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertEqual(len(rows), len({name for name, *_ in rows}))
        for name, _, weighted, joined in rows:
            for key in joined.split(","):
                self.assertRegex(key, r"^[a-z]+:\d{8,13}$" if weighted else r"^[1-9]\d{7,12}$|^[a-z]+:\d+$", name)

    def test_meat_of_chains_that_also_sell_what_is_not_kosher_is_not_matched(self):
        for name, _, _, joined in build.staples():
            if re.search("עוף|הודו|בקר", name):
                self.assertFalse({"dabach", "keshet", "kingstore", "tivtaam"} & {k.split(":")[0] for k in joined.split(",")}, name)

    def test_they_are_published_with_the_products(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "catalog.sqlite.gz"
            build.save_catalog(path, {}, [], {})
            build.save_catalog(path, {}, [], {})
            rows = build.open_db(path).execute("SELECT * FROM staples").fetchall()
        self.assertEqual(rows, build.staples())

    def test_coverage_counts_only_what_was_sold_lately(self):
        name, _, _, keys = next(r for r in build.staples() if r[3].startswith("shufersal:") and r[3].count("shufersal:") > 1)
        old, new = keys.split(",")[:2]
        item = lambda price, day: {"price": price, "last_sale": day}
        with tempfile.TemporaryDirectory() as d:
            save = lambda n, items: build.save_store(Path(d) / f"stores/shufersal-{n}.sqlite.gz", items, [], "2027-01-01T03:00:00")
            save("001", {old: item(100, "2026-10-01"), new: item(900, "2026-12-31")})
            save("002", {old: item(100, "2026-10-01")})
            branches, prices = staples.coverage(Path(d))
        self.assertEqual((branches["shufersal"], prices[name, "shufersal"]), (2, [900]))


class Promos(unittest.TestCase):
    def test_understood(self):
        self.assertEqual(kind(promo("2ב24 קמח", group((MILK, 10, "2.00", "24.00", "")))),
                         ("bundle", 2, 2400, None))
        self.assertEqual(kind(promo("סוכר ב9.90", group((MILK, 3, 1, "9.90", "29")))),
                         ("unit_price", 1, 990, None))
        self.assertEqual(kind(promo("20% הנחה", group((MILK, 2, 1, "25.52", "20.00")))),
                         ("percent", 1, None, 2000))

    def test_sold_by_weight(self):
        self.assertEqual(kind(promo("קטיף 6.90 תפוז", group((MILK, 3, "0.01", "6.90", "")))),
                         ("unit_price", None, 690, None))

    def test_kilos_for_a_price(self):
        for desc, reward, qty, price, want in (
                ("ב3- ב 110 שח שניצל", 10, "2.50", "91.65", (3, 11000, 2.5)),
                ("ב- 2 ב 140 שח כתף", 10, "1.50", "105.00", (2, 14000, 1.5)),
                ("ב3- ב 80 שח שוקיים", 10, "2.50", "66.65", (3, 8000, 2.5)),
                ("כנפיים 2 ב 18", 3, "1.850", "16.65", (2, 1800, 1.85)),
                ("300ב22 גבינה במשקל", 10, "0.30", "22.00", (0.3, 2200, 0.3)),
                ("שוקיים 2 קג ב60- רשתי", 1, "1.90", "57.00", (2, 6000, 1.9)),
                ("סלמי תה 300 גרם ב16", 1, "0.30", "16.00", (0.3, 1600, 0.3))):
            p = promo(desc, group((MILK, reward, qty, price, "")))
            self.assertEqual((p["kind"], p["min_qty"], p["price"], p["from_qty"]), ("bundle", *want), desc)

    def test_kilos_that_do_not_add_up_are_not_computed(self):
        for desc, qty, price, rate in (("כנפיים 2 ב 20", "1.850", "16.65", ""), ("5 ב 100", "1.50", "30.00", ""),
                                       ("שניצל", "1.50", "75.00", ""), ("2 ב 10", "1.50", "7.50", "5")):
            p = promo(desc, group((MILK, 10, qty, price, rate)))
            self.assertEqual((kind(p), p["from_qty"]), (TEXT, None), desc)

    def test_exact_rate_explains_a_cut_text(self):
        # 24.90 for 400 grams is 62.25 a kilo, 37.75% off a shelf price of 100.
        def deal(rate, price="24.90"):
            return promo("פסטרמה מעדניה ב", group((HAM, 3, "0.400", price, rate)))
        p = deal("37.75")
        self.assertEqual((p["kind"], p["min_qty"], p["price"], p["from_qty"]), ("bundle", 0.4, 2490, 0.4))
        for p in (deal("38"), deal(""), deal("30.00"), deal("37.75", "29.90")):
            self.assertEqual((kind(p), p["from_qty"]), (TEXT, None))

    def test_price_of_100_grams(self):
        for desc, qty, price, rate, want in (
                ("סלמון מעושן ב 7.90 ל 100 גר", "0.010", "79.00", "21.00", 7900),
                ("רוקפור -100 גרם ב7.90", "0.100", "7.90", "21.00", 7900),
                ("בננה - ב 69.00 לק  ג", "0.100", "6.90", "31.00", 6900),
                # No exact rate to prove it, so it stays as the file has it, or is not computed.
                ("פסטרמה ב 7.90", "0.010", "79.00", "21.00", None),
                ("בננה - ב 69.00 לק  ג", "0.100", "6.90", "", None)):
            p = promo(desc, group((HAM, 3, qty, price, rate)))
            self.assertEqual(kind(p), ("unit_price", None, want, None) if want else TEXT, desc)

    def test_bundle_written_as_a_rounded_price_of_one(self):
        self.assertEqual(kind(promo("כרעיים 4 ב50.90", group((MILK, 10, 4, "50.88", "")))), ("bundle", 4, 5088, None))
        self.assertEqual(kind(promo("כרעיים 4 ב50.90", group((MILK, 10, 4, "50.80", "")))), TEXT)

    def test_taking_off_the_tray_is_not_a_sale(self):
        self.assertEqual(kind(promo("קיזוז אריזה פילה", group((MILK, 2, 1, "", "4.00")))), TEXT)

    def test_stock_about_to_expire_is_not_everyones_price(self):
        for desc in ("ח 39.90 חזה הודו טרי-ת.קצר", "תוקף קצר 39.90"):
            self.assertEqual(kind(promo(desc, group((MILK, 3, "0.01", "39.90", "")))), TEXT)

    def test_weight_limit_in_any_unit_is_kilos(self):
        for qty, raw, want in (("0.01", "3", "3"), ("0.01", "30", "3"), ("0.01", "4000", "4"),
                               ("1", "30", None)):
            g = group((MILK, 3, qty, "9.90", ""))
            extra = f"<RedemptionLimit>{raw}</RedemptionLimit>"
            self.assertEqual(promo("א", g, extra=extra)["max_qty"], want)

    def test_zero_limit_means_no_limit(self):
        g = group((MILK, 3, 1, "9.90", ""))
        for raw, want in (("0", None), ("", None), ("10", "10")):
            extra = f"<RedemptionLimit>{raw}</RedemptionLimit>"
            self.assertEqual(promo("א", g, extra=extra)["limit"], want)

    def test_one_plus_one(self):
        g = group((MILK, 0, 1, "", ""))
        self.assertEqual(promo("חליטה 1+1", g, group((MILK, 1, 1, "0", "100")))["kind"],
                         "one_plus_one")
        self.assertEqual(promo("קנה חלב 1+1 טונה", g, group((TUNA, 1, 1, "0", "100")))["kind"],
                         "text")

    def test_coupons_even_when_not_flagged(self):
        g = group((MILK, 3, 1, "1.00", ""))
        self.assertEqual(promo("קופון פיצוי", g)["kind"], "coupon")
        self.assertEqual(promo("מבצע", g, coupon=1)["kind"], "coupon")

    def test_conditions_are_never_computed(self):
        g = (MILK, 3, 1, "2.80", "")
        self.assertEqual(kind(promo("פסטה ב2.80 מעל 75", group(g))), TEXT)
        self.assertEqual(kind(promo("פסטה ב2.80", group(g, minimum="75.00"))), TEXT)
        self.assertEqual(kind(promo("פסטה ב2.80", group(g),
                                    extra="<PromotionDays>2</PromotionDays>")), TEXT)

    def test_minimum_purchase(self):
        g, whole = (MILK, 3, 1, "2.80", ""), ("0000000000000", 0, 1, "", "")
        for p in (promo("פסטה ב2.80 מעל 75", group(g, minimum="75.00")),
                  promo("2.80 פסטה-מות75", group(g), group(whole, minimum="75.00")),
                  promo("פסטה", group(whole, minimum="75.00"), group(g))):
            self.assertEqual((kind(p), p["min_purchase"]), (("unit_price", 1, 280, None), 7500))
        self.assertEqual(kind(promo("2.80 פסטה-מות150", group(g), group(whole, minimum="75.00"))), TEXT)
        self.assertIsNone(promo("פסטה ב2.80", group(g, minimum="0.00"))["min_purchase"])

    def test_needs_a_product_not_sold_here(self):
        g = group((MILK, 3, 1, "2.80", ""))
        self.assertEqual(kind(promo("פסטה ב2.80", g, group((PEPPER, 0, 1, "", "")))), TEXT)

    def test_hours(self):
        g = group((MILK, 3, 1, "2.80", ""))
        def hours(start, end):
            return kind(promo("פסטה ב2.80", g, extra=(
                "<PromotionStartDateTime>2026-12-27T06:48:00</PromotionStartDateTime>"
                "<PromotionEndDateTime>2027-01-02T23:59:00</PromotionEndDateTime>"
                f"<PromotionStartHour>{start}</PromotionStartHour><PromotionEndHour>{end}</PromotionEndHour>"
                "<PromotionDays>1,2,3,4,5,6,7</PromotionDays>")))
        self.assertEqual(hours("06:48:00.000", "23:59:00.000"), ("unit_price", 1, 280, None))
        self.assertEqual(hours("16:00:00.000", "18:00:00.000"), TEXT)

    def test_lasts_until_the_end_of_its_last_day(self):
        def span(start, end, hours=""):
            p = promo("פסטה ב2.80", group((MILK, 3, 1, "2.80", "")), extra=(
                f"<PromotionStartDateTime>{start}</PromotionStartDateTime>"
                f"<PromotionEndDateTime>{end}</PromotionEndDateTime>{hours}"))
            return p["kind"], p["start"], p["end"]
        self.assertEqual(span("2026-12-31T00:00:00.000", "2027-01-01T00:00:00.000"),
                         ("unit_price", "2026-12-31T00:00:00", "2027-01-01T23:59:59"))
        self.assertEqual(span("2026-12-31T00:00:00.000", "2027-01-01T00:00:00.000",
                              "<PromotionStartHour>16:00:00</PromotionStartHour>"),
                         ("unit_price", "2026-12-31T16:00:00", "2027-01-01T23:59:59"))
        self.assertEqual(span("2026-12-31T06:00:00", "2027-01-01T14:00:00")[1:],
                         ("2026-12-31T06:00:00", "2027-01-01T14:00:00"))
        self.assertEqual(span("", "")[1:], ("", ""))

    def test_rate_of_one_out_of_the_bundle(self):
        self.assertEqual(parse.whole_rate("8.16", "2", "27"), "15.09")  # shelf price 15.90
        self.assertEqual(parse.whole_rate("22.73", "0.2", "17"), "5.56")  # 90 a kilo
        self.assertEqual(parse.whole_rate("15.87", "1", "15.9"), "15.87")
        two = group((MILK, 10, 2, "20", "16.32"))  # really 28.06% off
        self.assertEqual(kind(promo("2ב20 שוקולד", two, chain="victory")), ("bundle", 2, 2000, None))
        self.assertEqual(kind(promo("2ב20 שוקולד", two)), TEXT)

    def test_chains_where_the_deposit_is_in_every_price(self):
        two = group((MILK, 10, 2, "24", "9.47"))
        self.assertEqual(kind(promo("מוגז 2 ב24-כולל פיקדון", two, chain="hcohen")), ("bundle", 2, 2400, None))

    def test_one_kilo_is_only_how_the_price_is_written(self):
        g = group((HAM, 3, 1, "79", "21"))
        self.assertEqual(kind(promo("פסטרמה ב7.90ש ל100ג", g, chain="mahsanei")), ("unit_price", None, 7900, None))

    def test_a_sentence_that_restricts_nobody(self):
        def says(words):
            return kind(promo("2.80 פסטה", group((MILK, 3, 1, "2.80", "")),
                              extra=f"<AdditionalRestrictions>{words}</AdditionalRestrictions>"))
        self.assertEqual(says("הרשת רשאית להפסיק את המבצע בכל עת ללא הודעה מוקדמת"), ("unit_price", 1, 280, None))
        self.assertEqual(says("לחברי מועדון בלבד"), TEXT)

    def test_bottle_deposit_is_not_part_of_the_price(self):
        def beer(paid):
            return kind(promo("2ב17.40 פקדון בירה", group((MILK, 10, 2, paid, ""))))
        self.assertEqual(beer("18.00"), ("bundle", 2, 1740, None))
        self.assertEqual((beer("18.10"), beer("17.40")), (TEXT, TEXT))

        def prefixed(text, paid, rate):
            return kind(promo(text, group((MILK, 10, 1, paid, rate))))
        self.assertEqual(prefixed("ישח 9.60 פקדון יין", "9.90", "31"), ("unit_price", 1, 960, None))
        self.assertEqual(prefixed("סודה 1.5 פקדון", "9.90", "31"), TEXT)  # litres, not a price

        # Shelf price 13.90, and two for 23.00 of which 0.60 is the deposit.
        def breezer(rate):
            return kind(promo("בריזר 2 ב 23", group((MILK, 10, 2, "23.00", rate))))
        self.assertEqual(breezer("19.01"), ("bundle", 2, 2240, None))
        for no_deposit in ("17.27", "19", ""):
            self.assertEqual(breezer(no_deposit), ("bundle", 2, 2300, None))

    def test_rate_contradicting_numbers(self):
        # Shelf price 13.90: one for 9.90 is 29% off, and two for 9.90 would be 64%.
        def deal(qty, rate):
            return promo("מבצע", group((MILK, 3, qty, "9.90", rate)))["kind"]
        self.assertEqual((deal(1, "28.78"), deal(1, "64.39")), ("unit_price", "text"))
        self.assertEqual((deal(2, "64.39"), deal(2, "28.78")), ("bundle", "text"))

    def test_deposit_only_in_the_text(self):
        # Two chains write 19.40 for "2 ב20": the rest is the deposit of two bottles.
        def deal(text, price, chain="bareket"):
            return kind(promo(text, group((MILK, 10, 2, price, "")), chain=chain))[:3]
        self.assertEqual(deal("2 ב20", "19.40"), ("bundle", 2, 1940))
        self.assertEqual(deal("2 ב20", "16.40"), ("bundle", 2, 1640))  # six bottles in each
        self.assertEqual(deal("2 ב20", "17.00"), TEXT[:3])  # five: not a pack
        self.assertEqual(deal("2 ב20", "16.40", "a"), TEXT[:3])

    def test_price_of_a_token_weight_that_was_rounded(self):
        # 3.90 a kilo is 0.039 for 0.01 kg, and the file rounds it to 0.04.
        g = group((MILK, 3, "0.01", "0.04", "71.94")).replace("</DiscountedPrice>", "</DiscountedPrice><DiscountedPricePerMida>{}</DiscountedPricePerMida>")
        self.assertEqual(kind(promo("3.90 לקג", g.format("3.90"))), ("unit_price", None, 390, None))
        self.assertEqual(kind(promo("3.90 לקג", g.format("0.04"))), TEXT)

    def test_text_contradicting_numbers(self):
        self.assertEqual(kind(promo("2ב22.80 מים", group((MILK, 10, 2, "30.00", "")))), TEXT)
        self.assertEqual(kind(promo("74.60 יין", group((MILK, 3, 1, "74.90", "")))), TEXT)

    def test_club(self):
        g = group((MILK, 3, 1, "9.90", ""))
        self.assertIsNone(promo("א", g, club="0 - כלל הלקוחות")["club"])
        for raw, want in (("2 - מועדון אשראי", "מועדון אשראי"), ("1=עובדי רשת", "עובדי רשת"), ("(3=זהב)", "זהב"),
                          ("1=", "מועדון"), ("7", "מועדון"), ("(1=מוסדות|1=עובדים)", "מוסדות / עובדים"),
                          ("((2=אשראי))&amp;(3=תווים|3=עיגול)", "אשראי + תווים + עיגול"),
                          ("(&quot;עובדים=3&quot; | &quot;מועדון לקוחות=3&quot;)", "מועדון לקוחות"),
                          ("(&quot;עובדים=3&quot; | &quot;שכנים=3&quot;)", "עובדים / שכנים")):
            self.assertEqual(promo("א", g, club=raw)["club"], want)


class FakeSource:
    def __init__(self, price_files, promos=None):
        self.price_files, self.promos = price_files, promos

    def fetch(self, kind, store=None):
        if kind == "Stores":
            return "20270101000000", b"<r><Store><StoreID>1</StoreID></Store></r>"
        raw = self.price_files if kind == "PriceFull" else self.promos
        return None if raw is None else ("20270101030000", raw)


class NamesThatStay(unittest.TestCase):
    def test_names_wait_a_week_for_a_chain_that_is_silent(self):
        said = lambda *chains: {"1": {c: ("במבה", "80", "גרם") for c in chains}}
        day = datetime(2027, 1, 2)
        manifest = {}
        self.assertFalse(build.names_stay(manifest, said("a", "b"), day))
        self.assertTrue(build.names_stay(manifest, said("a"), day + timedelta(days=6)))
        self.assertFalse(build.names_stay(manifest, said("a", "b", "c"), day + timedelta(days=6)))
        self.assertTrue(build.names_stay(manifest, said("a", "b"), day + timedelta(days=12)))
        self.assertFalse(build.names_stay(manifest, said("a", "b"), day + timedelta(days=13)))
        self.assertFalse(build.names_stay(manifest, said("a", "b"), day + timedelta(days=14)))

    def test_a_kept_name_is_not_chosen_again(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "catalog.sqlite.gz"
            product = lambda name: {"7290000066318": {"key": "7290000066318", "name": name, "qty": "80", "unit": "גרם", "weighted": 0}}
            said = lambda name: {"7290000066318": {c: (name, "80", "גרם") for c in "abc"}}
            names = []
            for name, choose in (("במבה אסם", True), ("חטיף במבה", False), ("חטיף במבה", True)):
                build.save_catalog(path, product(name), [], {}, {"7290000066318": 3}, (), said(name), choose)
                db = build.open_db(path)
                names.append(db.execute("SELECT name FROM products").fetchone()[0])
                db.close()
        self.assertEqual(names, ["במבה אסם", "במבה אסם", "חטיף במבה"])


class Pipeline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        small = mock.patch.object(build, "MIN_ITEMS", 1)
        small.start()
        self.addCleanup(small.stop)

    def go(self, raw, **kw):
        return run.run("ramilevy", ["001"], self.out, source=FakeSource(raw), **kw)["ramilevy-001"]

    def rows(self):
        db = build.open_db(self.out / "stores/ramilevy-001.sqlite.gz")
        return {r[0]: r[1:] for r in db.execute("SELECT * FROM prices")}

    def test_vanished_product_stays_with_date(self):
        self.go(prices(*(item(c) for c in codes(5)), item(MILK)))
        self.go(prices(*(item(c) for c in codes(5))))
        self.assertEqual(self.rows()[MILK], (None, "2026-12-30", "2027-01-01"))
        self.go(prices(*(item(c) for c in codes(5)), item(MILK, "6.00")))
        self.assertEqual(self.rows()[MILK], (600, "2026-12-30", None))

    def test_products_are_counted_by_the_branches_that_sell_them(self):
        old = item(TUNA).replace("2026-12-30T10", "2026-11-30T10")
        self.assertNotEqual(old, item(TUNA))
        source = FakeSource(prices(item(MILK), item(PEPPER, ""), old))
        run.run("ramilevy", ["001", "002"], self.out, source=source)
        path = self.out / "catalog.sqlite.gz"
        build.save_catalog(path, {}, [], {}, build.survey(self.out)[0])
        sold = dict(build.open_db(path).execute("SELECT key, sold FROM products"))
        self.assertEqual((sold[MILK], sold[TUNA], sorted(sold.values())), (2, 0, [0, 0, 2]))

    def test_a_site_that_empties_at_midnight_is_not_tried_again_and_again(self):
        def tries(**entry):
            with mock.patch.object(run, "run", return_value={"osherad-001": {"note": "", **entry}}) as one:
                failed = run.update_all(["osherad"], None, self.out, set(), {}, sleep=lambda s: None)
            return one.call_count, failed
        now = datetime.now(ZoneInfo("Asia/Jerusalem")).replace(tzinfo=None)
        ago = lambda hours: (now - timedelta(hours=hours)).isoformat()
        self.assertEqual(tries(status="missing", file_time=ago(11)), (1, []))
        self.assertEqual(tries(status="missing", file_time=ago(30)), (4, ["osherad"]))
        self.assertEqual(tries(status="missing"), (4, ["osherad"]))
        self.assertEqual(tries(status="error", file_time=ago(11)), (4, ["osherad"]))
        self.assertEqual(tries(status="ok", file_time=ago(1)), (1, []))

    def test_a_pharmacy_listed_without_its_name_gets_it(self):
        raw = b"<r><Store><StoreID>322</StoreID><StoreName>x</StoreName></Store></r>"
        self.assertEqual([parse.parse_stores(raw, c)[0]["name"] for c in ("shufersal", "ramilevy")], ["BE x", "x"])

    def test_every_benefit_says_where_it_is_accepted(self):
        ids = [b["id"] for b in build.BENEFITS]
        self.assertEqual(len(ids), len(set(ids)))
        for b in build.BENEFITS:
            self.assertIn(b["kind"], ("club", "voucher"))
            self.assertRegex(b["link"], r"^(https://.+)?$")
            self.assertLessEqual(set(b["chains"]), set(sources.CHAINS))
            for c in b["chains"].values():
                self.assertIn(c["how"], ("bill", "load", "back"))
                self.assertTrue(c["source"].startswith("https://"))
                self.assertRegex(c["checked"], r"^20\d\d-\d\d-\d\d$")

    def test_clubs_of_the_promotions_are_in_the_catalog(self):
        self.assertEqual(build.members("tivtaam", "המועדון החדש"), ["tivtaam-club"])
        self.assertEqual(build.members("ramilevy", "מועדון שיווק   השקמה / מועדון חברתי"), ["ramilevy-club"])
        self.assertEqual(build.members("ramilevy", "מועדון שיווק   השקמה + מועדון לקוחות אשראי + עיגול אגורות"),
                         ["ramilevy-card"])
        self.assertEqual(build.members("carrefour", "לקוח זמני אשראי / מועדון קרפור אשראי / מועדון אפליקציה"),
                         ["carrefour-app", "carrefour-card"])
        for chain, club in (("kingstore", "לקוחות סיטונאים / לקוחות סיטונאים סניפים"), ("freshmarket", "עובדי פז"),
                            ("shufersal", "עמותת לשובע-אשראי + עמותת לשובע")):
            self.assertEqual(build.members(chain, club), [])
        path = self.out / "catalog.sqlite.gz"
        build.save_catalog(path, {}, [], {}, clubs={("tivtaam", "המועדון החדש"), ("freshmarket", "עובדי פז")})
        db = build.open_db(path)
        self.assertEqual(db.execute("SELECT * FROM club_promos").fetchall(), [("tivtaam", "המועדון החדש", "tivtaam-club")])
        self.assertIn(("victory", "victory-card", "כרטיס אשראי מקס ויקטורי", 1), db.execute("SELECT * FROM clubs").fetchall())
        self.assertLessEqual({c for c, in db.execute("SELECT chain FROM clubs")}, set(sources.CHAINS))
        self.assertEqual(db.execute("SELECT name FROM benefits ORDER BY place").fetchone(), ("חבר",))
        self.assertEqual(db.execute("SELECT link FROM benefits WHERE id = 'hot'").fetchone(), ("https://www.hot.co.il/",))
        self.assertIn(("hever", "ramilevy", "back"), db.execute("SELECT id, chain, how FROM benefit_chains").fetchall())

    def test_exactly_30_percent_passes_more_is_held(self):
        ten = [item(c) for c in codes(10)]
        self.go(prices(*ten))
        self.assertNotEqual(self.go(prices(*ten[:7]))["status"], "held")
        self.go(prices(*ten))
        before = self.rows()
        entry = self.go(prices(*ten[:6]))
        self.assertEqual((entry["status"], entry["items"]), ("held", 10))
        self.assertEqual(self.rows(), before)
        self.assertEqual(self.go(prices(*ten[:6]), approve={"ramilevy-001"})["items"], 6)

    def test_bad_or_missing_file_keeps_old_data_and_date(self):
        first = self.go(prices(item(MILK)))
        before = self.rows()
        for raw, status in ((b"", "error"), (b"<broken", "error"), (None, "missing")):
            entry = self.go(raw)
            self.assertEqual((entry["status"], entry["file_time"]), (status, first["file_time"]))
            self.assertEqual(self.rows(), before)

    def test_a_file_with_almost_nothing_is_no_price_list(self):
        build.MIN_ITEMS = 50
        entry = self.go(prices(*(item(c) for c in codes(49))))
        self.assertEqual((entry["status"], "file_time" in entry), ("missing", False))
        self.assertEqual(self.go(prices(*(item(c) for c in codes(50))))["items"], 50)

    def test_null_price_is_stored_as_null(self):
        self.go(prices(item(MILK, ""), item(TUNA)))
        self.assertIsNone(self.rows()[MILK][0])

    def test_same_input_gives_same_file(self):
        a = self.go(prices(item(MILK)))["sha256"]
        self.assertEqual(a, self.go(prices(item(MILK)))["sha256"])


if __name__ == "__main__":
    unittest.main()
