# LoRA：风格 / 角色 / 三视图 / 提示词改写（本地 24 GB）

> 依据 `docs/13-github-survey/07-lora-training-and-misc.md`（Fizgig、AcademiaSD LoRAlab、Inline-Studio、IAmIronMan42、LightX2V 训练配置、masafykun / grawwww 实验、5 张 HF 模型卡）。

## 1. 决策：参考图路线 vs 角色 LoRA 路线

| 维度 | 参考图（Ref2VA 原生 / RefMod） | 角色 LoRA |
|------|------|------|
| 成本 | 零训练；每段多付参考 token | 静帧 LoRA 40 min–2 h（24 GB）；推理零额外 |
| 脸 / 结构稳定 | **强**（三方独立实验一致） | 弱到中，易偏油 |
| 画风 / 造型语言 | 弱（会被基座拉回写实） | **强** |
| 失败模式 | 多镜头里强参考「通吃」 | 过训崩音视频、学成「类型」 |

**规则**：默认参考图；角色 LoRA 定位为「画风 + 固定造型」而非「脸」，且**与参考图同用**。只在「同一角色要在几十段里保持非写实画风」或「参考图总被拉回写实」时加风格 LoRA（强度 0.5–0.8，叠 Turbo 再 +0.1–0.25）。任何 LoRA 上线前：同提示同 seed 有/无各出 2 条盲测（看脸、看运动、听台词——LoRA 可能伤音频）。

## 2. 在 4090 上训（Fizgig，Windows 一键）

- 基座 `minimax_h3_fl2va_pruned_int8_convrot.safetensors`，Blocks Swap / Base Precision 留 Auto，训练前关掉 ComfyUI。
- 预设「MiniMax H3 Fast (LoRA 8, 50 epochs)」：dim=alpha=8、automagic3 起始 lr 1e-6、0.25 MP、Likeness and Style、EMA 0.98、caption dropout 0.05；数据集 > 40 张或要兼顾提示遵从改 rank 16（rank 8 会丢提示遵从）。
- 去蒸馏适配器：照片集 Circlestone，片段集 Ostris；训练时不开 CFG / guidance-preservation 损失。
- Training mode `Default`（块 20–49）；只有训运动才 `More Blocks`（6–49）；永不训块 0–5；不勾「Train the text token refiner」。
- 数据：静帧 15–30 张多角度 / 景别 / 服装；片段须 `.mp4`、24 fps、帧数 ∈ {22,39,56,73,90,107,124}、边长 32 倍数、音频 32 kHz 立体声或无轨（用 Gizmo 或 GK-Nodes `GK H3 Dataset Builder` 切片）。24 GB 上片段 ≤ 56 帧 0.5 MP、73–124 帧 0.25 MP，片段只学运动，脸靠静帧。
- 系统 RAM ≥ 32 GB（开预览 ≥ 48 GB），Windows 分页文件系统托管；RAM 不足表现为「CUDA out of memory」或静默退出。
- 预览钳到 22 帧；相似度以 ComfyUI 20–25 步正式出图为准。
- 纯音频 / 人声 LoRA 不要训；带声音须混 ≥ 30 段不含触发词的锚片段、rank 16、`lr×steps < 0.22`、weight decay 1e-4。
- 推理强度：画风优先 1.0–1.2，平衡 0.6–0.8；检查点取中后段（800 步取 500；40 epoch 取 20）。
- 接线 `LoraLoaderModelOnly`，`BasicGuider` 与 `BasicScheduler` 都接 LoRA 之后的 model；自训 LoRA 可与 Turbo 同载。
- 训练用 shift 12/3 口径；若推理用 FL2V v1.0 的 768p Turbo，shift 改 6/3（FL2V v1.2 与 Ref2V 保持 12/3）且量化 DiT 需 `lora_dynamic_apply: true`（LightX2V）。

## 3. 现成风格 LoRA（HuggingFace）

