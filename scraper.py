#!/usr/bin/env python3
# -*- coding: utf-8 -*-

"""
Scrape Paklap laptops into a CSV.

Features:
- Starts from /laptops (configurable)
- Auto-pagination
- Extracts product title, price, availability, brand, SKU/model (when present),
  brief specs, and product URL
- Retries with exponential backoff
- Respects robots.txt (exits if disallowed)
- Polite delay between requests
"""

import csv
import re
import sys
import time
import argparse
import concurrent.futures
from urllib.parse import urljoin, urlparse
from html import unescape

import requests
from bs4 import BeautifulSoup

global BASE_URL
global DEFAULT_START_PATH
BASE_URL = "https://www.paklap.pk"
DEFAULT_START_PATH = "laptops-prices.html"

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 "
        "(compatible; PriceScraper/1.0; +https://example.com/bot)"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}

SESSION = requests.Session()
SESSION.headers.update(HEADERS)
SESSION_TIMEOUT = 20


def fetch(url, max_retries=3, backoff=1.5):
    """GET with retries/backoff."""
    last_exc = None
    for attempt in range(1, max_retries + 1):
        try:
            resp = SESSION.get(url, timeout=SESSION_TIMEOUT)
            if resp.status_code in (200, 404):
                return resp
            # 429/5xx -> retry
            if resp.status_code in (429, 500, 502, 503, 504):
                time.sleep(backoff ** attempt)
                continue
            resp.raise_for_status()
            return resp
        except requests.RequestException as e:
            last_exc = e
            time.sleep(backoff ** attempt)
    if last_exc:
        raise last_exc
    return None


def check_robots_allows(start_path):
    """Very simple robots.txt allow check for start and product paths."""
    robots_url = urljoin(BASE_URL, "/robots.txt")
    try:
        r = fetch(robots_url, max_retries=2)
    except Exception:
        # If robots can't be fetched, be conservative: continue but warn.
        print("[WARN] Could not fetch robots.txt; proceeding cautiously.", file=sys.stderr)
        return True

    if not r or r.status_code != 200:
        print("[WARN] No robots.txt; proceeding cautiously.", file=sys.stderr)
        return True

    disallows = []
    ua = None
    for line in r.text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("user-agent:"):
            ua = line.split(":", 1)[1].strip()
        elif line.lower().startswith("disallow:") and ua in ("*", HEADERS["User-Agent"]):
            path = line.split(":", 1)[1].strip()
            if path:
                disallows.append(path)

    def path_disallowed(path):
        # Very naive prefix match
        for rule in disallows:
            if path.startswith(rule):
                return True
        return False

    if path_disallowed(start_path):
        print(f"[ERROR] robots.txt disallows crawling {start_path}", file=sys.stderr)
        return False
    # We’ll also likely hit product pages under /, do a basic check:
    if path_disallowed("/"):
        print("[ERROR] robots.txt disallows site-wide crawling.", file=sys.stderr)
        return False
    return True


PRICE_RX = re.compile(r"([\d{1,3}(?:,\d{3})*]+)")
DIGITS_RX = re.compile(r"[\d,]+")


def clean_text(s):
    if not s:
        return ""
    return " ".join(unescape(s).split())


def extract_price(text):
    """
    Extract a numeric price from a text blob.
    Returns int (PKR) or None.
    """
    if not text:
        return None
    m = DIGITS_RX.search(text.replace("\xa0", " "))
    if not m:
        return None
    val = m.group(0).replace(",", "")
    try:
        return int(val)
    except ValueError:
        return None


def get_soup(html):
    return BeautifulSoup(html, "lxml")


def find_all_product_cards(soup):
    """
    Return a list of (product_url, title) from a category/listing page.
    Multiple selector fallbacks + safe href handling.
    """
    items = []

    def maybe_add(a):
        href = (a.get("href") or "").strip()
        if not href:
            return
        lower = href.lower()
        # Only evaluate these if we actually have a string href
        if ("/laptop" in lower or "/product" in lower or "/pk/" in lower or lower.endswith(".html")):
            title = clean_text(a.get("title") or a.get_text())
            items.append((href, title))

    # 1) Links inside product-grid/list
    for a in soup.select("a.product-item-link, a.product-title, h2.product-name a, h3.product-name a, a.product-item-photo + a"):
        maybe_add(a)

    # 2) Cards with schema.org Product
    for card in soup.select('[itemtype*="Product"]'):
        a = card.select_one("a[href]")
        if a:
            maybe_add(a)

    # Deduplicate by URL and make absolute
    seen = set()
    deduped = []
    for href, title in items:
        if not href:
            continue
        full = urljoin(BASE_URL, href)
        if full not in seen:
            seen.add(full)
            deduped.append((full, title))

    return deduped


def find_next_page(soup, current_url):
    """
    Try to find the next page URL on a listing.
    """
    # rel="next"
    a = soup.select_one('a[rel="next"]')
    if a and a.get("href"):
        return urljoin(current_url, a.get("href"))

    # Common pagination link with "next" text or class
    for sel in [
        "li.next a",
        "a.next",
        ".pagination a.next",
        ".pages-item-next a",
        ".page-next a",
    ]:
        a = soup.select_one(sel)
        if a and a.get("href"):
            return urljoin(current_url, a.get("href"))

    # Numeric pager: find current active, then next sibling link
    active = soup.select_one(".pages-item-current, .page-item.active")
    if active:
        nxt = active.find_next("a", href=True)
        if nxt:
            return urljoin(current_url, nxt.get("href"))

    # Heuristic: if there's a "page=" param, try incrementing
    parsed = urlparse(current_url)
    if "page=" in (parsed.query or ""):
        from urllib.parse import parse_qs, urlencode

        qs = parse_qs(parsed.query)
        try:
            p = int(qs.get("page", ["1"])[0])
            qs["page"] = [str(p + 1)]
            next_query = urlencode(qs, doseq=True)
            next_url = parsed._replace(query=next_query).geturl()
            return next_url
        except Exception:
            pass

    return None


