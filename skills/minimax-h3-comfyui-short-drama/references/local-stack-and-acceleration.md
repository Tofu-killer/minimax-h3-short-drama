# 本地栈与加速：24 GB 单卡的草稿档 / 精修档

> 数据来源：用户 RTX 4090 实测（`docs/11-acceleration.md` §11）、neng320 4060Ti 基准、wildminder 社区性能报告、MiniMax 官方生态索引 Speed 一节、以及 29 个加速仓库的源码级精读（`docs/13-github-survey/03-acceleration.md`），并已并入长尾实测补充（`docs/13-github-survey/08-long-tail-comfyui.md`）、补读新增与新仓库实证（`11-fresh-repos.md`）。所有「作者自报」数字都注明硬件与口径。

## 0. 先盘点（agent 第一步）

按 `assets/local-inventory-checklist.md` 产出：GPU / 驱动 / CUDA / PyTorch 版本、ComfyUI 版本与启动参数（带了哪个注意力开关：`--use-ck-attention` / `--use-sage-attention` / `--use-flash-attention`，三者互斥）、`models/` 下的 H3 文件名与大小、custom_nodes 列表（重点：KJNodes、sageattention 包版本、comfy-kitchen、任何 cache / TE-Speed / Spark / Sol / Veda / Spectrum 节点）、现有工作流的注意力 / LoRA / 步数 / shift / 分辨率、ffmpeg 是否在 PATH、Windows 的 CUDA「系统内存回退」是否关闭、系统内存大小。

## 0b. 装机补充（Windows 便携版；仓库与文件名 2026-11-21 逐个核对过）

- **要下的模型、放哪个目录、多大**：`assets/workflows/README.md` 的表（只做 Ref2VA 视频约 42 GB；加两套出图模型约 89 GB；加精修约 90 GB；再加 FL2VA 约 113 GB）。LoRA 放 `ComfyUI/models/loras/`，底模放 `diffusion_models/`，文本编码器放 `text_encoders/`，VAE 放 `vae/`，LBH 放大权重放 `latent_upscale_models/`。
- **工作流**：不用自己搭，用 `assets/workflows/` 里附带的；装完东西后先照 `assets/first-run-checklist.md` 的第 2–4 项做连通测试和预检。

- **跑本 skill 脚本用哪个 Python**：另装一个 Python 3.10+（或建一个 venv），不要往 ComfyUI 便携版的 `python_embeded` 里装东西——脚本只通过 HTTP 找 ComfyUI，不需要和它共用环境。可选依赖按用到的装进这个 Python：`pip install numpy faster-whisper pypinyin opencv-python onnxruntime pyJianYingDraft opentimelineio`。`faster-whisper` 第一次运行会从 HuggingFace 下载模型（`Systran/faster-whisper-small`，约 500 MB）。
- **ffmpeg / ffprobe**：`winget install Gyan.FFmpeg`，或从 GitHub `BtbN/FFmpeg-Builds` 的 Releases 下载 win64 包、把 `bin` 目录加进 PATH。装完跑 `scripts/selfcheck.py`。
- **KJNodes**（两个 Sage 节点都在里面）：GitHub `kijai/ComfyUI-KJNodes`。三种装法任选：ComfyUI-Manager；`git clone` 到 `ComfyUI/custom_nodes/`；或者没有 git 也没有 Manager 时，在仓库页点 Code → Download ZIP，解压成 `ComfyUI/custom_nodes/ComfyUI-KJNodes/`（这个文件夹里直接就是 `__init__.py`，别多套一层）。后两种装完用便携版自带的解释器装依赖：`python_embeded\python.exe -m pip install -r ComfyUI\custom_nodes\ComfyUI-KJNodes\requirements.txt`，然后重启 ComfyUI。
- **精修要的两个节点包**：GitHub `tazmannner/ComfyUI-H3-ResCascade`（节点 `H3 Hires Fix`）和 `LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler`，装法同上；两个都没有额外的 Python 依赖。2026-11-23 把这三个包当天的版本装进一台真实的 ComfyUI 0.37.2，都能正常加载。那以后只有 KJNodes 有更新（2026-12-15，1.5.6）：2026-12-25 按源码核对，它引用的 ComfyUI 函数和类在 0.37.2 里都找得到（只是对名字，没有再实际装一遍）；另外两个包没有新提交。
- **SageAttention 在 Windows 上有两条路**（二选一，别叠）：
  - 走 KJ 节点：需要 ComfyUI 的 Python 环境里有 `sageattention` 包。Windows 预编译包在 GitHub `woct0rdho/SageAttention` 的 Releases：两样都装进 **ComfyUI 自己的** Python（便携版就是 `python_embeded`，这是唯一要往里装东西的地方）：① `python_embeded\python.exe -m pip install triton-windows`；② 看 PyTorch 版本：`python_embeded\python.exe -c "import torch; print(torch.__version__)"`，输出形如 `2.10.0+cu128`——前半是 torch 版本、后半是 CUDA 版本；③ 在 Releases 页按这两样挑 wheel（torch ≥ 2.10 用文件名带 `torch2.10.0andhigher` 的；`cp310-abi3` 的包对 Python ≥ 3.10 通用；CUDA 12 与 13 的包不通用，选和 `cu12x` / `cu13x` 对应的）；④ `python_embeded\python.exe -m pip install <下载的 .whl 的路径>`。不需要装 Visual Studio 或 CUDA toolkit。装完后 `MiniMaxH3MemoryEfficientSageAttentionPatch` 如果报 `sageattention is not new enough version or could not determine CUDA architecture`，是包太旧或装的不是对应 CUDA 版本的那个；报 `This ComfyUI version does not support MiniMax H3`，是 ComfyUI 自带的 comfy-kitchen 太旧（两句都出自 KJNodes main 分支源码，2026-11-21）。
  - 走启动参数：该仓库 README 写明，用 ComfyUI 的话可以不装它的 wheel，改用 comfy-kitchen 自带的 SageAttention——启动时加 `--use-ck-attention`（不是 `--use-sage-attention`）。0.37.2 有这个参数（`comfy/cli_args.py`：`--use-ck-attention`、`--use-sage-attention`、`--use-flash-attention` 三个互斥的注意力开关都在；文中提到的 `--cache-none`、`--disable-pinned-memory` 也在，2026-11-23 核对源码）。
  - 两条路谁快没有定论：各跑一次同一段、seed+1，以日志和计时为准，然后固定用一种。
- **官方模板的名字**（ComfyUI「模板」面板里搜。0.37.2 自带的模板包是 0.11.69，下面这些都在里面，用到的节点 0.37.2 全有——2026-11-23 在真实的 0.37.2 上逐个导出验证过；GitHub `Comfy-Org/workflow_templates` 上的版本更新，个别模板和自带的不一样，没必要去下）：视频 `video_minimax_h3_r2v` / `video_minimax_h3_i2v` / `video_minimax_h3_t2v`；出图 `image_qwen_image_2_1_t2i`、`image_qwen_image_edit_2511_int8`、`image_z_image_turbo_int8`。怎么把视频模板改成脚本能用的草稿档工作流，见 `comfyui-nodes.md` §3。

## 1. 三个杠杆与叠加原则

| 杠杆 | 代表 | 有损？ | 规则 |
|------|------|--------|------|
| 少步（蒸馏） | lightx2v Turbo 4/8 步、alibaba-pai PDD 8 步、HyperFlow 8 步、FastH3 整模、Pika Flex 6 步、DMAD、VDN turbo adapter | 4 步明显、8 步轻微 | **只选一个**；VDN / PDD / SVDQuant 量化权重已折叠蒸馏，不再叠 LoRA |
| 便宜的步 | 注意力核：SageAttention（无损）、Sol-Attn 稠密核（近无损）、核心 `BlockSparseAttention`（已合并 Sol/SLA/VSA，稀疏=有损）、Veda / Spark-H3 / Kablex VSA（有损稀疏）；跳步缓存：Spectrum、FirstBlockCache、T8 BlockCache、EasyCache（有损） | 核无损；稀疏与缓存有损 | 同一模型分支只能有一个「跳步/缓存」、只能有一个 attention 补丁；精修档只留 Sage |
| 便宜的模型 | pruned（AdaLN 剪枝）int8、nvfp4、GGUF、VDN 架构替换、ClipProj 小文本编码器 | 剪枝略损细节 | 24 GB 用 int8_convrot（pruned 更省显存，不剪枝画质更稳） |

**基线链**（「先跑一次基线」指的就是它：int8 底模 + Turbo 8 步 + Sage，别的加速全关，用一段固定的 10 s 提示词记下耗时；之后每开一个加速项都和它比）：
`UNETLoader(int8_convrot)` → `LoraLoaderModelOnly(lightx2v *_turbo_8step_v1.1*_comfyui_bf16, 1.0)` → KJ `PathchSageAttentionKJ(auto)`（KJNodes 里这个节点名本身就拼成 Pathch，搜节点时照这个拼） → KJ `MiniMaxH3MemoryEfficientSageAttentionPatch` → `MiniMaxH3SigmaShift` → Guider。先全关跑一次基线，再逐个开，一次只改一个变量。同 seed 同参数重跑会命中 ComfyUI 结果缓存秒出，计时与对比用 seed+1。

