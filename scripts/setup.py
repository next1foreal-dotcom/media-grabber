#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""First-run setup for media-grabber: check the environment, guide the logins.

    python scripts/setup.py            # local web page (127.0.0.1 only)
    python scripts/setup.py --check    # plain text, exit 1 if something blocks

Both interfaces call the same run_checks(); there is no second opinion about
what "ready" means.

This tool never asks for a password and never logs in for you. For logins it
only opens the site in Firefox so you can log in yourself, and afterwards asks
Firefox how many cookies it stored for that domain - never what they contain.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import unicodedata
import urllib.parse
import webbrowser
from dataclasses import asdict, dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, NamedTuple

import config

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = Path(__file__).resolve().parent

# Fix Windows console encoding, but only when run as a script: rebinding
# sys.stdout on import would close the real buffer out from under a test runner.
if __name__ == '__main__' and sys.platform == 'win32':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')


# ---------------------------------------------------------------- what we need

REQUIRED_PYTHON = (3, 12)

# import name -> pip name (f2 pins an older stack, hence the 3.12 requirement)
DEPENDENCIES = {
    'yt_dlp': 'yt-dlp',
    'gallery_dl': 'gallery-dl',
    'f2': 'f2',
    'xhs': 'xhs',
    'browser_cookie3': 'browser-cookie3',
    'requests': 'requests',
    'spotdl': 'spotdl',
    'musicdl': 'musicdl',
    'playwright': 'playwright',
}


class LoginSite(NamedTuple):
    label: str
    domain: str          # Firefox cookie domain
    url: str             # login page, opened in Firefox - never user supplied
    consequence: str     # what you lose without it, in plain words
    reward: str          # what you get with it


# The only platforms a login button may ever open. Anything not in this table
# is rejected before any action runs.
LOGIN_SITES = {
    'bilibili': LoginSite(
        'Bilibili', '.bilibili.com', 'https://passport.bilibili.com/login',
        '否则最高只能拿 720p', '1080P+ 已解锁'),
    'yuanbao': LoginSite(
        '腾讯元宝', '.tencent.com', 'https://yuanbao.tencent.com/',
        '视频号必需，没有它下不了', '视频号可用'),
    'instagram': LoginSite(
        'Instagram', '.instagram.com', 'https://www.instagram.com/accounts/login/',
        '否则只有缩略图分辨率', '原图分辨率'),
    'douyin': LoginSite(
        '抖音', '.douyin.com', 'https://www.douyin.com/',
        '否则下载多半直接失败', '可下载'),
    'xiaohongshu': LoginSite(
        '小红书', '.xiaohongshu.com', 'https://www.xiaohongshu.com/explore',
        '否则笔记内容读不到', '可下载'),
    'youtube': LoginSite(
        'YouTube', '.youtube.com',
        'https://accounts.google.com/ServiceLogin?service=youtube',
        '否则会员与年龄限制的视频取不到', '登录态可用'),
    'zhihu': LoginSite(
        '知乎', '.zhihu.com', 'https://www.zhihu.com/signin',
        '否则文章接口全部 403', '登录态可用'),
}

# Platforms that need no login at all - counted as ready, never given a button.
PUBLIC_SITES = {
    'twitter': ('Twitter / X', '无需登录，公开接口即可'),
    'wxmp': ('微信公众号', '无需登录，公开文章'),
}

ACTIONS = ('recheck', 'open-login', 'apply-proxy')


# ------------------------------------------------------------------ the report

@dataclass(frozen=True)
class CheckItem:
    key: str
    label: str
    ok: bool
    detail: str
    severity: str = 'required'        # 'required' | 'optional'
    action: str | None = None         # 'apply-proxy' | 'open-login' | None
    group: str = 'environment'        # 'environment' | 'logins' | 'optional'
    link: str = ''                    # external how-to, rendered as a link
    button: str = ''                  # label for the action or link control


def check_python() -> CheckItem:
    version = '.'.join(str(p) for p in sys.version_info[:3])
    ok = sys.version_info[:2] == REQUIRED_PYTHON
    detail = ('supported' if ok else
              'f2 needs 3.12.x - rebuild with `uv venv --python 3.12 .venv`')
    return CheckItem('python', f'Python {version}', ok, detail)


