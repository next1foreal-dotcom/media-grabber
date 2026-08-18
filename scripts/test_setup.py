#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Offline unit tests for config.py and setup.py (no network, no real server)."""

import dataclasses
import inspect
import json
import os
import re
import sys
import tempfile
import types
import unittest
from collections import namedtuple
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import config  # noqa: E402
import setup  # noqa: E402

SCRIPTS_DIR = Path(__file__).resolve().parent

PROXY_ENV = ('MEDIA_GRABBER_PROXY', 'HTTPS_PROXY', 'https_proxy',
             'HTTP_PROXY', 'http_proxy')

_FakeCookie = namedtuple('_FakeCookie', 'name value')


@contextmanager
def env(**values):
    """Set/clear environment variables for one test, then put them back."""
    saved = {k: os.environ.get(k) for k in values}
    for key, value in values.items():
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
    try:
        yield
    finally:
        for key, old in saved.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old


@contextmanager
def no_proxy_env():
    with env(**{k: None for k in PROXY_ENV}):
        yield


@contextmanager
def stub(module, name, replacement):
    original = getattr(module, name)
    setattr(module, name, replacement)
    try:
        yield
    finally:
        setattr(module, name, original)


class Counter:
    """Stand-in for detect_proxy that records how often it ran."""

    def __init__(self, result=None):
        self.result = result
        self.calls = 0

    def __call__(self, *args, **kwargs):
        self.calls += 1
        return self.result


@contextmanager
def isolated_config_file():
    """Point config.local.json at a throwaway directory."""
    with tempfile.TemporaryDirectory() as tmp:
        with stub(config, 'CONFIG_FILE', Path(tmp) / 'config.local.json'):
            yield Path(tmp) / 'config.local.json'


# ------------------------------------------------------------------- proxy

class TestProxyResolution(unittest.TestCase):

    def setUp(self):
        config.reset_cache()

    def tearDown(self):
        config.reset_cache()

    def test_environment_wins_and_never_probes_ports(self):
        probe = Counter('http://127.0.0.1:9999')
        with no_proxy_env(), env(MEDIA_GRABBER_PROXY='http://127.0.0.1:1234'):
            with stub(config, 'detect_proxy', probe):
                self.assertEqual(config.proxy(), 'http://127.0.0.1:1234')
        self.assertEqual(probe.calls, 0)

    def test_every_candidate_port_dead_means_direct_not_a_dead_port(self):
        with no_proxy_env(), isolated_config_file():
            with stub(config, '_port_is_open', lambda port, timeout=1.0: False):
                self.assertIsNone(config.detect_proxy())
                config.reset_cache()
                self.assertIsNone(config.proxy())

    def test_only_a_listening_port_is_returned(self):
        alive = 7897
        with stub(config, '_port_is_open', lambda port, timeout=1.0: port == alive):
            self.assertEqual(config.detect_proxy(), f'http://127.0.0.1:{alive}')

    def test_first_listening_candidate_wins_by_priority(self):
        with stub(config, '_port_is_open', lambda port, timeout=1.0: port in (7890, 8080)):
            self.assertEqual(config.detect_proxy(), 'http://127.0.0.1:7890')

    def test_the_probe_runs_once_no_matter_how_often_proxy_is_asked(self):
        probe = Counter('http://127.0.0.1:10808')
        with no_proxy_env(), isolated_config_file():
            with stub(config, 'detect_proxy', probe):
                results = [config.proxy() for _ in range(3)]
        self.assertEqual(results, ['http://127.0.0.1:10808'] * 3)
        self.assertEqual(probe.calls, 1)

    def test_a_saved_proxy_is_used_before_probing(self):
        probe = Counter('http://127.0.0.1:10808')
        with no_proxy_env(), isolated_config_file() as path:
            path.write_text(json.dumps({'proxy': 'http://127.0.0.1:4321'}),
                            encoding='utf-8')
            with stub(config, 'detect_proxy', probe):
                self.assertEqual(config.proxy(), 'http://127.0.0.1:4321')
        self.assertEqual(probe.calls, 0)

    def test_domestic_hosts_go_direct(self):
        with env(MEDIA_GRABBER_PROXY='http://127.0.0.1:10808'):
            for url in ('https://mp.weixin.qq.com/s/abc',
                        'https://mmbiz.qpic.cn/mmbiz_jpg/x/640?wx_fmt=jpeg',
                        'https://www.zhihu.com/appview/p/1',
                        'https://pic1.zhimg.com/v2-x.jpg'):
                self.assertEqual(config.proxies_for(url), config.NO_PROXY, url)

    def test_overseas_hosts_go_through_the_proxy(self):
        with env(MEDIA_GRABBER_PROXY='http://127.0.0.1:10808'):
            self.assertEqual(config.proxies_for('https://pbs.twimg.com/media/A.jpg'),
                             {'http': 'http://127.0.0.1:10808',
                              'https': 'http://127.0.0.1:10808'})

    def test_direct_means_proxies_disabled_not_left_to_the_environment(self):
        # {} or None would let requests fall back to HTTP(S)_PROXY, which is
        # exactly what the domestic direct list exists to prevent.
        self.assertEqual(config.NO_PROXY, {'http': None, 'https': None})

    def test_saving_a_proxy_only_touches_the_project_config_file(self):
        with isolated_config_file() as path:
            written = config.save_proxy('http://127.0.0.1:10808')
            self.assertEqual(written, path)
            self.assertEqual(json.loads(path.read_text(encoding='utf-8'))['proxy'],
                             'http://127.0.0.1:10808')

    def test_an_unreadable_config_file_is_not_fatal(self):
        with isolated_config_file() as path:
            path.write_text('{ not json', encoding='utf-8')
            with no_proxy_env(), stub(config, 'detect_proxy', Counter(None)):
                self.assertIsNone(config.proxy())