- **int8_convrot 底模上挂 LoRA**：官方模板用 ComfyUI 自带的 `LoraLoaderModelOnly`，第一次照它来就行。「合并进权重，还是运行时另挂一条分支（bypass）」是社区节点才有的选项：Larryvrh `ComfyUI-MiniMax-H3-Turbo` 的 `low_vram` 开关（开 = 合并）、cicalooo `ComfyUI-H3-PowerLoraStack` 的 `quantized_layers=auto`（运行时低秩分支；多 LoRA 时视频风格 LoRA 的 audio 模态缩到 0–0.25）。两边的说法相反——一说合并往返会注入约 1.5% 的权重噪声、而 H3 LoRA 的改动量只有 0.01–0.08%，所以运行时分支更锐；另一位在 3090 上测到合并快 25%、近景皮肤更干净。装了这类节点就两种各跑一次、seed+1 对比，以自己机器的结果为准；没装就不用管。装 LoRA 后日志里要能看到 `… 208 patches attached.`（看不到、或者数字不是 208，说明 LoRA 没挂全；这一行只在默认的 DynamicVRAM 加载路径下打印，条件见 `comfyui-nodes.md` §1「LoRA 和底模对不对得上」）。
- 8 步 Turbo 上叠风格 / 运镜 LoRA，**额外 LoRA 强度之和 ≤ 1.3**（0.6+0.3+0.4 实心；0.8+0.5+0.6 小物件透明重影）。附带的工作流只有 Turbo 一个 LoRA 位，再加别的 LoRA 不用改图：`comfy_submit.py … --lora <文件名>:<强度>`（可以写多次），脚本把它接在底模加载节点后面，Turbo 开着关着、一采和二采都过它；预览里多一行 `one more LoRA on the model: …`；Turbo 开着时，Turbo 之外的 LoRA 强度（一个，或几个加起来）超过 1.3 会有一条 advice——关了 Turbo 的 20 步没有这方面的数据，不提示。草稿和它的精修要带同样的 `--lora`（`lora-and-style.md` §3）。要换掉 Turbo 本身：Ref2VA 的工作流是 `--set 145.lora_name=…`，FL2VA 的是 `--set 105:121.lora_name=…`。

## 2. 推荐组合（RTX 4090 24 GB，Ref2VA 短剧）

### 草稿档（两档：快速预览 ≤ 2–3 min / 条；同构图草稿预计 5–10 min / 条，没有实测）
- 权重：`ref2va_pruned_int8_convrot`（或 fl2va）+ `qwen3vl_32b_minimax_h3_nvfp4_awq` + int8 视频 VAE + fp32 音频 VAE
- LoRA：`minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16` 强度 1.0（抽卡可降 `ref2v_turbo_4step_v1.0_768p`；声音不稳降 0.75）
- 可选对比（2026-12 的新文件，**没有在这套流程里跑过**）：`lightx2v/Minimax-H3-Turbo-Fusion`——把 LightX2V 最新的 Ref2VA 蒸馏（×1.0）、Pika Ref2VA Flex（×0.4）、Larry Turbo v4 EMA（×0.4）合并成的一个 LoRA，有 4 步和 8 步两套，Euler、shift 12 / 3。在 `pruned` 底模上**只能用它 `pruned/` 目录里的文件**：`minimax_h3_ref2v_turbo_fusion_8step_v1.0_pruned_comfyui.safetensors`（5.2 GB）或轻量版 `minimax_h3_ref2v_turbo_fusion_8step_v1.0_lite_r32_pruned_comfyui.safetensors`（0.8 GB，作者说它保留了完整版 97.8% 的谱能量——权重上的数，不是画面上的；怎么下见 §7 开头）。**先下哪个**：轻量版。对比要回答的是「Fusion 值不值得换」，0.8 GB 的那个下得快、加载也快；比赢了、定下来要换之后，再下完整版用同一个 seed 和轻量版比一条，看不出差别就留轻量版（这是按文件大小做的安排，两个版本的画面没有人比过）。4 步那一套是 `…fusion_4step_v1.0_pruned_comfyui.safetensors` / `…fusion_4step_v1.0_lite_r32_pruned_comfyui.safetensors`（大小和 8 步的一样），用它要把步数一起改：`--set 145.lora_name=<4 步的文件名> --set 144.value=4`；它只适合抽卡看构图——4 步的 Turbo 会抹掉运镜（`camera-and-performance.md` §1），Fusion 的 4 步是不是也这样没有试过。文件头里写着它对应的底模及其 sha256，和本流程的 Ref2VA 底模是同一个；不带 `pruned` 的那套有 51 个时间调制层对不上，会像 FL2V v1.2 那样被逐个跳过（预览会提醒）。用法是**换掉** Turbo，不是叠上去：`--set 145.lora_name=<那个文件名>`。它里面有 Larry v4，续接链上不用（`continuity-long-video.md` §4）。**只有 Ref2VA 的文件**：`i2va` / `fl2va` 段（`h3_fl2va*` 工作流）没有对应的 Fusion，继续用 FL2V Turbo v1.0。
  - **要不要换，先比一段**：「比现在的 Turbo 好」是发布者的说法，没有在这套流程里比过。拿一段已经有 v1.1 草稿的，用同一个 seed 再出一条：`comfy_submit.py <skill>/assets/workflows/h3_ref2va_sage.api.json --media prompts/ep01/s01.media.json --seed <那条草稿的 seed> --tag s01_fusion --set 145.lora_name=<那个文件名> --dry-run`。**一定要给它自己的 `--tag`**——同一段、同一个 seed 不带 `--tag` 会落进原来那条 take 的文件夹，把原来的片段和它留下的 latent 挪进 `_prev_…`（预览会说，并给一个没被占用的名字）。预览那一行写着 `same prompt, references and seed as … with other settings: this is another take`，就是你要的对比。比脸、口型和纹理。
  - **比赢了也不要在一集中途换**：已经采纳的段是 v1.1 出的，换了蒸馏 LoRA 之后纹理和运动的质感会不会和它们不一致，没有验证过——按「同一集一套出片设置」处理，从下一集开始用，或者这一集全部重出。已经采纳、还没精修的 v1.1 草稿，精修时节点 145 仍然要是 v1.1：`--from-latent` 的预览在两边不一样时会多一句 `Note: it was sampled with … and this second pass runs the model with …`。**换过去之后怎么保持**：新的一集，第一段的草稿命令里自己加上 `--set 145.lora_name=<那个文件名>`；这一段采纳之后，`project_status.py` 打印的出草稿和精修命令都带着它（命令跟的是已采纳片段的做法），不用每段再记。对比时出的那条 Fusion 草稿不会改变总览的命令，只在最上面多一行 `note: the latest draft (…) was made another way than the accepted takes`。
- 采样：8 步，`euler` + `simple`（Turbo LoRA 作者 lightx2v 的示例工作流和说明用的就是它；Comfy 官方模板的 `res_multistep` + `simple` 也能跑，想换就拿同一段、seed+1 比一次），CFG 1.0（用 `BasicGuider`，本来就没有 CFG 分支）；shift：12 / 3 是模型默认值，Ref2V 的 LoRA 用它，接不接 `MiniMaxH3SigmaShift` 一样；FL2V 的 v1.0 768p 版（本流程 FL2V 的默认）要用这个节点改成 6 / 3，那时**调度器的 `model` 也要接它的输出**（各版本的值见 `comfyui-nodes.md` §1）
- 注意力：KJ Sage 两节点；**不接** `MiniMaxLowVRAMAttention`（与 Sage 同开实测第一步 693 s——这是用户机器上当时那版 KJNodes 的结果；2026-11-23 的 KJNodes 源码里它的说明是「不改变计算、输出与不加时一致」，并且写明遇到 mem-eff Sage 的补丁会与之配合；更新 KJNodes 之后想用它省显存，先单独拿同一段比一次再决定）；工作流里只留这一个注意力补丁，不再接 kitchen / BlockSparse 的注意力节点（启动参数 `--use-ck-attention` 是另一回事，见文末「出图与出视频分实例」；它和 KJ Sage 同开时谁生效以日志为准，配好后用同 seed 各跑一次计时）；省显存改 KJ `MiniMaxChunkFeedForward` 或 star7 分块（`chunk_tokens 8192 / mlp 4096 / qkv 4096`）
- 分辨率与 LoRA，两档各有用途：
  - **快速预览档** 864×480 或 960×544：只用来看构图和调度对不对，选中后要在 1344×768 重跑（那是一条新片段，要重新选片）。Ref2V 没有 8 步的 544p 版 LoRA（仓库里不带 `768p` 的 Ref2V 文件只有 4 步的 `minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16`，官方 r2v 模板默认挂的就是它）；下面那条 134 s 的实测用的是 8 步 LoRA 直接跑 864×480。FL2V 有 8 步的 544p 版：`minimax_h3_fl2v_turbo_8step_v1.0_comfyui_bf16`。
  - **同构图草稿档** 1344×768 + `…_768p_…` 版 LoRA：出来的片段可以直接采纳、之后走 latent 二采——**默认用这一档**，除非只是想快速看个大概。544p 版 LoRA 不要用在 768p 上（又慢又糊）。
