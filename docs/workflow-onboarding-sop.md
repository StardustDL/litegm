# 接入新 ComfyUI workflow 的 SOP（图片 / 视频 / 音乐）

本文把 litegm 接入新 workflow 的经验固化成可执行流程。适用于新增或替换文生图、图片编辑、
视频（t2v / i2v / r2v）、音乐生成、语音合成以及带参考音频的 Cover 等 ComfyUI workflow。

核心原则：

1. **配置优先**：模型别名、权重、节点 id、注入点、约束、路由都写在配置里，Python 中不出现
   某一台服务器或某一个 workflow 的硬编码。
2. **先验证再消耗 GPU**：请求合法性在 `requests.py` / `audio.py` / `video.py` 检查，编译后的
   workflow 在提交前对照后端 `/object_info` 校验。
3. **区分“已有能力”与“新能力”**：多数场景只加模板和 YAML；只有出现新的输入形态、协议或输出
   语义时，才在平台里增加一个**通用、配置驱动**的能力，并补齐 API、引擎、管理台、文档和测试。
4. **真实后端实测后再提交**：`litegm check` 只证明 schema 可提交，不证明会出有效结果；至少用
   临时网关跑通一次真实生成并检查产物内容。

---

## 0. 一页检查表

- [ ] 确认后端已有对应权重、自定义节点，并能从 ComfyUI 前端跑通原 workflow
- [ ] 从前端导出的是 **API 格式** workflow，放到正确目录、命名清晰
- [ ] 画出节点表：输入原始节点 → 消费节点 → 采样/解码 → 保存节点
- [ ] 确认每个请求字段注入的是**原始节点**，链接关系没有被破坏
- [ ] 确认所有随机阶段都受请求 `seed` 控制（或明确记录哪些是固定值）
- [ ] 确认产物真实格式/MIME、时长语义（上限还是精确值）、尺寸约束
- [ ] 在示例配置与本机 `.config/litegm.yaml` 增加 alias（本地配置不入库）
- [ ] 配置不足时，只增加通用能力，并同步 API / 能力发现 / 管理台 / 重试 / 文档 / 测试
- [ ] 写离线单元测试 + `litegm check`（本地配置和示例配置都校验）
- [ ] 用隔离存储、备用端口的临时网关做真实生成，检查产物与任务审计
- [ ] 前端改动执行 `tsc --noEmit` + `vite build`；文本文件执行 `fix_utf8.py`
- [ ] 更新 `docs/api.md`、`docs/usage.md`、发现文档、README（若进入示例）、changelog 与索引
- [ ] 检查 diff 不含 `.config/`、`.env`、`data/`、`.test-work/`，再 commit / push

---

## 1. 先判定属于哪类接入

| 媒体 | 典型任务 | 配置位置 | 协议入口 | 运行时输入 | 主要产物 |
|---|---|---|---|---|---|
| 图片生成 | 文生图 / 图生图 / 编辑 | `tasks.image.generate`、`tasks.image.edit` | `/v1/images/generations`、`/v1/images/edits`、统一 `/v1/images` | `image_slots`（多图、可选参考图） | PNG/JPEG/WebP 图像 |
| 视频 | 文生 / 图生 / 参考生视频 | `tasks.video.generate`（可加 `routing.video_families`） | `/v1/videos`（multipart，异步） | `input_reference`/`first_frame`、`reference_images[]` | MP4/WebM |
| 音乐 / 音频 | 音乐生成、Cover、TTS | `tasks.audio.generate` | `/v1/audio/generations`（JSON 或 multipart，异步）；TTS 另有 `/v1/audio/speech` | TTS 参数扩展；参考音频用 `audio_input` + multipart `audio` | 模板实际写出的格式（可能 MP3 或 FLAC） |

判断顺序：

1. **同一媒体、同一输入输出语义，只是换模型或换接线** → 只改配置 + 模板（最常见）。
2. **同一媒体，但需要新的请求字段/约束/目录** → 扩展现有通用机制（例如 `voices`、
   `languages`、`inject_object`、`audio_input`），不要写 workflow 特判。
3. **新的任务类型或新协议** → 按 [开发者指南 §7.2](development.md) 新增任务类型，同时更新
   `docs/api.md`、`docs_discovery.py`、测试与管理台。

> 示例：ACE Music Flash 的纯 ACE 与 YuE2 两个文本生成 workflow 只需新增 alias；Cover 需要
> 每个请求上传参考音频，因此新增了通用的 `ModelVariant.audio_input`，而不是在引擎里判断
> “如果节点 45 是 LoadAudio”。

