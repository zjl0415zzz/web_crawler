"""XHS local scraper — run from your home computer.

Usage:
    1. cp config.example.yaml config.yaml
    2. Fill in your XHS cookie + search keywords in config.yaml
    3. python main.py
    4. Results land in output/<date>_<keyword>.csv
"""
from __future__ import annotations

import csv
import logging
import os
import random
import sys
import time
from datetime import date
from pathlib import Path

# Make Node (called by PyExecJS) find ./node_modules/crypto-js
_NM = Path(__file__).parent / 'node_modules'
if _NM.exists():
    os.environ['NODE_PATH'] = str(_NM)
# Make sure PyExecJS finds Node (not JScript) on Windows
for _node_dir in (r'C:\Program Files\nodejs', r'C:\Program Files (x86)\nodejs'):
    if os.path.exists(_node_dir) and _node_dir not in os.environ.get('PATH', ''):
        os.environ['PATH'] = _node_dir + os.pathsep + os.environ.get('PATH', '')
os.environ['EXECJS_RUNTIME'] = 'Node'

import yaml

from xhs_api import XHSApi, RiskControlError
from xhs_html import fetch_note_html
from data_parser import (
    parse_search_notes, parse_user_notes, parse_note_detail, parse_user, parse_comments,
)

logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s %(levelname)s %(message)s',
    datefmt='%H:%M:%S',
)
log = logging.getLogger('xhs')

OUTPUT_DIR = Path(__file__).parent / 'output'
MAX_PAGES = 50

# ── Rate limiter ────────────────────────────────────────────────────────────
_request_times: list[float] = []
RATE_WINDOW = 60.0
RATE_LIMIT = 30


def rate_limited_sleep(base_min: float = 1.5, base_max: float = 3.5) -> None:
    global _request_times
    now = time.monotonic()
    _request_times = [t for t in _request_times if now - t < RATE_WINDOW]
    if len(_request_times) >= RATE_LIMIT:
        wait = RATE_WINDOW - (now - _request_times[0]) + 0.1
        log.debug(f'rate limit reached, sleeping {wait:.1f}s')
        time.sleep(wait)
    time.sleep(random.uniform(base_min, base_max))
    _request_times.append(time.monotonic())


# ── CSV writer ──────────────────────────────────────────────────────────────

def write_rows(filename: str, rows: list[dict]) -> Path:
    if not rows:
        return Path()
    OUTPUT_DIR.mkdir(exist_ok=True)
    path = OUTPUT_DIR / filename
    # Union of all keys, stable order from first row
    keys = list(rows[0].keys())
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with path.open('w', newline='', encoding='utf-8-sig') as f:
        w = csv.DictWriter(f, fieldnames=keys, extrasaction='ignore')
        w.writeheader()
        for r in rows:
            # flatten lists for CSV
            w.writerow({k: ('|'.join(map(str, v)) if isinstance(v, list) else v) for k, v in r.items()})
    return path


# ── Mode runners ────────────────────────────────────────────────────────────

def run_search(api: XHSApi, query: str, max_results: int, sort_type: int, note_type: int,
               get_comments: bool) -> None:
    log.info(f'Searching: "{query}"')
    notes_out: list[dict] = []
    comments_out: list[dict] = []
    for page in range(1, MAX_PAGES + 1):
        rate_limited_sleep()
        ok, msg, data = api.search_notes(query, page=page, sort_type=sort_type, note_type=note_type)
        if not ok:
            log.warning(f'page {page} failed: {msg}')
            time.sleep(random.uniform(5.0, 10.0))
            break
        notes, has_more = parse_search_notes(data)
        for n in notes:
            if len(notes_out) >= max_results:
                break
            n['search_query'] = query
            notes_out.append(n)
            if get_comments:
                rate_limited_sleep(2.0, 4.0)
                comments_out.extend(fetch_comments(api, n['note_id']))
        log.info(f'"{query}" page {page}: +{len(notes)} (total {len(notes_out)})')
        if not has_more or len(notes_out) >= max_results:
            break

    today = date.today().isoformat()
    safe = query.replace('/', '_').replace(' ', '_')
    p = write_rows(f'{today}_search_{safe}.csv', notes_out)
    if p:
        log.info(f'wrote {len(notes_out)} notes → {p}')
    if comments_out:
        cp = write_rows(f'{today}_comments_{safe}.csv', comments_out)
        log.info(f'wrote {len(comments_out)} comments → {cp}')


def run_user_notes(api: XHSApi, user_id: str, max_results: int, get_comments: bool) -> None:
    log.info(f'Fetching notes for user {user_id}')
    out: list[dict] = []
    comments_out: list[dict] = []
    cursor = ''
    for _ in range(MAX_PAGES):
        rate_limited_sleep()
        ok, msg, data = api.get_user_notes(user_id, cursor=cursor)
        if not ok:
            log.warning(f'failed: {msg}')
            break
        notes, has_more, cursor = parse_user_notes(data)
        for n in notes:
            if len(out) >= max_results:
                break
            out.append(n)
            if get_comments:
                rate_limited_sleep(2.0, 4.0)
                comments_out.extend(fetch_comments(api, n['note_id']))
        if not has_more or len(out) >= max_results:
            break
    today = date.today().isoformat()
    p = write_rows(f'{today}_user_{user_id}.csv', out)
    if p:
        log.info(f'wrote {len(out)} notes → {p}')
    if comments_out:
        write_rows(f'{today}_user_{user_id}_comments.csv', comments_out)


