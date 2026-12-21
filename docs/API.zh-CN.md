# X Spaces 接口笔记

[English](API.md) | 简体中文

> 观测时间：2026-12-19（X Web 客户端 / Chrome 159）。接口与 queryId 随 X 前端发版变化，以下为当时实测，仅供学习与排障参考。

## 1. 公开解析链（无需登录 Cookie）

`xspace_record.py` 的 `XSpaceClient` 按下面顺序调用；在当时的实测中，用**全新 guest 身份**即可解析任意正在直播的公开 Space。

### ① 激活 guest token

```http
POST https://api.x.com/1.1/guest/activate.json
Authorization: Bearer <Web 客户端公开 bearer>
User-Agent: Mozilla/5.0 ...
```

`200` → `{"guest_token":"<digits>"}`

- 公开 bearer 是 X Web 前端 JS 内置的客户端凭据（也见 yt-dlp 的 `TwitterSpacesIE` / `twitter.py`），不是用户账号令牌；它随前端版本可能变化，代码里提供 `--bearer` 覆盖。

### ② AudioSpaceById

```http
GET https://x.com/i/api/graphql/<queryId>/AudioSpaceById
    ?variables=<urlencoded JSON>
    &features=<urlencoded JSON>
Authorization: Bearer <公开 bearer>
x-guest-token: <guest_token>
x-twitter-active-user: yes
x-twitter-client-language: en
```

`queryId`（2026-12-19 实测有效）：`zm3JmUpYWDXIUsf_33-ZrA`（可用 `--query-id` 覆盖）。

`variables` 示例（紧凑 JSON）：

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

`features` 见 `xspace_record.py` 中 `AUDIO_SPACE_FEATURES`。

响应关键路径（`200`）：

```text
data.audioSpace.metadata.title                       # 标题
data.audioSpace.metadata.state                       # "Running" / "Ended" / "NotStarted" / ...
data.audioSpace.metadata.media_key                   # "28_<snowflake>" —— 下一步要用
data.audioSpace.metadata.started_at                  # 开播时间（毫秒）
data.audioSpace.metadata.total_live_listeners        # 实时听众数
data.audioSpace.metadata.is_space_available_for_replay
data.audioSpace.participants.{admins,speakers,listeners}
```

**响应里没有播放地址**，只有 `media_key`。

### ③ live_video_stream/status

```http
GET https://api.x.com/1.1/live_video_stream/status/<media_key>
```

实测这一步**连 Authorization / guest token 都不需要**（普通 curl + 浏览器 UA 即可 200）。响应（节选）：

```json
{
  "source": {
    "location": "https://prod-fastly-p.video.pscp.tv/Transcoding/v1/hls/<token>/non_transcode/<region>/<...>/audio-space/dynamic_playlist.m3u8?type=live",
    "noRedirectPlaybackUrl": "（同上）",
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

- `source.noRedirectPlaybackUrl`（或 `location`）就是 HLS 动态播放列表。URL 路径中的 64 字符 token 由服务端签发，不需要自己计算。
- 录制中可每 20 秒重新调用一次刷新地址（`xspace_recorder` / GUI 自动做）；若直播刚结束，该接口会开始返回 404。

### ④ dynamic_playlist.m3u8 → AAC 分片

```http
GET https://prod-fastly-p.video.pscp.tv/Transcoding/v1/hls/<token>/non_transcode/<region>/<...>/audio-space/dynamic_playlist.m3u8?type=live
```

`200 application/x-mpegURL`，`Cache-Control: max-age=1`。示例：

```m3u
#EXTM3U
#EXT-X-VERSION:6
#EXT-X-TARGETDURATION:4
#EXT-X-INDEPENDENT-SEGMENTS
#EXT-X-MEDIA-SEQUENCE:6221
#EXT-X-DISCONTINUITY-SEQUENCE:0
#EXT-X-START:TIME-OFFSET:-8.00
#EXT-X-PROGRAM-DATE-TIME:2026-12-18T19:21:28.341Z
#EXTINF:2.987,
chunk_1797621659000000000_6221_b.aac?type=live
...（约 4 个分片，滑动窗口约 12 秒）
```

- 分片 URI 是相对路径，解析到 `.../audio-space/` 目录下。
- 分片响应 `content-type: audio/aac`，约 43–45 KB / 3.0 秒；ffprobe：AAC-LC，48 kHz，双声道，约 102 kbps。
- 分片开头是 `ID3`（`com.apple.streaming.transportStreamTimestamp`，含 `HydraAudioLevel`/`HydraParticipants` 等元数据）后接 ADTS 帧；按序号首尾拼接即得可播放 `.aac`，再 `ffmpeg -c:a copy` 转封装为 `.m4a`。
- `#EXT-X-START:TIME-OFFSET:-8.00` 是低延迟 HLS 的直播边缘定位（约落后直播 8 秒）。
- 空间结束后列表停止推进/返回 404；若 `is_space_available_for_replay=false`，滑窗之外的内容无法补回。

## 2. 其他观察到的端点（未全部用于录制）

- **网页停靠栏 GraphQL（需登录态）**：`GET https://api.x.com/graphql/<id>/spaceDockSessionQuery?variables={"spaceId":"<id>",...}`。响应 `data.audio_space_by_rest_id` 含 metadata/participants/sharings，**依然没有播放地址**。抓包期间约每 15 秒请求一次，并夹带大量 429（`x-rate-limit-limit: 50`）；不适合轮询。
- **遥测心跳泄露 `media_asset_url`**：网页播放器每约 3 秒 `POST https://api.x.com/1.1/flow/timeline.json`，form body 形如 `debug=true&log=[{items:[{content_id:"28_...", media_asset_url:"https://...dynamic_playlist.m3u8?type=live", client_media_event:{...}}]}]`。即使不调 AudioSpaceById，在 DevTools 中查看该请求的载荷也能直接看到当前 m3u8 地址。
- **Periscope 公用心跳**：`GET https://proxsee.pscp.tv/api/v2/pingPublic?session=<JWT>`，约每 30 秒一次；响应 `broadcast` 含 `id/state/status/username/media_key/start/available_for_replay` 等状态信息（`session` 为 463 字符 JWT）。
- **聊天**：DevTools 中观察到类似 `GET https://api.x.com/live-chat?broadcastId=<id>&sessionId=<...>&cursor=<...>` 的持续请求；`live_video_stream/status` 返回的 `chatToken` / `lifecycleToken` / `chatPermissionType` 应与其相关。本项目的录制不依赖聊天。
- **live_pipeline**：`POST /1.1/live_pipeline/update_subscriptions` 订阅的是推文互动（`/tweet_engagement/<tweetId>`），与音频流无关。

## 3. 已知限制

- `AudioSpaceById` 的 `queryId` 会随 X 前端更新轮换；404 不代表操作下线，通常只是需要新 queryId。
- `live_video_stream/status` 当时无需鉴权，但 X 可能随时收紧；届时可带登录 Cookie + `ct0`（脚本支持 `--cookie` / `--csrf-token`，GUI 暂仅支持公开流程）。
- 只录制正在直播的公开 Space；已结束且官方回放关闭时无法补录。
- 部分地区可能被地理限制（播放地址会指向 geoblocked）。
