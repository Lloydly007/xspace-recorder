#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
X Space / Periscope live HLS recorder.

Core features:
  * polls a dynamic (low-latency) HLS playlist every ~1 s
  * downloads every new AAC segment exactly once, in media-sequence order
  * writes <out>/<name>.aac  (or with --slice-minutes N: <name>_part01.aac, _part02.aac, ...)
  * with --mux: after each slice completes, remuxes it losslessly to .m4a with ffmpeg
  * keeps individual segments under <out>/segments/, plus timeline.jsonl, state.json, meta.json
  * stops on #EXT-X-ENDLIST, HTTP 404/410, or when the playlist stops advancing

Example:
  python record_space.py --playlist "https://prod-fastly-p.video.pscp.tv/.../dynamic_playlist.m3u8?type=live" \
      --out recordings/demo --name demo --slice-minutes 30 --mux
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from urllib.parse import urljoin

import requests


def utcnow():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def safe_filename(name, maxlen=80, default="space"):
    """Make a string safe as a Windows file name while keeping CJK characters."""
    s = (name or "").strip()
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s)
    s = re.sub(r"\s+", " ", s)
    s = s.strip(" .")
    if not s:
        s = default
    return (s[:maxlen].rstrip(" .")) or default


def find_ffmpeg(explicit=None):
    cands = []
    if explicit:
        cands.append(explicit)
    env = os.environ.get("FFMPEG_PATH")
    if env:
        cands.append(env)
    w = shutil.which("ffmpeg")
    if w:
        cands.append(w)
    here = os.path.dirname(os.path.abspath(__file__))
    cands += [
        os.path.join(here, "ffmpeg.exe"),
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "ffmpeg.exe"),
        r"D:\ffmpeg\bin\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
        r"C:\ffmpeg\ffmpeg.exe",
    ]
    for c in cands:
        try:
            if c and os.path.isfile(c):
                return c
        except OSError:
            pass
    return None


def parse_playlist(text, base_url):
    """Return (media_sequence, segments, ended)."""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    media_seq = None
    ended = False
    segs = []
    cur_pdt = None
    cur_inf = None
    for ln in lines:
        if ln == "#EXT-X-ENDLIST":
            ended = True
        elif ln.startswith("#EXT-X-MEDIA-SEQUENCE:"):
            media_seq = int(ln.split(":", 1)[1])
        elif ln.startswith("#EXT-X-PROGRAM-DATE-TIME:"):
            cur_pdt = ln.split(":", 1)[1]
        elif ln.startswith("#EXTINF:"):
            cur_inf = float(ln.split(":", 1)[1].split(",")[0])
        elif ln.startswith("#EXT-X-DISCONTINUITY"):
            pass
        elif not ln.startswith("#"):
            segs.append(
                {
                    "uri": urljoin(base_url, ln),
                    "duration": cur_inf,
                    "pdt": cur_pdt,
                }
            )
            cur_pdt = None
            cur_inf = None
    if media_seq is None:
        media_seq = 0
    for i, s in enumerate(segs):
        s["seq"] = media_seq + i
    return media_seq, segs, ended


