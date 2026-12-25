# 15 · 上游这一个月：ComfyUI 0.47–0.50、新的官方模板、一批新权重和节点（2026-11-24 → 12-25）

上一篇（`14-index-triage-2026-11-23.md`）之后一个月，把本目录跟踪的上游重新过了一遍：ComfyUI 核心（v0.46.2 → v0.50.0，四个版本）、官方模板仓库、MiniMax 官方生态索引和社区索引（各新增条目）、HuggingFace 上新出的 H3 权重与 LoRA，以及 skill 依赖的几个节点包。

**怎么读**：写「源码核对」的，是把对应版本的 ComfyUI 源码取下来逐项看过的（0.37.2 与 0.50.0 两棵完整的源码树，中间版本按 tag 取单个文件）；写「文件头核对」的，是只读了 HuggingFace 上权重文件头部的张量名、形状和元数据，没有下载整个文件；其余是读模型卡、README 和节点定义。写「执行了源码」的，是把 0.37.2 源码树里的某一个模块单独拿出来运行（不启动 ComfyUI、不装 PyTorch）。**这一轮没有运行任何模型，也没有启动过真实的 ComfyUI**——原来那套真实的 0.37.2 测试环境随容器重置丢了，要它才能验证的事项列在文末「等测试环境」。

## 结论

- **用户的 0.37.2 上什么都不用改。** 这个月的新东西要么需要更新的 ComfyUI，要么是可选的 A/B 项；skill 的默认做法（Ref2VA `pruned` int8 + lightx2v Turbo 8 步 v1.1 + Sage，1344×768，硬切）没有被任何一条推翻。
- **两条和现有流程直接有关的事实**：① 0.37.2 的 `SaveVideo` 在 `auto` 下用的是 libx264 的默认质量 **CRF 23**（0.39.0 起才是 18）——take 的 mp4 比想象的压得狠，所以「保留 latent、精修从 latent 走」这条规矩比原来以为的更要紧，要进成片的片段现在可以加 `--crf 16` 按高质量保存（见「这一轮脚本里加了什么」）；② ComfyUI 0.50.0 开始对**不带 `/api` 前缀**的接口地址打印弃用警告并预告移除——skill 的脚本这一轮已全部改成带前缀的写法（0.37.2 同样支持）。
- **一条 Windows 上的排查线索**：显存刚好占满时，DynamicVRAM 会让某一步停几分钟（显卡占用 100%、功耗只有约 100 W、共享显存里有几百 MB）；启动参数 `--vram-headroom 1` 能避免，`--reserve-vram` 不能。0.37.2 有这个参数。
- **值得在 4090 上各出一条对比、但不改默认的**：lightx2v 的 Turbo Fusion（三个加速 LoRA 的合并版）、Singularity V3 的 LoRA 提取版（动作和观感更好、参考一致性更差）、RAMP（按参考逐个调强度）。
- **升级 ComfyUI 的理由又多了两条**（仍然不急）：0.48 起官方滑窗有了「逐窗接续」的采样方式（`sequential_steps`），0.44 起官方模板自带两段式放大。升级前的检查照 `local-stack-and-acceleration.md` §6。

## 这一轮带回来的事实

