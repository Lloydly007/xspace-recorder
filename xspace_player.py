#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xspace_player.py — “边录边播”本地试听引擎。

While an X Space is being recorded, this tails the growing raw AAC slice file, sends its
bytes to `ffplay` through stdin (pipe:0), and follows the next slice when the recorder
rotates at a slice boundary.  No upstream reconnection, no browser needed, and it works
for a recording started by the GUI *or* by the command-line recorder in the background.
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import time


def find_ffplay(explicit=None, ffmpeg_path=None):
    cands = []
    if explicit:
        cands.append(explicit)
    env = os.environ.get("FFPLAY_PATH")
    if env:
        cands.append(env)
    if ffmpeg_path:
        try:
            d = os.path.dirname(os.path.abspath(ffmpeg_path))
            cands.append(os.path.join(d, "ffplay.exe"))
            cands.append(os.path.join(d, "ffplay"))
        except Exception:
            pass
    w = shutil.which("ffplay")
    if w:
        cands.append(w)
    here = os.path.dirname(os.path.abspath(__file__))
    cands += [
        os.path.join(here, "ffplay.exe"),
        os.path.join(os.path.dirname(os.path.abspath(sys.executable)), "ffplay.exe"),
        r"D:\ffmpeg\bin\ffplay.exe",
        r"C:\ffmpeg\bin\ffplay.exe",
        r"C:\ffmpeg\ffplay.exe",
    ]
    for c in cands:
        try:
            if c and os.path.isfile(c):
                return c
        except OSError:
            pass
    return None