---

## 2. 准备与信息收集

1. **确认真实环境和示例环境的差异**
   - `.config/litegm.yaml` 是本机/生产真实配置，已被 git 忽略；`config/litegm.yaml` 是提交的
     示例配置。真实后端地址、本机后端 id（例如 `gb10`）不要泄漏进示例，示例使用
     `gpu-1` / `http://127.0.0.1:8188` 这类通用值。
   - 改配置时两边都要考虑：真实配置用于本地验证；准备进入仓库的能力同步到示例配置。
   - `.config/workflows/` 只给本地私有模板；要提交的模板放 `config/workflows/`，配置里写
     `config/workflows/...`（`.config/` 找不到时会回退到仓库自带模板）。
2. **确认后端条件**
   - `GET /system_stats` 看服务版本/GPU；`GET /object_info` 或
     `GET /object_info/<NodeClass>` 确认新节点存在、权重枚举包含所需文件、输入范围/默认值。
   - 缺权重或自定义节点时，`litegm check` 会报 `unknown class_type` 或选项不允许；这时先修
     后端环境，不要在网关里绕过校验。
3. **记录来源和语义**
   - 记录模型来源、模板来源和 ComfyUI 前端版本（例如 ACE 来自
     `Comfy-Org/ACE-Music-V1-Flash`，前端 v1.62.3）。
   - 前端里的 MarkdownNote 说明通常会被 API 导出丢掉；在动手前读清楚：哪些参数只是上限、
     哪些字段互斥、端到端是否只做旋律提取、是否支持参考图/音色克隆。把这些写进 changelog。

---

## 3. 从 ComfyUI 前端导出 API workflow

1. 在 ComfyUI 前端打开目标 workflow，确认使用的节点/权重已安装、简单试跑成功。
2. 使用“导出 → API 格式（Export API）”得到 **API JSON**；不要直接把浏览器保存的 UI JSON
   （含 `nodes` / `links` / `version`）放到 `config/workflows/`。
3. 快速检查格式：顶层应是 `{ "<node id>": { "class_type": "...", "inputs": {...}, "_meta": ... } }`。
4. 命名建议：
   - 图片：`image_<model>_t2i_api.json`、`image_<model>_edit_api.json`（或沿用已有风格）。
   - 视频：`video_<model>_<variant>_api.json`、`<model>_<variant>_api.json`。
   - 音频：`<model>_t2m_api.json`、`audio_<model>[_variant].json`。
   名字保持稳定；改名要同步配置、测试与文档。
5. 模板可以直接来自前端导出，但**允许为了网关可用性做最小、可解释、经过实测的调整**，并在
   changelog 记录：
   - 去掉明显未执行的演示分支/节点（参考 v4.8 IndexTTS 只保留执行子图）；
   - 把影响复现性的常量接到导出的输入节点（见 §4 的 Seed 示例）；
   - 运行期占位符（如 `LoadAudio` 的示例文件名）可以保留，但网关必须在上传后覆盖它；
   - 不要改配置里 `inject` 依赖的节点 id；不要留下会让 `litegm check` 误判的死必填项。

---

## 4. 读图：建立节点清单和注入映射

对导出 JSON 逐节点阅读，建议在草稿里画出下面的表。**看 `inputs` 里是字面值还是链接**。

| 角色 | 常见节点 | 要记录的信息 |
|---|---|---|
| 模型/编码器加载 | `CheckpointLoaderSimple`、`UNETLoader`、`CLIPLoader`、`VAELoader`、`AudioEncoderLoader` | 权重名、输出槽位（MODEL/CLIP/VAE/AUDIO_ENCODER） |
| 用户输入原始节点 | `PrimitiveStringMultiline`、`PrimitiveFloat`、`PrimitiveInt`、`SeedNode`、`LoadImage`、`LoadAudio` | 节点 id、`inputs.value/seed/audio` 等路径、下游链接 |
| 文本/条件编码 | `CLIPTextEncode`、模型专用 TextEncode、`ConditioningZeroOut` | 哪个字段真正接收 prompt/lyrics/caption；负面条件如何产生 |
| 采样参数节点 | `KSampler`、`BasicScheduler`、`SamplerCustomAdvanced`、专用采样节点 | steps、cfg、sampler、scheduler、denoise、sigmas 哪些固定、哪些可注入 |
| 潜空间/时长节点 | `Empty*Latent*`、模型专用 latent | seconds/width/height 来自字面值、原始输入节点还是编码器输出 |
| 输出节点 | `SaveImage`、`SaveImageAdvanced`、`PreviewImage`、`SaveAudioAdvanced`、`SaveAudio`、保存视频节点 | ComfyUI `outputs` 的实际 key（images/audio/gifs/videos）、扩展名、格式/质量选项 |

