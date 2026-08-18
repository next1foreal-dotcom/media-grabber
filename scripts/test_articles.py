#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline tests for articles.py - no real network calls are made.

    python scripts/test_articles.py
    python -m pytest scripts/test_articles.py -q
"""

import sys
import tempfile
import unittest
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import articles


# ------------------------------------------------------------------ stubbing

class FakeResponse:
    def __init__(self, status_code=200, content=b'', json_data=None, headers=None):
        self.status_code = status_code
        self.content = content
        self._json = json_data
        self.headers = headers or {}

    @property
    def text(self):
        return self.content.decode('utf-8', errors='replace')

    def json(self):
        if self._json is None:
            raise ValueError('no json')
        return self._json

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f'HTTP {self.status_code}')


@contextmanager
def patched_http(handler):
    """Replace articles._http_get; record every (url, headers) pair."""
    calls = []

    def fake_get(url, headers=None, timeout=None):
        calls.append((url, dict(headers or {})))
        return handler(url, headers or {})

    original_get = articles._http_get
    original_cookie = articles._firefox_cookie
    articles._http_get = fake_get
    articles._firefox_cookie = lambda domain: ''
    try:
        yield calls
    finally:
        articles._http_get = original_get
        articles._firefox_cookie = original_cookie


PNG_BYTES = (b'\x89PNG\r\n\x1a\n' + b'\x00' * 32)
JPEG_BYTES = (b'\xff\xd8\xff\xe0' + b'\x00' * 32)


def body_lines(markdown):
    """Markdown lines after the `---` metadata separator."""
    lines = markdown.splitlines()
    return lines[lines.index('---') + 2:]


# --------------------------------------------------------- X image URL rules

class TestXOriginalImageUrl(unittest.TestCase):
    def test_small_becomes_orig(self):
        got = articles.x_original_image_url(
            'https://pbs.twimg.com/media/ABC123.jpg?format=jpg&name=small')
        self.assertEqual(got, 'https://pbs.twimg.com/media/ABC123.jpg?format=jpg&name=orig')

    def test_orig_stays_orig(self):
        url = 'https://pbs.twimg.com/media/ABC123.jpg?format=jpg&name=orig'
        self.assertEqual(articles.x_original_image_url(url), url)

    def test_missing_name_param_is_added_without_losing_others(self):
        got = articles.x_original_image_url(
            'https://pbs.twimg.com/media/ABC123.jpg?format=png')
        self.assertIn('format=png', got)
        self.assertIn('name=orig', got)
        self.assertTrue(got.startswith('https://pbs.twimg.com/media/ABC123.jpg?'))


# ---------------------------------------------------------- X article layout

X_ARTICLE_PAYLOAD = {
    'code': 200,
    'message': 'OK',
    'tweet': {
        'url': 'https://x.com/someone/status/1234567890',
        'id': '1234567890',
        'text': 'preview',
        'created_at': 'Mon Jan 06 12:00:00 +0000 2025',
        'author': {'name': 'Some One', 'screen_name': 'someone'},
        'media': {},
        'article': {
            'id': 'a1',
            'title': 'How Agents Work',
            'content': {
                'blocks': [
                    {'key': 'b1', 'type': 'header-one', 'text': 'Chapter One',
                     'entityRanges': [], 'inlineStyleRanges': [], 'data': {}},
                    {'key': 'b2', 'type': 'unstyled', 'text': 'First paragraph.',
                     'entityRanges': [], 'inlineStyleRanges': [], 'data': {}},
                    {'key': 'b3', 'type': 'unordered-list-item', 'text': 'bullet alpha',
                     'entityRanges': [], 'inlineStyleRanges': [], 'data': {}},
                    {'key': 'b4', 'type': 'unordered-list-item', 'text': 'bullet beta',
                     'entityRanges': [], 'inlineStyleRanges': [], 'data': {}},
                    {'key': 'b5', 'type': 'header-two', 'text': 'Chapter Two',
                     'entityRanges': [], 'inlineStyleRanges': [], 'data': {}},
                    {'key': 'b6', 'type': 'unstyled', 'text': 'Second paragraph.',
                     'entityRanges': [], 'inlineStyleRanges': [], 'data': {}},
                ],
                'entityMap': [],
            },
            'media_entities': [],
        },
    },
}


class TestXArticleRendering(unittest.TestCase):
    def _render(self, payload):
        with patched_http(lambda url, headers: FakeResponse(json_data=payload)):
            article = articles.fetch('https://x.com/someone/status/1234567890', 'twitter')
        with tempfile.TemporaryDirectory() as tmp:
            return article, articles.render_markdown(article, Path(tmp) / 'assets')

    def test_block_types_map_to_markdown_in_source_order(self):
        article, markdown = self._render(X_ARTICLE_PAYLOAD)
        self.assertEqual(article.title, 'How Agents Work')
        self.assertEqual(body_lines(markdown), [
            '# Chapter One',
            '',
            'First paragraph.',
            '',
            '- bullet alpha',
            '- bullet beta',
            '',
            '## Chapter Two',
            '',
            'Second paragraph.',
        ])

    def test_markdown_entity_keeps_inline_link(self):
        payload = {
            'code': 200, 'message': 'OK',
            'tweet': {
                'url': 'https://x.com/someone/status/7', 'id': '7', 'text': 'x',
                'author': {'name': 'S', 'screen_name': 's'}, 'media': {},
                'article': {
                    'title': 'Linked',
                    'content': {
                        'blocks': [{'key': 'b1', 'type': 'unstyled',
                                    'text': 'read the docs here',
                                    'entityRanges': [{'key': 0, 'offset': 9, 'length': 4}],
                                    'inlineStyleRanges': [], 'data': {}}],
                        'entityMap': [{'key': '0', 'value': {
                            'type': 'MARKDOWN', 'mutability': 'Mutable',
                            'data': {'entityKey': '0',
                                     'markdown': '[docs](https://example.com)'}}}],
                    },
                    'media_entities': [],
                },
            },
        }
        _, markdown = self._render(payload)
        self.assertIn('read the [docs](https://example.com) here', markdown)

    def test_media_entity_resolves_to_original_image(self):
        payload = {
            'code': 200, 'message': 'OK',
            'tweet': {
                'url': 'https://x.com/someone/status/8', 'id': '8', 'text': 'x',
                'author': {'name': 'S', 'screen_name': 's'}, 'media': {},
                'article': {
                    'title': 'With image',
                    'content': {
                        'blocks': [{'key': 'b1', 'type': 'atomic', 'text': ' ',
                                    'entityRanges': [{'key': 0, 'offset': 0, 'length': 1}],
                                    'inlineStyleRanges': [], 'data': {}}],
                        'entityMap': [{'key': '0', 'value': {
                            'type': 'MEDIA', 'mutability': 'Immutable',
                            'data': {'entityKey': '0',
                                     'mediaItems': [{'localMediaId': 'l1',
                                                     'mediaCategory': 'photo',
                                                     'mediaId': 'm1'}]}}}],
                    },
                    'media_entities': [{
                        'id': 'm1', 'media_key': 'k1', 'media_id': 'm1',
                        'media_info': {'__typename': 'ApiImage',
                                       'original_img_width': 2000,
                                       'original_img_height': 1200,
                                       'original_img_url':
                                           'https://pbs.twimg.com/media/XYZ.jpg?name=medium'},
                    }],
                },
            },
        }
        with patched_http(lambda url, headers: FakeResponse(json_data=payload)):
            article = articles.fetch('https://x.com/someone/status/8', 'twitter')
        images = [b for b in article.blocks if b['kind'] == 'img']
        self.assertEqual(len(images), 1)
        self.assertEqual(images[0]['src'], 'https://pbs.twimg.com/media/XYZ.jpg?name=orig')

    def test_tweet_photos_are_forced_to_orig(self):
        payload = {
            'code': 200, 'message': 'OK',
            'tweet': {
                'url': 'https://x.com/someone/status/9', 'id': '9', 'text': 'hello',
                'author': {'name': 'S', 'screen_name': 's'},
                'media': {'photos': [{'type': 'photo',
                                      'url': 'https://pbs.twimg.com/media/Q.jpg?name=small',
                                      'width': 1, 'height': 1}]},
            },
        }
        with patched_http(lambda url, headers: FakeResponse(json_data=payload)):
            article = articles.fetch('https://x.com/someone/status/9', 'twitter')
        srcs = [b['src'] for b in article.blocks if b['kind'] == 'img']
        self.assertEqual(srcs, ['https://pbs.twimg.com/media/Q.jpg?name=orig'])


# ------------------------------------------------------------- WeChat parsing

WX_HTML = ('<html><head><meta charset="utf-8"><title>t</title></head><body>'
           '<h1 id="activity-name">  A WeChat Post  </h1>'
           '<a id="js_name">Some Official Account</a>'
           '<div id="js_content">'
           '<p>First paragraph.</p>'
           '<p><img class="rich_pages" data-src="https://mmbiz.qpic.cn/real.jpg?wx_fmt=jpeg"'
           ' src="https://res.wx.qq.com/placeholder_1px.gif"></p>'
           '<p>Read <a href="https://example.com">this</a> too.</p>'
           '</div></body></html>').encode('utf-8')


class TestWeChatParsing(unittest.TestCase):
    def test_image_comes_from_data_src_not_placeholder_src(self):
        with patched_http(lambda url, headers: FakeResponse(content=WX_HTML)):
            article = articles.fetch('https://mp.weixin.qq.com/s/AAA', 'wxmp')
        srcs = [b['src'] for b in article.blocks if b['kind'] == 'img']
        self.assertEqual(srcs, ['https://mmbiz.qpic.cn/real.jpg?wx_fmt=jpeg'])
        self.assertNotIn('placeholder_1px.gif', ' '.join(srcs))

    def test_title_author_and_inline_link_survive(self):
        with patched_http(lambda url, headers: FakeResponse(content=WX_HTML)):
            article = articles.fetch('https://mp.weixin.qq.com/s/AAA', 'wxmp')
        self.assertEqual(article.title, 'A WeChat Post')
        self.assertEqual(article.author, 'Some Official Account')
        texts = [b['text'] for b in article.blocks]
        self.assertIn('Read [this](https://example.com) too.', texts)

    def test_wechat_images_are_requested_with_referer(self):
        def handler(url, headers):
            if url.startswith('https://mmbiz.qpic.cn/'):
                return FakeResponse(content=JPEG_BYTES,
                                    headers={'Content-Type': 'image/jpeg'})
            return FakeResponse(content=WX_HTML)

        with patched_http(handler) as calls:
            article = articles.fetch('https://mp.weixin.qq.com/s/AAA', 'wxmp')
            with tempfile.TemporaryDirectory() as tmp:
                articles.render_markdown(article, Path(tmp) / 'assets')

        image_calls = [c for c in calls if c[0].startswith('https://mmbiz.qpic.cn/')]
        self.assertEqual(len(image_calls), 1)
        self.assertEqual(image_calls[0][1].get('Referer'), 'https://mp.weixin.qq.com/')

    def test_page_without_body_raises_instead_of_empty_article(self):
        empty = b'<html><head><title>x</title></head><body><div>nothing</div></body></html>'
        with patched_http(lambda url, headers: FakeResponse(content=empty)):
            with self.assertRaises(articles.ArticleError):
                articles.fetch('https://mp.weixin.qq.com/s/BBB', 'wxmp')


# --------------------------------------------------------------- Zhihu parsing

ZHIHU_HTML = ('<html><body><script id="js-initialData" type="text/json">'
              '{"initialState":{"entities":{"articles":{"25493627":'
              '{"id":"25493627","title":"Zhihu Title","created":1601027332,'
              '"author":{"name":"Zhihu Author"},'
              '"content":"<p>Body one.</p><img src=\\"https://pic1.zhimg.com/thumb.jpg\\" '
              'data-original=\\"https://pic1.zhimg.com/full_r.jpg\\">"}},"answers":{}}}}'
              '</script></body></html>').encode('utf-8')


class TestZhihuParsing(unittest.TestCase):
    def test_initial_data_article_is_parsed(self):
        with patched_http(lambda url, headers: FakeResponse(content=ZHIHU_HTML)):
            article = articles.fetch('https://zhuanlan.zhihu.com/p/25493627', 'zhihu')
        self.assertEqual(article.title, 'Zhihu Title')
        self.assertEqual(article.author, 'Zhihu Author')
        self.assertIn('Body one.', [b['text'] for b in article.blocks])
        srcs = [b['src'] for b in article.blocks if b['kind'] == 'img']
        self.assertEqual(srcs, ['https://pic1.zhimg.com/full_r.jpg'])

    def test_all_entry_points_blocked_raises_article_error(self):
        with patched_http(lambda url, headers: FakeResponse(status_code=403, content=b'{}')):
            with self.assertRaises(articles.ArticleError) as ctx:
                articles.fetch('https://zhuanlan.zhihu.com/p/1', 'zhihu')
        self.assertIn('403', str(ctx.exception))


# ------------------------------------------------------------ image pipeline

class TestLocalizeImages(unittest.TestCase):
    def test_one_failure_does_not_break_the_other_four(self):
        srcs = [f'https://img.example.com/{i}.jpg' for i in range(1, 6)]

        def handler(url, headers):
            if url.endswith('/3.jpg'):
                raise RuntimeError('connection reset')
            return FakeResponse(content=PNG_BYTES, headers={'Content-Type': 'image/png'})

        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / 'post_files'
            with patched_http(handler):
                mapping = articles.localize_images(srcs, assets)
            self.assertEqual(len(mapping), 5)
            ok = [s for s in srcs if mapping.get(s)]
            failed = [s for s in srcs if not mapping.get(s)]
            self.assertEqual(len(ok), 4)
            self.assertEqual(failed, ['https://img.example.com/3.jpg'])
            self.assertEqual(len(list(assets.glob('*.png'))), 4)

    def test_failed_image_keeps_remote_url_and_is_listed(self):
        article = articles.Article(
            platform='twitter', title='T', author='A',
            url='https://x.com/a/status/1',
            blocks=[{'kind': 'img', 'text': '', 'src': 'https://img.example.com/dead.jpg'}])

        def handler(url, headers):
            raise RuntimeError('404')

        with tempfile.TemporaryDirectory() as tmp:
            with patched_http(handler):
                markdown = articles.render_markdown(article, Path(tmp) / 'assets')
        self.assertIn('![](https://img.example.com/dead.jpg)', markdown)
        self.assertIn('Images that could not be downloaded', markdown)
        self.assertIn('- https://img.example.com/dead.jpg', markdown)

    def test_downloads_run_concurrently(self):
        """8 slow images must not take 8x a single image's latency."""
        import threading
        import time

        barrier = threading.Barrier(8, timeout=10)

        def handler(url, headers):
            barrier.wait()  # deadlocks unless 8 requests are genuinely in flight
            return FakeResponse(content=PNG_BYTES, headers={'Content-Type': 'image/png'})

        srcs = [f'https://img.example.com/c{i}.jpg' for i in range(8)]
        with tempfile.TemporaryDirectory() as tmp:
            with patched_http(handler):
                start = time.time()
                mapping = articles.localize_images(srcs, Path(tmp) / 'assets')
            self.assertLess(time.time() - start, 10)
        self.assertEqual(len([v for v in mapping.values() if v]), 8)


