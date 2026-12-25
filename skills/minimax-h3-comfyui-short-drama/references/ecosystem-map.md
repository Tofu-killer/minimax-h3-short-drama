# 生态地图：这件事 GitHub 上谁做得最好（2026-11；2026-12-25 补了一个月的增量）

> 1750+ 个 H3 相关仓库里精读了 ~300 个，目录在仓库 `docs/13-github-survey/00-catalog.md`，逐仓库评级在 `01–11`（路径相对仓库根；单独安装 skill 时看 https://github.com/Tofu-killer/minimax-h3-short-drama/tree/main/docs/13-github-survey ）。本表只列「采用 / 试用」与明确「跳过」。星数为抓取时快照。

| 需求 | 采用 | 试用 / 观望 | 跳过（原因） |
|------|------|------------|------|
| 官方权威 | MiniMax-AI/MiniMax-H3（权重、提示词指南、9 个 skill）；MiniMax-AI/awesome-minimax-h3-integration（生态索引）；Comfy-Org/workflow_templates | wildminder/awesome-minimax-H3（社区性能报告） | — |
| 单节点多模式 | nkxx188/ComfyUI-MiniMaxH3-Easy（MIT，`@`/`#`/`---`，Context Segments） | FX-FeiHou/Easy-H3（GPL，流式块不与 kitchen 同用） | yusu-02、Goldlionren JR（重） |
| 导演台 / 时间线 | seesee75-commits/ComfyUI-MiniMaxH3-Director（GPL，原生 Loop，带测量数据规则）；AIMixer Director 的二采配置 | Songssx TimelineDirector（规范好、GPL）、imbutus（linter 规则）、KadoBOT（烧焦测量表）、chanon obvpm（细但 7 个依赖） | huangserva（镜像）、j955229（停更）、karuvanan（外部程序）、rookiestar28（Windows-only 媒体）、TianyiDataScience（锁 0.34） |
| 段间续接 | 默认硬切；NikoDemon80/Motion-Context 0.7.1（不 patch）；knoic/PrefixStream（MIT，分支抽卡） | tritant Extender（改 8 步）、Herrgott v1.4（FL2VA 钉帧）、JGRFW AICG3D / WhaleTrans（先 2 段测试）、核心 `MiniMaxH3ContextWindows`（一个镜头超过 15 s 时；要 ComfyUI ≥ 0.44，≥ 0.48 多了逐窗接续，见 `continuity-long-video.md` §3 第 6b 条） | Multishot context_pin（版本冲突）、javawock7618 的 Context-Chain / Edit / Refiner / Bridge（GPL，单个界面节点包办一切，不适合脚本驱动）、Continuum / LongMedia（过重）、T8 Long Video（EXP）、h3-relay（Linux）、Smite79（禁再分发） |
| 注意力 / 加速 | KJNodes SageAttention 两节点；lightx2v Turbo 8 步 v1.1 768p | 核心 BlockSparseAttention（已合并 Sol/SLA/VSA；稀疏有损，只用于抽卡）、Veda（≥0.38，预测器按 1344×768 训练）、Spark-H3（Windows SM89 包，≥10 s 才有收益）、Spectrum / FirstBlockCache（仅 20 步链）、PDD-Acc（写实 A/B）、HyperFlow、VDN-H3（≥10 s）、lightx2v Turbo Fusion（2026-12：lightx2v 蒸馏 + Pika Flex + Larry v4 的合并 LoRA；`pruned` 底模只用它 `pruned/` 目录的文件，换掉 Turbo 而不是叠，见 `local-stack-and-acceleration.md` §2） | ModelsLab Turbo-RL（没有文档）、alisson-anjos H3-Text-Encoders（用小模型顶替文本编码器，条件有损，GPL）、QuantFunc（闭源、试用期）、knoic MaskAcceleration（无许可证）、核心 ForecastCache（≥ 0.50 的跳步缓存，和其它缓存同类：不进精修、不上续接链）、lihaoyun6 Cache、TE-Speed OSS、tl2012tl .pyd、xmarre Sol-H3、W4A4-VSA、pottokao GGUF-TE、Saganaki22 sol-attn（被核心取代） |
| latent 放大 / 精修 | LBH-123-AI latent upscaler（事实标准）+ tazmannner ResCascade（σ 0.45 二采） | Tr1dae（手搓二采）、bbaudio UltimateUpscale（长段分块）、RelayHires（漫剧）、Open-H3-Regenerate（接受重绘时）、官方模板自带的放大开关（≥ 0.44；从 σ ≈ 0.92 起，近乎重新生成，见 `quality-pipeline.md` §0） | xmarre LBH `-Plus` 分支（widget 错位）、HyRo34 / BobMcoy 的时间方向放大器（CC BY-NC 4.0，不能商用；要 ≥ 0.48） |
| 人脸 / 音频 | Carasibana FaceRefine；Adudeguyman AudioRefine；badgids ExactAudioLock | T8 audio-T8（62 节点，挑着用） | — |
| 角色卡 / 剧照 | matlod turnaround LoRA + MAINodes/T8 Contact Sheet；shootthesound Fizgig-H3-Still；lumosai8 OrbitSheets | tori29umai SingleFrame（姿势→角色）、astropuzzo Image-Studio | thaakeno H3-Studio（telemetry 目录） |
| ControlNet / 换人 | 核心 FunControl + alibaba-pai Fun-Controlnet-Union；maosika reshot | D3voz openjutsu、Saganaki22 Viggle、slmonker selflift、akatz-ai Character-Swap LoRA（照一段视频的动作把人换掉，声音重生成）：0.37.2 上用作者模型卡仓库里只靠自带节点的 V1 工作流，官方模板 `video_minimax_h3_character_swap` 要 ≥ 0.48（先走哪条、怎么做见 `beyond-h3.md` §0b） | akatz-ai Person-Remover LoRA（依赖的 H3 Relay 2.0 只在 Linux 上验证过） |
| 提示词工具 | 官方 h3-prompt-writing skill 为基准；见 `docs/13-github-survey/04-prompting-tools.md` | pytraveler Prompt-Rewriter（本地 GGUF 8B）、ruashots open-h3-ir、ethanfel Guide、1038lab Promptor | — |
| Agent skill / 流水线 | 官方 3d-animation-short-generator 骨架；TFboy1/oh-my-minimaxh3-director（驱动 ComfyUI 的脚本层）；chiphoton Codex-Drama（references / QC） | SwotAtmk/infinite-creation、qiukaihui/comfyui-auto-drama、lixiaoxiao9888 漫剧老李 skill（段缝规程、六锁）、jtydhr88/ComfyTV 的 h3-cinematic-director（镜头设计 / 连戏审计 / 单变量返修的分工清楚；它在提示词末尾加一串 `no …` 排除语，和本 skill 铁律 2 相反，不照搬）、senmanx novel-to-manju（漫剧风格表）、suihe1、Rimagination h3lite、SlavaSexton Agent-Kit | TapCanvas / reveric / cwp / zxcHolmes / iv-studio（云 API 或重工程）、Colab skill、游戏精灵类 |
| LoRA 训练 | shootthesound/Fizgig（Windows 一键，24 GB 可训） | AcademiaSD LoRAlab、Inline-Studio、GK-Nodes Dataset Builder | IAmIronMan42（8×A800）、raylight / LightX2V 多卡、X-MinimaxH3（许可证） |
| 可控性杂项 | ComfyUI-Dials（替代负面提示）；LanPaint（局部重绘） | VPack（≥0.38 带参考视频） | — |
| 局部重拍 / 给定音轨 / 快动作 | — | **WASasquatch/was-node-suite-comfyui 的 H3 套件**（2026-11，三十多个节点）：`H3 Repair Window` + `Repair Splice`（按时间窗重画）、`H3 Soundtrack`（给定音轨下出画面）、`H3 De-RoPE`（快动作拖影）、`H3 Low VRAM`、`H3 Tiles` / `H3 Upscale Video`、多段导演台与九种段间接法——参数见 `beyond-h3.md` §0b；只读过文档和源码 | — |
| 按参考逐个调强度 | — | WASasquatch/ramp-comfyui（MIT，2026-12）：`RAMP Reference (H3)` + `Apply RAMP (H3)`，某一张参考压不住或压过头时用，见 `beyond-h3.md` §0b；只读过文档和源码 | yaoliliu/BetterRef（只管 H3-Image 的出图节点，要 ≥ 0.45） |
| 社区整模 / 提取 LoRA | — | WAS 的 Singularity V3 LoRA 提取版（动作和观感更好、参考一致性更差，只用在动作镜头，见 `lora-and-style.md` §3）；kentskooking Motion LoRAs（MIT，FL2VA 的二维动画运动） | DataifyResearch Singularity V3 整模（观望：21 GB 起，作者自己的对比里参考一致性和时序稳定都变差） |
| 预演驱动的运镜 | — | code-video-model/CodeVideoModel（布局视频只在前 1/4 步当参考，接法见 `beyond-h3.md` §0b） | — |
| 部署指南 | neng320/minimax-h3-local-deployment（4060Ti 实测）、nimblecloud13 guides；kuhung/minimax-h3-colab-workflow（L4 24 GB 的实测耗时与显存，按 CUDA 版本选量化格式）；roangws/local-ai-video-gpu-benchmark（五张卡的整条耗时、显存与内存峰值，含一张 24 GB 卡，数字见 `local-stack-and-acceleration.md` §4） | ssssssanjiu turbo 指南、alesha-pro tools（3090 基准） | 各类 OneClick（锁版本） |

## 许可证注意

GPL-3.0：seesee75 Director、Songssx、FeiHou、xmarre Sol-H3、DaSiWa、lihaoyun6 Cache、javawock7618 的几个包、alisson-anjos H3-Text-Encoders。**CC BY-NC 4.0（不能用于盈利的片子）**：HyRo34 / BobMcoy 的时间方向放大器权重。禁止再分发：Smite79。无 license：Zzz1phyrf、Shrek3、T8 部分仓库、knoic MaskAcceleration、LucianoCirino side-by-side。MiniMax H3 Community License：所有官方权重与多数蒸馏 LoRA；本 skill 只引用结论，不打包这些代码。