def check_venv() -> CheckItem:
    """A venv whose base interpreter moved away is the failure we have seen."""
    in_venv = sys.prefix != sys.base_prefix
    if not in_venv:
        return CheckItem('venv', 'Virtualenv', False,
                         'running the system Python - use .venv\\Scripts\\python.exe')
    home = ''
    cfg = Path(sys.prefix) / 'pyvenv.cfg'
    try:
        for line in cfg.read_text(encoding='utf-8').splitlines():
            if line.split('=', 1)[0].strip() == 'home':
                home = line.split('=', 1)[1].strip()
    except OSError:
        pass
    if home and not Path(home).exists():
        return CheckItem('venv', 'Virtualenv', False,
                         f'base interpreter is gone ({home}) - delete .venv and '
                         f'recreate it with `uv venv --python 3.12 .venv`')
    return CheckItem('venv', 'Virtualenv', True, 'venv ok')


def check_deps() -> CheckItem:
    missing = []
    for module, package in DEPENDENCIES.items():
        try:
            found = importlib.util.find_spec(module) is not None
        except (ImportError, ValueError):
            found = False
        if not found:
            missing.append(package)
    if missing:
        return CheckItem('deps', 'Dependencies', False,
                         f'missing {", ".join(missing)} - `uv pip install '
                         f'{" ".join(missing)}`')
    return CheckItem('deps', 'Dependencies', True,
                     f'{len(DEPENDENCIES)} packages ok')


def check_ffmpeg() -> CheckItem:
    missing = [tool for tool in ('ffmpeg', 'ffprobe') if not shutil.which(tool)]
    if missing:
        return CheckItem('ffmpeg', 'ffmpeg', False,
                         f'{" and ".join(missing)} not on PATH - merging and '
                         f'audio extraction will fail',
                         link='https://ffmpeg.org/download.html', button='Get ↗')
    return CheckItem('ffmpeg', 'ffmpeg', True, 'found on PATH')


def check_proxy() -> CheckItem:
    """Never reports a port nobody is listening on as usable."""
    config.reset_cache()          # an explicit check must really re-probe
    configured, source = config.configured_proxy()
    detected = config.detect_proxy()

    if configured and config.proxy_is_up(configured):
        return CheckItem('proxy', 'Proxy', True, f'{configured} (from {source})')
    if configured and detected:
        return CheckItem('proxy', 'Proxy', False,
                         f'{source} says {configured}, but nothing is listening '
                         f'there; {detected} is',
                         action='apply-proxy',
                         button=f'Use :{urllib.parse.urlsplit(detected).port}')
    if configured:
        return CheckItem('proxy', 'Proxy', False,
                         f'{source} says {configured}, but nothing is listening '
                         f'there - overseas sites will fail')
    if detected:
        return CheckItem('proxy', 'Proxy', True,
                         f'auto-detected {detected}, not saved yet',
                         action='apply-proxy',
                         button=f'Save :{urllib.parse.urlsplit(detected).port}')
    return CheckItem('proxy', 'Proxy', False,
                     'none found - going direct, fine unless YouTube/X/Instagram '
                     'are blocked where you are',
                     severity='optional')


def check_deno() -> CheckItem:
    """Optional on purpose: YouTube was verified working without deno."""
    found = shutil.which('deno')
    return CheckItem('deno', 'deno', bool(found),
                     'optional - YouTube works without it, install only if '
                     'yt-dlp asks for a JS runtime',
                     severity='optional', group='optional',
                     link='https://deno.land', button='How ↗')


def check_bbdown() -> CheckItem:
    exe = SCRIPTS_DIR / 'BBDown.exe'
    if exe.exists():
        return CheckItem('bbdown', 'BBDown', True, 'bundled at scripts/BBDown.exe',
                         severity='optional', group='optional')
    return CheckItem('bbdown', 'BBDown', False,
                     'optional - without it Bilibili downloads carry a watermark',
                     severity='optional', group='optional',
                     link='https://github.com/nilaoda/BBDown/releases',
                     button='How ↗')


def check_logins() -> list[CheckItem]:
    """One row per platform. Cookie counts only - values are never read out."""
    items = []
    for key, site in LOGIN_SITES.items():
        count = config.firefox_cookie_count(site.domain)
        if count:
            items.append(CheckItem(key, site.label, True,
                                   f'{count} cookies - {site.reward}',
                                   group='logins'))
        else:
            items.append(CheckItem(key, site.label, False, site.consequence,
                                   severity='optional', group='logins',
                                   action='open-login', button='Log in ↗'))
    for key, (label, note) in PUBLIC_SITES.items():
        items.append(CheckItem(key, label, True, note, group='logins'))
    return items


def run_checks() -> list[CheckItem]:
    """The single source of truth - both the CLI and the web page call this."""
    return [
        check_python(),
        check_venv(),
        check_deps(),
        check_ffmpeg(),
        check_proxy(),
        *check_logins(),
        check_deno(),
        check_bbdown(),
    ]


