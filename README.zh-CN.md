# X Space 录制器 (xspace-recorder)

[English](README.md) | 简体中文

[![Latest release](https://img.shields.io/github/v/release/Lloydly007/xspace-recorder?display_name=tag)](https://github.com/Lloydly007/xspace-recorder/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

一个轻量、无依赖后端的 **X（Twitter）Spaces 直播录制工具**：粘贴任意公开 Space 链接即可录制；每 30 分钟自动切片并无损转成可独立播放的 `.m4a`；支持 **边录边播**（录音同时当场试听）；直接保存官方 HLS 源流，**不二次压缩**。

非官方项目，与 X Corp. 无关联。适用于 Windows 10/11（图形界面基于标准库 `tkinter`）。

![X Space 录制器界面](docs/screenshot.png)

## 下载（Releases）

预构建包见 [最新 GitHub Release](https://github.com/Lloydly007/xspace-recorder/releases/latest)：

| 资源 | 说明 |
|---|---|
| `XSpaceRecorder.exe` | Windows x64 独立 GUI，无需安装 Python |
| `xspace-recorder-v1.3.0-windows-x64.zip` | 便携包：`XSpaceRecorder.exe` + 中英文 README + LICENSE |

仍需自备 **FFmpeg**（`ffmpeg.exe` 用于 AAC→M4A 无损转封装，`ffplay.exe` 用于边录边播）。可放在 `XSpaceRecorder.exe` 同目录、PATH，或在「设置」中指定；发布包未捆绑 ffmpeg/ffplay 二进制。

## 特性

- **任意公开 Space**：粘贴 `https://x.com/i/spaces/<id>`、`twitter.com/i/spaces/<id>` 分享链接（可带 `?s=20`）或直接填 ID；不绑定作者/固定流地址。
- **公开接口链，自动解析**：`guest/activate.json → AudioSpaceById → media_key → live_video_stream/status/{media_key} → dynamic_playlist.m3u8`。无需登录 Cookie 即可解析正在进行的公开 Space（详见 [docs/API.zh-CN.md](docs/API.zh-CN.md)）。
- **实时录制**：每 ~3 秒收一个 AAC 分片，按媒体序号去重、保序落盘，记录序列缺口；对分片下载重试、每 20 秒自动刷新播放地址。
- **每 30 分钟自动切片**（可调 1–240 分钟）：每段录满立即收尾并无损转封装为 `.m4a`（`ffmpeg -c:a copy`）；手动停止/空间结束也会立即收尾当前段。相邻切片无重叠无缺片。
- **边录边播**（v1.3）：录到约 3 个分片后自动试听；也可以随时点「▶ 边录边播（试听）」。实时跟随正在写入的 AAC 切片，切片切换时自动续播，录制收尾后自动退出。停止试听不影响录制。
- **未开播自动等待**：对尚未开始的空间可自动等待并开始录制。
- **历史录制管理**：打开文件夹、播放最新 M4A、把旧 AAC 批量转成 M4A。
- **原汁原味**：48 kHz 立体声 AAC（约 95–102 kbps）原样保存；M4A 只是无损容器转换。
- **可选命令行**：`xspace_record.py` 支持无界面录制，可配合任务计划/服务器使用（需图形界面时仍推荐 Windows）。

## 环境要求

| 组件 | 说明 |
|---|---|
| Python | 3.10+（在 Python 3.13 上测试；GUI 用标准库 `tkinter`） |
| Python 包 | `requests`（见 `requirements.txt`） |
| ffmpeg | 用于 AAC→M4A 无损转封装；`ffplay` 用于边录边播。可放在 PATH，或 `D:\ffmpeg\bin` / `C:\ffmpeg\bin`，或在 GUI「设置」中指定 `ffmpeg.exe`（同目录需有 `ffplay.exe`）；也可用环境变量 `FFMPEG_PATH` / `FFPLAY_PATH` |
| 网络 | 需要能访问 `api.x.com` / `x.com` / `*.video.pscp.tv`。本机有系统/环境代理时 GUI 会自动检测；也可在「设置」或 `--proxy` 手动指定 |

安装：

```powershell
git clone https://github.com/Lloydly007/xspace-recorder.git
cd xspace-recorder
python -m pip install -r requirements.txt
```

## 快速开始（GUI）

- 双击 `start_gui.bat`，或运行 `python xspace_gui.py`
- 在「Space 链接 / ID」粘贴任意公开空间链接 → 可点「解析」查看标题/主持人/听众/media_key/流地址 → 点 **「● 开始录制」**
- 默认设置：
  - 每 **30** 分钟自动切片保存（自动转 M4A）
  - 未开播时自动等待
  - 录制时自动开启试听（边录边播）
- 录制中点「■ 停止」会立即把当前段转成 M4A；空间结束或 40 秒没有新分片也会自动收尾。
- 「历史录制」页签：双击一行打开文件夹；选中后「▶ 播放最新 M4A」；旧 `.aac` 可一键转 M4A。
- 右上角「设置」：HTTP 代理、ffmpeg 路径、AudioSpaceById queryId（X 前端更新失效时用）。

## 使用命令行

```powershell
# 解析并录制：默认每 30 分钟切片 + 每段自动转 M4A
python xspace_record.py "https://x.com/i/spaces/<SPACE_ID>" --out "recordings/my_space"

# 仅解析
python xspace_record.py "https://x.com/i/spaces/<SPACE_ID>" --resolve-only

# 已拿到 m3u8（如从浏览器 DevTools Network）时跳过解析直接录
python xspace_record.py --playlist "<dynamic_playlist.m3u8?type=live>" --out "recordings/direct"

# 命令行录制时另开终端边录边播试听（AacLivePlayer）
python xspace_player.py "recordings/my_space/xxx_part01.aac" --state "recordings/my_space/state.json"
```

常用参数：`--slice-minutes 30`（0=单文件）、`--no-mux`、`--interval 1.0`、`--stale 40`、`--max-seconds N`、`--proxy http://127.0.0.1:7890`、`--query-id ...`、`--cookie "auth_token=...; ct0=..."`（仅当未来公开接口要求登录时使用）。

## 输出结构

```text
recordings/<标题>_<时间戳>/
├── <name>_part01.m4a     # 每 30 分钟一段，可直接播放（无损转封装）
├── <name>_part01.aac     # 该段原始 AAC 备份
├── <name>_part02.m4a
├── <name>_part02.aac
├── segments/             # 每 ~3 秒一个原始分片备份（00006131.aac ...）
├── timeline.jsonl        # 每个分片的 seq、slice、时间戳、EXTINF 时长、字节、URL
├── meta.json             # 切片列表、总时长、总字节、缺口
├── state.json            # 实时进度（边录边播靠 current_slice_file 跟随）
├── space_info.json       # 标题/主持人/听众/media_key/播放状态
├── playlist_url.txt      # 当前 m3u8（自动刷新）
└── recorder.log          # GUI 录制日志
```

占用约为音频本身的 2–3 倍；全部收尾并确认可播放后，可删除 `segments/` 与 `.aac` 只保留 `.m4a`。

## 音质说明

- 官方 `audio-space` 直播源为 **AAC-LC，48 kHz 立体声，约 95–102 kbps**（每 ~3.0 秒分片约 43–45 KB）。
- 本工具**直接保存原始 AAC 字节**；`.m4a` 仅用 ffmpeg 做无损转封装（`-c:a copy`），不会重新编码。
- 与 X 官方网页播放器听到的是同一份源码流。对以语音为主的 Spaces 来说清晰够用；但它不是无损音乐级——**源流上限约 100 kbps**，任何工具都无法从中恢复不存在的细节。

## 工作原理（简述）

1. `POST /1.1/guest/activate.json` 取 guest token（公开 Web 客户端 bearer）。
2. `GET /graphql/<queryId>/AudioSpaceById?variables={"id":"<spaceId>",...}` 取 `data.audioSpace.metadata`（标题、状态、`media_key`、主持人、听众等）。
3. `GET /1.1/live_video_stream/status/<media_key>` 取 `source.noRedirectPlaybackUrl`（低延迟 HLS `dynamic_playlist.m3u8?type=live`）。
4. 每秒轮询该 m3u8（滑窗约 4 个分片，每片 ~3 秒，`#EXT-X-START:TIME-OFFSET:-8.00`），按 `MEDIA-SEQUENCE` 下载新分片。

更完整的接口字段、遥测泄漏点与相邻端点见 [docs/API.zh-CN.md](docs/API.zh-CN.md)。  
**注意**：`AudioSpaceById` 的 `queryId` 会随 X 前端发版轮换；失效时在 DevTools 任一 `AudioSpaceById` 请求中取新值，通过「设置」/`--query-id` 覆盖，或用 `--playlist` 直接录。

## 项目结构

```text
xspace-recorder/
├── xspace_gui.py        # tkinter 图形界面（解析/录制/进度/历史/设置/边录边播控制）
├── xspace_record.py     # CLI：解析 Space + 录制入口；XSpaceClient / 查询常量
├── record_space.py      # 核心录制器：HLS 轮询、分片下载、30 分钟切片、M4A 转封装
├── xspace_player.py     # 边录边播：tail 增长切片 + ffplay stdin 管道播放，跟随切片切换
├── start_gui.bat        # Windows 启动脚本
├── requirements.txt
├── assets/              # 应用图标
├── docs/                # 截图 & API 笔记
├── CHANGELOG.md
├── LICENSE              # MIT
└── .gitignore
```

## 同类项目

生态里已有不少同类项目（星数/最近推送为 2026-12-21 GitHub API 查询）：

| 项目 | 星数 / 最近更新 | 侧重 |
|---|---:|---|
| [HoloArchivists/twspace-dl](https://github.com/HoloArchivists/twspace-dl) | ★571 · 2024-11 | 最知名的 Python 库/CLI（含 Gooey GUI），GPL-2.0；较老，需留意接口变化 |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) `TwitterSpacesIE` | ★217k · 2026-12 | 通用下载器，内置 Space 直播/回放支持；需自备 cookies/格式设置 |
| [HoloArchivists/tslazer](https://github.com/HoloArchivists/tslazer) | ★45 · 2024-07 | 多线程 CLI；README 说明 2023 年后需 cookies |
| [jamesalmeida/spaces-listener](https://github.com/jamesalmeida/spaces-listener) | ★3 · 2026-02 | yt-dlp 录制 + Whisper 转写 + 可选摘要 |
| [robbie-wasabi/xspacecadet](https://github.com/robbie-wasabi/xspacecadet) | ★14 · 2024-12 | bot 加入 Space 录音、跟踪当前发言人、转写总结 |
| [posobiak-star/x-space-recorder](https://github.com/posobiak-star/x-space-recorder) | ★0 · 2026-11 | 较新的 Windows GUI（WebView2 + yt-dlp）：直播/回放、从开播回溯、缺口补全、多格式/主题 |
| [wodeche/twitter-space-downloader](https://github.com/wodeche/twitter-space-downloader) | ★7 · 2024-11 | Chrome 扩展，下载 Space 音频 |
| [qx0657/x-space-downloader](https://github.com/qx0657/x-space-downloader) | ★0 · 2026-11 | Chrome MV3 扩展：回放保存、发言时间线、转写摘要 |

**本项目的差异点**：每 **30 分钟自动无损切片**（每段立即成为可播放 M4A）；**边录边播**（跟随增长中的切片播放，跨切片自动续播）；纯 `tkinter` 单文件 GUI，不依赖 yt-dlp/WebView2/扩展；实测可用无 Cookie 公开接口；MIT 许可。并非最早或功能最全（如需回放回溯、说话人识别/转写，上述项目可能更合适）。

## 常见问题

- **解析报 404 / queryId 失效**：从 DevTools 里任一 `AudioSpaceById` 请求复制 `/graphql/<这一段>/AudioSpaceById` 中的 `<这一段>` 填到「设置 → AudioSpaceById queryId」。
- **提示空间不在直播**：本工具只录正在直播的 Space；已结束且官方回放关闭的内容无法补录。
- **不能试听 / 没有生成 M4A**：确认 `ffmpeg.exe` 与 `ffplay.exe` 可用（PATH 或「设置」路径同目录）。
- **试听延迟约 10–15 秒**：来自约 180 KB（≈12 秒）预缓冲 + ffplay 缓冲；可在 `xspace_player.py` 调 `prebuffer_bytes`（更小延迟、更易卡顿）。
- **记录有序列缺口（gaps）**：长时间断网或播放列表窗口过期导致；`state.json`/`meta.json` 的 `gaps` 与 `recorder.log` 可定位。
- **数据与隐私**：`recordings/`、`xspace_tool_settings.json`、`*.har`、`current_playlist_url.txt`、日志均已在 `.gitignore` 中排除，不会被提交。

## 使用须知

- 请仅录制你有权录制/保存的内容，并遵守 X 的服务条款及所在地区法律；不要公开传播他人未授权内容或隐私。
- 本项目依据 2026-12-19 观测到的公开 Web 客户端行为实现；X 随时可能改动接口/鉴权/queryId/流格式。如失效欢迎提 Issue / PR。

## License

[MIT](LICENSE)
