"""
Google Maps scraper.

Independent of the XHS pipeline. Uses Playwright (sync API) to drive a real
Chromium against https://www.google.com/maps, scrolls the results feed for a
given query, then opens each listing to read its detail panel.

Setup:
    pip install playwright pyyaml
    playwright install chromium
    cp gmap_config.example.yaml gmap_config.yaml   # then edit queries
    python gmap_scraper.py

Output: output/<date>_gmap_<query>.csv  (UTF-8 BOM, '|'-joined lists)

References (approach borrowed from these open-source scrapers):
    - github.com/zohaibbashir/Google-Maps-Scrapper
    - github.com/gosom/google-maps-scraper
    - github.com/HasData/google-maps-scraper
"""

import csv
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field, asdict
from datetime import datetime
from typing import List, Optional
from urllib.parse import quote_plus

import yaml
from playwright.sync_api import sync_playwright, TimeoutError as PWTimeout, Page


# ---------- config ----------

DEFAULT_CONFIG = {
    "queries": ["coffee shop in San Francisco"],
    "max_results": 50,
    "language": "en",
    "headless": False,
    "load_more_pause": (1.5, 3.0),   # sleep range while scrolling the feed
    "detail_pause": (1.0, 2.5),      # sleep range between detail clicks
    "review_pause": (0.8, 1.5),      # sleep range while scrolling reviews
    "scroll_max_rounds": 40,
    "get_reviews": False,            # set True to scrape reviews
    "max_reviews_per_place": 30,     # cap on reviews per listing
    "output_dir": "output",
}


def load_config(path: str = "gmap_config.yaml") -> dict:
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            user_cfg = yaml.safe_load(f) or {}
        cfg.update(user_cfg)
    return cfg


# ---------- data ----------

@dataclass
class Place:
    query: str = ""
    name: str = ""
    category: str = ""
    rating: str = ""
    reviews_count: str = ""
    address: str = ""
    phone: str = ""
    website: str = ""
    plus_code: str = ""
    hours: str = ""
    description: str = ""
    latitude: str = ""
    longitude: str = ""
    place_url: str = ""


@dataclass
class Review:
    place_name: str = ""
    place_url: str = ""
    query: str = ""
    reviewer_name: str = ""
    reviewer_rating: str = ""
    review_text: str = ""
    review_time: str = ""
    review_likes: str = ""
    owner_reply: str = ""


# ---------- helpers ----------

def sleep_range(rng) -> None:
    low, high = rng
    time.sleep(random.uniform(low, high))


def safe_text(page: Page, selector: str) -> str:
    try:
        el = page.locator(selector).first
        if el.count() == 0:
            return ""
        return (el.inner_text(timeout=1500) or "").strip()
    except Exception:
        return ""


def safe_attr(page: Page, selector: str, attr: str) -> str:
    try:
        el = page.locator(selector).first
        if el.count() == 0:
            return ""
        return (el.get_attribute(attr) or "").strip()
    except Exception:
        return ""


LATLNG_RE = re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)")


def parse_latlng(url: str) -> tuple[str, str]:
    if not url:
        return "", ""
    m = LATLNG_RE.search(url)
    if m:
        return m.group(1), m.group(2)
    # fallback: /@lat,lng,zoom
    m = re.search(r"/@(-?\d+\.\d+),(-?\d+\.\d+)", url)
    if m:
        return m.group(1), m.group(2)
    return "", ""


# ---------- scraping ----------

def search(page: Page, query: str, language: str) -> None:
    url = f"https://www.google.com/maps/search/{quote_plus(query)}?hl={language}"
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    # Feed container has role=feed once results load.
    try:
        page.wait_for_selector('div[role="feed"]', timeout=20_000)
    except PWTimeout:
        # Sometimes a single place loads directly (no feed).
        pass


def scroll_feed(page: Page, target: int, cfg: dict) -> List[str]:
    """Scroll the results feed until `target` listings are collected, return their hrefs."""
    feed = page.locator('div[role="feed"]')
    if feed.count() == 0:
        # Single-result page — no feed to scroll.
        return []

    seen: list[str] = []
    seen_set: set[str] = set()
    rounds = 0
    stagnant = 0

    while len(seen) < target and rounds < cfg["scroll_max_rounds"]:
        rounds += 1
        # Collect every place link currently in the feed.
        anchors = feed.locator('a[href*="/maps/place/"]')
        n = anchors.count()
        for i in range(n):
            href = anchors.nth(i).get_attribute("href") or ""
            if href and href not in seen_set:
                seen_set.add(href)
                seen.append(href)
                if len(seen) >= target:
                    break

        # Detect end-of-list sentinel.
        end_marker = page.locator('span:has-text("You\'ve reached the end")')
        if end_marker.count() > 0:
            break

        before = len(seen)
        # Scroll the feed itself, not the page.
        try:
            feed.evaluate("(el) => el.scrollBy(0, el.scrollHeight)")
        except Exception:
            page.mouse.wheel(0, 8000)
        sleep_range(cfg["load_more_pause"])

        if len(seen) == before:
            stagnant += 1
            if stagnant >= 4:
                break
        else:
            stagnant = 0

    return seen[:target]