风格 LoRA 会和参考图抢控制权：要守住参考（脸、服装）时把风格 LoRA 降到 0.5 左右，并且不挂 Turbo、用原生步数（ComfyUI 官方 H3 教程 R2V 一节）。

**怎么挂**：附带的工作流只有 Turbo 一个 LoRA 位，下表这些不用改图，提交时加 `--lora <ComfyUI 里列出的文件名>:<强度>`（`comfy_submit.py`；可以写多次，不写强度就是 1.0，文件名可以省掉 `.safetensors`）——脚本把它接在底模加载节点后面，Turbo 开着关着、一采和二采都过它。预览里会多一行 `one more LoRA on the model: …`；连着服务器时文件名写错预检会报、并给出最接近的名字。**它只管这一条命令，不记在工作流文件里**：草稿、同种子精修、`--from-latent` 续做，每一条提交命令都要带同样的 `--lora`（文件、强度、先后顺序都一样）。精修时漏了或写得不一样，预览会在那一条 take 后面给 WARNING——同种子精修是 `the first pass is set up differently - this run will NOT repeat that take`（括号里列出两边差在哪一行），`--from-latent` 是 `it was sampled with --lora … and this run has …`（括号里就是该补的写法）——看到就先别 `--confirm`。`project_status.py` 打印的命令会替你带上：出草稿的命令沿用最近一条草稿的 `--lora`，精修命令用被采纳的那条草稿自己的；哪一段不该带（比如角色 LoRA 的那个角色不在这一段），自己删掉。同一集里一个角色或一种画风用的 LoRA 和强度要每一段都一样（写进 `project.yaml` 的备注或提交命令的模板里），中途换等于换了画风。Turbo 之外的 LoRA 强度加起来不超过 1.3（`local-stack-and-acceleration.md` §1）。

另有一类不改权重的「提示词 embedding」：HF `Comfy-Org/MiniMax-H3` 的 `embeddings/` 下有 10 个社区做的效果（非官方；按文件名理解：`minimaxh3_bullet_time` 子弹时间、`minimaxh3_kiss_camera` 吻戏运镜、`minimaxh3_spiral_ascent` 螺旋上升、`minimaxh3_four_seasons` 四季转场、`minimaxh3_fire_breath`、`minimaxh3_dark_magic`、`minimaxh3_storm_magic`、`minimaxh3_blooming_flowers`、`minimaxh3_art_is_explosion`、`minimaxh3_truman_show`）。文件放 `ComfyUI/models/embeddings/`，在提示词里写 `embedding:<文件名>` 触发（ComfyUI 官方提示词指南，对应 ComfyUI 的 PR #15697——0.37.2 里有没有这项支持没有核对；本流程没有实测过，`build_prompts.py` 也不会替你写，要用就加在该镜的 `action` 里并先单独试一段）。

