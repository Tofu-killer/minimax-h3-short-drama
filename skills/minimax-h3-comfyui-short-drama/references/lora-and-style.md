# LoRA：风格 / 角色 / 三视图 / 提示词改写（本地 24 GB）

> 依据 `docs/13-github-survey/07-lora-training-and-misc.md`（Fizgig、AcademiaSD LoRAlab、Inline-Studio、IAmIronMan42、LightX2V 训练配置、masafykun / grawwww 实验、5 张 HF 模型卡）。

## 1. 决策：参考图路线 vs 角色 LoRA 路线

| 维度 | 参考图（Ref2VA 原生 / RefMod） | 角色 LoRA |
|------|------|------|
| 成本 | 零训练；每段多付参考 token | 静帧 LoRA 40 min–2 h（24 GB）；推理零额外 |
| 脸 / 结构稳定 | **强**（三方独立实验一致） | 弱到中，易偏油 |
| 画风 / 造型语言 | 弱（会被基座拉回写实） | **强** |
| 失败模式 | 多镜头里强参考「通吃」 | 过训崩音视频、学成「类型」 |

**规则**：默认参考图；角色 LoRA 定位为「画风 + 固定造型」而非「脸」，且**与参考图同用**。只在「同一角色要在几十段里保持非写实画风」或「参考图总被拉回写实」时加风格 LoRA（强度怎么起见 §3 的表）。任何 LoRA 上线前：同提示同 seed 有/无各出 2 条盲测（看脸、看运动、听台词——LoRA 可能伤音频）。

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

**强度从哪里起**（这份文档里几处数字来历不同、管的情况也不同，按你的情况取一行）：

| 情况 | 起点 | 来历 |
|------|------|------|
| 现成的 LoRA，模型卡给了数 | 模型卡的数（下表「强度」一栏） | 各作者 |
| 自己训的（§2 的 Fizgig 预设） | 0.6–0.8；要画风压过参考才到 1.0–1.2 | 训练工具的说明 |
| 和参考图一起用，脸和服装要守住（Ref2VA 的常态） | 风格类 LoRA 0.5 左右；还守不住就关 Turbo 用 20 步（`--set 146.value=false`） | ComfyUI 官方 H3 教程 |
| 挂着 8 步 Turbo | Turbo 之外的 LoRA 合计 ≤ 1.3（超了预览有 advice）；觉得效果被 Turbo 冲淡，可以比不挂 Turbo 时高 0.1–0.25 | 社区测试（0.6+0.3+0.4 实心，0.8+0.5+0.6 小物件透明重影） |
| **两个一起挂**（比如写实人物 + 自己训的角色） | 没有人发布过这种组合的数据。按上面几行推：各从 0.5–0.6 起，合计不超过 1.3；先只挂一个、确认它单独起作用，再加第二个 | 推论，没有验证 |

无论哪一行，定下来之前做一次「同一段、同一个 seed，挂和不挂」的对比（§1 的规则），看脸、看运动、听台词。命令：拿一段已经有草稿的，用那条草稿的 seed 再出一条挂着的——`comfy_submit.py <skill>/assets/workflows/h3_ref2va_sage.api.json --media prompts/ep01/s03.media.json --seed <那条草稿的 seed> --tag s03_lora --keep-latent --lora <文件>:<强度> --dry-run`。**一定给它自己的 `--tag`**：同一段、同一个 seed 不带 `--tag` 会落进原来那条的文件夹，把原来的片段和它留下的 latent 挪进 `_prev_…`；那条要是已经采纳了，预览给 WARNING（`this folder holds the ACCEPTED take of …`），不要确认。预览里那一行写着 `same prompt, references and seed as … with other settings … this is another take` 就是你要的对比。带上 `--keep-latent`：比下来要用挂着的这一条时，精修从它自己的 latent 起步。两个 LoRA 一起用的，各挂一个各出一条、再两个一起出一条（三个不同的 `--tag`），这样看得出是哪一个在起作用、哪一个在添乱。

**触发词**：**有台词的段不写触发词**——别人的实测里，`DY`、`camera motion,` 这类触发词在有台词的段会被角色念出来，做法是去掉词、LoRA 照挂（`camera-and-performance.md` §5c）。没有台词的段要写的话：本流程的 Ref2VA 提示词是六段式，以 `subject_definitions:` 开头，词放不到整条提示词的最前面；写在那一段分镜 `style` 的最前面，它会出现在 `[Shot 1]` 之前的风格句里（`The target video is in the following style: r34l1sm, …`）。段里自己有 `style` 就改段里的——顶层的 `style` 只给没写 `style` 的段用。位置对效果有没有影响，没有验证过。

