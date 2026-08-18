#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Article grabber - save X/Twitter posts, WeChat MP articles and Zhihu posts
as readable Markdown with locally cached (original-resolution) images.

Used by grab.py; can also be driven directly:

    python articles.py <URL> [--output DIR]
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import re
import sys
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import requests

import config

PAGE_TIMEOUT = 30
IMAGE_TIMEOUT = 30
MAX_IMAGE_WORKERS = 8

# Proxy policy - including the mainland-China direct list, which is reachable
# directly and usually slower or outright broken through an overseas proxy -
# lives in config.py so grab.py and this module cannot drift apart.
DIRECT_HOSTS = config.DIRECT_HOSTS
NO_PROXY = config.NO_PROXY

CHROME_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
             '(KHTML, like Gecko) Chrome/132.0.0.0 Safari/537.36')

# Windows WeChat client UA - mp.weixin.qq.com is picky about the UA it serves
# the full article HTML to (ported from wx_channels_download pkg/scraper/wxmp
# client.go:122 windows_wechat_clawreq_headers).
WECHAT_UA = (CHROME_UA + ' NetType/WIFI MicroMessenger/7.0.20.1781(0x6700143B) '
             'WindowsWechat(0x63090a13) UnifiedPCWindowsWechat(0xf2541022) XWEB/16467 Flue')

WXMP_REFERER = 'https://mp.weixin.qq.com/'
ZHIHU_REFERER = 'https://www.zhihu.com/'

# Per-platform Referer used when pulling images (mp.weixin.qq.com serves a
# placeholder / 403 without it).
IMAGE_REFERER = {
    'wxmp': WXMP_REFERER,
    'zhihu': ZHIHU_REFERER,
    'twitter': '',
}


class ArticleError(Exception):
    """Raised when an article cannot be fetched or has no usable body."""


@dataclass(frozen=True)
class Article:
    platform: str
    title: str
    author: str
    url: str
    published: str = ''
    # [{"kind": "h1"|"h2"|"h3"|"p"|"li"|"ol"|"quote"|"code"|"img"|"video",
    #   "text": str, "src": str}]
    blocks: list[dict] = field(default_factory=list)
    extra_notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- networking

# Resolution order lives in config.proxy(): MEDIA_GRABBER_PROXY / HTTPS_PROXY /
# HTTP_PROXY, then config.local.json, then a probe of the usual loopback ports.
# A port nobody is listening on is never used. The probe cache is shared with
# config so it can be cleared in one place.
_PROXY_CACHE: dict[str, Any] = config._PROXY_CACHE

# requests' `proxies` for one URL: domestic hosts direct, rest via proxy.
proxies_for = config.proxies_for


def _http_get(url: str, headers: dict | None = None, timeout: int = PAGE_TIMEOUT):
    """Single choke point for outbound GETs (tests stub this out)."""
    return requests.get(url, headers=headers or {}, timeout=timeout,
                        proxies=proxies_for(url), allow_redirects=True)


# ------------------------------------------------------------------ file bits

_ILLEGAL_FILENAME = re.compile(r'[\\/:*?"<>|]')
_CONTROL_CHARS = re.compile(r'[\x00-\x1f\x7f]')


def safe_filename(name: str, fallback: str = 'article', limit: int = 80) -> str:
    """Windows-safe file stem, same character class grab.py already strips."""
    cleaned = _ILLEGAL_FILENAME.sub('_', name or '')
    cleaned = _CONTROL_CHARS.sub('', cleaned)
    cleaned = re.sub(r'\s+', ' ', cleaned).strip()[:limit]
    cleaned = cleaned.strip(' .')
    return cleaned or fallback


_MAGIC_EXT = (
    (b'\xff\xd8\xff', '.jpg'),
    (b'\x89PNG\r\n\x1a\n', '.png'),
    (b'GIF8', '.gif'),
    (b'BM', '.bmp'),
    (b'\x00\x00\x01\x00', '.ico'),
)

_CTYPE_EXT = {
    'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/png': '.png',
    'image/gif': '.gif', 'image/webp': '.webp', 'image/bmp': '.bmp',
    'image/svg+xml': '.svg', 'image/avif': '.avif',
}


