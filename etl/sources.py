"""Download files. One class per publishing system, not per chain."""
import html
import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

KINDS = ("PriceFull", "PromoFull", "Stores")
NAME = re.compile(r"(PriceFull|PromoFull|Stores)(\d{13})-(\d+)(?:-(\d+))?-(\d{8})-?(\d*)")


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


class Cerberus:
    """url.publishedprices.co.il, shared by several chains with public logins."""
    URL = "https://url.publishedprices.co.il"

    def __init__(self, username):
        self.http = Http()
        self.username = username
        self.files = None

    def _token(self, page):
        m = re.search(rb'name="csrftoken" content="([^"]+)"', page)
        if not m:
            raise RuntimeError("login page changed: no csrf token")
        return m[1].decode()

    def _list(self):
        token = self._token(self.http.get(self.URL + "/login"))
        page = self.http.get(self.URL + "/login/user", {
            "csrftoken": token, "username": self.username, "password": "", "r": ""})
        listing = json.loads(self.http.get(self.URL + "/file/json/dir", {
            "csrftoken": self._token(page), "sEcho": 1, "iColumns": 5,
            "iDisplayStart": 0, "iDisplayLength": 100000, "cd": "/", "sSearch": ""}))
        newest = {}
        for row in listing["aaData"]:
            info = describe(row["fname"])
            if info and info[2] > newest.get(info[:2], ("",))[0]:
                newest[info[:2]] = (info[2], row["fname"])
        self.files = newest

    def fetch(self, kind, store=None):
        if self.files is None:
            self._list()
        hit = self.files.get((kind, store))
        if hit is None:
            return None
        when, name = hit
        return when, self.http.get(f"{self.URL}/file/d/{urllib.parse.quote(name)}")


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
}