| LoRA | 用途 | 强度 |
|------|------|------|
| `Inner-Reflections/MiniMax-H3-Looping-Sketch-Anime` | 手绘 2D 动漫（漫剧） | 0.75–1.25，提示含 `hand-drawn 2D anime art style, rough textured outlines, flat colors, white outline` |
| adf99 Anime Slider | 2D ↔ 写实连续调节（正 2D、负写实） | 小幅 |
| `fal/MiniMax-H3-Realism-People-LoRA`（HF；旧名 `fal/research-mini-max-h3-realism-people-lora` 已失效，2026-11-23 核对）：`h3-realism-people-t2v-i2v-r2v.safetensors`，0.13 GB，放 `models/loras/` | 写实人物（特写里的脸、皮肤质感、表情；电影质感）。只改注意力层的 104 个模块、rank 32，文件头逐层核对过能挂在 `pruned` 底模上，T2V / I2V / R2V 通用 | 作者给的是 1.0，想轻一点 0.6–0.8；提示词开头加触发词 `r34l1sm`（写在分镜 `style` 的最前面）。和参考图一起用时按表格上面那条规矩从 0.5 试起——风格 LoRA 会和参考抢 |
| Jojocodex Camera Motion | 运镜缺失时 | 默认 |
| `WAS/Minimax-h3_Singularity_v3_lora`（HF，2026-12）：`minimax_h3_singularity_v3_lora_r16_bf16.safetensors`，0.16 GB | 不是画风：把社区整模 Singularity V3 相对 Ref2VA 的训练差提取成 LoRA（打斗、运镜、表演、观感）。只改各层的线性层和文本精炼器，`pruned` 底模能挂；提取者的测试配置就是本流程这一套（1344×768、124 帧、Ref2VA `pruned` int8 + lightx2v Ref2V Turbo 8 步 euler）。原整模作者自己的 6 组对比（由一个多模态模型打分）：动作 +0.58、观感 +0.50、贴提示词 +0.25，**参考一致性 −0.42、结构与时序稳定 −0.33**；提取者写明「挂了它的 Ref2VA 不等于 V3」，LoRA 版没有另外的数字 | 1.0，挂在 Turbo 旁边：`--lora minimax_h3_singularity_v3_lora_r16_bf16`。**只用在不靠参考守脸的动作 / 运镜镜头上**，对白近景不挂；用之前同一段、同一个 seed 挂与不挂各出一条，先比脸再比动作。没有在本流程里执行过 |
| `kentskooking/MiniMax-H3-Motion-LoRAs`（MIT）的 Anim2D Motion V1 | 给 FL2VA 的二维动画运动（漫剧的首帧段） | 没试过；作者写明在 int8 底模上要用他自己的旁路加载节点，`--lora` 的普通加载方式不适用 |
| `TenStrip/Krea2-H3-Style-Lora` | 仅纯 T2V 有效 | r512 |

## 4. 角色三视图 / 设定图

- `matlod/minimax-h3-turnaround`（`five_view_512_s1500`）+ `H3 Contact Sheet` / `Decode` 节点：ref2va pruned int8，`res_multistep` / `simple`、28 步、denoise 1.0、强度 1.0；要白底改 `_s400_instruct` 并加 `neutral studio background`；提示里保留 `<Picture 1>`。一张照片 → 5 个一致角度。
- **turnaround LoRA 不要留在普通视频图里**（运动会变成离散姿态叠影）。
- 其它路线见 `quality-pipeline.md`（OrbitSheets、Still / SingleFrame、Image-VAE）。
- RefMod（MiniMaxH3Mod）：按目标模型分别生成（ref2va / fl2va 各一份）；视频 RefMod 慎用自带提取器（`4k+1` 裁帧与 `17n+5` 不符），静帧不受影响。

## 5. 本地提示词改写 LoRA

- `pytraveler/MiniMax-H3-Prompt-Rewriter-ComfyUI`：选 `[gguf]` 8B 条目（≈6 GB 下载、≈9 GB 显存），`keep_model_loaded=False`，`llama_backend=auto`；已有 Ollama 模型自动出现在 `writer_model`。
- 改写 LoRA 只覆盖 T2VA / I2VA / L2VA / FL2VA；**Ref2VA 六段式不要经它改写**。

## 6. 其它可控性

- 不写负面提示（无效），要「少动 / 多动」「更冷 / 更邪」用 `ComfyUI-Dials` 的 `Load Dial` + `Apply Dial`（Motion −2…+2）。
- 一镜局部出错（手、字、道具、某句台词）用 LanPaint `VideoMaskEditor → AVEncode → 采样 → AVDecode` 局部重绘，不整段重抽。
- 多 RefMod / 参考同用：视觉在前、音频在后、按模态分别计数；多镜头提示把所有角色放进第一镜；要么每个角色都给声音要么都不给。
- 单卡不装 raylight / LightX2V 多卡；X-MinimaxH3（许可证禁用、Linux only）排除；VPack 仅 ComfyUI ≥ 0.38 且带参考视频时考虑。