### 4.1 注入原始节点，不要注入被链接覆盖的消费节点

如果导出里 `"7": {"inputs": {"caption": ["2", 0], "lyrics": ["3", 0]}}`，说明节点 7 的 caption
来自节点 2 的输出。此时应把 `prompt` 注入节点 2 的 `inputs.value`，而不是把字面值写到节点 7
（那会破坏链接）。一个原始节点常被多个下游共享，注入一次即可同时生效。

ACE 纯音乐例子：

| 请求值 | 注入点 | 实际作用 |
|---|---|---|
| `prompt` | 节点 `2` `inputs.value` | Caption 原始文本；节点 6、7（以及 YuE2 的 29）都从它取文本 |
| `lyrics` | 节点 `3` `inputs.value` | 歌词；留空在模型语义上是纯音乐 |
| `seconds` | 节点 `4` `inputs.value` | Maximum duration 上限；节点 7 算出的真实 `seconds` 再驱动 latent 或 YuE2 编码 |
| `seed` | 节点 `5` `inputs.seed` | `SeedNode`；接入时确认所有采样/生成阶段都受它控制 |
| `prefix` | 保存节点 `13` 或 `28` 的 `inputs.filename_prefix` | 网关统一写成 `litegm/<task-id>`，避免产物撞名 |

### 4.2 Seed 是常见坑：每个随机阶段都要检查

- 纯 ACE 模板里 `KSampler` 的 seed 已链接到 `SeedNode`（`["5", 0]`），一次注入即可。
- ACE + YuE2 与 Cover 的导出里，ACE 规划/编码用 `SeedNode`，但 YuE2 的 KSampler 节点 21
  还是字面量 `42`。如果只注入节点 5，相同请求换 seed 只改变前半段，最终波形采样不可复现。
- 处理方式：把模板里的 KSampler seed 改为链接 `["5", 0]`（本次做法，并在两步真实生成中验证），
  或者为配置增加通用“多目标注入”能力。无论哪种方式，都要在单元测试里断言最终采样节点拿到
  同一个请求 seed，并在 changelog 说明是否调整了模板。

### 4.3 输出格式 / 时长 / 约束以节点与模板为准

- 看保存节点的实际设置：`SaveAudioAdvanced` 的 `format` / `format.quality` 是动态组合键；纯 ACE
  写 `mp3` V0，YuE2/Cover 写 `flac`。`constraints.output_formats` 必须如实填写，`/v1/models`
  与文档不要一律写 FLAC。网关按 ComfyUI 返回的真实文件保存产物与 MIME。
- `duration_max` 等约束要来自节点 schema 与模型说明。ACE 的 duration 是**上限**（≤600s），
  实际长度可能更短；请求里的 `seconds` 回显的是请求上限，真实时长看产物探测结果。
- 图片尺寸步长/边界、视频帧网格与时长步进（如 H3 的 `17/24`）分别填到
  `size_step/min_edge/max_edge/max_pixels`、`duration_min/max/default/step`，不要照抄另一个模型。
- 固定不开放的节点参数留在模板或写进 `static`；每个请求可调的才声明 `inject`。不要让 API
  文档承诺未真正接入的高级旋钮。

---

## 5. 映射到 litegm 的配置

### 5.1 通用配置字段速查

