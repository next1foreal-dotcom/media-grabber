#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Media Grabber - Download videos/images at max quality without watermarks.

Usage:
  python grab.py <URL> [--output DIR] [--cookies-from-browser BROWSER]
  python grab.py --batch <FILE> [--output DIR]
"""

import subprocess, sys, os, re, argparse, json, asyncio
from pathlib import Path

import config

# Fix Windows console encoding
if sys.platform == 'win32':
    import io
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
    sys.stderr = io.TextIOWrapper(sys.stderr.buffer, encoding='utf-8', errors='replace')

PROXY = config.proxy()   # env, saved config, or a probed port; None = direct
BBDOWN = str(Path(__file__).parent / 'BBDown.exe')

PLATFORM_MAP = {
    r'youtube\.com|youtu\.be': 'youtube',
    r'twitter\.com|x\.com': 'twitter',
    r'instagram\.com': 'instagram',
    r'bilibili\.com|b23\.tv': 'bilibili',
    r'douyin\.com': 'douyin',
    r'tiktok\.com': 'tiktok',
    r'xiaohongshu\.com|xhslink\.com': 'xiaohongshu',
    r'open\.spotify\.com|spotify\.com': 'spotify',
    r'music\.163\.com|163cn\.tv': 'netease',
    r'mp\.weixin\.qq\.com': 'wxmp',
    r'weixin\.qq\.com': 'wxchannels',
    r'zhihu\.com': 'zhihu',
}

# Platforms saved as Markdown articles instead of media files
ARTICLE_PLATFORMS = {'wxmp', 'zhihu'}

# Platforms where gallery-dl is preferred for images
IMAGE_PREFER_GALLERY_DL = {'twitter', 'instagram'}

def get_firefox_cookie_string(domain):
    """Extract Firefox cookies for a domain as 'key=value; ...' string."""
    try:
        import browser_cookie3
        jar = browser_cookie3.firefox(domain_name=domain)
        return '; '.join(f'{c.name}={c.value}' for c in jar)
    except Exception as e:
        print(f"  Warning: Could not extract Firefox cookies for {domain}: {e}")
        return None

def _download_file(url, path):
    """Download a URL to a local file."""
    import requests
    r = requests.get(url, stream=True, proxies={'https': PROXY, 'http': PROXY}, timeout=60)
    r.raise_for_status()
    with open(path, 'wb') as f:
        for chunk in r.iter_content(8192):
            f.write(chunk)

def _parse_xhs_note_id(url):
    """Extract note_id and xsec_token from XHS URL."""
    if 'xhslink.com' in url:
        try:
            import requests
            r = requests.head(url, allow_redirects=True,
                              proxies={'https': PROXY, 'http': PROXY}, timeout=10)
            url = r.url
        except Exception:
            pass
    m = re.search(r'xiaohongshu\.com/(?:explore|discovery/item)/([a-f0-9]+)', url)
    note_id = m.group(1) if m else None
    tm = re.search(r'xsec_token=([^&]+)', url)
    xsec_token = tm.group(1) if tm else None
    return note_id, xsec_token

def download_bilibili(url, output_dir):
    """Download Bilibili video using BBDown TV API (no watermark), with Firefox cookie."""
    output_dir = Path(output_dir)
    before = set(output_dir.iterdir()) if output_dir.exists() else set()
    cookie = get_firefox_cookie_string('.bilibili.com')
    sessdata = ''
    if cookie:
        import re as _re
        m = _re.search(r'SESSDATA=([^;]+)', cookie)
        if m:
            sessdata = m.group(1)
    cmd = [BBDOWN, url, '-tv', '--work-dir', str(output_dir), '-e', 'hevc,av1,avc']
    if sessdata:
        cmd += ['--cookie', f'SESSDATA={sessdata}']
    print(f"  > BBDown -tv {url}" + (" (with cookie)" if sessdata else " (no cookie)"))
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        print(f"  BBDown TV API failed: {r.stderr[:200] if r.stderr else 'unknown error'}")
        return False, []
    new_files = [f for f in output_dir.iterdir()
                 if f not in before and f.is_file()
                 and f.suffix.lower() in ('.mp4', '.mkv', '.flv')]
    return bool(new_files), list(new_files)


def download_douyin(url, output_dir):
    """Download Douyin video using f2 library."""
    try:
        from f2.apps.douyin.handler import DouyinHandler
        from f2.apps.douyin.utils import AwemeIdFetcher
    except ImportError:
        print("  f2 not installed, skipping Douyin handler")
        return False, []

    cookie = get_firefox_cookie_string('.douyin.com')
    if not cookie:
        print("  No Douyin cookies found. Visit douyin.com in Firefox first.")
        return False, []

    async def _fetch():
        aweme_id = await AwemeIdFetcher.get_aweme_id(url)
        kwargs = {
            'headers': {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36',
                'Referer': 'https://www.douyin.com/',
            },
            'cookie': cookie,
            'proxies': {'http://': None, 'https://': None},
        }
        handler = DouyinHandler(kwargs)
        return await handler.fetch_one_video(aweme_id=aweme_id)

    try:
        result = asyncio.run(_fetch())
        output_dir = Path(output_dir)
        downloaded = []
        desc = re.sub(r'[\\/:*?"<>|]', '_', (result.desc or str(result.aweme_id))[:80])

        video_urls = result.video_play_addr
        if video_urls:
            out_path = output_dir / f'{desc} [Douyin].mp4'
            _download_file(video_urls[0], out_path)
            downloaded.append(out_path)
        else:
            images = result.images or []
            for i, img_url in enumerate(images):
                out_path = output_dir / f'{desc} [Douyin]_{i+1}.jpg'
                _download_file(img_url, out_path)
                downloaded.append(out_path)

        return bool(downloaded), downloaded
    except Exception as e:
        print(f"  Douyin handler failed: {e}")
        return False, []

def download_xiaohongshu(url, output_dir):
    """Download XHS note (images or video) by scraping SSR page data."""
    import requests as req

    cookie = get_firefox_cookie_string('.xiaohongshu.com')
    if not cookie:
        print("  No XHS cookies found. Visit xiaohongshu.com in Firefox first.")
        return False, []

    note_id, xsec_token = _parse_xhs_note_id(url)
    if not note_id:
        print(f"  Could not parse note_id from URL: {url}")
        return False, []

    try:
        # Fetch page HTML — XHS embeds note data in __INITIAL_STATE__
        page_url = f'https://www.xiaohongshu.com/explore/{note_id}'
        if xsec_token:
            page_url += f'?xsec_token={xsec_token}'
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
            'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
            'Cookie': cookie,
            'Referer': 'https://www.xiaohongshu.com/',
        }
        resp = req.get(page_url, headers=headers,
                       proxies={'https': PROXY, 'http': PROXY}, timeout=15)
        resp.raise_for_status()

        m = re.search(r'__INITIAL_STATE__\s*=\s*({.*?})\s*</script>', resp.text, re.DOTALL)
        if not m:
            print("  Could not find __INITIAL_STATE__ in page")
            return False, []

        import json as _json
        raw = m.group(1).replace('undefined', 'null')
        state = _json.loads(raw)
        note_map = state.get('note', {}).get('noteDetailMap', {})
        note = None
        for v in note_map.values():
            note = v.get('note', {})
            if note.get('title') or note.get('desc') or note.get('imageList'):
                break

        if not note or (not note.get('imageList') and not note.get('video')):
            print("  Note data not found or empty (may be deleted)")
            return False, []

        output_dir = Path(output_dir)
        title = re.sub(r'[\\/:*?"<>|]', '_', (note.get('title') or note_id)[:80])
        downloaded = []

        video = note.get('video', {})
        video_url = ''
        streams = video.get('media', {}).get('stream', {})
        # Prefer h265 (no watermark, higher res), h264 streams have WM_ prefix
        for codec in ('h265', 'h264'):
            candidates = [s for s in streams.get(codec, []) if s.get('masterUrl')]
            # Filter out watermarked streams (streamDesc starts with WM_)
            no_wm = [s for s in candidates if not s.get('streamDesc', '').startswith('WM_')]
            pool = no_wm or candidates
            if pool:
                # Pick highest resolution
                pool.sort(key=lambda s: s.get('width', 0) * s.get('height', 0), reverse=True)
                video_url = pool[0]['masterUrl']
                break
        if not video_url:
            origin_key = video.get('consumer', {}).get('originVideoKey', '')
            if origin_key:
                video_url = f'https://sns-video-bd.xhscdn.com/{origin_key}'
        if video_url:
            out_path = output_dir / f'{title} [XHS].mp4'
            _download_file(video_url, out_path)
            downloaded.append(out_path)
        else:
            imgs = note.get('imageList', [])
            for i, img in enumerate(imgs):
                img_url = img.get('urlDefault', '')
                if not img_url:
                    info_list = img.get('infoList', [])
                    if info_list:
                        img_url = info_list[-1].get('url', '')
                if not img_url:
                    continue
                ext = '.webp' if 'webp' in img_url else '.jpg'
                out_path = output_dir / f'{title} [XHS]_{i+1}{ext}'
                _download_file(img_url, out_path)
                downloaded.append(out_path)

        return bool(downloaded), downloaded
    except Exception as e:
        print(f"  XHS handler failed: {e}")
        return False, []

def download_wxchannels(url, output_dir):
    """Download WeChat Channels media from a share link (weixin.qq.com/sph/...)."""
    here = str(Path(__file__).parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import wx_channels

    if not wx_channels.is_share_url(url):
        if wx_channels.is_feed_page_url(url):
            print("  该链接需要中间人代理模式，本工具只支持视频号分享链接（weixin.qq.com/sph/...）")
        else:
            print("  无法识别的视频号链接，请使用分享链接（weixin.qq.com/sph/...）")
        return False, []

    cookie = get_firefox_cookie_string('.tencent.com')
    if not cookie:
        print("  缺少 yuanbao.tencent.com Cookie，请在 Firefox 中登录腾讯元宝（yuanbao.tencent.com）后重试")
        return False, []
    print(f"  Got yuanbao cookie ({len(cookie)} chars)")

    try:
        feed = wx_channels.fetch_share_feed(url, cookie)
        media = wx_channels.pick_media(feed)
    except Exception as e:
        print(f"  WeChat Channels parse failed: {e}")
        return False, []

    if not media['urls']:
        print("  该视频号内容未返回任何可下载地址")
        return False, []

    output_dir = Path(output_dir)
    title = re.sub(r'[\\/:*?"<>|]', '_', media['title'][:80]) or 'wxchannels'
    decode_key = media['decode_key']
    downloaded = []

    try:
        if media['kind'] == 'video':
            video_url = wx_channels.clean_video_url(media['urls'][0]) or media['urls'][0]
            out_path = output_dir / f'{title} [wxchannels].mp4'
            print(f"  Downloading video ({'encrypted' if decode_key else 'plain'})...")
            _download_file(video_url, out_path)
            if decode_key:
                print(f"  Decrypting first {wx_channels.ENC_LEN} bytes (ISAAC64)...")
                wx_channels.decrypt_file(str(out_path), decode_key)
            downloaded.append(out_path)
        else:
            for i, img_url in enumerate(media['urls']):
                out_path = output_dir / f'{title} [wxchannels]_{i+1}.jpg'
                _download_file(img_url, out_path)
                if decode_key:
                    wx_channels.decrypt_file(str(out_path), decode_key)
                downloaded.append(out_path)
    except Exception as e:
        print(f"  WeChat Channels download failed: {e}")
        return False, downloaded

    return bool(downloaded), downloaded

def download_article(url, output_dir, platform):
    """Save a post/article as Markdown + a local image folder.

    Returns (ok, files, has_video). has_video tells the caller the source also
    carries a video, which this handler records but does not download.
    """
    here = str(Path(__file__).parent)
    if here not in sys.path:
        sys.path.insert(0, here)
    import articles

    try:
        md_path, images, article = articles.save(url, platform, Path(output_dir))
    except Exception as e:
        print(f"  Article handler failed: {e}")
        return False, [], False

    print(f"\n  Saved article: {md_path.name}")
    print(f"  Platform:      {platform}")
    print(f"  Images:        {len(images)}")
    print(f"  Location:      {md_path}")
    return True, [md_path] + images, articles.has_video(article)


def download_spotify(url, output_dir):
    """Download Spotify track/album/playlist using spotdl."""
    cmd = [sys.executable, '-m', 'spotdl']
    creds = config.spotify_creds()
    if creds:
        cmd += ['--client-id', creds[0], '--client-secret', creds[1]]
    else:
        print("  No SPOTIFY_CLIENT_ID / SPOTIFY_CLIENT_SECRET set - using spotdl's "
              "own keys. Get yours at https://developer.spotify.com/dashboard")
    cmd += ['--format', 'mp3', '--bitrate', '320k',
            '--output', str(Path(output_dir) / '{title} - {artist}.{output-ext}'),
            url]
    env = os.environ.copy()
    if PROXY:
        env['HTTP_PROXY'] = PROXY
        env['HTTPS_PROXY'] = PROXY
    secrets = set(creds or ())
    print(f"  > {' '.join('***' if a in secrets else a for a in cmd)}")
    r = subprocess.run(cmd, env=env, timeout=300)
    return r.returncode == 0

def download_netease(url, output_dir):
    """Download NetEase Cloud Music playlist/song using musicdl."""
    return _musicdl_download(None, output_dir, playlist_url=url)

def search_and_download_music(query, output_dir):
    """Search and download music by name using musicdl (multi-source)."""
    return _musicdl_download(query, output_dir)

def _musicdl_download(query, output_dir, playlist_url=None):
    """Internal: use musicdl API to search/download music."""
    try:
        from musicdl import musicdl as mdl
        import shutil
        sources = ['MiguMusicClient', 'NeteaseMusicClient', 'KuwoMusicClient']
        client = mdl.MusicClient(music_sources=sources)

        if playlist_url:
            songs = client.parseplaylist(playlist_url)
        else:
            results = client.search(query)
            songs = []
            for slist in results.values():
                songs.extend(slist)

        if not songs:
            print("  No results found")
            return False

        # Download first result (or all for playlist)
        to_download = songs if playlist_url else songs[:1]
        client.download(to_download)

        # Move downloaded files to output_dir
        output_dir = Path(output_dir)
        for s in to_download:
            src = Path(s.save_path)
            if src.exists():
                dst = output_dir / src.name
                shutil.move(str(src), str(dst))
                print(f"\n  Downloaded: {dst.name}")
                print(f"  Location:   {dst}")
        return True
    except Exception as e:
        print(f"  musicdl failed: {e}")
        return False

def detect_platform(url):
    for pattern, name in PLATFORM_MAP.items():
        if re.search(pattern, url):
            return name
    return 'unknown'

def _resolve_cmd(cmd):
    """Replace tool names with python -m equivalents if not on PATH."""
    tool = cmd[0]
    replacements = {
        'yt-dlp': [sys.executable, '-m', 'yt_dlp'],
        'gallery-dl': [sys.executable, '-m', 'gallery_dl'],
    }
    if tool in replacements:
        # Try direct first, fall back to python -m
        try:
            subprocess.run([tool, '--version'], capture_output=True, check=True)
            return cmd
        except (FileNotFoundError, subprocess.CalledProcessError):
            return replacements[tool] + cmd[1:]
    return cmd

def run(cmd):
    cmd = _resolve_cmd(cmd)
    try:
        print(f"  > {' '.join(cmd)}")
    except UnicodeEncodeError:
        print(f"  > {' '.join(cmd)}".encode('utf-8', errors='replace').decode('utf-8'))
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return False, r.stderr.strip()
    return True, r.stdout.strip()

def probe_file(filepath):
    """Get video resolution and file size."""
    size = os.path.getsize(filepath)
    size_mb = f"{size / 1024 / 1024:.1f} MB"
    ok, out = run(['ffprobe', '-v', 'quiet', '-print_format', 'json', '-show_streams', filepath])
    if ok and out:
        try:
            data = json.loads(out)
            for s in data.get('streams', []):
                if s.get('codec_type') == 'video':
                    return f"{s['width']}x{s['height']}", size_mb
        except json.JSONDecodeError:
            pass
    return None, size_mb

def build_ytdlp_cmd(url, platform, output_dir, cookies_browser=None):
    cmd = ['yt-dlp',
           '-f', 'bestvideo+bestaudio/best',
           '--merge-output-format', 'mp4',
           '--windows-filenames',
           '--remote-components', 'ejs:github',
           '--replace-in-metadata', 'title', '[/\\\\⧸]', '_',
           '-o', str(Path(output_dir) / '%(title).100s [%(extractor)s] %(playlist_index|)s.%(ext)s')]

    if cookies_browser:
        cmd += ['--cookies-from-browser', cookies_browser]
    else:
        cmd += ['--cookies-from-browser', 'firefox']

    cmd.append(url)
    return cmd

def try_gallery_dl(url, output_dir):
    cmd = ['gallery-dl', '--dest', str(output_dir), url]
    return run(cmd)

def extract_audio(filepath):
    """Extract audio from video file as MP3."""
    filepath = Path(filepath)
    if filepath.suffix.lower() not in ('.mp4', '.mkv', '.webm'):
        return filepath
    mp3_path = filepath.with_suffix('.mp3')
    ok, msg = run(['ffmpeg', '-i', str(filepath), '-vn', '-c:a', 'libmp3lame', '-q:a', '0', '-y', str(mp3_path)])
    if ok and mp3_path.exists() and mp3_path.stat().st_size > 0:
        filepath.unlink()
        print(f"  Extracted audio: {mp3_path.name}")
        return mp3_path
    print(f"  Audio extraction failed, keeping video")
    mp3_path.unlink(missing_ok=True)
    return filepath

def download_one(url, output_dir, cookies_browser=None, audio_only=False):
    platform = detect_platform(url)
    print(f"\n[{platform}] {url}")

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)

    # Track files before download to find new ones
    before = set(output_dir.iterdir())

    def _post_process(files):
        files = [ensure_h264(f) for f in files if Path(f).is_file()]
        if audio_only:
            files = [extract_audio(f) for f in files]
        return files

    if platform in ARTICLE_PLATFORMS:
        ok, _files, _has_video = download_article(url, output_dir, platform)
        if not ok:
            print("  Article handler failed")
        return ok

    if platform == 'twitter':
        ok, _files, tweet_has_video = download_article(url, output_dir, platform)
        if ok and not tweet_has_video:
            return True
        if ok:
            print("  Post contains video, also fetching the media file...")
            before = set(output_dir.iterdir())
        else:
            print("  Article handler failed, falling back to media download...")

    # Platform-specific handlers (yt-dlp broken for these)
    if platform == 'douyin':
        ok, files = download_douyin(url, output_dir)
        if ok:
            report_results(_post_process(files), platform)
            return True
        print("  Douyin handler failed, trying yt-dlp as fallback...")

    if platform == 'xiaohongshu':
        ok, files = download_xiaohongshu(url, output_dir)
        if ok:
            report_results(_post_process(files), platform)
            return True
        print("  XHS handler failed, trying yt-dlp as fallback...")

    if platform == 'bilibili':
        ok, files = download_bilibili(url, output_dir)
        if ok:
            report_results(_post_process(files), platform)
            return True
        print("  BBDown failed, falling back to yt-dlp (will have watermark)...")

    if platform == 'wxchannels':
        ok, files = download_wxchannels(url, output_dir)
        if ok:
            report_results(_post_process(files), platform)
            return True
        print("  WeChat Channels handler failed")
        return False

    if platform == 'spotify':
        if download_spotify(url, output_dir):
            new_files = [f for f in output_dir.iterdir() if f not in before and f.is_file()]
            report_results(new_files, platform)
            return True
        print("  Spotify handler failed")
        return False

    if platform == 'netease':
        if download_netease(url, output_dir):
            new_files = [f for f in output_dir.iterdir() if f not in before and f.is_file()]
            report_results(new_files, platform)
            return True
        print("  NetEase handler failed")
        return False

    # For image-heavy platforms, try gallery-dl first
    if platform in IMAGE_PREFER_GALLERY_DL:
        ok, msg = try_gallery_dl(url, output_dir)
        if ok:
            new_files = set(output_dir.rglob('*')) - set(f for f in before if f.is_file())
            if new_files:
                report_results(new_files, platform)
                return True

    # Primary: yt-dlp
    cmd = build_ytdlp_cmd(url, platform, output_dir, cookies_browser)
    ok, msg = run(cmd)

    if not ok:
        # Fallback: gallery-dl if yt-dlp failed
        if platform not in IMAGE_PREFER_GALLERY_DL:
            print(f"  yt-dlp failed, trying gallery-dl...")
            ok, msg = try_gallery_dl(url, output_dir)

    if not ok:
        print(f"  FAILED: {msg[:200]}")
        return False

    new_files = [f for f in output_dir.iterdir() if f not in before and f.is_file()]
    new_files = _post_process(new_files)
    report_results(new_files, platform)
    return True

def ensure_h264(filepath):
    """Re-encode non-H.264 video to H.264 for Windows compatibility."""
    filepath = Path(filepath)
    if filepath.suffix.lower() not in ('.mp4', '.mkv', '.webm'):
        return filepath
    ok, out = run(['ffprobe', '-v', 'error', '-select_streams', 'v:0',
                   '-show_entries', 'stream=codec_name', '-of', 'csv=p=0', str(filepath)])
    if not ok:
        return filepath
    codec = out.strip().lower()
    if codec in ('h264', 'avc'):
        return filepath
    print(f"  Re-encoding {codec} → H.264...")
    tmp = filepath.with_stem(filepath.stem + '_h264')
    ok, msg = run(['ffmpeg', '-i', str(filepath), '-c:v', 'libx264', '-crf', '18',
                   '-preset', 'fast', '-c:a', 'aac', '-b:a', '192k', '-y', str(tmp)])
    if ok and tmp.exists() and tmp.stat().st_size > 0:
        filepath.unlink()
        tmp.rename(filepath)
        print(f"  Re-encoded to H.264 successfully")
    else:
        print(f"  Re-encode failed, keeping original")
        tmp.unlink(missing_ok=True)
    return filepath

def report_results(files, platform):
    for f in files:
        f = Path(f)
        if not f.is_file():
            continue
        res, size = probe_file(str(f))
        print(f"\n  Downloaded: {f.name}")
        print(f"  Platform:   {platform}")
        print(f"  Quality:    {res or 'image/audio'} / {size}")
        print(f"  Location:   {f}")

def main():
    parser = argparse.ArgumentParser(description='Download media at max quality')
    parser.add_argument('url', nargs='?', help='URL to download')
    parser.add_argument('--batch', help='File with URLs, one per line')
    parser.add_argument('--output', '-o', default='.', help='Output directory')
    parser.add_argument('--audio-only', '-a', action='store_true', help='Extract audio only (MP3)')
    parser.add_argument('--search', '-s', help='Search and download music by name')
    parser.add_argument('--cookies-from-browser', help='Browser to extract cookies from')
    args = parser.parse_args()

    if not args.url and not args.batch and not args.search:
        parser.print_help()
        sys.exit(1)

    if args.search:
        output_dir = Path(args.output)
        output_dir.mkdir(parents=True, exist_ok=True)
        ok = search_and_download_music(args.search, output_dir)
        sys.exit(0 if ok else 1)

    urls = []
    if args.batch:
        urls = [l.strip() for l in Path(args.batch).read_text().splitlines() if l.strip() and not l.startswith('#')]
    else:
        urls = [args.url]

    results = []
    for url in urls:
        ok = download_one(url, args.output, args.cookies_from_browser, args.audio_only)
        results.append((url, ok))

    # Summary
    if len(results) > 1:
        print(f"\n{'='*50}")
        print(f"Summary: {sum(1 for _,ok in results if ok)}/{len(results)} succeeded")
        for url, ok in results:
            print(f"  {'OK' if ok else 'FAIL'}: {url}")

    sys.exit(0 if all(ok for _,ok in results) else 1)

if __name__ == '__main__':
    main()
