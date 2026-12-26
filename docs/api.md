# API 参考（v1）

基础地址：`http://127.0.0.1:8080/v1`（以配置 `server.public_base_url` 为准）。
鉴权：`Authorization: Bearer <master_key>`。

## POST /v1/images/generations

JSON 请求体，字段对齐 OpenAI：

| 字段 | 说明 |
|------|------|
| `prompt` | 必填 |
| `model` | 配置中的别名，缺省用该任务配置的第一个别名 |
| `n` | 1..`n_max`（见模型能力） |
| `size` | `auto` 或 `WIDTHxHEIGHT`；会吸附到模型允许的步长/范围 |
| `quality` | `auto/low/medium/high/...`（透传，v1 不改变采样参数） |
| `output_format` | 仅 `png`（当前模板输出 PNG） |
| `background` | `opaque` / `auto` |
| `response_format` | `b64_json`（默认）或 `url`（网关签名链接） |
| `seed` | 扩展字段，缺省随机 |
| `stream` | `true` 时返回 SSE |

响应：`{"created", "data":[{"b64_json"|"url"}], "size", "quality", "output_format", "background"}`。

## POST /v1/images/edits

`multipart/form-data`：`image`（1–16 张）、`prompt`、`model`，以及上述可选字段。
`mask` 不支持（400 `unsupported_parameter`）。`image` 的第一张是编辑目标，后续为参考图，
prompt 中用 `<image1>`、`<image2>`… 指代。

## POST /v1/images（统一入口）

同一个端点同时支持文生图与图生图，按请求是否携带图片自动路由：

* **JSON 请求体**（同 `/v1/images/generations` 字段）→ 文生图；
* **multipart/form-data** 携带 `image` 文件（同 `/v1/images/edits` 字段）→ 图像编辑。

路由由配置 `routing.unified_image_models` 决定：配置为通用模型的别名（示例配置中是
`qwen-image-2.1-turbo`）在带图时走编辑变体、不带图时走文生图变体；未配置为通用模型的别名行为不变。

响应与 OpenAI `ImagesResponse` 一致。

## POST /v1/models

返回配置中的别名及能力。通用模型只出现一次，并带有：

```json
{"capabilities": {"task": ["image.generate", "image.edit"], "unified": true,
 "endpoints": ["/v1/images", "/v1/images/generations", "/v1/images/edits"],
 "routing": "images present -> edit; no images -> generate", "accepts_images": true, ...}}
```

TTS 模型还会声明可用的扩展参数目录，agent 应先读这里再传参：

```json
{"id": "index-tts-2.5", "capabilities": {
  "task": "audio.generate",
  "accepts_voice": true, "voices": ["voices_examples/..."],
  "accepts_language": true, "languages": ["English", "Chinese", "Japanese", "Spanish", "Arabic"],
  "accepts_emotion": true,
  "emotion_keys": ["Happy", "Angry", "Sad", "Surprised", "Afraid", "Disgusted", "Calm", "Melancholic"],
  "accepts_emotion_alpha": true, "accepts_duration_factor": true,
  "accepts_reference_text": true,
  "output_formats": ["flac"]
}}
```

不同 TTS workflow 的 `voices` / `languages` / `emotion_keys` 可能不同，均由配置声明；不要假设
`index-tts-2.5` 是唯一别名，也不要写死上面的取值。

音频模型的能力里还包含 `accepts_audio_input` 与 `audio_input_required`：两者为 true 时，
`POST /v1/audio/generations` 接受 multipart 的 `audio` 文件作为参考音频（音乐 Cover 工作流）。

## 视频生成（OpenAI 原生异步协议）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/v1/videos` | multipart：`prompt`、`model`、`seconds`、`size`，可选 `input_reference`（图生视频）或多张 `reference_images`（参考生视频） |
| GET | `/v1/videos/{id}` | 轮询：`status`（queued/in_progress/completed/failed）、`progress`、`error` |
| GET | `/v1/videos/{id}/content` | 下载 mp4 |
| GET | `/v1/videos` | 任务列表 |
| DELETE | `/v1/videos/{id}` | 删除任务与产物 |

模型别名：`minimax-h3-t2v`、`minimax-h3-i2v`、`minimax-h3-r2v`。时长会吸附到 H3 的 17 帧网格（24fps），上限 15s，默认 2s。

也可使用**视频族名** `minimax-h3` 作为 `model`，网关按实际提供的输入字段路由：

| 提供的输入 | 路由到 |
|-----------|--------|
| 不带图 | `minimax-h3-t2v` |
| `input_reference` / `first_frame`（单图） | `minimax-h3-i2v` |
| `reference_images[]`（litegm 扩展，可重复） | `minimax-h3-r2v` |