def _image_ext(url: str, content_type: str, data: bytes) -> str:
    """Pick an extension from magic bytes first, then Content-Type, then URL."""
    for magic, ext in _MAGIC_EXT:
        if data.startswith(magic):
            return ext
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return '.webp'
    ctype = (content_type or '').split(';')[0].strip().lower()
    if ctype in _CTYPE_EXT:
        return _CTYPE_EXT[ctype]
    suffix = Path(urllib.parse.urlsplit(url).path).suffix.lower()
    if suffix in ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.bmp', '.svg', '.avif'):
        return '.jpg' if suffix == '.jpeg' else suffix
    # mp.weixin.qq.com puts the real format in ?wx_fmt=jpeg
    fmt = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query).get('wx_fmt', [''])[0]
    if fmt:
        return '.jpg' if fmt in ('jpeg', 'jpg') else f'.{fmt}'
    return '.jpg'


# ------------------------------------------------------------------- images

def x_original_image_url(url: str) -> str:
    """Force an X/pbs.twimg.com image URL to the original size (`name=orig`)."""
    if not url:
        return url
    parts = urllib.parse.urlsplit(url)
    query = [(k, v) for k, v in
             urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if k != 'name']
    query.append(('name', 'orig'))
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path,
                                    urllib.parse.urlencode(query), parts.fragment))


def _fetch_image(src: str, assets_dir: Path, stem: str, referer: str) -> str:
    headers = {'User-Agent': CHROME_UA, 'Accept': 'image/avif,image/webp,image/*,*/*;q=0.8'}
    if referer:
        headers['Referer'] = referer
    resp = _http_get(src, headers=headers, timeout=IMAGE_TIMEOUT)
    resp.raise_for_status()
    data = resp.content
    if not data:
        raise ArticleError(f'empty image body: {src}')
    ext = _image_ext(src, resp.headers.get('Content-Type', ''), data)
    path = assets_dir / f'{stem}{ext}'
    path.write_bytes(data)
    return f'{assets_dir.name}/{path.name}'


def localize_images(srcs: list[str], assets_dir: Path, referer: str = '',
                    max_workers: int = MAX_IMAGE_WORKERS) -> dict[str, str]:
    """Download images concurrently. Returns {remote url: relative local path}.

    A failed image maps to '' instead of raising, so one dead image never kills
    a whole article - the caller keeps the remote URL in the Markdown.
    """
    unique = list(dict.fromkeys(s for s in srcs if s))
    if not unique:
        return {}
    assets_dir = Path(assets_dir)
    assets_dir.mkdir(parents=True, exist_ok=True)
    workers = max(1, min(max_workers, MAX_IMAGE_WORKERS, len(unique)))
    results: dict[str, str] = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(_fetch_image, src, assets_dir, f'img_{i + 1:03d}', referer): src
                   for i, src in enumerate(unique)}
        for future in concurrent.futures.as_completed(futures):
            src = futures[future]
            try:
                results[src] = future.result()
            except Exception as exc:
                print(f"  Image failed ({type(exc).__name__}): {src[:100]}")
                results[src] = ''
    return results


# ----------------------------------------------------------------- rendering

_LIST_KINDS = ('li', 'ol')
_HEADING_PREFIX = {'h1': '# ', 'h2': '## ', 'h3': '### '}


def _render_block(block: dict, images: dict[str, str], ol_index: int) -> str:
    kind = block.get('kind', 'p')
    text = (block.get('text') or '').rstrip()
    src = block.get('src') or ''
    if kind == 'img':
        target = images.get(src) or src
        return f'![{text}]({target})'
    if kind == 'video':
        label = text or 'video'
        return f'[{label}]({src})'
    if kind in _HEADING_PREFIX:
        return _HEADING_PREFIX[kind] + text if text else ''
    if kind == 'li':
        return f'- {text}'
    if kind == 'ol':
        return f'{ol_index}. {text}'
    if kind == 'quote':
        return '\n'.join(f'> {line}' for line in text.splitlines()) if text else ''
    if kind == 'code':
        return f'```\n{block.get("text") or ""}\n```'
    return text