def blocking(items: list[CheckItem]) -> list[CheckItem]:
    """Failures that actually stop you. Optional failures never count."""
    return [i for i in items if not i.ok and i.severity == 'required']


def platform_summary(items: list[CheckItem]) -> tuple[int, int]:
    logins = [i for i in items if i.group == 'logins']
    return sum(1 for i in logins if i.ok), len(logins)


# ------------------------------------------------------------------ text view

_MARKS = {'ok': '[ok]', 'fail': '[!!]', 'skip': '[--]'}

_GROUP_TITLES = {
    'environment': 'Environment',
    'logins': 'Logins (Firefox only - we never see your password)',
    'optional': 'Optional tools',
}


def _pad(text: str, width: int) -> str:
    """Pad to a terminal column count - CJK labels take two columns each."""
    shown = sum(2 if unicodedata.east_asian_width(ch) in 'WF' else 1
                for ch in text)
    return text + ' ' * max(1, width - shown)


def render_text(items: list[CheckItem]) -> str:
    ready, total = platform_summary(items)
    lines = ['media-grabber setup', f'{ready} of {total} platforms ready', '']
    for group, title in _GROUP_TITLES.items():
        rows = [i for i in items if i.group == group]
        if not rows:
            continue
        lines.append(title)
        for item in rows:
            mark = _MARKS['ok'] if item.ok else (
                _MARKS['fail'] if item.severity == 'required' else _MARKS['skip'])
            lines.append(f'  {mark} {_pad(item.label, 15)}{item.detail}')
        lines.append('')
    stoppers = blocking(items)
    if stoppers:
        lines.append(f'{len(stoppers)} blocking issue(s):')
        lines.extend(f'  - {i.label}: {i.detail}' for i in stoppers)
    else:
        lines.append('Nothing blocking. Rows marked [--] are optional.')
    logins_missing = [i for i in items if i.group == 'logins' and not i.ok]
    if logins_missing:
        lines.append('')
        lines.append('To log in: run `python scripts/setup.py` for the guided page, '
                     'or open the site in Firefox yourself.')
        lines.append('Firefox must be closed when downloading or re-checking.')
    return '\n'.join(lines)


# --------------------------------------------------------------------- actions

def _firefox_path() -> str:
    found = shutil.which('firefox')
    if found:
        return found
    for candidate in (r'C:\Program Files\Mozilla Firefox\firefox.exe',
                      r'C:\Program Files (x86)\Mozilla Firefox\firefox.exe',
                      '/Applications/Firefox.app/Contents/MacOS/firefox',
                      '/usr/bin/firefox'):
        if Path(candidate).exists():
            return candidate
    return ''


def open_login(platform: str) -> bool:
    """Open one whitelisted login page in Firefox. Never handles credentials."""
    site = LOGIN_SITES.get(platform)
    if site is None:
        return False
    exe = _firefox_path()
    if exe:
        try:
            subprocess.Popen([exe, site.url])
            return True
        except OSError:
            pass
    try:
        webbrowser.get('firefox').open(site.url)
        return True
    except Exception:
        return False


def report_payload() -> dict:
    items = run_checks()
    ready, total = platform_summary(items)
    return {
        'summary': {'ready': ready, 'total': total,
                    'blocking': len(blocking(items))},
        'items': [asdict(i) for i in items],
    }


def handle_action(action: str, params: dict[str, list[str]]) -> tuple[int, dict]:
    """The only way the page can make anything happen. Fixed enum, no paths.

    Returns (status, payload). Anything unrecognised is refused before a single
    side effect runs.
    """
    if action not in ACTIONS:
        return 400, {'error': 'unknown action'}

    if action == 'recheck':
        return 200, report_payload()

    if action == 'open-login':
        platform = (params.get('platform') or [''])[0]
        if platform not in LOGIN_SITES:
            return 400, {'error': 'unknown platform'}
        if not open_login(platform):
            return 500, {'error': 'could not start Firefox - open the site yourself'}
        return 200, {'ok': True, 'platform': platform,
                     'note': 'Log in there, close Firefox, then Recheck.'}

    # apply-proxy takes no input at all: it saves whatever the probe found.
    detected = config.detect_proxy()
    if not detected:
        return 409, {'error': 'no proxy is listening right now'}
    config.save_proxy(detected)
    return 200, {'ok': True, 'proxy': detected}


# ------------------------------------------------------------------- web view