- Turbo 的代价（ComfyUI 官方 H3 教程）：8 步「faster, slightly softer motion/audio」，Ref2VA 的 Turbo「weaker reference/audio」，参考必须守住时官方建议 20–25 步——所以草稿里脸或嗓音不稳，不一定是提示词的问题，见 `pitfalls.md`
- 5–10 s；`ref_image_size = match`（参考 token 预算，1344×768 画布上实测：`match` 每张图在 DiT 参考块里约 1,000 token、文本编码器一侧再约 1,000，合计约 2,000，和原图大小无关；`max` 按原图算、短边封顶 2048，一张 2048×2048 是 4,096；124 帧参考视频 14k–27k token——**重者胜**，否定句与「视频里的人就是 Subject 1」都压不过它）；每段 2–3 个 seed
- 耗时：864×480 × 10 s × 8 步 ≈ 134 s（用户的 4090 实测）；1344×768 × 10 s × 8 步没有实测，两种外推：按上面这条实测乘 2.5–3.5 倍像素是 5–8 min；按别人 4090 上 1280×704 × 107 帧 ≈ 4 min 的自报（§4 表）折算约 10 min——所以按 **5–10 min** 做计划，11–12 s 的段再加一成多；每次开机第一条另加 8–14 min 冷启动。20 步定稿、latent 二采、出图在 4090 上都没有实测数字——第一次跑的时候记下来（`comfy_submit.py --log` 会记耗时）
- 同一提示词多 seed 抽卡时把条件编码落盘复用（pepikir `H3SaveConditioning/LoadConditioning` 或 CLIPCached），采样图里不放 CLIPLoader；多段接力先编码所有段的条件再连续采样（E/E/E/S/S/S），避免 TE / VAE / DiT 往返加载，−25~45%；32 GB 内存机器单图 `--cache-none`；TE 与 DiT 放 NVMe（编码 90→25 s）
- 可选（ComfyUI ≥ 0.38 后）：Veda `VedaSparseAttention` 放在 LoRA 与 Sage 补丁之后、Guider 之前，预测器只保证 1344×768 / 768×1344 / 768×768 / 1024×768 × 5/10/14 s × 8 步 Turbo；首次 Ctrl+B 旁路同 seed 对比再默认开；5090 实测（mathruffian）Veda 开着会在第 51/119/187 帧闪帧
- 激进替代（仅 Ref2VA、放弃 Sage）：Kablex `Ref2VAVSAGatePatch(sparsity 0.5–0.75)` + ref2v 4 步 v0.1 + shift 12/3，1344×768 × 5 s ≈ 72 s（作者自报），模型分支上不得有任何 Sage/Sol 节点

### 精修档（中选段，1344×768）
- **路线 A（默认的草稿档，中选后走 latent 二采；有运镜的镜头另按铁律 16 用 20 步关 Turbo 重出）**：Turbo 8 步 v1.1 + Sage，其余加速全关；`low_vram`（合并）与 bypass 各跑一次同 seed 定默认（3090 实测合并反而快 25% 且皮肤更干净，勿照抄「bypass 最锐」）
- Turbo 无 CFG 链路的微调旋钮：Fizgig H3 Tweaks（LoRA 之后、采样器之前）`Detail & Contrast 0.15`、`Prompt Strength 0.2`、`Scene Variation ±0.1–0.3`；不与块跳过类节点同挂
- **路线 B（画质优先 / 有运镜的镜头）**：无 Turbo 20 步 `res_multistep` + `simple` + Sage，**不叠任何缓存或稀疏注意力**（精修档铁律）。Spectrum（默认参数，SigmaShift 之后 Guider 之前，`history_storage=system_ram`）或 FirstBlockCache `H3 Fast`（5090 实测 −30%；hit 数为 0 就移除）只允许在「20 步草稿探索」时二选一试用；8 步链两者都不挂；若用核心 EasyCache：`end_percent` 封顶 0.70（默认 0.95 后期跳步造成织纹与色块），且定稿不开（5090 实测，mathruffian）
- **草稿档 ≥ 10 s 长段可选（ComfyUI 0.38.x 后）**：Spark-H3（Windows SM89 CUDA-13 包，`fidelity`、`topk_ratio 0.2`，Ref2VA 带参考视频时 `sparse_scope joint-video`、`dense_backend sage`）或 Veda，二选一，不与核心 `Block Sparse Attention` 同链；稀疏注意力有损，**只用于抽卡，不进精修档**；Sol / 块稀疏只在 ≥ 768p 才有收益（1.23–1.27×），480p 档 1.03× 且高频 −13.8%；5 s 短片不值得折腾（3090 实测 Spark 与核心 Sol 同速 158 vs 152 s）
- **二采精修（保 take）**：一采 latent → LBH 放大 → 1920×1088 从 **σ 0.45** 重采、音频钉死，见 `quality-pipeline.md` §4（权威）。Spark-H3 / FreeVideo 示例的「0.2–0.33 MP 4–8 步 → 放大 → 3 步 sigmas `0.9035, 0.6316, 0.3158, 0`」是**重生成式**二采（高 σ 会改脸），只在接受重绘时用
- **写实 A/B**：alibaba-pai PDD Ref2VA 8 步替换 Turbo（`MiniMaxH3PDDAccApply nfe=8`，SIGMAS 接 `SamplerCustomAdvanced`，Euler、CFG 1、shift 恰好 12/3，不接任何缓存，不用 er_sde / res_multistep）；漫剧 / 插画风格保持 Turbo（PDD 4 NFE 会压平纹理）
- **DMAD 4 步可做日常定稿**（5090 实测，mathruffian；指没有运镜的镜头，有运镜的仍按 SKILL.md 铁律 16 用 20 步）：8 类镜头看不出差、快 49–58%；单镜 ≤ 12 s
- 预计：1344×768 × 10 s × 8 步 ≈ 5–10 min（4090，含 VAE；外推，见上）

### FL2VA（I2VA 首帧 / 尾帧衔接）
`fl2va_pruned_int8_convrot` + `minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16`，8 步 euler，shift 6 / 3（作者公布的值）：要加 `MiniMaxH3SigmaShift`，并且 `BasicGuider` 和 `BasicScheduler` 都接它的输出——附带的 `assets/workflows/h3_fl2va*.api.json` 就是这样接的。更新的 8 步 v1.2（作者在模型卡里拿 v1.1 出问题的例子重测，更贴提示词、更清晰，按 12 / 3 跑）**在 24 GB 上用不了完整的**：它比别的版本多改 51 个时间调制层，这些层只在不带 `pruned` 的底模（34 GB）上对得上，挂在 `pruned` 底模上会被跳过（文件头部逐层核对的结果，见 `comfyui-nodes.md` §1「LoRA 和底模对不对得上」）。v1.1 的 shift 作者没有公布；其余同上。

- **可选：FastH3（下面这个 V2 只支持 `t2va` / `i2va` / `fl2va`；参考生视频的 FastH3 Omni 是另一个整模，要 ComfyUI ≥ 0.42，0.37.2 上加载不了——原因见 `comfyui-nodes.md` §1）**——FastVideo 团队的蒸馏整模，固定 8 步，改步数会掉质量。ComfyUI ≥ 0.36 自带模板 `video_fastvideo_fasth3_t2v` / `video_fastvideo_fasth3_i2v`；权重是 HF `FastVideo/FastVideo-FastH3-Comfy` 的 `diffusion_models/fastvideo_fasth3_8step_v2_pruned_int8_convrot.safetensors`，文本编码器和两个 VAE 与 H3 共用。模板里的设置：`MiniMaxH3SigmaShift` 10 / 3、`res_multistep` + `simple` 8 步、`BlockSparseAttention`（VSA，`keep_percent` 10，从调度的 20% 处开始）。官方的定位是牺牲一些动作和音频保真换速度，用于草稿和迭代；它本身就是蒸馏模型，不再挂 Turbo LoRA（铁律 8）。4090 上没有实测，想用就拿同一张首帧、同一段提示词和 Turbo 那一档各出一条，比时间、口型和音质再决定（ComfyUI 官方 FastH3 教程，2026-11-21 读）。

### 更快的视频解码（三个轻量解码器，都要比 0.37.2 新的 ComfyUI）

官方视频 VAE 的解码器是 36 层的 ViT，按瓦片和时间块解码，是每条 take 里一段固定的开销（Sol 的模型卡：RTX 5090 上 768p × 5 s，官方解码器 12.5 s）。下面三个替代品的 latent 空间和官方 VAE 完全相同（同样的通道、归一化、时空压缩），所以**同一个 latent 可以先用轻量解码器看草稿，定稿再用官方 VAE 解码**。