| 事实 | 依据 | 去向 |
|------|------|------|
| 0.37.2 的 `SaveVideo`（`format` / `codec` 都是 `auto`）不给编码器传质量参数，libx264 按默认的 CRF 23 编码；0.39.0 起 `auto` 才等于 CRF 18（H.264）/ 24（AV1）。0.37.2 的节点已经有显式选项：`format` → `codec` → `encoding = re-encode` → `crf`（默认 23，0–51） | 源码核对：0.37.2 `comfy_api/latest/_input_impl/video_types.py` 的 `video_encoder_options` 只在 `crf is not None` 时才设；逐 tag 看 0.38.2 仍如此、0.39.0 起有 `if crf is None: crf = 24 if AV1 else 18`；`comfy_extras/nodes_video.py` 的 `SaveVideo` 定义 | `quality-pipeline.md` §2、`comfyui-nodes.md` §1 的输出一行、`pitfalls.md` A 与 B2、`first-run-checklist.md` 第 2a 项。脚本加了 `--crf`（下一节） |
| 0.50.0 起，不带 `/api` 前缀调用接口会打印一次 `[DEPRECATION WARNING] {方法} {路径} was called without the /api prefix. Unprefixed API routes are deprecated and will be removed; use /api{路径} instead.`（`/` 和 `/ws` 不受影响）。0.37.2 里每个接口本来就同时注册在 `/api` 下（网页界面自己用的就是带前缀的） | 源码核对：0.50.0 `server.py` 的中间件与 `tests-unit/server_test/test_unprefixed_route_warning.py`；0.37.2 `server.py` 的 `api_routes.route(route.method, "/api" + route.path)`，`/prompt`、`/history`、`/queue`、`/view`、`/upload/image`、`/object_info`、`/system_stats`、`/free`、`/interrupt` 都在其中 | 已改：`comfy_submit.py`、`check_setup.py` 全部走 `/api/...`；`selfcheck.py` 新增一项，用一个只应答 `/api/...` 的替身服务器把「问配置 → 上传 → 提交 → 等待 → 取回 → 补取 → 释放」整套走一遍。真实服务器上的复验见文末 |
| Windows 上显存占满时 DynamicVRAM 可能让某一步停几分钟：显卡占用 100%、功耗约 100 W、几百 MB 进了共享显存；`--vram-headroom 1` 四次里四次避免，`--reserve-vram` 不行 | `WASasquatch/ramp-comfyui` README 的原话（作者的 4090）；0.37.2 `comfy/cli_args.py` 第 175 行有 `--vram-headroom`（「给 DynamicVRAM 额外留出的空闲显存，GB」） | `local-stack-and-acceleration.md` §5 第 5 条、`pitfalls.md` B2 |
| 官方滑窗 `MiniMaxH3ContextWindows` 在 0.48.0 多了两个输入：`sequential_steps`（默认 0；前 N 步逐窗采样，每一窗从上一窗的结尾接着走，之后再联合收尾；说明里写它让长的文生视频镜头保持连续，并且取代 FreeNoise）和 `carry_frames`（默认 5，步进 17；逐窗阶段每一窗保持不动的上一窗尾帧数，必须是 17n + 5） | 源码核对：逐 tag，0.47.0 没有、0.48.0 起有；0.50.0 `comfy_extras/nodes_context_windows.py` 的输入定义 | `comfyui-nodes.md` 版本表、`continuity-long-video.md` §3、`beyond-h3.md` §1 的长镜头一行 |
| 0.50.0 新增 `ForecastCache`（界面名 Forecast Cache）：按前几步的走势外推、跳过一部分步。默认 `reuse_threshold 0.2`、`start_percent 0.15`、`end_percent 0.9`、`max_skip 2`；它自己的说明写着「外推超过两步会把视频里运动的部分抹糊」 | 源码核对：0.50.0 `comfy_extras/nodes_easycache.py`；0.49.0 没有 | 又一种有损的跳步缓存，按现有规矩处理：不进精修档、不上续接链、不和别的缓存叠（`local-stack-and-acceleration.md` §3） |
| 0.48.0 的 `BlockSparseAttention` 多了 `spark-attn` 方法，`sink_conditioning` 多了 `text_and_audio`（文本和音频那几行保持精确）；`sol-attn` / `sla` / `vsa` 三种方法 0.37.2 本来就有。同一版加了启动参数 `--max-concurrent-workflows N`（默认 1，即不并发） | 源码核对：逐 tag | `comfyui-nodes.md` 版本表。稀疏注意力仍是有损项，只用于抽卡 |
| 官方三个 H3 模板在 12-23 重写：Turbo、滑窗、放大各一个开关；默认仍是 20 步 `res_multistep` / `simple`、不挂 LoRA、0.4 MP。放大分支 = 原生 `MiniMaxH3LatentUpscaleWithModel`（1.5 倍）+ 第二个采样器只跑调度的**后一半**（`SplitSigmas`，步数 // 2）——shift 12 下后一半从 σ ≈ 0.92 起，是近乎重新生成，和本流程「σ 0.45 保住中选片段」不是一回事 | 读模板 JSON（`Comfy-Org/workflow_templates` 的 `video_minimax_h3_{r2v,i2v,t2v}.json`，与一个月前的版本对比） | `quality-pipeline.md` §0 表与 §4。用到的节点 0.44.0 起才有，0.37.2 自带的旧模板不变 |
| 新的官方模板 `video_minimax_h3_character_swap`：Ref2VA + 一张人像（`<Picture 1>`）+ 一段参考视频（`<Video 1>`，定动作和时序）+ 换人 LoRA；**声音是新生成的**（参考视频的音轨没有接）。模板自己的提示：尺寸和时长照 24 fps 的源视频来；`<Video 1>` 用一个连续镜头；服装只能二选一（跟视频或跟人像）；4–15 s | 读模板 JSON 及其说明 | `beyond-h3.md` §0b。附带工作流要等测试环境 |
| lightx2v 的 Turbo Fusion 给 `pruned` 底模单独出了一套文件：普通版的 51 个时间调制层按不带 `pruned` 的底模存（`lora_A [32, 2688]`），`pruned/` 目录下的版本是 `lora_A [32, 8]` 加偏置差，元数据里写着它对应的底模文件及其 sha256——和本 skill `models.json` 里那个 Ref2VA 底模的 sha256 **一字不差** | 文件头核对（两种文件各读了头部）；0.37.2 的 LoRA 加载代码认 `lora_A` / `lora_B` / `alpha` 和 `diff_b` 这几种键 | `local-stack-and-acceleration.md` §2、§7：在用户的底模上只能用 `pruned/` 下的文件，否则会像 FL2V v1.2 那样被跳过 51 个模块 |
| 24 GB 卡上不挂 Turbo 的 20 步有了一个别人实测的数：RTX PRO 4000（24 GB）、`fl2va_pruned_int8` + nvfp4 文本编码器、20 步 `res_multistep`、1344×768 × 5.2 s：整条 10.8 分钟（含加载），显存峰值 23.6 GiB，内存峰值 28.0 GiB。同一张卡上接着做社区的 2K 重生成（2560×1440 × 5.2 s）也跑通了，记录为 18.3 分钟、显存峰值 23.9 GiB。RTX 5090 跑不量化的 bf16 权重（完整版还是 `pruned` 版数据里没有标）：768p × 8 s 14.2–14.7 分钟、15 s 37.9 分钟，内存峰值 77–87 GiB；作者另写「完整模型内存峰值 112–115 GB，64 GB 的机器失败」 | `roangws/local-ai-video-gpu-benchmark` 的 `data/results.csv` 和脚本（每种配置只跑一次；24 GB 那一行是文生视频，5090 的几行是图生视频；表里 24 GB 有一行标成 768p 的 18.3 分钟，数字和 2K 那一行完全相同，按 2K 理解） | `local-stack-and-acceleration.md` §4 基准表 |

## ComfyUI 核心：0.46.2 之后的四个版本

| 版本（日期） | 和 H3 有关的变化 | 0.37.2 上 |
|------|------|------|
| 0.47.0（11-30） | 没有新的 H3 节点 | — |
| 0.48.0（12-09） | `MiniMaxH3ContextWindows` 加 `sequential_steps` / `carry_frames`；`BlockSparseAttention` 加 `spark-attn` 与 `text_and_audio`；`--max-concurrent-workflows` | 没有滑窗节点；稀疏注意力只有原来三种方法 |
| 0.49.0（12-14） | CUDA graphs（面向 LTXAV / Qwen Image 2.1 / Krea2，不含 H3）、ACE Music V1 Flash、无缝平铺 | — |
| 0.50.0（12-22） | `ForecastCache`；不带 `/api` 的接口地址开始报弃用警告 | 没有这个缓存节点；`/api/...` 在 0.37.2 上同样可用 |