**一集做到一半才加 LoRA**：已经采纳的段是没挂它出的（`build_prompts.py` 也不会去动已采纳段的提示词）。风格 / 写实类的，前后段的质感可能对不上——要么这一集全部重出，要么从下一集开始用；只管一个角色的，影响限于有这个角色的段，逐段比过再决定哪些重出。精修一条没挂 LoRA 出的草稿时不要补挂（`--from-latent` 的预览会提醒两边不一样）。

**哪些段挂、哪些段不挂**：风格 / 写实类的 LoRA 全集每一段都挂，文件和强度一样——「只想在第 3 段上用」当试验可以（上面的对比就是在一段上做的），进成片不行：只有一段带着它，这一段的皮肤和质感会和前后两段不一样，要用就全集都用（已经采纳的段怎么办见上一条）。**只管一个角色的 LoRA，只在这个角色出场的段挂**——LoRA 改的是整个模型，不认人，别的人物也会被往它学过的那张脸、那套造型上带（LoRA 的通病；在 H3 上偏多少没有量过）。`project_status.py` 打印的出草稿命令会沿用最近一条已采纳片段的 `--lora`，这个角色不在的段把它删掉；那一段从草稿到精修都不带，前后一致，预览就不会有 WARNING。这个角色和别人同框的段，定下来之前做一次挂与不挂的对比，先看**另一个人**的脸有没有变，变了就降强度。

**自己训的 LoRA（§2）用在参考图路线上**，三件事先核对：
- **它是在哪套权重上训的**：§2 的预设用 FL2VA 底模，而这套流程的默认工作流（`h3_ref2va*`）用的是 Ref2VA 底模。两套权重结构相同，公开的 LoRA 里也有一个文件通用几种模式的先例（下表写实人物那一行），但你这一枚挂到 Ref2VA 上还起不起作用、起多少，没有验证过——加载时控制台没有 `ERROR lora` 只说明形状对得上，不说明效果还在。先在一段 Ref2VA 的片段上做 §1 的盲测；不起作用就只在 `i2va` / `fl2va` 的段用它，或者换一套在 Ref2VA 底模上的训练。
- **它的触发词**：就是训练时写进标注里的那个词（没写就没有）。规则和上面一样：有台词的段不写。如果这枚 LoRA 不写词就不起作用，那它不适合对白戏——要么重训时不用触发词，要么写了之后逐条听有没有被念出来（`qc_dialogue.py` 的 `inserted_words` 要多出一成半再加两个字才响，一个短词可能漏过去）。
- **强度**：取上表「自己训的」一行，和参考图一起用时再往下走（它和参考图是一起用的，§1 的规则）。

**怎么挂**：附带的工作流只有 Turbo 一个 LoRA 位，下表这些不用改图，提交时加 `--lora <ComfyUI 里列出的文件名>:<强度>`（`comfy_submit.py`；可以写多次，不写强度就是 1.0，文件名可以省掉 `.safetensors`）——脚本把它接在底模加载节点后面，Turbo 开着关着、一采和二采都过它。预览里会多一行 `one more LoRA on the model: …`；连着服务器时文件名写错预检会报、并给出最接近的名字。**它只管这一条命令，不记在工作流文件里**：草稿、同种子精修、`--from-latent` 续做，每一条提交命令都要带同样的 `--lora`（文件和强度都一样；几个 `--lora` 的先后顺序也照抄——同种子精修把顺序不同也算作「一采的设置不同」给 WARNING，`--from-latent` 不比顺序）。精修时漏了或写得不一样，预览会在那一条 take 后面给 WARNING——同种子精修是 `the first pass is set up differently - this run will NOT repeat that take`（括号里列出两边差在哪一行），`--from-latent` 是 `it was sampled with --lora … and this run has …`（括号里就是该补的写法）——看到就先别 `--confirm`。`project_status.py` 打印的命令会替你带上：出草稿的命令沿用**最近一条已采纳的片段**的 `--lora`（还没有采纳的就按最近一条草稿），精修命令用被采纳的那条草稿自己的；哪一段不该带（比如角色 LoRA 的那个角色不在这一段），自己删掉——已采纳的片段彼此带的不一样时，总览最上面有一行 `note: the accepted takes were not all made one way` 把各是哪几条列出来。同一集里一个角色或一种画风用的 LoRA 和强度要每一段都一样（写进 `project.yaml` 的备注或提交命令的模板里），中途换等于换了画风。Turbo 之外的 LoRA 强度加起来不超过 1.3（`local-stack-and-acceleration.md` §1）。

