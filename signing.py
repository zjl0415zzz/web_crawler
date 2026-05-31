"""XHS request signing via embedded JS (PyExecJS + Node)."""
from __future__ import annotations

import json
import os
import random

import execjs

STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'static')


class Signer:
    def __init__(self) -> None:
        self._ctx: execjs.ExternalRuntime.Context | None = None

    @property
    def ctx(self) -> execjs.ExternalRuntime.Context:
        if self._ctx is None:
            with open(os.path.join(STATIC_DIR, 'xhs_xs_xsc_56.js'), encoding='utf-8') as f:
                self._ctx = execjs.compile(f.read())
        return self._ctx

    def generate_xs_xt_xscommon(
        self, a1: str, api: str, data: str | dict = '', method: str = 'POST'
    ) -> tuple[str, str, str]:
        if isinstance(data, dict):
            data = json.dumps(data, separators=(',', ':'), ensure_ascii=False)
        result = self.ctx.call('get_request_headers_params', api, data, a1, method)
        return result.get('xs', ''), str(result.get('xt', '')), result.get('xs_common', '')

    @staticmethod
    def b3_traceid(length: int = 16) -> str:
        return ''.join(random.choices('0123456789abcdef', k=length))

    @staticmethod
    def xray_traceid() -> str:
        return '-'.join(
            ''.join(random.choices('0123456789abcdef', k=n)) for n in (8, 4, 4, 4, 12)
        )
