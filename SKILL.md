---
name: media-grabber
description: >-
  Downloads highest quality, watermark-free videos and images from YouTube,
  Twitter/X, Instagram, Bilibili, TikTok, Douyin, and Xiaohongshu.
  Also downloads WeChat Channels 微信视频号 from share links (weixin.qq.com/sph/...).
  Downloads music from Spotify (via YouTube match) and NetEase Cloud Music.
  Can search and download music by name from multiple sources (Migu, NetEase, Kuwo).
  Can also extract audio (MP3) from any video with --audio-only flag.
  Use when user says "download this video", "save this image", "grab this",
  "extract the audio/BGM", "download this song", "下载这首歌",
  or pastes a URL from any of these platforms.
  Do NOT use for streaming, format conversion, or video editing tasks.
---

# Media Grabber

Download videos and images at maximum quality from supported platforms.

## Platform Support

| Platform | Status | Notes |
|----------|--------|-------|
| YouTube | ✅ | Requires deno + Firefox cookies |
| Twitter/X | ✅ | gallery-dl, no login needed for public |
| Instagram | ✅ | Firefox cookies for HD, carousel supported |
| Bilibili | ✅ | BBDown TV API (no watermark), fallback yt-dlp (has watermark) |
| TikTok | ✅ | No watermark, auto re-encode to H.264 |
| Douyin | ✅ | f2 library, Firefox cookies, no watermark |
| Xiaohongshu | ✅ | SSR page scraping, Firefox cookies |
| Spotify | ✅ | spotdl (YouTube match + Spotify metadata), 320kbps MP3 |
| NetEase Cloud | ✅ | musicdl, multi-source (Migu/NetEase/Kuwo), up to FLAC |
| WeChat Channels 视频号 | ⚠️ 部分 | **仅分享链接** `weixin.qq.com/sph/…`；需 Firefox 登录腾讯元宝取 cookie。微信客户端内刷到的 feed 视频不支持（那需要中间人代理，见下） |
| Twitter/X 推文正文 | ✅ | 经 FxTwitter 取正文 → Markdown + 本地原图。带视频的推文额外走原管线下视频。**thread 不支持**——接口只返回单条，已探四条路实测确认 |
| 微信公众号文章 | ✅ | `mp.weixin.qq.com/s/…` → Markdown + 本地图片。无需登录；图片必须带防盗链 Referer |
| 知乎 | ❌ **当前不可用** | 代码与离线测试已就位，但本机实测三条入口（appview / zhuanlan / api v4）**全部 403**，四种 UA 均无效、Firefox 无 zhihu cookie。等有登录态再验证，勿当已支持能力宣传 |

文章类平台产出 `<标题>.md` + 同名 `_files/` 图片目录，md 内以相对路径引图。

## Prerequisites

**First time? Run the setup checker — it tells you exactly what's missing:**

```bash
.venv/Scripts/python.exe scripts/setup.py --check   # text report
.venv/Scripts/python.exe scripts/setup.py           # guided page in your browser
```

It verifies Python/venv/deps/ffmpeg, auto-detects the real proxy port, and shows which
sites still need a Firefox login (with what you lose by skipping each one).

```bash
# Create Python 3.12 venv (system Python 3.14 is incompatible with f2)
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe \
  yt-dlp gallery-dl f2 xhs browser-cookie3 playwright
.venv/Scripts/playwright.exe install chromium
# BBDown: already bundled at scripts/BBDown.exe (Bilibili TV API, no watermark)
# ffmpeg: download from https://ffmpeg.org
# deno: needed for YouTube JS challenges — https://deno.land
# Firefox: install and log in to Instagram, YouTube, Bilibili for cookies
#          also visit douyin.com and xiaohongshu.com to generate cookies
```

Ensure deno is in PATH (e.g. `~/.deno/bin`).

## Instructions

### Step 1: Identify Platform and Content Type

Parse the URL to determine platform and whether it's video or image content:

| URL Pattern | Platform | Default Type |
|-------------|----------|-------------|
| `youtube.com`, `youtu.be` | YouTube | video |
| `twitter.com`, `x.com` | Twitter/X | detect (video or image) |
| `instagram.com` | Instagram | detect (video, image, or carousel) |
| `bilibili.com`, `b23.tv` | Bilibili | video |
| `tiktok.com` | TikTok | video |
| `douyin.com`, `v.douyin.com` | Douyin | video |
| `xiaohongshu.com`, `xhslink.com` | Xiaohongshu | detect (video or images) |
| `open.spotify.com` | Spotify | music |
| `music.163.com`, `163cn.tv` | NetEase Cloud | music |
| `weixin.qq.com/sph/…` | WeChat Channels | detect (video or images) |
| `channels.weixin.qq.com` | WeChat Channels | **不支持** — 会明确报错提示改用分享链接 |
| `mp.weixin.qq.com/s/…` | 微信公众号 | article → Markdown + images |
| `zhihu.com`, `zhuanlan.zhihu.com` | 知乎 | article（**当前 403 不可用**） |

注意匹配顺序：`mp.weixin.qq.com` 必须排在 `weixin.qq.com` 之前，否则公众号链接会被视频号规则吞掉。

### Step 2: Download

Run `scripts/grab.py` with the URL. Use the skill's venv Python (system Python 3.14 is incompatible with f2):

**Output directories** — route by content type:
- Videos/images → `~/Downloads/Videos/`
- Music (Spotify, NetEase, --audio-only, --search) → `~/Downloads/Music/`

```bash
export PATH="$HOME/.deno/bin:$PATH"
# Download video/images
.venv/Scripts/python.exe scripts/grab.py "<URL>" --output ~/Downloads/Videos
# Download music (Spotify / NetEase URL)
.venv/Scripts/python.exe scripts/grab.py "<URL>" --output ~/Downloads/Music
# Extract audio only (MP3)
.venv/Scripts/python.exe scripts/grab.py "<URL>" --output ~/Downloads/Music --audio-only
# Search and download music by name
.venv/Scripts/python.exe scripts/grab.py --search "歌手 歌名" --output ~/Downloads/Music
```

The script automatically:
- Uses Firefox cookies for authentication (YouTube, Instagram, Bilibili)
- Selects best video + best audio and merges via ffmpeg
- Re-encodes non-H.264 video (HEVC, VP9, AV1) to H.264+AAC for Windows compatibility
- Sanitizes filenames for Windows
- Adds playlist index for carousel/multi-video posts
- Names files with title and platform tag

### Step 3: Verify and Report

The script auto-verifies and reports. If running manually:

```bash
ffprobe -v quiet -print_format json -show_streams "<file>"
```

Report to user:
```
Downloaded: [filename]
Platform: [platform]
Quality: [resolution] / [file size]
Location: [full path]
```

## Examples

### Example 1: YouTube video
User: "下载这个 https://youtube.com/watch?v=xxxxx"
Steps:
1. Detect: YouTube → video
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://youtube.com/watch?v=xxxxx" --output ~/Downloads`
3. Auto re-encodes VP9/AV1 → H.264+AAC if needed
Result: Best quality MP4 in Downloads folder

### Example 2: Instagram carousel
User: "下载这个 https://www.instagram.com/p/xxxxx"
Steps:
1. Detect: Instagram → carousel (multiple videos)
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://www.instagram.com/p/xxxxx" --output ~/Downloads`
3. Downloads all items with sequential numbering
Result: Video 1.mp4, Video 2.mp4, ... in Downloads

### Example 3: TikTok video (no watermark)
User: "下载这个 https://www.tiktok.com/@user/video/xxxxx"
Steps:
1. Detect: TikTok → video
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://www.tiktok.com/@user/video/xxxxx" --output ~/Downloads`
3. yt-dlp fetches watermark-free source, auto re-encodes HEVC → H.264
Result: No-watermark H.264 MP4 in Downloads

### Example 4: Douyin video
User: "下载这个 https://v.douyin.com/xxxxx/"
Steps:
1. Detect: Douyin → video
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://v.douyin.com/xxxxx/" --output ~/Downloads`
3. Uses f2 library with Firefox cookies, no watermark
Result: Best quality MP4 in Downloads folder

### Example 5: Xiaohongshu video
User: "下载这个 https://www.xiaohongshu.com/discovery/item/xxxxx"
Steps:
1. Detect: Xiaohongshu → video
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://www.xiaohongshu.com/discovery/item/xxxxx" --output ~/Downloads`
3. Uses xhs SDK with Playwright signing
Result: Video MP4 in Downloads folder