# ----------------------------------------------------------------- secrets

class TestCredentials(unittest.TestCase):

    def test_no_spotify_environment_means_no_credentials(self):
        with env(SPOTIFY_CLIENT_ID=None, SPOTIFY_CLIENT_SECRET=None):
            self.assertIsNone(config.spotify_creds())

    def test_half_a_credential_pair_is_still_none(self):
        with env(SPOTIFY_CLIENT_ID='abc', SPOTIFY_CLIENT_SECRET=None):
            self.assertIsNone(config.spotify_creds())

    def test_both_halves_present_are_returned(self):
        with env(SPOTIFY_CLIENT_ID='abc', SPOTIFY_CLIENT_SECRET='def'):
            self.assertEqual(config.spotify_creds(), ('abc', 'def'))

    def test_no_api_key_shaped_string_lives_in_the_source(self):
        """Publication gate: the only 32-hex strings allowed are the upstream
        WeChat Channels device identifiers, and only inside config.py."""
        allowed = set()
        for value in config.WX_IDENTITY_DEFAULTS.values():
            allowed.update(re.findall(r'[0-9a-f]{32}', value))
        offenders = []
        for path in sorted(SCRIPTS_DIR.glob('*.py')):
            for line_no, line in enumerate(
                    path.read_text(encoding='utf-8').splitlines(), 1):
                for hit in re.findall(r'[0-9a-f]{32}', line):
                    if path.name == 'config.py' and hit in allowed:
                        continue
                    offenders.append(f'{path.name}:{line_no}: {hit[:8]}...')
        self.assertEqual(offenders, [], f'API-key-shaped strings found: {offenders}')

    def test_spotify_credentials_are_never_written_as_literals(self):
        literal = re.compile(r"--client-(?:id|secret)'\s*,\s*'[^']+'")
        for path in sorted(SCRIPTS_DIR.glob('*.py')):
            hits = literal.findall(path.read_text(encoding='utf-8'))
            self.assertEqual(hits, [], f'{path.name} passes a literal credential')


# ------------------------------------------------------- WeChat identity

class TestWxIdentity(unittest.TestCase):

    KEYS = ('t-userid', 'x-device-id', 'x-hy92', 'x-hy93', 'x-id')

    def _clear(self):
        return env(**{name: None for name in config.WX_IDENTITY_ENV.values()})

    def test_defaults_are_complete_when_nothing_is_set(self):
        with self._clear():
            identity = config.wx_identity()
        self.assertEqual(set(identity), set(self.KEYS))
        self.assertEqual(identity, config.WX_IDENTITY_DEFAULTS)

    def test_one_override_replaces_only_that_header(self):
        with self._clear(), env(WXCHANNELS_DEVICE_ID='my-own-device'):
            identity = config.wx_identity()
        self.assertEqual(identity['x-device-id'], 'my-own-device')
        for key in self.KEYS:
            if key != 'x-device-id':
                self.assertEqual(identity[key], config.WX_IDENTITY_DEFAULTS[key], key)

    def test_the_shipped_headers_carry_the_identity(self):
        import wx_channels
        for key in self.KEYS:
            self.assertIn(key, wx_channels._PARSE_HEADERS)