def render_markdown(article: Article, assets_dir: Path, referer: str = '') -> str:
    """Render an Article to Markdown, downloading its images into assets_dir."""
    referer = referer or IMAGE_REFERER.get(article.platform, '')
    srcs = [b['src'] for b in article.blocks
            if b.get('kind') == 'img' and b.get('src')]
    images = localize_images(srcs, assets_dir, referer) if srcs else {}

    head = [f'# {article.title}'.rstrip(), '']
    meta = []
    if article.author:
        meta.append(f'- Author: {article.author}')
    if article.published:
        meta.append(f'- Published: {article.published}')
    if article.url:
        meta.append(f'- Source: {article.url}')
    if meta:
        head += meta + ['']
    head += ['---', '']

    body: list[str] = []
    ol_index = 0
    prev_kind = ''
    for block in article.blocks:
        kind = block.get('kind', 'p')
        ol_index = ol_index + 1 if kind == 'ol' else 0
        rendered = _render_block(block, images, ol_index)
        if not rendered:
            continue
        if body:
            # keep consecutive list items tight so Markdown renders one list
            if not (kind in _LIST_KINDS and prev_kind in _LIST_KINDS):
                body.append('')
        body.append(rendered)
        prev_kind = kind

    tail: list[str] = []
    if article.extra_notes:
        tail += ['', '---', '', '## Notes', '']
        tail += [f'- {note}' for note in article.extra_notes]

    failed = [src for src in srcs if not images.get(src)]
    if failed:
        tail += ['', '## Images that could not be downloaded', '']
        tail += [f'- {src}' for src in failed]

    return '\n'.join(head + body + tail).rstrip() + '\n'


def has_video(article: Article) -> bool:
    return any(b.get('kind') == 'video' for b in article.blocks)


# ------------------------------------------------------------------- twitter

FXTWITTER_API = 'https://api.fxtwitter.com/status/{}'

# Draft.js block types used by X Articles (tweet.article.content.blocks[].type)
_X_BLOCK_KIND = {
    'unstyled': 'p',
    'paragraph': 'p',
    'header-one': 'h1',
    'header-two': 'h2',
    'header-three': 'h3',
    'header-four': 'h3',
    'unordered-list-item': 'li',
    'ordered-list-item': 'ol',
    'blockquote': 'quote',
    'code-block': 'code',
}


def _tweet_id(url: str) -> str:
    match = re.search(r'/status(?:es)?/(\d+)', url)
    if not match:
        raise ArticleError(f'not an X/Twitter status URL: {url}')
    return match.group(1)


def _x_entity_map(article_data: dict) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for entry in article_data.get('content', {}).get('entityMap') or []:
        key = str(entry.get('key', ''))
        if key:
            out[key] = entry.get('value') or {}
    return out


def _x_media_index(article_data: dict) -> dict[str, str]:
    """media_id/media_key/id -> original image URL from article.media_entities."""
    index: dict[str, str] = {}
    for media in article_data.get('media_entities') or []:
        info = media.get('media_info') or {}
        src = info.get('original_img_url') or ''
        if not src:
            continue
        for key in ('media_id', 'media_key', 'id'):
            value = media.get(key)
            if value:
                index[str(value)] = src
    return index


def _x_apply_inline_markdown(text: str, ranges: list[dict], entities: dict[str, dict]) -> str:
    """Splice MARKDOWN entities (links, emphasis) back into the block text."""
    edits = []
    for rng in ranges or []:
        value = entities.get(str(rng.get('key', '')))
        if not value or value.get('type') != 'MARKDOWN':
            continue
        markdown = (value.get('data') or {}).get('markdown')
        if not markdown:
            continue
        offset, length = int(rng.get('offset', 0)), int(rng.get('length', 0))
        edits.append((offset, length, markdown))
    for offset, length, markdown in sorted(edits, key=lambda e: e[0], reverse=True):
        text = text[:offset] + markdown + text[offset + length:]
    return text