```yaml
tasks.<task_type>:
  models:
    - alias: <对外模型名>            # 唯一；/v1/models 与请求 model 使用
      backend: <backends[].id>
      template: config/workflows/<file>.json
      inject:                        # 规范化值 / 请求 extra -> 节点 inputs 路径
        prompt:  { node: "2", path: inputs.value }
      inject_object:                 # 对象型 extra -> 逐键写入节点（如 TTS emotion 向量）
        emotion:
          node: "125"
          path: inputs
          keys: [Happy, Happy2]       # 白名单；未知键拒绝
      static:                        # 先于 inject 应用，键为 "<node>.<path>"
        "10.inputs.cfg": 1.0
      defaults: {}                   # 保留字段；当前引擎不据此注入，勿用它代替模板默认值
      image_slots: {}                # 图片编辑/视频运行时图片输入，见 5.3
      audio_input: {}                # 运行时参考音频输入，见 5.5
      voices: []                     # 可选目录，经 /v1/models 暴露
      languages: []
      fallbacks: [<其他 alias>]       # 失败时按顺序回退
      constraints:
        size_policy: auto_or_explicit # auto / explicit / auto_or_explicit
        size_step: 32
        min_edge: 256
        max_edge: 4096
        default_size: 1024x1024
        n_max: 4
        output_formats: [png, webp, jpeg]
        backgrounds: [opaque, auto]
        duration_min: 1.0             # 视频/音频使用；补齐 max/default/step
        duration_max: 600.0
        duration_default: 60.0
        duration_step: 1.0
        seed_max: 4294967295          # 节点只收 32 位种子时才收紧
        quality_map:                  # quality -> 注入参数（例如 steps）
          high: {steps: 40}
```

`engine.py` 提供的基础值（只写到配置声明的注入点）：`prompt`、`passthrough`、`width`、`height`、
`prefix`、`negative_prompt`、`negative`、`output_format`、`seed`、`n`，以及按模型规范化的
`seconds` / `duration` 和 `quality_map` 参数（如 `steps`、`cfg`）。音频的音乐 `lyrics`、TTS 的
`voice`/`language`/`reference_text`/`emotion_alpha`/`duration_factor` 等由请求 `extra` 进入，
经 `extra_inject_values()` 只转发配置声明过的键。新增请求字段必须在 API 层显式校验并放进
`extra`，不能指望任意透传。

### 5.2 图片生成与编辑

- **生成**（`tasks.image.generate`）：典型注入 `prompt`、`width`、`height`、`seed`、`steps`、
  `prefix`、可选 `negative`；固定 cfg/步数/开关放 `static`。约束按实际输出模式填。
- **编辑**（`tasks.image.edit`）：除 prompt/seed/prefix 外，重点是运行时图片接线：

```yaml
image_slots:
  target:    { node: "470" }                 # 上传的第一张图写入 LoadImage.image
  reference: { start_node: "475", extra_node_base: 510, optional: true }
  batch:     { node: "485" }                 # 可选：需要批量图像输入的节点
encoder_node: "474"                          # 其 inputs.images.image_N 接所有上传图
image_targets:                               # 可选：把第 N 张图接到任意节点 inputs 路径
  "ref_images.ref_image_0": "137"
mask_policy: unsupported
```

  - `optional: true` 的参考节点在单图请求时不接线并从模板移除；多图时第一张进 `target`，其余进
    `reference` 链，后续节点 id 由 `extra_node_base` 递增。模板里若自带硬编码参考图节点，通常要
    设为 optional，否则单图校验会被占位文件名卡住。
  - `mask_policy` 必须如实声明；不支持就在请求层拒绝。
- **统一图像入口**：同一 alias 要同时支持生成与编辑时，在 `routing.unified_image_models` 声明
  `alias/generate_task/edit_task`，并在两个任务下都定义该 alias；`POST /v1/images` 按是否带图
  路由。生成分支不得有 `image_slots`，编辑分支必须有。普通别名行为不变。

### 5.3 视频

- 入口固定为 `POST /v1/videos`（multipart，异步）。`tasks.video.generate.models` 下每个具体
  alias 对应一条工作流；常见注入 `prompt`、`seconds`、`seed`、`steps`、`prefix`，以及静态的
  分辨率、输出格式、权重名等。
- 需要按输入自动选变体时用 `routing.video_families`：

```yaml
routing:
  video_families:
    - family: minimax-h3
      task: video.generate
      text_to_video: minimax-h3-t2v       # 不带图
      image_to_video: minimax-h3-i2v      # input_reference / first_frame
      reference_to_video: minimax-h3-r2v  # reference_images[]
```

- 参考生视频等接多图的 workflow 用 `image_slots.target/reference` + `image_targets` 指定每个
  COMBO 位置对应哪个上传文件；具体字段与 `<Picture N>` 等提示词约定写进 `docs/api.md`。
- 时长往往需要吸附到帧网格；在约束里写 `duration_step: 17/24` 这类分数，由
  `resolve_duration` 处理，不要手写四舍五入。
- 视频接口复用图片运行时输入存储；缩略图/首帧依赖 ffmpeg 时，确认部署环境有 ffmpeg。

### 5.4 音乐与 TTS（同一 `audio.generate` 任务）