def scrape_reviews(page: Page, place_name: str, place_url: str,
                    query: str, cfg: dict) -> List[Review]:
    """Click the Reviews tab and scroll to collect reviews."""
    max_rev = cfg.get("max_reviews_per_place", 30)

    # Click the Reviews tab button.
    tab = page.locator('button[role="tab"]:has-text("Reviews"), button[role="tab"]:has-text("评论")')
    if tab.count() == 0:
        return []
    try:
        tab.first.click(timeout=5000)
        page.wait_for_timeout(2000)
    except Exception:
        return []

    # Scroll the reviews panel to load more.
    review_panel = page.locator('div.m6QErb.DxyBCb.kA9KIf.dS8AEf')
    if review_panel.count() == 0:
        # Fallback: try broader selector.
        review_panel = page.locator('div.m6QErb.DxyBCb')
    if review_panel.count() == 0:
        return []

    # First, click all "More" buttons to expand truncated review text.
    def expand_and_collect():
        more_btns = page.locator('button.w8nwRe.kyuRq')
        for i in range(more_btns.count()):
            try:
                more_btns.nth(i).click(timeout=1000)
            except Exception:
                pass

    rounds = 0
    prev_count = 0
    stagnant = 0
    while rounds < cfg["scroll_max_rounds"]:
        rounds += 1
        cur_count = page.locator('div[data-review-id]').count()
        if cur_count >= max_rev:
            break
        if cur_count == prev_count:
            stagnant += 1
            if stagnant >= 3:
                break
        else:
            stagnant = 0
        prev_count = cur_count
        try:
            review_panel.first.evaluate("(el) => el.scrollBy(0, el.scrollHeight)")
        except Exception:
            break
        sleep_range(cfg.get("review_pause", (0.8, 1.5)))

    expand_and_collect()
    page.wait_for_timeout(500)

    # Extract each review, deduplicate by data-review-id.
    reviews: List[Review] = []
    seen_ids: set[str] = set()
    cards = page.locator('div[data-review-id]')
    count = cards.count()
    for i in range(count):
        card = cards.nth(i)
        rid = card.get_attribute("data-review-id") or ""
        if not rid or rid in seen_ids:
            continue
        seen_ids.add(rid)
        if len(reviews) >= max_rev:
            break
        r = Review(place_name=place_name, place_url=place_url, query=query)
        try:
            r.reviewer_name = (card.locator('div.d4r55').first.inner_text(timeout=1000) or "").strip()
        except Exception:
            pass
        # Star rating from aria-label like "5 stars" / "4 颗星".
        try:
            stars_el = card.locator('span.kvMYJc')
            if stars_el.count() > 0:
                label = stars_el.first.get_attribute("aria-label") or ""
                m = re.search(r"(\d)", label)
                r.reviewer_rating = m.group(1) if m else ""
        except Exception:
            pass
        try:
            r.review_text = (card.locator('span.wiI7pd').first.inner_text(timeout=1000) or "").strip()
        except Exception:
            pass
        try:
            r.review_time = (card.locator('span.rsqaWe').first.inner_text(timeout=1000) or "").strip()
        except Exception:
            pass
        # Likes count.
        try:
            likes_el = card.locator('span.pkWtMe')
            if likes_el.count() > 0:
                r.review_likes = (likes_el.first.inner_text(timeout=1000) or "").strip()
        except Exception:
            pass
        # Owner reply.
        try:
            reply_el = card.locator('div.CDe7pd')
            if reply_el.count() > 0:
                r.owner_reply = (reply_el.first.inner_text(timeout=1000) or "").strip()
        except Exception:
            pass
        reviews.append(r)
    return reviews


def extract_detail(page: Page, query: str, href: str, cfg: dict) -> Optional[Place]:
    try:
        page.goto(href, wait_until="domcontentloaded", timeout=45_000)
        page.wait_for_selector('h1', timeout=15_000)
    except PWTimeout:
        return None
    sleep_range(cfg["detail_pause"])

    p = Place(query=query, place_url=page.url)
    p.name = safe_text(page, "h1")
    p.rating = safe_attr(page, 'div.F7nice span[aria-hidden="true"]', "innerText") \
        or safe_text(page, 'div.F7nice span[aria-hidden="true"]')
    # reviews count text e.g. "(1,234)"
    rev = safe_text(page, 'div.F7nice span[aria-label*="review"]')
    p.reviews_count = re.sub(r"[^\d]", "", rev)

    p.category = safe_text(page, 'button[jsaction*="category"]')
    p.address = safe_text(page, 'button[data-item-id="address"]')
    p.website = safe_attr(page, 'a[data-item-id="authority"]', "href")
    p.phone = safe_text(page, 'button[data-item-id^="phone:tel:"]')
    p.plus_code = safe_text(page, 'button[data-item-id="oloc"]')
    p.hours = safe_attr(page, 'div[jsaction*="openhours"]', "aria-label") \
        or safe_text(page, 'div[jsaction*="openhours"]')
    p.description = safe_text(page, 'div.PYvSYb')

    p.latitude, p.longitude = parse_latlng(page.url)
    return p


