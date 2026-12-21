#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
xspace_record.py — resolve an X (Twitter) Space to its HLS audio and record it.

Reverse-engineered public flow (verified 2026-12-19 against a live Space):
  1. POST https://api.x.com/1.1/guest/activate.json                  (public web bearer) -> guest_token
  2. GET  https://x.com/i/api/graphql/<queryId>/AudioSpaceById       (variables.id = space id)
        -> data.audioSpace.metadata.media_key  (e.g. "28_1234567890123456789")
  3. GET  https://api.x.com/1.1/live_video_stream/status/<media_key>
        -> source.noRedirectPlaybackUrl = dynamic_playlist.m3u8?type=live
           (also chatToken / lifecycleToken / chatPermissionType / liveChatReadOnly)
  4. GET the dynamic_playlist.m3u8 repeatedly; it lists ~4 AAC segments of ~3 s each,
     named chunk_<timestamp>_<sequence>_b.aac?type=live. Download each new sequence once
     and append to <out>/<name>.aac.

Usage:
  python xspace_record.py https://x.com/i/spaces/1a2b3c4d5e6f7g --out recordings/my_space
  python xspace_record.py https://x.com/i/spaces/1a2b3c4d5e6f7g --resolve-only
  python xspace_record.py 1a2b3c4d5e6f7g --proxy http://127.0.0.1:7890 --interval 1.0

Notes:
  * Query IDs (AudioSpaceById) rotate when X ships a new web build. If the GraphQL call
    starts returning 404/errors, pass a fresh --query-id (taken from any request to
    .../AudioSpaceById in DevTools), or simply pass --playlist <m3u8 URL> if you already
    grabbed the URL from the Network panel.
  * If X starts requiring a logged-in session, pass --cookie "auth_token=...; ct0=..." and
    --csrf-token <ct0>. The live_video_stream/status call itself was unauthenticated on
    2026-12-19 for this public Space.
