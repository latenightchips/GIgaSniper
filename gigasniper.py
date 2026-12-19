#!/usr/bin/env python3
"""Read-only, one-shot Gigacomputer X280 monitor."""
import argparse
import gzip
import io
from html.parser import HTMLParser
from xml.etree import ElementTree as ET
import json
import logging
import os
import re
import sys
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler
from urllib.robotparser import RobotFileParser

ORIGIN = "https://www.gigacomputer.cz"
SITEMAP = ORIGIN + "/export/sitemap/"
MAX_SITEMAP_BYTES = 50_000_000
MAX_CANDIDATES = 6
UA = "GigaSniper/3.0 (personal stock alert)"
MODEL = re.compile(r"\bThinkPad\s+X280\b", re.I)
PRICE = re.compile(r"(?<!\d)(\d{1,3}(?:[ .]\d{3})+|\d+)\s*,\s*-\s*s\s*DPH\b", re.I)
RAM = re.compile(r"(?:^|,)\s*(\d+)\s*GB\s*(?=,|$)", re.I)
CODE = re.compile(r"Kód\s*:\s*(\d+)", re.I)
IN_STOCK = re.compile(r"\bSkladem\s*(?:>\s*)?([1-9]\d*)\s*ks\b", re.I)
OUT_OF_STOCK = re.compile(r"není skladem|vyprodáno|nedostupné|skladem\s+0\s*ks|na objednávku", re.I)
EMPTY = re.compile(r"Nebyly nalezeny žádné produkty", re.I)
PAGE_LINK = re.compile(r"^/zbozi/(\d+)-[^/]+\.html$")
STATE_PATH = Path(__file__).with_name("state.json")
MAX_PRICE = 4000

class MonitorError(Exception):
    pass

class Denied(MonitorError):
    pass

class RetryLater(MonitorError):
    def __init__(self, message, seconds=3600):
        super().__init__(message)
        self.seconds = seconds

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None

OPENER = build_opener(NoRedirect())

def clean(text):
    return " ".join(text.split())

def webhook_valid(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == "discord.com" and bool(
        re.fullmatch(r"/api/webhooks/\d+/[A-Za-z0-9_-]+", p.path)
    ) and not p.query and not p.fragment

def retry_seconds(value):
    if not value:
        return 3600
    try:
        delay = int(value)
    except ValueError:
        try:
            delay = int((parsedate_to_datetime(value) - datetime.now(timezone.utc)).total_seconds()) + 1
        except (ValueError, TypeError, OverflowError):
            return 3600
    return max(3600, delay)

def handle_http(status, retry_after=None):
    if status in (401, 403):
        raise Denied(f"Shop returned HTTP {status}; monitoring halted. No bypass attempted.")
    if status == 429:
        raise RetryLater("Shop rate limited request", retry_seconds(retry_after))
    if status >= 400:
        raise MonitorError(f"Shop returned HTTP {status}")

def fetch_public(url, limit):
    try:
        with OPENER.open(Request(url, headers={"User-Agent": UA,
                "Accept": "text/plain, application/xml, text/xml, text/html, */*;q=0.1"}), timeout=15) as result:
            data = result.read(limit+1)
    except HTTPError as exc:
        handle_http(exc.code, exc.headers.get("Retry-After"))
        raise MonitorError(f"Unexpected HTTP {exc.code}") from None
    if len(data) > limit:
        raise MonitorError("Response exceeds size limit")
    return data

def is_canonical(url):
    p = urlsplit(url)
    return p.scheme == "https" and p.netloc == "www.gigacomputer.cz" and not p.query and not p.fragment

def verify_robots(interval):
    robots = RobotFileParser()
    raw = fetch_public(ORIGIN + "/robots.txt", 500_000).decode("utf-8-sig")
    robots.parse(raw.splitlines())
    declared = [line.partition(":")[2].strip() for line in raw.splitlines()
                if line.lower().startswith("sitemap:")]
    if SITEMAP not in declared or not robots.can_fetch(UA, SITEMAP):
        raise Denied("Advertised sitemap not permitted; monitoring halted")
    rate = robots.request_rate(UA)
    delay = max(3, robots.crawl_delay(UA) or 0,
                rate.seconds / rate.requests if rate and rate.requests else 0)
    if delay > min(interval, 15):
        raise Denied("Crawler policy requires longer intervals; schedule needs redesign")
    return robots, delay

def sitemap_products(data):
    if data.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(data)) as f:
            data = f.read(MAX_SITEMAP_BYTES + 1)
    if len(data) > MAX_SITEMAP_BYTES or b"<!DOCTYPE" in data.upper() or b"<!ENTITY" in data.upper():
        raise MonitorError("Unsafe or excessive sitemap")
    try:
        root = ET.fromstring(data)
    except ET.ParseError:
        raise MonitorError("Invalid sitemap XML") from None
    if root.tag.rsplit("}",1)[-1] != "urlset":
        raise MonitorError("Unexpected sitemap type; full coverage unavailable")
    products = set()
    for item in root:
        if item.tag.rsplit("}",1)[-1] != "url":
            continue
        loc = next((el for el in item if el.tag.rsplit("}",1)[-1] == "loc"), None)
        if loc is not None and loc.text:
            url = loc.text.strip()
            if is_canonical(url) and PAGE_LINK.fullmatch(urlsplit(url).path):
                products.add(url)
    if not products:
        raise MonitorError("No canonical product URLs in sitemap; refusing false empty")
    return sorted(products)