def _x_article_blocks(article_data: dict) -> list[dict]:
    entities = _x_entity_map(article_data)
    media_index = _x_media_index(article_data)
    blocks: list[dict] = []
    for raw in article_data.get('content', {}).get('blocks') or []:
        btype = raw.get('type') or 'unstyled'
        text = raw.get('text') or ''
        ranges = raw.get('entityRanges') or []

        media_src = ''
        tweet_ref = ''
        for rng in ranges:
            value = entities.get(str(rng.get('key', '')))
            if not value:
                continue
            data = value.get('data') or {}
            if value.get('type') == 'MEDIA':
                for item in data.get('mediaItems') or []:
                    media_src = media_index.get(str(item.get('mediaId', ''))) or media_src
            elif value.get('type') == 'TWEET' and data.get('tweetId'):
                tweet_ref = f'https://x.com/i/status/{data["tweetId"]}'

        if media_src:
            blocks.append({'kind': 'img', 'text': text.strip(), 'src': x_original_image_url(media_src)})
            continue
        if tweet_ref:
            blocks.append({'kind': 'p', 'text': tweet_ref, 'src': ''})
            continue

        text = _x_apply_inline_markdown(text, ranges, entities)
        if not text.strip():
            continue  # Draft.js uses empty unstyled blocks as spacers
        blocks.append({'kind': _X_BLOCK_KIND.get(btype, 'p'), 'text': text, 'src': ''})
    return blocks


def _x_media_blocks(tweet: dict) -> tuple[list[dict], list[str]]:
    media = tweet.get('media') or {}
    blocks: list[dict] = []
    notes: list[str] = []
    for photo in media.get('photos') or []:
        src = photo.get('url') or ''
        if src:
            blocks.append({'kind': 'img', 'text': photo.get('altText') or '',
                           'src': x_original_image_url(src)})
    for video in media.get('videos') or []:
        src = video.get('url') or ''
        if src:
            blocks.append({'kind': 'video',
                           'text': f'video ({video.get("type", "video")})', 'src': src})
    external = media.get('external') or {}
    if external.get('url'):
        notes.append(f'External media: {external["url"]}')
    return blocks, notes


def _x_author(tweet: dict) -> str:
    author = tweet.get('author') or {}
    name = author.get('name') or ''
    handle = author.get('screen_name') or ''
    if name and handle:
        return f'{name} (@{handle})'
    return name or (f'@{handle}' if handle else '')


def _fetch_twitter(url: str) -> Article:
    tweet_id = _tweet_id(url)
    resp = _http_get(FXTWITTER_API.format(tweet_id),
                     headers={'User-Agent': 'media-grabber/1.0', 'Accept': 'application/json'})
    if resp.status_code != 200:
        raise ArticleError(f'fxtwitter returned HTTP {resp.status_code} for status {tweet_id}')
    try:
        payload = resp.json()
    except ValueError as exc:
        raise ArticleError(f'fxtwitter returned non-JSON for status {tweet_id}') from exc
    if payload.get('code') != 200 or not payload.get('tweet'):
        raise ArticleError(f'fxtwitter: {payload.get("message") or "no tweet in response"}')

    tweet = payload['tweet']
    text = tweet.get('text') or ''
    notes: list[str] = []
    blocks: list[dict] = []

    article_data = tweet.get('article') or {}
    if article_data.get('content'):
        title = (article_data.get('title') or '').strip() or f'X Article {tweet_id}'
        blocks = _x_article_blocks(article_data)
        cover = ((article_data.get('cover_media') or {}).get('media_info') or {}).get('original_img_url')
        if cover:
            blocks.insert(0, {'kind': 'img', 'text': 'cover', 'src': x_original_image_url(cover)})
    else:
        title = re.sub(r'\s+', ' ', text).strip()[:70] or f'Tweet {tweet_id}'
        for para in re.split(r'\n{2,}', text):
            para = para.strip()
            if para:
                blocks.append({'kind': 'p', 'text': para, 'src': ''})

    media_blocks, media_notes = _x_media_blocks(tweet)
    blocks += media_blocks
    notes += media_notes

    replying_to = tweet.get('replying_to')
    if replying_to:
        handle = replying_to.get('screen_name') if isinstance(replying_to, dict) else replying_to
        notes.append(f'Reply to @{handle} - fxtwitter exposes no thread/conversation array, '
                     f'so only this post was saved')

    quote = tweet.get('quote') or {}
    if quote.get('text') or quote.get('url'):
        notes.append(f'Quoted post by {_x_author(quote) or "unknown"}: '
                     f'{re.sub(chr(10), " ", quote.get("text") or "")} ({quote.get("url") or ""})')
        for photo in (quote.get('media') or {}).get('photos') or []:
            if photo.get('url'):
                blocks.append({'kind': 'img', 'text': 'quoted image',
                               'src': x_original_image_url(photo['url'])})

    if not blocks:
        raise ArticleError(f'X post {tweet_id} has no text or media to save')

    return Article(platform='twitter', title=title, author=_x_author(tweet),
                   url=tweet.get('url') or url, published=tweet.get('created_at') or '',
                   blocks=blocks, extra_notes=notes)


