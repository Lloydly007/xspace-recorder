# Changelog

All notable changes to X Space Recorder are documented here.
The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions follow [Semantic Versioning](https://semver.org/).

## [1.3.0] - 2026-12-21

### Added
- **Listen while recording (live monitor)**: after ~3 segments the GUI can automatically start playback; manual **▶ 边录边播（试听）** button also available. `xspace_player.py` tails the growing AAC slice and pipes it to `ffplay` through stdin, follows slice rotation, and exits after the recording is finalized.
- Background CLI recordings can be monitored from the GUI (detected through fresh `state.json` files).
- History "play" on an in-progress row now starts live monitoring instead of opening a growing AAC in the default player.
- Automatic 30-minute slices (configurable 1–240 minutes) with lossless `-c:a copy` remux to standalone `.m4a` as soon as each slice completes.
- Automatic M4A remux for single-file mode at finalization.
- Upcoming-Space auto-wait.
- English documentation (`README.md`, `docs/API.md`) alongside Chinese docs (`README.zh-CN.md`, `docs/API.zh-CN.md`).
- Standalone Windows x64 build (`XSpaceRecorder.exe`) and portable ZIP published on GitHub Releases; frozen-build aware paths for settings, output, bundled icon and ffmpeg/ffplay lookup.
- Related-projects comparison and FAQ in both READMEs.

### Changed
- Recorder core now keeps per-slice metadata (`slices[]`: duration, bytes, first/last sequence, AAC/M4A paths) and a live `current_slice_file` in `state.json`.
- App version display bumped to v1.3.

### Fixed
- Recording correctly finalizes when the Space ends without the user pressing Stop (including a final partial slice).
- Windows file names keep CJK characters while sanitizing reserved characters.

## [1.2.0] - 2026-12-19

### Added
- Tkinter desktop GUI: paste any public Space link, resolve metadata, record, view progress/logs, manage history, settings (proxy, ffmpeg path, queryId).
- Automatic 30-minute slicing with per-slice M4A remux.
- History tab with open folder / play / convert old AAC to M4A.

## [1.1.0] - 2026-12-19

### Added
- `xspace_record.py`: end-to-end resolver + recorder using the public guest flow (`guest/activate.json → AudioSpaceById → media_key → live_video_stream/status → dynamic_playlist.m3u8`).
- `record_space.py`: raw AAC segment recorder with sequence deduplication, ordering, gap tracking, retries and playlist URL refresh.

[1.3.0]: https://github.com/Lloydly007/xspace-recorder/releases/tag/v1.3.0