class Recorder:
    def __init__(self, args):
        self.args = args
        self.out = os.path.abspath(args.out)
        self.segdir = os.path.join(self.out, "segments")
        os.makedirs(self.segdir, exist_ok=True)
        self.base_name = safe_filename(args.name, 80, "space")
        self.meta_path = os.path.join(self.out, "meta.json")
        self.timeline_path = os.path.join(self.out, "timeline.jsonl")
        self.raw_playlist_path = os.path.join(self.out, "last_playlist.m3u8")
        self.state_path = os.path.join(self.out, "state.json")
        self.sess = requests.Session()
        self.sess.headers.update(
            {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36",
                "Accept": "*/*",
            }
        )
        if getattr(args, "proxy", None):
            self.sess.proxies = {"http": args.proxy, "https": args.proxy}
        self.url_file = getattr(args, "url_file", "") or ""
        self.playlist_url = args.playlist
        self.stop_flag = False

        # slicing options
        self.slice_minutes = float(getattr(args, "slice_minutes", 0) or 0)
        self.slice_seconds = max(0.0, self.slice_minutes * 60.0)
        self.slicing = self.slice_seconds > 0
        self.auto_mux = bool(getattr(args, "mux", False))
        self.ffmpeg = find_ffmpeg(getattr(args, "ffmpeg", None)) if self.auto_mux else None
        self._ffmpeg_warned = False

        # counters
        self.max_seq_done = None
        self.min_seq_seen = None
        self.gaps = set()
        self.total_bytes = 0
        self.seg_count = 0
        self.total_duration = 0.0
        self.last_advance = time.time()
        self.http_fail_streak = 0
        self.started = time.time()

        # current slice state
        self.slice_index = 0
        self.slices = []
        self.slice_segments = []
        self.slice_duration = 0.0
        self.slice_bytes = 0
        self.slice_started_utc = None
        self.slice_first_pdt = None
        self.slice_last_pdt = None
        self.current_slice_path = None
        self.aac_path = None  # current slice's raw AAC path (kept for compatibility)

        self.meta = {
            "recorder_started_utc": utcnow(),
            "broadcast_id": getattr(args, "broadcast", ""),
            "note": getattr(args, "note", ""),
            "playlist_url": self.playlist_url,
            "name": self.base_name,
            "slice_minutes": self.slice_minutes,
            "auto_mux": self.auto_mux,
            "slices": [],
        }
        if not os.path.exists(self.meta_path):
            self._write_json(self.meta_path, self.meta)

    @staticmethod
    def _write_json(path, obj):
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def log(self, *a):
        print(time.strftime("%H:%M:%S"), *a, flush=True)

    def get(self, url, timeout=(8, 20), tries=4, what="GET"):
        last = None
        for k in range(tries):
            try:
                r = self.sess.get(url, timeout=timeout, headers={"Cache-Control": "no-cache"})
                if r.status_code == 200:
                    return r
                last = f"HTTP {r.status_code}"
                if r.status_code in (400, 401, 403, 404, 410):
                    if k >= 1:
                        break
            except Exception as e:  # noqa
                last = f"{type(e).__name__}: {e}"
            time.sleep(0.8 * (k + 1))
        raise RuntimeError(f"{what} failed: {last}")

    def refresh_url_from_file(self):
        if not self.url_file:
            return
        try:
            with open(self.url_file, "r", encoding="utf-8") as f:
                u = f.read().strip()
            if u and u != self.playlist_url and u.startswith("http"):
                self.playlist_url = u
                self.meta["playlist_url"] = u
                self.meta["playlist_url_updated_utc"] = utcnow()
                self._write_json(self.meta_path, self.meta)
                self.log("playlist URL updated from url-file")
        except OSError:
            pass

    # ------------------------------------------------------------------ slices
    def _slice_path(self, idx):
        if self.slicing:
            return os.path.join(self.out, f"{self.base_name}_part{idx:02d}.aac")
        return os.path.join(self.out, self.base_name + ".aac")

    def _ensure_slice(self):
        if self.current_slice_path is None:
            self.slice_index += 1
            self.current_slice_path = self._slice_path(self.slice_index)
            self.aac_path = self.current_slice_path
            self.slice_started_utc = utcnow()

    def _mux_to_m4a(self, aac_path, m4a_path):
        if not self.ffmpeg:
            return False, "ffmpeg not found"
        try:
            cmd = [
                self.ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                "-i", aac_path, "-c:a", "copy", "-movflags", "+faststart", m4a_path,
            ]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900, creationflags=flags)
            if p.returncode != 0 or not os.path.exists(m4a_path) or os.path.getsize(m4a_path) == 0:
                err = (p.stderr or b"").decode("utf-8", "replace").strip()[:300]
                return False, err or f"ffmpeg exit {p.returncode}"
            return True, ""
        except Exception as e:  # noqa
            return False, str(e)

    def _close_current_slice(self, reason=""):
        if not self.slice_segments or self.current_slice_path is None:
            return
        info = {
            "index": self.slice_index,
            "aac_file": self.current_slice_path,
            "m4a_file": None,
            "started_utc": self.slice_started_utc,
            "closed_utc": utcnow(),
            "duration_seconds": round(self.slice_duration, 3),
            "bytes": self.slice_bytes,
            "segments": len(self.slice_segments),
            "first_sequence": self.slice_segments[0],
            "last_sequence": self.slice_segments[-1],
            "first_pdt": self.slice_first_pdt,
            "last_pdt": self.slice_last_pdt,
        }
        if self.auto_mux:
            if self.ffmpeg:
                m4a = os.path.splitext(self.current_slice_path)[0] + ".m4a"
                ok, msg = self._mux_to_m4a(self.current_slice_path, m4a)
                if ok:
                    info["m4a_file"] = m4a
                else:
                    self.log("WARNING mux failed:", msg)
            elif not self._ffmpeg_warned:
                self._ffmpeg_warned = True
                self.log("WARNING ffmpeg not found; finished slices remain raw AAC (set FFMPEG_PATH or --ffmpeg)")
        self.slices.append(info)
        self.meta["slices"] = self.slices
        self.meta["total_duration_seconds"] = round(sum(s["duration_seconds"] for s in self.slices), 3)
        self._write_json(self.meta_path, self.meta)
        saved = info.get("m4a_file") or info["aac_file"]
        self.log(
            f"slice {self.slice_index:02d} saved{(' (' + reason + ')') if reason else ''}: "
            f"{info['duration_seconds']:.1f}s, {info['segments']} segs, {info['bytes']/1024/1024:.2f} MiB -> {saved}"
        )
        # reset current slice pointers; next _ensure_slice() increments index
        self.slice_segments = []
        self.slice_duration = 0.0
        self.slice_bytes = 0
        self.slice_started_utc = None
        self.slice_first_pdt = None
        self.slice_last_pdt = None
        self.current_slice_path = None
        self.aac_path = None

    # ------------------------------------------------------------------ segments
    def save_segment(self, seg):
        seq = seg["seq"]
        tmp = os.path.join(self.segdir, f".{seq:08d}.part")
        dst = os.path.join(self.segdir, f"{seq:08d}.aac")
        if os.path.exists(dst) and os.path.getsize(dst) > 0:
            seg["saved"] = True
            self.max_seq_done = seq if self.max_seq_done is None else max(self.max_seq_done, seq)
            return
        try:
            r = self.get(seg["uri"], timeout=(8, 25), tries=4, what=f"segment {seq}")
        except Exception as e:
            self.log("ERROR", e)
            return
        data = r.content
        if len(data) < 256:
            self.log(f"segment {seq}: suspiciously small ({len(data)} bytes), skipped")
            return
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, dst)

        dur = float(seg.get("duration") or 0.0)
        # Rotate BEFORE this segment if appending it would push the slice past the limit.
        if self.slicing and self.slice_segments and (self.slice_duration + dur > self.slice_seconds + 0.01):
            self._close_current_slice("size limit reached")
        self._ensure_slice()
        if not self.slice_segments:
            self.slice_started_utc = utcnow()
            self.slice_first_pdt = seg.get("pdt")
        self.slice_last_pdt = seg.get("pdt")
        with open(self.current_slice_path, "ab") as f:
            f.write(data)
        self.slice_segments.append(seq)
        self.slice_duration += dur
        self.slice_bytes += len(data)
        self.total_bytes += len(data)
        self.seg_count += 1
        self.total_duration += dur
        self.max_seq_done = seq if self.max_seq_done is None else max(self.max_seq_done, seq)
        rec = {
            "seq": seq,
            "slice": self.slice_index,
            "pdt": seg.get("pdt"),
            "duration": seg.get("duration"),
            "bytes": len(data),
            "url": seg["uri"],
            "downloaded_utc": utcnow(),
        }
        with open(self.timeline_path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
        self.log(
            f"seg {seq} +{len(data)}B (~{seg.get('duration')}s) total {self.total_bytes/1024/1024:.2f} MiB / {self.seg_count} segs"
            + (f" | slice {self.slice_index:02d} {self.slice_duration:.1f}s" if self.slicing else "")
        )

    # ------------------------------------------------------------------ main loop
    def _state_snapshot(self):
        return {
            "updated_utc": utcnow(),
            "last_sequence": self.max_seq_done,
            "segments_downloaded": self.seg_count,
            "bytes": self.total_bytes,
            "gaps": sorted(self.gaps),
            "elapsed_s": round(time.time() - self.started, 1),
            "total_duration_seconds": round(self.total_duration, 2),
            "slice_minutes": self.slice_minutes,
            "current_slice_index": self.slice_index,
            "current_slice_seconds": round(self.slice_duration, 2),
            "current_slice_file": self.current_slice_path,
            "slices_saved": len(self.slices),
            "last_saved_slice": (self.slices[-1].get("m4a_file") or self.slices[-1].get("aac_file")) if self.slices else None,
        }

    def run(self):
        if self.slicing:
            self.log(f"recording to {os.path.join(self.out, self.base_name + '_partNN.aac')} | slice every {self.slice_minutes:g} min" + (" | auto M4A" if self.auto_mux else ""))
        else:
            self.log("recording to", os.path.join(self.out, self.base_name + ".aac"))
        if self.auto_mux and not self.ffmpeg:
            self.log("WARNING ffmpeg not found: completed slices stay as raw AAC")
        self.log("playlist", self.playlist_url)
        poll = float(getattr(self.args, "interval", 1.0))
        idle_limit = float(getattr(self.args, "stale", 35.0))
        fail_limit = int(getattr(self.args, "fail_limit", 8))
        max_seconds = float(getattr(self.args, "max_seconds", 0) or 0)
        stop_file = getattr(self.args, "stop_file", "") or ""
        while True:
            if self.stop_flag:
                self.log("stop requested")
                break
            if stop_file and os.path.exists(stop_file):
                self.log("stop file found")
                break
            if max_seconds and time.time() - self.started >= max_seconds:
                self.log("max seconds reached")
                break
            self.refresh_url_from_file()
            try:
                r = self.get(self.playlist_url, timeout=(8, 12), tries=3, what="playlist")
            except Exception as e:
                self.http_fail_streak += 1
                self.log("playlist error", self.http_fail_streak, e)
                if self.http_fail_streak >= fail_limit:
                    self.log("too many playlist failures, stopping")
                    break
                time.sleep(max(poll, 1.0))
                continue
            self.http_fail_streak = 0
            text = r.text
            try:
                with open(self.raw_playlist_path, "w", encoding="utf-8") as f:
                    f.write(text)
            except OSError:
                pass
            _, segs, ended = parse_playlist(text, self.playlist_url)
            if self.min_seq_seen is None and segs:
                self.min_seq_seen = segs[0]["seq"]
                self.meta["first_sequence"] = self.min_seq_seen
            advanced = False
            for seg in segs:
                seq = seg["seq"]
                if self.max_seq_done is not None and seq <= self.max_seq_done:
                    continue
                if self.max_seq_done is not None and seq > self.max_seq_done + 1:
                    missing = set(range(self.max_seq_done + 1, seq))
                    new_missing = missing - self.gaps
                    if new_missing:
                        self.gaps |= new_missing
                        self.log(f"WARNING sequence gap: {sorted(new_missing)} (playlist window too short / network stall)")
                before = self.max_seq_done
                self.save_segment(seg)
                if self.max_seq_done != before:
                    advanced = True
            if advanced:
                self.last_advance = time.time()
            if ended:
                self.log("playlist ENDLIST -> stream ended")
                break
            if time.time() - self.last_advance > idle_limit:
                self.log(f"no new segments for {idle_limit}s -> stream appears to have ended")
                break
            try:
                self._write_json(self.state_path, self._state_snapshot())
            except OSError:
                pass
            if self.stop_flag:
                self.log("stop requested")
                break
            time.sleep(poll)
        self.finalize()

    def finalize(self):
        self._close_current_slice("final")
        self.meta["recorder_finished_utc"] = utcnow()
        self.meta["segments_downloaded"] = self.seg_count
        self.meta["bytes"] = self.total_bytes
        self.meta["gaps"] = sorted(self.gaps)
        self.meta["last_sequence"] = self.max_seq_done
        self.meta["duration_seconds"] = round(self.total_duration, 3)
        self.meta["slice_count"] = len(self.slices)
        self.meta["slices"] = self.slices
        if self.slices:
            last = self.slices[-1]
            self.meta["audio_file"] = last.get("m4a_file") or last.get("aac_file")
            self.meta["aac_file"] = last.get("aac_file")
        else:
            self.meta["audio_file"] = None
        self._write_json(self.meta_path, self.meta)
        try:
            self._write_json(self.state_path, self._state_snapshot())
        except OSError:
            pass
        self.log(
            "DONE",
            f"{self.seg_count} segments, {self.total_bytes/1024/1024:.2f} MiB, {self.total_duration:.1f}s, "
            f"{len(self.slices)} slice(s), last seq {self.max_seq_done}, gaps {sorted(self.gaps)}",
        )
        for s in self.slices:
            self.log("  slice", f"{s['index']:02d}: {s.get('m4a_file') or s['aac_file']} ({s['duration_seconds']:.1f}s, {s['segments']} segs)")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--playlist", required=True, help="dynamic_playlist.m3u8 URL")
    ap.add_argument("--out", required=True)
    ap.add_argument("--name", default="space", help="output file prefix")
    ap.add_argument("--note", default="")
    ap.add_argument("--broadcast", default="")
    ap.add_argument("--proxy", default=None, help="e.g. http://127.0.0.1:7890 (default: env HTTP(S)_PROXY)")
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--stale", type=float, default=35.0, help="stop after N seconds without new segments")
    ap.add_argument("--fail-limit", type=int, default=8)
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--stop-file", default="")
    ap.add_argument("--url-file", default="", help="Path of a text file; if its content changes to a new URL the recorder switches to it (for token refresh)")
    ap.add_argument("--slice-minutes", type=float, default=0.0, help="split into a new AAC slice every N minutes (0 = single file)")
    ap.add_argument("--mux", dest="mux", action="store_true", default=False, help="remux each finished slice to .m4a with ffmpeg")
    ap.add_argument("--no-mux", dest="mux", action="store_false")
    ap.add_argument("--ffmpeg", default=None, help="explicit ffmpeg executable path")
    args = ap.parse_args()
    rec = Recorder(args)

    def _sig(*_):
        rec.stop_flag = True

    for s in (signal.SIGINT, signal.SIGTERM):
        try:
            signal.signal(s, _sig)
        except Exception:
            pass
    rec.run()


if __name__ == "__main__":
    main()