# ------------------------------------------------------------- html -> blocks

_INLINE_WRAP = {'strong': '**', 'b': '**', 'em': '*', 'i': '*', 'code': '`'}
_HEADING_TAGS = {'h1': 'h1', 'h2': 'h2', 'h3': 'h3', 'h4': 'h3', 'h5': 'h3', 'h6': 'h3'}
_SKIP_TAGS = {'script', 'style', 'noscript', 'svg', 'iframe', 'video', 'audio', 'source'}
# tags that force the walker to recurse instead of flattening to one paragraph
_BLOCK_TAGS = {'p', 'div', 'section', 'article', 'header', 'footer', 'main', 'aside',
               'blockquote', 'pre', 'ul', 'ol', 'li', 'table', 'thead', 'tbody', 'tr',
               'td', 'th', 'figure', 'figcaption', 'hr', 'img',
               'h1', 'h2', 'h3', 'h4', 'h5', 'h6'}
_BLOCK_TAG_LIST = sorted(_BLOCK_TAGS)

_IMG_ATTRS = ('data-src', 'data-original', 'data-actualsrc', 'data-backsrc', 'src')


def _inline_text(node) -> str:
    """Flatten inline markup to Markdown so links and emphasis survive."""
    from bs4 import NavigableString, Tag

    out: list[str] = []
    for child in node.children:
        if isinstance(child, NavigableString):
            out.append(str(child))
            continue
        if not isinstance(child, Tag):
            continue
        name = child.name.lower()
        if name in _SKIP_TAGS or name == 'img':
            continue
        if name == 'br':
            out.append('\n')
            continue
        inner = _inline_text(child)
        if name == 'a':
            href = (child.get('href') or '').strip()
            text = inner.strip()
            if href and text and not href.lower().startswith('javascript:'):
                out.append(f'[{text}]({href})')
            else:
                out.append(inner)
        elif name in _INLINE_WRAP and inner.strip():
            wrap = _INLINE_WRAP[name]
            out.append(f'{wrap}{inner.strip()}{wrap}')
        else:
            out.append(inner)
    return ''.join(out)


def _clean_lines(text: str) -> list[str]:
    lines = []
    for line in (text or '').replace(' ', ' ').splitlines():
        line = re.sub(r'[ \t]+', ' ', line).strip()
        if line:
            lines.append(line)
    return lines


def _img_src(tag, base_url: str) -> str:
    for attr in _IMG_ATTRS:
        value = (tag.get(attr) or '').strip()
        if value and not value.startswith('data:'):
            return urllib.parse.urljoin(base_url, value)
    return ''


def dom_blocks(root, base_url: str = '') -> list[dict]:
    """Turn an article body element into Article.blocks.

    Images are read from lazy-load attributes (`data-src`) before `src`, which
    on mp.weixin.qq.com is a 1px placeholder.
    """
    from bs4 import NavigableString, Tag

    blocks: list[dict] = []

    def emit(text: str, kind: str = 'p') -> None:
        if kind == 'quote':
            lines = _clean_lines(text)
            if lines:
                blocks.append({'kind': 'quote', 'text': '\n'.join(lines), 'src': ''})
            return
        for line in _clean_lines(text):
            blocks.append({'kind': kind, 'text': line, 'src': ''})

    def emit_images(node) -> None:
        for tag in node.find_all('img'):
            src = _img_src(tag, base_url)
            if src:
                blocks.append({'kind': 'img', 'text': (tag.get('alt') or '').strip(), 'src': src})

    def walk(node) -> None:
        for child in node.children:
            if isinstance(child, NavigableString):
                emit(str(child))
                continue
            if not isinstance(child, Tag):
                continue
            name = child.name.lower()
            if name in _SKIP_TAGS:
                continue
            if name == 'img':
                src = _img_src(child, base_url)
                if src:
                    blocks.append({'kind': 'img', 'text': (child.get('alt') or '').strip(),
                                   'src': src})
                continue
            if name in ('br', 'hr'):
                continue
            if name in _HEADING_TAGS:
                emit(_inline_text(child), _HEADING_TAGS[name])
                emit_images(child)
                continue
            if name == 'blockquote':
                emit(_inline_text(child), 'quote')
                emit_images(child)
                continue
            if name == 'pre':
                code = child.get_text('\n').strip('\n')
                if code.strip():
                    blocks.append({'kind': 'code', 'text': code, 'src': ''})
                continue
            if name == 'li':
                kind = 'ol' if (child.parent is not None
                                and child.parent.name.lower() == 'ol') else 'li'
                emit(_inline_text(child), kind)
                emit_images(child)
                continue
            if child.find(_BLOCK_TAG_LIST) is not None:
                walk(child)
            else:
                emit(_inline_text(child))

    walk(root)
    return blocks


