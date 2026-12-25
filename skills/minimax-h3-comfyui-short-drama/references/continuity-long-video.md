# 段间衔接与长视频（> 15 s）

> 依据 `docs/13-github-survey/01-directors-and-timelines.md`（23 个导演台）与 `02-long-video-continuation.md`（19 个续接包）的源码级精读，并已并入长尾补充、补读新增（`docs/13-github-survey/10-unread-followup.md`）与新仓库实证（`11-fresh-repos.md`）的结论。所有作者都承认：**链越长越漂**（亮度每段 ×1.02–1.055、纹理每接 +13%、音频高频逐段衰减、>4 接缝声音发闷）。

## 1. 默认策略：硬切，不续接

短剧 80% 的镜头应是**独立生成 + 硬切**：
- 每段 5–13 s（时长口径见 `storyboard-and-assets.md` §1）独立 Ref2VA，共用同一组角色/场景参考图 + `<Audio 1>` 音色锚，每镜换 seed；
- 段间靠 `end_state → 下一段开场` 的文字承接 + 相同参考图保持一致；
- 同场景跨段用**硬切 + 换景别 + 写明切点动机（action / gaze / sound）**，禁全景接全景；尾帧接力只作例外（重复一秒、首帧僵、运镜减半）——60 集量产结论；
- 每段开场交代清楚谁在哪（45 处接缝 44 处接上的做法）。在本 skill 里分两处写：进入场景的第一段用分镜顶层的 `stagings`（脚本生成固定的走位句），之后的段用 `continuity` / 实拍末态——写人在**房间里**的位置、姿势、朝向、手持物，不写画面坐标（下一段是另一个机位，校验器会提醒）；
- 接缝由 `mix_episode.py` 按剪辑单硬切（要让上一句的尾音盖过切点就在剪辑单里给该段设 `l_cut`，见 `qc-and-assembly.md` §3），不手工拼 ffmpeg；**台词不要写在段首 / 段尾 0.75 s 内**；
- H3 输出音频是 32 kHz；`mix_episode.py` 统一重采样到 48 kHz 再混，自己另写处理脚本时从文件读采样率。

只有「单个镜头必须 > 15 s」（长走位、长独白、歌唱）才启用续接，且**一条链 ≤ 4 段**，更长就在自然转场处重启链并换新的参考锚。即使用户要求「中间不切镜」，也先用一句话说明硬切 / 插入反应镜的代价与收益，再按用户决定走续接。

## 2. 两种底层机制

| 机制 | 做法 | 代表 | 重叠帧 |
|------|------|------|--------|
| A 钉头（Motion-Context 系） | 上段 latent 尾部切下来，作为 `minimax_keyframes` 钉在新段开头，采样后裁掉 | NikoDemon80/Motion-Context 0.7.1、tritant Extender、Continuum、LongMedia、seesee75 Director | 视频 **22** 帧（0.917 s）、音频 18–24 帧；网格 5/22/39/56 |
| B 遮罩前缀（Prefix 系） | 尾部 latent 直接复制进目标开头 + 原生 `noise_mask` 冻结 | knoic/PrefixStream、Herrgott v1.4、MultiRef masked、T8 Plan B、AICG3D hard_av、WhaleTrans 软遮罩 | **39** 帧（视频 17k+5 与音频 40 Hz 同时整除）；网格 39/90/141/192 |

帧网格精确规则：全片 5+17k；AV 续接上下文只能 **39+51k**（39/90/141/192；56 不是合法上下文）；静帧钉位 17k（0-based）；中段插入偏移取 51 倍数才音频精确对齐（17 倍数要 8.33 ms 取整）；22 帧 = 7 latent/37 tick，39 帧 = 12/65；音频 feather 默认 8 tick = 0.2 s；请求非法值被静默向下吸附（45 → 39），先自己算好。

