"""Low-risk note fetcher: pulls the public explore page HTML and extracts
`window.__INITIAL_STATE__`. No cookie, no signing, no edith.xiaohongshu.com.

The share URL must include `xsec_token` (and ideally `xsec_source`), otherwise
XHS redirects anonymous visitors to the login wall.
"""
from __future__ import annotations

import json
import logging
import re
from typing import Any

import requests

log = logging.getLogger('xhs.html')

_UA = (
    'Mozilla/5.0 (Windows NT 10.0; Win64; x64) '
    'AppleWebKit/537.36 (KHTML, like Gecko) '
    'Chrome/124.0.0.0 Safari/537.36'
)

_INITIAL_STATE_RE = re.compile(
    r'window\.__INITIAL_STATE__\s*=\s*(\{.*?\})\s*</script>', re.DOTALL
)


def _to_int(v: Any) -> int:
    """Normalize XHS interaction counts: '5.1万' → 51000, '1.2k' → 1200, '3776' → 3776."""
    if v is None or v == '':
        return 0
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip().replace(',', '')
    try:
        return int(s)
    except ValueError:
        pass
    try:
        if s.endswith('万') or s.endswith('w') or s.endswith('W'):
            return int(float(s[:-1]) * 10000)
        if s.endswith('亿'):
            return int(float(s[:-1]) * 100_000_000)
        if s.endswith('k') or s.endswith('K'):
            return int(float(s[:-1]) * 1000)
    except ValueError:
        pass
    return 0


def _loads_loose(blob: str) -> Any:
    """XHS embeds bare `undefined` literals in the JSON blob — JSON can't parse
    that, so swap them for null first."""
    cleaned = re.sub(r'\bundefined\b', 'null', blob)
    return json.loads(cleaned)


def fetch_note_html(url: str, proxies: dict | None = None, timeout: int = 15) -> dict | None:
    """GET an explore-page URL and return the parsed note dict, or None on failure.

    Returns a dict shaped like the rows produced by `data_parser.parse_note`,
    so it slots straight into the existing CSV writer.
    """
    # rednote.com (international brand) forces a login wall even with a valid
    # xsec_token; the mainland host honors the token, so rewrite transparently.
    url = url.replace('://www.rednote.com/', '://www.xiaohongshu.com/') \
             .replace('://rednote.com/', '://www.xiaohongshu.com/')

    headers = {
        'user-agent': _UA,
        'accept': 'text/html,application/xhtml+xml',
        'accept-language': 'zh-CN,zh;q=0.9',
        'referer': 'https://www.xiaohongshu.com/',
    }
    try:
        r = requests.get(url, headers=headers, proxies=proxies, timeout=timeout, allow_redirects=True)
    except requests.RequestException as e:
        log.warning(f'request failed: {e}')
        return None

    if r.status_code != 200:
        log.warning(f'status {r.status_code} for {url}')
        return None

    # If we got bounced to the login wall, the explore payload won't be there.
    if 'noteDetailMap' not in r.text:
        log.warning(f'no noteDetailMap in response (login wall? missing xsec_token?) for {url}')
        return None

    m = _INITIAL_STATE_RE.search(r.text)
    if not m:
        log.warning(f'__INITIAL_STATE__ not found in {url}')
        return None

    try:
        state = _loads_loose(m.group(1))
    except json.JSONDecodeError as e:
        log.warning(f'JSON decode failed: {e}')
        return None

    note_map = (state.get('note') or {}).get('noteDetailMap') or {}
    if not note_map:
        return None

    # noteDetailMap is keyed by note id; usually there's exactly one.
    first_key = next(iter(note_map))
    entry = note_map[first_key] or {}
    note = entry.get('note') or {}
    if not note:
        return None

    return _to_row(note, first_key, url)


def _to_row(note: dict, note_id: str, source_url: str) -> dict:
    """Flatten the camelCase explore-page note into the same shape parse_note emits."""
    user = note.get('user') or {}
    interact = note.get('interactInfo') or {}

    images: list[str] = []
    for img in note.get('imageList') or []:
        u = img.get('urlDefault') or img.get('url') or ''
        if not u:
            info = img.get('infoList') or []
            if info:
                u = info[0].get('url', '')
        if u:
            images.append(u)

    video_url = ''
    video = note.get('video') or {}
    if video:
        media = video.get('media') or {}
        stream = media.get('stream') or {}
        for q in ('h265', 'h264', 'av1'):
            arr = stream.get(q) or []
            if arr:
                video_url = arr[0].get('masterUrl', '') or arr[0].get('master_url', '')
                break

    tags = [t.get('name', '') for t in (note.get('tagList') or [])]

    return {
        # 'type': 'note',
        # 'note_id': note.get('noteId') or note_id,
        # 'note_type': note.get('type', 'normal'),
        # 'url': source_url,
        'title': note.get('title', ''),
        'desc': note.get('desc', ''),
        'tags': tags,
        # 'author_id': user.get('userId', ''),
        # 'author_name': user.get('nickname', ''),
        'likes': _to_int(interact.get('likedCount')),
        'collects': _to_int(interact.get('collectedCount')),
        'comments': _to_int(interact.get('commentCount')),
        'shares': _to_int(interact.get('shareCount')),
        'images': images,
        # 'video_url': video_url,
        # 'ip_location': note.get('ipLocation', ''),
    }