| 解码器 | 文件（HuggingFace） | 大小 | ComfyUI 最低版本 | 它是什么、自述的效果 |
|--------|--------------------|------|------------------|----------------------|
| Sol-H3-VAE | `Comfy-Org/MiniMax-H3` 的 `vae/minimax_h3_sol_vae_int8_convrot.safetensors`（原版 `Efficient-Large-Model/Sol-H3-VAE`） | 1.99 GB | **0.44.0** | 24 层，蒸馏成整段一次解码（不分瓦片、不做时间重叠重算）。模型卡：5090 上 768p × 5 s 从 12.5 s 降到 5.0 s；和官方解码器比 PSNR 45.4 dB（留出的 latent）/ 38.2 dB（一条生成的 768p 片段）；占用随片段长度增长 |
| LynnReal light VAE | `Kijai/MiniMax-H3-experimental` 的 `minimax_h3_lynnreal_light_vae_int8_convrot.safetensors`（原版 `stdstu123/LynnReal-Onmi-light-vae`） | 2.14 GB | **0.39.0** | 26 层的蒸馏解码器，编码器不变。Kijai 的说明：解码约快 1.3 倍 |
| LightVAE Lite | 同仓库 `minimax_h3_lightvae_lite_vae_int8_convrot.safetensors` | 1.04 GB | **0.41.0** | 12 层解码器，编码器也剪过 |

- **0.37.2 上三个都不能用。** 版本是逐个 tag 对着 `comfy/sd.py` 查的：0.37.2–0.38.2 把解码器写死成 36 层，0.39.0 起才按文件里的层数建；剪过的编码器 0.41.0 起；Sol 的键名 0.44.0 起才认。在 0.37.2 的加载代码上实际试过（只用文件头部的形状）：LynnReal 的 26 层文件**不报错地加载成 36 层**，控制台刷 `Missing weight for layer decoder.transformer_blocks.26…35` 和一行 `Missing VAE keys`，缺的 10 层是未初始化的值，解出来的画面是坏的；Sol 和 LightVAE Lite 的文件是 `WARNING: No VAE weights detected, VAE not initalized.`。要用就先升级 ComfyUI（§6 的检查照做）；不升级就继续用 `minimax_h3_video_vae_int8_convrot`——它已经是量化过的版本（Kijai：比 fp16 解码快约 2 倍）。
- 用法（升级之后）：`VAELoader` 换个文件名就行，附带的工作流里是节点 119（`--set 119.vae_name=minimax_h3_sol_vae_int8_convrot.safetensors`；FL2VA 那几份是 `105:11`）。蒸馏的解码器和官方的不逐像素相同，建议只在草稿档用：草稿带 `--keep-latent`，选中的那条精修时仍由官方 VAE 解码。
- 三个都没有在这套流程里实跑过，速度是各自作者的数字、口径不同（Sol 的是它自己的引擎，不是 ComfyUI 里的耗时）。升级后第一次用，先拿同一条存下的 latent 用两种解码器各出一遍对比画面和耗时。

## 3. 明确不要叠加

- 任何两种蒸馏：lightx2v Turbo × PDD × HyperFlow × VDN turbo adapter × larryvrh × Turbo Fusion（它本身就是 lightx2v + Pika Flex + Larry v4 合并出来的，再叠其中任何一个等于叠了两遍）。
- Spectrum × EasyCache / LazyCache / T8 BlockCache / FirstBlockCache / ForecastCache（ComfyUI ≥ 0.50 自带的又一种跳步缓存，默认最多连跳 2 步；同样不进精修档、不上续接链）；任何 BlockCache × 核心 Block Sparse Attention；FirstBlockCache × 其它 double_block 替换。
- Kablex Ref2VA-VSA × Sage / Sol / 任何 attention override（抛错）。
- Veda × 核心 Model Sparse Attention；Veda 放在 KJ MemEff Sage 之前（收不到调用）。
- Spark-H3 × 第二个 attention 补丁；Spark-H3 × ComfyUI 0.37 / 0.41。
- VDN-H3 × Sol 调度补丁 / 社区 Turbo LoRA / `fast_kernels`。
- KJ `MiniMaxLowVRAMAttention` × Sage；KJ LowVRAM × sol-attn `Fused Modulation`。
- `--use-sage-attention` 启动参数 × KJ `Patch Sage Attention` 节点（重复 patch）。
- PDD × er_sde / res_multistep / 任何缓存 / shift ≠ 12/3。
- 8 步 Turbo × Spectrum / 任何 BlockCache（无命中）/ TE-Speed（失真）。
- 不安装：lihaoyun6 Cache（替换核心 `_forward`）、TE-Speed OSS（patch 核心 `model.py`，已装先 `python patch_model.py --revert`）、tl2012tl TE-Speed（闭源 .pyd）、xmarre Sol-H3（Windows 空转）、W4A4-VSA（24 GB 无需）、pottokao GGUF-TE（对 H3 无效）、HyperStep / TeaCache（无画质护栏）、AutoContext 整包（patch PackedLayout）。

## 4. 基准表（口径各异）

| 硬件 | 配置 | 分辨率 × 时长 × 步 | 耗时 |
|------|------|-------------------|------|
| 4090（用户） | ref2va pruned int8 + Turbo 8 步 + Sage | 864×480 × 10 s × 8 | 134 s |
| 4090（用户） | 同上，BlockSparse + kitchen + LowVRAM 代替 Sage | 同上 | 138 s（清晰度低 9%） |
| 4090（用户） | Sage + LowVRAM 同开 | 同上 | 第一步 693 s，不可用 |
| 4090（Kablex 自报） | Ref2VA-VSA 稀疏 + 4 步 | 1344×768 × 5 s × 4 | ≈72 s，13.5 GiB |
| 4090（VDN 第三方） | VDN-H3 8 步 | 1344×768 × 5 s × 8 | 135 s 热，18.5 GB |
| 4090（pxl-pshr Loop） | Ref2VA 8 步 Turbo / 25 步 | 1280×704 × 107 帧 | ≈4 min / ≈12 min |
| 3090（Spark 文档） | Turbo 8 步 + Spark vs 核心 Sol | 1344×768 × 5 s × 8 | 158 s vs 152 s |
| 4060Ti 16G（neng320） | 完整 int8 + Turbo 8 步 | 640×640 × 5 s × 8 | 391 s 基线 / 300 s +Sage / 195 s +TE-Speed（失真） |
| 4060Ti 16G（neng320） | pruned int8 + Sage | 1344×768 × 5 s × 20 | 360 s |
| 5090（duckyshell） | 20 步 res_multistep Sage → +FirstBlockCache Fast | 0.5 MP × 5 s × 20 | 58 s → 40 s |
| 5090（Saganaki22） | VDN-H3 | 1280×736 × 145 帧 | 17 → 13.9 s/it |
| 3090 Ti | FastVideo VSA topk 0.1 + 4 步 | 0.8 MP × 5 s × 4 | 采样 49 s（比 20 步快 10×）；Sage/CK 在 topk 0.1 下无增益，峰值 ~22 GB |
| GB10 int8（chiphoton） | Larry v4 6 步 vs 20 步 res_multistep | — | 端到端 2.2×，I2V 首帧 SSIM 0.8215 vs 0.8245（几乎无差） |
| L4 24 GB（kuhung 的 Colab 记录，2026-11-12） | int8_convrot（cu130）+ Turbo 8 步，`BasicGuider` | 960×544 × 5 s × 8 | 稳态 165 s（第一条含加载 244 s）；同一张卡上 I2V 首条 258 s、首尾帧 273 s |
| L4 24 GB（同上，旧版流程：CFG 3、20 步） | — | 960×544 × 5 s → 1344×768 × 5 s | 316 s → 875 s（**像素 ×1.98，时间 ×2.77**）；960×544 时去噪阶段显存 21.8 GB、峰值 21.9 GB（可用 22.0 GB） |
| RTX PRO 4000 24 GB（roangws 的基准，2026-11-28；每种配置只跑一次） | `fl2va_pruned_int8` + nvfp4 文本编码器，**不挂 Turbo 的 20 步** `res_multistep`，文生视频 | 1344×768 × 5.2 s × 20 | 整条 10.8 min（从启动到写完文件，含加载）；显存峰值 23.6 GiB，**内存峰值 28.0 GiB**。同一张卡接着做社区的 2K 重生成（latent 放大到 2560×1440 + 三步高 σ 重采）也跑通了：记录为 18.3 min、显存峰值 23.9 GiB |
| 5090 32 GB（同上） | 不量化的 bf16 底模（完整版还是 `pruned` 版数据里没有标），20 步，图生视频 | 1344×768 × 8 s / 15 s | 14.2–14.7 min / 37.9 min；内存峰值 77–87 GiB（作者另记：完整的 bf16 模型内存峰值 112–115 GB，64 GB 内存的机器失败）——不量化的权重吃的是系统内存，是另一个量级；24 GB 卡用 `pruned` int8 |
| 8×B300（NVIDIA Sol-H3） | 4 步蒸馏 + Ulysses | 1344×768 × 10 s | 3.7 s（数据中心，不可比） |

估算：同配置下耗时随 token 数近似线性偏超线性。视频 token 数 = (宽/32) × (高/32) × (5k + 2)，其中帧数 = 17k + 5（实测的 latent 形状，见 `comfyui-nodes.md` §1）：864×480 × 10 s 是 29,160，1344×768 × 10 s 是 72,576（2.49 倍）→ 2.5–3.5 倍时间（上表 L4 那一行是另一台 24 GB 卡上实测的同类放大：像素 ×1.98 对应时间 ×2.77，按同样的指数 2.49 倍像素约是 3.9 倍时间，即 134 s → 8–9 min，落在「5–10 min」这个外推区间的上半段）；二采的 1920×1088 × 10 s 是 146,880，又是一采的 2 倍——这就是 10 s 以上的段整段二采在 24 GB 上吃紧的原因。稀疏注意力的收益随时长增长，5 s 以内几乎无差。

