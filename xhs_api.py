"""XHS PC API wrapper (local, no Apify deps)."""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any
from urllib.parse import urlparse, parse_qs

import requests

from signing import Signer

log = logging.getLogger('xhs')


class RiskControlError(RuntimeError):
    """Raised when XHS returns a risk-control / ban-related error code."""


# Codes that indicate IP/account risk control — abort immediately rather than hammer.
RISK_CODES = {300012, 461, 10001, -100}


class XHSApi:
    BASE_URL = 'https://webapi.rednote.com'

    HEADERS_BASE = {
        'authority': 'webapi.rednote.com',
        'accept': 'application/json, text/plain, */*',
        'accept-language': 'zh-CN,zh;q=0.9',
        'content-type': 'application/json;charset=UTF-8',
        'origin': 'https://www.rednote.com',
        'referer': 'https://www.rednote.com/',
        'x-mns': 'unload',
        'user-agent': (
            'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
            '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'
        ),
    }

    SORT_TYPE_MAP = {0: 'general', 1: 'time_descending', 2: 'popularity_descending'}

    def __init__(self, cookies_str: str, proxies: dict | None = None) -> None:
        self.cookies = self._parse_cookies(cookies_str)
        self.a1 = self.cookies.get('a1', '')
        self.proxies = proxies
        self.signer = Signer()
        self.session = requests.Session()

    @staticmethod
    def _parse_cookies(cookies_str: str) -> dict[str, str]:
        out = {}
        for it in cookies_str.replace('; ', ';').split(';'):
            if '=' in it:
                k, v = it.strip().split('=', 1)
                out[k.strip()] = v.strip()
        return out

    def _request(
        self, method: str, api: str, params: dict | None = None, data: dict | None = None
    ) -> tuple[bool, str, Any]:
        sign_path = api
        if method == 'GET' and params:
            query = '&'.join(f'{k}={v}' for k, v in params.items() if v != '')
            sign_path = f'{api}?{query}'

        data_str = json.dumps(data, separators=(',', ':'), ensure_ascii=False) if data else ''
        xs, xt, xs_common = self.signer.generate_xs_xt_xscommon(self.a1, sign_path, data_str, method)

        headers = {
            **self.HEADERS_BASE,
            'x-s': xs,
            'x-t': xt,
            'x-s-common': xs_common,
            'x-b3-traceid': self.signer.b3_traceid(),
            'x-xray-traceid': self.signer.xray_traceid(),
        }

        url = self.BASE_URL + sign_path
        try:
            resp = self.session.request(
                method, url, headers=headers, cookies=self.cookies,
                data=data_str.encode('utf-8') if method == 'POST' else None,
                proxies=self.proxies, timeout=30,
            )
            resp.raise_for_status()
            j = resp.json()
            if j.get('code') != 0:
                code = j.get('code')
                msg = j.get('msg', 'unknown')
                if code in RISK_CODES:
                    log.error(f'!! RISK CONTROL TRIGGERED on {api}: code={code} msg={msg} — aborting')
                    raise RiskControlError(f'code={code} msg={msg}')
                log.warning(f'API error on {api}: code={code} msg={msg}')
                return False, msg, {}
            return True, 'ok', j.get('data', {})
        except RiskControlError:
            raise
        except Exception as e:
            log.error(f'Request failed on {api}: {e}')
            return False, str(e), {}

    # ── Endpoints ───────────────────────────────────────────────────────────

    def search_notes(self, query: str, page: int = 1, sort_type: int = 0, note_type: int = 0):
        sort_tag = self.SORT_TYPE_MAP.get(sort_type, 'general')
        note_type_tag = {0: '不限', 1: '视频笔记', 2: '普通笔记'}.get(note_type, '不限')
        return self._request('POST', '/api/sns/web/v1/search/notes', data={
            'keyword': query, 'page': page, 'page_size': 20,
            'search_id': self.signer.b3_traceid(21),
            'sort': 'general',
            'note_type': 0,
            'ext_flags': [],
            'filters': [
                {'tags': [sort_tag], 'type': 'sort_type'},
                {'tags': [note_type_tag], 'type': 'filter_note_type'},
                {'tags': ['不限'], 'type': 'filter_note_time'},
                {'tags': ['不限'], 'type': 'filter_note_range'},
                {'tags': ['不限'], 'type': 'filter_pos_distance'},
            ],
            'geo': '',
            'image_formats': ['jpg', 'webp', 'avif'],
        })

    def get_user_info(self, user_id: str):
        return self._request('GET', '/api/sns/web/v1/user/otherinfo',
                             params={'target_user_id': user_id})

    def get_user_notes(self, user_id: str, cursor: str = ''):
        return self._request('GET', '/api/sns/web/v1/user_posted', params={
            'user_id': user_id, 'cursor': cursor, 'num': '30',
            'image_formats': 'jpg,webp,avif',
        })

    def get_note_detail(self, note_id: str, xsec_token: str = ''):
        return self._request('POST', '/api/sns/web/v1/feed', data={
            'source_note_id': note_id,
            'image_formats': ['jpg', 'webp', 'avif'],
            'extra': {'need_body_topic': 1},
            'xsec_source': 'pc_user', 'xsec_token': xsec_token,
        })

    def get_note_comments(self, note_id: str, cursor: str = ''):
        return self._request('GET', '/api/sns/web/v2/comment/page',
                             params={'note_id': note_id, 'cursor': cursor})

    # ── URL helpers ─────────────────────────────────────────────────────────

    @staticmethod
    def extract_note_id_from_url(url: str) -> tuple[str, str]:
        m = re.search(r'/(?:explore|discovery/item)/([a-f0-9]{24})', url)
        note_id = m.group(1) if m else ''
        qs = parse_qs(urlparse(url).query)
        return note_id, qs.get('xsec_token', [''])[0]

    @staticmethod
    def extract_user_id_from_url(url: str) -> str:
        m = re.search(r'/user/profile/([A-Za-z0-9]+)', url)
        return m.group(1) if m else ''