同时提供 `input_reference` 与 `reference_images` 会返回 400；也可直接写具体别名强制路由。
响应中 `model` 为实际执行的变体，`requested_model` 为调用方传入值（例如族名）。

## 语音合成（OpenAI 兼容，同步）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/v1/audio/speech` | OpenAI 语音合成协议，直接返回音频字节 |

请求字段：

| 字段 | 必填 | 说明 |
|------|------|------|
| `model` | 否 | `audio.generate` 下的 TTS 别名；省略时选第一个支持 `voice`/`emotion` 的模型 |
| `input` | 是 | 要朗读的文本 |
| `voice` | 否 | 后端 `voice_name` 原值；省略时用模板默认音色 |
| `response_format` | 否 | `mp3`（默认）、`opus`、`aac`、`flac`、`wav`、`pcm`；由 ffmpeg 转码 |
| `speed` | 否 | 0.25–4.0，变速不变调 |
| `language` | 否 | litegm 扩展：`English` / `Chinese` / `Japanese` / `Spanish` / `Arabic` |
| `emotion` | 否 | litegm 扩展：情绪向量对象，键为 `Happy`/`Angry`/`Sad`/`Surprised`/`Afraid`/`Disgusted`/`Calm`/`Melancholic`，值 0–1.2 |
| `emotion_alpha` | 否 | litegm 扩展：情绪整体强度 0–1，省略时用模板值 |
| `duration_factor` | 否 | litegm 扩展：0.5–2.0，IndexTTS-2.5 的语速/时长缩放 |
| `seed` | 否 | litegm 扩展：随机种子，便于复现 |

```bash
curl -s http://127.0.0.1:8080/v1/audio/speech \
  -H "Authorization: Bearer $LITEGM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"index-tts-2.5","input":"你好，这是语音合成测试。",
       "voice":"voices_examples/higgs_audio/zh_man_sichuan.wav",
       "language":"Chinese","response_format":"mp3",
       "emotion":{"Happy":0.2,"Calm":0.8}}' \
  --output hello.mp3
```

`voice`/`language` 的可选值来自生效配置，可在 `GET /v1/models` 的
`capabilities.voices` / `capabilities.languages` 中读取。情绪、语种、音色等非法值会在
提交 ComfyUI 前被拒绝。默认音色/语种由 workflow 模板决定（也可在配置的 `static` 中覆盖，
例如 `"51.inputs.voice_name": "voices_examples/..."`），每个请求可用 `voice`/`language`
覆盖；情绪默认全 0（中性），用 `emotion` 按名称启用。同步调用超过
`server.sync_timeout_s` 时返回 `504` 与 `X-Litegm-Task-Id`，任务继续运行，可用
`GET /v1/audio/{id}` 轮询并用 `/content` 下载。

需要异步任务协议（例如长文本或统一轮询）时，仍可用下面的
`POST /v1/audio/generations`。

### TTS 扩展参数（extra config）

OpenAI 的 speech schema 只有 `model`/`input`/`voice`/`response_format`/`speed`；TTS workflow
的额外可调项由 litegm 以“请求级 extra”提供。**agent 应先读 `GET /v1/models` 的
`capabilities`，不要猜测字段或取值**：

| capability | 含义 |
|------------|------|
| `accepts_voice` + `voices` | 是否支持 `voice`，以及后端可用的 `voice_name` 列表 |
| `accepts_language` + `languages` | 是否支持 `language`，以及可选语种 |
| `accepts_emotion` + `emotion_keys` | 是否支持 `emotion`，以及每个工作流的情绪键 |
| `accepts_emotion_alpha` | 是否支持情绪整体强度 `emotion_alpha` |
| `accepts_duration_factor` | 是否支持时长/语速缩放 `duration_factor` |
| `accepts_reference_text` | 是否支持覆盖参考音频转写 `reference_text` |

对应的请求字段在 `/v1/audio/speech` 与 `/v1/audio/generations` 上一致：

| 字段 | 类型 / 范围 | 省略时 |
|------|-------------|--------|
| `voice` | 字符串，取 `capabilities.voices` | workflow 模板的默认音色 |
| `language` | 字符串，取 `capabilities.languages` | 模板默认语种 |
| `emotion` | 对象：`{情绪键: 0–1.2}`，键取 `capabilities.emotion_keys` | 模板值（当前模板默认全 0，中性） |
| `emotion_alpha` | 数字 0–1 | 模板值（当前 0.7） |
| `duration_factor` | 数字 0.5–2.0 | 模板值（当前 1.0） |
| `reference_text` | 字符串 | 模板中的参考音频转写 |
| `seed` | 整数，受模型 `seed_max` 限制 | 随机种子 |