保守无插件法（只在同一机位的连续动作必须接上时用）：上段尾帧 → 下段的 `first_frame`（`ref2va`，同时带角色参考）（从末 6 帧里挑最清晰的一帧，上段裁到该帧——两步都有脚本，见下面「挑帧和裁上段」）；或上段尾帧 + 下段首帧用 FL2VA 生成 2–4 s 转场。首帧锚会引起曝光漂移（实测均值 35→50），需要稳定曝光的连续镜头优先 Ref2VA + 参考图。
- **挑帧和裁上段**（两步都是脚本做）：
  1. `python scripts/extract_tail_frame.py <上段的片段> --out bible/handover/s03_last.png --sharpest [--trim-freeze 1.0] [--size 1344x768]`——量末 6 帧（`--sharpest 12` 就量 12 帧）各自的清晰度，取最清晰的；差不多一样清晰（相差 10% 以内）就取最后一帧，不白白丢掉片尾。不带 `--sharpest` 时取结尾前 0.2 s 的那一帧（原来的行为）。两种取法都会打印这是第几帧、它后面还有几帧；「结尾」是画面的结尾——帧是数出来的，音轨比画面长也不影响。
  2. 下一段的 `first_frame` 写这张图、生成、采纳之后，`make_edl.py` 建剪辑单时会拿这张图去对上一段片段的最后两秒，找到它是哪一帧，并在 `hand-off:` 一行里说「上段在这张图之后还多播了 N 帧，然后画面退回到这张图」。加 `--cut-at-handoff` 就把上一段的 `out_frame` 落在那一帧上（条目里记一个 `handoff`）；以后每次重建剪辑单都带上这个选项，否则按规则又播到片尾（脚本会再提醒）。
  - **台词保护**：上一段有台词还没对过时（`retime_subtitles.py`），或者有一句台词在那一帧之后才说完，`--cut-at-handoff` 不裁，写明原因——前一种先对时再跑一遍，后一种说明这张图取早了（台词说完之后再取帧、重做下一段），或者就留着那一下回退。
  - **什么不算接力**：`first_frame` 是画出来的首帧、别的片段的帧，或者上一段片尾本来就是静止的（每一帧都是这张图，没有回退可言）——都不提示。两段之间隔着一张卡片（`add_titles.py --card-after`）也不提示。
  - 依据和没验证的：清晰度用的是「细节量」（拉普拉斯方差），在别的项目仓库里的一支真实 H3 行走镜头上量过——没有拖影的末 12 帧彼此相差不到 12%，同一帧糊 1 个像素只剩 0.30、横向拖 3 个像素只剩 0.04；找帧是拿图和片段自己的帧比，取自草稿、片段换成放大精修过的版本（用放大 + 锐化 + 调色 + 重编码模拟）仍然找到同一帧。**没有**在「下一段真的是从这张图生成的」一对真实片段上跑过；下一段开头是否真的和这张图一模一样，取决于模型，脚本不看。
- **截尾帧续接**：段尾用 `end_hold`（0.5 s 收束 + 1 s 定格，拼接时剪掉）；尾帧占第一张参考图槽位，只在「同场景无转场且动作未完成」时续写；转场段用黑场 / 淡化而非人物尾帧。
- 像素尾帧续接链：静态戏始终引用**第 1 段**尾帧（链式引用亮度 107→86→74 累积色偏），运动戏引用**上一段**；第 2 段起禁 `The video opens on`。
- FL2VA 首尾帧：尾帧与首帧同机位同构图但**必须是不同图**（动作完成后的姿势）；同一张图做首尾 → 100% 静止。没锁尾帧时加 `LOCKED-OFF STATIC CAMERA on a tripod`。

## 3. 推荐（RTX 4090，16:9，30–60 s 短剧）