顺带核对的几处 0.37.2 现状（写文档时要用）：`ResolutionSelector`、`BlockSparseAttention`、`EasyCache`、`MiniMaxH3ReferenceToVideo`（含 `ref_videos`）、`MiniMaxH3AddGuide`、`LatentUpscaleModelLoader` 都有；`MiniMaxH3LatentUpscaleWithModel`、`MiniMaxH3ContextWindows` 没有；`--vram-headroom`、`--reserve-vram` 都有。

## 新的权重与 LoRA

许可证一栏写「社区许可」的是 MiniMax H3 Community License（地区限制与商用条款见 `model-and-modes.md`）。

| 名称（HuggingFace） | 是什么 | 文件 | 许可 | 判断 |
|------|------|------|------|------|
| `lightx2v/Minimax-H3-Turbo-Fusion`（11-24） | 一个 Ref2VA 加速 LoRA = LightX2V 最新的 Ref2VA 蒸馏 ×1.0 + Pika Ref2VA Flex ×0.4 + Larry Turbo v4 EMA ×0.4；4 步和 8 步各一套；Euler、shift 12 / 3；模型卡写明不要再叠它的三个成分 | `pruned/minimax_h3_ref2v_turbo_fusion_8step_v1.0_pruned_comfyui.safetensors` 5,220,193,444 字节（sha256 `8208de8c…`）；`…_8step_v1.0_lite_r32_pruned_comfyui` 818,925,468 字节（`425d1c1c…`）；4 步版同样两个（`86449d1d…`、`fc088567…`）。不带 `pruned` 的文件只配不剪枝的底模 | 社区许可 | **试用**：和现在的 8 步 v1.1 同 seed 各出一条再说。它是蒸馏 LoRA，和 Turbo 二选一；成分里有 Larry v4（续接链上纹理 +261% 的那个）→ 不上续接链。`lite r32` 自述保留 98.41% / 97.80% 的谱能量——那是权重上的数，不是画面上的 |
| `lightx2v/Minimax-h3-Turbo` | 文件清单没有变化；skill 默认的 Ref2V 8 步 v1.1 768p（`e56863a7…`）仍是最新的 Ref2V 8 步 | — | 社区许可 | 不变 |
| `DataifyResearch/Minimax-h3_Singularity_V3`（12-20） | 整模：以 Ref2VA 为主干，第 25–49 层换成 FL2VA 的线性层，再加训练（打斗、运镜、表演、HDR 观感） | `pruned` int8 20,967,647,456 字节（`3aa181e6…`）；另有 int8 34.0 GB、bf16 66.3 GB | 社区许可 | **观望**。作者自己的对比（6 组、由一个多模态模型打分）：总分 3.22 对 3.06；动作 +0.58、观感 +0.50、声音 +0.42、贴提示词 +0.25，但**参考一致性 −0.42、时序稳定 −0.33**——短剧最依赖的两项变差了。只考虑用在不靠参考守脸的动作镜头上 |
| `WAS/Minimax-h3_Singularity_v3_lora` | 把上面那个整模相对底模的训练差提取成 LoRA，挂在现有的 int8 Ref2VA 上（只改各层线性层和文本精炼器，`pruned` 与否通用；作者在 Comfy-Org 的 int8 权重上测过，测试配置正是 1344×768、124 帧、lightx2v Ref2V Turbo 8 步 euler） | `minimax_h3_singularity_v3_lora_r16_bf16.safetensors` 155,133,616 字节（`cfbf31d3…`）单独用，强度 1.0；或 `…_b0-24_lora_bf16`（`3fa98888…`）+ `…_refiner_lora_bf16`（`d2e54053…`）一起用 | 社区许可 | **试用（比换整模便宜）**：不是蒸馏 LoRA，可以挂在 Turbo 之后；作者写明「挂了它的 Ref2VA 是带着 V3 训练成果的 Ref2VA，不是 V3 本身」（FL2VA 那部分替换不是低秩的，LoRA 带不走）。同样先看参考一致性 |
| `akatz-ai/MiniMax-H3-Character-Swap-LoRA` V1.5 | 视频换人：照参考视频的动作和时序，把人换成一张人像里的角色 | `h3_character_swap_v1.5.safetensors` 155,110,792 字节（`8f2c3c3e…`） | 社区许可 | **试用**。官方模板已收录（见上）。作者自己测过的配方（模型卡 + 示例工作流）：`ref2va_pruned_int8_convrot` + 本 LoRA 1.0 + **FL2V** 8 步 v1.0 768p 的 Turbo 1.0、8 步、CFG 1、`er_sde` / `normal`、shift 12 / 3；自述「身份、时序、表情、遮挡和切镜仍会漂」。作者自己的工具在导出时保留源视频的原声；官方模板不接原声、声音重新生成 |
| `akatz-ai/MiniMax-H3-Person-Remover-LoRA` | 把画面里的人抹掉（绿色遮罩），需要它的 H3 Relay 2.0 节点和 SAM 3.1、一张干净的首帧 | — | 社区许可 | 跳过：依赖的节点包只在 Linux 上验证过 |
| `ModelsLab/MiniMax-H3-Turbo-RL` | 三个 1.4 GB 的加速 LoRA（`…turbo_v4_rl_s3 / s5 / s6_step33`），没有说明文档 | — | — | 跳过：没有文档 |
| `HyRo34/Minimax-H3-Temporal-Latent-Upscaler` v3、`BobMcoy/MinimaxH3_Temporal_Upscaler4x` | 时间方向的 latent 放大（把快动作的糊解开 / 补帧） | — | **CC BY-NC 4.0** | 跳过：非商用许可，且要 ComfyUI ≥ 0.48 |
| `kentskooking/MiniMax-H3-Motion-LoRAs` | Anim2D Motion V1：给 FL2VA 的二维动画运动 LoRA；在 int8 底模上要用作者自己的旁路加载节点 | — | MIT | 观望：FL2VA 专用，漫剧首帧段可以试 |
| `Comfy-Org/MiniMax-H3` 的 `latent_upscale_models/minimax_h3_latent_upscaler_3d_v1_bf16.safetensors` | 官方仓库里的 latent 放大权重（新模板用的就是它） | 690,592,992 字节（`4f57821f…`） | 社区许可 | 记一笔。文件头核对：和 skill 现在用的 LBH fp16 版（`043e5a48…`）是同一个网络——322 个张量的名字和形状完全相同，只是一个存成 bf16、一个存成 fp16（数值没有逐个比）。`H3 Hires Fix` 的下拉框列的是 `latent_upscale_models/` 下的所有文件，所以它会出现在里面；实际加载没有试过，默认不换 |