- 入口：`POST /v1/audio/generations` 创建异步任务，`GET /v1/audio/{id}` 轮询，
  `GET /v1/audio/{id}/content` 下载。TTS 额外支持同步 `POST /v1/audio/speech`（ffmpeg 转码）。
- 音乐文本生成：注入 Caption 原始节点、Lyrics 原始节点、时长上限原始节点、SeedNode、保存节点
  prefix；约束填 `n_max: 1`、真实 `output_formats`、时长范围/默认/步进。`lyrics` 留空的语义
  （纯音乐/无歌词）由模型决定，写进文档。
- TTS：`prompt` 注入待朗读文本节点；`voice`/`language`/`reference_text`/`emotion_alpha`/
  `duration_factor` 用 `inject`；`emotion` 用 `inject_object` + `keys` 白名单；`voices`、
  `languages` 声明目录，`seed_max` 按节点位宽收紧。同步 speech 只用于 TTS 模型。
- 音色/语种目录由配置维护，不会自动发现新后端文件；模型新增目录项要同步配置与文档。
- 模板若输出 MP3，产物就是 MP3；不要为了统一把文档写成 FLAC，也不要在网关硬编码转码非 TTS
  音乐结果。`GET /content` 的 Content-Type/扩展名以实际产物为准。

### 5.5 需要参考音频等新运行时输入时：以 `audio_input` 为例

仅靠 `inject` 不能把用户上传的二进制文件变成 ComfyUI 输入名。ACE Cover 的接入把这类需求做成
了通用能力，后续遇到新的运行时素材可照此模式扩展：

```yaml
- alias: ace-music-flash-cover
  template: config/workflows/audio_ace_music_flash_cover.json
  inject: { prompt: { node: "2", path: inputs.value }, lyrics: { node: "3", path: inputs.value } }
  audio_input:
    node: "45"                # LoadAudio 节点
    path: inputs.audio        # 默认值
    required: true            # 缺少上传在提交前报 400
  constraints:
    n_max: 1
    output_formats: [flac]
```

对应平台改动链路（供新增其他输入类型时检查完整性）：

1. `config.py`：新配置模型 + `ModelVariant.audio_input`（`AudioInputSlot` 含 `node/path/required`）。
2. `requests.py`：`GenerationRequest` 增加运行时字段与审计摘要；`validate_request` 在 GPU 前做
   “必需但缺失 / 模型不支持却携带”的双向拒绝，并带准确 `param`。
3. `api.py` / `audio.py` / `video.py`：协议层解析 multipart 文件（数量、非空、大小上限），
   放进请求对象；`/v1/models` capabilities 暴露 `accepts_audio_input`、
   `audio_input_required`。
4. `workflow.py`：`wire_audio()` 写节点路径；`audio_input_node_ids()` 返回运行时节点。
5. `comfy.py`：`upload_file()` / `upload_audio()`。ComfyUI 的 `POST /upload/image` 对音频也
   通用（multipart 字段 `image`，返回后端可用的文件名）。
6. `engine.py`：每任务用带 task id 的名字上传并保存到本地产物输入存储（`role="audio"`）；
   在每次尝试/回退的 compile 后接线；提交前校验跳过该运行时 LoadAudio 节点自身（其值是动态的），
   但继续校验节点存在与其他链接。
7. `cli.py`：`litegm check` 同样跳过配置的运行时音频节点，否则模板里的演示文件名会误报。
8. `admin.py` + `store.py` + `storage.py`：输入随任务审计可读；重试要恢复原音频、`seconds`、
   `extra` 等原请求（本次同时修复了旧重试丢歌词/丢时长的问题）。非图片 MIME 不应生成坏缩略图。
9. `docs_discovery.py`：`/llms.txt`、OpenAPI 描述与每模型能力摘要加入新字段，值必须来自生效配置。
10. 管理台：`Playground.tsx` 按 capability 显示参考音频托盘、校验必填并切换 multipart；任务详情
    对音频输入用 `<audio>` 播放而不是 `<img>`。更新 `web/src/api.ts` 类型（若响应字段变化）。
11. 测试与文档：必需/不支持校验、接线、能力目录、重试恢复、发现文档、API 示例与 changelog。

---

## 6. 写配置和模板时的边界

- **示例与本地分离**：提交的 `config/litegm.yaml` 只能引用仓库内模板 `config/workflows/...`；
  真实 IP、本机 backend id、`.config/workflows/...` 私有模板不要混入提交。
