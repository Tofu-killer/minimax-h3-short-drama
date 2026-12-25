# 症状 → 原因 → 修法（禁忌清单）

> 综合：本仓库 `docs/reviews/ep01_test`（真实成片评审）、`docs/11-acceleration.md`（4090 / 4060Ti 实测）、MiniMax 官方生态索引、GitHub 各节点 README 的 Known issues。精读报告见 `docs/13-github-survey/`。

## A. 画质 / 速度

| 症状 | 最常见原因 | 修法 |
|------|-----------|------|
| 控制台刷 51 行 `ERROR lora diffusion_model.blocks.N.adaln_proj.linear.weight shape '[96768, 8]' is invalid for input of size 260112384`（最后一行是 `final_layer`；任务照常跑完，不会中断） | FL2V 8 步 **v1.2** 的 LoRA 挂在了 `pruned` 底模上：它多改的 51 个时间调制层在 `pruned` 底模里是另一种存法，被逐个跳过，只有 208 个模块生效 | 换成 `minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16` + shift 6 / 3（附带的 `h3_fl2va*.api.json`）；正常时控制台是一行 `… 208 patches attached`、没有 `ERROR lora` |
| 同样的 51 行 `ERROR lora … adaln_proj …`，挂的是 Turbo Fusion | 用了不带 `pruned` 的那套 Fusion 文件：它的时间调制层是按完整底模存的，`pruned` 底模上对不上，被逐个跳过 | 换成仓库 `pruned/` 目录里同名、以 `_pruned_comfyui` 结尾的文件（`local-stack-and-acceleration.md` §2）；`comfy_submit.py` 的预览会提前指出这种配错 |
| 片段放大或调色之后有压缩痕迹：暗部渐变出色带、颗粒糊成块、细纹理发虚（ComfyUI 里的预览就是这个文件，所以在界面上看不出差别） | ComfyUI 0.37.2 的 `SaveVideo` 在 `auto` 下用编码器自己的默认质量（H.264 CRF 23）；0.39.0 起默认才是 18。成片阶段 `mix_episode.py` 用的是 CRF 16，损失出在片段这一步 | 要进成片的片段提交时加 `--crf 16`（`comfy_submit.py`；文件会变大——按 H.264 的一般规律是两三倍，颗粒重的画面更多，没有在 H3 的片段上量过）；已经出好的片段不用重采：精修从留下的 latent 起步（`quality-pipeline.md` §2），不经过这个 mp4 |
| 背景横向拖影、颗粒 | 4 步 Turbo + 大动态；544p LoRA 跑 768p；shift 和 LoRA 的版本不配（FL2V v1.0 的 768p 版要 6/3，v1.2 和 Ref2V 用默认的 12/3） | 改 8 步 `_768p_` 版 LoRA，shift 按 `comfyui-nodes.md` §1 的版本表；`comfy_submit.py` 的预览会指出不配的情况；大动态镜头拆短 |
| 皮肤塑料/油腻、笑容夸张 | 步数 > 8 或 LoRA 强度 > 1；Ref2VA 多参考；表情词抽象 | 强度 0.8–0.95；表情写具体（`confident half-smile, lips closed`）；二采去油或 Ref-Patch |
| 双眼发光、面部变形 | 多参考图职责冲突；参考图小脸；长段 15 s | 一职责一图；脸占画面 ≥ 1/3 的正面图；段压到 ≤ 10 s |
| 文字乱码、手嘴变形 | 开了 TE-Speed / 缓存类加速 + 8 步 Turbo + int8 | 关掉缓存类；只保留 Sage + 一个蒸馏 LoRA |
| 4090 比别人 5070 慢 | 对方 544p/480p + 4 步；你 1344×768 + 20 步 CFG 分支；Windows CUDA 系统内存回退；没开 Sage | 同口径比较；关掉 CUDA sysmem fallback；Sage；草稿档降到 864×480 |
| 第一步极慢（>10 分钟） | SageAttention 与 `MiniMaxLowVRAMAttention` 同开 | 二选一，旁路（Ctrl+B）另一个，不要删节点 |
| 第二次同参数秒出 | ComfyUI 结果缓存命中 | 抽卡必须换 seed；计时用 seed+1 |
| 冷启动 8–14 分钟 | JIT 编译 + 34 GB 载入 | 第 2 条起才算速度；保持 ComfyUI 常驻 |
| OOM / 系统内存爆 | 不剪枝 int8 + 32B nvfp4 TE 同驻；`MAX_PINNED_MEMORY` 吃掉 40% RAM | 用 pruned_int8；`--disable-pinned-memory`；TE 用后卸载 |
| 音频破损、对白含糊 | 4 步 Turbo 预览版 LoRA；台词超预算 | 8 步 v1.x；台词预算 (段长−2)×4.5 |
| 挂了参考图 / 音色，脸或嗓音还是守不住 | 蒸馏 LoRA 本身会削弱参考的约束——ComfyUI 官方 H3 教程的原话：Turbo「faster, weaker reference/audio」，参考必须守住时建议 20–25 步 | 先确认参考真的接上了（`vae` / `audio_vae`、预览里的接线表）；再把这一段改成不挂 Turbo 的 20–25 步重出（新片段，要重新选片）；风格 LoRA 和参考抢控制权，要守参考时强度降到 0.5 左右（同一页） |

## B. 内容 / 逻辑