## 新的节点包与项目

| 仓库 | 是什么 | 许可 | 判断 |
|------|--------|------|------|
| `WASasquatch/ramp-comfyui`（12-14，要 ComfyUI ≥ 0.35） | **按参考逐个调注意力强度**：`RAMP Reference (H3)` 按标签点名一个参考（`<Picture 1>`、`<Video 2>`、`<Audio 1>`），`strength` 0–16（0 = 当它不存在，1 = 原样，结果逐位相同），另有 `late_strength`、`binding`、`body`（latent / vision / both）、`clip_start` / `clip_end`、`mask`；`Apply RAMP (H3)` 接在模型加载和采样器之间。作者的 4090 上，带锚的一步在 int8 注意力 + Sage 下慢约 25% | MIT | **试用**：正对着「某一张参考压不住 / 压过头」这类问题（比如脸守不住、场景图抢了人物）。0.37.2 满足版本要求；没有执行过 |
| `akatz-ai/h3-relay` 2.0（12-19） | 长视频接力工具，改成建立在核心循环节点上；历史 18 帧、窗口 124 | — | 不变：作者只在 Linux + 4090 上验证过，Windows 未验证 |
| `yaoliliu/BetterRef` | 给原生 H3-Image 的参考图加角色遮罩 | Apache-2.0 | 跳过：要 0.45 起的出图节点 |
| `alisson-anjos/ComfyUI-H3-Text-Encoders` | 用适配器让更小的语言模型顶替 H3 的 32B 文本编码器（自述余弦相似度约 98%） | GPL-3.0 | 跳过：条件有损，而 4090 上文本编码每个提示词只做一次，省不了多少 |
| `javawock7618/ComfyUI-H3-Context-Chain`、`-H3-Edit`、`-H3-Refiner`、`-H3-Bridge`、`-jvXnodes` | 一组大而全的界面节点：逐窗接续的长视频、SAM 3.1 遮罩编辑、脸和手的局部精修（去噪 0.20 / 0.22）、A→B 过渡 / 延长 / 重拍。两条可借鉴的经验：低去噪的那几遍把 `shift_video` 压到 ≤ 5.0 以免暗场出颗粒；长镜头先整段出一遍、再分窗精修（约 15 s 以内） | GPL-3.0 | 观望：单个节点包办一切，不适合脚本驱动；经验只记在这里，没有验证 |
| `Alex240z/ComfyUI-H3-ReTime` | 改片段的时间节奏 | — | 只记一笔 |
| `Ercelcan/Comfyui-H3Anim` | 用 H3 出游戏精灵图序列 | — | 与短剧无关 |
| `knoic/ComfyUI-H3-MaskAcceleration` | 只在遮罩区域内计算以加速局部重画 | 无许可证 | 跳过 |
| `LucianoCirino/h3-side-by-side-chain` | 并排对比链 | 无许可证 | 跳过 |
| `QuantFunc/ComfyUI-QuantFunc` | 闭源推理引擎，7 天试用 | 闭源 | 跳过 |
| `roangws/local-ai-video-gpu-benchmark` | 多种显卡上的本地视频模型基准（含 H3 的 24 GB / 32 GB / 48 GB / 96 GB 数据） | — | 数据已进基准表 |
| `kijai/ComfyUI-KJNodes` 1.5.6 | 只新增一个和 H3 无关的节点 | — | 不变；Sage 两节点照旧 |

另有几个成人内容方向的模型合并，不在本流程范围内，没有读。

## 一个月里没有变化的

`MiniMax-AI/MiniMax-H3`、`MiniMax-AI/awesome-minimax-h3-integration`（除新增条目外）、`ModelTC/Minimax-H3-Turbo`、`tazmannner/ComfyUI-H3-ResCascade`、`LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler`、`nkxx188/ComfyUI-MiniMaxH3-Easy`、`seesee75-commits/ComfyUI-MiniMaxH3-Director`、`HM-RunningHub/ComfyUI_RH_MinMaxH3`。

没有读的（判断价值低）：VideoHelperSuite 的一次安全加固提交。

**补读：官方 i2v / t2v 模板的新旧两版**（逐个控件对比）。新增的和 r2v 模板是同一套：放大开关（`SplitSigmas` 在第 4 步切开、倍数 1.5、`MiniMaxH3LatentUpscaleWithModel` 分块 1536）和 `MiniMaxH3ContextWindows`（124 / 39 / pyramid）；`CreateVideo` 多了三个色彩相关的控件。底模、Turbo LoRA、步数、采样器、调度器、shift 都没有动（i2v 模板里只有随机种子的界面默认从 fixed 改成 randomize）——附带的 `h3_fl2va*` 工作流不需要跟着改。

**补读：ACE Music v1 Flash**（`ACE-Music/ACE-Music-V1-Flash`，代码 Apache-2.0；和 skill 的配乐一步有关）。ComfyUI 0.49.0 起核心自带三个节点（`AceMusicFlashGenerateABC`、`TextEncodeAceMusicFlash`、`EmptyAceMusicFlashLatentAudio`；逐 tag 看 `comfy_extras/nodes_ace.py`，0.48.0 没有）和模板 `audio_ace_music_flash`（另有翻唱版和接 YuE2 的版本）；一个 6.92 GB 的 checkpoint（`Comfy-Org/ACE-Music-V1-Flash`）；一条最长 600 s、48 kHz 立体声、30 种语言，歌词留空 = 纯器乐；模板说明写明不支持参考音频、音色翻唱、局部重画。权重按 ACE Music v1 Flash Community License 发布（读了 HF 上的全文）：允许商用，年总收入超过 50 万美元要另谈授权，对产出不主张权利、成片不要求署名，可接受使用政策禁止模仿真实歌手。**去向**：`audio-and-post.md` §2 记成「升级之后的另一个选择」；0.37.2 上没有这些节点，附带的配乐工作流仍然是 ACE-Step 1.5。作者自己的评测分数没有采用。