- **兼容旧模型**：新 alias 通常追加在对应任务列表合适位置，不要改变第一个音频 alias
  （`model` 省略时默认取第一个）或已有路由/约束。改动公共逻辑要有回归测试。
- **静态 vs 注入**：`static` 先应用、`inject` 后应用；同一路径同时出现时请求值覆盖 static。
  适合固定的 cfg、scheduler、精度、分辨率；不要把用户可调字段硬编码进 static 后又宣称支持。
- **节点缺失要早失败**：注入不存在的节点，编译期应报 template_mismatch，而不是等 ComfyUI 队列。
- **fallback 只用于同类可替换模型**：确认回退模型接受同样的注入/运行时输入，否则可能在回退
  路径产生错误结果或误报。

---

## 7. 分层验证

### 7.1 离线/单元层（不占 GPU）

1. 配置能加载、模板 JSON 合法、alias 列表与期望一致。
2. 对**真实模板** `compile_workflow`：断言 prompt/lyrics/seconds/seed/prefix 落在正确节点，
   链接未被破坏，最终采样 seed 与请求一致；输出格式约束与保存节点一致。
3. 新运行时输入：缺少必需输入、给不支持的模型传输入都抛正确错误；接线函数写入正确节点；
   `/v1/models` capabilities 正确；管理台重试恢复原请求。
4. 运行：

```powershell
pixi run -e dev test-unit
# 若本机 pixi 任务不可用，可直接调用环境内解释器（仓库根目录）：
# $env:PYTHONPATH = "src"
# .pixi\envs\dev\python.exe -m pytest -q -m "not integration"
```

### 7.2 配置/后端 schema 层

```powershell
pixi run check     # 读 .config/litegm.yaml，逐个变体对照真实 /object_info
```

- 示例配置也要校验：复制 `config/litegm.yaml` 到 `.test-work/` 的临时文件，仅把
  `backends[].base_url` 指向可用的测试后端（以及 storage 指到临时目录），运行
  `litegm check --config <临时文件> --base-dir .`。示例里可能包含测试后端没有的本地独有模板，
  不要为了让它通过而把本地模板/地址写进示例。
- 输出每个 `[task/alias] ok`，退出码 0。偶发 `backend unreachable` 先确认网络/代理并重试；
  新 alias 出现的 `unknown class_type`、选项不合法、缺必填输入则必须修模板/配置。

### 7.3 API 负向测试（提交前拒绝，不占 GPU）

用临时网关发无效请求，确认 HTTP 400 且 OpenAI 错误形状、`param` 正确，后端队列无新任务：

- Cover 不带 `audio`：`invalid_value`/`invalid_request_error`，指出需要参考音频。
- 非参考音频模型带 `audio`：`unsupported_parameter`，`param="audio"`。
- 未知 model、越界 seed/秒数/情绪/音色等按对应模型约束拒绝。
- 可选：空文件、超 100MB、重复 audio 文件也应在上传/校验层明确拒绝。

### 7.4 真实后端实测

1. **不要重启用户正在运行的服务**。复制本地真实配置到临时文件，修改
   `server.host=127.0.0.1`、空闲 `server.port`（如 18080）、`public_base_url` 对应端口、
   `storage.root=.test-work/<feature>/data`；保留真实后端与临时/真实 master key。
2. 启动临时网关（后台作业），先探测 `/health/live`、`/v1/models`、`/llms.txt`/`/openapi.json`。
3. 测试素材要小：图片用较小尺寸；视频/音乐用较短 `seconds`、简单提示词、固定 seed；先看
   `GET <ComfyUI>/queue` 避免与用户任务抢队列。后端通常串行执行，单任务可能数秒到数分钟。
4. 发起请求并轮询到终态；记录客户端耗时、任务 `duration_s`、HTTP 状态、产物字节数。

```text
图片：POST /v1/images（JSON 生成 / multipart 带图编辑）或 OpenAI 兼容端点，同步返回；超时看 X-Litegm-Task-Id。
视频：POST /v1/videos multipart -> GET /v1/videos/{id} -> GET /v1/videos/{id}/content。
音乐/TTS 异步：POST /v1/audio/generations（Cover 用 -F audio=@ref.flac）-> GET /v1/audio/{id} -> /content。
```