def parse_product_detail(url, html):
    """
    Extract fields from a product page. Use multiple selector fallbacks.
    """
    soup = get_soup(html)

    # Title
    title = ""
    for sel in [
        "h1.page-title span",
        "h1.product-title",
        "h1[itemprop='name']",
        "h1",
        "div.product-name h1",
    ]:
        node = soup.select_one(sel)
        if node and clean_text(node.get_text()):
            title = clean_text(node.get_text())
            break

    # Price
    price = None
    for sel in [
        ".price-wrapper .price",
        "span.price",
        "span.price-final_price",
        "meta[itemprop='price']",
        "div.price-box .price",
    ]:
        node = soup.select_one(sel)
        if node:
            if node.name == "meta" and node.get("content"):
                price = extract_price(node["content"])
            else:
                price = extract_price(node.get_text())
            if price:
                break

    # Availability
    availability = ""
    for sel in [
        ".stock.available",
        ".stock.unavailable",
        "link[itemprop='availability']",
        ".availability",
        ".stock",
    ]:
        node = soup.select_one(sel)
        if node:
            if node.name == "link" and node.get("href"):
                availability = node["href"].split("/")[-1]
            else:
                availability = clean_text(node.get_text())
            break

    # Brand (best-effort)
    brand = ""
    for sel in [
        "meta[itemprop='brand']",
        "[itemprop='brand'] [itemprop='name']",
        ".brand span, .brand",
        ".product.attribute.brand .value",
        "td:contains('Brand') + td",
        "li:contains('Brand')",
    ]:
        node = soup.select_one(sel)
        if node:
            if node.name == "meta" and node.get("content"):
                brand = clean_text(node["content"])
            else:
                brand = clean_text(node.get_text())
            if brand:
                break

    # SKU / Model
    sku = ""
    for sel in [
        "div.product.attribute.sku .value",
        "span[itemprop='sku']",
        "span.sku",
        "td:contains('SKU') + td",
        "td:contains('Model') + td",
        "li:contains('SKU')",
    ]:
        node = soup.select_one(sel)
        if node and clean_text(node.get_text()):
            sku = clean_text(node.get_text())
            break

    # Short specs (grab a few bullet points or table rows)
    specs_parts = []
    for ul in soup.select(".product.attribute.overview ul, .data.table, .specs, .specification, .product-specs, .additional-attributes"):
        text = clean_text(ul.get_text(" | "))
        if text:
            specs_parts.append(text)
            if len("|".join(specs_parts)) > 300:
                break
    specs = " | ".join(specs_parts)[:600]

    return {
        "title": title,
        "price_pkr": price,
        "availability": availability,
        "brand": brand,
        "sku_or_model": sku,
        "specs_brief": specs,
        "product_url": url,
    }


def crawl_listing(start_url, delay):
    """Yield product URLs from all pages under start_url."""
    url = start_url
    seen_pages = set()
    seen_products = set()
    while url and url not in seen_pages:
        seen_pages.add(url)
        resp = fetch(url)
        if resp.status_code == 404:
            break
        soup = get_soup(resp.text)
        cards = find_all_product_cards(soup)
        for href, _title in cards:
            if href not in seen_products:
                seen_products.add(href)
                yield href
        next_url = find_next_page(soup, url)
        url = next_url
        time.sleep(delay)


def scrape_products(urls, delay, workers):
    """Fetch detail pages concurrently, return list of dicts."""
    rows = []

    def task(u):
        try:
            time.sleep(delay)
            r = fetch(u)
            if r.status_code == 404:
                return None
            return parse_product_detail(u, r.text)
        except Exception as e:
            print(f"[WARN] Failed {u}: {e}", file=sys.stderr)
            return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        for data in ex.map(task, urls):
            if data:
                rows.append(data)
    return rows


def main():
    ap = argparse.ArgumentParser(description="Scrape Paklap laptops to CSV.")
    # ap.add_argument("--base", default=BASE_URL, help="Base URL (default: %(default)s)")
    # ap.add_argument("--start-path", default=DEFAULT_START_PATH, help="Listing path (default: %(default)s)")
    ap.add_argument("--out", default="paklap_laptops.csv", help="Output CSV file")
    ap.add_argument("--delay", type=float, default=1.0, help="Delay (seconds) between requests (default: 1.0)")
    ap.add_argument("--workers", type=int, default=8, help="Concurrent workers for product pages (default: 8)")
    args = ap.parse_args()

    
    # BASE_URL = args.base.rstrip("/")
    start_path = DEFAULT_START_PATH
    if not check_robots_allows(start_path):
        sys.exit(2)


    start_url = urljoin(BASE_URL + "/", start_path.lstrip("/"))
    # print(f"[INFO] Start: {start_url}")

    product_urls = list(crawl_listing(start_url, delay=args.delay))
    print(f"[INFO] Found {len(product_urls)} products (unique URLs)")

    rows = scrape_products(product_urls, delay=args.delay, workers=args.workers)
    print(f"[INFO] Parsed {len(rows)} product pages")

    fieldnames = ["title", "price_pkr", "availability", "brand", "sku_or_model", "specs_brief", "product_url"]
    with open(args.out, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames)
        w.writeheader()
        for r in rows:
            w.writerow(r)

    print(f"[DONE] Wrote {len(rows)} rows to {args.out}")


if __name__ == "__main__":
    main()