### Example 6: Xiaohongshu image post
User: "下载这个小红书图文 https://www.xiaohongshu.com/explore/xxxxx"
Steps:
1. Detect: Xiaohongshu → images
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://www.xiaohongshu.com/explore/xxxxx" --output ~/Downloads`
3. Downloads all images at original quality
Result: PNG images in Downloads folder

### Example 7: Extract audio from video (BGM)
User: "把这个视频的音乐提取出来 https://v.douyin.com/xxxxx/"
Steps:
1. Detect: Douyin → video
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://v.douyin.com/xxxxx/" --output ~/Downloads --audio-only`
3. Downloads video, extracts audio as MP3, deletes video
Result: High quality MP3 in Downloads folder

### Example 8: Spotify song
User: "下载这首歌 https://open.spotify.com/track/xxxxx"
Steps:
1. Detect: Spotify → music
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://open.spotify.com/track/xxxxx" --output ~/Downloads`
3. spotdl matches on YouTube, downloads 320kbps MP3 with Spotify metadata
Result: MP3 with album art and lyrics in Downloads folder

### Example 9: Search and download music by name
User: "帮我下载周杰伦的晴天"
Steps:
1. No URL → use --search
2. Run: `.venv/Scripts/python.exe scripts/grab.py --search "周杰伦 晴天" --output ~/Downloads`
3. Searches Migu/NetEase/Kuwo, downloads highest quality (up to FLAC)
Result: FLAC or high quality MP3 in Downloads folder

