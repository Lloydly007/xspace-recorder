#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
X Space 录制器 — 任意公开 X Space 的图形化录制工具。

功能:
  * 粘贴任意公开 Space 的链接或 ID（不限于某个作者）→ 自动解析标题/主持人/状态/media_key/流地址
  * 一键同步录制 HLS 原始 AAC 流（不受浏览器静音、电脑音量、系统通知影响）
  * 每 30 分钟（可调）自动切片：每段结束立即无损转成 .m4a，可随时单独播放
  * 未开播空间可自动等待开播；空间结束 / 长时间无新分片自动收尾
  * 录制日志、历史录制列表（打开文件夹 / 播放最新文件 / 把旧 AAC 转成 M4A）
  * 完全无损保存官方源流（AAC 48 kHz 立体声，约 95–100 kbps），不二次压缩
"""
import glob
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime
from types import SimpleNamespace

import tkinter as tk
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from record_space import Recorder, find_ffmpeg, safe_filename, utcnow
from xspace_record import DEFAULT_QUERY_ID, WEB_BEARER, XSpaceClient, extract_playback, parse_space_id
from xspace_player import AacLivePlayer, find_ffplay

def _resource_dir():
    """Directory that holds bundled resources (assets). PyInstaller onefile extracts to _MEIPASS."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return sys._MEIPASS
    return os.path.dirname(os.path.abspath(__file__))