| 症状 | 原因 | 修法 |
|------|------|------|
| 道具是虚构的（例：保险柜里的红色物品） | 请求里没有道具参考图，只有人物与场景 | 道具目录化、绑定进 `prop_ids`、`the exact item shown in <Picture N>` + `no other item is substituted` |
| 角色换装、长出喷气背包 | 该段没带该角色的服装参考；否定句被渲染 | 每段都带角色 2 图；正向锁定（`his back is bare except…`） |
| 角色瞬移 / 消失 / 多出一个人 | 多人镜头未写明每人位置与动作；`continuity` 为空 | 每人每镜都写位置/姿态；`end_state`→下一段开场；群像先写人数 |
| 台词复读两遍 | 台词写了两处（动作句 + 对白句）；无 (S1) | 只写一次 `<Subject 1> (S1) says softly, <d>…</d>`（六段式；三段式是 `The woman … (S1) says: <d>…</d>`） |
| 错人张嘴 | 一镜两人开口；听者没写闭嘴 | 一镜一人；`listens with mouth closed`。官方提示词指南承认多说话人加音色参考时会分错人：台词要挂在看得见的动作上而不是只靠时间码；还分错，就把每个人的那句话在外面单独做成音频，用 `fully_copy` / `partially_copy` 引用（`audio-and-post.md` 的先音后画链路） |
| 字幕重复/乱码 | 让模型画字幕 | 后期烧录 |
| 画幅不对 | 把 16:9 写进文字 | 用节点/参数设定宽高 |
| 跨段空间不连续、背景人物移位 | 用「continue the previous video」做续写 | 默认硬切 + 文字交接（`observe_take.py` + `"@observed"`）；同机位连续动作才用尾帧作 `first_frame`（`ref2va`，同时带角色参考）、latent 续接节点（Motion-Context 类）或 FL2VA 2–4 s 转场段 |
| 拼接处闪帧 | 边界帧重复 / 不同编码参数 concat | 统一转码后 concat；检查首尾重复帧 |

## B2. 性能悬崖与隐性错误

| 症状 | 原因 | 修法 |
|------|------|------|
| 某几步突然慢 3–17× | 4090 单段 > 328 帧（345 帧触发） | 段长 ≤ 328 帧；1280 宽改 1216 |
| 某一步突然停几分钟又自己恢复：GPU 占用 100%、功耗只有约 100 W，任务管理器的「共享 GPU 内存」多出几百 MB | Windows 上显存刚好占满时 DynamicVRAM 的停顿（`WASasquatch/ramp-comfyui` 作者在 4090 上的记录：一次 4 分钟，一次 18 分钟） | 启动 ComfyUI 时加 `--vram-headroom 1`（他四次里四次没再出现；`--reserve-vram` 不管用）。本流程没有复现过，试完把结果记进 `logs/machine-notes.md` |
| 给 `SaveVideo` 设了 CRF，文件大小没变 | 只写了 `format.codec.encoding.crf`，没有同时把 `format.codec` 设成 `h264`、`format.codec.encoding` 设成 `re-encode`：服务器只读「选项带出来的」那几个输入，其余不报错直接丢掉 | 用 `--crf N`（三项一起设）；自己用 `--set` 写时，连着服务器的预检会报 `… is read by nothing` |
| VAE 解码出格子 | tile > 256 | 保持 256 |
| 右 / 下边缘色条 | 二采 latent 宽高为奇数 | 像素 32 倍数且 latent 偶数 |
| 重噪二采花屏 | stock `AddNoise` 对 CONST 流二次缩放 | rockerBOO `MiniMaxH3AddNoise` |
| 换了一个更小的视频 VAE 之后画面全花，控制台有 `Missing weight for layer decoder.transformer_blocks.NN…` / `Missing VAE keys`，或 `No VAE weights detected, VAE not initalized` | 轻量解码器（Sol-H3-VAE、LynnReal light VAE、LightVAE Lite）要更新的 ComfyUI：0.37.2–0.38.2 把解码器写死成 36 层，层数少的文件缺的层是随机值；Sol 的结构 0.44.0 起才支持 | 0.37.2 上用官方的 `minimax_h3_video_vae_int8_convrot.safetensors`；想用轻量解码器先升级（各自的最低版本见 `local-stack-and-acceleration.md` §2「更快的视频解码」） |
| LoRA 好像没生效 | 日志无 `… 208 patches attached.`（这一行只在默认的 DynamicVRAM 加载路径下有；带 `--disable-dynamic-vram` / `--highvram` / `--gpu-only` 启动的没有，那时看有没有 `ERROR lora`） | 检查加载顺序 / 文件；预览里 LoRA 文件名和开关对不对 |
| 画质微糊、偏噪 | int8 底模上把 LoRA 反量化合并 | 运行时分支 / bypass |
| 采样中途卡 18–43 s | 轮询 HTTP | 轮询间隔 ≥ 20 s |
| 同配置越跑越慢（1.8×） | CUDA 崩溃前兆 | 重启 ComfyUI |

## C. 组合禁忌（不要同时做）

- 两个蒸馏 LoRA（Turbo + PDD / FastH3 / Hyperflow / DMAD）叠加 → 过蒸馏。Turbo Fusion 本身是 lightx2v Turbo + Pika Flex + Larry v4 合并出来的，再叠其中任何一个也算。
- VDN / PDD 的量化权重 + 另一个加速 LoRA → 这些权重已折叠蒸馏。
- SageAttention + `MiniMaxLowVRAMAttention`。
- 原生 `ModelAttentionBackend(comfy kitchen)` + FeiHou 流式块模式。
- 精修档开 Spectrum / BlockSparse / FirstBlockCache / ForecastCache / TE-Speed 等有损加速；两种跳步缓存同开。
- 一个镜头内多个运镜；一个镜头内两人说话；一段内给角色换装。
- Image-VAE（单帧图专用）用于视频解码。
- 删除节点来「关掉」功能（后面想用找不回）→ 用旁路 / Fast Groups Bypasser。