"""
import argparse
import json
import os
import re
import sys
import threading
import time
from datetime import datetime

import requests

from record_space import Recorder, safe_filename, utcnow

API_BASE = "https://api.x.com/1.1/"
GRAPHQL_BASE = "https://x.com/i/api/graphql/"
# Public web-client bearer token (also shipped in yt-dlp's twitter extractor). Not a user secret.
WEB_BEARER = "AAAAAAAAAAAAAAAAAAAAANRILgAAAAAAnNwIzUejRCOuH5E6I8xnZz4puTs%3D1Zv7ttfk8LF81IUq16cHjhLTvJu4FA33AGWWjCpTnA"
DEFAULT_QUERY_ID = "zm3JmUpYWDXIUsf_33-ZrA"  # AudioSpaceById
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"

AUDIO_SPACE_FEATURES = {
    "dont_mention_me_view_api_enabled": True,
    "interactive_text_enabled": True,
    "responsive_web_edit_tweet_api_enabled": True,
    "responsive_web_enhance_cards_enabled": True,
    "responsive_web_uc_gql_enabled": True,
    "spaces_2022_h2_clipping": True,
    "spaces_2022_h2_spaces_communities": False,
    "standardized_nudges_misinfo": True,
    "tweet_with_visibility_results_prefer_gql_limited_actions_policy_enabled": False,
    "vibe_api_enabled": True,
}


def parse_space_id(s):
    s = s.strip()
    m = re.search(r"(?:x\.com|twitter\.com)/(?:i/)?(?:spaces|broadcasts|chat)/([A-Za-z0-9]+)", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"[A-Za-z0-9]{8,20}", s):
        return s
    raise SystemExit(f"Cannot parse a Space id from: {s!r}")


class XSpaceClient:
    def __init__(self, proxy=None, cookie=None, csrf_token=None, bearer=WEB_BEARER, query_id=DEFAULT_QUERY_ID, timeout=25):
        self.bearer = bearer
        self.query_id = query_id
        self.timeout = timeout
        self.cookie = cookie
        self.csrf_token = csrf_token
        self.guest_token = None
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": UA, "Origin": "https://x.com", "Referer": "https://x.com/", "Accept": "*/*"})
        if proxy:
            self.s.proxies = {"http": proxy, "https": proxy}
        if cookie:
            self.s.headers["Cookie"] = cookie

    @property
    def logged_in(self):
        return bool(self.cookie and ("auth_token=" in self.cookie or "ct0=" in self.cookie))

    def activate_guest(self):
        r = self.s.post(API_BASE + "guest/activate.json", headers={"Authorization": "Bearer " + self.bearer}, data=b"", timeout=self.timeout)
        r.raise_for_status()
        j = r.json()
        if not j.get("guest_token"):
            raise RuntimeError(f"guest/activate.json returned no guest_token: {r.text[:200]}")
        self.guest_token = j["guest_token"]
        return self.guest_token

    def _headers(self):
        h = {"Authorization": "Bearer " + self.bearer}
        if self.logged_in:
            h.update({"x-twitter-auth-type": "OAuth2Session", "x-twitter-active-user": "yes", "x-twitter-client-language": "en"})
            tok = self.csrf_token
            if not tok and self.cookie:
                m = re.search(r"ct0=([^;]+)", self.cookie)
                tok = m.group(1) if m else None
            if tok:
                h["x-csrf-token"] = tok
        else:
            if not self.guest_token:
                self.activate_guest()
            h["x-guest-token"] = self.guest_token
            h["x-twitter-active-user"] = "yes"
            h["x-twitter-client-language"] = "en"
        return h

    def get_space(self, space_id):
        variables = {
            "id": space_id,
            "isMetatagsQuery": True,
            "withDownvotePerspective": False,
            "withReactionsMetadata": False,
            "withReactionsPerspective": False,
            "withReplays": True,
            "withSuperFollowsUserFields": True,
            "withSuperFollowsTweetFields": True,
        }
        params = {
            "variables": json.dumps(variables, separators=(",", ":")),
            "features": json.dumps(AUDIO_SPACE_FEATURES, separators=(",", ":")),
        }
        url = f"{GRAPHQL_BASE}{self.query_id}/AudioSpaceById"
        last = None
        for attempt in range(3):
            r = self.s.get(url, params=params, headers=self._headers(), timeout=self.timeout)
            last = r
            if r.status_code == 200:
                try:
                    j = r.json()
                except ValueError:
                    raise RuntimeError(f"AudioSpaceById returned non-JSON (HTTP 200): {r.text[:200]}")
                if j.get("errors"):
                    msgs = "; ".join(str(e.get("message")) for e in j["errors"])
                    if "authorization" in msgs.lower() or "authenticat" in msgs.lower():
                        raise RuntimeError("AudioSpaceById requires authentication: " + msgs)
                data = (j.get("data") or {}).get("audioSpace")
                if not data:
                    raise RuntimeError("AudioSpaceById returned no audioSpace: " + r.text[:300])
                return data
            # 401/403/404: retry once with a fresh guest token (only when not logged in)
            if r.status_code in (401, 403, 404) and not self.logged_in and attempt == 0:
                self.guest_token = None
                continue
            break
        raise RuntimeError(f"AudioSpaceById failed: HTTP {last.status_code} {last.text[:200]!r} (query id may have rotated: use --query-id or --playlist)")

    def get_stream(self, media_key):
        url = API_BASE + f"live_video_stream/status/{media_key}"
        r = self.s.get(url, headers=self._headers(), timeout=self.timeout)
        if r.status_code in (401, 403) and not self.logged_in:
            self.guest_token = None
            r = self.s.get(url, headers=self._headers(), timeout=self.timeout)
        r.raise_for_status()
        j = r.json()
        return j


def extract_playback(stream_json):
    src = stream_json.get("source") or {}
    return src.get("noRedirectPlaybackUrl") or src.get("location")


def main():
    ap = argparse.ArgumentParser(description="Record a live X Space via the public AudioSpaceById -> live_video_stream -> HLS flow")
    ap.add_argument("space", nargs="?", help="Space URL or broadcast id, e.g. https://x.com/i/spaces/1a2b3c4d5e6f7g")
    ap.add_argument("--playlist", default=None, help="Skip API resolution and record this m3u8 URL directly")
    ap.add_argument("--out", default=None, help="Output directory (default: recordings/<spaceId>_<timestamp>)")
    ap.add_argument("--name", default=None, help="Output file prefix (default: space_<spaceId>)")
    ap.add_argument("--proxy", default=None, help="HTTP(S) proxy, e.g. http://127.0.0.1:7890 (default: env)")
    ap.add_argument("--interval", type=float, default=1.0, help="Playlist polling interval seconds")
    ap.add_argument("--stale", type=float, default=40.0, help="Stop after N seconds without new segments")
    ap.add_argument("--fail-limit", type=int, default=8)
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--stop-file", default="")
    ap.add_argument("--resolve-only", action="store_true", help="Only resolve and print Space info + playlist URL")
    ap.add_argument("--query-id", default=DEFAULT_QUERY_ID)
    ap.add_argument("--cookie", default=os.environ.get("X_COOKIE"), help="Optional logged-in Cookie header (auth_token=...; ct0=...)")
    ap.add_argument("--csrf-token", default=os.environ.get("X_CSRF_TOKEN"), help="Optional ct0 value when using --cookie")
    ap.add_argument("--bearer", default=WEB_BEARER)
    ap.add_argument("--slice-minutes", type=float, default=30.0, help="Save a finished, playable slice every N minutes (default 30; 0 = one single file)")
    ap.add_argument("--no-mux", dest="mux", action="store_false", default=True, help="Do not convert finished slices to .m4a (keep only raw .aac)")
    ap.add_argument("--ffmpeg", default=None, help="Explicit ffmpeg executable path")
    args = ap.parse_args()

    if not args.space and not args.playlist:
        ap.error("provide a Space URL/id or --playlist")

    space_id = parse_space_id(args.space) if args.space else None
    out = args.out or os.path.join(os.path.dirname(os.path.abspath(__file__)), "recordings", f"{space_id or 'space'}_{datetime.now().strftime('%Y%m%d-%H%M%S')}")
    os.makedirs(out, exist_ok=True)
    client = XSpaceClient(proxy=args.proxy, cookie=args.cookie, csrf_token=args.csrf_token, bearer=args.bearer, query_id=args.query_id)

    info = {"resolved_utc": utcnow(), "space_url": f"https://x.com/i/spaces/{space_id}" if space_id else None, "space_id": space_id}
    playlist = args.playlist
    media_key = None
    title = None

    if args.playlist is None:
        space = client.get_space(space_id)
        md = space.get("metadata") or {}
        media_key = md.get("media_key")
        title = md.get("title")
        creator = (((md.get("creator_results") or {}).get("result") or {}).get("core") or {})
        hosts = []
        for a in ((space.get("participants") or {}).get("admins") or []):
            hosts.append({"name": a.get("display_name"), "screen_name": a.get("twitter_screen_name"), "role": "admin"})
        info.update({
            "title": title,
            "state": md.get("state"),
            "media_key": media_key,
            "listeners": md.get("total_live_listeners"),
            "started_at_ms": md.get("started_at") or md.get("start"),
            "replay_available": md.get("is_space_available_for_replay"),
            "creator": creator.get("screen_name") or creator.get("name"),
            "hosts": hosts[:8],
        })
        if not media_key:
            print(json.dumps(info, ensure_ascii=False, indent=2))
            raise SystemExit("No media_key in AudioSpaceById response (Space may not be live / replay disabled).")
        stream = client.get_stream(media_key)
        playlist = extract_playback(stream)
        src = stream.get("source") or {}
        info.update({
            "playback_status": src.get("status"),
            "stream_type": src.get("streamType"),
            "chat_permission_type": stream.get("chatPermissionType"),
            "live_chat_read_only": stream.get("liveChatReadOnly"),
            "chat_token_present": bool(stream.get("chatToken")),
            "lifecycle_token_present": bool(stream.get("lifecycleToken")),
            "playlist_url": playlist,
        })
        if not playlist:
            print(json.dumps(info, ensure_ascii=False, indent=2))
            raise SystemExit("live_video_stream/status returned no playback URL.")
        with open(os.path.join(out, "space_info.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=2)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        if args.resolve_only:
            return
        if str(src.get("status", "")).upper() != "LIVE_PUBLIC" and md.get("state") != "Running":
            print("Space is not live; not starting a recorder.")
            return
    else:
        if args.resolve_only:
            print(playlist)
            return
        with open(os.path.join(out, "space_info.json"), "w", encoding="utf-8") as f:
            json.dump(info, f, ensure_ascii=False, indent=2)

    url_file = os.path.join(out, "playlist_url.txt")
    with open(url_file, "w", encoding="utf-8") as f:
        f.write(playlist + "\n")

    stop_event = threading.Event()
    if space_id and media_key and not args.playlist:
        # Keep the signed/rotating playlist URL fresh while recording.
        def refresher():
            current = playlist
            while not stop_event.wait(20.0):
                try:
                    j = client.get_stream(media_key)
                    u = extract_playback(j)
                    if u and u != current:
                        current = u
                        with open(url_file + ".tmp", "w", encoding="utf-8") as f:
                            f.write(u + "\n")
                        os.replace(url_file + ".tmp", url_file)
                        print(time.strftime("%H:%M:%S"), "playlist URL refreshed from live_video_stream/status", flush=True)
                except Exception as e:  # noqa
                    print(time.strftime("%H:%M:%S"), "refresh error", e, flush=True)

        threading.Thread(target=refresher, daemon=True).start()

    rec_args = argparse.Namespace(
        playlist=playlist,
        out=out,
        name=args.name or (safe_filename(f"{title}_{space_id}" if title else (space_id or "space"), 60)),
        note=(title or "") + (f" | {info.get('space_url')}" if info.get("space_url") else ""),
        broadcast=space_id or "",
        proxy=args.proxy,
        interval=args.interval,
        stale=args.stale,
        fail_limit=args.fail_limit,
        max_seconds=args.max_seconds,
        stop_file=args.stop_file,
        url_file=url_file,
        slice_minutes=args.slice_minutes,
        mux=args.mux,
        ffmpeg=args.ffmpeg,
    )
    rec = Recorder(rec_args)
    try:
        rec.run()
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
