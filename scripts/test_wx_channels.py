#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline unit tests for wx_channels.py (no network access)."""

import os
import sys
import tempfile
import types
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import wx_channels  # noqa: E402

SHARE_URL = 'https://weixin.qq.com/sph/abc'
FEED_PAGE_URL = 'https://channels.weixin.qq.com/web/pages/feed?oid=1&nid=2'


CJK_START, CJK_END = chr(0x4E00), chr(0x9FFF)


def has_chinese(text):
    return any(CJK_START <= ch <= CJK_END for ch in text)


class TestUrlClassification(unittest.TestCase):

    def test_share_url_is_recognised(self):
        self.assertTrue(wx_channels.is_share_url(SHARE_URL))
        self.assertTrue(wx_channels.is_share_url(SHARE_URL + '/'))
        self.assertFalse(wx_channels.is_feed_page_url(SHARE_URL))

    def test_feed_page_url_is_not_a_share_url(self):
        self.assertFalse(wx_channels.is_share_url(FEED_PAGE_URL))
        self.assertTrue(wx_channels.is_feed_page_url(FEED_PAGE_URL))

    def test_unrelated_urls_match_nothing(self):
        for url in ('https://www.bilibili.com/video/BV1xx', '', 'not a url'):
            self.assertFalse(wx_channels.is_share_url(url))
            self.assertFalse(wx_channels.is_feed_page_url(url))


class TestCleanVideoURL(unittest.TestCase):

    def test_only_encfilekey_and_token_survive(self):
        messy = ('https://finder.video.qq.com/251/20302/stodownload'
                 '?a=1&encfilekey=K&b=2&token=T&c=3&bizid=1023')
        self.assertEqual(
            wx_channels.clean_video_url(messy),
            'https://finder.video.qq.com/251/20302/stodownload'
            '?encfilekey=K&token=T')

    def test_missing_parameter_yields_empty_string(self):
        self.assertEqual(
            wx_channels.clean_video_url('https://host/path?encfilekey=K'), '')
        self.assertEqual(wx_channels.clean_video_url(''), '')


class TestIsaac64(unittest.TestCase):

    def test_is_deterministic_for_a_given_seed(self):
        seed = 0x0123456789ABCDEF
        left = [wx_channels.Isaac64(seed).next() for _ in range(1)]
        a = wx_channels.Isaac64(seed)
        b = wx_channels.Isaac64(seed)
        run_a = [a.next() for _ in range(16)]
        run_b = [b.next() for _ in range(16)]
        self.assertEqual(run_a, run_b)
        self.assertEqual(run_a[0], left[0])
        self.assertNotEqual(run_a[0], wx_channels.Isaac64(seed + 1).next())

    def test_every_output_stays_inside_uint64(self):
        # A missing 64-bit mask cannot stay inside this range for long,
        # because Python ints have unbounded precision.
        for seed in (0, 1, 2 ** 63, 2 ** 64 - 1, 0xDEADBEEFCAFEBABE):
            rng = wx_channels.Isaac64(seed)
            for _ in range(600):  # spans several isAAC64 refills
                value = rng.next()
                self.assertIsInstance(value, int)
                self.assertGreaterEqual(value, 0)
                self.assertLess(value, 2 ** 64)

    def test_internal_state_stays_inside_uint64(self):
        rng = wx_channels.Isaac64(0xFFFFFFFFFFFFFFFF)
        for _ in range(300):
            rng.next()
        for name in ('aa', 'bb', 'cc'):
            value = getattr(rng, name)
            self.assertGreaterEqual(value, 0)
            self.assertLess(value, 2 ** 64, name)
        for array in (rng.mm, rng.seed):
            self.assertTrue(all(0 <= v < 2 ** 64 for v in array))

    def test_matches_published_isaac64_zero_seed_vector(self):
        # ISAAC64 seeded with zero is the generator behind the widely
        # published Polyglot opening-book constants.
        rng = wx_channels.Isaac64(0)
        self.assertEqual(
            [rng.next() for _ in range(4)],
            [0x9D39247E33776D41, 0x2AF7398005AAA5C7,
             0x44DB015024623547, 0x9C15F73E62A76AE2])

    def test_keystream_is_big_endian_over_the_draws(self):
        rng = wx_channels.Isaac64(42)
        expected = b''.join(rng.next().to_bytes(8, 'big') for _ in range(3))
        self.assertEqual(wx_channels.keystream(42, 24), expected)


class TestDecryptFile(unittest.TestCase):

    KEY = 0x1234567890ABCDEF
    SIZE = 200000

    def _sample(self):
        return bytes((i * 7 + 11) % 256 for i in range(self.SIZE))

    def _write_temp(self, payload):
        handle, path = tempfile.mkstemp(suffix='.bin')
        with os.fdopen(handle, 'wb') as fh:
            fh.write(payload)
        self.addCleanup(lambda: os.path.exists(path) and os.unlink(path))
        return path

    def test_decrypting_twice_restores_the_original(self):
        original = self._sample()
        path = self._write_temp(original)
        wx_channels.decrypt_file(path, self.KEY)
        wx_channels.decrypt_file(path, self.KEY)
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read(), original)

    def test_only_the_first_enc_len_bytes_change(self):
        original = self._sample()
        path = self._write_temp(original)
        wx_channels.decrypt_file(path, self.KEY)
        with open(path, 'rb') as fh:
            result = fh.read()
        limit = wx_channels.ENC_LEN
        self.assertEqual(len(result), self.SIZE)
        self.assertEqual(result[limit:], original[limit:])
        self.assertNotEqual(result[:limit], original[:limit])

    def test_a_zero_key_is_a_no_op(self):
        original = self._sample()
        path = self._write_temp(original)
        wx_channels.decrypt_file(path, 0)
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read(), original)

    def test_files_shorter_than_enc_len_are_still_decrypted(self):
        original = bytes(range(256)) * 4  # 1024 bytes
        path = self._write_temp(original)
        wx_channels.decrypt_file(path, self.KEY)
        with open(path, 'rb') as fh:
            once = fh.read()
        self.assertEqual(len(once), len(original))
        self.assertNotEqual(once, original)
        wx_channels.decrypt_file(path, self.KEY)
        with open(path, 'rb') as fh:
            self.assertEqual(fh.read(), original)


