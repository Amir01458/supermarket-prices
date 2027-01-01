"""Download files. One class per publishing system, not per chain."""
import csv
import html
import http.cookiejar
import io
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

KINDS = ("PriceFull", "PromoFull", "Stores")
NAME = re.compile(r"(PriceFull|PromoFull|Stores)(?:Full)?(\d{13})-(\d+)(?:-(\d+))?-(\d{8})-?(\d*)")


def describe(filename):
    """(kind, store, sortable time) from a published file name, or None."""
    m = NAME.search(filename)
    if not m:
        return None
    store = None if m[1] == "Stores" else (m[4] or m[3]).zfill(3)
    return m[1], store, m[5] + m[6].ljust(6, "0")


class Http:
    def __init__(self):
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def get(self, url, form=None, tries=3):
        data = urllib.parse.urlencode(form).encode() if form is not None else None
        for attempt in range(tries):
            try:
                with self.opener.open(url, data, timeout=40) as r:
                    return r.read()
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                code = getattr(e, "code", 500)
                if attempt == tries - 1 or code < 500:
                    raise
                time.sleep(2 ** attempt)


class Shufersal:
    URL = "https://prices.shufersal.co.il/FileObject/UpdateCategory"
    CATEGORY = {"PriceFull": 2, "PromoFull": 4, "Stores": 5}

    def __init__(self):
        self.http = Http()

    def fetch(self, kind, store=None):
        """(time, bytes) of the newest file, or None when there is none."""
        # The links are signed and expire, so each one is listed just before use.
        query = f"?catID={self.CATEGORY[kind]}&storeId={int(store or 0)}"
        page = self.http.get(self.URL + query).decode("utf-8", "replace")
        found = []
        for link in re.findall(r'href="(https://[^"]+\.gz[^"]*)"', page):
            link = html.unescape(link)
            info = describe(link.split("?")[0])
            if info and info[:2] == (kind, store):
                found.append((info[2], link))
        if not found:
            return None
        when, link = max(found)
        return when, self.http.get(link)


class Listed:
    """A site with a list of all its files. The list is read once."""

    def __init__(self):
        self.http = Http()
        self.files = None

    def listing(self):
        """(file name, link) of each file."""
        raise NotImplementedError

    def download(self, link):
        return self.http.get(link)

    def fetch(self, kind, store=None):
        """(time, bytes) of the newest file, or None when there is none."""
        if self.files is None:
            newest = {}
            for name, link in self.listing():
                info = describe(name)
                if info and info[2] > newest.get(info[:2], ("",))[0]:
                    newest[info[:2]] = (info[2], link)
            self.files = newest
        hit = self.files.get((kind, store))
        return hit and (hit[0], self.download(hit[1]))


class Cerberus(Listed):
    """url.publishedprices.co.il, shared by several chains with public logins."""
    URL = "https://url.publishedprices.co.il"

    def __init__(self, username):
        super().__init__()
        self.username = username

    def _token(self, page):
        m = re.search(rb'name="csrftoken" content="([^"]+)"', page)
        if not m:
            raise RuntimeError("login page changed: no csrf token")
        return m[1].decode()

    def listing(self):
        token = self._token(self.http.get(self.URL + "/login"))
        page = self.http.get(self.URL + "/login/user", {
            "csrftoken": token, "username": self.username, "password": "", "r": ""})
        files = json.loads(self.http.get(self.URL + "/file/json/dir", {
            "csrftoken": self._token(page), "sEcho": 1, "iColumns": 5,
            "iDisplayStart": 0, "iDisplayLength": 100000, "cd": "/", "sSearch": ""}))
        return [(row["fname"], f"{self.URL}/file/d/{urllib.parse.quote(row['fname'])}") for row in files["aaData"]]


class Bina(Listed):
    """<name>.binaprojects.com, one site for each chain."""

    def __init__(self, name):
        super().__init__()
        self.url = f"https://{name}.binaprojects.com"

    def listing(self):
        # Each answer stops at a thousand files, which is days of one kind but hours of all kinds.
        for kind in (1, 4, 5):  # branches, prices, promotions
            query = urllib.parse.urlencode({"wReshet": "הכל", "WFileType": kind, "WDate": "", "WStore": ""})
            for row in json.loads(self.http.get(f"{self.url}/MainIO_Hok.aspx?{query}")):
                yield row["FileNm"], row["FileNm"]

    def download(self, name):
        where = json.loads(self.http.get(f"{self.url}/Download.aspx?FileNm={urllib.parse.quote(name)}"))
        return self.http.get(where[0]["SPath"])