`emotion` 可以只传部分键，未传的键保持模板值。未知字段、未知情绪键、越界取值都会在
提交 ComfyUI 前以 400 拒绝，不会消耗 GPU。

OpenAI SDK 用 `extra_body` 传递这些扩展字段（这是 SDK 的传参方式；直接发 HTTP JSON 时
放在顶层）：

```python
r = client.audio.speech.create(
    model="<tts alias from /v1/models>",
    voice="<voice from capabilities.voices>",
    input="你好，这是语音合成测试。",
    extra_body={
        "language": "Chinese",
        "emotion": {"Happy": 0.2, "Calm": 0.8},
        "emotion_alpha": 0.8,
        "duration_factor": 1.0,
    },
)
open("hello.mp3", "wb").write(r.content)
```

异步端点同样接受这些字段：

```bash
curl -s http://127.0.0.1:8080/v1/audio/generations \
  -H "Authorization: Bearer $LITEGM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"<tts alias>","input":"你好。","language":"Chinese",
       "emotion":{"Happy":0.2},"emotion_alpha":0.8}'
```

## 音频生成（自定义扩展，异步任务协议）

| 方法 | 路径 | 说明 |
|------|------|------|
| POST | `/v1/audio/generations` | `input`（音乐描述 caption，或 TTS 待朗读文本）、`lyrics`、`seconds`、`model`、`seed`；TTS 还可选 `voice`、`language`、`reference_text`、`emotion`、`emotion_alpha`、`duration_factor`；参考音频模型需 multipart 文件 `audio` |
| GET | `/v1/audio/{id}` | 轮询状态与进度 |
| GET | `/v1/audio/{id}/content` | 下载生成的音频（格式随模型：ACE 纯音为 MP3 V0，其余音乐/TTS 异步产物为 FLAC） |
| GET | `/v1/audio` | 任务列表 |
| DELETE | `/v1/audio/{id}` | 删除任务与产物 |

音乐模型别名（示例配置）：

| 别名 | 渲染链路 | 产物 | 输入要点 |
|------|----------|------|----------|
| `minimax-music3` | MiniMax Music3 | FLAC | `input` 为音乐描述，`lyrics` 为歌词；时长 5–300s，默认 30s |
| `ace-music-flash` | ACE Music Flash v1（纯 ACE） | MP3 V0 | 单个 Seed 同时驱动写谱/音频码与 KSampler；时长 1–600s，默认 60s；最快 |
| `ace-music-flash-yue2` | ACE Music Flash 写谱与音频码 → YuE2 渲染 | FLAC | 字段同上；人声/编曲更细腻，耗时更长 |
| `ace-music-flash-cover` | SheetSage2 提取参考旋律 → ACE 重新编曲 → YuE2 渲染 | FLAC | 必填 multipart `audio` 参考音频（≤100MB）；`input` 描述新的歌手与编曲，`lyrics` 写新歌词；时长 1–600s，默认 60s |
| `index-tts-2.5` | IndexTTS-2.5 | FLAC（异步） | 文本转语音，见下方 TTS 说明 |

三个 ACE 别名共用同一套字段语义：`input`（或 `caption`/`prompt`）写入 Caption，描述曲风、
人声、BPM、调性与编曲；`lyrics` 写入 Lyrics，支持 `[Verse]`/`[Chorus]` 等段落标签，
**留空表示纯音乐**；`seconds`（或 `duration`）是**最长时长上限**（1–600s，默认 60s，
实际长度可能更短，由工作流决定）；`seed` 为可选随机种子，省略时随机生成。
`ace-music-flash` 与 `ace-music-flash-yue2` 可直接用 JSON；也可以使用 multipart。

`ace-music-flash-cover` 必须用 `multipart/form-data` 上传一个 `audio` 文件（FLAC/WAV/MP3/
OGG/OPUS/M4A/AAC，不超过 100MB，字段名固定为 `audio`）。工作流只从参考音频提取旋律：
不会自动转写原歌词，也不能克隆原歌手音色——请在 `input` 里描述想要的新演唱方式/新编曲，
并在 `lyrics` 里提供新歌词（留空则按纯音乐处理）。缺少 `audio` 会在提交 ComfyUI 前返回 400；
非参考音频模型携带 `audio` 也会被 400 拒绝（`unsupported_parameter`）。上传的参考音频会随任务
保存在本地产物存储中并记录到审计，供管理台预览与重试。