# ------------------------------------------------------- wechat mp (公众号)

_WX_BLOCKED_MARKERS = (
    '当前环境异常', '完成验证后即可继续访问', '该内容已被发布者删除',
    '此内容因违规无法查看', '该公众号已迁移', '参数错误', '此帐号已被屏蔽',
)


def _readable_time(value: str) -> str:
    """Unix seconds -> 'YYYY-MM-DD HH:MM'; anything else passes through."""
    if re.fullmatch(r'\d{10}', value or ''):
        import datetime
        return datetime.datetime.fromtimestamp(int(value)).strftime('%Y-%m-%d %H:%M')
    return value


def _first_text(soup, selectors: tuple[str, ...]) -> str:
    for selector in selectors:
        node = soup.select_one(selector)
        if node is None:
            continue
        if node.name == 'meta':
            value = (node.get('content') or '').strip()
        else:
            value = node.get_text(' ', strip=True)
        if value:
            return re.sub(r'\s+', ' ', value).strip()
    return ''


def _fetch_wxmp(url: str) -> Article:
    from bs4 import BeautifulSoup

    headers = {
        'User-Agent': WECHAT_UA,
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Referer': WXMP_REFERER,
    }
    resp = _http_get(url, headers=headers)
    if resp.status_code != 200:
        raise ArticleError(f'mp.weixin.qq.com returned HTTP {resp.status_code}')
    soup = BeautifulSoup(resp.content, 'lxml')

    page_text = soup.get_text(' ', strip=True)[:4000]
    body = soup.select_one('#js_content') or soup.select_one('.rich_media_content')
    if body is None:
        for marker in _WX_BLOCKED_MARKERS:
            if marker in page_text:
                raise ArticleError(f'WeChat refused this article ({marker}); '
                                   f'open it in WeChat once, or the post may be deleted')
        raise ArticleError('no #js_content / .rich_media_content in the WeChat page')

    blocks = dom_blocks(body, url)
    if not blocks:
        raise ArticleError('WeChat article body is empty (login-walled or deleted?)')

    title = _first_text(soup, ('#activity-name', 'h1.rich_media_title',
                               'meta[property="og:title"]', 'title'))
    author = _first_text(soup, ('#js_name', 'meta[name="author"]',
                                '.rich_media_meta_nickname', '.profile_nickname'))
    published = _first_text(soup, ('#publish_time', 'em#publish_time',
                                   'meta[property="article:published_time"]'))
    if not published:
        match = re.search(r"var\s+(?:oriCreateTime|createTime|ct)\s*=\s*[\"']([^\"']+)[\"']",
                          resp.text)
        if match:
            published = _readable_time(match.group(1).strip())

    return Article(platform='wxmp', title=title or 'WeChat article', author=author,
                   url=url, published=published, blocks=blocks, extra_notes=[])


# ----------------------------------------------------------------- zhihu 知乎

