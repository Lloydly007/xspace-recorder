# X Spaces API Notes

[English](API.md) | [简体中文](API.zh-CN.md)

> Observed on 2026-12-19 with the X web client (Chrome 159). Endpoints and query IDs change with X frontend releases; this is a record of behavior at that time for learning and troubleshooting.

## 1. Public resolution chain (no login cookies)

`XSpaceClient` in `xspace_record.py` performs the following calls. In testing, a **fresh guest identity** could resolve any live public Space.

### ① Activate a guest token

```http
POST https://api.x.com/1.1/guest/activate.json
Authorization: Bearer <public web-client bearer>
User-Agent: Mozilla/5.0 ...
```

`200` → `{"guest_token":"<digits>"}`

- The bearer is a client credential embedded in X's web JS bundle (also used by yt-dlp's `TwitterSpacesIE`). It is not a user account token and may change between frontend builds; override it with `--bearer`.

### ② AudioSpaceById

```http
GET https://x.com/i/api/graphql/<queryId>/AudioSpaceById
    ?variables=<urlencoded JSON>
    &features=<urlencoded JSON>
Authorization: Bearer <public bearer>
x-guest-token: <guest_token>
x-twitter-active-user: yes
x-twitter-client-language: en
```

`queryId` (valid in testing on 2026-12-19): `zm3JmUpYWDXIUsf_33-ZrA` (override with `--query-id`).

Example `variables` (compact JSON):

```json
{
  "id": "<spaceId>",
  "isMetatagsQuery": true,
  "withDownvotePerspective": false,
  "withReactionsMetadata": false,
  "withReactionsPerspective": false,
  "withReplays": true,
  "withSuperFollowsUserFields": true,
  "withSuperFollowsTweetFields": true
}
```

`features` are in `AUDIO_SPACE_FEATURES` in `xspace_record.py`.

Key response paths (`200`):

```text
data.audioSpace.metadata.title                       # title
data.audioSpace.metadata.state                       # "Running" / "Ended" / "NotStarted" / ...
data.audioSpace.metadata.media_key                   # "28_<snowflake>" — needed for the next step
data.audioSpace.metadata.started_at                  # start time (ms)
data.audioSpace.metadata.total_live_listeners        # live listener count
data.audioSpace.metadata.is_space_available_for_replay
data.audioSpace.participants.{admins,speakers,listeners}
```

**The response does not contain a playback URL** — only `media_key`.

### ③ live_video_stream/status

```http
GET https://api.x.com/1.1/live_video_stream/status/<media_key>
```

In testing this step needed **no Authorization header or guest token** (plain curl with a browser User-Agent returned 200). Response (excerpt):

```json
{
  "source": {
    "location": "https://prod-fastly-p.video.pscp.tv/Transcoding/v1/hls/<token>/non_transcode/<region>/<...>/audio-space/dynamic_playlist.m3u8?type=live",
    "noRedirectPlaybackUrl": "（same as above）",
    "status": "LIVE_PUBLIC",
    "streamType": "HLS"
  },
  "sessionId": "...",
  "chatToken": "...",
  "lifecycleToken": "...",
  "chatPermissionType": "StreamTypeLowLatency",
  "liveChatReadOnly": false
}
```

- `source.noRedirectPlaybackUrl` (or `location`) is the HLS dynamic playlist. The 64-character token in the path is issued by the server; you do not compute it yourself.
- While recording, the URL can be refreshed every 20 seconds by calling this endpoint again (the CLI and GUI do this automatically). Once a Space ends, the endpoint starts returning 404.

### ④ dynamic_playlist.m3u8 → AAC segments

```http
GET https://prod-fastly-p.video.pscp.tv/Transcoding/v1/hls/<token>/non_transcode/<region>/<...>/audio-space/dynamic_playlist.m3u8?type=live
```

`200 application/x-mpegURL`, `Cache-Control: max-age=1`. Example:

```m3u
#EXTM3U
#EXT-X-VERSION:6
#EXT-X-TARGETDURATION:4
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA-SEQUENCE:6221
#EXT-X-DISCONTINUITY-SEQUENCE:0
#EXT-X-START:TIME-OFFSET:-8.00
#EXT-X-PROGRAM-DATE-TIME:...Z
#EXTINF:2.987,
chunk_1797621659000000000_6221_b.aac?type=live
...（about 4 segments, ~12 s sliding window）
```

- Segment URIs are relative to `.../audio-space/`.
- Each segment is `content-type: audio/aac`, ~43–45 KB per ~3.0 s; ffprobe: AAC-LC, 48 kHz, stereo, ~102 kbps.
- Segments begin with an `ID3` tag (`com.apple.streaming.transportStreamTimestamp`, plus metadata such as `HydraAudioLevel`/`HydraParticipants`) followed by ADTS frames. Concatenating segments in order yields a playable `.aac`; `ffmpeg -c:a copy` losslessly remuxes it to `.m4a`.
- `#EXT-X-START:TIME-OFFSET:-8.00` targets the low-latency live edge (~8 s behind live).
- When a Space ends the playlist stops advancing or returns 404. If `is_space_available_for_replay=false`, content outside the sliding window cannot be recovered.

## 2. Other observed endpoints (not all used for recording)

- **Web dock GraphQL (requires login session)**: `GET https://api.x.com/graphql/<id>/spaceDockSessionQuery?variables={"spaceId":"<id>",...}`. Response `data.audio_space_by_rest_id` contains metadata/participants/sharings and still **no playback URL**. During a ~7.7-minute capture it was called heavily and hit many 429s (`x-rate-limit-limit: 50`); not suitable for polling.
- **Telemetry leaks `media_asset_url`**: the web player sends `POST https://api.x.com/1.1/flow/timeline.json` roughly every 3 seconds with a form body like `debug=true&log=[{items:[{content_id:"28_...", media_asset_url:"https://...dynamic_playlist.m3u8?type=live", client_media_event:{...}}]}]`. Even without calling AudioSpaceById, inspecting that request payload in DevTools reveals the current m3u8 URL.
- **Periscope public heartbeat**: `GET https://proxsee.pscp.tv/api/v2/pingPublic?session=<JWT>` about every 30 seconds; response `broadcast` includes `id/state/status/username/media_key/start/available_for_replay` etc. (`session` is a 463-character JWT).
- **Chat**: DevTools showed long-lived requests to `https://api.x.com/live-chat?broadcastId=<id>&sessionId=<...>&cursor=<...>`; `chatToken` / `lifecycleToken` / `chatPermissionType` from `live_video_stream/status` are likely related. Recording does not depend on chat.
- **live_pipeline**: `POST /1.1/live_pipeline/update_subscriptions` subscribes to tweet engagement (`/tweet_engagement/<tweetId>`), unrelated to audio.

## 3. Known limitations

- The `AudioSpaceById` `queryId` rotates when X updates its frontend; a 404 usually means you need the new ID.
- `live_video_stream/status` was unauthenticated at test time, but X may tighten it. Logged-in cookies + `ct0` are supported by the CLI (`--cookie` / `--csrf-token`); the GUI currently targets the public flow.
- Only live public Spaces can be recorded; ended Spaces without official replay cannot be recovered.
- Some regions may be geo-restricted (the playback URL points to a geoblocked endpoint).