```bash
# ACE Music Flash：快速生成（JSON；返回 audio 任务对象，随后轮询）
curl -s http://127.0.0.1:8080/v1/audio/generations \
  -H "Authorization: Bearer $LITEGM_MASTER_KEY" -H "Content-Type: application/json" \
  -d '{"model":"ace-music-flash","input":"warm indie-folk, 104 BPM, female lead, acoustic guitar and brushed drums","lyrics":"[Verse]\nMorning ferry hums against the pier","seconds":60,"seed":42}'

# ACE Music Flash + YuE2：只换 model 即可得到 FLAC 渲染版本
curl -s http://127.0.0.1:8080/v1/audio/generations \
  -H "Authorization: Bearer $LITEGM_MASTER_KEY" -H "Content-Type: application/json" \
  -d '{"model":"ace-music-flash-yue2","input":"intimate late-night jazz ballad, male baritone, piano and upright bass","lyrics":"[Verse]\nLast train rattles down the coast tonight","seconds":60}'

# ACE Music Flash Cover：multipart 上传参考音频（必填）
curl -s http://127.0.0.1:8080/v1/audio/generations \
  -H "Authorization: Bearer $LITEGM_MASTER_KEY" \
  -F "model=ace-music-flash-cover" \
  -F "input=intimate late-night jazz ballad, 84 BPM, deep warm male baritone, felt piano and muted trumpet" \
  -F "lyrics=[Verse] Leave one light on by the window" \
  -F "seconds=60" -F "seed=42" \
  -F "audio=@reference.flac"
```

这三个 ACE 工作流要求 gb10 上安装 `ace_music_v1_flash_int8_convrot.safetensors`；YuE2 与 Cover
还需要 `yue2_3b_int8_convrot.safetensors`，Cover 额外需要 `sheetsage2_bf16.safetensors` 及对应
自定义节点。缺少权重/节点时该别名在提交前校验失败，不影响其它模型。

TTS 的 `input` 是要朗读的文本；`voice` 传后端 `voice_name` 的原值（例如
`voices_examples/higgs_audio/zh_man_sichuan.wav`），`language` 取后端支持的语种（如 `Chinese`），
两者不传时沿用 workflow 模板中的默认音色与 `English`。`reference_text` 仅在需要
覆盖参考音频转写时传入；`emotion` 按名称覆盖模板中的情绪向量（默认全 0，即中性），
`emotion_alpha` 控制情绪整体强度。语种/音色/情绪不合法会在提交 ComfyUI 前的工作流校验
中失败，不会消耗 GPU。

```bash
curl -s http://127.0.0.1:8080/v1/audio/generations \
  -H "Authorization: Bearer $LITEGM_MASTER_KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"index-tts-2.5","input":"你好，这是语音合成测试。",
       "voice":"voices_examples/higgs_audio/zh_man_sichuan.wav","language":"Chinese"}'
```

## GET /v1/health

无需鉴权。返回网关版本、任务计数、各后端 `/system_stats` 与队列深度。

## 运维端点（v3）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health/live` | 存活探针：进程在即 200，不检查后端 |
| GET | `/health/ready` | 就绪探针：后端可用且配置已加载才 200 |
| GET | `/metrics` | Prometheus 文本格式（自实现，无额外依赖）：请求计数/耗时、任务计数/耗时、队列、磁盘用量 |

`/metrics` 与 `/health/*` 均无需鉴权，便于容器编排与监控直接抓取。

## 管理台 API（`/admin/api/*`，v3）