def run_search_then_html(api: XHSApi, query: str, max_results: int,
                         sort_type: int, note_type: int) -> None:
    """Search via signed API to collect (note_id, xsec_token) pairs, then fetch
    each note's body via the no-cookie explore HTML path. Minimizes account
    risk: signed requests are O(pages), HTML requests are O(notes)."""
    log.info(f'[search_then_html] searching: "{query}"')
    pairs: list[tuple[str, str]] = []  # (note_id, xsec_token)
    for page in range(1, MAX_PAGES + 1):
        rate_limited_sleep()
        ok, msg, data = api.search_notes(query, page=page, sort_type=sort_type, note_type=note_type)
        if not ok:
            log.warning(f'page {page} failed: {msg}')
            break
        items = data.get('items', [])
        for item in items:
            if item.get('model_type') != 'note':
                continue
            nid = item.get('id', '')
            tok = item.get('xsec_token', '')
            if nid and tok:
                pairs.append((nid, tok))
            if len(pairs) >= max_results:
                break
        log.info(f'"{query}" page {page}: collected {len(pairs)} links')
        has_more = data.get('has_more', False)
        if not has_more or len(pairs) >= max_results:
            break

    log.info(f'[search_then_html] fetching {len(pairs)} notes via HTML (no cookie)')
    rows: list[dict] = []
    for nid, tok in pairs:
        rate_limited_sleep(3.0, 6.0)
        url = f'https://www.xiaohongshu.com/explore/{nid}?xsec_token={tok}&xsec_source=pc_search'
        row = fetch_note_html(url, proxies=api.proxies)
        if row:
            row['url'] = url
            row['search_query'] = query
            rows.append(row)
            log.info(f'  fetched {nid}: {row["title"][:30]}')

    today = date.today().isoformat()
    safe = query.replace('/', '_').replace(' ', '_')
    p = write_rows(f'{today}_search_html_{safe}.csv', rows)
    if p:
        log.info(f'wrote {len(rows)} notes → {p}')


def fetch_comments(api: XHSApi, note_id: str) -> list[dict]:
    out: list[dict] = []
    cursor = ''
    for _ in range(MAX_PAGES):
        rate_limited_sleep(1.0, 2.5)
        ok, msg, data = api.get_note_comments(note_id, cursor=cursor)
        if not ok:
            break
        comments, has_more, cursor = parse_comments(data, note_id)
        out.extend(comments)
        if not has_more:
            break
    return out


# ── Main ────────────────────────────────────────────────────────────────────

def main() -> int:
    cfg_path = Path(__file__).parent / 'config.yaml'
    if not cfg_path.exists():
        log.error('config.yaml not found. Copy config.example.yaml → config.yaml and fill it in.')
        return 1

    cfg = yaml.safe_load(cfg_path.read_text(encoding='utf-8'))
    mode = cfg.get('mode', 'search')

    proxies = None
    proxy_url = (cfg.get('proxy') or '').strip()
    if proxy_url:
        proxies = {'http': proxy_url, 'https': proxy_url}
        log.info(f'using proxy: {proxy_url}')

    # explore_html mode is the only one that doesn't need a cookie or signing.
    api: XHSApi | None = None
    if mode != 'explore_html':
        cookies = cfg.get('cookies', '').strip()
        if not cookies:
            log.error('cookies field is empty in config.yaml')
            return 1
        api = XHSApi(cookies, proxies=proxies)

    max_results = int(cfg.get('max_results', 50))
    get_comments = bool(cfg.get('get_comments', False))
    sort_type = int(cfg.get('sort_type', 0))
    note_type = int(cfg.get('note_type', 0))

    if mode == 'search':
        for q in cfg.get('search_queries', []):
            run_search(api, q, max_results, sort_type, note_type, get_comments)
    elif mode == 'search_then_html':
        for q in cfg.get('search_queries', []):
            run_search_then_html(api, q, max_results, sort_type, note_type)
    elif mode == 'user_notes':
        for url in cfg.get('start_urls', []):
            uid = XHSApi.extract_user_id_from_url(url)
            if uid:
                run_user_notes(api, uid, max_results, get_comments)
    elif mode == 'note_detail':
        rows = []
        for url in cfg.get('start_urls', []):
            nid, tok = XHSApi.extract_note_id_from_url(url)
            if not nid:
                continue
            rate_limited_sleep()
            ok, msg, data = api.get_note_detail(nid, xsec_token=tok)
            if ok:
                n = parse_note_detail(data)
                if n:
                    rows.append(n)
        write_rows(f'{date.today().isoformat()}_note_details.csv', rows)
    elif mode == 'explore_html':
        rows = []
        for url in cfg.get('start_urls', []):
            url = url.strip()
            if not url:
                continue
            if 'xsec_token=' not in url:
                log.warning(f'skipping (missing xsec_token): {url}')
                continue
            # Long, browser-like sleep — these are public CDN pages but still throttle.
            time.sleep(random.uniform(3.0, 6.0))
            row = fetch_note_html(url, proxies=proxies)
            if row:
                rows.append(row)
                log.info(f'fetched {row["note_id"]}: {row["title"][:30]}')
        p = write_rows(f'{date.today().isoformat()}_explore_html.csv', rows)
        if p:
            log.info(f'wrote {len(rows)} notes → {p}')
    elif mode == 'user_info':
        rows = []
        for url in cfg.get('start_urls', []):
            uid = XHSApi.extract_user_id_from_url(url)
            if not uid:
                continue
            rate_limited_sleep()
            ok, msg, data = api.get_user_info(uid)
            if ok:
                rows.append(parse_user(data))
        write_rows(f'{date.today().isoformat()}_users.csv', rows)
    else:
        log.error(f'unknown mode: {mode}')
        return 1

    log.info('done.')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except RiskControlError as e:
        logging.getLogger('xhs').error(
            f'Aborted due to risk control: {e}. Stop running for a few hours, '
            f'switch IP/cookie, then retry.'
        )
        sys.exit(2)