1. **硬切 + Ref2VA 独立成镜**（见 §1）。
2. **必须续接（Ref2VA）：NikoDemon80/ComfyUI-H3-Motion-Context 0.7.1** —— 不 patch 核心、启动自检。`MiniMaxH3MotionContext context_length=22, audio_context_length=18`；`context_latent` 走 `SaveLatent/LoadLatent`（Load 0 / Save 1 起步）；`Trim match_tail=True`；Load Latent 不接解码器。配 8 步 euler/simple + `ref2v_turbo_8step_v1.1_768p`（有对白 ≥ 12 步），1280×704 或 1280×768，**每段 124–192 帧**（更长的段接缝更漂、显存更紧；4090 绝对上限 328 帧），一条链 ≤ 4 段。**Spectrum 必须 bypass**。
3. **要抽卡 / 分支 / 从任意历史镜头接力：knoic/ComfyUI-MiniMaxH3-PrefixStream（MIT）** —— `Continuation Config = Native Masked AV, continuation_frames 39`，`Applier.context_latent` 接上段完整采样 latent，`Trim Prefix` 接解码后的 IMAGE/AUDIO，`Long Video Stitcher crossfade_frames 4 / luminance_match on / luminance_fade_frames 16 / crossfade_ms 15`，`video_context_denoise` 保持 0。
4. **分镜图钉关键帧的长镜头（FL2VA）：Herrgott v1.4** —— `masked_context_frames 39`、`duration_mode = Net New Content`、`audio_tail_carryover = Full Previous Tail`、每段带新的 Last Frame 作画质重置。它会装 PackedLayout wrapper，不与 tritant / LongMedia 同装。
5. **一体化导演台：seesee75-commits/ComfyUI-MiniMaxH3-Director（GPL-3.0，ComfyUI ≥ 0.37）** —— 原生 Loop 把任意时长切成 ~10 s render part，22 帧画面钉 + 24 帧音频钉，16 GB 卡实测 1280×704。附带测量规则见 §4。
6. **单节点日常：nkxx188/ComfyUI-MiniMaxH3-Easy（MIT）** —— `@Image1/@Video1/@Audio1` 引用、`#` 对白块、`---` 分段，Context Segments 四种模式（Motion Context / RGB Guide / Soft AV / Hard AV）全走核心 `minimax_keyframes`。
6b. **升级到 ComfyUI ≥ 0.44 之后才有的原生办法：核心节点 `MiniMaxH3ContextWindows`**（0.37.2 没有；本流程没有执行过）。它管的是「一个镜头比 15 s 长」：同一次采样里把长镜头分成互相重叠的窗口（官方模板的默认值 `context_length 124`、`context_overlap 39`、`fuse_method pyramid`、FreeNoise 开），窗口之间边采样边融合，没有存 latent、钉头这些步骤——和上面几条「段与段之间续接」不是一回事，上面的硬规则（§4）也不是给它量的。≥ 0.48 多了两个输入：`sequential_steps`（默认 0；填 N = 前 N 步逐窗采样，每一窗从上一窗的结尾接着走，之后再各窗联合收尾。节点说明：让长的文生视频镜头保持连续，并取代 FreeNoise）和 `carry_frames`（默认 5，必须是 17n + 5：逐窗阶段每一窗保持不动的上一窗尾帧数）。官方模板里写的三条调法：显存紧 `context_length` 试 107；接缝明显 `context_overlap` 试 56；动作不连贯 `sequential_steps` 试 1。估时：块数 = ⌈(总帧 − 重叠) / (窗口 − 重叠)⌉，重叠区算两遍。升级后第一次用，先拿一个无对白的长镜头单独计时、逐个看接缝处，再决定要不要代替上面的续接路线。
7. 不建议：Multishot `context_pin`（要求 MC 0.3.1，与 0.37 不兼容）、Continuum / LongMedia（过重、全局 patch）、T8 Long Video（EXP）、h3-relay（2.0 仍然只在 Linux 上验证过）、tritant 默认 4 步（改 8 步 v1.1 再用）、larryvrh turbo v4（续接链纹理 +261%，见 §4）。
8. 试用级：fuzzballb 方案（39 帧冻结续接 + 每段存 latent/cond + 单独超分工作流 σ 0.6316 起 2 步、续接处 78 帧交叉淡化 + SFace 小脸重绘）是目前最完整的开源「无限长」实现，但 0 星新仓库。

## 4. 续接链的硬规则（有测量数据）

