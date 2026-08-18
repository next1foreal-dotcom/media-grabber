#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""WeChat Channels (微信视频号) share-link parsing and ISAAC64 decryption.

Pure Python port of the share-link (no-MITM-proxy) path from
https://github.com/ltaoo/wx_channels_download :

  - pkg/scraper/wxchannels/yuanbao.go  -> two-step HTTP parse + CleanVideoURL
  - pkg/scraper/wxchannels/decrypt.go  -> ISAAC64 keystream + XOR decryption
  - pkg/scraper/wxchannels/reader.go   -> file decryption semantics

Only the share-link flow (https://weixin.qq.com/sph/...) is supported; it needs
a yuanbao.tencent.com cookie but no man-in-the-middle proxy.
"""

from __future__ import annotations

import html
import json
import random
import re
import time
import urllib.parse
from typing import Any, Dict, List, Optional

import config

MASK64 = 0xFFFFFFFFFFFFFFFF
GOLDEN = 0x9E3779B97F4A7C13
ENC_LEN = 131072  # bytes encrypted at the head of a file (Go: routes.go:358)

PARSE_API = 'https://yuanbao.tencent.com/api/weixin/get_parse_result'
FEED_INFO_API = 'https://channels.weixin.qq.com/finder-preview/api/feed/get_feed_info'

MEDIA_TYPE_PICTURE = 2
MEDIA_TYPE_VIDEO = 4

# Go: client.go:30 ^https://weixin\.qq\.com/sph/[A-Za-z0-9_-]+/?$
_SHARE_URL_RE = re.compile(
    r'^https?://weixin\.qq\.com/sph/[A-Za-z0-9_-]+/?$', re.IGNORECASE)
# Go: types.go:819 channels.weixin.qq.com/finder-preview/pages/sph?id=...
_SHARE_PREVIEW_RE = re.compile(
    r'^https?://channels\.weixin\.qq\.com/finder-preview/pages/sph(?:\?|$)',
    re.IGNORECASE)
# Go: types.go:733 channels.weixin.qq.com/web/pages/feed (MITM-proxy-only path)
_FEED_PAGE_RE = re.compile(
    r'^https?://channels\.weixin\.qq\.com/web/pages/feed(?:\?|$)',
    re.IGNORECASE)


class WxChannelsError(Exception):
    """Raised when a WeChat Channels share link cannot be resolved."""


# --------------------------------------------------------------------------
# URL classification
# --------------------------------------------------------------------------

def is_share_url(url: str) -> bool:
    """True for share links resolvable without a MITM proxy."""
    url = (url or '').strip()
    if _SHARE_URL_RE.match(url):
        return True
    if _SHARE_PREVIEW_RE.match(url):
        query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        return bool((query.get('id') or [''])[0].strip())
    return False


def is_feed_page_url(url: str) -> bool:
    """True for feed pages that only the MITM-proxy mode can handle."""
    return bool(_FEED_PAGE_RE.match((url or '').strip()))


# --------------------------------------------------------------------------
# HTTP: two-step share-link resolution (Go: yuanbao.go)
# --------------------------------------------------------------------------

# Go: yuanbao.go:113-143. These x-* values are fixed constants the endpoint
# requires, not dynamic signatures — copied verbatim, do not "optimise".
#
# The identity headers (t-userid / x-device-id / x-hy92 / x-hy93 / x-id) spread
# in below are NOT ours and NOT secret: they are the upstream author's device
# fingerprint, published verbatim in ltaoo/wx_channels_download at
# pkg/scraper/wxchannels/yuanbao.go:125-133. Defaults live in config.py and can
# be replaced with your own via the WXCHANNELS_* environment variables
# (WXCHANNELS_T_USERID / _DEVICE_ID / _HY92 / _HY93 / _XID).
_PARSE_HEADERS = {
    'accept': 'application/json, text/plain, */*',
    'accept-language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'content-type': 'application/json',
    'origin': 'https://yuanbao.tencent.com',
    'referer': 'https://yuanbao.tencent.com/chat/naQivTmsDa/cf4d0079-ed1b-4c55-a3f3-2ca1379727d1',
    'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
    'sec-ch-ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"macOS"',
    'sec-fetch-dest': 'empty',
    'sec-fetch-mode': 'cors',
    'sec-fetch-site': 'same-origin',
    **config.wx_identity(),
    'x-agentid': 'naQivTmsDa/cf4d0079-ed1b-4c55-a3f3-2ca1379727d1',
    'x-commit-tag': '72282a0d',
    'x-hy106': '',
    'x-instance-id': '5',
    'x-language': 'zh-CN',
    'x-os_version': 'Mac OS(10.15.7)-Blink',
    'x-platform': 'mac',
    'x-requested-with': 'XMLHttpRequest',
    'x-source': 'web',
    'x-web-third-source': 'main',
    'x-webdriver': '0',
    'x-webversion': '2.69.0',
    'x-ybuitest': '0',
}

# Go: yuanbao.go:178-191
_FEED_INFO_HEADERS = {
    'Accept': 'application/json, text/plain, */*',
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Connection': 'keep-alive',
    'Content-Type': 'application/json',
    'Origin': 'https://channels.weixin.qq.com',
    'Sec-Fetch-Dest': 'empty',
    'Sec-Fetch-Mode': 'cors',
    'Sec-Fetch-Site': 'same-origin',
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36',
    'sec-ch-ua': '"Chromium";v="148", "Google Chrome";v="148", "Not/A)Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"macOS"',
}

# Tencent endpoints are mainland-China services: talk to them directly rather
# than through grab.py's PROXY (same choice download_douyin already makes).
_NO_PROXY = {'http': None, 'https': None}
_TIMEOUT = 30


def _generate_rid() -> str:
    """Go: yuanbao.go:48 generate_rid — <unix-hex>-<8 random hex chars>."""
    timestamp_hex = format(int(time.time()), 'x')
    random_hex = ''.join(random.choice('0123456789abcdef') for _ in range(8))
    return f'{timestamp_hex}-{random_hex}'


def _plain_text_from_html(value: Any) -> str:
    """Go: yuanbao.go:57 plain_text_from_html — strip tags, unescape, collapse."""
    text = re.sub(r'<[^>]*>', ' ', str(value or ''))
    return ' '.join(html.unescape(text).split())


def _check_feed_error(payload: Dict[str, Any]) -> None:
    """Go: yuanbao.go:75-102 parse_feed_info_error. Raises on error responses."""
    try:
        err_code = int(payload.get('errCode') or 0)
    except (TypeError, ValueError):
        err_code = 0
    if err_code != 0:
        message = _plain_text_from_html(payload.get('errMsg'))
        if message:
            raise WxChannelsError(
                f'视频号接口返回错误（errCode {err_code}）：{message}')
        raise WxChannelsError(f'视频号接口返回错误（errCode {err_code}）')

    detail = (payload.get('data') or {}).get('errMsg')
    if not isinstance(detail, dict):
        return
    try:
        err_type = int(detail.get('type') or 0)
    except (TypeError, ValueError):
        err_type = 0
    title = _plain_text_from_html(detail.get('title'))
    content = _plain_text_from_html(detail.get('content'))
    if err_type == 0 and not title and not content:
        return
    message = ': '.join(p for p in (title, content) if p)
    if not message:
        message = f'错误类型 {err_type}'
    raise WxChannelsError(f'视频号内容不可用：{message}')


def _parse_share_url(share_url: str, cookie: str) -> Dict[str, Any]:
    """Step 1 — POST yuanbao get_parse_result. Go: yuanbao.go:104-164."""
    import requests

    headers = dict(_PARSE_HEADERS)
    headers['cookie'] = cookie
    payload = json.dumps(
        {'type': 'video_channel_url', 'url': share_url, 'scene': 1},
        ensure_ascii=False)
    try:
        resp = requests.post(PARSE_API, data=payload.encode('utf-8'),
                             headers=headers, proxies=_NO_PROXY,
                             timeout=_TIMEOUT)
    except Exception as exc:
        raise WxChannelsError(f'请求元宝解析接口失败：{exc}') from exc
    if not 200 <= resp.status_code < 300:
        raise WxChannelsError(
            f'元宝解析接口返回 HTTP {resp.status_code}，'
            f'Cookie 可能已失效，请重新登录 yuanbao.tencent.com')
    try:
        result = resp.json()
    except ValueError as exc:
        raise WxChannelsError('元宝解析接口返回的不是合法 JSON') from exc

    data = result.get('data') if isinstance(result, dict) else None
    if not isinstance(data, dict) or not str(data.get('playable_url') or '').strip():
        msg = _plain_text_from_html(result.get('msg')) if isinstance(result, dict) else ''
        raise WxChannelsError(
            '元宝解析接口未返回播放地址' + (f'：{msg}' if msg else
                                          '，请确认链接有效且已登录 yuanbao.tencent.com'))
    return data


def _get_feed_info(export_id: str, general_token: str) -> Dict[str, Any]:
    """Step 2 — POST channels get_feed_info (no cookie). Go: yuanbao.go:166-211."""
    import requests

    rid = _generate_rid()
    api_url = (f'{FEED_INFO_API}?_rid={rid}'
               '&_pageUrl=https:%2F%2Fchannels.weixin.qq.com'
               '%2Ffinder-preview%2Fpages%2Ffeed')
    headers = dict(_FEED_INFO_HEADERS)
    headers['Referer'] = (
        'https://channels.weixin.qq.com/finder-preview/pages/feed'
        '?entry_card_type=48&comment_scene=39&appid=0'
        f'&token={urllib.parse.quote(general_token, safe="")}'
        f'&entry_scene=0&eid={urllib.parse.quote(export_id, safe="")}')
    payload = json.dumps(
        {'baseReq': {'generalToken': general_token}, 'exportId': export_id},
        ensure_ascii=False)
    try:
        resp = requests.post(api_url, data=payload.encode('utf-8'),
                             headers=headers, proxies=_NO_PROXY,
                             timeout=_TIMEOUT)
    except Exception as exc:
        raise WxChannelsError(f'请求视频号 feed 接口失败：{exc}') from exc
    # Accept any 2xx: the endpoint answers 201 with a perfectly good payload.
    # The authoritative error signal is the body's errCode, checked by
    # _check_feed_error below - same as upstream, which ignores the status line.
    if not 200 <= resp.status_code < 300:
        raise WxChannelsError(f'视频号 feed 接口返回 HTTP {resp.status_code}')
    try:
        result = resp.json()
    except ValueError as exc:
        raise WxChannelsError('视频号 feed 接口返回的不是合法 JSON') from exc
    if not isinstance(result, dict):
        raise WxChannelsError('视频号 feed 接口返回了非预期结构')
    _check_feed_error(result)
    return result


def fetch_share_feed(share_url: str, cookie: str) -> Dict[str, Any]:
    """Resolve a share link to its feed JSON. Go: yuanbao.go:213-248."""
    if not str(cookie or '').strip():
        raise WxChannelsError(
            '缺少 yuanbao.tencent.com Cookie，'
            '请在 Firefox 中登录腾讯元宝（yuanbao.tencent.com）后重试')

    data = _parse_share_url(share_url, cookie)
    playable_url = str(data.get('playable_url') or '')
    query = urllib.parse.parse_qs(urllib.parse.urlparse(playable_url).query)
    general_token = (query.get('token') or [''])[0]
    export_id = (query.get('eid') or [''])[0]
    if not export_id:
        export_id = str(data.get('wx_export_id') or '')
    if not general_token or not export_id:
        raise WxChannelsError('播放地址中缺少 token 或 eid，无法继续获取视频信息')
    return _get_feed_info(export_id, general_token)


# --------------------------------------------------------------------------
# Feed JSON -> media selection
# --------------------------------------------------------------------------

def _unwrap_feed(feed: Any) -> Dict[str, Any]:
    """Find the object holding feedInfo, tolerating extra envelopes."""
    node = feed
    for _ in range(4):
        if not isinstance(node, dict):
            return {}
        if isinstance(node.get('feedInfo'), dict):
            return node
        node = node.get('data')
    return {}


def _coerce_key(value: Any) -> int:
    """decodeKey arrives as a decimal string (Go: types.go:92 flexibleString)."""
    if isinstance(value, bool) or value is None:
        return 0
    if isinstance(value, int):
        return value & MASK64
    text = str(value).strip()
    if not text:
        return 0
    try:
        return int(text, 10) & MASK64
    except ValueError:
        return 0


def _find_decode_key(node: Any, depth: int = 0) -> int:
    """decodeKey is absent from documented share responses; search defensively."""
    if depth > 4:
        return 0
    if isinstance(node, dict):
        key = _coerce_key(node.get('decodeKey'))
        if key:
            return key
        for value in node.values():
            if isinstance(value, (dict, list)):
                key = _find_decode_key(value, depth + 1)
                if key:
                    return key
    elif isinstance(node, list):
        for item in node[:16]:
            key = _find_decode_key(item, depth + 1)
            if key:
                return key
    return 0


def pick_media(feed: Dict[str, Any]) -> Dict[str, Any]:
    """Select downloadable media from a share feed response.

    Returns {"kind", "urls", "decode_key", "title", "author"}.
    """
    root = _unwrap_feed(feed)
    feed_info = root.get('feedInfo') if isinstance(root.get('feedInfo'), dict) else {}
    author_info = root.get('authorInfo') if isinstance(root.get('authorInfo'), dict) else {}

    # Go: model.go:1028 shared_feed_video_url — h264, then videoUrl, then h265.
    video_url = ''
    for candidate in (
        (feed_info.get('h264VideoInfo') or {}).get('videoUrl'),
        feed_info.get('videoUrl'),
        (feed_info.get('h265VideoInfo') or {}).get('videoUrl'),
    ):
        if str(candidate or '').strip():
            video_url = str(candidate).strip()
            break

    urls: List[str] = []
    kind = 'video'
    if video_url:
        urls = [video_url]
    else:
        kind = 'image'
        for pic in (feed_info.get('picInfo') or []):
            if not isinstance(pic, dict):
                continue
            pic_url = str(pic.get('url') or '').strip()
            if pic_url:
                urls.append(pic_url)

    title = _plain_text_from_html(feed_info.get('description'))
    author = _plain_text_from_html(author_info.get('nickname'))
    if not title:
        title = author or 'wxchannels'

    return {
        'kind': kind,
        'urls': urls,
        'decode_key': _find_decode_key(root),
        'title': title,
        'author': author,
    }


def clean_video_url(video_url: str) -> str:
    """Keep only encfilekey and token. Go: yuanbao.go:250-263 CleanVideoURL."""
    try:
        parsed = urllib.parse.urlparse(video_url or '')
    except ValueError:
        return ''
    query = urllib.parse.parse_qs(parsed.query)
    filekey = (query.get('encfilekey') or [''])[0]
    token = (query.get('token') or [''])[0]
    if filekey and token:
        return (f'{parsed.scheme}://{parsed.netloc}{parsed.path}'
                f'?encfilekey={filekey}&token={token}')
    return ''


# --------------------------------------------------------------------------
# ISAAC64 (Go: decrypt.go — every op masked to 64 bits, Go uint64 wraps)
# --------------------------------------------------------------------------

class Isaac64:
    """ISAAC64 CSPRNG seeded exactly like Go's CreateISAacInst(encKey)."""

    __slots__ = ('rand_cnt', 'seed', 'mm', 'aa', 'bb', 'cc')

    def __init__(self, seed: int) -> None:
        self.rand_cnt = 255
        self.seed = [0] * 256   # Go: RandCtx64.Seed (the results array)
        self.mm = [0] * 256     # Go: RandCtx64.MM
        self.aa = 0
        self.bb = 0
        self.cc = 0
        self._init(seed & MASK64)

    def next(self) -> int:
        """Go: ISAacRandom (decrypt.go:29). Returns 0 <= x < 2**64."""
        result = self.seed[self.rand_cnt]
        if self.rand_cnt == 0:
            self._isaac64()
            self.rand_cnt = 255
        else:
            self.rand_cnt -= 1
        return result

    @staticmethod
    def _mix(v: List[int]) -> None:
        """Go: mix (decrypt.go:122). v = [a, b, c, d, e, f, g, h]."""
        a, b, c, d, e, f, g, h = v
        a = (a - e) & MASK64
        f = (f ^ (h >> 9)) & MASK64
        h = (h + a) & MASK64
        b = (b - f) & MASK64
        g = (g ^ ((a << 9) & MASK64)) & MASK64
        a = (a + b) & MASK64
        c = (c - g) & MASK64
        h = (h ^ (b >> 23)) & MASK64
        b = (b + c) & MASK64
        d = (d - h) & MASK64
        a = (a ^ ((c << 15) & MASK64)) & MASK64
        c = (c + d) & MASK64
        e = (e - a) & MASK64
        b = (b ^ (d >> 14)) & MASK64
        d = (d + e) & MASK64
        f = (f - b) & MASK64
        c = (c ^ ((e << 20) & MASK64)) & MASK64
        e = (e + f) & MASK64
        g = (g - c) & MASK64
        d = (d ^ (f >> 17)) & MASK64
        f = (f + g) & MASK64
        h = (h - d) & MASK64
        e = (e ^ ((g << 14) & MASK64)) & MASK64
        g = (g + h) & MASK64
        v[:] = [a, b, c, d, e, f, g, h]

    def _init(self, enc_key: int) -> None:
        """Go: rand64Init (decrypt.go:40)."""
        v = [GOLDEN] * 8
        self.seed[0] = enc_key

        for _ in range(4):
            self._mix(v)

        for i in range(0, 256, 8):
            for j in range(8):
                v[j] = (v[j] + self.seed[i + j]) & MASK64
            self._mix(v)
            for j in range(8):
                self.mm[i + j] = v[j]

        for i in range(0, 256, 8):
            for j in range(8):
                v[j] = (v[j] + self.mm[i + j]) & MASK64
            self._mix(v)
            for j in range(8):
                self.mm[i + j] = v[j]

        self._isaac64()

    def _isaac64(self) -> None:
        """Go: isAAC64 (decrypt.go:97)."""
        mm = self.mm
        self.cc = (self.cc + 1) & MASK64
        self.bb = (self.bb + self.cc) & MASK64
        aa = self.aa
        bb = self.bb

        for i in range(256):
            phase = i % 4
            if phase == 0:
                aa = (~(aa ^ ((aa << 21) & MASK64))) & MASK64
            elif phase == 1:
                aa = (aa ^ (aa >> 5)) & MASK64
            elif phase == 2:
                aa = (aa ^ ((aa << 12) & MASK64)) & MASK64
            else:
                aa = (aa ^ (aa >> 33)) & MASK64

            aa = (aa + mm[(i + 128) % 256]) & MASK64
            x = mm[i]
            y = (mm[(x >> 3) % 256] + aa + bb) & MASK64
            mm[i] = y
            bb = (mm[(y >> 11) % 256] + x) & MASK64
            self.seed[i] = bb

        self.aa = aa
        self.bb = bb


def keystream(key: int, length: int) -> bytes:
    """First `length` keystream bytes (big-endian per 64-bit draw)."""
    out = bytearray()
    rng = Isaac64(key)
    while len(out) < length:
        out += rng.next().to_bytes(8, 'big')
    return bytes(out[:length])


def decrypt_data(data: bytearray, key: int, enc_len: int = ENC_LEN) -> None:
    """XOR the first min(len(data), enc_len) bytes in place.

    Go: decrypt.go:149 DecryptData / reader.go:47 DecryptReader.Read. Matches
    the DecryptFile path (reader.go), which decrypts whatever is present rather
    than bailing out on files shorter than enc_len.
    """
    limit = min(len(data), max(int(enc_len), 0))
    if limit <= 0:
        return
    stream = keystream(key, limit)
    for i in range(limit):
        data[i] ^= stream[i]


def decrypt_file(path: str, key: int, enc_len: int = ENC_LEN) -> None:
    """Decrypt the head of a downloaded file in place. Go: decryptor.go:359."""
    if not key:
        return
    with open(path, 'rb') as fh:
        head = bytearray(fh.read(enc_len))
    if not head:
        return
    decrypt_data(head, key, enc_len)
    with open(path, 'r+b') as fh:
        fh.write(head)