class DetailHTML(HTMLParser):
    def __init__(self):
        super().__init__()
        self.skip = []
        self.in_h1 = False
        self.headings = []
        self.after = []
        self.ids = set()
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "noscript", "template"):
            self.skip.append(tag)
            return
        if self.skip:
            return
        a = dict(attrs)
        if tag == "meta" and a.get("itemprop") == "productID" and a.get("content"):
            self.ids.add(a["content"])
        if tag == "h1":
            self.in_h1 = True
            self.headings.append([])
    def handle_endtag(self, tag):
        if self.skip:
            if tag == self.skip[-1]:
                self.skip.pop()
            return
        if tag == "h1":
            self.in_h1 = False
    def handle_data(self, data):
        if self.skip:
            return
        if self.in_h1:
            self.headings[-1].append(data)
        elif self.headings:
            self.after.append(data)

DETAIL_PRICE = re.compile(r"(?<![\d.,])(\d{1,3}(?:[ .]\d{3})+|\d+)\s*,\s*-\s*(?:Cena\s+)?s\s*DPH\b",re.I)
WAREHOUSE_STOCK = re.compile(r"Centrální\s+sklad\s*(\d+)\s*skladem\s*(?:>\s*)?[1-9]\d*\s*ks\b",re.I)
WAREHOUSE_OUT = re.compile(r"Centrální\s+sklad\s*(\d+)\s*(?:nedostupné|není skladem|skladem\s*0\s*ks|vyprodáno)",re.I)

def parse_detail(html, url, diagnostic=False):
    link = PAGE_LINK.fullmatch(urlsplit(url).path)
    if not is_canonical(url) or not link:
        raise MonitorError("Not a canonical product URL")
    code = link.group(1)
    parser = DetailHTML()
    parser.feed(html)
    if len(parser.headings) != 1 or parser.ids != {code}:
        raise MonitorError(f"Product identity not verified for SKU {code}")
    name = clean(" ".join(parser.headings[0]))
    text = clean(" ".join(parser.after))
    identity = CODE.search(text)
    if not identity or identity.group(1) != code:
        raise MonitorError(f"Visible product identity not verified for SKU {code}")
    main = text[:identity.start()]
    prices = list(DETAIL_PRICE.finditer(main))
    if len(prices) != 1:
        raise MonitorError(f"VAT price ambiguous for SKU {code}")
    px = int(prices[0].group(1).replace(" ", "").replace(".", ""))
    ram = set(RAM.findall(main[:prices[0].start()]))
    if len(ram) != 1 or px <= 0:
        raise MonitorError(f"Product RAM or price ambiguous for SKU {code}")
    # Stock status comes from this SKU's availability block, not other variants.
    availability = main[prices[0].end():]
    # The page repeats warehouse names in contact tooltips. Compare unique IDs
    # to the authoritative label immediately followed by a stock status.
    in_ids = set(WAREHOUSE_STOCK.findall(availability))
    out_ids = set(WAREHOUSE_OUT.findall(availability))
    warehouse_ids = set(re.findall(r"Centrální\s+sklad\s*(\d+)", availability, re.I))
    if not warehouse_ids or in_ids & out_ids or in_ids | out_ids != warehouse_ids:
        if diagnostic:
            logging.info("Warehouse diagnostic: labels=%s in=%s out=%s",sorted(warehouse_ids),sorted(in_ids),sorted(out_ids))
        raise MonitorError(f"Warehouse status ambiguous for SKU {code}")
    return {"code":code, "name":name, "ram":int(next(iter(ram))), "price":px,
            "stock":bool(in_ids), "url":url}