会话 cookie（`POST /admin/api/login`，Basic 认证）鉴权。`auth.enabled: false`
（或 `LITEGM_AUTH_DISABLED=1`）时跳过鉴权，供本地开发/截图使用。

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/admin/api/tasks` | 列表，支持 `status`/`task_type`/`model_alias`/`backend_id`/`since`/`until`/`search` |
| GET | `/admin/api/tasks/export` | 导出 `format=json\|csv`，支持同样的过滤与 `search` |
| GET | `/admin/api/tasks/{id}` | 详情（请求、workflow 快照、输入图、产物、事件） |
| POST | `/admin/api/tasks/{id}/cancel` | 取消 |
| POST | `/admin/api/tasks/{id}/retry` | 同参数重跑（重新上传原输入图） |
| DELETE | `/admin/api/tasks/{id}` | 硬删产物与输入文件，软删记录（保留审计） |
| GET | `/admin/api/storage` | 磁盘用量与保留策略 |
| POST | `/admin/api/storage/sweep` | 立即执行清理（TTL + 磁盘上限 LRU） |
| GET | `/admin/api/config` | 当前生效配置（脱敏） |
| POST | `/admin/api/config/reload` | 热载 `tasks`/`routing`/`backends`；`server`/`auth`/`storage` 变更需重启（响应列出） |
| GET | `/admin/api/health` | 运行状态、后端健康、队列 |
| GET | `/admin/api/events` | SSE 任务事件流 |
| GET | `/admin/api/artifacts/{id}/thumb?size=64..1024` | 产物缩略图（JPEG，磁盘缓存，ETag） |
| GET | `/admin/api/tasks/{id}/inputs/{idx}/thumb?size=…` | 上传输入图的缩略图 |

任务列表项自 v4 起额外返回 `preview` 与 `input_preview`（首个产物/输入图的缩略图描述，
可为 `null`），详情额外返回 `duration_s`、`artifact_previews`、`input_previews`；
原有字段不变。响应体 ≥1 KB 时按 `Accept-Encoding` 压缩，`/admin/assets/*` 的哈希文件名
返回 `immutable` 缓存头，`index.html` 为 `no-cache`。

## 发现与文档端点（v4.6）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/llms.txt` | 面向 AI agent 的接入说明（Markdown，llmstxt.org 布局），**由当前生效配置动态生成** |
| GET | `/swagger-ui`（别名 `/docs`） | Swagger UI 交互式文档页，可 Authorize 填入 master key 直接试调用 |
| GET | `/openapi.json` | OpenAPI 3 文档：servers、bearer securityScheme、关键端点说明与请求示例 |

这三个端点**无需 Bearer**：它们只描述 API，不执行调用；响应中也不会出现 master key
（`llms.txt` 里只有 `<master_key>` 占位符）。`llms.txt` 与 `openapi.json` 按请求实时生成，
因此热载配置或重启后内容立即反映当前别名与约束。

`/llms.txt` 的章节结构：

| 章节 | 内容 |
|------|------|
| Start here | Swagger UI、OpenAPI、`/v1/models`、`/v1/health`、本文件的绝对链接 |
| Authentication | Bearer master key；鉴权关闭时的行为 |
| Quick start | curl 文生图/图生图、OpenAI SDK（Python/JS）示例 |
| Models | 当前部署每个别名的 task、尺寸/时长约束、可接受图片数、回退链；视频族路由表 |
| Image / Video / Audio API | 端点清单与关键语义（同步超时、签名链接、异步轮询） |
| Async tasks and polling | `GET /v1/tasks/{id}`、`GET /v1/files/{id}`、推荐轮询节奏与保留期 |
| Errors | HTTP 状态与错误码对照（与下方错误码表一致） |
| Operational endpoints | `/health/live`、`/health/ready`、`/metrics`、管理台 |

### 给 agent 的最小接入流程

1. `GET /llms.txt` —— 读取本部署的别名、约束与调用示例（无需鉴权）。
2. `GET /v1/models`（带 Bearer）—— 拿到实际可用的 `id` 与 `capabilities`；**不要猜测模型名**。
3. 按任务类型选端点：图像走 `/v1/images*`（同步），语音合成 `/v1/audio/speech`
   （同步），视频 `/v1/videos`、音乐/TTS 任务 `/v1/audio/generations`（异步）。
4. 图像调用若返回 504，用响应头 `X-Litegm-Task-Id` 轮询 `GET /v1/tasks/{id}`；
   异步任务按 2–5 秒退避轮询，完成后下载 `/content`。
5. 需要机器可读 schema 时用 `/openapi.json`（可直接生成工具定义或客户端）。

## GET /v1/tasks/{id}

非标扩展：同步超时后取回任务状态与产物链接。

## GET /v1/files/{artifact_id}?expires=…&sig=…

签名下载链接（`response_format=url` 返回），无需 Bearer。

## 错误格式

```json
{"error": {"type": "...", "code": "...", "message": "...", "param": "..."}}
```

| 场景 | HTTP | code |
|------|------|------|
| 鉴权失败 | 401 | `invalid_api_key` |
| 未知模型 | 404 | `model_not_found` |
| 参数非法 / 不支持 | 400 | `invalid_value` / `unsupported_parameter` |
| ComfyUI 队列满 | 429 | `rate_limit_exceeded` |
| 节点/执行错误 | 422 | `comfy_execution_error` / `node_errors` |
| 后端不可达 | 503 | `backend_unavailable` |
| 同步等待超时 | 504（+`X-Litegm-Task-Id`） | `sync_timeout` |