## 5. 「为什么比别人慢」排查顺序

1. 分辨率与时长同口径？（多数「2 分钟 10 秒」是 480p–544p）
2. 还在跑 20 步 + CFG 分支？→ Turbo 8 步，CFG 1
3. LoRA 版本与分辨率匹配？（544p 版跑 768p 既慢又糊）
4. Windows：NVIDIA 控制面板关闭「CUDA 系统内存回退」（关闭后放不下会直接 OOM 报错而不是变慢，先确认模型 + 激活能放进 24 GB）；看「共享 GPU 内存」是否被占用
5. int8 DiT 权重是否 **100% 驻留 GPU**：差几百 MB 未全载，步时从 ~19 s/it 跌到 ~283 s/it；OOM 时降分辨率或减参考图，不要加 reserve；显存溢出到系统内存不报错只变慢：看 `nvidia-smi` **功耗**（util 100% 但功耗只有峰值 1/4 = 在搬数据），不信 `/api/system_stats`。Windows 上还有一种同样长相的停顿：显存刚好占满时，某一步会停上几分钟（占用 100%、功耗约 100 W、任务管理器的「共享 GPU 内存」里多出几百 MB），之后又恢复——`WASasquatch/ramp-comfyui` 的作者在 4090 上记录到的，他的办法是启动 ComfyUI 时加 `--vram-headroom 1`（让 DynamicVRAM 多留 1 GB 空着；0.37.2 有这个参数；加在哪里、怎么和别的「不动了」分开，见 §5b），四次里四次没再出现，而 `--reserve-vram` 不管用。本流程没有复现过：遇到「某一步突然停几分钟」先试这个参数，结果记进 `logs/machine-notes.md`
6. Sage 已生效？（控制台 patch 日志）是否与 LowVRAM 同开？是否启动参数和节点重复 patch？
7. 冷启动：第一条含 JIT 编译（Triton / Sage）与 34 GB 载入，8–14 min 属正常；任何稀疏 / Sol 节点换分辨率或时长都会重新 JIT
8. 系统内存 ≥ 64 GB？32 GB 时加 `--disable-pinned-memory`，TE 可放 CPU（约 +27 s/次）
9. PyTorch 是不是 **CUDA 13（cu130）** 的构建？int8 / nvfp4 的快速核在 comfy-kitchen 的 `cuda` 后端里，这个后端加载的是 CUDA 13 的 cuBLASLt（comfy-kitchen 0.2.35 源码）；官方模型仓库的说明也是「能用 cu130 的 PyTorch 就优先 `int8_convrot`，不能用才退到 `fp8_scaled`」。看 ComfyUI 启动日志里的这一行：`Found comfy_kitchen backend cuda: {'available': True, …}`——是 `False` 的话后面写着原因，int8 权重就走慢路径。同一段日志里还有一行 `Native ops: …, emulated ops: nvfp4, mxfp8`：4090 上这是正常的。NVFP4 的原生运算要显卡的计算能力版本 ≥ 10（RTX 50 系；4090 是 8.9），不够时 ComfyUI 把这种格式记成「模拟」——权重仍按 NVFP4 存着（文本编码器文件还是 15.7 GB），每一层用到时解回计算精度再算（0.37.2 `comfy/model_management.py` 的 `supports_nvfp4_compute`、`comfy/ops.py` 的 `get_disabled_quant_formats`）。所以「NVFP4 的文本编码器要 50 系」的说法只对原生加速成立：它在 4090 上能用，文本编码每个提示词只做一次，慢一点不碍事（一台 V100 上实跑过这个文件，`yilives/minimax-h3-v100-guide`）；`int8_tensorwise` 不在「模拟」之列。官方便携版的默认包（`ComfyUI_windows_portable_nvidia.7z`）自带的就是 cu130；带 `_cu126` 的那个包是给 10 系及更老的显卡的，4090 不要用它。另外：显卡功耗墙拉满
10. 单段超过 328 帧？**4090 单段帧数上限 328 帧**（19×17+5）：345 帧有 6/7 概率个别 step 停滞 2.5–4.8×、整段慢 3–17×；1280 宽改 **1216** 让 VAE 解码 tile 28→24、总时长 −15%；VAE tile 保持 256（512+ 不更快且 PSNR 40→21 dB 出格子）
11. 采样期间在轮询 ComfyUI HTTP？每次停 18–43 s，`comfy_submit.py --poll` 设 ≥ 20 s（脚本记的耗时取自 ComfyUI 历史记录里的起止时间戳，不含排队和轮询的等待；`run.json` 里 `seconds` 是执行时间、`wall_seconds` 是从提交到取回）；驱动 ComfyUI 时每 N 个任务 `POST /api/free {"unload_models":true,"free_memory":true}`（`comfy_submit.py --free-every N`）；`/api/history` 与 `/api/queue` 连续 3 次都查不到才判丢失（脚本已内置：受理后先把 `prompt_id` 写进 `<take>/handle.json`，中断后原样重跑会先查这两个接口再决定是否重提）；H3 不与其它 GPU 任务并行；计时读 `/api/history` 执行时间。接口地址一律带 `/api` 前缀：ComfyUI 0.50 起不带前缀的写法会打印弃用警告并将被移除，带前缀的在 0.37.2 上同样有效（脚本已经都这样写；自己另写工具时照此）
12. 同配置耗时涨到 1.8× 立即重启 ComfyUI（CUDA 崩溃前兆）；杀毒软件只对 ComfyUI 与模型目录加排除项，不要整体关闭

### 5b. 某一步不动了：先分清是哪一种

三种情况在任务管理器里长得很像（GPU 占用 100%、显卡却不热），处理办法正好相反——一种该等，一种该停掉重来，一种等也白等。先看两样东西：ComfyUI 控制台最后几行（进度条的 `s/it`、有没有新的一行），和显卡的功耗——另开一个命令行窗口跑 `nvidia-smi --query-gpu=utilization.gpu,power.draw,memory.used --format=csv -l 5`（每 5 秒一行；4090 满载时功耗在三四百瓦）。

| 看到的 | 是哪一种 | 怎么办 |
|--------|----------|--------|
| 前面几步都正常，**某一步**突然停住，之后自己恢复、后面的步又正常。停着的时候：占用 100%、功耗约 100 W，任务管理器「共享 GPU 内存」只多出几百 MB | 显存刚好占满时 DynamicVRAM 的停顿（§5 第 5 条） | **等**。`WASasquatch/ramp-comfyui` 作者记录到的两次是 4 分钟和 18 分钟，都自己恢复了。这条片段出完后给启动命令加 `--vram-headroom 1`（下面「启动参数加在哪里」），再出一条看还有没有 |
| **每一步**都慢了十几倍，但一直在走（`s/it` 从十几秒变成几百秒）；占用 100%、功耗只有满载的四分之一左右；「专用 GPU 内存」顶满，「共享 GPU 内存」占了好几个 GB | 模型没能全部放进显存，溢出到系统内存（驱动的「CUDA 系统内存回退」；§5 第 4、5 条） | **停掉重来**：照这个速度，一条本来十分钟的片段要两个小时上下。在 ComfyUI 里取消这条任务，减参考图、降画布或缩短这一段再出；在 NVIDIA 控制面板把回退关掉，以后放不下会直接报错，不会悄悄变慢 |
| 占用掉到接近 0%、功耗回到待机，控制台不再出新的一行；或者控制台窗口停在 `Press any key to continue`、甚至已经没了 | 进程卡死，或者已经崩了 | **不用等**。关掉 ComfyUI 重新启动，把刚才那条 `comfy_submit.py` 命令原样再跑一次——它先去查这条任务还在不在，丢了才重新提交（§5 第 11 条） |
| 这次启动后的第一条片段，开头十来分钟没有进度条 | 冷启动：载入 34 GB 模型 + JIT 编译（§5 第 7 条） | 正常。磁盘在读、内存在涨就是在加载；第二条起才算速度 |
| 进度条走完了，文件还没出来 | 在解码和存视频 | 正常，等它存完 |

