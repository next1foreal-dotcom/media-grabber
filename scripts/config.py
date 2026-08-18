#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared configuration for media-grabber: proxy, credentials, identity headers.

Nothing machine-specific and nothing secret is hardcoded in this project. Every
value here comes from the environment, from the (git-ignored) config.local.json
sitting next to this project, or from probing the local machine - in that order.

    proxy()                    -> proxy URL for overseas requests, or None
    proxies_for(url)           -> requests' `proxies=` argument for one URL
    detect_proxy()             -> a loopback port that is actually accepting
    spotify_creds()            -> (client_id, client_secret) or None
    wx_identity()              -> WeChat Channels identity headers
    firefox_cookie_count(dom)  -> how many cookies Firefox stored for a domain
"""

from __future__ import annotations

import json
import os
import socket
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = PROJECT_ROOT / 'config.local.json'


# --------------------------------------------------------------------- proxy

PROXY_ENV_VARS = ('MEDIA_GRABBER_PROXY', 'HTTPS_PROXY', 'https_proxy',
                  'HTTP_PROXY', 'http_proxy')

# Ports local proxy clients commonly listen on. Order is priority: the first
# one actually accepting a connection wins. A port nobody is listening on is
# never returned - a dead proxy fails every single request, which looks like a
# broken tool rather than a missing proxy.
PROXY_CANDIDATE_PORTS = (10808, 7890, 7897, 10809, 1080, 8080)
PROBE_TIMEOUT = 1.0

# Mainland-China hosts: reachable directly, and usually slower or outright
# broken through an overseas proxy.
DIRECT_HOSTS = ('weixin.qq.com', 'qpic.cn', 'qlogo.cn', 'zhihu.com', 'zhimg.com')

# requests treats a None proxy per scheme as "go direct". An empty dict would
# instead let requests fall back to the HTTP(S)_PROXY environment variables,
# which is exactly what the direct-host list exists to prevent.
NO_PROXY = {'http': None, 'https': None}

# Only the *probe* result is cached - the environment is re-read every call, so
# exporting MEDIA_GRABBER_PROXY takes effect without restarting anything.
_PROXY_CACHE: dict[str, Any] = {}


def reset_cache() -> None:
    """Forget the probed proxy (called after the config file changes)."""
    _PROXY_CACHE.clear()


def _local_config() -> dict:
    """config.local.json, or {} if it is absent or unreadable."""
    try:
        data = json.loads(CONFIG_FILE.read_text(encoding='utf-8'))
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _env_proxy_with_source() -> tuple[str, str]:
    for name in PROXY_ENV_VARS:
        value = (os.environ.get(name) or '').strip()
        if value:
            return value, name
    return '', ''


def _env_proxy() -> str:
    return _env_proxy_with_source()[0]


def configured_proxy() -> tuple[str, str]:
    """The explicitly configured proxy and where it came from, or ('', '').

    "Explicit" means the user set it - environment first, then config.local.json.
    A probed port is deliberately not included: setup needs to tell the two
    apart to know whether there is anything to offer to save.
    """
    value, source = _env_proxy_with_source()
    if value:
        return value, source
    saved = str(_local_config().get('proxy') or '').strip()
    return (saved, CONFIG_FILE.name) if saved else ('', '')


def proxy_is_up(url: str, timeout: float = PROBE_TIMEOUT) -> bool:
    """True only if something is accepting connections at that proxy's port."""
    parts = urllib.parse.urlsplit(url if '://' in url else 'http://' + url)
    host, port = parts.hostname, parts.port
    if not host or not port:
        return False
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def _port_is_open(port: int, timeout: float = PROBE_TIMEOUT) -> bool:
    """True only if something on the loopback interface accepts a connection."""
    return proxy_is_up(f'http://127.0.0.1:{port}', timeout)


def detect_proxy(candidates: Iterable[int] = PROXY_CANDIDATE_PORTS,
                 timeout: float = PROBE_TIMEOUT) -> str | None:
    """Highest-priority candidate port that is really listening, else None.

    Probes run in parallel so a machine with no proxy at all waits `timeout`
    once, not once per candidate.
    """
    ports = list(candidates)
    if not ports:
        return None
    pool = ThreadPoolExecutor(max_workers=len(ports))
    try:
        probes = [(port, pool.submit(_port_is_open, port, timeout))
                  for port in ports]
        for port, probe in probes:
            if probe.result():
                return f'http://127.0.0.1:{port}'
    finally:
        pool.shutdown(wait=False)
    return None