### Example 10: WeChat Channels 视频号（分享链接）
User: "下载这个视频号 https://weixin.qq.com/sph/xxxxx"
Prerequisite: Firefox 已登录 **腾讯元宝** (https://yuanbao.tencent.com) —— cookie 从那里读，不是从微信读。
Steps:
1. Detect: `weixin.qq.com/sph/` → wxchannels
2. Run: `.venv/Scripts/python.exe scripts/grab.py "https://weixin.qq.com/sph/xxxxx" --output ~/Downloads/Videos`
3. 两步解析（元宝解析接口 → 视频号 feed 接口），拿到直连地址后下载
Result: MP4 in Videos folder（分享链接返回的视频**未加密**，无需解密）

If the user pastes a `channels.weixin.qq.com/web/pages/feed?...` link instead, the script exits non-zero with a message telling them to use a share link — that path requires an MITM proxy and is out of scope for this skill.

### Example 11: Batch download
User: "把这几个都下载了" + multiple URLs
Steps:
1. Save URLs to temp file, one per line
2. Run: `.venv/Scripts/python.exe scripts/grab.py --batch urls.txt --output ~/Downloads`
3. Report each result
Result: All files downloaded with summary report

## Troubleshooting

### ⚠️ 所有平台都失败：`(uv internal error) Failed to spawn the python child process: entity not found`
**这条最先查** —— venv 挂了的话每个平台都跑不了，症状看起来却像是某个平台坏了。

Cause: `.venv` 是 uv 建的，`.venv/Scripts/python.exe` 只是个 trampoline（约 46KB），真解释器路径写在 `.venv/pyvenv.cfg` 的 `home=` 里**并且也被编译进了那个 exe**。机器换过用户名 / 基础 Python 被删或搬走 → 两处都指向不存在的目录。（2026-08-17 实际发生过：`home` 指向 `C:\Users\noone\...`，而当前用户是 `Admin`。）

Fix（**不用重装任何包**，site-packages 是完好的）：
```bash
# 1. 找一个真实存在的 3.12（系统 Python 3.14 与 f2 不兼容，必须 3.12）
uv python list | grep 3.12
# 2. 把 pyvenv.cfg 的 home= 和 version_info= 改成那个 3.12 的实际路径与版本
# 3. 用真解释器覆盖掉 trampoline（标准 venv 就是这么布局的，改 cfg 不够）
cp "<那个3.12目录>/python.exe"  .venv/Scripts/python.exe
cp "<那个3.12目录>/pythonw.exe" .venv/Scripts/pythonw.exe
# 4. 验证：必须打印 in_venv True
.venv/Scripts/python.exe -c "import sys;print(sys.version.split()[0], sys.prefix!=sys.base_prefix)"
```

### 境外平台全部连不上 / `Unable to connect to proxy`
**第二个该查的** —— 症状是 YouTube、X、Instagram、TikTok 全挂，而境内平台（B站/抖音/小红书）看着正常。

Cause: `grab.py` 顶部的 `PROXY` 常量硬编码了某个端口，而本机代理实际不在那个端口上。（2026-08-17 实测：常量写的是 `127.0.0.1:7890`，机器上真正 LISTENING 的是 `127.0.0.1:10808`。）

Fix: 先确认代理到底在哪个端口，再改常量（或设环境变量）：
```bash
netstat -ano | grep LISTENING | grep -E ":(7890|10808|10809|7897)"
# 逐个实测哪个真能出网
curl.exe -s -o /dev/null -w "%{http_code}\n" --proxy http://127.0.0.1:10808 https://www.youtube.com/
```
Note: **deno 缺失不会导致 YouTube 失败** —— 2026-08-17 实测，未装 deno、仅修正代理端口后 yt-dlp 正常取到元数据。撞到 YouTube 问题时先查代理，别先怪 deno。

### 视频号：缺少 yuanbao.tencent.com Cookie
Cause: 分享链接的解析走腾讯元宝的接口，cookie 从 **yuanbao.tencent.com** 读（不是从微信读）。
Fix: 用 Firefox 打开 https://yuanbao.tencent.com 登录，然后关闭 Firefox 再跑（browser_cookie3 读取时 Firefox 需关闭）。

### 视频号：提示"该链接需要中间人代理模式"
Cause: 传的是 `channels.weixin.qq.com/...` 这类 feed 页面链接。这类视频没有公开地址，必须靠代理劫持微信客户端流量才能拿到。
Fix: 改用**分享链接**（在微信里点分享→复制链接，形如 `weixin.qq.com/sph/…`）。若确实需要 feed 路径，用上游项目 https://github.com/ltaoo/wx_channels_download（需管理员权限 + 安装根证书）。

### Douyin download fails
Cause: Missing Firefox cookies or f2 library not installed
Fix: `pip install f2 browser-cookie3`, then visit douyin.com in Firefox and browse a few videos to generate cookies. Firefox must be closed when running grab.py.

### Xiaohongshu download fails
Cause: Missing cookies, note deleted, or SSR data format changed
Fix: Visit xiaohongshu.com in Firefox and browse some notes. Firefox must be closed when running grab.py. If the note returns "页面不见了", the content has been deleted.

### Spotify download fails
Cause: spotdl rate limited or YouTube match not found
Fix: Ensure proxy is working. If rate limited, wait 24h or change IP. The script uses custom Spotify API credentials to avoid shared rate limits.

### Music search returns no results
Cause: musicdl sources may be temporarily down
Fix: Try a different search query. musicdl searches Migu, NetEase, and Kuwo simultaneously — if one source is down, others may still work.

### YouTube "Sign in to confirm you're not a bot"
Cause: YouTube requires cookies + JS runtime
Fix: Ensure deno is installed and in PATH, and Firefox is logged into YouTube

### YouTube "n challenge solving failed"
Cause: deno needs remote components to solve YouTube JS challenges
Fix: grab.py already includes `--remote-components ejs:github`. If running yt-dlp directly, add this flag.

### Video won't play on Windows / no audio
Cause: Video encoded in HEVC/VP9/AV1 or audio in Opus — Windows player doesn't support these
Fix: grab.py auto re-encodes to H.264+AAC. If running yt-dlp directly, re-encode with:
`ffmpeg -i input.mp4 -c:v libx264 -crf 18 -preset fast -c:a aac -b:a 192k output.mp4`

### Chrome cookies "DPAPI" error
Cause: Chrome v127+ uses App-Bound Encryption on Windows, yt-dlp cannot decrypt
Fix: Use Firefox instead. grab.py defaults to `--cookies-from-browser firefox`.

### Bilibili only gives 480p/720p
Cause: Not logged in or not a premium member
Fix: Log in to Bilibili in Firefox. 4K/1080P高码率 requires 大会员.

### Instagram low resolution (750x600)
Cause: Not logged in
Fix: Log in to Instagram in Firefox for full resolution.

### gallery-dl "No suitable extractor"
Cause: Platform not supported by gallery-dl for this URL type
Fix: grab.py automatically falls back to yt-dlp.
