# media-grabber

一个命令行下载器：丢一个链接进去，拿到**最高画质、无水印**的视频或图片。

也可以当作 [Claude Code](https://claude.com/claude-code) 的 skill 用（仓库里带 `SKILL.md`），让 AI 助手直接帮你下载。

```bash
python scripts/grab.py "https://www.bilibili.com/video/BV1xx411c7mD" --output ~/Downloads
```

---

## ⚠️ 先读这段，否则多数平台会「能跑但拿不到好东西」

本工具**从 Firefox 读取登录态**（cookie）。没有登录态时，很多平台会静默降级：

| 症状 | 真实原因 |
|---|---|
| B站只能下到 480p / 720p | 未登录，1080P+ 需要账号（4K 需大会员） |
| Instagram 图片糊（750×600） | 未登录，登录后才给原始分辨率 |
| YouTube 提示「确认你不是机器人」 | 未登录，需要 Firefox cookie |
| 视频号提示缺少 Cookie | 需要登录腾讯元宝 |

**为什么只支持 Firefox**：Chrome 从 v127 起启用 App-Bound Encryption，Edge 需要管理员权限，两者的 cookie 都无法在普通权限下读取。这是浏览器的限制，不是本工具能绕开的。

**做法**：用 Firefox 登录你要用的站点，然后**关闭 Firefox** 再运行（读取 cookie 时数据库需要未被占用）。

**不确定自己缺什么？跑一下体检：**

```bash
.venv/Scripts/python.exe scripts/setup.py
```

它会开一个本地页面，逐项告诉你环境是否就绪、哪些站还没登录、不登会损失什么，并自动探测你机器上真实的代理端口。加 `--check` 则输出纯文本报告，不开浏览器。

它**不会**要你输入任何账号密码 —— 登录始终由你在 Firefox 里自己完成，本工具只读取 Firefox 已经存好的 cookie，且只判断有无、从不显示内容。

---

## 支持的平台

| 平台 | 状态 | 说明 |
|---|---|---|
| YouTube | ✅ | 登录后可取会员/年龄限制内容。deno 非必需（实测未装也能下）|
| Twitter / X | ✅ | 公开内容无需登录 |
| Instagram | ✅ | 需登录才有原图；支持多图轮播 |
| Bilibili | ✅ | 走 BBDown TV 接口（无水印）；yt-dlp 兜底 |
| TikTok | ✅ | 无水印，自动转码 H.264 |
| 抖音 Douyin | ✅ | 无水印，需 Firefox cookie |
| 小红书 | ✅ | 视频与图文均可，需 Firefox cookie |
| Spotify | ✅ | 经 YouTube 匹配 + Spotify 元数据，320kbps |
| 网易云音乐 | ✅ | 多源（咪咕/网易/酷我），最高可到 FLAC |
| **微信视频号** | ⚠️ **仅分享链接** | 见下方专节 |

任意视频都可以加 `--audio-only` 只提取 MP3。

### 文章类内容 → Markdown + 本地图片

丢一个链接，产出 `<标题>.md` 和同名 `_files/` 图片目录，md 里用相对路径引图，图片并发下载。

| 平台 | 状态 | 说明 |
|---|---|---|
| Twitter / X 推文 | ✅ | 正文转 Markdown，图片下**原图**。长文（X Article）保留标题层级、列表、行内链接。带视频的推文会额外下视频 |
| 微信公众号文章 | ✅ | `mp.weixin.qq.com/s/…`，无需登录，图片自动处理防盗链 |
| 知乎 | ❌ **暂不可用** | 代码已就位，但实测三条入口全部返回 403（四种 UA 均无效）。等有可用的登录态再启用——**不要当作已支持的能力** |

**thread（连推）不支持**：上游接口只返回单条推文，探过四条路径都拿不到整串。遇到连推只会存你给的那一条，并在文末注明。

### 微信视频号的边界（重要）

只支持**分享链接**：`https://weixin.qq.com/sph/xxxxx`（在微信里点分享 → 复制链接）。

- **前置**：Firefox 登录 [腾讯元宝](https://yuanbao.tencent.com) —— 解析走的是元宝的接口，cookie 从那里读，**不是从微信读**。
- **不支持**：`channels.weixin.qq.com/...` 这类客户端内的 feed 链接。那些视频没有公开地址，必须靠中间人代理劫持微信客户端流量才能拿到。传这种链接会明确报错而不是静默失败。
- 需要 feed 路径的请用上游项目 [ltaoo/wx_channels_download](https://github.com/ltaoo/wx_channels_download)（需管理员权限 + 安装根证书）。

---

## 安装

**必须用 Python 3.12** —— 3.13/3.14 与 `f2`（抖音）不兼容。

```bash
git clone https://github.com/next1foreal-dotcom/media-grabber.git
cd media-grabber

# 推荐用 uv
uv venv --python 3.12 .venv
uv pip install -r requirements.txt
.venv/Scripts/playwright install chromium     # 小红书签名需要

# 或用标准 venv
python3.12 -m venv .venv && .venv/Scripts/pip install -r requirements.txt
```

装完先跑一次体检确认环境就绪：

```bash
.venv/Scripts/python.exe scripts/setup.py --check
```

另需自行安装（**不随本仓库分发**）：

| 工具 | 用途 | 获取 |
|---|---|---|
| ffmpeg | 合并音视频、转码、提取音频 | https://ffmpeg.org |
| deno | **可选** — 仅当 yt-dlp 明确要求 JS 运行时才装 | https://deno.land |
| BBDown | B站无水印下载 | https://github.com/nilaoda/BBDown → 放到 `scripts/BBDown.exe` |

### Spotify 需要自备 API 凭据

```bash
export SPOTIFY_CLIENT_ID=your_id
export SPOTIFY_CLIENT_SECRET=your_secret
```

在 [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) 免费申请。不设置的话 spotdl 会走它的默认凭据（可能撞共享限流）。

---

## 用法

```bash
# 视频 / 图片
python scripts/grab.py "<URL>" --output ~/Downloads/Videos

# 只要音频（任意视频 → MP3）
python scripts/grab.py "<URL>" --output ~/Downloads/Music --audio-only

# 按歌名搜索下载
python scripts/grab.py --search "周杰伦 晴天" --output ~/Downloads/Music

# 批量（一行一个 URL）
python scripts/grab.py --batch urls.txt --output ~/Downloads

# 指定从哪个浏览器取 cookie（默认 firefox）
python scripts/grab.py "<URL>" --cookies-from-browser firefox
```

脚本会自动：选最佳画质并用 ffmpeg 合流、把 HEVC/VP9/AV1 转成 H.264+AAC（Windows 播放器兼容）、清洗 Windows 非法文件名、给多图内容加序号。

---

## 故障排查

**所有平台都失败，报 `Failed to spawn the python child process`**
虚拟环境坏了（常见于换过用户名、或基础 Python 被删）。这个症状看起来像某个平台坏了，实际是全局的。重建即可：

```bash
rm -rf .venv && uv venv --python 3.12 .venv && uv pip install -r requirements.txt
```

**cookie 读不出来** — 确认用的是 Firefox，且运行前已**完全关闭** Firefox。

**B站只有 480p/720p** — 未登录。Firefox 登录 B站；4K 与 1080P 高码率需要大会员。

**视频号提示缺少 Cookie** — Firefox 登录 https://yuanbao.tencent.com 后重试。

**下载的视频在 Windows 上没声音/放不了** — 通常是编码问题，脚本会自动转码；若手动处理：
```bash
ffmpeg -i in.mp4 -c:v libx264 -crf 18 -preset fast -c:a aac -b:a 192k out.mp4
```

---

## 致谢

微信视频号模块移植自 **[ltaoo/wx_channels_download](https://github.com/ltaoo/wx_channels_download)**（分享链接解析流程与 ISAAC64 解密算法）。该项目的视频号解密研究又建立在 [WechatVideoSniffer2.0](https://github.com/kanadeblisst00/WechatVideoSniffer2.0) 和 [WechatSphDecrypt](https://github.com/Hanson/WechatSphDecrypt) 之上。

实际的下载与解析工作由这些优秀的开源工具完成：[yt-dlp](https://github.com/yt-dlp/yt-dlp)、[gallery-dl](https://github.com/mikf/gallery-dl)、[f2](https://github.com/Johnserf-Seed/f2)、[xhs](https://github.com/ReaJason/xhs)、[BBDown](https://github.com/nilaoda/BBDown)、[spotdl](https://github.com/spotDL/spotify-downloader)、[musicdl](https://github.com/CharlesPikachu/musicdl)。本项目是它们之上的一层调度。

## 许可

MIT License **+ Commons Clause v1.0** —— 可自由使用、修改、分发，但**不得用于商业销售**（不得提供价值主要来源于本软件功能的收费产品或服务）。

该条款继承自上游 `wx_channels_download`，详见 [LICENSE](LICENSE)。

## 免责声明

本项目仅用于技术交流与学习研究。请遵守各平台的服务条款及所在地法律法规，仅下载你有权下载的内容，请勿用于任何非法用途，亦不得侵犯他人著作权。下载并使用即视为你已知晓并同意，一切后果自负。