def _resolve_proxy() -> str:
    """Saved proxy, else a probed one, else '' meaning a direct connection."""
    saved = str(_local_config().get('proxy') or '').strip()
    if saved:
        return saved
    return detect_proxy() or ''


def proxy() -> str | None:
    """Proxy URL for overseas requests, or None for a direct connection."""
    value = _env_proxy()
    if value:
        return value
    if 'proxy' not in _PROXY_CACHE:
        _PROXY_CACHE['proxy'] = _resolve_proxy()
    return _PROXY_CACHE['proxy'] or None


def proxies_for(url: str) -> dict:
    """requests' `proxies` for one URL: domestic hosts direct, rest via proxy."""
    host = (urllib.parse.urlsplit(url).hostname or '').lower()
    if any(host == d or host.endswith('.' + d) for d in DIRECT_HOSTS):
        return NO_PROXY
    value = proxy()
    return {'http': value, 'https': value} if value else NO_PROXY


def save_proxy(value: str) -> Path:
    """Pin a proxy URL in config.local.json (never outside the project)."""
    data = _local_config()
    data['proxy'] = value
    CONFIG_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False) + '\n',
                           encoding='utf-8')
    reset_cache()
    return CONFIG_FILE


# ------------------------------------------------------------------- spotify

def spotify_creds() -> tuple[str, str] | None:
    """Spotify API credentials from the environment, or None if unset.

    None means "do not pass --client-id/--client-secret to spotdl at all" so it
    falls back to its own defaults. Credentials never live in this repository.
    Get your own at https://developer.spotify.com/dashboard.
    """
    client_id = (os.environ.get('SPOTIFY_CLIENT_ID') or '').strip()
    client_secret = (os.environ.get('SPOTIFY_CLIENT_SECRET') or '').strip()
    if client_id and client_secret:
        return client_id, client_secret
    return None


# -------------------------------------------------------- WeChat Channels id

# These are NOT credentials of ours and NOT secrets: they are the fixed device
# identifiers published in the upstream open-source project
# ltaoo/wx_channels_download (pkg/scraper/wxchannels/yuanbao.go:125-133), i.e.
# that author's browser fingerprint. The endpoint checks them for shape, so we
# keep them working by default instead of randomising values we cannot verify
# without a yuanbao login. Override any of them with the WXCHANNELS_* variables
# below to use your own.
WX_IDENTITY_DEFAULTS = {
    't-userid': 'b9575f6b0a8c4a55a08096904a5ef20a',
    'x-device-id': '1921b001708100d7fa31002b9646bd0cc15a3e2e1f',
    'x-hy92': 'e963067ffa31002b9646bd0c03000008b1951a',
    'x-hy93': '1921b001708100d7fa31002b9646bd0cc15a3e2e1f',
    'x-id': 'b9575f6b0a8c4a55a08096904a5ef20a',
}

WX_IDENTITY_ENV = {
    't-userid': 'WXCHANNELS_T_USERID',
    'x-device-id': 'WXCHANNELS_DEVICE_ID',
    'x-hy92': 'WXCHANNELS_HY92',
    'x-hy93': 'WXCHANNELS_HY93',
    'x-id': 'WXCHANNELS_XID',
}


def wx_identity() -> dict[str, str]:
    """Identity headers for the yuanbao parse endpoint, environment first."""
    identity = {}
    for header, default in WX_IDENTITY_DEFAULTS.items():
        override = (os.environ.get(WX_IDENTITY_ENV[header]) or '').strip()
        identity[header] = override or default
    return identity


# ------------------------------------------------------------------- cookies

def firefox_cookie_count(domain: str) -> int:
    """How many cookies Firefox stored for a domain. Never returns the values.

    0 also covers "Firefox is running and holding the database open" - the
    caller cannot tell those apart, and neither can we without reading it.
    """
    try:
        import browser_cookie3
        return sum(1 for _ in browser_cookie3.firefox(domain_name=domain))
    except Exception:
        return 0
