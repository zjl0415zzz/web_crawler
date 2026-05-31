# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Setup & run

Requires Python 3.10+ and Node.js (Node is invoked by PyExecJS to execute the signing JS — without it requests fail).

```bash
pip install -r requirements.txt
npm install                     # installs crypto-js into ./node_modules (signing JS depends on it)
cp config.example.yaml config.yaml   # then fill in `cookies` and queries
python main.py
```

There is no test suite, linter, or build step. The only entry point is `python main.py`; behavior is driven entirely by `config.yaml` (`mode`, `search_queries`/`start_urls`, `max_results`, `get_comments`, `sort_type`, `note_type`, `proxy`).

Output goes to `output/<date>_<mode>_<key>.csv` (UTF-8 BOM, list fields joined with `|`).

## Architecture

Four-layer pipeline, one direction:

1. **`main.py`** — CLI entry, config loader, rate limiter, CSV writer, and per-mode runners (`search` / `user_notes` / `note_detail` / `user_info`). Owns all pagination loops and capping by `max_results`.
2. **`xhs_api.py`** (`XHSApi`) — thin wrapper around `edith.xiaohongshu.com` endpoints. Each call goes through `_request`, which builds the canonical sign path (`api?k=v&...` for GET, raw path for POST), asks `Signer` for `x-s` / `x-t` / `x-s-common`, and attaches them plus generated `x-b3-traceid` / `x-xray-traceid`. Cookies are parsed from a single header string; `a1` is extracted because the signer needs it. Also exposes `extract_note_id_from_url` / `extract_user_id_from_url`.
3. **`signing.py`** (`Signer`) — lazily compiles `static/xhs_xs_xsc_56.js` via PyExecJS and calls `get_request_headers_params(api, data, a1, method)`. `main.py` sets `NODE_PATH` to `./node_modules` so the JS can `require('crypto-js')`. **If signing breaks (looks like "登录已过期" with a fresh cookie), the fix is to replace `static/xhs_xs_xsc_56.js` with a newer version from a maintained XHS scraper — do not try to patch it by hand.**
4. **`data_parser.py`** — pure functions that flatten raw API responses into the dicts written to CSV. `parse_note` is shared across search / feed / user_posted (search wraps in `note_card`, feed/user_posted don't — the function handles both). All `parse_*` for paged endpoints return `(items, has_more[, cursor])` so runners in `main.py` can drive pagination uniformly.

## Anti-ban constraints (do not relax without a reason)

`main.py` enforces a global rate limit: max 30 requests / 60s sliding window plus a random 1.5–3.5s sleep between every request (`rate_limited_sleep`). Comment fetches use a tighter 1.0–2.5s. These are intentional — XHS aggressively risk-controls (`300012` "IP存在风险", `461` "登录已过期"). When adding new endpoints or loops, route every request through `rate_limited_sleep()` rather than calling `XHSApi` directly in a tight loop.

`MAX_PAGES = 50` is the hard pagination ceiling for every mode.