def build_feed(feed_info=None, author='作者昵称'):
    info = {
        'mediaType': wx_channels.MEDIA_TYPE_VIDEO,
        'videoUrl': 'https://finder.video.qq.com/v?encfilekey=K&token=T',
        'description': '标题 描述',
        'picInfo': [],
    }
    if feed_info is not None:
        info.update(feed_info)
    return {
        'data': {
            'authorInfo': {'nickname': author},
            'feedInfo': info,
            'errMsg': {'type': 0},
        },
        'errCode': 0,
        'errMsg': '',
    }


class TestPickMedia(unittest.TestCase):

    def test_missing_decode_key_yields_zero(self):
        media = wx_channels.pick_media(build_feed())
        self.assertEqual(media['decode_key'], 0)
        self.assertEqual(media['kind'], 'video')

    def test_decode_key_of_zero_string_yields_zero(self):
        media = wx_channels.pick_media(build_feed({'decodeKey': '0'}))
        self.assertEqual(media['decode_key'], 0)

    def test_decode_key_string_is_converted_to_int(self):
        media = wx_channels.pick_media(build_feed({'decodeKey': '12345678901234'}))
        self.assertEqual(media['decode_key'], 12345678901234)

    def test_h264_video_url_wins_over_the_others(self):
        media = wx_channels.pick_media(build_feed({
            'h264VideoInfo': {'videoUrl': 'https://host/h264'},
            'h265VideoInfo': {'videoUrl': 'https://host/h265'},
        }))
        self.assertEqual(media['urls'], ['https://host/h264'])

    def test_picture_feeds_return_every_image(self):
        media = wx_channels.pick_media(build_feed({
            'mediaType': wx_channels.MEDIA_TYPE_PICTURE,
            'videoUrl': '',
            'picInfo': [{'url': 'https://host/1.jpg'}, {'url': 'https://host/2.jpg'}],
        }))
        self.assertEqual(media['kind'], 'image')
        self.assertEqual(len(media['urls']), 2)

    def test_title_and_author_are_flattened_to_one_line(self):
        media = wx_channels.pick_media(build_feed({'description': '第一行\n#话题\n'}))
        self.assertEqual(media['title'], '第一行 #话题')
        self.assertEqual(media['author'], '作者昵称')

    def test_envelope_wrapped_payloads_are_unwrapped(self):
        media = wx_channels.pick_media({'code': 0, 'data': build_feed()})
        self.assertEqual(media['kind'], 'video')


class TestErrorResponses(unittest.TestCase):

    def test_non_zero_errcode_raises_readable_chinese(self):
        with self.assertRaises(wx_channels.WxChannelsError) as ctx:
            wx_channels._check_feed_error(
                {'errCode': -1, 'errMsg': '<p>请求过于频繁</p>'})
        message = str(ctx.exception)
        self.assertTrue(has_chinese(message), message)
        self.assertIn('请求过于频繁', message)

    def test_nested_errmsg_detail_raises_readable_chinese(self):
        with self.assertRaises(wx_channels.WxChannelsError) as ctx:
            wx_channels._check_feed_error({
                'errCode': 0,
                'data': {'errMsg': {'type': 2, 'title': '视频无法播放',
                                    'content': '内容已被删除'}},
            })
        message = str(ctx.exception)
        self.assertTrue(has_chinese(message), message)
        self.assertIn('视频无法播放', message)
        self.assertIn('内容已被删除', message)

    def test_healthy_response_does_not_raise(self):
        self.assertIsNone(wx_channels._check_feed_error(build_feed()))

    def test_get_feed_info_raises_instead_of_returning_empty(self):
        # Full call path, with a stubbed requests module — still offline.
        error_body = {'errCode': 0,
                      'data': {'errMsg': {'type': 2, 'title': '内容不可用',
                                          'content': ''}}}

        class FakeResponse:
            status_code = 200

            def json(self):
                return error_body

        calls = []
        fake = types.ModuleType('requests')
        fake.post = lambda url, **kw: (calls.append((url, kw)), FakeResponse())[1]
        original = sys.modules.get('requests')
        sys.modules['requests'] = fake
        try:
            with self.assertRaises(wx_channels.WxChannelsError) as ctx:
                wx_channels._get_feed_info('EID', 'TOKEN')
        finally:
            if original is None:
                del sys.modules['requests']
            else:
                sys.modules['requests'] = original

        self.assertTrue(has_chinese(str(ctx.exception)))
        self.assertEqual(len(calls), 1)
        url, kwargs = calls[0]
        self.assertIn('get_feed_info', url)
        self.assertIn('_rid=', url)
        self.assertIn('TOKEN', kwargs['headers']['Referer'])
        self.assertNotIn('cookie', {k.lower() for k in kwargs['headers']})

    def test_fetch_share_feed_without_cookie_raises(self):
        with self.assertRaises(wx_channels.WxChannelsError) as ctx:
            wx_channels.fetch_share_feed(SHARE_URL, '')
        self.assertIn('yuanbao.tencent.com', str(ctx.exception))


if __name__ == '__main__':
    unittest.main(verbosity=2)