class Copied(Listed):
    """Chains whose sites answer only in Israel: a copy of their files, in an open dataset.

    github.com/OpenIsraeliSupermarkets downloads them in Israel and publishes every night.
    All the files of one kind are one table. In each file a cell equal to the one above it
    is left empty, and '' or NO_BODY is a value that the chain itself did not give.
    """
    URL = "https://www.kaggle.com/api/v1/datasets/download/erlichsefi/israeli-supermarkets-2024/"
    TABLES = {"store_file": "store", "price_full_file": "item", "promo_full_file": "promotion"}
    FIRST_ROW = re.compile(rb'^[^,"\r\n]+,([^,"\r\n]+\.xml),', re.M)  # only this row names the folder and file

    def __init__(self, folder, name):
        super().__init__()
        self.folder, self.name = folder, name

    def listing(self):
        for table, tag in self.TABLES.items():
            path = f"{self.folder}/{table}_{self.name}.csv"
            data = self.http.get(self.URL + urllib.parse.quote(path, safe=""))
            header = data[:data.index(b"\n")].decode("utf-8-sig").strip().split(",")
            rows = list(self.FIRST_ROW.finditer(data))
            for row, after in zip(rows, rows[1:] + [None]):
                yield row[1].decode(), (data, row.start(), after.start() if after else len(data), header, tag)

    def download(self, link):
        """The file as it was before it became a table."""
        data, start, end, header, tag = link
        root, above = ET.Element("root"), [""] * len(header)
        for row in csv.reader(io.StringIO(data[start:end].decode(), newline="")):
            above = [cell or old for cell, old in zip(row, above, strict=True)]
            fields = dict(zip(header, above))
            if fields.get("groups", "").startswith("{"):
                fields["groups"] = json.loads(fields["groups"])
            root.append(element(tag, fields))
        return root


class HaziHinam(Copied):
    """Four branches list their fruit and vegetables as a shop of its own, at the same address."""
    GREENS = {"201": "219", "204": "217", "205": "207", "206": "210"}

    def fetch(self, kind, store=None):
        got = super().fetch(kind, store)
        if store is None and got:
            for el in [el for el in got[1] if el.findtext("storeid") in self.GREENS.values()]:
                got[1].remove(el)
        if store not in self.GREENS:
            return got
        greens = super().fetch(kind, self.GREENS[store])
        if not got or not greens:
            return None  # half a shop would look like one that stopped selling the rest
        here = {el.findtext("promotionid") for el in got[1]} - {None}
        both = [el for el in greens[1] if el.findtext("promotionid") not in here]
        greens[1][:] = both + list(got[1])
        return min(got[0], greens[0]), greens[1]


def element(tag, value) -> ET.Element:
    el = ET.Element(tag)
    if isinstance(value, dict):
        for name, inner in value.items():
            el.extend(element(name, one) for one in (inner if isinstance(inner, list) else [inner]))
    elif value not in ("''", "NO_BODY"):
        el.text = value
    return el


csv.field_size_limit(10 ** 9)  # a promotion with all its products is one cell

CHAINS = {
    "shufersal": ("שופרסל", Shufersal),
    "ramilevy": ("רמי לוי", lambda: Cerberus("RamiLevi")),
    "osherad": ("אושר עד", lambda: Cerberus("osherad")),
    "yohananof": ("יוחננוף", lambda: Cerberus("yohananof")),
    "tivtaam": ("טיב טעם", lambda: Cerberus("TivTaam")),
    "freshmarket": ("פרש מרקט", lambda: Cerberus("freshmarket")),
    "keshet": ("קשת טעמים", lambda: Cerberus("Keshet")),
    "doralon": ("AM:PM ודור אלון", lambda: Cerberus("doralon")),
    "politzer": ("פוליצר", lambda: Cerberus("politzer")),
    "dabach": ("סאלח דבאח", lambda: Cerberus("SalachD")),
    "kingstore": ("קינג סטור", lambda: Bina("kingstore")),
    "maayan": ("מעיין 2000", lambda: Bina("maayan2000")),
    "zolvebegadol": ("זול ובגדול", lambda: Bina("zolvebegadol")),
    "supersapir": ("סופר ספיר ונטו חיסכון", lambda: Bina("supersapir")),
    "shukhair": ("שוק העיר", lambda: Bina("shuk-hayir")),
    "shefa": ("שפע ברכת השם", lambda: Bina("shefabirkathashem")),
    "bareket": ("סופר ברקת", lambda: Bina("superbareket")),
    "citymarket": ("סיטי מרקט", lambda: Bina("citymarketkiryatgat")),
    "ktmarket": ("קיי טי מרקט", lambda: Bina("ktshivuk")),
    "carrefour": ("קרפור", lambda: Copied("yaynotbitanandcarrefour", "yayno_bitan_and_carrefour")),
    "victory": ("ויקטורי", lambda: Copied("victorynewsource", "victory_new_source")),
    "mahsanei": ("מחסני השוק", lambda: Copied("mahsaniashuknewsource", "mahsani_ashuk_new_source")),
    "hazihinam": ("חצי חינם", lambda: HaziHinam("hazihinam", "hazi_hinam")),
    "netivhased": ("נתיב החסד", lambda: Copied("netivhased", "netiv_hased")),
    "hcohen": ("ח. כהן", lambda: Copied("hetcohennewsource", "het_cohen_new_source")),
}
COPIED = ("carrefour", "victory", "mahsanei", "hazihinam", "netivhased", "hcohen")