- 链内禁止改分辨率、模型、LoRA、shift、采样器；latent 不能缩放。
- 接缝后 **2.4–2.5 s 内不安排新动作**；render part **最后 2 s 内不切镜**；需要时把段边界整 17 帧挪开。
- 台词归属镜头开始所在的段；镜头若开始于段末 2 s 内，台词放到下一段。
- 续接节点自己的单段上限（节点作者给的数，不是 H3 的训练范围）：帧数 × 宽 × 高 ≤ 360 × 1280 × 704，且 ≤ 719 帧——4090 上仍以 328 帧为限；1280×704 维持 ≤ 360 帧；640×352 可一段 30 s 不漂移，45–60 s 会重复台词和动作。
- 24 GB 实测：VDN-H3-24GB（3090）0.4 MP 5/10/15/20 s = 1:09/2:05/3:21/4:20，0.8 MP 10 s 5:18（需 bat 启动打 block-loop 补丁）。
- 音频链 > 4 个接缝明显发闷（>4 kHz 能量降至 1/11）：60 s 短剧要么锁外部配音/歌曲（`noise_mask=0`），要么对白段 ≤ 5 段。
- 要跨段保持音色选 FastH3 Omni 或 Pika Flex（全程 Ref2VA，第二段音色匹配 0.89–0.96 vs PDMD 0.72–0.75）；Pika Flex 每 12 段 15 s 有 233 个定格帧需 de-stutter；后段声音发闷改「只续画面、声音重生」；后段变暗变饱和改「只用末帧」。
- 8 步 Turbo 时人声是最弱环节：有对白的续接段用 12 步（8 步 LoRA 跑 12 步会偏锐，LoRA 强度降到 0.8–0.9 抵消），或改 Hard AV / 锁外部音轨。
- 保证 int8 DiT 权重 **100% 驻留 GPU**：差几百 MB 未全载会让步时从 ~19 s/it 跌到 ~283 s/it；OOM 时降分辨率或减参考图，不要加 reserve。
- 续接时参考视频/音频的时间窗同步后移（124 帧段 + 22 重叠 → 下一段参考从第 102 帧开始）。
- 像素尾帧交接若还要二采放大：钉帧按二采分辨率重新 `vae.encode`，跨分辨率插值 latent 会整段发糊；段首留 22+12 帧「跑道」不进成片。
- 分段二采在段间留 **5 帧正重叠**（0.208 s，整数潜步），后段承接已精修前段边界、单份交付不混合；零重叠切点 MAE 0.074 → 0.021。
- 高清后局部回修：以上次成功结果初始化、denoise 0.4、两端各锁 2 个视频潜步、音频 `noise_mask 0`；潜步 [7,13) 的改动会影响像素帧 18–55。
- 链 > 5 镜时做成片外全局拉平（luma + contrast 归一化或 LUT 匹配到第 1 镜），不要逐镜校正（修不到回传的 latent）。这一条只说**续接链**：漂移是在一段传给下一段的 latent 里累积的。各自独立采样、硬切相接的段之间的同场差别是另一回事，按 `qc-and-assembly.md` §3「同一场的两段接起来一亮一暗」。
- 皮肤斑点/纯色背景斑纹：单变量排查 → 基线硬遮罩 → 22 vs 39 → `video_context_denoise 0/0.03/0.06` → 只在续接段挂 `Imagineer13/H3-Anti-Burn-LoRA` → 再组合。
- **烧焦有数字**（6 段链第 6 段纹理能量）：REF2VA int8 + lightx2v ref2v 8-step v1.1 = 1.19（几乎不烧）；FastH3 omniref = 2.04；**Larry turbo v4 = +261%（最烂，禁用于续接）**。2026-12 的 `lightx2v/Minimax-H3-Turbo-Fusion` 里合并了 Larry v4（×0.4）：没有人在续接链上量过它，按「含 Larry v4」处理，续接链上不用。`Imagineer13/H3-Anti-Burn-LoRA` 只挂第 2 段起，`LoraLoaderModelOnly` 0.5 起步，不合并进 int8；`context_noise` 可把 2.04 压到 1.75。
- I2V 尾帧接力链用 `anchor_mode=inpaint`（复制 + 遮罩保护）而不是 keyframe（接缝帧间跳变 5.4–6.8× → 1.5–1.7×），上下文 5 帧而不是 22；换人 / 换装续接对上下文做锥形加噪 22/0.45/0.10/3 消色彩残留，加噪结果不回喂。
- 遮罩硬边界造成前 2–3 帧暗亮震荡：锁前 7 个 latent 单元，其后 3 个单元遮罩 0.25→0.50→0.75（gradient mask）。
- 同一 ComfyUI 里只装一个会替换 `PackedLayout.__init__` / `MiniMaxH3.extra_conds` 的包（AIMixer 段间引导、tritant、Herrgott、LongMedia、旧 MC、kat3ri Extend 互斥；kat3ri 会让整个会话接缝偏色）。
- 续接链上**禁用一切步间缓存**（`H3MiniMaxCache` / EasyCache / BlockCache / ComfyUI ≥ 0.50 自带的 ForecastCache）：冻结前缀下缓存忽略上下文，接缝帧差 28 vs 9（同 seed）。续接 / 长镜头**关 SLA 稀疏注意力**（70% 稀疏让窗框倾斜、阳台闪现）。
- 续接链上不同时开 Spectrum、Turbo LoRA、稀疏注意力；先全关跑基线再逐个开。

## 5. 续接段提示词写法