# -------------------------------------------------------------- text report

def item(key, ok, severity='required', group='environment', detail='detail here',
         action=None):
    return setup.CheckItem(key, key, ok, detail, severity=severity, group=group,
                           action=action)


class TestTextReport(unittest.TestCase):

    def test_an_optional_failure_never_blocks(self):
        items = [item('python', True),
                 item('ffmpeg', False, detail='ffmpeg not on PATH'),
                 item('deno', False, severity='optional', group='optional',
                      detail='optional - YouTube works without it')]
        text = setup.render_text(items)
        stoppers = setup.blocking(items)
        self.assertEqual([i.key for i in stoppers], ['ffmpeg'])
        self.assertIn('ffmpeg not on PATH', text)
        self.assertIn('1 blocking issue(s):', text)
        self.assertIn('deno', text)

    def test_everything_optional_failing_still_reports_nothing_blocking(self):
        items = [item('python', True),
                 item('deno', False, severity='optional', group='optional'),
                 item('bbdown', False, severity='optional', group='optional')]
        self.assertEqual(setup.blocking(items), [])
        self.assertIn('Nothing blocking', setup.render_text(items))

    def test_deno_is_optional_in_the_real_check(self):
        deno = setup.check_deno()
        self.assertEqual(deno.severity, 'optional')
        self.assertEqual(setup.blocking([deno]), [])

    def test_login_rows_show_the_count_and_never_a_cookie(self):
        with stub(config, 'firefox_cookie_count', lambda domain: 12):
            items = setup.check_logins()
        text = setup.render_text(items)
        self.assertIn('12 cookies', text)
        for forbidden in ('SESSDATA', 'sessionid', 'csrftoken', 'buvid'):
            self.assertNotIn(forbidden, text)
        bilibili = next(i for i in items if i.key == 'bilibili')
        self.assertTrue(bilibili.ok)
        self.assertIn('12 cookies', bilibili.detail)

    def test_the_cookie_reader_returns_a_count_and_nothing_else(self):
        """Stub the browser at the source: only the number may come back."""
        jar = [_FakeCookie('SESSDATA', 'super-secret-1'),
               _FakeCookie('bili_jct', 'super-secret-2'),
               _FakeCookie('buvid3', 'super-secret-3')]
        fake = types.ModuleType('browser_cookie3')
        fake.firefox = lambda domain_name=None: jar
        original = sys.modules.get('browser_cookie3')
        sys.modules['browser_cookie3'] = fake
        try:
            got = config.firefox_cookie_count('.bilibili.com')
        finally:
            if original is None:
                del sys.modules['browser_cookie3']
            else:
                sys.modules['browser_cookie3'] = original
        self.assertIsInstance(got, int)
        self.assertEqual(got, 3)

    def test_a_locked_or_missing_cookie_database_counts_as_zero(self):
        fake = types.ModuleType('browser_cookie3')

        def explode(domain_name=None):
            raise RuntimeError('database is locked')

        fake.firefox = explode
        original = sys.modules.get('browser_cookie3')
        sys.modules['browser_cookie3'] = fake
        try:
            self.assertEqual(config.firefox_cookie_count('.bilibili.com'), 0)
        finally:
            if original is None:
                del sys.modules['browser_cookie3']
            else:
                sys.modules['browser_cookie3'] = original

    def test_a_platform_without_cookies_offers_a_login_button_and_a_consequence(self):
        with stub(config, 'firefox_cookie_count', lambda domain: 0):
            items = setup.check_logins()
        instagram = next(i for i in items if i.key == 'instagram')
        self.assertFalse(instagram.ok)
        self.assertEqual(instagram.action, 'open-login')
        self.assertIn('缩略图', instagram.detail)
        ready, total = setup.platform_summary(items)
        self.assertEqual(ready, len(setup.PUBLIC_SITES))
        self.assertEqual(total, len(setup.LOGIN_SITES) + len(setup.PUBLIC_SITES))

    def test_a_missing_login_never_blocks_the_run(self):
        with stub(config, 'firefox_cookie_count', lambda domain: 0):
            self.assertEqual(setup.blocking(setup.check_logins()), [])


# ------------------------------------------------------------ web boundary