## 这一轮脚本里加了什么

| 改动 | 为什么 | 怎么验证的 |
|------|--------|------------|
| `comfy_submit.py`、`check_setup.py` 的所有请求走 `/api/...`；`--server` 末尾带 `/` 或 `/api` 都认 | 0.50.0 起不带前缀的地址被弃用 | 源码核对（0.37.2 每个接口都注册在 `/api` 下）；自检里的替身服务器只应答 `/api/...`，整套提交流程在它上面走通；把前缀去掉重跑，这一项如期失败 |
| `comfy_submit.py --lora 文件名[:强度]`（可重复） | 附带的工作流只有 Turbo 一个 LoRA 位，风格 / 角色 LoRA 和这个月的 Singularity 提取版没法用脚本加 | 自检：新节点接在底模加载节点之后，原来读底模的三处都改读它；Turbo 关掉时它还在；强度之和超过 1.3、又挂了一个蒸馏 LoRA 时各有一条 advice。没有在真实服务器上执行 |
| 预览认得 Turbo Fusion：`pruned` 底模配了不带 `pruned` 的文件（或反过来）会指出；不再把它误报成「544p 档的 LoRA」 | 文件名里没有 `768p`，原来的判断会误报；配错时 51 个模块被跳过 | 文件头核对 + 自检三例 |
| `--set` 能写选项带出来的输入（`92.format.codec.encoding.crf`）；连着服务器时预检按节点定义检查这类输入：选项值写错、带出来的必填项没给、写了没人读的名字 | 这类输入写错时 ComfyUI 不报错：值写错 → 整个子选项悄悄退回 `auto`；名字没人读 → 直接丢掉 | **执行了源码**：把 0.37.2 的 `comfy_api/latest/_io.py` 单独加载，对 `SaveVideo` 的定义跑了它自己的展开函数（`get_finalized_class_inputs` / `build_nested_inputs`），六种写法各看了服务器会读哪些输入、节点最后拿到什么；0.50.0 的同一段代码结果相同（只多一个 `mov` 容器）。自检里替身服务器报的 `SaveVideo` 定义和这段代码产出的逐项相同 |
| `comfy_submit.py --crf N`：把保存节点设成 H.264 重编码、质量 N（默认不设 = 原来的行为） | 0.37.2 默认按 CRF 23 存片段 | 上一行的展开结果：节点拿到 `{'codec': 'h264', 'encoding': {'encoding': 're-encode', 'crf': 16}}`；另用本机的 PyAV 照 0.37.2 的写法编码同一组帧：不传质量参数与 CRF 23 的文件一样大，`"16.0"` 这种写法编码器接受、文件明显变大。**真实的 ComfyUI 上没有写出过文件**，所以默认不开，首次上机清单加了第 2a 项让用户先用无模型的连通测试试一次 |

## 当天补查：独立测试带出来的七个问题

第 17 轮独立测试（`skills/minimax-h3-comfyui-short-drama/evals/results/iteration-17-mid-production-questions.md`）问了七件用户做到一半会问的事，其中几件 skill 里答不上来。下面是为了把它们答准，当天又去一手来源查到的东西。

### 0.37.2 升到 0.50.0，附带的工作流会不会坏（源码核对）

做法：两棵完整的源码树（tag `v0.37.2`、`v0.50.0`），把声明每个节点的那个类从源码里切出来，分「输入输出声明」和「整个类」两层按文本比。附带的 19 个工作流一共用到 46 种节点，6 种来自节点包（`H3HiresFix`、`H3LatentUpscaleLBH`、`MMH3SplitUpscale`、`MMH3TemporalSplitParamsV10`、`MiniMaxH3MemoryEfficientSageAttentionPatch`、`PathchSageAttentionKJ`），40 种是核心节点。

| 层 | 结果 |
|----|------|
| 40 种核心节点的输入声明 | 34 种一字不差。6 种只增不减：`CLIPLoader`（`type` 的选项变多）、`VAELoader`（多了 `taeqi2_1`）、`CreateVideo`（多了可选的 `chroma_subsampling` 等）、`SaveVideo`（多了 `prores` 编码和 `mov` 容器）、`SaveImageAdvanced`（多了可选的 `channels`；EXR 的位深多了 16 位浮点并成为默认；多了 `linear ACEScg`）、`FluxKontextMultiReferenceLatentMethod`（多两个选项）。工作流里填的值（`minimax` / `lumina2` / `qwen_image`、`format auto`、`codec auto`、`png` / `8-bit` / `sRGB`、`index_timestep_zero`、fps 24）在 0.50.0 里都还是合法值 |
| 整个类的文本 | 40 种里 8 种不同（上面 6 种，加 `ConditioningZeroOut`、`EmptyAceStep1.5LatentAudio`）；H3 的几个节点类、采样器节点、`UNETLoader`、`LoraLoaderModelOnly` 一字不差 |
| 节点底下的代码 | 改动大：`comfy/ldm/minimax/model.py` 784 → 918 行（404 行不同）、`vae.py` 805 → 1057 行（410 行）、`text_encoders/minimax.py` 91 行不同、`comfy_extras/nodes_minimax_h3.py` 631 → 837 行、`samplers.py` 36、`k_diffusion/sampling.py` 46、`model_patcher.py` 175、`model_management.py` 335、`sd.py` 292、`ops.py` 528；`audio_vae.py`、`sample.py`、`nodes_custom_sampler.py` 没变 |