- **硬切段与续接段的段尾写法相反，别混用**：硬切段末尾写 0.5 s 收束 + 1 s 定格（拼接时剪掉）；要被续接的段以**动作仍在进行**收尾（行走中、转身中途），接缝放在动作中途而不是门槛、落座这类停顿点。续接只在同一场内做，换场一律从角色参考与场景母版重新锚定、链深清零。
- 续接段开头约 2 s 不进新元素，主体不停、不转身、不伸手；推镜和环绕不跨接缝；配乐写「同一段、同一速度延续」。
- 第二段起 `[Shot 1]` 逐项复现上段最后 overlap 秒的画面与声音（人物位置、动作相位、镜头、灯光、环境声），不加台词、不换调度，写一个微动作（呼吸 / 重心 / 视线）防定格；时间码整体减去钉头 0.917 s。
- 可直接插入 WhaleTrans 原句：`The opening 00:00.000-00:00.917 is a fixed latent continuation from the preceding segment. Describe this opening as the preceding segment's final shot, preserving character positions, environment, motion, camera path, lighting, color, and sound before introducing new action.`
- 重叠结束后不切镜写 `From 00:00.917, without a cut, …`；切镜则 `[Shot 2] At 00:00.917, the shot cuts to …`。
- 不重复运镜句（每段会再推一次）：写 `The camera holds a static shot, keeping the framing of the preceding video`；运镜必须在本段内起止。
- 人物只在首次出场完整定义，后续段写 `<Subject 1> is the girl already visible in the opening Latent Guide; <Picture 1> calibrates her identity`；上一段传入的 latent guide **不占** `<Picture/Video/Audio N>` 编号。
- 上段最后一个 Shot 的起点 = 段长 − 重叠秒；内容选低速、轮廓清晰、少遮挡的可承接状态，不塞新剧情。
- 两端钉死的桥接镜头至少 5 s，并把到达状态写进文本（`…ends with her at the doorway`）。
- 描述正文 350–500 词；参考 ≤ 9 图 / 3 视频 / 3 音频 / 总 12 件，参考视频/音频各 2–15 s；**要保人物卡时不要同时挂参考视频**（视频里的人脸和音轨会压倒 `<Picture>`/`<Audio>`）——例外是专门训练来把这件事反过来的换人 LoRA（`beyond-h3.md` §0b），不挂它时这条照旧。

## 5e. 源码级补充（`12-fresh-followup.md`）

- 上下文长度按机制分写：**Motion-Context 钉头取 5+17k（22/39/56）**、音频单独 `audio_context_length 18`；**遮罩 AV 前缀取 39+51k（39/90/141/192）**——56 只对前者合法。
- 续接链某段 N 次全败时**保留末次并跳过依赖它的后续段直到下一个硬切**，不要在坏段上继续续。
- 同场景下一段**首镜禁全景、禁锁位**，换一档以上景别（跳两级更稳）开 CU / ECU / MCU 或动作冲击 MS，并写明桥接类型（Cut on Action / Gaze / Barrier Match / Impact Smash）；跨空间必加一段「物理到达」过渡。
- 视频编辑式分段 Ref2VA：参考视频与配套音轨必须**按本窗口时间段切片**后再编码；运动引导 latent 必须是 2+5k token 且与当前分辨率一致，否则重建引导。
- 「已知角色进空镜 / 回到已改变状态」：`AddGuide frame_idx 0` 钉空景首帧 + `AddGuide frame_idx -1` 钉终态图 + 身份参考；写 `At 00:01.000, immediately after the initial empty one-second view … walks into the shot from offscreen beyond the near LEFT edge`；`retention_analysis` 写物权台账（谁持有什么）。
- 对白先入（prelap）段的音频参考会导致**重复词**，验收必须听完整段；场景参考可用罗盘命名的四向空景（north / south / east / west）替代单张母版。
- 续接段提示词只描述上段末帧画面内之物；续接段 ≤ 1 个 `then`。

## 6. 每段结束的检查

- 钉头是否被渲染成定格：Motion-Context `tests/freeze_detect.py`，或本 skill 的 `scripts/qc_probe.py`（freezedetect）。
- 接缝音频：MC `tests/seam_probe.py A.flac B_untrimmed.flac`。
- 亮度/纹理漂移：联络表对比第 1 段与第 N 段的同构图帧。相邻段之间的亮度 / 色偏差别不用自己找：`contact_sheet.py --edl <剪辑单>` 把每个切点的两侧并排，同场的切点带数字（`qc-and-assembly.md` §3「同一场的两段接起来一亮一暗」）。