class AacLivePlayer:
    """Tail a growing AAC slice (and its successor slices) into ffplay's stdin."""

    def __init__(self, aac_path, ffplay_path, state_path=None, volume=75, prebuffer_bytes=180 * 1024,
                 log_callback=None, poll_interval=0.12):
        self.aac_path = os.path.abspath(aac_path)
        self.state_path = os.path.abspath(state_path) if state_path else None
        self.ffplay = ffplay_path
        self.volume = volume
        self.prebuffer_bytes = prebuffer_bytes
        self.log_callback = log_callback or (lambda *a: None)
        self.poll_interval = poll_interval
        self._stop = threading.Event()
        self.proc = None
        self.thread = None
        self.error = None
        self.current_file = self.aac_path
        self.started = time.time()

    def log(self, *a):
        try:
            self.log_callback(" ".join(str(x) for x in a))
        except Exception:
            pass

    def start(self):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        cmd = [
            self.ffplay, "-hide_banner", "-loglevel", "error", "-nodisp", "-autoexit",
            "-volume", str(int(self.volume)), "-f", "aac", "-i", "pipe:0",
        ]
        self.proc = subprocess.Popen(
            cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=flags, bufsize=0,
        )
        self.thread = threading.Thread(target=self._feed_loop, name="AacLivePlayerFeeder", daemon=True)
        self.thread.start()
        return self

    def is_running(self):
        return self.proc is not None and self.proc.poll() is None

    def _write(self, data):
        if not data:
            return
        try:
            self.proc.stdin.write(data)
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError, ValueError) as e:
            raise e

    def _read_state(self):
        if not self.state_path:
            return None
        try:
            import json
            with open(self.state_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None

    @staticmethod
    def _tail_start(path, prebuffer_bytes):
        """Start about prebuffer_bytes before EOF, snapping forward to the next ID3 chunk header."""
        try:
            size = os.path.getsize(path)
        except OSError:
            return 0, time.time()
        if size <= prebuffer_bytes:
            return 0, time.time()
        start = size - prebuffer_bytes
        try:
            with open(path, "rb") as f:
                f.seek(start)
                probe = f.read(min(96 * 1024, size - start))
            # Every HLS chunk starts with an ID3v2 tag ("ID3"). Snap to a chunk boundary shortly after start.
            idx = probe.find(b"ID3")
            if idx >= 0 and idx < 80 * 1024:
                start = start + idx
            else:
                # fall back to the next ADTS sync word (0xFFF0 mask)
                for i in range(len(probe) - 1):
                    if probe[i] == 0xFF and (probe[i + 1] & 0xF6) == 0xF0:
                        start = start + i
                        break
        except OSError:
            pass
        return start, time.time()

    def _feed_loop(self):
        try:
            cur = self.aac_path
            # wait for the current slice file to exist (it normally already does)
            deadline = time.time() + 10.0
            while not os.path.isfile(cur) and time.time() < deadline and not self._stop.is_set():
                time.sleep(0.1)
            if not os.path.isfile(cur):
                self.error = "找不到当前分片文件"
                self.log("试听：找不到当前分片文件", cur)
                return
            start, last_data = self._tail_start(cur, self.prebuffer_bytes)
            f = open(cur, "rb")
            f.seek(start)
            self.log(f"试听开始：从当前录制尾部约 {self.prebuffer_bytes/1024:.0f} KB 处跟随播放 → {os.path.basename(cur)}")
            last_state_check = 0.0
            state = None
            while not self._stop.is_set():
                data = f.read(16384)
                if data:
                    try:
                        self._write(data)
                    except (BrokenPipeError, OSError, ValueError):
                        self.log("试听：播放器已退出")
                        break
                    last_data = time.time()
                    continue
                # at current EOF: wait a little, then check whether the slice rotated / recording finished
                now = time.time()
                if now - last_state_check >= 0.35:
                    last_state_check = now
                    st = self._read_state()
                    if st is not None:
                        state = st
                        nxt = st.get("current_slice_file")
                        if nxt and os.path.abspath(nxt) != os.path.abspath(cur):
                            # drain what remains in the old slice, then continue seamlessly with the next slice from byte 0
                            while True:
                                rem = f.read(65536)
                                if not rem:
                                    break
                                try:
                                    self._write(rem)
                                except (BrokenPipeError, OSError, ValueError):
                                    raise
                            try:
                                f.close()
                            except Exception:
                                pass
                            cur = os.path.abspath(nxt)
                            self.current_file = cur
                            deadline = time.time() + 6.0
                            while not os.path.isfile(cur) and time.time() < deadline and not self._stop.is_set():
                                time.sleep(0.05)
                            if not os.path.isfile(cur) and self._stop.is_set():
                                break
                            try:
                                f = open(cur, "rb")
                            except Exception as e:
                                self.log("试听：切换下一个切片失败", e)
                                break
                            last_data = time.time()
                            self.log("试听：已无缝切换到下一个切片", os.path.basename(cur))
                            continue
                        # finished: finalize() writes state with current_slice_file=null after closing the last slice
                        if nxt is None and (st.get("slices_saved") or 0) > 0:
                            # drain any final bytes
                            while True:
                                rem = f.read(65536)
                                if not rem:
                                    break
                                try:
                                    self._write(rem)
                                except (BrokenPipeError, OSError, ValueError):
                                    break
                            self.log("试听：录制已收尾，播放完缓冲后自动结束")
                            break
                # if the recorder stopped updating state/file for a long time, exit gracefully
                if now - last_data > 35.0:
                    stale = True
                    if self.state_path:
                        try:
                            stale = (now - os.path.getmtime(self.state_path)) > 25.0
                        except OSError:
                            stale = True
                    if stale:
                        self.log("试听：录制长时间无新数据，自动结束")
                        break
                if self.proc.poll() is not None:
                    self.log("试听：播放器进程已结束")
                    break
                time.sleep(self.poll_interval)
        except Exception as e:  # noqa
            self.error = str(e)
            self.log("试听出错：", e)
        finally:
            try:
                if self.proc and self.proc.stdin:
                    self.proc.stdin.close()
            except Exception:
                pass
            try:
                f.close()  # type: ignore  # noqa
            except Exception:
                pass
            self.log("试听结束")

    def stop(self):
        self._stop.set()
        p = self.proc
        if p is not None:
            try:
                if p.stdin:
                    p.stdin.close()
            except Exception:
                pass
            try:
                if p.poll() is None:
                    p.terminate()
                    try:
                        p.wait(timeout=1.2)
                    except Exception:
                        p.kill()
            except Exception:
                pass
        try:
            if self.thread is not None and self.thread.is_alive() and threading.current_thread() is not self.thread:
                self.thread.join(timeout=1.5)
        except Exception:
            pass


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="边录边播试听：跟随正在录制/增长的 AAC 切片并用 ffplay 播放")
    ap.add_argument("aac")
    ap.add_argument("--state", default=None, help="录制目录里的 state.json（用于自动跟随切片切换）")
    ap.add_argument("--volume", type=int, default=75)
    args = ap.parse_args()
    ff = find_ffplay()
    if not ff and os.environ.get("FFMPEG_PATH"):
        ff = find_ffplay(ffmpeg_path=os.environ.get("FFMPEG_PATH"))
    if not ff:
        raise SystemExit("ffplay not found")
    p = AacLivePlayer(args.aac, ff, state_path=args.state, volume=args.volume, log_callback=lambda *a: print(time.strftime("%H:%M:%S"), *a, flush=True)).start()
    try:
        while p.is_running():
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    finally:
        p.stop()