ZHIHU_HEADERS = {
    'User-Agent': CHROME_UA,
    'Accept': ('text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,'
               'image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7'),
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Cache-Control': 'no-cache',
    'Pragma': 'no-cache',
    'Sec-Fetch-Dest': 'document',
    'Sec-Fetch-Mode': 'navigate',
    'Sec-Fetch-Site': 'same-origin',
    'Sec-Fetch-User': '?1',
    'Upgrade-Insecure-Requests': '1',
    # No Referer here on purpose. Zhihu's appview entry point returns 403 when a
    # Referer is present and 200 when it is absent - bisected header-by-header
    # against a live article with a logged-in cookie. ZHIHU_REFERER is still used
    # for IMAGE requests (zhimg hotlink protection), just not for the page fetch.
}


def _firefox_cookie(domain: str) -> str:
    """Reuse grab.py's Firefox cookie helper when it is already loaded."""
    for name in ('grab', '__main__'):
        module = sys.modules.get(name)
        helper = getattr(module, 'get_firefox_cookie_string', None) if module else None
        if callable(helper):
            try:
                return helper(domain) or ''
            except Exception:
                return ''
    try:
        import browser_cookie3
        jar = browser_cookie3.firefox(domain_name=domain.lstrip('.'))
        return '; '.join(f'{c.name}={c.value}' for c in jar)
    except Exception:
        return ''


def _zhihu_candidates(url: str) -> tuple[str, str, list[str]]:
    """Return (kind, id, candidate URLs) for a Zhihu article or answer link."""
    answer = re.search(r'zhihu\.com/(?:question/(\d+)/)?answer/(\d+)', url)
    if answer:
        answer_id = answer.group(2)
        canonical = (f'https://www.zhihu.com/question/{answer.group(1)}/answer/{answer_id}'
                     if answer.group(1) else f'https://www.zhihu.com/answer/{answer_id}')
        return 'answer', answer_id, [
            canonical,
            f'https://www.zhihu.com/answer/{answer_id}',
            f'https://www.zhihu.com/api/v4/answers/{answer_id}?include=content',
        ]
    article = re.search(r'zhihu\.com/p/(\d+)', url)
    if article:
        article_id = article.group(1)
        return 'article', article_id, [
            f'https://www.zhihu.com/appview/p/{article_id}',
            f'https://zhuanlan.zhihu.com/p/{article_id}',
            f'https://www.zhihu.com/api/v4/articles/{article_id}?include=content',
        ]
    raise ArticleError(f'unsupported Zhihu URL (need /p/<id> or /answer/<id>): {url}')


def _zhihu_initial_data(html: bytes):
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html, 'lxml')
    node = soup.select_one('script#js-initialData')
    data = None
    if node is not None and node.string:
        try:
            data = json.loads(node.string)
        except ValueError:
            data = None
    return soup, data


def _zhihu_entity(data: dict, kind: str, entity_id: str) -> dict:
    """Pull the article/answer record out of js-initialData."""
    if not isinstance(data, dict):
        return {}
    state = data.get('initialState') or {}
    entities = state.get('entities') or {}
    bucket = entities.get('articles' if kind == 'article' else 'answers') or {}
    record = bucket.get(entity_id) or bucket.get(str(entity_id))
    if record:
        return record
    for value in bucket.values():
        if isinstance(value, dict) and value.get('content'):
            return value
    # appview pages keep the post outside `entities`
    for key in ('post', 'articles', 'answers'):
        candidate = state.get(key)
        if isinstance(candidate, dict) and candidate.get('content'):
            return candidate
    return {}


def _zhihu_author(record: dict) -> str:
    author = record.get('author')
    if isinstance(author, dict):
        return (author.get('name') or '').strip()
    if isinstance(author, str):
        return author.strip()
    return ''



def _clean_zhihu_title(title: str) -> str:
    """Drop Zhihu's generic site title and trim its " - 知乎" suffix."""
    text = (title or '').strip()
    if not text:
        return ''
    if re.fullmatch(r'\s*知乎\s*(?:[-–—|]\s*知乎\s*)*', text):
        return ''
    return re.sub(r'\s*[-–—|]\s*知乎\s*$', '', text).strip()

