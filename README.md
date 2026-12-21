# X Space Recorder

[English](README.md) | [简体中文](README.zh-CN.md)

[![Latest release](https://img.shields.io/github/v/release/Lloydly007/xspace-recorder?display_name=tag)](https://github.com/Lloydly007/xspace-recorder/releases/latest)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-blue.svg)](https://www.python.org/)

A lightweight, local **X (Twitter) Spaces recorder** for Windows: paste any public Space link to record it; get **automatic 30-minute slices, each remuxed to a standalone `.m4a`**; and **listen live while recording**. It saves the official HLS audio stream untouched — no re-encoding, no browser capture, no system sound card.

> Unofficial project; not affiliated with X Corp. The UI is currently Chinese; the CLI/API are language-neutral. See [Notes](#notes).

![X Space Recorder UI](docs/screenshot.png)

## Download (Releases)

Prebuilt packages are attached to the [latest GitHub Release](https://github.com/Lloydly007/xspace-recorder/releases/latest):

| Asset | What it is |
|---|---|
| `XSpaceRecorder.exe` | Standalone Windows x64 GUI. No Python installation needed. |
| `xspace-recorder-v1.3.0-windows-x64.zip` | Portable ZIP: `XSpaceRecorder.exe` + READMEs + LICENSE. |

You still need **FFmpeg** (`ffmpeg.exe` for AAC→M4A remux, `ffplay.exe` for live monitoring). Put them next to `XSpaceRecorder.exe`, in `PATH`, or set their location in **Settings**. No ffmpeg/ffplay binaries are bundled in the release.

Run from source instead:

```powershell
git clone https://github.com/Lloydly007/xspace-recorder.git
cd xspace-recorder
python -m pip install -r requirements.txt
python xspace_gui.py        # or double-click start_gui.bat
```

## Features

- **Any public Space**: paste `https://x.com/i/spaces/<id>`, a `twitter.com/i/spaces/<id>` link (including `?s=...` share links), or just the ID. Nothing is tied to a particular host or stream URL.
- **Public API chain, auto-resolved**: `guest/activate.json → AudioSpaceById → media_key → live_video_stream/status/{media_key} → dynamic_playlist.m3u8`. Works for live public Spaces without login cookies (as of 2026-12-19). Details: [docs/API.md](docs/API.md).
- **Live recording**: downloads one AAC segment roughly every 3 seconds, deduplicates by media sequence, keeps order, records gaps, retries failed segment requests and refreshes the playback URL every 20 seconds.
- **Automatic 30-minute slices** (1–240 min configurable): when a slice reaches its limit it is immediately finalized and **losslessly remuxed to `.m4a`** (`ffmpeg -c:a copy`). Stopping manually or the Space ending finalizes the current slice too. Adjacent slices have no overlap and no missing audio.
- **Listen while recording** (v1.3): after about 3 segments the app can start playback automatically; or press **▶ 边录边播（试听）** at any time. It tails the growing AAC slice, feeds `ffplay` through stdin, follows the next slice at slice boundaries, and exits when the recording is finalized. Stopping playback never stops recording. Works for background CLI recordings as well.
- **Wait for scheduled Spaces**: if the Space has not started yet, the GUI can poll and begin recording automatically when it goes live.
- **Recording history**: open recording folders, play the newest M4A, or batch-convert old AAC files to M4A.
- **Source quality preserved**: 48 kHz stereo AAC at ~95–102 kbps is stored as-is; the M4A is only a lossless container change.
- **CLI included**: `xspace_record.py` runs headless; `xspace_player.py` provides the same live monitoring engine from a terminal.

## Requirements

| Component | Notes |
|---|---|
| Windows 10/11 | GUI uses Python's standard `tkinter`; CLI is pure Python (Linux/macOS should work for the CLI, untested) |
| Python | 3.10+ (tested on 3.13) when running from source |
| `requests` | Only third-party Python dependency (`requirements.txt`) |
| FFmpeg + FFplay | `ffmpeg.exe` for lossless AAC→M4A remux, `ffplay.exe` for listen-while-recording. Found in `PATH`, next to the app/script, `D:\ffmpeg\bin` / `C:\ffmpeg\bin`, or via `FFMPEG_PATH` / `FFPLAY_PATH` / GUI Settings |
| Network | Access to `api.x.com`, `x.com`, `*.video.pscp.tv`. Uses environment/system HTTP proxy automatically; override in Settings or with `--proxy` |

## Quick start (GUI)

1. Double-click `XSpaceRecorder.exe` (portable build) or `start_gui.bat` / `python xspace_gui.py` (from source).
2. Paste a Space link or ID into **Space 链接 / ID**, optionally press **解析** (Resolve) to see title, hosts, speakers, listeners, `media_key` and the resolved playlist URL.
3. Press **● 开始录制** (Start recording). Defaults:
   - slice every **30** minutes and remux each finished slice to M4A;
   - wait for upcoming Spaces to start;
   - auto-start live monitoring once a few segments are written.
4. Press **■ 停止** to stop: the current slice is finalized into M4A immediately. Ending the Space or 40 seconds without new segments also finalizes automatically.
5. **历史录制** (History): double-click a row to open its folder; **▶ 播放最新 M4A** plays it (for an in-progress row this starts live monitoring); **把旧 AAC 转成 M4A** converts older raw files.
6. **设置** (Settings): HTTP proxy, ffmpeg path, and `AudioSpaceById` queryId (only needed if X rotates it).

## CLI

```powershell
# Resolve and record (default: 30-minute slices + M4A for each slice)
python xspace_record.py "https://x.com/i/spaces/<SPACE_ID>" --out "recordings/my_space"

# Resolve only
python xspace_record.py "https://x.com/i/spaces/<SPACE_ID>" --resolve-only

# Record directly from a known m3u8 (e.g. copied from browser DevTools)
python xspace_record.py --playlist "<dynamic_playlist.m3u8?type=live>" --out "recordings/direct"

# Listen to a CLI recording while it is being written
python xspace_player.py "recordings/my_space/xxx_part01.aac" --state "recordings/my_space/state.json"
```

Common options: `--slice-minutes 30` (`0` = single file), `--no-mux`, `--interval 1.0`, `--stale 40`, `--max-seconds N`, `--proxy http://127.0.0.1:7890`, `--query-id ...`, `--cookie "auth_token=...; ct0=..."` (only if the public flow ever requires login).

## Output layout

```text
recordings/<title>_<timestamp>/
├── <name>_part01.m4a     # finished 30-minute slices, directly playable (lossless remux)
├── <name>_part01.aac     # raw AAC backup of that slice
├── <name>_part02.m4a
├── <name>_part02.aac
├── segments/             # every ~3 s raw segment (00006131.aac ...)
├── timeline.jsonl        # per segment: seq, slice, timestamps, EXTINF duration, bytes, URL
├── meta.json             # slices, total duration/bytes, gaps
├── state.json            # live progress (live monitoring follows current_slice_file)
├── space_info.json       # title, hosts, listeners, media_key, playback status
├── playlist_url.txt      # current m3u8 (auto-refreshed)
└── recorder.log          # GUI recording log
```

Disk usage is roughly 2–3× the audio size (`.aac` + `.m4a` + `segments/`). After confirming playback you can delete `segments/` and `.aac` files and keep only the `.m4a` slices.

## Audio quality

- The official `audio-space` HLS stream is **AAC-LC, 48 kHz stereo, about 95–102 kbps** (~43–45 KB per ~3.0 s segment).
- The recorder stores the **raw AAC bytes**; `.m4a` is only a lossless container remux (`-c:a copy`) — no re-encoding.
- This is the same source stream the official X web player consumes. It is clear and sufficient for voice-centric Spaces, but **not lossless/CD quality**: ~100 kbps AAC is the source ceiling and no tool can recreate details that are not in the stream.

## How it works

1. `POST https://api.x.com/1.1/guest/activate.json` with the public web-client bearer → guest token.
2. `GET https://x.com/i/api/graphql/<queryId>/AudioSpaceById?variables={"id":"<spaceId>",...}` → `data.audioSpace.metadata` (title, state, `media_key`, hosts, listeners…).
3. `GET https://api.x.com/1.1/live_video_stream/status/<media_key>` → `source.noRedirectPlaybackUrl` (low-latency HLS `dynamic_playlist.m3u8?type=live`).
4. Poll that m3u8 every ~1 s (sliding window of ~4 segments, ~3 s each, `#EXT-X-START:TIME-OFFSET:-8.00`); download new `MEDIA-SEQUENCE`s in order.

Field-level notes, adjacent endpoints (telemetry leak, `pingPublic`, chat) and caveats: [docs/API.md](docs/API.md).

**Note:** the `AudioSpaceById` `queryId` rotates when X ships a new web build. When it breaks, copy the new segment from any `AudioSpaceById` request in DevTools into Settings / `--query-id`, or bypass resolution with `--playlist`.

## Project structure

```text
xspace-recorder/
├── xspace_gui.py        # tkinter GUI (resolve, record, progress, history, settings, live monitor controls)
├── xspace_record.py     # CLI entry + XSpaceClient + GraphQL constants
├── record_space.py      # core recorder: HLS polling, segment download, 30-min slicing, M4A remux
├── xspace_player.py     # listen-while-recording: tail growing AAC → ffplay stdin, follows slice rotation
├── start_gui.bat        # Windows launcher
├── requirements.txt
├── assets/              # app icon
├── docs/                # screenshot + API notes (EN / zh-CN)
├── CHANGELOG.md
├── LICENSE              # MIT
└── .gitignore
```

## Related projects

The ecosystem is not empty — here is how this project compares (star counts / last push from GitHub API on 2026-12-21):

| Project | Stars / last push | Focus |
|---|---:|---|
| [HoloArchivists/twspace-dl](https://github.com/HoloArchivists/twspace-dl) | ★571 · 2024-11 | Best-known Python library/CLI (+ Gooey GUI) for downloading Spaces; GPL-2.0; older and may need updated interface handling |
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) `TwitterSpacesIE` | ★217k · 2026-12 | General downloader with built-in Spaces support (live/replay); needs cookies/format setup |
| [HoloArchivists/tslazer](https://github.com/HoloArchivists/tslazer) | ★45 · 2024-07 | Threaded CLI downloader; README notes cookies required since 2023 |
| [jamesalmeida/spaces-listener](https://github.com/jamesalmeida/spaces-listener) | ★3 · 2026-02 | yt-dlp recording + Whisper transcription + optional summaries (skill) |
| [robbie-wasabi/xspacecadet](https://github.com/robbie-wasabi/xspacecadet) | ★14 · 2024-12 | Bot joins a Space, records, tracks the active speaker, transcribes and summarizes |
| [posobiak-star/x-space-recorder](https://github.com/posobiak-star/x-space-recorder) | ★0 · 2026-11 | New Windows GUI (WebView2 + yt-dlp): live/replay, backfill from start, gap recovery, multiple output formats and themes |
| [wodeche/twitter-space-downloader](https://github.com/wodeche/twitter-space-downloader) | ★7 · 2024-11 | Chrome extension for downloading Space audio |
| [qx0657/x-space-downloader](https://github.com/qx0657/x-space-downloader) | ★0 · 2026-11 | Chrome MV3 extension: replay saving, speaker timeline, transcription/summary |

**Where this project differs:** automatic **30-minute lossless slices** (each immediately playable), **listen-while-recording** directly from the growing slice with automatic continuation across slices, a **single lightweight tkinter GUI** with no yt-dlp/WebView2/extension runtime, a **cookie-free public API path** (as of the test date), and an MIT license. It is not the first or most feature-complete Spaces recorder; for transcription/speaker identification or replay/backfill workflows those other projects may fit better.

## FAQ / troubleshooting

- **Resolve returns 404 / queryId failed**: X updated its frontend. Copy the new `<queryId>` from any `AudioSpaceById` request path in DevTools → Settings, or pass a full `dynamic_playlist.m3u8` URL with `--playlist`.
- **"Space is not live"**: this tool records live spaces only; ended Spaces with replay disabled (like the one used during development) cannot be recovered.
- **No listen-while-recording / no M4A generated**: make sure `ffmpeg.exe` and `ffplay.exe` are available (PATH, next to the app, or configured in Settings).
- **Live monitoring is ~10–15 s behind live**: intentional buffering (~180 KB ≈ 12 s prebuffer + ffplay buffer). Adjust `prebuffer_bytes` in `xspace_player.py` for lower latency at the cost of more underruns.
- **Sequence gaps reported (`gaps`)**: caused by long network outages or an expired playlist window; inspect `state.json` / `meta.json` and `recorder.log`.
- **Data & privacy**: `recordings/`, `xspace_tool_settings.json`, `*.har`, `current_playlist_url.txt`, logs and cookies are excluded by `.gitignore` and never committed.

## Notes

- Please record only content you have the right to record/save, and follow X's Terms of Service and applicable local law. Do not redistribute private or unauthorized material.
- Implemented from observed public web-client behavior on 2026-12-19. X may change endpoints, queryIds, authentication or stream formats at any time; issue reports and PRs are welcome.
- The GUI labels are Chinese today; English localization of the interface is a natural next contribution.

## License

[MIT](LICENSE)