所以结论分两半：**接口上**附带的工作流在 0.50.0 上按理能通过校验（没有在真实的 0.50 上跑过）；**结果上**同一个 seed 跨版本不保证出同一个画面。留下的 latent 仍然是有效的数据。脚本现在在片段记录的版本和服务器版本不同时多打一句 Note。

### 脚本调用的八个接口（源码核对）

把 `server.py` 里每个接口的处理函数从两棵源码树里切出来按文本比：`GET /system_stats`、`GET /object_info`、`GET /queue`、`GET /history/{prompt_id}`、`POST /free` 一字不差。有改动的三个：`POST /prompt` 多了工作流元数据的处理和一处「无界面使用」的标记，返回的仍是 `prompt_id` / `number` / `node_errors`；`POST /upload/image` 的返回在原来的 `name` / `subfolder` / `type` 之外多了一个 `asset` 字段；`GET /view` 只在按哈希取文件的分支里多了一个判断。脚本发送和读取的字段都在。`SaveVideo` 的嵌套输入（`format` → `codec` → `encoding` → `crf`）名字和范围没变，界面默认值 23 → 18；`comfy_api/latest/_io.py` 里解析嵌套输入的 `DynamicCombo` 没有改动（新增的是另一种 `DynamicGroup`）。

### 三个节点包在 0.50.0 上（源码核对，没有运行）

做法：取三个包当天最新的代码，用 `ast` 把每个文件里引用的 ComfyUI 模块、函数、类列出来，到 v0.37.2 和 v0.50.0 两棵源码树里逐个找；被调用的函数和类再比参数表。

| 包 | 版本 | 引用的 ComfyUI 名字 | 结果 |
|----|------|---------------------|------|
| `tazmannner/ComfyUI-H3-ResCascade` | 0.1.1，提交 `7d744ca`（2026-10-24） | 23 个（`comfy.sample.prepare_noise`、`comfy.samplers.beta_scheduler` / `sampler_object`、`Guider_Basic`、`latent_preview.prepare_callback`、`NestedTensor`、`CallbacksMP.ON_PREPARE_STATE` 等） | 两个版本里都在，参数表相同。`H3HiresFix` 认的条件字段 `minimax_keyframes` / `minimax_refs`：名字相同，核心里构造首尾帧条目的那段代码两版一字不差 |
| `LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler` | 提交 `f34cadb`（2026-11-10） | 61 个（`comfy.samplers.CFGGuider`、`comfy.sample.fix_empty_latent_channels`、`unload_model_and_clones`、`comfy.ldm.minimax.model.FRAME_PER_TOKEN` / `FRAME_RESCALE`、V3 节点接口 `comfy_api.latest.io` 的十几个类型） | 都在，参数表相同，两个常量的值相同 |
| `kijai/ComfyUI-KJNodes` | 1.5.6，提交 `01cec8f`（2026-12-15） | 整个包 318 个 | 用到的两个节点：`PathchSageAttentionKJ` 写的是 `transformer_options["optimized_attention_override"]`，两个版本的 `wrap_attn` 都先看这个口（0.50.0 新增的 `preferred_attention` 在调用替换函数之前就从参数里取走了）；`MiniMaxH3MemoryEfficientSageAttentionPatch` 把 `diffusion_model.blocks[i].attn.forward` 换成自己的实现，它用到的 `qkv_proj` / `q_norm` / `k_norm` / `out_proj` / `heads` / `head_dim` 和 `forward(x, rope_freqs, transformer_options)` 在 0.50.0 的 `Attention` 类里都没变，`comfy.quant_ops.ck.rms_rope_split_half_` 两版都在用。包里别的节点有两处只在一个版本里有的名字：`model_management.is_directml_enabled`（0.50.0 里没有了，只有 RifleX 的一个函数用）、`MiniMaxH3ImageConditioning`（0.37.2 里没有，在函数内部才导入，注释写着「旧版 ComfyUI 没有」）——都不在加载路径上，也不是本 skill 用的节点 |

附带核对：ComfyUI 自己钉的 comfy-kitchen 版本，0.37.2 是 0.2.35，0.50.0 是 0.2.45；PyAV 的下限从 17.0.0 提到 17.1.0。

这份核对的边界：只看了「名字在不在、参数表一不一样」。函数内部的行为变了（比如显存管理）、节点包读对象上更深的属性，这样的差别看不出来；所以结论只是「按源码看加载和调用不该报错」，速度和画面要在真实的 0.50 上验收。

### Windows 便携包（源码核对）

- `.github/workflows/release-stable-all.yml`：两个版本的默认 NVIDIA 包都是 `cu130`、Python 3.13.14；PyTorch 没有钉版本，是打包当时那个索引里最新的——所以两份便携包里的 PyTorch 不一定相同，SageAttention 的 wheel 要按各自的重新挑。
- `.ci/windows_nvidia_base_files/run_nvidia_gpu.bat`（两版相同）：第一行 `.\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build`，后面是一行 `echo` 和 `pause`——启动参数接在第一行末尾。
- `extra_model_paths.yaml`：`main.py` 读的是和它同一个文件夹里的这个文件；示例文件两版相同；`comfyui:` 一节用 `base_path` 加各类模型的子目录；读到时日志打印 `Adding extra search path <类别> <路径>`。示例里有 `custom_nodes:` 一行，两份安装共用模型时不应该照抄。
- `comfy/cli_args.py`（0.37.2）：`--vram-headroom` 的说明是「DynamicVRAM 在默认之上额外保持空闲的显存（GB），连别的程序占的也算」；`--reserve-vram`、`--disable-dynamic-vram`、`--fast-disk` / `--disable-fast-disk` 都在。启动日志里 `DynamicVRAM support detected and enabled` 表示这条加载路径开着。

### 照视频换人（模型卡、作者的仓库）