- **等多久算卡死**：先知道这台机器正常是多少——同样设置的上一条片段在 `run.json` 里的 `seconds`，或者控制台的 `s/it`。第一种停顿（占用 100%、功耗 100 W 上下），别人见过的最长是 18 分钟；所以这副样子持续了半小时以上还不恢复，就当它不会自己恢复了，按第三种处理。这个「半小时」是从那两次记录推出来的，不是测出来的界线，以这台机器自己的记录为准（`logs/machine-notes.md`）。脚本自己等一条片段的上限是两小时（`--timeout`，到点只是不再等，任务还在 ComfyUI 里跑）。
- **事后还能查到什么**（昨晚的事，今天才来问）：能查的不多，所以下次先把记录开着。① 那条片段总共用了多久：它的 `run.json` 里的 `seconds`，和同样设置的上一条比——只多出十几分钟是第一种（某一步停了一阵），整条是平时的十来倍是第二种。② ComfyUI 的进度条只在控制台窗口里：窗口还开着就往上翻，采样那一行结束时方括号里是这一段的总用时和平均 `s/it`（平均数，看不出是哪一步）；0.37.2 默认不写日志文件（按源码：不加 `--verbose <级别> <文件>` 就没有，加了也不含进度条）。③ 任务管理器的「共享 GPU 内存」事后查不到。**下次留证据**：出长片段时另开一个窗口，把显卡状态每 5 秒记一行到文件里——`nvidia-smi --query-gpu=timestamp,utilization.gpu,power.draw,memory.used --format=csv -l 5 > logs\gpu.csv`（Ctrl+C 停）。事后看功耗那一列：中间有一截掉到 100 W 上下、前后都是三四百瓦，是第一种；采样期间一直只有满载的四分之一，是第二种。
- **启动参数加在哪里**（便携版）：解压目录里的 `run_nvidia_gpu.bat`，用记事本打开，第一行是 `.\python_embeded\python.exe -s ComfyUI\main.py --windows-standalone-build`——参数接在**这一行的末尾**，空一格：`… --windows-standalone-build --vram-headroom 1`。建议把这个文件复制一份改名（比如 `run_h3.bat`）再改，原来的留着对照；改完关掉 ComfyUI、双击新的那个启动。有没有生效：`check_setup.py` 的 `started with:` 一行会把这次启动带的参数原样列出来。本文提到的其它启动参数（`--use-ck-attention`、`--disable-pinned-memory`、`--cache-none`）也是加在这里。
- 第一种和第二种都没有在这套流程里复现过（没有真显卡）：上面的特征来自那位作者的记录和§5 第 5 条引的实测，遇到时把看到的占用、功耗、共享内存和停了多久记进 `logs/machine-notes.md`。

### 5c. 一整晚无人值守地跑：`queue_episode.py`

`comfy_submit.py` 一条命令只做一个段。全集的草稿（或者全部精修）排成一队、人去睡觉，用 `scripts/queue_episode.py`。它不是另一套提交方式：队里的每一条片段仍是一次 `comfy_submit.py`，文件夹、`run.json`、`logs/takes.csv` 和手动做的一模一样；排什么取自 `project_status.py` 给每一段的「下一步」（同一个工作流、同样的 `--set` / `--lora` / `--crf`）。

**睡前，按顺序**：

1. 把队列不会替你做的事做完：首帧和关键帧（`plan_stills.py`）、音色样本（没有录音的角色，要先抽他第一次开口的那一段并采纳，SKILL.md 第 5 步）、`build_prompts.py … --allow-planned`（不带这个开关，`continuity` 写着 `@observed` 的段不会建——它要接的上一段还没采纳——队里就只剩不接上一段的那几段）。还缺东西的段会被列出来、写明缺什么，然后跳过：**预览的第一行写的是排了几段、几条，先数一数是不是你要的那么多**，少了就看下面 `not queued:` 那几行。
2. ComfyUI 开着，并且今天已经手动出过一条——冷启动和「模型在不在」不要留到夜里才发现。
3. 预览：`queue_episode.py episodes/ep02.json --drafts 4 --dry-run`（精修是 `--refine`；只做几段加 `--segments s03,s05`）。它列出每段排几条、每条大约多久、合计到几点做完、放片段的盘还剩多少：
   ```
   queue 48f032bf0c2f for episodes/ep02.json: 8 segment(s), 32 take(s) -> 32 to run
     s01   draft       seeds 1001-1004   0 there, 4 to run   about 25 min (376 s per take)   [h3_ref2va_sage.api.json]
     …
   sampling time: about 3 h 20 min for 32 take(s) - done near 03:40 if started now (queueing and model loading come on top)
   ```
   每条的用时取自 `logs/takes.csv` 里同一个工作流已经出完的片段（中位数，换算到这一段的帧数和画布）；这台机器还没出过片就没有数字——先手动出一条。上面例子里的数字是示意，不是实测。
4. 确认：同一条命令把 `--dry-run` 换成 `--confirm <预览给的编号>`；要它在几点之前收工加 `--until 07:30`（正在跑的那一条做完，不再开新的）。预览之后**分镜文件**动过（改了一句台词、采纳了一条片段都算），整条 `--confirm` 被拒绝，退出码 2，什么都不排：再预览一遍拿新编号，已经做完的片段留着、会被跳过。分镜没动、只是某一段的提示词或参考图变了：轮到那一条时它被拒绝并记下来，其余照做——两种情况都不会按别的东西去做。
5. Windows：脚本运行期间会请求系统不要睡眠。它拦不住 Windows 更新的重启（当晚把更新暂停），笔记本合上盖子照样睡；命令行窗口别关。

**它自己会停下的情况**——每一种都写明原因和接着做的命令：到了 `--until` 的时间；连续 `--max-failures` 条失败（默认 2：第三条多半是同一种死法，不如停下等人看）；ComfyUI 不应答了；某一条远超预计时间还在服务器上（可能卡死了，§5b，后面的不再往上排）；放片段的盘剩余不到 `--min-free-gb`（默认 2 GB）；Ctrl+C。**单独一条失败不会让它停**：记下来，接着做下一条。

**第二天早上**：`queue_episode.py --report logs/queue/ep02_<编号>.json` 看做了几条、哪条失败、为什么停；再跑 `project_status.py episodes/ep02.json` 看每段现在有几条草稿和下一步。没做完的：把同一条 `--confirm` 命令再跑一遍——做完的跳过，提交了还没取回的取回，失败的重试。**先续跑、后采纳**：采纳会改分镜文件，旧编号随之作废（第 4 步）；已经采纳了几条就再 `--dry-run` 预览一遍、用新编号——采纳了的段不再排，别的段做完的照样跳过。

**队列跑着，想插一条**：直接在另一个命令行窗口照常跑 `comfy_submit.py`，不需要「插队」开关。队列一次只往 ComfyUI 上放一条，放下一条要等这一条取回；你提交的那条排在正在做的这一条后面，下一个就轮到它，队列的下一条排在它后面。插一两条没事。连着插很多条，队列自己那一条从提交算起超过预计用时的 4 倍（不足半小时按半小时算）还没做完，会被当成卡住而收工——那就让它停，之后把同一条 `--confirm` 再跑一遍。（ComfyUI 的 `/prompt` 本身认 `front` 和 `number` 两个排序字段，0.37.2 的 `server.py` 里读到的；只有在网页上一口气排了很多条、又想让某一条先做时才用得上，本 skill 的脚本不发这两个字段。）

**顺序**：先精修、后草稿。草稿默认一段一段做（同一段的几个 seed 连着出，ComfyUI 留着这一段编码好的提示词和参考）。担心一晚上做不完就加 `--order round`：每段先各出一条、再各出第二条——每条都要重新编码，整体慢一些，但到点停下时每段都有候选可挑。

**一段几个 seed**：铁律 10 的「2–3 个」是建议（再往上加，多出来的命中机会抵不上多花的时间），不是上限；`--drafts 4` 照做。

**它不做的事**：不建提示词、不出图、不采纳；不顶替已有的片段——某条的落点文件夹里已经有另一次运行的结果时，这一条不排，预览里写明（要在旁边另出一组，给 `--seed 2001` 换一组 seed）；预览里带 `WARNING` 的条目不跑。

**不用这个脚本、自己写批处理时**要知道 `comfy_submit.py` 的退出码：0 = 这一批都成功；1 = 有片段失败、没出文件、等超时了或服务器把任务丢了；2 = 什么都没提交（预检不过、工作流被拒、连不上、`--confirm` 的编号对不上）；130 = 被中断（任务还在服务器上跑）。所以用 `&&` 把八条命令串起来，第一条失败的片段就让后面全部不跑；要让后面的照常跑，用 `;`（PowerShell）或 `&`（cmd）分隔。每条命令各有各的 `--confirm`。另外，ComfyUI 被关掉之后脚本不会干等到 `--timeout`：连续几次连接被拒就判定服务器不在了，退出码 1。

**核对过的范围**：对着一个只会应答接口的测试服务器，跑通了预览、按编号确认、连续失败即停、续跑、到点停、服务器关着时的表现。**没有在真的 ComfyUI 上跑过一整晚**，Windows 的防睡眠调用也没有在 Windows 上执行过——第一次用先排两三条，人在旁边看它走完。

## 6. 升级 ComfyUI

**先说结论**：附带的工作流、文档里的每一个 `--set` 和每一个数字，都只在 0.37.2 上验证过。2026-12-25 把 v0.37.2 和 v0.50.0 两份源码逐项比过（下表），节点接口上没有会让附带工作流失效的改动；但**没有在 0.50 上出过一条片**。所以升级是「并排装一份、验收过了再换」，不是在唯一能出片的那份上直接升。