# ------------------------------------------------------------------ filenames

class TestSafeFilename(unittest.TestCase):
    def test_windows_illegal_characters_are_stripped(self):
        got = articles.safe_filename('a/b\\c:d*e?f"g<h>i|j')
        self.assertTrue(got)
        for bad in '\\/:*?"<>|':
            self.assertNotIn(bad, got)

    def test_all_illegal_title_still_yields_a_name(self):
        got = articles.safe_filename('/\\:*?"<>|')
        self.assertTrue(got)

    def test_empty_title_falls_back(self):
        self.assertEqual(articles.safe_filename('   '), 'article')

    def test_cjk_title_is_preserved(self):
        self.assertEqual(articles.safe_filename('混苏同学专访|华碧'), '混苏同学专访_华碧')


# -------------------------------------------------------------- proxy routing

class TestProxyRouting(unittest.TestCase):
    @contextmanager
    def _env_proxy(self, value):
        import os
        saved = {k: os.environ.get(k) for k in
                 ('MEDIA_GRABBER_PROXY', 'HTTPS_PROXY', 'https_proxy',
                  'HTTP_PROXY', 'http_proxy')}
        for key in saved:
            os.environ.pop(key, None)
        if value:
            os.environ['MEDIA_GRABBER_PROXY'] = value
        articles._PROXY_CACHE.pop('proxy', None)
        try:
            yield
        finally:
            for key, old in saved.items():
                if old is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = old
            articles._PROXY_CACHE.pop('proxy', None)

    def test_overseas_hosts_use_the_configured_proxy(self):
        with self._env_proxy('http://127.0.0.1:10808'):
            got = articles.proxies_for('https://pbs.twimg.com/media/A.jpg?name=orig')
        self.assertEqual(got, {'http': 'http://127.0.0.1:10808',
                               'https': 'http://127.0.0.1:10808'})

    def test_domestic_hosts_bypass_the_proxy(self):
        with self._env_proxy('http://127.0.0.1:10808'):
            for url in ('https://mp.weixin.qq.com/s/abc',
                        'https://mmbiz.qpic.cn/mmbiz_jpg/x/640?wx_fmt=jpeg',
                        'https://www.zhihu.com/appview/p/1',
                        'https://pic1.zhimg.com/v2-x.jpg'):
                self.assertEqual(articles.proxies_for(url), articles.NO_PROXY, url)

    def test_no_proxy_configured_means_direct(self):
        with self._env_proxy(None):
            articles._PROXY_CACHE['proxy'] = ''
            self.assertEqual(articles.proxies_for('https://api.fxtwitter.com/status/20'),
                             articles.NO_PROXY)


# ------------------------------------------------------------------- dispatch

class TestDispatch(unittest.TestCase):
    def test_unknown_platform_raises(self):
        with self.assertRaises(articles.ArticleError):
            articles.fetch('https://example.com/x', 'youtube')

    def test_non_status_x_url_raises(self):
        with self.assertRaises(articles.ArticleError):
            articles.fetch('https://x.com/jack', 'twitter')

    def test_fxtwitter_error_payload_raises(self):
        with patched_http(lambda url, headers: FakeResponse(
                json_data={'code': 404, 'message': 'Not found'})):
            with self.assertRaises(articles.ArticleError):
                articles.fetch('https://x.com/a/status/1', 'twitter')


if __name__ == '__main__':
    unittest.main(verbosity=2)