PAGE = """<!doctype html>
<meta charset="utf-8">
<title>media-grabber setup</title>
<style>
  :root{
    --bg:#faf9f7; --card:#fff; --line:#e5e3df; --line2:#d4d1cb;
    --fg:#1c1b19; --fg2:#6b6862; --fg3:#98948c;
    --ok:#3b6d51; --warn:#8a6a2f; --off:#b4b2a9;
  }
  @media (prefers-color-scheme:dark){
    :root{ --bg:#141412; --card:#1c1b19; --line:#2e2c29; --line2:#3d3a36;
           --fg:#eceae5; --fg2:#a3a09a; --fg3:#75726c;
           --ok:#7fb094; --warn:#c9a563; --off:#5a5854; }
  }
  *{box-sizing:border-box}
  body{margin:0;padding:32px;background:var(--bg);color:var(--fg);
       font:15px/1.6 -apple-system,BlinkMacSystemFont,"Segoe UI",system-ui,sans-serif}
  .wrap{max-width:640px;margin:0 auto}
  h1{font-size:19px;font-weight:500;margin:0}
  .sub{font-size:13px;color:var(--fg2);margin:2px 0 22px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:12px;
        padding:16px 20px;margin-bottom:14px}
  .card h2{font-size:15px;font-weight:500;margin:0 0 4px}
  .hint{font-size:13px;color:var(--fg2);margin:0 0 10px}
  .row{display:flex;align-items:center;gap:10px;padding:9px 0;border-bottom:1px solid var(--line)}
  .row:last-child{border-bottom:0}
  .dot{width:8px;height:8px;border-radius:50%;flex:none}
  .dot.ok{background:var(--ok)} .dot.warn{background:var(--warn)} .dot.off{background:var(--off)}
  .name{flex:1;font-size:14px}
  .note{font-size:13px;color:var(--fg2)}
  .muted{font-size:13px;color:var(--fg3)}
  button,a.act{font:inherit;font-size:13px;padding:4px 12px;border-radius:6px;
         border:1px solid var(--line2);background:transparent;color:var(--fg);
         cursor:pointer;text-decoration:none;white-space:nowrap;flex:none}
  button:hover,a.act:hover{background:var(--bg)}
  button.primary{border-color:var(--fg);}
  button[disabled]{opacity:.5;cursor:default}
  .foot{display:flex;align-items:center;gap:12px;margin-top:16px}
  code{font:13px/1.5 ui-monospace,SFMono-Regular,Consolas,monospace;color:var(--fg2)}
</style>
<div class="wrap">
  <h1>media-grabber setup</h1>
  <p class="sub" id="sub">checking…</p>

  <div class="card">
    <h2>Environment</h2>
    <p class="hint">Checked automatically. Fixable items have a button.</p>
    <div id="environment"></div>
  </div>

  <div class="card">
    <h2>Logins <span class="note" style="font-weight:400">— Firefox only</span></h2>
    <p class="hint">Opens the site in Firefox. Log in there, close Firefox, then recheck.
      We never see your password — only how many cookies Firefox already stored.</p>
    <div id="logins"></div>
  </div>

  <div class="card">
    <h2>Optional tools</h2>
    <p class="hint">Not required. Install only if you need that platform.</p>
    <div id="optional"></div>
  </div>

  <div class="foot">
    <button class="primary" id="recheck">Recheck all</button>
    <span class="muted" id="status">Firefox must be closed when rechecking</span>
  </div>
  <p class="muted" style="margin-top:18px">CLI equivalent: <code>python scripts/setup.py --check</code></p>
</div>
<script>
const $ = id => document.getElementById(id);
const say = text => { $('status').textContent = text; };

function dotClass(item){
  if (item.ok) return 'ok';
  return item.severity === 'required' ? 'warn' : 'off';
}

function makeRow(item){
  const row = document.createElement('div');
  row.className = 'row';

  const dot = document.createElement('span');
  dot.className = 'dot ' + dotClass(item);
  row.appendChild(dot);

  const name = document.createElement('span');
  name.className = 'name';
  name.appendChild(document.createTextNode(item.label));
  const inline = item.action || item.link || !item.ok;
  if (inline){
    const note = document.createElement('span');
    note.className = 'note';
    note.textContent = ' — ' + item.detail;
    name.appendChild(note);
  }
  row.appendChild(name);

  if (item.action){
    const button = document.createElement('button');
    button.textContent = item.button || 'Fix';
    if (item.action === 'apply-proxy') button.className = 'primary';
    button.onclick = () => runAction(item, button);
    row.appendChild(button);
  } else if (item.link){
    const link = document.createElement('a');
    link.className = 'act';
    link.href = item.link;
    link.target = '_blank';
    link.rel = 'noreferrer';
    link.textContent = item.button || 'How ↗';
    row.appendChild(link);
  } else {
    const note = document.createElement('span');
    note.className = item.ok ? 'note' : 'muted';
    note.textContent = item.ok ? item.detail
                               : (item.severity === 'optional' ? 'skip' : 'needs fixing');
    row.appendChild(note);
  }
  return row;
}

function render(report){
  $('sub').textContent = report.summary.ready + ' of ' + report.summary.total
    + ' platforms ready' + (report.summary.blocking
        ? ' · ' + report.summary.blocking + ' blocking issue(s)' : '');
  for (const group of ['environment','logins','optional']){
    const host = $(group);
    host.textContent = '';
    report.items.filter(i => i.group === group).forEach(i => host.appendChild(makeRow(i)));
  }
}

async function load(){
  say('checking…');
  const response = await fetch('/api/status');
  render(await response.json());
  say('Firefox must be closed when rechecking');
}

async function runAction(item, button){
  button.disabled = true;
  say('working…');
  const query = item.action === 'open-login'
    ? '?platform=' + encodeURIComponent(item.key) : '';
  const response = await fetch('/api/' + item.action + query, {method:'POST'});
  const body = await response.json().catch(() => ({}));
  if (!response.ok){
    say(body.error || 'that did not work');
    button.disabled = false;
    return;
  }
  if (item.action === 'open-login'){
    say(body.note || 'Log in, close Firefox, then Recheck.');
    button.disabled = false;
    return;
  }
  await load();
}

$('recheck').onclick = async () => {
  say('rechecking…');
  const response = await fetch('/api/recheck', {method:'POST'});
  render(await response.json());
  say('Firefox must be closed when rechecking');
};

load();
</script>
"""