| 哪一层 | 0.37.2 → 0.50.0 变了什么 | 对这套流程意味着什么 |
|--------|--------------------------|----------------------|
| 脚本和 ComfyUI 之间的接口 | 脚本只用带 `/api` 前缀的地址，两个版本都认。0.50 起不带前缀的写法会在控制台刷 `[DEPRECATION WARNING]`——那是别的工具或自己写的脚本，本 skill 的脚本没有这种写法。脚本调用的八个接口里，五个的处理代码两版一字不差（`/system_stats`、`/object_info`、`/queue`、`/history/<编号>`、`/free`），另外三个（`/prompt`、`/upload/image`、`/view`）有改动，但脚本发送和读取的字段都没动 | 不用改 |
| 附带工作流用到的节点 | 19 个工作流一共用到 46 种节点。其中 40 种是核心节点：34 种的输入定义一字不差；另外 6 种（`CLIPLoader`、`VAELoader`、`CreateVideo`、`SaveVideo`、`SaveImageAdvanced`、`FluxKontextMultiReferenceLatentMethod`）只是多了选项或可选输入，工作流里填的值都还在。没有哪个输入被改名或删掉。剩下 6 种来自节点包（KJNodes 的两个 Sage 节点、ResCascade、LBH），要看节点包自己 | 预检按理能过；三个节点包在 0.50 上按源码核对过、没有运行（下面「怎么升」第 3 步） |
| 片段存盘的质量 | 不设置时：0.37.2 按 H.264 CRF 23 存，0.39.0 起改成 18（0.50.0 的源码：没给质量时 H.264 取 18）。`--crf` 写的那几个输入（`format` → `codec` → `encoding` → `crf`）在 0.50.0 里名字和取值范围都没变，只是界面上的默认值从 23 变成 18、多了一个 ProRes 选项 | 新版本上不加 `--crf` 存出来的草稿比旧版本的好一些；要进成片的片段照旧加 `--crf 16`（成片阶段用的就是 16）。旧版本上已经存好的片段不会因为升级而变——要补 CRF 的还是照 `quality-pipeline.md` §2 重跑二采 |
| 节点底下的模型代码 | 改动大：H3 的模型、视频 VAE、文本编码器、采样和显存管理都动过（`comfy/ldm/minimax/model.py` 784 → 918 行、`vae.py` 805 → 1057 行，`model_management.py` 有三百多行不同、`model_patcher.py` 一百多行） | **同一个 seed 在两个版本上不保证出同一个画面**；耗时和显存占用也可能和记下的不一样 |

**升了能换来什么**（都没有在这套流程里用过；出处是 `comfyui-nodes.md` §1 的逐版本核对）——对「16:9、5–10 s 一段、参考图路线」这种片子，按用得上的程度排：
1. **不加 `--crf` 也按 CRF 18 存片段**（≥ 0.39）：只省掉一个容易忘的选项——0.37.2 上带着 `--crf 16` 存的，比新版默认的 18 压得还轻一点。
2. **官方的视频换人模板**（≥ 0.48，`beyond-h3.md` §0b）：带滑窗和放大，模板自己写的范围是 4–15 s；0.37.2 上能用的是 LoRA 作者那份一次出完整段的工作流。那份在 24 GB 上出不了要的长度或尺寸、或者换不好时，才轮到它。
3. **官方滑窗长视频**（≥ 0.44，≥ 0.48 多了逐窗接续）：一次出比 15 s 更长的连续镜头。这套流程是分段出、靠末态接戏的，用不上；要一个不能切的长镜头时才值得（`continuity-long-video.md` §3）。
4. **更小、更快的权重**：6 bit 底模（≥ 0.38，省约 5 GB 显存）、Sol 解码器（≥ 0.44，省解码时间）、FastH3 Omni（≥ 0.42）。显存总是不够、或者解码那一步等得久时才相关；换底模等于换了一套出片设置，同样只在两集之间换。
5. **原生 latent 放大和 RelayVSR 像素超分**（≥ 0.44 / 0.45）：前一个和现在精修用的 LBH 放大是同一类东西；后一个是成片前「只要更大尺寸」时的可选一跳（`quality-pipeline.md` §5），在 0.37.2 上那一跳用 RealESRGAN ×2。都不是这套流程缺的能力。
6. **Forecast Cache**（0.50）：又一种有损的跳步缓存，精修档不用。
所以：现在的片子不缺这里面哪一样的话，升级换不来画质，只换来风险——做完手上这一集再说。缺第 2–4 条里的某一样，就按下面并排装一份。

**什么时候升**：两集之间。一集做到一半不要升——已经采纳的草稿是旧版本采的：
- 留了 latent 的片段不怕：latent 就是那条片段本身，二采从它起步。只是二采和解码用的是新版本的代码，同一集里先精修的和后精修的最好在同一个版本上做完。
- 没留 latent、靠 `--seed` 重跑一采的精修会受影响：重跑出来的可能不是当初选中的那个画面。
- 这两种情况提交预览都会多一句 `Note: that take was made on ComfyUI 0.37.2, this server is 0.50.0 …`，看到它先停一下。