def run_query(page: Page, query: str, cfg: dict) -> List[tuple[Place, List[Review]]]:
    """Returns a list of (place, reviews) tuples."""
    print(f"[gmap] query={query!r}")
    search(page, query, cfg["language"])
    sleep_range(cfg["load_more_pause"])

    hrefs = scroll_feed(page, cfg["max_results"], cfg)
    print(f"[gmap]   collected {len(hrefs)} listing links")

    do_reviews = cfg.get("get_reviews", False)

    # Single-place page (search redirected straight to a detail).
    if not hrefs and page.locator("h1").count() > 0:
        place = extract_detail(page, query, page.url, cfg)
        if not place:
            return []
        revs = []
        if do_reviews:
            revs = scrape_reviews(page, place.name, place.place_url, query, cfg)
            print(f"[gmap]     -> {len(revs)} reviews")
        return [(place, revs)]

    out: List[tuple[Place, List[Review]]] = []
    for i, href in enumerate(hrefs, 1):
        place = extract_detail(page, query, href, cfg)
        if place and place.name:
            revs = []
            print(f"[gmap]   [{i}/{len(hrefs)}] {place.name}")
            if do_reviews:
                revs = scrape_reviews(page, place.name, place.place_url, query, cfg)
                print(f"[gmap]     -> {len(revs)} reviews")
            out.append((place, revs))
        else:
            print(f"[gmap]   [{i}/{len(hrefs)}] (skipped)")
    return out


# ---------- output ----------

COMBINED_FIELDNAMES = [
    "name", "rating", "reviews_count",
    "reviewer_name", "reviewer_rating", "review_text", "review_time",
]


def write_combined_csv(results: List[tuple[Place, List[Review]]],
                       query: str, output_dir: str) -> str:
    os.makedirs(output_dir, exist_ok=True)
    safe_q = re.sub(r"[^\w\-]+", "_", query)[:40].strip("_") or "query"
    path = os.path.join(
        output_dir,
        f"{datetime.now():%Y%m%d}_gmap_{safe_q}.csv",
    )
    # Sort by rating descending, then by reviews_count descending.
    results.sort(
        key=lambda pr: (float(pr[0].rating or 0), int(pr[0].reviews_count or 0)),
        reverse=True,
    )
    total = 0
    with open(path, "w", encoding="utf-8-sig", newline="") as f:
        w = csv.DictWriter(f, fieldnames=COMBINED_FIELDNAMES)
        w.writeheader()
        for place, reviews in results:
            if not reviews:
                # Place with no reviews: just output place info.
                w.writerow({
                    "name": place.name,
                    "rating": place.rating,
                    "reviews_count": place.reviews_count,
                    "reviewer_name": "",
                    "reviewer_rating": "",
                    "review_text": "",
                    "review_time": "",
                })
                total += 1
            else:
                # First review row carries place info; subsequent rows repeat it.
                for rev in reviews:
                    w.writerow({
                        "name": place.name,
                        "rating": place.rating,
                        "reviews_count": place.reviews_count,
                        "reviewer_name": rev.reviewer_name,
                        "reviewer_rating": rev.reviewer_rating,
                        "review_text": rev.review_text,
                        "review_time": rev.review_time,
                    })
                    total += 1
    print(f"[gmap] wrote {total} rows ({len(results)} places) -> {path}")
    return path


# ---------- entry ----------

def main() -> int:
    cfg = load_config()
    queries = cfg.get("queries") or []
    if not queries:
        print("No queries configured. Edit gmap_config.yaml.", file=sys.stderr)
        return 2

    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=cfg["headless"])
        ctx = browser.new_context(
            locale=cfg["language"],
            viewport={"width": 1400, "height": 900},
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0.0.0 Safari/537.36"
            ),
        )
        page = ctx.new_page()
        try:
            for q in queries:
                try:
                    results = run_query(page, q, cfg)
                    write_combined_csv(results, q, cfg["output_dir"])
                except Exception as e:
                    print(f"[gmap] query failed: {q!r}: {e}", file=sys.stderr)
        finally:
            ctx.close()
            browser.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