- `akatz-ai/MiniMax-H3-Character-Swap-LoRA`（HF，2026-12-17 更新）：许可是 MiniMax H3 社区许可（`license: other`，仓库里带 `LICENSE` 和 `NOTICE`）；`versions.json` 推荐 V1.5（`h3_character_swap_v1.5.safetensors`，155,110,792 字节，sha256 `8f2c3c3e…`），V1 是 `h3_character_swap_pro4500_1000.safetensors`。模型卡的用法：参考视频作 `<Video 1>`、人像作 `<Picture 1>`，「描述要换的人和参考身份」，从一个 24 fps 的短的连续镜头开始；例句 `Replace the selected person in <Video 1> with the character in <Picture 1>. Keep the reference character's face, hair and clothing. Follow the source performance's pose, gaze, expression and movement. Preserve the scene and the other people.`；作者测过的配方是 Ref2VA int8 + 本 LoRA 1.0 + `minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16` 1.0、8 步、CFG 1、`er_sde` / `normal`。局限的原话：身份、源时序、表情、遮挡和切镜仍会漂；工具导出时保留源视频的原声，「这是应用的功能，不能说明 LoRA 能准确重现声音或口型是准的」。
- 仓库里的示例工作流 `examples/H3-Character-Swap-Relay-V2.api.json`：45 个节点。核心节点有 `SAM3_Detect` / `SAM3_VideoTrack` / `SAM3_TrackToMask`、`StartLoop` / `EndLoop`、`MiniMaxH3ReferenceToVideo`、`MiniMaxH3AddGuide`、`MiniMaxH3SigmaShift`（12 / 3）、`ModelAttentionBackend`、`SelectCLIPDevice` 等，0.37.2 的源码里都有；另有 12 种 `H3Relay*` 节点来自作者的节点包。提示词写的是 `Replace the selected person with the reference character. Preserve source performance, scene and audio timing.`，`ref_image_size` 是 `match`。
- `akatz-ai/h3-relay` 2.0.4（提交 `8ff1f13`，2026-12-19）：`pyproject.toml` 写 `requires-comfyui >=0.37.0`，平台分类只有 Linux，依赖只有 `av>=17`。README 写明验证环境是 ComfyUI 提交 `79be670e`（2026-09-25，在 0.37.2 和 0.38.0 两个发布之间）、前端 1.53.6、Linux、RTX 4090；24 GB 上「全部常驻显存放不下」，要用包里的两个节点（Text Stage Memory、Sampling Workspace）按正常卸载才跑得完。换人工作流另要 SAM 3.1（`Comfy-Org/sam3.1` → `checkpoints/sam3.1_multiplex_fp16.safetensors`）。Windows：验证记录里只有在 Wine 下试安装和源视频预处理的一段，没有在 Windows 上跑模型。**在 0.37.2 上的一处硬伤（源码核对）**：`h3_relay/toolkit.py` 的 `H3RelayApplyHistory.apply` 在 `history_frames >= 18` 且接了音频时执行 `import comfy.audio`、调用 `comfy.audio.resample`；`comfy/audio.py` 是提交 `b16023b0`（2026-09-21，「Remove torchaudio dependency」）加进主线的，tag `v0.37.2` 里没有这个文件（作者验证用的 `79be670e` 和 `v0.38.0` 里有）。作者的换人工作流（`H3RelayWindowPlan`：`window_frames 124`、`history_frames 18`；`H3RelayWindowInputs`：`history_audio_mode source`）从第二个窗口起就走这一步，所以 0.37.2 上源视频超过 124 帧会报 `ModuleNotFoundError`；只有一个窗口时历史是 0，不走。包里其余引用的 ComfyUI 名字（173 个）在 0.37.2 里都找得到。
- 官方模板 `video_minimax_h3_character_swap`（上面「ComfyUI 核心」一节已记）用到 `MiniMaxH3ContextWindows` 和 `MiniMaxH3LatentUpscaleWithModel`，0.37.2 打不开。
- 替代路线 `Comfy-Org/Wan-Animate-2`（HF，Apache-2.0，2026-09-23 更新）：官方模板 `video_wan_animate2`（GitHub `Comfy-Org/workflow_templates` 主分支）加载五个文件——`diffusion_models/wan_animate_2_int8_convrot.safetensors`（16,653,175,528 字节，sha256 `0580ecdd…`）、`loras/lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors`（738,005,744，`85c4a61c…`）、`text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors`（6,735,906,897，`c3355d30…`）、`clip_vision/clip_vision_h.safetensors`（1,264,219,396，`64a7ef76…`）、`vae/Wan2_1_VAE_bf16.safetensors`（253,806,278，`1ab9a32c…`）。模板有 34 种节点，除了前端自己的 `MarkdownNote`，其余 33 种在 0.37.2 的源码里都找得到（只查了类在不在，没有比输入）。
- 竖屏源配 16:9 画布：模型卡、作者的说明、官方模板都没有提；官方模板和作者的工具都是画布照源视频设。

### 顺手验证的几条命令

- 手机视频截段并转 24 fps：`-frames:v 124 -shortest` 出来正好 124 帧、音频同长；`-t 5.167` 写在 `-i` 前面出来是 125 帧，写在后面是 124 帧（复测时发现上一版只写了前一种）。源从开始秒往后不够长时不报错、只给得少：只剩 7.9 s 的源要 192 帧，出来 189 帧，退出码 0。
- 竖屏裁成 1344×768：`crop=iw:trunc(iw*768/1344/2)*2:0:<y>,scale=1344:768`，1080×1920 的画面留下 616 像素高。
- `export_capcut_draft.py --name <另一个名字>` 导出第二份草稿，第一份逐字节不变；`edit/<集>.exports.json` 每种出口只记最后一次。

### 这一轮脚本里又改了什么

见 `evals/results/iteration-17-mid-production-questions.md`。和上游有关的两条：预览认得「FL2V 的 Turbo 挂在 Ref2VA 上」是换人 LoRA 作者的配对，不再建议把 shift 改成 6 / 3；片段记录的 ComfyUI 版本和服务器不同时预览会说明。

### 复测补查（第 18 轮，同一天）

复测的人指出「照视频换人」最要紧的一步没有可用的文件。回头把模型卡仓库的 `examples/` 目录整个列了一遍（HF 的文件列表接口，仓库提交 `2bc2ba34`，2026-12-17）：六个文件，上一轮只读了其中 Relay V2 的那一份。