5. **检查产物而不是只看 completed**：
   - 图片：Pillow 打开，检查尺寸/模式/非全黑均值，必要时人工看图。
   - 视频：ffprobe 查容器、codec、分辨率、时长、帧；抽首帧或缩略图检查非空。
   - 音频：ffprobe 查 codec、采样率、声道、时长、bitrate；ffmpeg `volumedetect` 确认非静音
     （mean/max volume 不是负无穷）。例如 ACE 实测三个产物均为 48kHz 立体声、12.0s、非静音。
6. **检查参数确实生效**：任务详情/审计里的 `request` 应回显 lyrics、seconds、seed、input_audio
   等；编译后 workflow 快照里对应节点应为请求值/正确链接；产物文件名前缀应带任务 id。
7. **检查管理台 API**：`POST /admin/api/login`（Basic admin:key）取得会话后读取
   `/admin/api/tasks/{id}`：产物 kind/mime/大小、`input_images` 中 role、`duration_s`、事件
   `created/submitted/artifacts/status:succeeded`。参考音频用 `inputs/0/raw` 回读并比对大小/MIME。
8. **相同 seed 复现性**（如模型/硬件允许）与不同 seed 差异可抽测；至少确认最终采样节点不再
   是模板固定的 42。
9. **Windows 网络注意**：本机系统代理可能被 httpx 自动采用，测试 LAN 后端/本机网关时可在启动
   临时网关和测试脚本中设置 `NO_PROXY=127.0.0.1,localhost,<backend-ip>`（及小写
   `no_proxy`）。若临时进程长时间轮询后失联，先查 ComfyUI `/history`：GPU 任务可能仍在后端
   成功完成，换一个全新临时网关进程（必要时重启临时网关）重跑即可；这是测试环境连接问题，
   不要误判为 workflow 失败，也不要因此杀掉用户的 ComfyUI 任务。
10. **带音频/视频的模型还要检查播放稳定性**：管理台任务详情会因活动任务轮询或其他任务的 SSE
    `task` 事件重新拉取详情；后端每次响应都会为重签的 `signed_url` 生成新的
    `expires`/`sig`。控制台里的 `<audio>`/`<video>` 必须绑定稳定的同源原始文件地址
    （`artifactPrimaryUrl()` 现在优先 `/admin/api/artifacts/<id>/raw`），不能绑定每次变化的
    `signed_url`，否则 React 更新 `src` 会让浏览器重新加载媒体并跳回 `0:00`。回归时在播放同时
    触发 SSE/任务详情刷新，断言 `currentTime` 单调增长、`src` 不变且没有新的媒体请求；
    详见 [v4.9.1](changelog/v4.9.1-audio-preview-playback.md)。

### 7.5 前端与质量门禁

```powershell
pixi run -e web web-build
pixi run -e dev -- python -c "import subprocess,sys; sys.exit(subprocess.call([r'.pixi\envs\dev\node.exe', r'web\node_modules\typescript\bin\tsc', '-p', r'web\tsconfig.json', '--noEmit']))"
pixi run -e dev -- python scripts/fix_utf8.py <所有改动文本文件>
pixi run -e dev -- python scripts/check_doc_links.py README.md AGENTS.md docs
git diff --check
```

- 若直接调用环境：在仓库根执行 `web\node_modules\typescript\bin\tsc -p web\tsconfig.json --noEmit`；
  **Vite 构建工作目录必须是 `web/`**（`vite build` 在 `web` 中运行），否则 Tailwind 的 content
  路径相对错误会产生缺类/空 CSS 的假失败。
- 只改后端/配置时也要跑现有单元测试确认无回归；改前端至少 `tsc` + 生产构建，条件允许再用
  `scripts/ui_shot.py` 或浏览器实际点一遍新控件（录参考音频、提交、任务详情播放）。
- `fix_utf8.py` 每个改动文本/JSON/YAML 都应 `OK`；不要用 PowerShell 的编码敏感替换改中文文件。

---

## 8. 文档、记录与交付

1. `docs/api.md`：列出新 alias、媒体/端点、字段语义与默认值、时长是上限还是精确值、真实输出
   格式/MIME、运行时输入 multipart 字段名/格式/大小限制、模型能力字段与 curl 示例。
2. `docs/usage.md`：若进入示例或影响使用方式，更新内置别名表/依赖权重说明。
3. `README.md`：功能概览与示例配置能力范围在面向用户变化时同步。
4. `src/litegm/docs_discovery.py`：`/llms.txt`、`_ENDPOINT_DOCS`/OpenAPI 描述从生效配置生成，
   不写死别名；改协议字段时同步 `tests/test_docs_discovery.py`。