def _fetch_zhihu(url: str) -> Article:
    kind, entity_id, candidates = _zhihu_candidates(url)
    headers = dict(ZHIHU_HEADERS)
    cookie = _firefox_cookie('.zhihu.com')
    if cookie:
        headers['Cookie'] = cookie

    problems: list[str] = []
    for candidate in candidates:
        try:
            resp = _http_get(candidate, headers=headers)
        except Exception as exc:
            problems.append(f'{candidate} -> {type(exc).__name__}')
            continue
        if resp.status_code != 200:
            problems.append(f'{candidate} -> HTTP {resp.status_code}')
            continue

        record: dict = {}
        soup = None
        if 'json' in (resp.headers.get('Content-Type') or '').lower():
            try:
                record = resp.json()
            except ValueError:
                problems.append(f'{candidate} -> non-JSON body')
                continue
        else:
            soup, data = _zhihu_initial_data(resp.content)
            if data:
                record = _zhihu_entity(data, kind, entity_id)

        body_html = record.get('content') or ''
        if not body_html and soup is not None:
            node = (soup.select_one('.Post-RichText') or soup.select_one('.RichContent-inner')
                    or soup.select_one('.RichText'))
            if node is not None:
                body_html = str(node)

        if not body_html:
            problems.append(f'{candidate} -> no article body in response')
            continue

        from bs4 import BeautifulSoup
        blocks = dom_blocks(BeautifulSoup(body_html, 'lxml'), candidate)
        if not blocks:
            problems.append(f'{candidate} -> empty body')
            continue

        title = _clean_zhihu_title((record.get('title') or '').strip())
        if not title and soup is not None:
            # Bare 'h1' matters: appview pages carry the real article title in a
            # plain <h1>, while <title> is the generic "知乎 - 知乎" site title. Without
            # it every article saved as the same filename and overwrote the last.
            title = _clean_zhihu_title(_first_text(
                soup, ('h1.Post-Title', 'h1.QuestionHeader-title', 'h1',
                       'meta[property="og:title"]', 'title')))
        published = record.get('created') or record.get('created_time') or ''
        return Article(platform='zhihu',
                       title=title or f'Zhihu {kind} {entity_id}',
                       author=_zhihu_author(record), url=url,
                       published=_readable_time(str(published)) if published else '',
                       blocks=blocks, extra_notes=[])

    raise ArticleError(
        'Zhihu refused every anonymous entry point for this ' + kind + '. '
        'Tried: ' + '; '.join(problems) + '. '
        'This post likely needs a logged-in session - sign in to zhihu.com in Firefox '
        'and retry (media-grabber reuses Firefox cookies). '
        'The zse-ck/x-zse-96 signature path is deliberately not implemented.')


# ------------------------------------------------------------------ dispatch

FETCHERS: dict[str, Callable[[str], Article]] = {
    'twitter': _fetch_twitter,
    'wxmp': _fetch_wxmp,
    'zhihu': _fetch_zhihu,
}


def fetch(url: str, platform: str) -> Article:
    fetcher = FETCHERS.get(platform)
    if fetcher is None:
        raise ArticleError(f'no article fetcher for platform {platform!r}')
    return fetcher(url)


def save(url: str, platform: str, output_dir: Path) -> tuple[Path, list[Path], Article]:
    """Fetch + render + write. Returns (markdown path, image paths, article)."""
    article = fetch(url, platform)
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    # no spaces: the folder name goes into Markdown image links verbatim
    stem = f"{safe_filename(article.title).replace(' ', '_')}_[{platform}]"
    assets_dir = output_dir / f'{stem}_files'
    text = render_markdown(article, assets_dir)
    md_path = output_dir / f'{stem}.md'
    md_path.write_text(text, encoding='utf-8')
    images = sorted(p for p in assets_dir.glob('*') if p.is_file()) if assets_dir.exists() else []
    return md_path, images, article


def main() -> None:
    parser = argparse.ArgumentParser(description='Save an article/post as Markdown')
    parser.add_argument('url')
    parser.add_argument('--output', '-o', default='.')
    parser.add_argument('--platform', '-p', default='')
    args = parser.parse_args()

    platform = args.platform
    if not platform:
        here = str(Path(__file__).parent)
        if here not in sys.path:
            sys.path.insert(0, here)
        import grab
        platform = grab.detect_platform(args.url)
    try:
        md_path, images, _ = save(args.url, platform, Path(args.output))
    except ArticleError as exc:
        print(f'FAILED: {exc}')
        sys.exit(1)
    print(f'Saved: {md_path} ({len(images)} images)')


if __name__ == '__main__':
    main()