class TestWebActions(unittest.TestCase):

    def test_an_action_outside_the_whitelist_is_refused(self):
        called = []
        with stub(setup, 'open_login', lambda p: called.append(p)):
            for action in ('../../etc', 'open-login/../evil', 'shutdown', ''):
                status, payload = setup.handle_action(action, {})
                self.assertEqual(status, 400, action)
                self.assertIn('error', payload)
        self.assertEqual(called, [])

    def test_a_platform_outside_the_whitelist_is_refused(self):
        called = []
        with stub(setup, 'open_login', lambda p: called.append(p)):
            for platform in ('../evil', '../../etc', 'file:///c:/', 'facebook', ''):
                status, payload = setup.handle_action('open-login',
                                                      {'platform': [platform]})
                self.assertEqual(status, 400, platform)
                self.assertIn('error', payload)
        self.assertEqual(called, [])

    def test_a_whitelisted_platform_opens_its_own_url_only(self):
        opened = []
        with stub(setup, 'open_login', lambda p: opened.append(p) or True):
            status, payload = setup.handle_action('open-login',
                                                  {'platform': ['bilibili']})
        self.assertEqual(status, 200)
        self.assertEqual(opened, ['bilibili'])
        self.assertTrue(payload['ok'])

    def test_apply_proxy_ignores_request_input_entirely(self):
        saved = []
        with stub(config, 'detect_proxy', Counter('http://127.0.0.1:10808')):
            with stub(config, 'save_proxy', lambda v: saved.append(v)):
                status, payload = setup.handle_action(
                    'apply-proxy', {'proxy': ['http://evil.example.com:80']})
        self.assertEqual(status, 200)
        self.assertEqual(saved, ['http://127.0.0.1:10808'])
        self.assertEqual(payload['proxy'], 'http://127.0.0.1:10808')

    def test_apply_proxy_refuses_when_nothing_is_listening(self):
        saved = []
        with stub(config, 'detect_proxy', Counter(None)):
            with stub(config, 'save_proxy', lambda v: saved.append(v)):
                status, _ = setup.handle_action('apply-proxy', {})
        self.assertEqual(status, 409)
        self.assertEqual(saved, [])

    def test_every_login_url_is_a_fixed_https_address(self):
        for key, site in setup.LOGIN_SITES.items():
            self.assertTrue(site.url.startswith('https://'), key)


# ------------------------------------------------------------ web security

class TestWebSurface(unittest.TestCase):

    def test_the_server_binds_loopback_only(self):
        self.assertEqual(inspect.signature(setup.serve).parameters['host'].default,
                         '127.0.0.1')
        source = inspect.getsource(setup)
        self.assertNotIn('0.0.0.0', source)

    def test_the_page_has_no_field_to_type_a_credential_into(self):
        page = setup.PAGE.lower()
        for forbidden in ('<input', '<form', '<textarea', 'type="password"',
                          'contenteditable'):
            self.assertNotIn(forbidden, page, forbidden)

    def test_the_page_renders_text_as_text_not_html(self):
        # Details carry machine paths; innerHTML would make them executable.
        self.assertNotIn('innerHTML', setup.PAGE)

    def test_the_page_talks_to_nothing_but_its_own_api(self):
        for argument in re.findall(r'fetch\(([^,)]+)', setup.PAGE):
            self.assertTrue(argument.strip().startswith("'/api/"),
                            f'unexpected fetch target: {argument}')

    def test_the_action_enum_is_exactly_the_three_documented_ones(self):
        self.assertEqual(set(setup.ACTIONS),
                         {'recheck', 'open-login', 'apply-proxy'})


# --------------------------------------------------------------- both views

class TestOneSourceOfTruth(unittest.TestCase):

    def test_text_and_web_read_the_same_checks(self):
        calls = Counter([setup.CheckItem('python', 'Python', True, 'ok')])
        with stub(setup, 'run_checks', calls):
            payload = setup.report_payload()
        self.assertEqual(calls.calls, 1)
        self.assertEqual(payload['items'][0]['key'], 'python')
        self.assertEqual(payload['summary']['blocking'], 0)

    def test_the_report_is_json_serialisable(self):
        items = [setup.CheckItem('k', '腾讯元宝', False, '视频号必需',
                                 action='open-login', group='logins')]
        with stub(setup, 'run_checks', Counter(items)):
            body = json.dumps(setup.report_payload(), ensure_ascii=False)
        self.assertIn('腾讯元宝', body)

    def test_check_items_are_immutable(self):
        with self.assertRaises(dataclasses.FrozenInstanceError):
            setup.CheckItem('k', 'l', True, 'd').ok = False


if __name__ == '__main__':
    unittest.main(verbosity=2)
