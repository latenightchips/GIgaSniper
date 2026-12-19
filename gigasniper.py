#!/usr/bin/env python3
"""Read-only, one-shot Gigacomputer X280 monitor."""
import argparse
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

URL = "https://www.gigacomputer.cz/hledani/?q=ThinkPad%20X280"
UA = "GigaSniper/2.0 (personal stock alert)"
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

def verify_robots(interval):
    robots = RobotFileParser()
    p = urlsplit(URL)
    try:
        with OPENER.open(Request(f"{p.scheme}://{p.netloc}/robots.txt",
                                 headers={"User-Agent": UA}), timeout=15) as result:
            data = result.read(500001)
        if len(data) > 500000:
            raise MonitorError("robots.txt unexpectedly large")
        robots.parse(data.decode("utf-8", errors="replace").splitlines())
    except HTTPError as exc:
        if exc.code in (404, 410):
            return
        handle_http(exc.code, exc.headers.get("Retry-After"))
        raise MonitorError(f"robots.txt HTTP {exc.code}")
    if not robots.can_fetch(UA, URL):
        raise Denied("robots.txt disallows search URL; monitoring halted")
    rate = robots.request_rate(UA)
    delay = max(60, robots.crawl_delay(UA) or 0,
                rate.seconds / rate.requests if rate and rate.requests else 0)
    if delay > interval:
        raise Denied(f"robots.txt interval {delay}s exceeds configured schedule {interval}s")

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

def live_scan(interval):
    verify_robots(interval)
    from playwright.sync_api import sync_playwright, TimeoutError as BrowserTimeout
    # The visible site search is rendered client-side; wait for its result container.
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel="chrome", headless=True)
        try:
            page = browser.new_page(user_agent=UA)
            response = page.goto(URL, wait_until="domcontentloaded", timeout=25000)
            if response is None:
                raise MonitorError("No navigation response")
            handle_http(response.status, response.headers.get("retry-after"))
            if page.url != URL:
                raise MonitorError("Search redirected; inspect site")
            try:
                page.wait_for_function(
                    """() => {
                      const r = document.querySelector('#lb-results');
                      return !!r && (r.querySelector('.product h3') ||
                        [...r.querySelectorAll('h2')].some(h => /Nebyly nalezeny žádné produkty/i.test(h.innerText)));
                    }""", timeout=20000)
            except BrowserTimeout:
                raise MonitorError("Search did not render recognizable results") from None
            results = page.locator("#lb-results")
            cards = results.locator(".product").evaluate_all(
                """els => els.map(el => {
                  const h = el.querySelector('h3');
                  const p = el.querySelector('p');
                  return {name: h?.innerText || '', url: h?.querySelector('a')?.href || '',
                    specs: p?.innerText || '', text: el.innerText};
                })""")
            empty = any(EMPTY.search(x) for x in results.locator("h2").all_inner_texts())
            title_count = re.search(r"\((\d+)\)\s*$", page.title())
            count = int(title_count.group(1)) if title_count else None
            # Detect explicit pagination or load-more. If the total count is exposed,
            # it must also equal the visible card count.
            pagination = bool(results.locator("a[rel~=next], .pagination, .lbx-pagination").count())
            pagination |= bool(re.search(r"načíst další|zobrazit další|\d+\s+dalších\s*\.{3}",
                                         results.inner_text(), re.I))
            logging.info("Rendered %d product cards; explicit empty: %s", len(cards), empty)
            return parse_rows(cards, empty, pagination, count)
        finally:
            browser.close()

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
    if mode != "check" and not webhook_valid(hook):
        raise MonitorError("Set the Discord webhook secret; never paste it into code")
    if mode == "test-alert":
        send(hook, "✅ GigaSniper test notification — Discord is connected.")
        return
    if mode == "check":
        found = live_scan(interval)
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
    parser.add_argument("--mode", choices=["check", "test-alert", "monitor"], default="check")
    parser.add_argument("--interval", type=int, default=1200)
    args = parser.parse_args()
    if args.interval < 300:
        parser.error("interval must be at least five minutes")
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    # Keep the webhook out of browser child-process environments and logs.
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