- **`examples/H3 Character Swap v1 Ref2VA.json`**（53,801 字节；模型卡里叫「V1 native workflow」）：界面格式，32 个节点——4 个 `MarkdownNote` 加 24 种后端节点共 28 个，**全部是 ComfyUI 自带的**。它是官方 Ref2VA 模板（文件里记着上游模板的提交 `fc427f00`，节点编号也和官方模板一样：`127` 底模、`123` 采样器、`124` 调度、`136` 参考节点、`145` / `146` Turbo 及其开关、`92` 存盘）加三样：`139 LoadVideo` → `148 GetVideoComponents` → `136` 的 `ref_videos.ref_video_0`；`147 LoraLoaderModelOnly` 挂 V1 的 `h3_character_swap_pro4500_1000.safetensors` 1.0；`138` 里的换人提示词。存的设置：20 步、`res_multistep` / `simple`、Turbo 关（`145` 旁路）、`Resolution Selector` 16:9 0.4 MP 倍数 32（= 864×480）、时长 5 s（算式节点进到 124 帧）、`ref_image_size` `match`、seed 904234 固定、`SaveVideo` 前缀 `video/H3_Character_Swap_v1`、format / codec 都是 `auto`。源视频的声音没有接（`148` 的 audio 输出空着）。
- 文件里作者的说明（节点 `149`）：「执行用的节点都是 ComfyUI 自带的，不需要节点包，在 ComfyUI 0.37.0 上验证过」；加载节点不转帧率；0.98 MP 是 1344×768；「不保证 24 GB 都放得下」；V1 在时序、表情和硬切上会漂；H3 照样生成声音，要保住原声得事后混回去。
- **按 0.37.2 的源码核对**（没有运行）：24 种节点的类都在；每个节点接线和控件用到的输入名都在对应的类定义里（`MiniMaxH3ReferenceToVideo` 的 `ref_images` / `ref_videos` / `ref_video_audios` / `ref_audios` 四组、`ComfyMathExpression` 的 `values.a`、`ComfySwitchNode` 的 `switch` / `on_false` / `on_true`、`CreateVideo` 的位深和色彩空间、`GetVideoComponents` 的五个输出）；算式里用的 `max` / `round` / `%` 在 0.37.2 的函数表里；`Resolution Selector` 的算法是 `round(比例 × sqrt(MP × 1024² / (宽比 × 高比)) / 倍数) × 倍数`——0.4 给 864×480，0.98 给 1344×768（竖屏 768×1344），1.0 给 1376×768。
- **`examples/akatz-labs-character-swap-turbo8-adaptive-window.json`**（V1 的另一份）：20 个节点，用到 `H3RelayWindowedEdit`、`LabsH3PrepareVideo`——要作者的节点包，不是自带节点的那一类。
- `versions.json`：V1.5 是推荐版本；V1 的文件 155,110,320 字节、sha256 `4b2a3f42…`。模型卡写明示例和展示都是 **V1 的结果和工作流**，「保留作参考，不代表 V1.5」；V1.5 的用法只写了「挂在只加载模型的 LoRA 节点上、强度 1.0」。
- 结论写进了 `beyond-h3.md` §0b：0.37.2 上先走这份 V1 工作流（多下的只有 155 MB 的 LoRA），不用手工搭图。

另外三条源码事实：

- **0.37.2 默认不写日志文件**。`main.py` 把 `--verbose` 给的 `(级别, 文件)` 传给 `setup_logger`，没给文件时列表是空的，一个文件处理器都不建；进度条是直接写到标准错误的，只进内存里最近 300 条的缓冲（`/internal/logs/raw`），不进 `--verbose <级别> <文件>` 建的日志。所以「昨晚哪一步停了多久」事后只能从片段的 `run.json`（总用时）推，或者当时另开窗口用 `nvidia-smi … -l 5 > 文件` 记。
- **0.50.0 的便携包文件名**：`.github/workflows/stable-release.yml` 打出来的是 `ComfyUI_windows_portable_<rel_name><rel_extra_name>.7z`，默认的 NVIDIA 包（cu130、Python 3.13）就是 `ComfyUI_windows_portable_nvidia.7z`，传到对应 tag 的 release 上；另有 `_cu126`（Python 3.12）和 `_arm64`。Release 页面本身没有打开过。
- **0.37.2 的 `SaveVideo` 在界面上怎么选到 CRF**：`format`（auto / mp4 / mkv / webm）→ `codec`（auto / h264 / av1）→ 选 h264 才有 `encoding`（界面名 encoding mode：auto / re-encode）→ 选 re-encode 才有 `crf`（默认 23）。`comfy_submit.py --crf` 写的就是这三层。

这一轮脚本的改动见 `evals/results/iteration-18-retest-seven-questions.md`。

## 等测试环境的事项

下面四件都要一台真实的 ComfyUI 0.37.2 才能做完；在那之前 skill 的默认行为没有变（新加的选项不写就不生效）。

1. **`/api` 前缀的真实复验**。现在的依据是 0.37.2 源码里的路由注册，加上自检里的替身服务器；没有再对着真实的 0.37.2 跑一遍连通测试。
2. **`--crf` 在真实服务器上写一次文件**，然后决定精修工作流要不要默认就按 CRF 16 保存（和装配时 `mix_episode.py` 用的一致）。现在它是可选项：键名和取值用 0.37.2 自己的代码展开过、编码器选项用 PyAV 试过，缺的只是真实服务器上从提交到出文件的这一遍。
3. **视频换人的附带工作流**（Ref2VA + 参考视频 + 换人 LoRA，只用核心节点）。底子就是作者那份 V1 工作流——节点编号和附带的草稿工作流是同一套；要做的是导出成 API 格式、让 `comfy_submit.py --media` 接受一条参考视频，并在真实服务器上跑通。在那之前，文档让用户在界面里直接用作者的文件。
4. **第八次独立测试**（中断后续做的场景），以及这一轮所有脚本改动在真实服务器上的回归。