**怎么升——并排装一份**：
1. 新版便携包解压到**另一个文件夹**（比如 `D:\ComfyUI_050\`）。原来那份一个文件都不动，随时能开回去。包在 GitHub `Comfy-Org/ComfyUI` 的 Releases 页、`v0.50.0` 那一条下面：按 0.50.0 的发布脚本，默认的 NVIDIA 包叫 `ComfyUI_windows_portable_nvidia.7z`（Python 3.13 + CUDA 13.0；同一页另有文件名带 `_cu126` 的 CUDA 12.6 构建，4090 用默认的那个）——文件名是从发布脚本读的，那个页面没有打开过。`.7z` 用 7-Zip 解。
2. **模型不用再下一遍**：在新的那份里，把 `ComfyUI\extra_model_paths.yaml.example` 复制成 `ComfyUI\extra_model_paths.yaml`（和 `main.py` 在同一个文件夹；两个版本的示例文件一样），内容只留这一段，`base_path` 指向**原来那份**的 `ComfyUI` 文件夹：
   ```yaml
   comfyui:
       base_path: D:\ComfyUI_windows_portable\ComfyUI\
       diffusion_models: models/diffusion_models/
       text_encoders: models/text_encoders/
       vae: models/vae/
       loras: models/loras/
       latent_upscale_models: models/latent_upscale_models/
   ```
   这五行是附带工作流用到的全部种类；还有别的模型要共用（`checkpoints`、`upscale_models` 等），照示例文件的写法再加一行。示例文件里的 `custom_nodes:` 一行不要抄——节点包的依赖是装在各自那份 Python 里的，两份不能共用。启动日志里出现 `Adding extra search path loras D:\…` 这样的行，就是读到了；`fetch_models.py --comfyui <原来那份的 ComfyUI 目录>` 照旧指向放模型的那一份。
3. **节点包在新的那份里重新装**：KJNodes、ResCascade、LBH（§0b 的装法）。SageAttention 的 wheel 要按**新的那份**的 PyTorch 重新挑（§0b 那三步）：两个版本的默认 NVIDIA 便携包都是 Python 3.13 + CUDA 13.0 的构建，但 PyTorch 是打包当时的版本，两份不一定相同——以 `python_embeded\python.exe -c "import torch; print(torch.__version__)"` 的输出为准。
   这三个包在 0.50.0 上能不能用，2026-12-25 按源码核对过（没有运行）：拿三个包当天最新的代码（KJNodes 1.5.6、ResCascade 0.1.1、LBH 2026-11-10 的提交），把它们引用的 ComfyUI 函数和类逐个到两份源码里找——ResCascade 23 个、LBH 61 个，在 0.50.0 里都在，参数也没变；精修节点认的条件字段（首尾帧 `minimax_keyframes`、参考 `minimax_refs`）名字和结构没变。两个 Sage 节点里，`PathchSageAttentionKJ` 走的是 ComfyUI 留给节点包的注意力替换口，两个版本都认；`MiniMaxH3MemoryEfficientSageAttentionPatch` 是把 H3 每一层自注意力的计算整个换掉，它依赖的那个类在 0.50.0 里属性和调用方式没变。**这只说明加载和调用时不该报错，不说明速度和画面和旧版本一样**——所以下面验收的第 11 项和第 7 项不能省。
4. **一次只开一份**：一块 4090 放不下两套模型。先关旧的再开新的；端口都是 8188，脚本和项目文件夹不用动。原来那份的启动参数（`run_nvidia_gpu.bat` 里加过的）记得照样加到新的那份（§5b）。
5. **验收**（都在新的那份上，照 `assets/first-run-checklist.md` 的编号）：
   - 第 1 项 `check_setup.py`：开头 `ComfyUI <版本>, Python …, PyTorch …` 一行是新的版本号；`h3_ref2va.api.json` 是 `READY`；「to look at」下面没有带 `!` 的行。节点包没装好在这里就会看出来。
   - 第 2、2a 项：连通测试和 `--crf`（几秒，不用模型）。
   - 第 3、4 项：冒烟测试和预检。
   - 第 6 项：基线计时两条，和 `logs/machine-notes.md` 里旧版本的数字比——慢了、或者显存放不下了，都算没过。
   - 第 11 项：精修一条（ResCascade 和 LBH 是不是真能跑，只有这一步看得出来）；用 Sage 的再做第 7 项。
   - 全过了，新的一集就在新的那份上做，并在 `logs/machine-notes.md` 开头改掉版本号；有一项不过，关掉新的、开回旧的，损失只是这一个下午。新版本上做完第一集之前，旧的那份别删。

**预检在新版本上报错怎么办**：
- 报某个节点**缺一个必填输入**（以后的版本可能出现）：用 `--set <节点编号>.<输入名>=<值>` 补上——`--set` 可以加工作流文件里原来没有的输入，服务器开着时会按节点定义核对名字；值取 ComfyUI 界面里这个节点的默认值。补对了就把这条 `--set` 记进 `logs/machine-notes.md`，以后每次带上。
- 报**没有某个节点**：是节点包在新版本上没加载成功——看 ComfyUI 启动日志里它的 `IMPORT FAILED` 一行；等节点包更新，或者留在旧版本。
- **不要「从新模板重新导出一份」来代替附带的工作流**：官方的 H3 模板 2026-12-23 重写过（`comfyui-nodes.md` §2），导出来的没有这份 skill 加的东西（768p 的 8 步 Turbo 接线和开关、Sage 节点 `200` / `201`、精修的 `300` / `311`），节点编号也不同——文档里所有的 `--set 136.…`、`--set 146.value=…` 都会对不上。真要基于新模板重做，按 `comfyui-nodes.md` §3 从头做一遍，并把用到的编号逐个核对。

**别的节点包的版本窗口**（装了才相关）：Spark-H3 跳过 0.41（要 0.38.x–0.40.x 或 0.42.x–0.44.x）；Motion-Context 启动时自检、拒绝不匹配的核心；Spectrum 需 ≥ `e377e263`；Veda ≥ 0.38；HyperFlow 在 0.37 有「Model Initializing」卡住的报告（诊断 `--disable-fast-disk`）；FeiHou 流式块模式不与 kitchen 同用；核心 INT8 已进主线（旧 I8Fast 文件要转换）。升级能换来什么，见 `comfyui-nodes.md` §1「原生节点从哪个版本开始有」。

**出图与出视频分实例**：comfy-kitchen ≥ 0.2.36 的 `--use-ck-attention` 会让 Qwen-Image 2.1 在 mask 存活 token > 64 时崩图（社区报告）。如果你的 H3 实例是带这个参数启动的，出图另开一个不带它的 ComfyUI；H3 这边带不带，按 §0b 的办法实测后固定。

## 7. 下载清单（HuggingFace，澳洲可直连）

**附带工作流要的文件**用 `fetch_models.py --comfyui <ComfyUI 目录> --download` 下（它按 `assets/workflows/models.json` 核对大小和 SHA-256，断了能续）。**下面标着「可选」的文件它不认识**——那张清单只收附带工作流实际加载的文件——要自己下。Windows 自带的 `curl.exe` 就行（在 PowerShell 里要写全 `curl.exe`，单写 `curl` 是另一个命令）：

```
curl.exe -L -C - -o "<ComfyUI 目录>\models\loras\<文件名>" "https://huggingface.co/<仓库>/resolve/main/<文件在仓库里的路径>"
certutil -hashfile "<ComfyUI 目录>\models\loras\<文件名>" SHA256
```

`-C -` 是断点续传：中断后把同一行再跑一次。下完先比大小、再比 `certutil` 打印的 SHA-256 开头和下面写的是不是一样——没下全的文件是「header too small」和加载失败最常见的原因。例：Turbo Fusion 的轻量版，仓库 `lightx2v/Minimax-H3-Turbo-Fusion`，路径 `pruned/minimax_h3_ref2v_turbo_fusion_8step_v1.0_lite_r32_pruned_comfyui.safetensors`。

- Comfy-Org/MiniMax-H3：`diffusion_models/minimax_h3_{ref2va,fl2va}_pruned_int8_convrot.safetensors`、`text_encoders/qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors`、`vae/minimax_h3_video_vae_int8_convrot.safetensors`（或 `…_fp16`）+ `vae/minimax_h3_audio_vae_fp32.safetensors`；`loras/` 里是官方模板默认挂的三个 LoRA（`fl2v_turbo_4step_v1.0_768p`、`fl2v_turbo_8step_v1.0`、`ref2v_turbo_4step_v0.1`）
- lightx2v/Minimax-h3-Turbo（文件名都带 `_comfyui_bf16.safetensors` 的才是 ComfyUI 用的）：Ref2V `minimax_h3_ref2v_turbo_8step_v1.1_768p`（草稿档默认）、`…ref2v_turbo_4step_v1.0_768p`、`…ref2v_turbo_4step_v0.1`（544p 档）；FL2V `minimax_h3_fl2v_turbo_8step_v1.0_768p`（默认，配 shift 6 / 3；`v1.2_768p` 更新但配不了 `pruned` 底模，见 `comfyui-nodes.md` §1）、`…fl2v_turbo_4step_v1.3_768p`、`…fl2v_turbo_8step_v1.0`（544p 档）
- lightx2v/Minimax-H3-Turbo-Fusion（可选对比，见 §2）：只取 `pruned/` 目录下带 `_pruned_comfyui` 的文件——轻量版 `pruned/minimax_h3_ref2v_turbo_fusion_8step_v1.0_lite_r32_pruned_comfyui.safetensors`（818,925,468 字节，`425d1c1c`；先下它，§2），或完整版 `pruned/minimax_h3_ref2v_turbo_fusion_8step_v1.0_pruned_comfyui.safetensors`（5,220,193,444 字节，sha256 以 `8208de8c` 开头）；4 步的两个文件名把 `8step` 换成 `4step`，大小相同（sha256 没有记）；放 `models/loras/`。只给 Ref2VA 用
- WAS/Minimax-h3_Singularity_v3_lora（可选，动作镜头用，见 `lora-and-style.md` §3）：`minimax_h3_singularity_v3_lora_r16_bf16.safetensors`（155,133,616 字节，sha256 以 `cfbf31d3` 开头）
- akatz-ai/MiniMax-H3-Character-Swap-LoRA（可选，视频换人，见 `beyond-h3.md` §0b）：`h3_character_swap_v1.5.safetensors`（155,110,792 字节，sha256 以 `8f2c3c3e` 开头；模型卡推荐的版本）和 V1 的 `h3_character_swap_pro4500_1000.safetensors`（155,110,320 字节，`4b2a3f42`；作者那份只用自带节点的工作流 `examples/H3 Character Swap v1 Ref2VA.json` 选的是它）
- larryvrh/MiniMax-H3-Turbo-Lora：`minimax_h3_turbo_v4_step600_ema.safetensors`（FL2VA 4 步备选，漫剧友好）
- alibaba-pai/MiniMax-H3-Acc-LoRAs（PDD 8 步；新版 ComfyUI 原生 LoRA-bank 可直接加载，旧版用 Jalen-Brunson 节点或 aptech0081 重打包）
- LBH-123-AI/Minimax_h3_latent_Upscaler（latent 二采权重：`minimax_h3_latent_upscaler_3d_conv_v1/minimax_h3_latent_upscaler_3d_conv_v1_fp16.safetensors`，约 0.7 GB，放 `models/latent_upscale_models/`；官方仓库 `Comfy-Org/MiniMax-H3` 的 `latent_upscale_models/minimax_h3_latent_upscaler_3d_v1_bf16.safetensors` 是同一个网络的 bf16 存法——文件头逐个张量对过，名字和形状全同——本流程校验的是 LBH 的 fp16 这一份，不用两个都下；节点装 GitHub `LBH-123-AI/Comfyui_Minimax_h3_latent_Upscaler` 原版，不装 xmarre `-Plus` 分支）
- lihaoyun6/MiniMax-H3-Ref-Patch（FL2VA 仿 Ref2VA）
- alibaba-pai/MiniMax-H3-Fun-Controlnet-Union（姿态 / 深度 / 边缘控制）
- Imagineer13/H3-Anti-Burn-LoRA（仅续接链上的皮肤斑点修复）
- DMAD 4-step LoRA 在 `Kijai/MiniMax-H3-experimental/loras/minimax_h3_DMAD_4step_full_lora_avg_rank_39_bf16.safetensors`（同目录有 PDD Acc-8Step FL2VA/Ref2VA、flashgen 4-step、open_regenerate_2k_refiner r16；2026-11-23 再看时还有 PDMD 2 步 / 4 步、NVIDIA LongLive-Plug 的 4 步版 `minimax_h3_ELM_longlive_plug_4step_lora_bf16`（原版 `Efficient-Large-Model/LongLive-Plug-MiniMax-H3-few-step`，作者写明不要和它的 CFG 蒸馏版叠用）、TaoMate FL2VA 3 步——都是又一种蒸馏 LoRA，和 Turbo 二选一、不叠（铁律 8），本流程没有试过；同一个仓库里的 `…_w4a8_mixed` / `wip/…_w6a8_g32` 是更低比特的底模，`minimax_h3_lynnreal_light_vae_*` / `minimax_h3_lightvae_lite_*` 是轻量视频 VAE，都要比 0.37.2 新的 ComfyUI，见 §2「更快的视频解码」和 `comfyui-nodes.md` §1 的版本表）
- 权重下载源核实：X2 Detail VAE 有官方 `_int8_convrot` 版；lightx2v Turbo-SLA 实为 `fl2v_turbo_4step_v0.1_768p_sla_comfyui_bf16`；FastVideo FastH3 此前是私有仓库，2026-11-21 复查已公开（HF `FastVideo/FastVideo-FastH3-Comfy`，用法见上文 FL2VA 一节的可选项）