def _app_dir():
    """Writable directory next to the app (or next to the script when run from source)."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


APP_TITLE = "X Space 录制器"
APP_VERSION = "1.3"
BASE_DIR = _app_dir()
RESOURCE_DIR = _resource_dir()
SETTINGS_PATH = os.path.join(BASE_DIR, "xspace_tool_settings.json")
ICON_PATH = os.path.join(RESOURCE_DIR, "assets", "app_icon.ico")
ICON_PNG = os.path.join(RESOURCE_DIR, "assets", "app_icon.png")

FONT = "Microsoft YaHei UI"
MONO = "Consolas"

BG = "#F3F5FA"
CARD = "#FFFFFF"
BORDER = "#E2E8F0"
TEXT = "#0F172A"
MUTED = "#64748B"
ACCENT = "#2563EB"
ACCENT_DARK = "#1D4ED8"
SUCCESS = "#16A34A"
SUCCESS_DARK = "#15803D"
DANGER = "#DC2626"
DANGER_DARK = "#B91C1C"
DARK = "#0F172A"
DARK_2 = "#1E293B"


# --------------------------------------------------------------------------- helpers
def detect_proxy():
    env = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if env:
        return env
    try:
        import winreg  # Windows only
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as k:
            enable, _ = winreg.QueryValueEx(k, "ProxyEnable")
            if enable:
                server, _ = winreg.QueryValueEx(k, "ProxyServer")
                if server:
                    if "=" in server:
                        parts = {}
                        for item in server.split(";"):
                            if "=" in item:
                                a, b = item.split("=", 1)
                                parts[a.strip().lower()] = b.strip()
                        server = parts.get("https") or parts.get("http") or server
                    if "://" not in server:
                        server = "http://" + server
                    return server
    except Exception:
        pass
    return ""


def normalize_proxy(p):
    p = (p or "").strip()
    if not p:
        return ""
    if "://" not in p:
        p = "http://" + p
    return p


def fmt_hms(sec, with_hours=True):
    try:
        sec = max(0, int(float(sec)))
    except Exception:
        sec = 0
    h, r = divmod(sec, 3600)
    m, s = divmod(r, 60)
    if with_hours or h:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


def fmt_size(n):
    try:
        n = float(n or 0)
    except Exception:
        n = 0.0
    if n >= 1024 * 1024 * 1024:
        return f"{n / 1024 / 1024 / 1024:.2f} GB"
    if n >= 1024 * 1024:
        return f"{n / 1024 / 1024:.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.1f} KB"
    return f"{int(n)} B"


def iso_to_local(iso_str, with_date=True):
    if not iso_str:
        return "—"
    try:
        s = str(iso_str).strip()
        if s.endswith("Z"):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=__import__("datetime").timezone.utc)
        dt = dt.astimezone()
        return dt.strftime("%m-%d %H:%M:%S" if with_date else "%H:%M:%S")
    except Exception:
        return str(iso_str)[:19]


def load_settings():
    defaults = {
        "out_dir": os.path.join(BASE_DIR, "recordings"),
        "proxy": detect_proxy(),
        "ffmpeg": find_ffmpeg() or "",
        "query_id": DEFAULT_QUERY_ID,
        "slice_enabled": True,
        "slice_minutes": 30,
        "wait_for_start": True,
        "auto_open": False,
        "auto_monitor": True,
    }
    try:
        with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
            saved = json.load(f)
        for k, v in saved.items():
            defaults[k] = v
    except Exception:
        pass
    if not defaults.get("ffmpeg"):
        defaults["ffmpeg"] = find_ffmpeg() or ""
    return defaults


class GuiRecorder(Recorder):
    """Recorder that forwards log lines to the GUI queue and to recorder.log."""

    def __init__(self, args, ui_queue):
        self.ui_queue = ui_queue
        self.gui_log_file = os.path.join(os.path.abspath(args.out), "recorder.log")
        super().__init__(args)

    def log(self, *a):
        msg = " ".join(str(x) for x in a)
        try:
            with open(self.gui_log_file, "a", encoding="utf-8") as f:
                f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")
        except Exception:
            pass
        try:
            self.ui_queue.put(("rec_log", msg))
        except Exception:
            pass


# --------------------------------------------------------------------------- App
class App:
    def __init__(self, root):
        self.root = root
        self.settings = load_settings()
        self.q = queue.Queue()
        self.busy = False
        self.worker = None
        self.worker_kind = ""
        self.cancel_event = None
        self.active_rec = None
        self.active_out_dir = None
        self.player = None
        self._auto_tried_rec = None
        self.current_info = {}
        self.history_rows = {}
        self.closing = False
        self._hist_counter = 0
        self.ffmpeg_path = self.settings.get("ffmpeg") or find_ffmpeg() or ""

        # tk variables
        self.url_var = tk.StringVar()
        self.outdir_var = tk.StringVar(value=self.settings.get("out_dir", os.path.join(BASE_DIR, "recordings")))
        self.slice_enabled_var = tk.BooleanVar(value=bool(self.settings.get("slice_enabled", True)))
        self.slice_minutes_var = tk.StringVar(value=str(self.settings.get("slice_minutes", 30)))
        self.wait_for_start_var = tk.BooleanVar(value=bool(self.settings.get("wait_for_start", True)))
        self.auto_open_var = tk.BooleanVar(value=bool(self.settings.get("auto_open", False)))
        self.auto_monitor_var = tk.BooleanVar(value=bool(self.settings.get("auto_monitor", True)))

        self.title_var = tk.StringVar(value="尚未解析空间 — 粘贴链接后点「解析」或直接「开始录制」")
        self.meta_var = tk.StringVar(value="主持人：—    听众：—    状态：—")
        self.key_var = tk.StringVar(value="media_key：—    开播时间：—")
        self.playlist_var = tk.StringVar(value="—")
        self.status_var = tk.StringVar(value="● 空闲")
        self.elapsed_var = tk.StringVar(value="00:00:00")
        self.recorded_var = tk.StringVar(value="00:00:00")
        self.segs_var = tk.StringVar(value="0 片")
        self.size_var = tk.StringVar(value="0 B")
        self.gaps_var = tk.StringVar(value="0")
        self.slice_info_var = tk.StringVar(value="尚未开始录制")
        self.saved_slices_var = tk.StringVar(value="已保存 0 段")
        self.monitor_status_var = tk.StringVar(value="试听：未开启")
        self.footer_var = tk.StringVar()

        self._build_style()
        self._build_ui()
        self._load_icon()
        self._update_footer()
        self._update_slice_controls()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(150, self._poll_queue)
        self.root.after(500, self._tick)
        self.root.after(300, self._refresh_history)
        self._log("欢迎使用 X Space 录制器。粘贴任意公开 Space 的链接，点「开始录制」即可。")
        self._log("提示：录制直接保存官方 HLS 源流，不经过声卡、不受电脑静音/通知音影响。")

    # ------------------------------------------------------------------ style/UI
    def _build_style(self):
        self.root.title(f"{APP_TITLE} v{APP_VERSION}")
        self.root.geometry("1140x1000")
        self.root.minsize(1000, 800)
        self.root.configure(bg=BG)
        st = ttk.Style(self.root)
        try:
            st.theme_use("clam")
        except Exception:
            pass
        st.configure("Treeview", background="#FFFFFF", fieldbackground="#FFFFFF", foreground=TEXT, rowheight=30, font=(FONT, 10), borderwidth=0)
        st.configure("Treeview.Heading", background="#F1F5F9", foreground=TEXT, font=(FONT, 10, "bold"), relief="flat", padding=(6, 6))
        st.map("Treeview", background=[("selected", "#DBEAFE")], foreground=[("selected", TEXT)])
        st.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(0, 0, 0, 0))
        st.configure("TNotebook.Tab", font=(FONT, 10, "bold"), padding=(16, 7), background="#E2E8F0", foreground=MUTED)
        st.map("TNotebook.Tab", background=[("selected", CARD)], foreground=[("selected", ACCENT)])
        st.configure("Horizontal.TProgressbar", troughcolor="#E2E8F0", background=ACCENT, bordercolor="#E2E8F0", lightcolor=ACCENT, darkcolor=ACCENT, thickness=10)

    def _btn(self, parent, text, command, bg, fg="#FFFFFF", hover=None, width=None, size=10, bold=True, padx=14, pady=7, state="normal"):
        b = tk.Button(
            parent, text=text, command=command, bg=bg, fg=fg, activebackground=hover or bg, activeforeground=fg,
            relief="flat", bd=0, cursor="hand2", font=(FONT, size, "bold" if bold else "normal"),
            padx=padx, pady=pady, width=width, state=state, disabledforeground="#CBD5E1",
            highlightthickness=0,
        )
        return b

    def _card(self, parent, pady=(0, 0)):
        outer = tk.Frame(parent, bg=BORDER)
        outer.pack(fill="x", pady=pady)
        inner = tk.Frame(outer, bg=CARD)
        inner.pack(fill="both", expand=True, padx=1, pady=1)
        return inner

    def _build_ui(self):
        # ---------------- header
        header = tk.Frame(self.root, bg=DARK, height=82)
        header.pack(fill="x")
        header.pack_propagate(False)
        hl = tk.Frame(header, bg=DARK)
        hl.pack(side="left", fill="y", padx=(22, 0))
        tk.Label(hl, text="X Space 录制器", bg=DARK, fg="#FFFFFF", font=(FONT, 20, "bold")).pack(anchor="w", pady=(12, 0))
        tk.Label(hl, text="任意公开空间 · 粘贴链接即可录制 · 每 30 分钟自动切片保存", bg=DARK, fg="#94A3B8", font=(FONT, 10)).pack(anchor="w", pady=(1, 0))
        hr = tk.Frame(header, bg=DARK)
        hr.pack(side="right", fill="y", padx=(0, 18))
        self.btn_header_out = tk.Button(hr, text="打开输出文件夹", command=self.open_output_dir, bg=DARK_2, fg="#E2E8F0", activebackground="#334155", activeforeground="#FFFFFF", relief="flat", bd=0, cursor="hand2", font=(FONT, 10), padx=14, pady=7)
        self.btn_header_out.pack(side="right", pady=22, padx=(8, 0))
        self.btn_settings = tk.Button(hr, text="⚙ 设置", command=self.open_settings, bg=DARK_2, fg="#E2E8F0", activebackground="#334155", activeforeground="#FFFFFF", relief="flat", bd=0, cursor="hand2", font=(FONT, 10), padx=14, pady=7)
        self.btn_settings.pack(side="right", pady=22)
        tk.Label(hr, text=f"v{APP_VERSION}", bg=DARK, fg="#64748B", font=(FONT, 9)).pack(side="right", padx=(0, 12), pady=30)

        # ---------------- status bar (pack before body so it stays at bottom)
        sb = tk.Frame(self.root, bg="#E8EDF6", height=30)
        sb.pack(side="bottom", fill="x")
        sb.pack_propagate(False)
        tk.Label(sb, textvariable=self.footer_var, bg="#E8EDF6", fg="#475569", font=(FONT, 9), anchor="w").pack(side="left", padx=16, pady=5)

        body = tk.Frame(self.root, bg=BG)
        body.pack(fill="both", expand=True, padx=18, pady=(14, 8))

        # ---------------- card 1: input + options
        c1 = self._card(body)
        # URL row
        r0 = tk.Frame(c1, bg=CARD)
        r0.pack(fill="x", padx=16, pady=(11, 6))
        tk.Label(r0, text="Space 链接 / ID", bg=CARD, fg=TEXT, font=(FONT, 10, "bold")).pack(side="left", padx=(0, 10))
        self.url_entry = tk.Entry(r0, textvariable=self.url_var, font=(FONT, 11), relief="flat", bg="#F8FAFC", fg=TEXT, insertbackground=TEXT, highlightthickness=1, highlightbackground="#CBD5E1", highlightcolor=ACCENT)
        self.url_entry.pack(side="left", fill="x", expand=True, ipady=7, padx=(0, 8))
        self.url_entry.bind("<Return>", lambda e: self.resolve_click())
        self.btn_paste = self._btn(r0, "粘贴", self.paste_url, "#E2E8F0", TEXT, "#CBD5E1", width=5)
        self.btn_paste.pack(side="left", padx=(0, 6))
        self.btn_parse = self._btn(r0, "解析", self.resolve_click, "#DBEAFE", ACCENT_DARK, "#BFDBFE", width=6)
        self.btn_parse.pack(side="left", padx=(0, 6))
        self.btn_start = self._btn(r0, "● 开始录制", self.start_click, SUCCESS, "#FFFFFF", SUCCESS_DARK, width=11)
        self.btn_start.pack(side="left", padx=(0, 6))
        self.btn_stop = self._btn(r0, "■ 停止", self.stop_click, DANGER, "#FFFFFF", DANGER_DARK, width=7, state="disabled")
        self.btn_stop.pack(side="left")

        # output dir row
        r1 = tk.Frame(c1, bg=CARD)
        r1.pack(fill="x", padx=16, pady=5)
        tk.Label(r1, text="保存到", bg=CARD, fg=TEXT, font=(FONT, 10, "bold")).pack(side="left", padx=(0, 10))
        self.out_entry = tk.Entry(r1, textvariable=self.outdir_var, font=(FONT, 10), relief="flat", bg="#F8FAFC", fg="#334155", highlightthickness=1, highlightbackground="#CBD5E1", highlightcolor=ACCENT)
        self.out_entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 8))
        self.btn_browse = self._btn(r1, "选择…", self.browse_outdir, "#E2E8F0", TEXT, "#CBD5E1", width=6, size=9, pady=6)
        self.btn_browse.pack(side="left", padx=(0, 6))
        self.btn_openout = self._btn(r1, "打开", self.open_output_dir, "#E2E8F0", TEXT, "#CBD5E1", width=5, size=9, pady=6)
        self.btn_openout.pack(side="left")

        # options row
        r2 = tk.Frame(c1, bg=CARD)
        r2.pack(fill="x", padx=16, pady=(6, 2))
        self.cb_slice = tk.Checkbutton(r2, text="每", variable=self.slice_enabled_var, command=self._update_slice_controls, bg=CARD, activebackground=CARD, fg=TEXT, font=(FONT, 10), selectcolor="#FFFFFF", highlightthickness=0)
        self.cb_slice.pack(side="left", padx=(0, 2))
        self.spin_minutes = tk.Spinbox(r2, from_=1, to=240, increment=1, textvariable=self.slice_minutes_var, width=4, font=(FONT, 10, "bold"), relief="flat", bg="#F8FAFC", fg=ACCENT_DARK, justify="center", highlightthickness=1, highlightbackground="#CBD5E1", buttonbackground="#E2E8F0")
        self.spin_minutes.pack(side="left", padx=(0, 4), ipady=2)
        tk.Label(r2, text="分钟自动切片保存（每段自动转 M4A，可边录边听）", bg=CARD, fg=TEXT, font=(FONT, 10)).pack(side="left", padx=(0, 16))
        self.cb_wait = tk.Checkbutton(r2, text="未开播时自动等待", variable=self.wait_for_start_var, bg=CARD, activebackground=CARD, fg=TEXT, font=(FONT, 10), selectcolor="#FFFFFF", highlightthickness=0)
        self.cb_wait.pack(side="left", padx=(0, 10))
        self.cb_open = tk.Checkbutton(r2, text="完成后打开文件夹", variable=self.auto_open_var, bg=CARD, activebackground=CARD, fg=TEXT, font=(FONT, 10), selectcolor="#FFFFFF", highlightthickness=0)
        self.cb_open.pack(side="left")

        # quality row
        r3 = tk.Frame(c1, bg=CARD)
        r3.pack(fill="x", padx=16, pady=(1, 8))
        tk.Label(r3, text="音质：直接保存官方直播源流（AAC 48 kHz 立体声，约 95–100 kbps，源流上限），不二次压缩；M4A 为无损转封装。", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(anchor="w")

        # ---------------- card 2: space info + progress
        c2 = self._card(body, pady=(12, 0))
        self.info_frame = tk.Frame(c2, bg=CARD)
        self.info_frame.pack(fill="x", padx=16, pady=(10, 2))
        self.lbl_title = tk.Label(self.info_frame, textvariable=self.title_var, bg=CARD, fg=TEXT, font=(FONT, 15, "bold"), anchor="w", justify="left", wraplength=1040)
        self.lbl_title.pack(fill="x")
        self.lbl_meta = tk.Label(self.info_frame, textvariable=self.meta_var, bg=CARD, fg="#334155", font=(FONT, 10), anchor="w", justify="left")
        self.lbl_meta.pack(fill="x", pady=(5, 0))
        self.lbl_key = tk.Label(self.info_frame, textvariable=self.key_var, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="w")
        self.lbl_key.pack(fill="x", pady=(2, 0))
        prow = tk.Frame(self.info_frame, bg=CARD)
        prow.pack(fill="x", pady=(4, 0))
        tk.Label(prow, text="播放地址", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="left", padx=(0, 6))
        self.playlist_entry = tk.Entry(prow, textvariable=self.playlist_var, font=(MONO, 8), relief="flat", bg="#F8FAFC", fg="#64748B", readonlybackground="#F8FAFC", highlightthickness=0)
        self.playlist_entry.configure(state="readonly")
        self.playlist_entry.pack(side="left", fill="x", expand=True, ipady=3)
        self.btn_copy_pl = tk.Button(prow, text="复制", command=self.copy_playlist, bg="#E2E8F0", fg=TEXT, activebackground="#CBD5E1", relief="flat", bd=0, cursor="hand2", font=(FONT, 8), padx=8, pady=2)
        self.btn_copy_pl.pack(side="left", padx=(6, 0))

        tk.Frame(c2, bg=BORDER, height=1).pack(fill="x", padx=0, pady=(10, 0))

        # progress area
        prog = tk.Frame(c2, bg=CARD)
        prog.pack(fill="x", padx=16, pady=(8, 10))
        pt = tk.Frame(prog, bg=CARD)
        pt.pack(fill="x")
        self.lbl_status = tk.Label(pt, textvariable=self.status_var, bg=CARD, fg=ACCENT_DARK, font=(FONT, 12, "bold"))
        self.lbl_status.pack(side="left")
        tk.Label(pt, textvariable=self.saved_slices_var, bg=CARD, fg=SUCCESS_DARK, font=(FONT, 10, "bold")).pack(side="right")

        # stat boxes
        stats = tk.Frame(prog, bg=CARD)
        stats.pack(fill="x", pady=(8, 4))
        def stat_box(parent, label, var, color=TEXT):
            f = tk.Frame(parent, bg="#F8FAFC", highlightthickness=1, highlightbackground="#EEF2F7")
            f.pack(side="left", fill="x", expand=True, padx=(0, 8))
            tk.Label(f, text=label, bg="#F8FAFC", fg=MUTED, font=(FONT, 9), anchor="w").pack(fill="x", padx=10, pady=(4, 0))
            tk.Label(f, textvariable=var, bg="#F8FAFC", fg=color, font=(MONO, 12, "bold"), anchor="w").pack(fill="x", padx=10, pady=(0, 4))
            return f
        stat_box(stats, "已录时长", self.recorded_var)
        stat_box(stats, "分片数", self.segs_var)
        stat_box(stats, "文件大小", self.size_var)
        stat_box(stats, "序列缺口", self.gaps_var)

        self.slice_bar = ttk.Progressbar(prog, mode="determinate", maximum=100, value=0, style="Horizontal.TProgressbar")
        self.slice_bar.pack(fill="x", pady=(8, 3))
        tk.Label(prog, textvariable=self.slice_info_var, bg=CARD, fg="#475569", font=(FONT, 9), anchor="w").pack(fill="x")

        # ---- live monitor row: 边录边播 ----
        mrow = tk.Frame(prog, bg=CARD)
        mrow.pack(fill="x", pady=(7, 0))
        self.btn_monitor = tk.Button(mrow, text="▶ 边录边播（试听）", command=self.start_monitor_click, bg="#E0F2FE", fg="#0369A1", activebackground="#BAE6FD", activeforeground="#0C4A6E", relief="flat", bd=0, cursor="hand2", font=(FONT, 9, "bold"), padx=12, pady=5)
        self.btn_monitor.pack(side="left", padx=(0, 6))
        self.btn_monitor_stop = tk.Button(mrow, text="■ 停止试听", command=self.stop_monitor_click, bg="#F1F5F9", fg=MUTED, activebackground="#E2E8F0", activeforeground=TEXT, relief="flat", bd=0, cursor="hand2", font=(FONT, 9), padx=12, pady=5, state="disabled")
        self.btn_monitor_stop.pack(side="left", padx=(0, 10))
        self.cb_auto_monitor = tk.Checkbutton(mrow, text="录制时自动开启试听", variable=self.auto_monitor_var, command=self._save_settings, bg=CARD, activebackground=CARD, fg=TEXT, font=(FONT, 9), selectcolor="#FFFFFF", highlightthickness=0)
        self.cb_auto_monitor.pack(side="left")
        self.lbl_monitor = tk.Label(mrow, textvariable=self.monitor_status_var, bg=CARD, fg=MUTED, font=(FONT, 9), anchor="e")
        self.lbl_monitor.pack(side="right")

        # ---------------- notebook: log / history
        self.nb = ttk.Notebook(body)
        self.nb.pack(fill="both", expand=True, pady=(12, 0))

        tab_log = tk.Frame(self.nb, bg=CARD)
        self.nb.add(tab_log, text="  录制日志  ")
        self.log_text = ScrolledText(tab_log, bg="#0B1220", fg="#E2E8F0", insertbackground="#FFFFFF", relief="flat", font=(MONO, 10), wrap="word", state="disabled", padx=10, pady=8, borderwidth=0)
        self.log_text.pack(fill="both", expand=True, padx=6, pady=6)
        self.log_text.tag_configure("warn", foreground="#FBBF24")
        self.log_text.tag_configure("err", foreground="#F87171")
        self.log_text.tag_configure("ok", foreground="#4ADE80")

        tab_hist = tk.Frame(self.nb, bg=CARD)
        self.nb.add(tab_hist, text="  历史录制  ")
        hwrap = tk.Frame(tab_hist, bg=CARD)
        hwrap.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        cols = ("started", "title", "duration", "size", "status", "slices")
        self.hist_tree = ttk.Treeview(hwrap, columns=cols, show="headings", selectmode="browse")
        self.hist_tree.heading("started", text="录制开始")
        self.hist_tree.heading("title", text="空间 / 主持人")
        self.hist_tree.heading("duration", text="已录时长")
        self.hist_tree.heading("size", text="大小")
        self.hist_tree.heading("status", text="状态")
        self.hist_tree.heading("slices", text="切片数")
        self.hist_tree.column("started", width=135, anchor="w", stretch=False)
        self.hist_tree.column("title", width=470, anchor="w", stretch=True)
        self.hist_tree.column("duration", width=95, anchor="center", stretch=False)
        self.hist_tree.column("size", width=95, anchor="e", stretch=False)
        self.hist_tree.column("status", width=95, anchor="center", stretch=False)
        self.hist_tree.column("slices", width=60, anchor="center", stretch=False)
        self.hist_tree.pack(side="left", fill="both", expand=True)
        hsb = ttk.Scrollbar(hwrap, orient="vertical", command=self.hist_tree.yview)
        hsb.pack(side="right", fill="y")
        self.hist_tree.configure(yscrollcommand=hsb.set)
        self.hist_tree.bind("<Double-1>", lambda e: self.history_open_folder())
        hbar = tk.Frame(tab_hist, bg=CARD)
        hbar.pack(fill="x", padx=8, pady=(2, 8))
        tk.Button(hbar, text="打开文件夹", command=self.history_open_folder, bg="#E2E8F0", fg=TEXT, activebackground="#CBD5E1", relief="flat", bd=0, cursor="hand2", font=(FONT, 9), padx=12, pady=5).pack(side="left", padx=(0, 6))
        tk.Button(hbar, text="▶ 播放最新 M4A", command=self.history_play, bg="#DBEAFE", fg=ACCENT_DARK, activebackground="#BFDBFE", relief="flat", bd=0, cursor="hand2", font=(FONT, 9, "bold"), padx=12, pady=5).pack(side="left", padx=(0, 6))
        tk.Button(hbar, text="把旧 AAC 转成 M4A", command=self.history_convert, bg="#E2E8F0", fg=TEXT, activebackground="#CBD5E1", relief="flat", bd=0, cursor="hand2", font=(FONT, 9), padx=12, pady=5).pack(side="left", padx=(0, 6))
        tk.Button(hbar, text="刷新", command=self._refresh_history, bg="#E2E8F0", fg=TEXT, activebackground="#CBD5E1", relief="flat", bd=0, cursor="hand2", font=(FONT, 9), padx=12, pady=5).pack(side="right")
        tk.Label(hbar, text="双击一行可打开其文件夹", bg=CARD, fg=MUTED, font=(FONT, 9)).pack(side="right", padx=(0, 12))

    def _load_icon(self):
        try:
            if os.path.isfile(ICON_PATH):
                self.root.iconbitmap(ICON_PATH)
            if os.path.isfile(ICON_PNG):
                self._icon_img = tk.PhotoImage(file=ICON_PNG)
                self.root.iconphoto(True, self._icon_img)
        except Exception:
            pass

    def _update_footer(self):
        px = self.settings.get("proxy") or "自动/直连"
        ff = self.ffmpeg_path or "未找到（仅保留 AAC）"
        self.footer_var.set(f"代理：{px}    ·    ffmpeg：{ff}    ·    源流：AAC 48 kHz 立体声（无损保存，不二次压缩）")

    def _update_slice_controls(self):
        state = "normal" if self.slice_enabled_var.get() else "disabled"
        try:
            self.spin_minutes.configure(state=state)
        except Exception:
            pass

    # ------------------------------------------------------------------ log/status
    def _log(self, msg, tag=None):
        ts = time.strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        if tag:
            self.log_text.insert("end", f"[{ts}] {msg}\n", tag)
        else:
            self.log_text.insert("end", f"[{ts}] {msg}\n")
        # cap log length
        try:
            if int(self.log_text.index("end-1c").split(".")[0]) > 3000:
                self.log_text.delete("1.0", "500.0")
        except Exception:
            pass
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _set_status(self, text, color=None):
        self.status_var.set(text)
        if color:
            self.lbl_status.configure(fg=color)

    def _set_busy(self, busy, status_text=None, status_color=None):
        self.busy = busy
        if busy:
            self.btn_parse.configure(state="disabled")
            self.btn_start.configure(state="disabled")
            self.btn_stop.configure(state="normal" if self.worker_kind == "record" else "disabled")
            self.btn_paste.configure(state="disabled")
            self.cb_wait.configure(state="normal")  # just keep normal
        else:
            self.btn_parse.configure(state="normal")
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.btn_paste.configure(state="normal")
        if status_text is not None:
            self._set_status(status_text, status_color)

    # ------------------------------------------------------------------ UI actions
    def paste_url(self):
        try:
            txt = self.root.clipboard_get().strip()
            if txt:
                # if clipboard has extra text, try to find an x.com spaces link
                m = re.search(r"https?://(?:www\.)?(?:x|twitter)\.com/(?:i/)?(?:spaces|broadcasts|chat)/[A-Za-z0-9]+[^\s]*", txt)
                if m:
                    txt = m.group(0)
                self.url_var.set(txt)
                self._append_info_hint()
        except Exception:
            pass

    def _append_info_hint(self):
        self.title_var.set("链接已粘贴 — 点「解析」查看空间信息，或直接「开始录制」")
        self.meta_var.set("主持人：—    听众：—    状态：—")
        self.key_var.set("media_key：—    开播时间：—")
        self.playlist_var.set("—")
        self.current_info = {}

    def browse_outdir(self):
        d = filedialog.askdirectory(initialdir=self.outdir_var.get() or BASE_DIR, title="选择保存目录")
        if d:
            self.outdir_var.set(os.path.normpath(d))
            self._save_settings()
            self._refresh_history()

    def open_output_dir(self):
        d = self.outdir_var.get().strip() or os.path.join(BASE_DIR, "recordings")
        try:
            os.makedirs(d, exist_ok=True)
            os.startfile(d)
        except Exception as e:
            messagebox.showerror("打不开文件夹", str(e))

    def copy_playlist(self):
        p = (self.current_info or {}).get("playlist_url")
        if not p:
            messagebox.showinfo("提示", "还没有解析到播放地址。")
            return
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(p)
            self._log("播放地址已复制到剪贴板。")
        except Exception:
            pass

    def _save_settings(self):
        try:
            self.settings.update({
                "out_dir": self.outdir_var.get().strip() or os.path.join(BASE_DIR, "recordings"),
                "slice_enabled": bool(self.slice_enabled_var.get()),
                "slice_minutes": self._safe_minutes_raw(),
                "wait_for_start": bool(self.wait_for_start_var.get()),
                "auto_open": bool(self.auto_open_var.get()),
                "auto_monitor": bool(self.auto_monitor_var.get()),
            })
            with open(SETTINGS_PATH, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def _safe_minutes_raw(self):
        try:
            return max(1, min(240, int(float(self.slice_minutes_var.get()))))
        except Exception:
            return 30

    def open_settings(self):
        if self.busy:
            messagebox.showinfo("提示", "录制/解析进行中，暂时不能修改设置。")
            return
        win = tk.Toplevel(self.root)
        win.title("设置")
        win.geometry("640x390")
        win.configure(bg=BG)
        win.transient(self.root)
        win.grab_set()
        try:
            win.iconbitmap(ICON_PATH)
        except Exception:
            pass
        pad = tk.Frame(win, bg=BG)
        pad.pack(fill="both", expand=True, padx=18, pady=16)
        tk.Label(pad, text="高级设置", bg=BG, fg=TEXT, font=(FONT, 14, "bold")).pack(anchor="w")

        proxy_var = tk.StringVar(value=self.settings.get("proxy", ""))
        ff_var = tk.StringVar(value=self.ffmpeg_path)
        qid_var = tk.StringVar(value=self.settings.get("query_id", DEFAULT_QUERY_ID))

        def field(label, var, hint, browse=False):
            tk.Label(pad, text=label, bg=BG, fg=TEXT, font=(FONT, 10, "bold")).pack(anchor="w", pady=(13, 3))
            f = tk.Frame(pad, bg=BG)
            f.pack(fill="x")
            e = tk.Entry(f, textvariable=var, font=(FONT, 10), relief="flat", bg="#FFFFFF", highlightthickness=1, highlightbackground="#CBD5E1", highlightcolor=ACCENT)
            e.pack(side="left", fill="x", expand=True, ipady=6)
            if browse:
                def choose():
                    p = filedialog.askopenfilename(parent=win, title="选择 ffmpeg.exe", filetypes=[("ffmpeg", "ffmpeg.exe"), ("可执行文件", "*.exe"), ("所有文件", "*.*")])
                    if p:
                        var.set(p)
                tk.Button(f, text="浏览…", command=choose, bg="#E2E8F0", fg=TEXT, relief="flat", bd=0, cursor="hand2", font=(FONT, 9), padx=10, pady=5).pack(side="left", padx=(6, 0))
            tk.Label(pad, text=hint, bg=BG, fg=MUTED, font=(FONT, 9), justify="left", anchor="w").pack(anchor="w", pady=(2, 0))

        field("HTTP 代理", proxy_var, "留空 = 走环境变量/直连；例：http://127.0.0.1:7890（首次启动已自动检测当前系统代理）")
        field("ffmpeg 路径", ff_var, "用于把 .aac 无损转封装为 .m4a；边录边播用同目录的 ffplay.exe。留空则自动查找 PATH / D:\\ffmpeg\\bin\\ffmpeg.exe")
        field("AudioSpaceById queryId（高级）", qid_var, "仅当解析报 404 / queryId 失效时再改：从 DevTools 里任一 AudioSpaceById 请求地址中取这一段")

        btns = tk.Frame(pad, bg=BG)
        btns.pack(fill="x", pady=(18, 0))
        def save():
            self.settings["proxy"] = normalize_proxy(proxy_var.get())
            try:
                self.ffmpeg_path = ff_var.get().strip() or find_ffmpeg() or ""
            except Exception:
                self.ffmpeg_path = ff_var.get().strip()
            self.settings["ffmpeg"] = self.ffmpeg_path
            self.settings["query_id"] = (qid_var.get().strip() or DEFAULT_QUERY_ID)
            self._save_settings()
            self._update_footer()
            self._log(f"设置已保存。代理：{self.settings['proxy'] or '自动/直连'}；ffmpeg：{self.ffmpeg_path or '未找到'}；queryId：{self.settings['query_id']}")
            win.destroy()
        tk.Button(btns, text="保存设置", command=save, bg=ACCENT, fg="#FFFFFF", activebackground=ACCENT_DARK, activeforeground="#FFFFFF", relief="flat", bd=0, cursor="hand2", font=(FONT, 10, "bold"), padx=18, pady=7).pack(side="right")
        tk.Button(btns, text="取消", command=win.destroy, bg="#E2E8F0", fg=TEXT, activebackground="#CBD5E1", relief="flat", bd=0, cursor="hand2", font=(FONT, 10), padx=18, pady=7).pack(side="right", padx=(0, 8))
        win.wait_window()

    # ------------------------------------------------------------------ resolve worker
    def _space_to_info(self, space_id, space):
        md = space.get("metadata") or {}
        creator = (((md.get("creator_results") or {}).get("result") or {}).get("core") or {})
        parts = space.get("participants") or {}
        admins = []
        for a in parts.get("admins") or []:
            admins.append({"name": a.get("display_name"), "screen_name": a.get("twitter_screen_name"), "role": "admin"})
        speakers = []
        for a in parts.get("speakers") or []:
            speakers.append({"name": a.get("display_name"), "screen_name": a.get("twitter_screen_name"), "role": "speaker"})
        return {
            "resolved_utc": utcnow(),
            "space_url": f"https://x.com/i/spaces/{space_id}",
            "space_id": space_id,
            "title": md.get("title"),
            "state": md.get("state"),
            "media_key": md.get("media_key"),
            "listeners": md.get("total_live_listeners"),
            "started_at_ms": md.get("started_at") or md.get("start"),
            "replay_available": md.get("is_space_available_for_replay"),
            "creator": creator.get("screen_name") or creator.get("name"),
            "hosts": admins[:8],
            "speakers": speakers[:12],
        }

    def resolve_click(self):
        if self.busy:
            return
        raw = self.url_var.get().strip()
        if not raw:
            messagebox.showinfo("提示", "请先粘贴 Space 的链接或 ID。")
            return
        try:
            space_id = parse_space_id(raw)
        except SystemExit as e:
            messagebox.showwarning("链接无效", str(e))
            return
        self.worker_kind = "resolve"
        self.cancel_event = threading.Event()
        self._set_busy(True, "正在解析空间信息…", ACCENT_DARK)
        self._log(f"正在解析：{raw}")
        proxy = normalize_proxy(self.settings.get("proxy", "")) or None
        qid = (self.settings.get("query_id") or DEFAULT_QUERY_ID).strip()
        self.worker = threading.Thread(target=self._resolve_worker, args=(space_id, proxy, qid), daemon=True)
        self.worker.start()

    def _resolve_worker(self, space_id, proxy, qid):
        try:
            client = XSpaceClient(proxy=proxy, query_id=qid)
            space = client.get_space(space_id)
            info = self._space_to_info(space_id, space)
            self.q.put(("info", info))
            if str(info.get("state", "")).lower() == "running" and info.get("media_key"):
                try:
                    stream = client.get_stream(info["media_key"])
                    src = stream.get("source") or {}
                    info.update({
                        "playback_status": src.get("status"),
                        "stream_type": src.get("streamType"),
                        "chat_permission_type": stream.get("chatPermissionType"),
                        "live_chat_read_only": stream.get("liveChatReadOnly"),
                        "playlist_url": extract_playback(stream),
                    })
                    self.q.put(("info", info))
                except Exception as e:
                    self.q.put(("rec_log", f"取播放地址失败：{e}"))
            self.q.put(("resolve_done", info))
        except Exception as e:
            self.q.put(("error", ("解析失败", str(e))))
            self.q.put(("rec_log", traceback.format_exc()))

    def _apply_info(self, info):
        self.current_info = info or {}
        title = info.get("title") or "（无标题）"
        creator = info.get("creator")
        self.title_var.set(f"《{title}》" + (f"  —  @{creator}" if creator else ""))
        state_raw = str(info.get("state") or "未知")
        state_map = {"running": "正在直播", "ended": "已结束", "timedout": "已超时结束", "notstarted": "尚未开播", "prepublished": "尚未开播", "canceled": "已取消"}
        state_cn = state_map.get(state_raw.lower(), state_raw)
        hosts = info.get("hosts") or []
        host_txt = "、".join([f"{h.get('name') or ''} @{h.get('screen_name') or ''}".strip() for h in hosts[:4]]) or "—"
        n_spk = len(info.get("speakers") or [])
        listeners = info.get("listeners")
        lst = str(listeners) if listeners is not None else "—"
        self.meta_var.set(f"主持人：{host_txt}    ·    发言者：{n_spk} 位    ·    听众：{lst}    ·    状态：{state_cn}")
        ms = info.get("started_at_ms")
        start_txt = "—"
        if ms:
            try:
                start_txt = datetime.fromtimestamp(float(ms) / 1000.0).strftime("%m-%d %H:%M:%S")
            except Exception:
                pass
        self.key_var.set(f"media_key：{info.get('media_key') or '—'}    ·    开播时间：{start_txt}    ·    回放：{'可用' if info.get('replay_available') else '不可用'}")
        pl = info.get("playlist_url") or ""
        self.playlist_var.set(pl or "尚未取得（点「解析」获取）")
        if info.get("media_key") and not self.busy:
            # keep info visible; status set by caller
            pass

    # ------------------------------------------------------------------ recording worker
    def _minutes_value(self):
        if not self.slice_enabled_var.get():
            return 0.0
        try:
            m = float(self.slice_minutes_var.get())
        except Exception:
            raise ValueError("切片时长请输入 1–240 之间的数字（分钟）。")
        if not (1 <= m <= 240):
            raise ValueError("切片时长需在 1–240 分钟之间。")
        return m

    def start_click(self):
        if self.busy:
            return
        raw = self.url_var.get().strip()
        if not raw:
            messagebox.showinfo("提示", "请先粘贴 Space 的链接或 ID。")
            return
        try:
            space_id = parse_space_id(raw)
        except SystemExit as e:
            messagebox.showwarning("链接无效", str(e))
            return
        try:
            slice_minutes = self._minutes_value()
        except ValueError as e:
            messagebox.showwarning("切片设置", str(e))
            return
        out_root = self.outdir_var.get().strip() or os.path.join(BASE_DIR, "recordings")
        try:
            os.makedirs(out_root, exist_ok=True)
        except Exception as e:
            messagebox.showerror("保存目录无效", str(e))
            return
        self._save_settings()
        self.worker_kind = "record"
        self.cancel_event = threading.Event()
        self.active_rec = None
        self.active_out_dir = None
        self._auto_tried_rec = None
        if self.player is not None:
            self.stop_monitor(silent=True)
        self._set_busy(True, "正在解析空间信息…", ACCENT_DARK)
        self.recorded_var.set("00:00:00")
        self.elapsed_var.set("00:00:00")
        self.segs_var.set("0 片")
        self.size_var.set("0 B")
        self.gaps_var.set("0")
        self.saved_slices_var.set("已保存 0 段")
        self.slice_info_var.set("正在准备录制…")
        self.slice_bar["value"] = 0
        self._log(f"开始任务：{raw}  →  {out_root}  |  " + (f"每 {slice_minutes:g} 分钟切片" if slice_minutes else "单文件模式"))
        proxy = normalize_proxy(self.settings.get("proxy", "")) or None
        qid = (self.settings.get("query_id") or DEFAULT_QUERY_ID).strip()
        # Always losslessly remux finished files to M4A (single-file mode remuxes when recording ends).
        args = (space_id, out_root, slice_minutes, True, bool(self.wait_for_start_var.get()), bool(self.auto_open_var.get()), proxy, qid, self.cancel_event, self.ffmpeg_path)
        self.worker = threading.Thread(target=self._record_worker, args=args, daemon=True)
        self.worker.start()

    def _record_worker(self, space_id, out_root, slice_minutes, do_mux, wait_start, auto_open, proxy, qid, cancel_event, ffmpeg_path):
        rec = None
        done_evt = threading.Event()
        try:
            client = XSpaceClient(proxy=proxy, query_id=qid)
            space = None
            info = None
            last_err = None
            while True:
                if cancel_event.is_set():
                    self.q.put(("cancelled", None))
                    return
                try:
                    space = client.get_space(space_id)
                    last_err = None
                except Exception as e:
                    last_err = e
                    self.q.put(("rec_log", f"解析失败，稍后重试：{e}"))
                    if cancel_event.wait(4.0):
                        self.q.put(("cancelled", None))
                        return
                    continue
                info = self._space_to_info(space_id, space)
                self.q.put(("info", info))
                state = str(info.get("state") or "").lower()
                if state == "running":
                    break
                if state in ("notstarted", "prepublished", "scheduled", "upcoming", "not_started") or not state:
                    if not wait_start:
                        raise RuntimeError("该空间尚未开播。勾选「未开播时自动等待」后，工具会自动等到开播再开始录制。")
                    self.q.put(("status", f"等待开播中…（当前状态：{info.get('state') or '未知'}）"))
                    if cancel_event.wait(12.0):
                        self.q.put(("cancelled", None))
                        return
                    continue
                # ended / timedout / canceled
                replay_ok = bool(info.get("replay_available"))
                raise RuntimeError(f"该空间当前不在直播（state={info.get('state') or '未知'}）。" + ("官方回放可用，但本工具目前只录制直播。" if replay_ok else "没有可用回放，无法录制已结束的内容。"))

            # live -> get stream url
            self.q.put(("status", "正在获取直播音频流…"))
            if cancel_event.is_set():
                self.q.put(("cancelled", None))
                return
            media_key = info.get("media_key")
            if not media_key:
                raise RuntimeError("没有 media_key，Space 可能已结束或不可用。")
            stream = client.get_stream(media_key)
            src = stream.get("source") or {}
            playlist = extract_playback(stream)
            info.update({
                "playback_status": src.get("status"),
                "stream_type": src.get("streamType"),
                "chat_permission_type": stream.get("chatPermissionType"),
                "live_chat_read_only": stream.get("liveChatReadOnly"),
                "playlist_url": playlist,
            })
            self.q.put(("info", info))
            if not playlist or "/geoblocked/" in playlist:
                raise RuntimeError("没有拿到可用的播放地址（可能地区受限或直播刚结束）。")

            # create a fresh folder for this recording
            title = info.get("title") or "space"
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            folder = safe_filename(f"{title}_{stamp}", 80)
            out_dir = os.path.join(out_root, folder)
            k = 2
            while os.path.exists(out_dir):
                out_dir = os.path.join(out_root, safe_filename(f"{title}_{stamp}_{k}", 84))
                k += 1
            os.makedirs(out_dir, exist_ok=True)
            info["recording_folder"] = out_dir
            with open(os.path.join(out_dir, "space_info.json"), "w", encoding="utf-8") as f:
                json.dump(info, f, ensure_ascii=False, indent=2)
            url_file = os.path.join(out_dir, "playlist_url.txt")
            with open(url_file, "w", encoding="utf-8") as f:
                f.write(playlist + "\n")

            # background refresher for playlist URL
            def refresher():
                rc = XSpaceClient(proxy=proxy, query_id=qid)
                current = playlist
                err_streak = 0
                while not done_evt.wait(20.0):
                    if cancel_event.is_set():
                        break
                    try:
                        j = rc.get_stream(media_key)
                        u = extract_playback(j)
                        err_streak = 0
                        if u and u != current:
                            current = u
                            with open(url_file + ".tmp", "w", encoding="utf-8") as f:
                                f.write(u + "\n")
                            os.replace(url_file + ".tmp", url_file)
                            self.q.put(("rec_log", "播放地址已更新（live_video_stream/status）"))
                    except Exception as e:
                        err_streak += 1
                        if err_streak <= 2:
                            self.q.put(("rec_log", f"刷新播放地址失败（自动重试）：{e}"))

            threading.Thread(target=refresher, daemon=True).start()

            name = safe_filename(f"{title}_{space_id}", 60)
            rec_args = SimpleNamespace(
                playlist=playlist, out=out_dir, name=name,
                note=f"{title} | {info.get('space_url')}",
                broadcast=space_id, proxy=proxy, interval=1.0, stale=40.0, fail_limit=8,
                max_seconds=0.0, stop_file="", url_file=url_file,
                slice_minutes=slice_minutes, mux=do_mux, ffmpeg=ffmpeg_path or None,
            )
            rec = GuiRecorder(rec_args, self.q)
            self.active_rec = rec
            self.active_out_dir = out_dir
            self.q.put(("rec_started", {"out_dir": out_dir, "name": name}))
            rec.run()
            self.active_rec = None
            summary = {
                "out_dir": out_dir, "title": title, "slices": rec.slices, "bytes": rec.total_bytes,
                "duration": rec.total_duration, "gaps": sorted(rec.gaps), "auto_open": auto_open,
            }
            self.q.put(("done", summary))
        except Exception as e:
            self.active_rec = None
            msg = str(e)
            try:
                with open(os.path.join(out_dir, "recorder.log"), "a", encoding="utf-8") as f:
                    f.write(traceback.format_exc())
            except Exception:
                pass
            self.q.put(("error", ("录制失败", msg)))
            self.q.put(("rec_log", traceback.format_exc()))
        finally:
            done_evt.set()
            if rec is not None:
                self.active_rec = None

    def stop_click(self):
        if self.cancel_event is not None:
            self.cancel_event.set()
        if self.active_rec is not None:
            self.active_rec.stop_flag = True
            self._set_status("正在停止并保存当前切片…", DANGER)
            self._log("收到停止请求，正在收尾当前切片（转 M4A 可能需要几秒）…")
        else:
            self._set_status("正在取消…", MUTED)
        self.btn_stop.configure(state="disabled")

    # ------------------------------------------------------------------ 边录边播
    def _find_active_source(self):
        """Find a currently-recording slice: this window's recorder first, else a fresh background CLI recorder."""
        rec = self.active_rec
        if rec is not None:
            cur = getattr(rec, "current_slice_path", None)
            if cur and os.path.isfile(cur):
                return cur, getattr(rec, "state_path", None), "本窗口录制"
        try:
            root_dir = os.path.abspath(self.outdir_var.get().strip() or os.path.join(BASE_DIR, "recordings"))
        except Exception:
            root_dir = os.path.join(BASE_DIR, "recordings")
        best = None
        try:
            for sp in glob.glob(os.path.join(root_dir, "*", "state.json")):
                try:
                    if time.time() - os.path.getmtime(sp) > 25.0:
                        continue
                    with open(sp, "r", encoding="utf-8") as f:
                        st = json.load(f)
                    cur = st.get("current_slice_file")
                    if not cur or not os.path.isfile(cur):
                        continue
                    try:
                        _u = str(st.get("updated_utc") or "").strip()
                        if _u.endswith("Z"):
                            _u = _u[:-1] + "+00:00"
                        if time.time() - datetime.fromisoformat(_u).timestamp() > 25.0:
                            continue
                    except Exception:
                        pass
                    score = os.path.getmtime(sp)
                    if best is None or score > best[0]:
                        best = (score, cur, sp, os.path.basename(os.path.dirname(sp)))
                except Exception:
                    continue
        except Exception:
            pass
        if best is not None:
            return best[1], best[2], f"后台录制 · {best[3]}"
        return None

    def start_monitor_click(self):
        self.start_monitor()

    def stop_monitor_click(self):
        self.stop_monitor()

    def start_monitor(self, aac_path=None, state_path=None, label=None):
        if self.player is not None:
            self.stop_monitor(silent=True)
        ffplay = find_ffplay(ffmpeg_path=(self.ffmpeg_path or None))
        if not ffplay:
            messagebox.showwarning("缺少 ffplay", "没有找到 ffplay.exe。\n通常它与 ffmpeg.exe 在同一个目录；请确认「设置 → ffmpeg 路径」正确，或设置环境变量 FFPLAY_PATH。")
            self._log("边录边播启动失败：未找到 ffplay.exe。", "warn")
            return False
        if not aac_path:
            src = self._find_active_source()
            if not src:
                messagebox.showinfo("边录边播", "当前没有正在录制的任务。\n先点「● 开始录制」，或等后台录制开始写入切片后再点试听。")
                return False
            aac_path, state_path, label = src
        else:
            label = label or "正在录制"
        try:
            player = AacLivePlayer(
                aac_path, ffplay, state_path=state_path, volume=75,
                log_callback=lambda *a: self.q.put(("rec_log", " ".join(str(x) for x in a))),
            )
            player.start()
        except Exception as e:
            messagebox.showerror("试听启动失败", str(e))
            self._log(f"试听启动失败：{e}", "err")
            return False
        self.player = player
        self.btn_monitor_stop.configure(state="normal", bg="#FEE2E2", fg=DANGER)
        self.monitor_status_var.set(f"🔊 试听中 · {label}（约 10–15 秒延迟）")
        self.lbl_monitor.configure(fg=SUCCESS_DARK)
        self._log(f"边录边播已开启：{os.path.basename(aac_path)}（从当前录制尾部开始跟随，约 10–15 秒延迟；播放的就是刚录下来的内容）")
        return True

    def stop_monitor(self, silent=False):
        p = self.player
        self.player = None
        if p is not None:
            try:
                p.stop()
            except Exception:
                pass
        self.btn_monitor_stop.configure(state="disabled", bg="#F1F5F9", fg=MUTED)
        self.monitor_status_var.set("试听：已停止")
        self.lbl_monitor.configure(fg=MUTED)
        if p is not None and not silent:
            self._log("已停止试听。")

    def _monitor_tick(self):
        p = self.player
        if p is None:
            return
        if not p.is_running() and (p.thread is None or not p.thread.is_alive()):
            self.player = None
            self.btn_monitor_stop.configure(state="disabled", bg="#F1F5F9", fg=MUTED)
            self.monitor_status_var.set("试听：已结束（录制收尾或播放器退出）")
            self.lbl_monitor.configure(fg=MUTED)

    # ------------------------------------------------------------------ queue/poll/tick
    def _poll_queue(self):
        if self.closing:
            return
        try:
            while True:
                kind, payload = self.q.get_nowait()
                self._handle_event(kind, payload)
        except queue.Empty:
            pass
        self.root.after(150, self._poll_queue)

    def _handle_event(self, kind, payload):
        if kind == "rec_log":
            msg = str(payload)
            if msg.startswith("seg "):
                return  # per-segment line is too noisy for the UI; counters come from _tick
            tag = None
            if "WARNING" in msg or "ERROR" in msg or "失败" in msg:
                tag = "warn"
            if "DONE" in msg or "saved" in msg:
                tag = "ok"
            self._log(msg, tag)
        elif kind == "status":
            self._set_status(payload, ACCENT_DARK)
        elif kind == "info":
            self._apply_info(payload)
        elif kind == "resolve_done":
            info = payload or {}
            st = str(info.get("state") or "").lower()
            self.worker_kind = ""
            if st == "running":
                self._set_busy(False, "解析成功 · 正在直播，可以开始录制", SUCCESS_DARK)
                self._log(f"解析成功：《{info.get('title')}》 | 状态 Running | 听众 {info.get('listeners')} | media_key {info.get('media_key')}", "ok")
                if info.get("playlist_url"):
                    self._log("已取得 m3u8 播放地址。")
            else:
                self._set_busy(False, f"解析完成 · 当前状态：{info.get('state') or '未知'}（未在直播）", MUTED)
                self._log(f"解析完成：《{info.get('title')}》 | 状态 {info.get('state')} | 回放可用：{info.get('replay_available')}")
        elif kind == "rec_started":
            self.active_out_dir = payload.get("out_dir")
            self._auto_tried_rec = None
            self._log(f"开始录制 → {self.active_out_dir}", "ok")
            self._set_status("● 正在录制", SUCCESS_DARK)
        elif kind == "done":
            self.active_rec = None
            self.worker_kind = ""
            out_dir = payload.get("out_dir")
            slices = payload.get("slices") or []
            self._set_busy(False, f"录制完成 · 共 {len(slices)} 个切片 · {fmt_size(payload.get('bytes'))}", SUCCESS_DARK)
            self.saved_slices_var.set(f"已保存 {len(slices)} 段")
            self.slice_info_var.set(f"完成，共 {len(slices)} 个切片，总时长 {fmt_hms(payload.get('duration', 0))}，总大小 {fmt_size(payload.get('bytes'))}")
            self._log(f"录制完成：{fmt_hms(payload.get('duration', 0))}，{fmt_size(payload.get('bytes'))}，{len(slices)} 个切片，缺口 {payload.get('gaps')}", "ok")
            self._log(f"输出目录：{out_dir}", "ok")
            for s in slices:
                self._log(f"  {s['index']:02d}: {os.path.basename(s.get('m4a_file') or s.get('aac_file'))}  ({s['duration_seconds']:.1f}s, {fmt_size(s.get('bytes'))})")
            self._refresh_history()
            if payload.get("auto_open") and out_dir:
                try:
                    os.startfile(out_dir)
                except Exception:
                    pass
        elif kind == "cancelled":
            self.active_rec = None
            self.worker_kind = ""
            self._set_busy(False, "已停止", MUTED)
            self._log("任务已取消/停止。")
            self._refresh_history()
        elif kind == "error":
            title, msg = payload
            self.active_rec = None
            self.worker_kind = ""
            self._set_busy(False, "任务出错", DANGER)
            self._log(f"{title}：{msg}", "err")
            messagebox.showerror(title, msg)
            self._refresh_history()
        elif kind == "history_dirty":
            self._refresh_history()

    def _tick(self):
        if self.closing:
            return
        rec = self.active_rec
        if rec is not None:
            elapsed = time.time() - rec.started
            self.elapsed_var.set(fmt_hms(elapsed))
            self.recorded_var.set(fmt_hms(getattr(rec, "total_duration", 0.0)))
            self.segs_var.set(f"{rec.seg_count} 片")
            self.size_var.set(fmt_size(rec.total_bytes))
            self.gaps_var.set(str(len(rec.gaps)))
            if getattr(rec, "slicing", False):
                self.slice_bar["maximum"] = max(1.0, rec.slice_seconds)
                self.slice_bar["value"] = min(rec.slice_duration, rec.slice_seconds)
                self.slice_info_var.set(
                    f"当前第 {rec.slice_index:02d} 段：{fmt_hms(rec.slice_duration, with_hours=False)} / {rec.slice_minutes:g} 分钟"
                    + (f"  ·  最近完成：{os.path.basename(rec.slices[-1].get('m4a_file') or rec.slices[-1]['aac_file'])}" if rec.slices else "")
                )
            else:
                self.slice_bar["maximum"] = 100
                self.slice_bar["value"] = 100 if rec.seg_count else 0
                self.slice_info_var.set("单文件模式：停止后自动把 AAC 无损转成 M4A")
            self.saved_slices_var.set(f"已保存 {len(rec.slices)} 段" + (f" · 最近：{os.path.basename(rec.slices[-1].get('m4a_file') or rec.slices[-1]['aac_file'])}" if rec.slices else ""))
            # 边录边播：本窗口开始的录制，录到约 3 个分片（约 9 秒）后自动开启试听
            if (self.auto_monitor_var.get() and self.player is None and self._auto_tried_rec is not rec
                    and rec.seg_count >= 3 and getattr(rec, "current_slice_path", None)
                    and os.path.isfile(rec.current_slice_path)):
                self._auto_tried_rec = rec
                self.start_monitor(rec.current_slice_path, rec.state_path, "本窗口录制")
        self._monitor_tick()
        self._hist_counter += 1
        if self._hist_counter % 16 == 0:
            self._refresh_history()
        self.root.after(500, self._tick)

    # ------------------------------------------------------------------ history
    def _refresh_history(self):
        try:
            root_dir = os.path.abspath(self.outdir_var.get().strip() or os.path.join(BASE_DIR, "recordings"))
        except Exception:
            root_dir = os.path.join(BASE_DIR, "recordings")
        rows = []
        if os.path.isdir(root_dir):
            for name in os.listdir(root_dir):
                folder = os.path.join(root_dir, name)
                if not os.path.isdir(folder):
                    continue
                mp = os.path.join(folder, "meta.json")
                if not os.path.isfile(mp):
                    continue
                try:
                    with open(mp, "r", encoding="utf-8") as f:
                        meta = json.load(f)
                except Exception:
                    continue
                info = {}
                ip = os.path.join(folder, "space_info.json")
                if os.path.isfile(ip):
                    try:
                        with open(ip, "r", encoding="utf-8") as f:
                            info = json.load(f)
                    except Exception:
                        info = {}
                title = info.get("title") or meta.get("title") or ""
                if not title:
                    title = str(meta.get("note") or "").split(" | ")[0].strip()
                if not title:
                    title = info.get("space_id") or meta.get("broadcast_id") or name
                creator = info.get("creator") or ""
                if not creator and info.get("hosts"):
                    creator = (info["hosts"][0] or {}).get("screen_name") or ""
                display_title = f"{title}  —  @{creator}" if creator else title
                started = iso_to_local(meta.get("recorder_started_utc"))
                st = {}
                sp = os.path.join(folder, "state.json")
                if os.path.isfile(sp):
                    try:
                        with open(sp, "r", encoding="utf-8") as f:
                            st = json.load(f)
                    except Exception:
                        st = {}
                slices = meta.get("slices") or []
                finished = bool(meta.get("recorder_finished_utc"))
                duration = meta.get("duration_seconds")
                if duration is None and slices:
                    duration = sum(float(s.get("duration_seconds") or 0) for s in slices)
                if duration is None:
                    dur = 0.0
                    tl = os.path.join(folder, "timeline.jsonl")
                    if os.path.isfile(tl):
                        try:
                            with open(tl, "r", encoding="utf-8", errors="replace") as f:
                                for line in f:
                                    try:
                                        dur += float(json.loads(line).get("duration") or 0)
                                    except Exception:
                                        pass
                        except Exception:
                            pass
                    duration = dur
                if not finished and st.get("elapsed_s"):
                    # reflecting live elapsed for in-progress folder
                    duration = max(duration or 0, st.get("elapsed_s", 0))
                size = meta.get("bytes") or st.get("bytes") or 0
                if not size:
                    try:
                        for pat in ("*.aac", "*.m4a"):
                            for p in glob.glob(os.path.join(folder, pat)):
                                size += os.path.getsize(p)
                    except Exception:
                        pass
                background_live = False
                try:
                    if not finished and st.get("updated_utc"):
                        _u = str(st.get("updated_utc")).strip()
                        if _u.endswith("Z"):
                            _u = _u[:-1] + "+00:00"
                        background_live = (time.time() - datetime.fromisoformat(_u).timestamp()) < 25
                except Exception:
                    background_live = False
                if self.active_rec is not None and self.active_out_dir and os.path.abspath(self.active_out_dir) == os.path.abspath(folder):
                    status = "● 录制中"
                elif finished:
                    status = "已完成"
                elif background_live:
                    status = "● 后台录制中"
                else:
                    status = "未收尾"
                # playable target: last m4a slice, else meta audio_file, else freshest m4a/aac
                play = None
                for s in reversed(slices):
                    if s.get("m4a_file") and os.path.isfile(s["m4a_file"]):
                        play = s["m4a_file"]
                        break
                if not play and meta.get("audio_file") and os.path.isfile(meta["audio_file"]):
                    play = meta["audio_file"]
                if not play:
                    m4 = sorted(glob.glob(os.path.join(folder, "*.m4a")), key=lambda p: os.path.getmtime(p))
                    if m4:
                        play = m4[-1]
                if not play:
                    aa = sorted(glob.glob(os.path.join(folder, "*.aac")), key=lambda p: os.path.getmtime(p))
                    if aa:
                        play = aa[-1]
                try:
                    _s = str(meta.get("recorder_started_utc") or "").strip()
                    if _s.endswith("Z"):
                        _s = _s[:-1] + "+00:00"
                    sort_ts = datetime.fromisoformat(_s).timestamp()
                except Exception:
                    sort_ts = os.path.getmtime(mp)
                rows.append({
                    "folder": folder, "started": started, "title": display_title, "duration": duration or 0,
                    "size": size or 0, "status": status, "slice_count": len(slices) or (1 if (finished and meta.get("audio_file")) else 0),
                    "play": play, "mtime": os.path.getmtime(mp), "sort_ts": sort_ts, "color": "recording" if status == "● 录制中" else "",
                })
        rows.sort(key=lambda r: r.get("sort_ts", 0), reverse=True)
        sel = None
        try:
            s = self.hist_tree.selection()
            if s:
                sel = self.history_rows.get(s[0], {}).get("folder")
        except Exception:
            sel = None
        self.hist_tree.delete(*self.hist_tree.get_children())
        self.history_rows = {}
        for r in rows:
            values = (r["started"], r["title"], fmt_hms(r["duration"]), fmt_size(r["size"]), r["status"], str(r["slice_count"]))
            iid = self.hist_tree.insert("", "end", values=values)
            self.history_rows[iid] = r
            if sel and os.path.abspath(sel) == os.path.abspath(r["folder"]):
                self.hist_tree.selection_set(iid)
        if rows:
            # show a subtle count in tab title? not necessary
            pass

    def _selected_history(self):
        s = self.hist_tree.selection()
        if not s:
            messagebox.showinfo("提示", "请先在「历史录制」里选中一条记录。")
            return None
        return self.history_rows.get(s[0])

    def history_open_folder(self):
        r = self._selected_history()
        if not r:
            return
        try:
            os.startfile(r["folder"])
        except Exception as e:
            messagebox.showerror("打不开", str(e))

    def history_play(self):
        r = self._selected_history()
        if not r:
            return
        if not r.get("play") or not os.path.isfile(r["play"]):
            messagebox.showinfo("提示", "这条记录还没有可播放的文件。")
            return
        # 正在录制的记录：用「边录边播」跟随增长中的 AAC（系统默认播放器打开增长文件不会自动跟播）
        if str(r.get("status") or "").find("录制中") >= 0:
            state_path = os.path.join(r["folder"], "state.json")
            aac = r.get("play")
            try:
                with open(state_path, "r", encoding="utf-8") as f:
                    cur = (json.load(f) or {}).get("current_slice_file")
                if cur and os.path.isfile(cur):
                    aac = cur
            except Exception:
                pass
            self.start_monitor(aac, state_path, "边录边播")
            return
        try:
            os.startfile(r["play"])
        except Exception as e:
            messagebox.showerror("播放失败", str(e))

    def history_convert(self):
        r = self._selected_history()
        if not r:
            return
        ff = self.ffmpeg_path or find_ffmpeg()
        if not ff:
            messagebox.showwarning("缺少 ffmpeg", "没有找到 ffmpeg。请在「设置」里指定 ffmpeg.exe 的路径。")
            return
        folder = r["folder"]
        aacs = sorted(glob.glob(os.path.join(folder, "*.aac")))
        targets = []
        for a in aacs:
            m = os.path.splitext(a)[0] + ".m4a"
            if not (os.path.exists(m) and os.path.getsize(m) > 0):
                targets.append((a, m))
        if not targets:
            messagebox.showinfo("提示", "这条记录里的 AAC 都已经有对应的 M4A 了。")
            return
        self._log(f"开始把 {len(targets)} 个 AAC 转成 M4A…")
        def work():
            ok = 0
            for a, m in targets:
                try:
                    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                    p = subprocess.run([ff, "-hide_banner", "-loglevel", "error", "-y", "-i", a, "-c:a", "copy", "-movflags", "+faststart", m], stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=900, creationflags=flags)
                    if p.returncode == 0 and os.path.exists(m) and os.path.getsize(m) > 0:
                        ok += 1
                        self.q.put(("rec_log", f"已转换：{os.path.basename(m)}"))
                    else:
                        self.q.put(("rec_log", f"转换失败：{os.path.basename(a)}：{(p.stderr or b'').decode('utf-8','replace')[:200]}"))
                except Exception as e:
                    self.q.put(("rec_log", f"转换出错：{os.path.basename(a)}：{e}"))
            self.q.put(("rec_log", f"M4A 转换结束：成功 {ok}/{len(targets)}"))
            self.q.put(("history_dirty", None))
        threading.Thread(target=work, daemon=True).start()

    # ------------------------------------------------------------------ close
    def on_close(self):
        if self.busy and self.worker is not None and self.worker.is_alive():
            if not messagebox.askyesno("正在录制", "录制仍在进行。\n关闭窗口会停止录制，并保存当前已录部分（当前切片会自动转成 M4A）。\n\n确定退出吗？"):
                return
            self.closing = True
            self.stop_click()
            deadline = time.time() + 25.0
            while self.worker is not None and self.worker.is_alive() and time.time() < deadline:
                try:
                    self.root.update()
                except Exception:
                    pass
                time.sleep(0.05)
        self.closing = True
        self.stop_monitor(silent=True)
        try:
            self._save_settings()
        except Exception:
            pass
        self.root.destroy()


def main():
    # allow auto-start from command line:  python xspace_gui.py <space-url>
    root = tk.Tk()
    app = App(root)
    if len(sys.argv) > 1:
        app.url_var.set(sys.argv[1])
        root.after(700, app.start_click)
    root.mainloop()


if __name__ == "__main__":
    main()