class _Handler(BaseHTTPRequestHandler):
    server_version = 'media-grabber-setup'

    def log_message(self, fmt: str, *args: Any) -> None:
        pass                                  # the page is the output, not the log

    def _local_only(self) -> bool:
        """Loopback binding plus a Host check, so no other site can drive this."""
        host = (self.headers.get('Host') or '').rsplit(':', 1)[0].strip('[]')
        return host in ('127.0.0.1', 'localhost', '::1', '')

    def _reply(self, status: int, body: bytes, ctype: str) -> None:
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('Cache-Control', 'no-store')
        self.end_headers()
        self.wfile.write(body)

    def _reply_json(self, status: int, payload: dict) -> None:
        self._reply(status, json.dumps(payload, ensure_ascii=False).encode('utf-8'),
                    'application/json; charset=utf-8')

    def do_GET(self) -> None:
        if not self._local_only():
            self._reply_json(403, {'error': 'local access only'})
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == '/':
            self._reply(200, PAGE.encode('utf-8'), 'text/html; charset=utf-8')
        elif path == '/api/status':
            self._reply_json(200, report_payload())
        else:
            self._reply_json(404, {'error': 'not found'})

    def do_POST(self) -> None:
        if not self._local_only():
            self._reply_json(403, {'error': 'local access only'})
            return
        parts = urllib.parse.urlsplit(self.path)
        prefix = '/api/'
        if not parts.path.startswith(prefix):
            self._reply_json(404, {'error': 'not found'})
            return
        action = parts.path[len(prefix):]
        status, payload = handle_action(action, urllib.parse.parse_qs(parts.query))
        self._reply_json(status, payload)


def serve(host: str = '127.0.0.1', port: int = 8765) -> None:
    """Serve the page on the loopback interface only."""
    server = None
    for candidate in range(port, port + 20):
        try:
            server = HTTPServer((host, candidate), _Handler)
            break
        except OSError:
            continue
    if server is None:
        raise SystemExit(f'No free port between {port} and {port + 19}.')

    url = f'http://{host}:{server.server_port}/'
    print(f'media-grabber setup: {url}')
    print('Ctrl+C to stop.')
    try:
        webbrowser.open(url)
    except Exception:
        pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\nstopped')
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description='Check the environment and guide the logins.')
    parser.add_argument('--check', action='store_true',
                        help='print a text report and exit (1 if something blocks)')
    parser.add_argument('--port', type=int, default=8765,
                        help='port for the local page (default 8765)')
    args = parser.parse_args(argv)

    if args.check:
        items = run_checks()
        print(render_text(items))
        return 1 if blocking(items) else 0

    serve(port=args.port)
    return 0


if __name__ == '__main__':
    sys.exit(main())