5. `docs/changelog/`：新增里程碑记录（动机、模板与配置、通用代码能力、验证实测数据、已知限制），
   并在 `docs/changelog/README.md` 索引。记录实测耗时/字节数/探测结果，后续排查有基线。
6. 提交信息 `type(scope): summary`，正文写动机、关键改动、验证方式与未覆盖项。提交前确认
   `git status` 不包含 `.config/`、`.env`、`data/`、`.test-work/` 或演示临时文件；只提交示例配置与
   可共享模板。需要推送时先确认远端（例如 `git remote -v`），推送后核对远端分支 hash。

---

## 9. 常见问题速查

| 现象 | 常见原因 | 处理 |
|---|---|---|
| 模板加载/解析报错 | 放成了 UI JSON 或 JSON 语法损坏 | 从前端重新导出 API 格式；顶层应为节点 id 映射 |
| `unknown class_type` | 后端缺自定义节点，或模板来另一台机器 | 在目标后端 `object_info` 确认；示例不要把本地私有节点当成通用 |
| 不合法组合 / 选项不在列表 | 权重未安装、模板占位文件名不存在、动态组合子键不匹配 | 用后端实际选项修正 static/权重/占位；运行时上传节点按能力跳过 |
| 请求值不生效 | 注入到了被链接覆盖的节点，或消费节点实际从别的节点取字段 | 重新读图，改注入原始节点；用任务 workflow 快照核对 |
| 换 seed 结果几乎不变/不可复现 | 多阶段里某个采样器 seed 是字面常量 | 找齐所有随机节点，接同一 SeedNode 或通用多目标注入并测试 |
| 文档说 FLAC 实际返回 MP3 | 保存节点格式与约束/文档不一致 | `constraints.output_formats`、文档、Content-Type 以实际保存节点为准 |
| 输出比请求短 | duration 是上限，编码器决定真实长度 | 文档说明；实测用 ffprobe 报实际时长 |
| 单图编辑校验失败 | 模板自带必填参考 LoadImage 占位 | 用 `image_slots.reference.optional: true`，确认节点链接正确 |
| Cover/LoadAudio 校验失败或忽略上传 | 只把文件名写进 static，没有运行时上传；或校验检查了动态节点 | 用 `audio_input` + multipart；上传后写入返回名；check/engine 跳过该运行时节点自身 |
| 上传成功但后端找不到文件 | 文件名冲突/路径带子目录/后端 upload 未用返回值 | 任务前缀命名，使用 upload 返回的 name/subfolder 原样接线 |
| 临时网关跑长任务后 `backend_unavailable`/socket 错误 | 本机代理/ephemeral port/临时进程连接问题 | 设置 NO_PROXY；查后端 history；换新临时网关重试，不影响用户 :8080 |
| 音频/视频播放几秒后跳回开头 | 播放器绑定每次详情响应都会重签的 `signed_url`；SSE 刷新导致 `src` 变化、媒体元素重载 | 控制台预览统一用稳定 `/admin/api/artifacts/<id>/raw`（`artifactPrimaryUrl`），Lightbox 共用；播放中触发 SSE 刷新回归 `currentTime` 与 `src` |
| 热载后新代码不生效 | 热载只换 tasks/routing/backends，不重载 Python/前端 | 重启网关/更新容器；UI-only 需重新构建产物，生产不自动加载开发机 dist |
| 中文/类型检查异常 | 编码被 PowerShell 截断 | 用编辑工具写 UTF-8，运行 `fix_utf8.py`，重新 tsc/build |

---

## 10. 已落地参考

- 纯配置接入示例：[v4.7 MiniMax H3 Image](changelog/v4.7-minimax-h3-image.md)（文生图 + 编辑、
  统一入口、模板与约束）。
- 配置 + 通用能力示例：[v4.9 ACE Music Flash](changelog/v4.9-ace-music-flash.md)（三种音乐
  workflow、Seed 链路、运行时参考音频、管理台托盘/播放、重试修复、真实音频实测）。
- TTS/OpenAI speech 扩展：[v4.8 IndexTTS-2.5](changelog/v4.8-index-tts-2.5.md)（`inject_object`、
  声音/语种目录、同步转码）。
- 当前字段与端点权威来源：[config.py](../src/litegm/config.py)、[API 参考](api.md)、
  [开发者指南](development.md)。SOP 与代码不一致时以代码和测试为准，并回来更新本文。