def parse_rows(cards, empty=False, pagination=False, count=None):
    if pagination:
        raise MonitorError("Pagination detected; refusing incomplete coverage")
    if empty:
        if cards or (count is not None and count != 0):
            raise MonitorError("Conflicting search results")
        return {}
    if not cards:
        raise MonitorError("Search not loaded or unrecognized; no state change")
    if count is not None and count != len(cards):
        raise MonitorError("Search result count differs from visible cards")
    found = {}
    seen = set()
    for c in cards:
        name = clean(c["name"])
        if not name:
            raise MonitorError("Unnamed product card")
        if not MODEL.search(name):
            continue
        txt = clean(c["text"])
        specs = clean(c["specs"])
        codes = set(CODE.findall(txt))
        prices = {int(s.replace(" ", "").replace(".", "")) for s in PRICE.findall(txt)}
        ram = set(RAM.findall(specs))
        stock = bool(IN_STOCK.search(txt))
        unavailable = bool(OUT_OF_STOCK.search(txt))
        p = urlsplit(c["url"])
        link = PAGE_LINK.fullmatch(p.path)
        if (len(codes) != 1 or len(prices) != 1 or len(ram) != 1 or
                stock == unavailable or not link or p.scheme != "https" or
                p.netloc not in ("www.gigacomputer.cz", "gigacomputer.cz") or
                link.group(1) not in codes):
            raise MonitorError("Ambiguous X280 card; inspect live listing")
        code = next(iter(codes))
        if code in seen:
            raise MonitorError(f"Duplicate X280 SKU {code}")
        seen.add(code)
        price = next(iter(prices))
        memory = int(next(iter(ram)))
        logging.info("SKU %s | %s GB | %s CZK | in stock: %s", code, memory, price, stock)
        if memory == 16 and stock and 0 < price <= MAX_PRICE:
            found[code] = {"name": name, "price": price, "url": f"{p.scheme}://{p.netloc}{p.path}"}
    return found

def live_scan(interval, validate_sample=False):
    robots, pause = verify_robots(interval)
    time.sleep(pause)
    products = sitemap_products(fetch_public(SITEMAP, MAX_SITEMAP_BYTES))
    candidates = [url for url in products if re.search(r"(?<![a-z0-9])x280(?![a-z0-9])",urlsplit(url).path,re.I)]
    logging.info("Sitemap: %d canonical products; %d X280 candidate URLs",len(products),len(candidates))
    if len(candidates) > MAX_CANDIDATES:
        raise MonitorError("Too many X280 candidates for bounded scan")
    found = {}
    seen = set()
    for url in candidates:
        if not robots.can_fetch(UA,url):
            raise Denied("X280 product URL not permitted; monitoring halted")
        time.sleep(pause)
        row = parse_detail(fetch_public(url,5_000_000).decode("utf-8"),url)
        if not MODEL.search(row["name"]) or row["code"] in seen:
            raise MonitorError("Sitemap candidate identity ambiguous")
        seen.add(row["code"])
        logging.info("SKU %s | %s GB | %s CZK | in stock: %s",row["code"],row["ram"],row["price"],row["stock"])
        if row["ram"] == 16 and row["stock"] and row["price"] <= MAX_PRICE:
            found[row["code"]] = {"name":row["name"],"price":row["price"],"url":row["url"]}
    if validate_sample and not candidates:
        sample = next((url for url in products if "lenovo-thinkpad-" in url.lower() and robots.can_fetch(UA,url)),None)
        if not sample:
            raise MonitorError("No permitted representative ThinkPad sample")
        time.sleep(pause)
        row = parse_detail(fetch_public(sample,5_000_000).decode("utf-8"),sample,diagnostic=True)
        logging.info("Representative sample: %s | SKU %s | %s GB | %s CZK | in stock: %s",row["name"],row["code"],row["ram"],row["price"],row["stock"])
    return found