另有一类不改权重的「提示词 embedding」：HF `Comfy-Org/MiniMax-H3` 的 `embeddings/` 下有 10 个社区做的效果（非官方；按文件名理解：`minimaxh3_bullet_time` 子弹时间、`minimaxh3_kiss_camera` 吻戏运镜、`minimaxh3_spiral_ascent` 螺旋上升、`minimaxh3_four_seasons` 四季转场、`minimaxh3_fire_breath`、`minimaxh3_dark_magic`、`minimaxh3_storm_magic`、`minimaxh3_blooming_flowers`、`minimaxh3_art_is_explosion`、`minimaxh3_truman_show`）。文件放 `ComfyUI/models/embeddings/`，在提示词里写 `embedding:<文件名>` 触发（ComfyUI 官方提示词指南，对应 ComfyUI 的 PR #15697——0.37.2 里有没有这项支持没有核对；本流程没有实测过，`build_prompts.py` 也不会替你写，要用就加在该镜的 `action` 里并先单独试一段）。

| LoRA | 用途 | 强度 |
|------|------|------|
| `Inner-Reflections/MiniMax-H3-Looping-Sketch-Anime` | 手绘 2D 动漫（漫剧） | 0.75–1.25，提示含 `hand-drawn 2D anime art style, rough textured outlines, flat colors, white outline` |
| adf99 Anime Slider | 2D ↔ 写实连续调节（正 2D、负写实） | 小幅 |
| `fal/MiniMax-H3-Realism-People-LoRA`（HF；旧名 `fal/research-mini-max-h3-realism-people-lora` 已失效，2026-11-23 核对）：`h3-realism-people-t2v-i2v-r2v.safetensors`，0.13 GB，放 `models/loras/` | 写实人物（特写里的脸、皮肤质感、表情；电影质感）。只改注意力层的 104 个模块、rank 32，文件头逐层核对过能挂在 `pruned` 底模上，T2V / I2V / R2V 通用 | 模型卡：1.0，想轻一点 0.6–0.8；和参考图一起用时从 0.5 试起（上面「强度从哪里起」）。触发词 `r34l1sm`：模型卡写 `Start the prompt with the trigger word`，但它自己的对比说明是触发词两边都带、起作用的是 LoRA 本身（`The trigger word is present on both sides, so it is not doing the work`，2026-12-25 重读）——所以有台词的段只挂 LoRA、不写词（上面「触发词」）。**许可**：模型卡写明它跟底模走同一份 MiniMax H3 社区许可，没有另加条款（2026-12-25 读）——营利的片子能不能用、要守什么，和底模是同一套（`model-and-modes.md` 的许可摘录：适用地区、年收入门槛） |
| Jojocodex Camera Motion | 运镜缺失时 | 默认 |
| `WAS/Minimax-h3_Singularity_v3_lora`（HF，2026-12）：`minimax_h3_singularity_v3_lora_r16_bf16.safetensors`，0.16 GB | 不是画风：把社区整模 Singularity V3 相对 Ref2VA 的训练差提取成 LoRA（打斗、运镜、表演、观感）。只改各层的线性层和文本精炼器，`pruned` 底模能挂；提取者的测试配置就是本流程这一套（1344×768、124 帧、Ref2VA `pruned` int8 + lightx2v Ref2V Turbo 8 步 euler）。原整模作者自己的 6 组对比（由一个多模态模型打分）：动作 +0.58、观感 +0.50、贴提示词 +0.25，**参考一致性 −0.42、结构与时序稳定 −0.33**；提取者写明「挂了它的 Ref2VA 不等于 V3」，LoRA 版没有另外的数字 | 1.0，挂在 Turbo 旁边：`--lora minimax_h3_singularity_v3_lora_r16_bf16`。**只用在不靠参考守脸的动作 / 运镜镜头上**，对白近景不挂；用之前同一段、同一个 seed 挂与不挂各出一条，先比脸再比动作。没有在本流程里执行过 |
| `kentskooking/MiniMax-H3-Motion-LoRAs`（MIT）的 Anim2D Motion V1 | 给 FL2VA 的二维动画运动（漫剧的首帧段） | 没试过；作者写明在 int8 底模上要用他自己的旁路加载节点，`--lora` 的普通加载方式不适用 |
| `TenStrip/Krea2-H3-Style-Lora` | 仅纯 T2V 有效 | r512 |

**营利的片子用哪一枚之前**，看它模型卡的 License 一栏：上表里核对过的只有写实人物那一枚（跟底模的社区许可走）和 kentskooking 的那一套（MIT）。在 H3 上训出来的权重多数写的是跟底模同一份社区许可，条款摘录在 `model-and-modes.md`；作者另加了限制的以模型卡为准。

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