def save_state(state, path=STATE_PATH):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, sort_keys=True, indent=2) + "\n")
    tmp.replace(path)

def load_state(path=STATE_PATH):
    state = json.loads(path.read_text())
    if (set(state) != {"sent", "not_before", "blocked"} or not isinstance(state["sent"], dict)
        or any(not re.fullmatch(r"\d+", k) or type(v) is not int or v <= 0
               for k, v in state["sent"].items())
        or type(state["not_before"]) is not int or state["not_before"] < 0
        or type(state["blocked"]) is not bool):
        raise MonitorError("Invalid state; refusing to overwrite")
    return state

def send(hook, message):
    data = json.dumps({"content": message, "allowed_mentions": {"parse": []}}).encode()
    try:
        with OPENER.open(Request(hook, data=data, headers={"Content-Type": "application/json",
                                                          "User-Agent": UA}), timeout=15) as result:
            if result.status not in (200, 204):
                raise MonitorError(f"Discord HTTP {result.status}")
    except HTTPError as exc:
        raise MonitorError(f"Discord HTTP {exc.code}") from None
    except (URLError, TimeoutError, OSError):
        raise MonitorError("Discord connection failed") from None

def alert_pass(found, hook, state, path=STATE_PATH):
    # Only called after a complete successful scan. Save each notification as it succeeds.
    state["sent"] = {k: v for k, v in state["sent"].items() if k in found}
    save_state(state, path)
    for code, row in found.items():
        price = row["price"]
        previous = state["sent"].get(code)
        if previous is None or price < previous:
            send(hook, f"🔔 **GigaSniper: {row['name']} — 16 GB**\n**{price:,} Kč** | Skladem | SKU {code}\n{row['url']}")
            logging.info("Discord alert sent for SKU %s", code)
        state["sent"][code] = price
        save_state(state, path)

def run(mode, interval, hook, path=STATE_PATH):
    if mode not in ("check", "validate") and not webhook_valid(hook):
        raise MonitorError("Set the Discord webhook secret; never paste it into code")
    if mode == "test-alert":
        send(hook, "✅ GigaSniper test notification — Discord is connected.")
        return
    if mode in ("check", "validate"):
        found = live_scan(interval, validate_sample=True) if mode == "validate" else live_scan(interval)
        logging.info("Dry run: %d matching offers. No alerts or state writes.", len(found))
        return
    state = load_state(path)
    if state["blocked"]:
        raise MonitorError("Monitoring halted after access denial. Review before manually resetting state.")
    if time.time() < state["not_before"]:
        logging.info("Skipping scan until rate-limit backoff expires")
        return
    try:
        found = live_scan(interval)
    except Denied:
        state["blocked"] = True
        save_state(state, path)
        raise
    except RetryLater as exc:
        state["not_before"] = int(time.time()) + exc.seconds
        save_state(state, path)
        raise
    state["not_before"] = 0
    alert_pass(found, hook, state, path)
    logging.info("Scan complete: %d matching offers", len(found))

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["check", "validate", "test-alert", "monitor"], default="check")
    parser.add_argument("--interval", type=int, default=1200)
    args = parser.parse_args()
    if args.interval < 300:
        parser.error("interval must be at least five minutes")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # Keep the webhook out of logs and child-process environments.
    hook = os.environ.pop("DISCORD_WEBHOOK", "")
    try:
        run(args.mode, args.interval, hook)
    except (MonitorError, URLError, TimeoutError, OSError, ValueError, KeyError) as exc:
        logging.error("%s", exc)
        return 1
    except Exception as exc:
        # Never dump raw request/debug information into public workflow logs.
        logging.error("Unexpected failure: %s", type(exc).__name__)
        return 1
    return 0

if __name__ == "__main__":
    sys.exit(main())
