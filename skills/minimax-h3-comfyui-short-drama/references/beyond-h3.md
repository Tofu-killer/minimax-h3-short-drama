# H3 之外：什么镜头该换模型，别的工作流里哪些做法能搬进来

> 依据 `docs/14-ai-video-workflows/`（2026-11 对整个 AI 视频领域现有工作流的调研）：`01` 开源模型的 ComfyUI 工作流、`03` 商业模型与创作者实战、`04` 声音与后期、`05` 一致性与分镜生图。节点是否存在已用 ComfyUI v0.37.2 与 v0.46.2 源码逐个核对；**耗时、画质与价格结论全部来自他人机器或官方标价，没有在本机 4090 上实测，也没有实跑任何云端模型**，换模型前先做同分镜单段样片 A/B。

## 0. 先判断要不要离开 H3

有中文对白的剧情段是 H3 的主场：音画同生、`<d>` 对白、9 图 + 音色参考、单次多镜头，本地开源模型里没有整体替代品（唯一同类 LTX-2.5 的中文对白未验证、24 GB 余量紧）。只有下面这些情况才换：同一问题在 H3 上按 `pitfalls.md` 改过提示词 / 参考 / 步数后仍连续两批不过，且属于 §1 表里的镜头类型。

## 0b. 换模型之前：H3 自己还有几种修法（社区节点；读文档和源码整理，**都没有在这套流程里执行过**）

下面几样都留在 H3 里，用的是同一份权重、同一条 take 的 latent，所以不用去适配另一个模型的画风和声音。前四样来自 `WASasquatch/was-node-suite-comfyui`（装机量很大的节点包，2026-11-19 的版本里有三十多个 H3 节点；它自己没有必装依赖，README 写的要求是 ComfyUI ≥ 0.14），第五样是论文项目 `code-video-model/CodeVideoModel` 的做法，后两样是 2026-12 新出的：`WASasquatch/ramp-comfyui`（MIT，README 写的要求是 ComfyUI ≥ 0.35）和官方新模板 `video_minimax_h3_character_swap` 用的换人 LoRA。

| 问题 | 留在 H3 里的做法 | 节点与关键参数 | 备注 |
|------|------------------|----------------|------|
| 一段里只坏一两秒（一个多出来的道具、一次穿帮、一句念错的词） | 只把那个时间窗重画，再接回原片 | `H3 Repair Window` → 采样器（denoise 1.0）→ `H3 Repair Splice`。`start_seconds` / `end_seconds` 会对齐到 17 帧一块；`picture_strength` 1.0 = 从噪声重画、0.6 = 在原画面上翻新、0 = 画面不动；`sound_strength` 0 = 声音不动（画面在原声下面重画，口型仍跟原声）、1.0 = 声音也重来；`context_frames` 34 = 两侧各带两块上下文给采样器看；`feather` 0.35 软化接缝 | 输入是一条 H3 音画 latent——草稿带 `--keep-latent` 存下的两个 `.latent` 文件（`LoadLatent` ×2 → `LTXVConcatAVLatent`）就是；`positive` 接这一段原来的条件。跨切点的时间窗会被拒绝。这就是此前标着「没有工具」的局部重拍 |
| 口型要跟一条现成的音轨（重录的台词、外语配音、歌） | 把音轨钉在音频流上，让画面在它下面生成 | `H3 Soundtrack`：`audio` 接整条音轨，`strength 1.0` = 原样保持、0.5 = 只作引导；`offset_seconds` 定它从成片的哪一秒开始；`past_end` 定音轨放完之后怎么办 | 单个镜头也能用（`window` 接 `EmptyMiniMaxH3LatentAV`）。配音先做人声分离；和 §1 的 InfiniteTalk 比，它不换模型、画面仍是 H3 的 |
| 快动作糊成一片 | 把快的部分放慢 → 重画 → 恢复原来的时序 | `H3 De-RoPE Stretch`（`strength 0.5`，采样步数 = 一采步数 × 这个值：8 步的片子用 4 步）→ 采样 → `H3 De-RoPE Refine` → `H3 De-RoPE Recover` | 只动运动最快的那部分帧，平静的片段原样通过 |
| 长段或二采显存不够 | 注意力按头、按 token 分块算 | `H3 Low VRAM`：`head_chunks 4`（56 个头每次算 14 个）、`query_chunks 4`、`token_slice 8192`；作者写明结果相同、只是更省 | 和 KJNodes 的 `MiniMax H3 Low VRAM Attention` / `Chunk FeedForward` 是同一类做法，二选一 |
| 运镜和走位要照预演来 | 一段布局视频（白模、Three.js、手机拍的走位）只在**前 1/4 的步数**里当参考，之后去掉 | 两个 `MiniMaxH3ReferenceToVideo`：A 接外观参考图 + `ref_videos.ref_video_0`（`LoadVideo` → `GetVideoComponents` 的帧，24 fps、2–15 s），B 只接外观参考图；`ConditioningSetTimestepRange` 把 A 限在 0–0.25、B 限在 0.25–1，`ConditioningCombine` 合起来接引导器 | 原项目是 20 步里前 5 步带布局视频（960×544、5 s、shift 12 / 3），提示词用自然语言；早期的步数定构图和运动，后面的步数定质感，所以白模的灰色外观不会带进成片。这种接法在真实的 0.37.2 上通过了服务器校验，并用微型随机权重模型实际执行到出片（带一段参考视频的条件、分时段的两路条件都跑得通；真模型下的效果没有看过）；`--media` 不认两个条件节点，要手工搭 |
| 某一张参考压不住或压过头（脸守不住、场景图抢了人物、布局视频管得太死） | 给每个参考单独设注意力强度 | `RAMP Reference (H3)`：`reference` + `index` 按提示词里的标签点名（`<Picture 1>`、`<Video 2>`、`<Audio 1>`）；`strength` 0 = 当它不存在、1.0 = 原样、大于 1 加强（作者的图里到 4.0 画面仍连贯，过了 16 动作开始坏）；`late_strength` = 最后一步的强度，中间线性过渡（布局视频前重后轻就用它）；几个参考用 `ramp` 串起来 → `Apply RAMP (H3)` 接在模型加载和采样器之间（`scale share`；`full_at` 角色图 0.25、参考视频 1.0）。条件节点照常搭，不用改 | 所有强度都是 1.0 的那些步直接走模型自己的注意力，结果和不装时逐位相同（包里有这条测试）。强度只管「看多少」，不管模型从参考里读什么。作者的 4090 上带锚的一步慢约 25%（int8 注意力 + Sage，896×512 × 73 帧）。接在 LoRA 开关之后、导出一份再用 |
| 动作要照一段现成的视频来、人换成自己的角色（舞蹈、打斗、复刻走位） | 参考视频管动作和节奏，一张人像管「换成谁」，外加一个专门的 LoRA | `MiniMaxH3ReferenceToVideo`：`ref_videos.ref_video_0` 接源视频的帧（`LoadVideo` → `GetVideoComponents`）、`ref_images` 接替换角色的清晰人像；`LoraLoaderModelOnly` 挂 `h3_character_swap_v1.5.safetensors` 1.0（HF `akatz-ai/MiniMax-H3-Character-Swap-LoRA`，155 MB）。官方模板的要求：画布和时长照 24 fps 的源视频设；源视频是**一个连续镜头**；衣服只认一个来源（视频里的或人像里的）；4–15 s。LoRA 作者自己测过的配方：`ref2va_pruned_int8` + 本 LoRA 1.0 + **FL2V** 8 步 v1.0 768p 的 Turbo 1.0、8 步、CFG 1、`er_sde` / `normal`、shift 12 / 3 | **声音是重新生成的**，源视频的原声不带过来（LoRA 作者自己的工具是导出时把原声贴回去）——有台词的段要么先音后画，要么后期换回原声。作者自述「身份、源时序、表情、遮挡和切镜仍会漂」。官方模板里的滑窗和放大节点要 ComfyUI ≥ 0.48，0.37.2 上打不开；LoRA 作者另有一份只用自带节点的 V1 工作流，0.37.2 上能用（表后一小节），不用自己搭；作者的配方把 FL2V 的 Turbo 挂在 Ref2VA 底模上——`comfy_submit.py` 的预览对这一对只给一句 advice，写明这是该 LoRA 作者自己的配对（shift 12 / 3、`er_sde` / `normal`），不会再让你把 shift 改成 6 / 3。**这套流程没有附带的工作流，脚本也不接参考视频**——片段在 ComfyUI 的界面里出；用哪份工作流、源视频怎么准备、竖屏的源怎么办、出来的片段怎么回到项目里，见表后「照一段现成的视频换人」 |

同一个节点包里还有：一个节点管多段的导演台（`MiniMax H3 Conditioning` + 时间线窗口，九种段间接法，其中有「硬切但声音延续」和「硬切、从上一段抽几帧当演员参考」）、把编码好的参考存成文件反复用（RefMod）、从第 N 段重跑（`H3 Save Clip` / `H3 Load Clip`）、分瓦片精修任意长度的片子（`H3 Tiles`、`H3 Upscale Video`）、只给声音挂 LoRA（`H3 Sound LoRA`）。本流程的脚本不依赖它们；用了其中哪一样，先在一段 5 s 的片子上验证再用到正片。

### 照一段现成的视频换人（舞蹈、打斗、复刻走位）：现在能走到哪一步

**先说清楚**：这条路在这套流程里一条片都没有出过，脚本也不接它——`comfy_submit.py --media` 只接图片和音色（清单里写 `video` 的条目会被拒绝并说明原因；`--set 136.ref_videos.…=文件` 也一样），`build_prompts.py` 不产出换人的提示词。片段要在 ComfyUI 的界面里出。**不用自己搭图**：换人 LoRA 的作者在模型卡仓库里放着一份只用 ComfyUI 自带节点的工作流，0.37.2 上能用（下面「用作者的 V1 工作流出一条」）；出来的片段怎么回到分镜、质检和剪辑单里，在这一小节的最后。动手之前先把下面几段看完，尤其是源视频是竖屏的时候。

**两条路**

| | 留在 H3：换人 LoRA | 换模型：Wan-Animate-2 |
|---|---|---|
| 怎么工作 | `akatz-ai/MiniMax-H3-Character-Swap-LoRA` V1.5 挂在 Ref2VA 上：参考视频（`<Video 1>`）管动作和时序，一张人像（`<Picture 1>`）管换成谁 | 驱动视频决定动作，一张角色图决定外观（本页 §1 的表） |
| 许可 | MiniMax H3 社区许可，和底模是同一份（条款摘录在 `model-and-modes.md`） | Apache-2.0 |
| 要下的文件 | LoRA 155 MB（`local-stack-and-acceleration.md` §7）。用 ① 的 V1 工作流只要它；用作者的工具（②）或他测过的 8 步配方，再加 FL2V 8 步 v1.0 768p 的 Turbo（`fetch_models.py --sets fl2va` 里有） | HF `Comfy-Org/Wan-Animate-2`，官方模板 `video_wan_animate2` 加载五个：`diffusion_models/wan_animate_2_int8_convrot.safetensors`（16.7 GB）、`loras/lightx2v_I2V_14B_480p_cfg_step_distill_rank64_bf16.safetensors`（0.7 GB）、`text_encoders/umt5_xxl_fp8_e4m3fn_scaled.safetensors`（6.7 GB）、`clip_vision/clip_vision_h.safetensors`（1.3 GB）、`vae/Wan2_1_VAE_bf16.safetensors`（0.25 GB），合计约 25.6 GB，各放进 `models/` 下同名的文件夹。`fetch_models.py` 不认识它们，下法见 `local-stack-and-acceleration.md` §7 开头 |
| 现成的工作流在 0.37.2 上能不能开 | 有三份，**0.37.2 上能直接用的是 ①**。① 作者的 **V1 工作流**，模型卡仓库的 `examples/H3 Character Swap v1 Ref2VA.json`：在官方 Ref2VA 模板上加了源视频（`LoadVideo` → `GetVideoComponents` → `ref_videos.ref_video_0`）和一个挂换人 LoRA 的 `LoraLoaderModelOnly`，一次出完整段，不圈人、不接力。文件里的说明写着「执行用的节点都是 ComfyUI 自带的，不需要节点包，在 ComfyUI 0.37.0 上验证过」；2026-12-25 按 0.37.2 的源码逐个核对过：24 种后端节点都在，它接的每个输入也都有（没有运行）。② 作者的节点包 `akatz-ai/h3-relay` 2.0 里的那份（`example_workflows/toolkit/H3-Character-Swap.json`，模型卡仓库里是 `examples/H3-Character-Swap-Relay-V2.json`）：标的最低版本是 0.37.0，用 SAM 3.1 圈出要换的人（另要 `Comfy-Org/sam3.1` 的权重——它的许可没有读过，营利的片子走这条路之前先看它的模型卡）、按窗口接力、成片直接用源视频的原声——但作者写明的验证环境是 Linux + 4090，包的元数据里平台也只列了 Linux；他的验证记录里 Windows 只在 Wine 下试过安装和源视频预处理，没有在 Windows 上跑过模型。另外按源码看（没有运行）：这份工作流默认每个窗口 124 帧、窗口之间带 18 帧历史，带历史的那一步要用 ComfyUI 的 `comfy.audio` 模块——它 2026-09-21 才加进主线，0.37.2 这条发布线里没有（作者验证用的那个提交和 0.38.0 起都有）。所以在 0.37.2 上，源视频超过一个窗口（124 帧 ≈ 5.2 s）会在第二个窗口报 `No module named 'comfy.audio'`；一个窗口以内的不走这一步。③ 官方模板 `video_minimax_h3_character_swap`：要 ComfyUI ≥ 0.48 | GitHub 上这份模板用到的 33 种后端节点（`WanAnimate2ToVideo`、`WanAnimate2Cache` 和其余 31 种）0.37.2 的源码里都有；模板本身没有在这套流程里打开过 |
| 声音 | **重新生成的**，不是原声 | 没有声音 |
| 和其它段接不接得上 | 同一个模型，质感一致 | 480p–720p，要超分；质感和 H3 的段不同，按本页 §2 的硬规则处理 |

**先走哪条**（Windows、ComfyUI 0.37.2、4090；三条都没有在这套流程里跑过，次序是按「离能动手还差多少」排的）：
1. **H3 + 作者的 V1 工作流**（上表 ①）：不升级、不装节点包、不下大模型——比平时多下的只有 155 MB 的 LoRA，底模、文本编码器和两个 VAE 就是草稿工作流用的那四个文件。和其它段是同一个模型，质感接得上。
2. **Wan-Animate-2**（上表右栏）：第 1 条换不过来时——脸守不住、快动作跟不上（舞蹈和打斗在本页 §1 的表里本来就归它）。要下 25.6 GB，出来没有声音、480p–720p，要超分，质感和 H3 的段不一样（§2 的硬规则）。
3. **作者的 h3-relay 工具**（上表 ②）或官方模板（③）：源视频里人多、要圈出换哪一个，或者要窗口接力做更长的时候才用得上。留在 0.37.2 上只能做 124 帧以内的；更长的放到并排装的新版本上（`local-stack-and-acceleration.md` §6）。

**用作者的 V1 工作流出一条**（按文件内容和 0.37.2 的源码整理，没有运行过；第一次拿 5 s 的一段试）：
1. **下两样**（`curl.exe` 的写法见 `local-stack-and-acceleration.md` §7 开头）。工作流：`https://huggingface.co/akatz-ai/MiniMax-H3-Character-Swap-LoRA/resolve/main/examples/H3%20Character%20Swap%20v1%20Ref2VA.json`（53,801 字节，放哪都行）。LoRA 放 `models/loras/`：工作流里选的是 V1 那一枚 `h3_character_swap_pro4500_1000.safetensors`（155,110,320 字节，sha256 以 `4b2a3f42` 开头），模型卡现在推荐的是 V1.5 `h3_character_swap_v1.5.safetensors`（155,110,792 字节，`8f2c3c3e`）。两枚都下：先用 V1 照文件原样跑通——这样出了问题是机器的事，不是改过设置的事——再在同一个节点里换成 V1.5、用同一个 seed 比一条。V1.5 在这份工作流（20 步、不挂 Turbo）上的结果作者没有发布过：模型卡对它的用法只写了「挂在只加载模型的 LoRA 节点上，强度 1.0」，他测过的配方是工具里的那一套（8 步 + FL2V Turbo，§0b 表里那一行）。
2. **把 JSON 拖进 ComfyUI 的窗口**。有节点标红，说明这台 ComfyUI 缺它——按源码不该有，有就先停下，把节点名记下来。其余四个模型文件就是草稿工作流用的那四个；标题是 `Optional Ref2VA Turbo · bypassed (Ctrl+B)` 的加载节点是旁路掉的，它里面写的 4 步 Turbo 不用下。
3. **改三样输入**（下面是节点的标题）：`Source clip · <Video 1> · 24 fps` 选准备好的 `src_24fps.mp4`——这个节点**不会**替你转帧率，下面「源视频怎么准备」不能省；`Replacement character · <Picture 1>` 选角色的定妆照；`Swap prompt · update the target person` 里写清楚换的是谁。文件里的原文是 `Replace only the woman in the foreground in <Video 1> with the character in <Picture 1>. Keep the replacement character's identity, outfit, and art style from <Picture 1>. Preserve the source video's camera, framing, background, lighting, objects, and all other people. Match the selected woman's position, scale, pose, and movement throughout the clip. Do not show the reference sheet or its background.`——把 `the woman in the foreground` 换成你的源视频里那个人的说法，其余先不动。
4. **画布和时长**：`Resolution Selector (Size)` 存的是 16:9、0.4 MP（864×480）。形状照源视频选（竖屏的源选 `9:16 (Portrait Widescreen)`，为什么见下面「源视频是竖屏」）；第一次留在 0.4 MP（864×480，竖屏是 480×864），要进成片的那一条改成 0.98——作者的说明写的就是这个数，按节点的算法它正好给 1344×768 / 768×1344，填 1.0 出来是 1376×768。`Duration · 5 seconds → 124 frames` 填源视频的秒数（帧数 ÷ 24：175 帧就填 7.3），后面的算式节点把它进到 17n+5：5 → 124 帧，7.3 → 175 帧，8 → 192 帧，10 → 243 帧——要和截源视频时写的帧数是同一个数。
5. **其余照文件存的不动**：20 步、`res_multistep` / `simple`、Turbo 关、LoRA 强度 1.0、seed 固定在 904234（要另一条就改它）。24 GB 放不放得下、一条要跑多久，没有数据——作者的原话是分辨率越高、片段越长、参考越大越吃显存，「不保证 24 GB 都放得下」；20 步、不挂 Turbo，参考视频的帧每一步都跟着算，时间按比一条普通草稿长得多来留。
6. **存盘的质量**：`Save Video` 的前缀是 `video/H3_Character_Swap_v1`，片段在 `ComfyUI\output\video\` 里。节点上 format 和 codec 都是 `auto`，在 0.37.2 上就是 CRF 23（`quality-pipeline.md` §2）。要进成片的那一条，在这个节点上把 codec 选成 `h264`、encoding mode 选成 `re-encode`、crf 填 16——和 `comfy_submit.py --crf 16` 设的是同一组输入（按 0.37.2 的源码；界面上没有点过）。
7. **声音**：源视频的声音默认没有接进去（没有声音的源也能跑），H3 照样会自己生成一条。跳舞的段不用接：原声在后期贴回去（下面「把原声贴回去」）。

**源视频怎么准备**（两条路一样；命令在一段合成的 1080×1920、30 fps 视频上跑过）：
1. 一个连续镜头，中间不带剪辑点；2–15 s（H3 的参考视频上限是 15 s，官方换人模板写的是 4–15 s）。
2. 截出要用的那一段、重采样到 24 fps（手机拍的多半是 30 或 60 fps），并且**截成和要生成的片段一样多的帧**：
   `ffmpeg -ss <开始秒> -i <手机视频> -vf fps=24 -frames:v 124 -shortest -c:v libx264 -crf 12 -pix_fmt yuv420p -c:a aac -b:a 192k src_24fps.mp4`
   `-frames:v` 后面是 H3 的帧数格里的一个数（17k+5：107、124、141、158、175、192、209、226、243 …；124 帧 ≈ 5.2 s、192 帧 = 8 s、243 帧 ≈ 10.1 s；4090 单段上限 328 帧 ≈ 13.7 s），出片时 `length` 也设这个数——生成的片段比源长出来或短下去的那一截，贴回原声时对不上。不要用 `-t <秒>` 来截：出来几帧要看它写在哪（`-t 5.167` 写在 `-i` 前面是 125 帧，写在后面是 124 帧），按帧数截不用猜。`fps=24` 是丢帧，速度和音高都不变（30 → 24 每 5 帧丢 1 帧，动作略有一点顿，当参考够用）；手机视频里记的旋转方向 ffmpeg 会自动转正。
3. **数一下截出来几帧**：`ffprobe -v error -count_frames -select_streams v:0 -show_entries stream=nb_read_frames -of csv=p=0 src_24fps.mp4`，要正好是第 2 步写的那个数。源视频从开始秒往后不够长时，ffmpeg 不报错也不提示，只是给得少（试过：只剩 7.9 s 的源要 192 帧，出来 189 帧）——手机上显示「8 秒」的视频多半不满 8.000 s。少了就改用帧数格里往下的一个数重截（192 不够就 175，≈ 7.3 s），出片时 `length` 跟着用它。
4. 把这一段的原声单独存一份，后期要用。先建文件夹（没有它 ffmpeg 报 `No such file or directory`）：`mkdir audio`，再 `ffmpeg -i src_24fps.mp4 -vn -c:a pcm_s16le -ar 48000 audio/src_audio.wav`

**源视频是竖屏、成片是 16:9**：官方模板和 LoRA 作者的工具都是「画布照源视频设」——竖屏进，竖屏出。拿竖屏的参考视频配 16:9 的画布会出什么，两边都没有给过做法，这套流程也没有试过。实际能选的只有三样：
- **只要上半身**：先把源视频裁成横的再当参考——`ffmpeg -i src_24fps.mp4 -vf "crop=iw:trunc(iw*768/1344/2)*2:0:<从上往下第几个像素开始裁>,scale=1344:768" -c:v libx264 -crf 12 -pix_fmt yuv420p -c:a copy src_16x9.mp4`。1080×1920 的画面只留得下 616 像素高（高度的 32%），全身的舞蹈装不下。
- **要全身**：认下竖屏。片段照竖屏出（768×1344），放进 16:9 的成片时二选一——`mix_episode.py --fit contain`（全片一个开关：这一段成了中间一条，占画面宽度的 32%；其它 1344×768 的段左右也各多 15 px 黑边），或者导出剪映草稿后在剪映里给这一段铺模糊背景、做成画中画。版式是剪辑里的设计，脚本不做；竖屏片段进 16:9 的剪辑单时 `make_edl.py` 和 `mix_episode.py` 会提醒两种放法各丢多少。
- **重拍，或者换一段横屏的源**——又要全身又要 16:9 时唯一干净的办法。

**提示词**（H3 的换人 LoRA）：用它作者给的短句，模型卡的例子是——
> Replace the selected person in <Video 1> with the character in <Picture 1>. Keep the reference character's face, hair and clothing. Follow the source performance's pose, gaze, expression and movement. Preserve the scene and the other people.

衣服只认一个来源（视频里的，或人像里的）。`storyboard-and-assets.md` §6 末尾那条「必须六段式、`summary` 以 `[video editing + reference generation]` 开头」说的是**不挂这个 LoRA**、让 Ref2VA 自己去改参考视频时的经验；挂了 LoRA 先用作者的写法，换不过来再试六段式——两种没有比过。同理，`continuity-long-video.md` §5「要保人物卡时不要同时挂参考视频」是没有这个 LoRA 时的规则（视频里的脸会压过人像），换人这条路正是靠 LoRA 把它反过来，不矛盾；不挂 LoRA 时那条规则照旧。

**把原声贴回去**（舞蹈必须贴——生成的声音不是原来那段音乐）：片段照常选片、进剪辑单，然后把剪辑单里这一段的 `"audio"` 从 `"native"` 改成第 4 步存的那个文件（`"audio": "audio/src_audio.wav"`），重跑 `mix_episode.py`。混音时这一段的声音从这个文件里取，取的入点和出点跟画面一样，所以原声文件要和片段从同一帧开始（第 2、4 步出来的两个文件就是对齐的）。以后用 `make_edl.py --pick` 换这一段的片段，这个设置会留着，并打印一行 `the sound of this segment stays …`。口型：作者自己写明原声贴回去只是工具的功能，「不代表口型是准的」——有人开口唱或说话的段要逐条看。**这段音乐能不能用是另一回事**：手机里录下来的歌、别人拍的舞蹈视频都是别人的东西，片子要公开发布、尤其是要营利时，得先有使用的授权，或者换成你能用的音乐（自己做一条等长的：`audio-and-post.md` §2）——这套流程里的许可提醒只管模型，不会替你查放进来的素材。

**先小后大**：第一次只做 5 s（124 帧）、0.4 MP、一个人、不遮挡的一段，过了身份门禁和人眼再做长的、做大的。V1 工作流（①）一次出完整段，没有窗口接力，所以没有下面说的 124 帧的限制，长度只受显存和 H3 参考视频 15 s 的上限管——8 s 的舞蹈是 192 帧，24 GB 上放不放得下没有数据；放不下就先用 0.4 MP 确认动作，或者切成两段分别换、段与段之间按硬切处理。用作者 h3-relay 的那份工作流（②）、又留在 0.37.2 上的话，124 帧是上限：更长的源有三个办法，都没有试过：把工作流里的 `window_frames` 调到不小于源的帧数，让整段只有一个窗口（要填 17n+5 的数，最大 362；192 正好是一个，24 GB 放不放得下没有数据）；切成每段不超过 124 帧分别换，段与段之间按硬切处理；或者放到并排装的新版本上做（`local-stack-and-acceleration.md` §6）。作者自述「身份、源时序、表情、遮挡和切镜仍会漂」；出来的片段照样要采纳（`observe_take.py`）才进成片。

**片段怎么回到项目里**（界面里出的片段旁边没有 `run.json`，脚本把它当成一条没有出片记录的文件；下面几步在一个样例项目上用替身片段走通过）：
1. **分镜里这一段照常写**：`mode` 留 `ref2va`，`duration` 写片段的秒数（124 帧写 5、192 帧写 8、243 帧写 10），镜头里写清楚谁在哪、做什么，`end_state` 写跳完停在哪——下一段的开场从它接，质检对账也读这些。末镜**不要**标 `end_hold`：源视频里没有那 1 s 定格，标了剪辑单会把最后 1 s 裁掉。`build_prompts.py` 照样会给这一段出一份提示词，换人用不上；`project_status.py` 在这一段被采纳之前会一直给它打印出草稿的命令，这一段跳过那一行。
2. **文件放进这一段的 takes 文件夹，自己占一个子文件夹**：把 `ComfyUI\output\video\` 里那条复制到 `takes/ep01/s04/s04_swap/`（和 `qc-and-assembly.md` §0 说的布局一样，质检脚本靠路径认段）。
3. **质检照常**：`qc_probe.py`、联络表、身份门禁（拿角色的参考图比）。
4. **采纳**：`observe_take.py takes/ep01/s04/s04_swap/<文件>.mp4 --episode episodes/ep01.json --segment s04` 先看，再 `--as-planned` 或 `--write "…" --confidence …`。0.4 MP 的那条会被当成快速预览拒收——进成片的那条用 0.98 MP 出。
5. **进剪辑单**：`make_edl.py episodes/ep01.json --selects selects/ep01 --out edit/ep01.edl.json --pick s04=takes/ep01/s04/s04_swap/<文件>.mp4`，再按上面「把原声贴回去」改这一段的 `audio`。
6. **之后总览怎么说**：这一段的 `optional` 一行写着 `no second pass: this clip has no take record`。这套流程的二采（放大精修）是接着自己的一采做的，界面里出的片段没有可接的一采——它按出片时的尺寸进成片（混音时缩放到成片大小），想更清楚就先过一遍像素超分（`quality-pipeline.md` §5）。成片里别的段是 1920×1088 的精修时，总览最后的 `sizes` 一行会提醒两边清晰度不一样。


## 1. 本地替补表（ComfyUI 0.37.2 核心已内置这些节点；RelayVSR 需 ≥ 0.45）

| 镜头类型 | 首选 | 备选 | 做法要点 | 代价 |
|---|---|---|---|---|
| 快速动作 / 打斗 / 舞蹈 | **Wan-Animate-2**（驱动视频决定动作；`WanAnimate2ToVideo`，模板 `video_wan_animate2`） | SCAIL-2（`WanSCAILToVideo`，动画 / 换人）；无驱动视频时 Wan 2.2 I2V 20 步 | 角色参考用同一张角色卡；驱动视频自拍或取素材并重采到 16–24 fps、景别与参考图一致；`wan_animate_2_int8_convrot`，832×480，81 帧一段，lcm 6 步，CFG 1，shift 5；text_1 只写「人物外观 + 背景」，动作写 text_2；续接接 `continue_motion` 与 `video_frame_offset` | 480p–720p 要超分；无声、无对白，音效后配 |
| 明确运镜（推拉摇、环绕） | **Wan 2.2 Fun Camera**：H3 首帧 + `WanCameraEmbedding` 预设（Static / Pan 四向 / Zoom In·Out / 顺逆时针 + speed）→ `WanCameraImageToVideo`，`wan2.2_fun_camera_{high,low}_noise_14B_fp8_scaled` | ATI / WanMove 画轨迹；LTX-2 19B 运镜 LoRA | 一镜一个预设；4 步蒸馏会损失动态，运镜镜头优先 20 步档 | 16 fps、5 s、无声 |
| 特效（能量、粒子、变身） | **Wan-Alpha**（模板 `video_wan2.1_alpha_t2v_14B`，RGBA 透明层）后期叠到 H3 画面 | VACE 遮罩重绘；Bernini-R 带参考编辑 | 特效与表演分层：H3 管人物与声音，特效层单独生成 | 多一步合成 |
| 长镜头 > 15 s | 有对白：核心 `MiniMaxH3ContextWindows`（≥ 0.44；124 / 39 / pyramid；≥ 0.48 还有逐窗接续的 `sequential_steps`，见 `continuity-long-video.md` §3 第 6b 条）与现有 Motion-Context 路线 A/B；再测 LTX-2.5（单次到 20 s） | 无对白：Wan 2.2 + SVI 2.0 Pro（每段 81 帧、换种子、锚点固定为首帧） | 分块估时：块数 = ⌈(总帧 − 重叠) / (窗口 − 重叠)⌉，重叠区算两遍；带参考 / 引导的窗口几乎不漂，纯 I2V 分块会漂 | LTX 中文对白未验证；SVI 易慢动作 |
| 精确口型 / 现成配音 | **InfiniteTalk**（`WanInfiniteTalkToVideo`：length 81、motion_frame_count 9、6 步、CFG 1、25 fps、`wav2vec2-chinese-base_fp16`；配音先做人声分离）；对已出的 H3 片段补口型用 kijai 的 V2V 版（4 步、shift 11、start_step 2） | LTX-2.5 A2V（冻结音频 latent、成片直接封装原波形）；Wan 2.2 S2V；H3 自己的音频锁节点（见 `quality-pipeline.md`） | 双人镜画遮罩各接一路音频；每多 3.24 s 接一个 Extend 组 | 480p 起步需超分；V2V 的运镜与原片不完全一致 |
| 换装 / 换道具 / 去穿帮 | **Bernini-R** rv2v（`BerniniConditioning`，关 Turbo 跑 40 步） | VACE 遮罩重绘；LanPaint（H3 自身局部重绘） | 只改问题区域，不重抽整段 | 81 帧一段 |
| 段缝跳变、不想重生成 | **VACE Joiner**（`stuttlepress/ComfyUI-Wan-VACE-Video-Joiner`，MIT）：在任意来源的两段之间重生成过渡帧 | 硬切 + 剪辑单里的 `l_cut`（现方案，`mix_episode.py`） | 片段先降到 16 fps、分辨率取 16 的倍数，过渡帧生成后插帧回 24 fps，接 KJNodes `ColorMatch` | 过渡段无原生音频，音频照旧交叉淡化 |

共同约束：换模型出的片段必须回到同一条后期链——统一 24 fps（Wan 14B 是 16 fps，InfiniteTalk 25 fps，Animate / SCAIL 模板 30 fps）、同一个超分、`ColorMatch` 对齐相邻 H3 段；对白与音色仍由 H3（或配音 + 口型模型）负责。

## 2. 换模型时的硬规则

- 参数一律从官方模板读，不凭记忆写：`Comfy-Org/workflow_templates/templates/<模板名>.json`（子图在 `definitions.subgraphs`）。LTX 参数不合法不报错而是静默改值。
- 帧数网格：Wan 4n+1（81）、LTX 8n+1（121 / 241）、H3 17k+5；宽高 Wan 取 16 的倍数、LTX 取 32 的倍数。
- Wan 2.2 14B 用 `wan_2.1_vae`，5B 用 `wan2.2_vae`，不可互换。草稿档：`wan2.2_i2v_lightx2v_4steps_lora_v1_{high,low}_noise` 1.0，4 步（高噪 2 + 低噪 2），CFG 1，shift 5；定稿档关 LoRA、20 步、CFG 3.5、第 10 步交接。蒸馏件与「T2V / I2V × high / low」逐一对应，不叠两个。
- 24 GB 跑 LTX-2.5：`ltx-2.5-22b-distilled-transformer-comfy-int8-convrot`（21.5 GB），文本编码后先卸载 Gemma 4 再采样，`VAEDecodeTiled` 解码；蒸馏档固定用模板 sigma 与 CFG 1，不改步数。
- 这里说的 Wan / LTX 等替补模型：RTX 4090 不下它们的 NVFP4 扩散权重（只有 50 系有原生加速）；H3 的文本编码器照常用 `nvfp4_awq` 版；GGUF 只在装不下时用，它不提速。
- 许可：Wan 系 Apache-2.0；LTX-2.x 要求年营收 < 1000 万美元；HunyuanVideo 不适用于欧盟 / 英国 / 韩国；MoCha（AGPL）、SkyReels（skywork-license）、依赖 InsightFace buffalo 的模型（非商用）进商用管线前先读原文。
- 报耗时带齐口径：分辨率 × 帧数 × 步数 × 权重精度 × 硬件 × 首跑还是热跑；计时取 ComfyUI 服务端 `execution_start → execution_success`，复测换 seed。

## 3. 从别的工作流搬进 H3 流水线的做法

- **切点四要素**（LTX 多镜头规范）：每个 `[Shot N]` 切点写清转场方式、重建景别与机位、用同一组外观标识复述人物、交代声音是否跨切点延续。
- **拼表式参考的版式**（LTX Ingredients）：黑底或白底、一个元素一个面板、不放文字、重要元素面板更大。
- **终处理链用核心节点**：插帧 `FrameInterpolationModelLoader` + `FrameInterpolate`（`film_net_fp16` 或 `rife_v4.26`，放 `models/frame_interpolation/`，HF `Comfy-Org/Frame-Interpolation`（旧名 `frame_interpolation` 会跳转过来））；像素超分 RelayVSR ×2（`relayvsr_x2_lightx2v_int8_convrot` + `relayvsr_flash_vae_x2_fp32`，1 步、CFG 1，需 ComfyUI ≥ 0.45，×2 与 ×4 权重不混用）；无对白的漫剧 / 远景镜头可用 Wan 2.2 低噪 4 步 denoise 0.25 精修。
- **识别短语的生成模板**（Animate-2 官方）：让 LLM 只写「人物外观描述 + 背景描述」，不写动作。
- **排错**：文本编码后卸载编码器再采样；最后一步 OOM 先换分块解码；`POST /api/free` 返回空 body 属正常；`torch.compile` 首跑显存暴涨时清 `C:\Users\<用户>\.triton` 与 `AppData\Local\Temp\torchinductor_<用户>`。

## 4. 云端模型何时值得花钱

本地 H3 本身就在公开榜单前列（Artificial Analysis 2026-11：文生视频第 3、图生视频第 5），H3 Max、Pika H3 Flex 等都是它的后训练衍生。所以云端不是「换更好的模型」，而是只买 H3 的结构性短板。**以下强弱判断来自 4 个第三方横评与官方文档，口型与中文台词没有任何独立横评；价格为 2026-11 官方或一级代理标价，全部未在本项目实跑。**

| 镜头类型 | 触发条件 | 云端首选 | 备选 / 本地替代 | 标价（每秒） |
|---|---|---|---|---|
| 对白、正反打、情绪特写、漫剧 | ≤ 15 s、说话人 ≤ 2 | **留在本地 H3** | — | 0 |
| 打戏、追逐、摔打 | 超过 3 s 的全身接触动作 | Seedance 2.5（720p） | Kling 4.0；本地 Wan-Animate-2 | 约 $0.23；$0.157 |
| 指定轨迹的运镜（环绕、升降、穿越） | 运镜是镜头主体 | H3 Max Camera Controls（单图 + 2–12 个机位关键帧） | Seedance 2.5 + 白模 / 深度图参考视频；本地 Wan Fun Camera | $0.08；约 $0.23 |
| 不能切的长镜头 | 单镜 > 15 s | Kling 4.0（单次 30 s，10 张关键帧锁节奏）或 Seedance 2.5（单次 30 s） | Wan 3.0（最便宜，30 fps 需重采）；本地续接链 ≤ 4 段 | $0.157；约 $0.23；$0.10 |
| 给定音频的精确口型 | 歌、外语配音、重录台词，音频不能动 | H3 Max Lip Sync | 本地 InfiniteTalk、H3 音频锁节点 | $0.08（768P） |
| 成片只坏一处 | 多出的道具、服装、背景、穿帮字 | Gemini Omni Flash 1.2 对话式编辑（只可靠支持英语对白的片段） | Runway Aleph 2.0；本地 Bernini-R / VACE | $0.07（720p）；$0.28 |
| 换人 / 表演迁移 | 有可用的驱动视频 | H3 Max Recast | 本地 Wan-Animate-2 | 约 $0.30（768P） |
| 画面内必须清晰的文字、包装 | 无法后期叠加 | Seedance 2.5 | 首选仍是后期叠 | 约 $0.23 |

量级参考：60 s 一集 12 段里 3 段走云端（8 s 打戏抽 3 次 + 20 s 长镜头抽 2 次 + 10 s 对口型抽 2 次）合计约 $13（官方标价，不含代理加价）。行业抽卡基准：每个可用镜头按 3 次生成、约 25% 成片率做预算。Sora 2 已于 2026-09-24 停服；Veo 3.1 仍限 8 s。

**接入与纪律**

1. 默认所有段留在本地；只有命中上表触发条件，且同一段按 `pitfalls.md` 改过之后仍连续两批出现同样问题，才改云端（与 SKILL.md 铁律 18 同一口径）。分镜 JSON 里给该段记 `route`（`local_h3` 或 `cloud:<模型>`）与 `cloud_reason`，`logs/takes.csv` 记模型、分辨率、计费秒数、单价（这两个字段脚本会原样忽略，仅作记录）。
2. **草稿永远在本地**：云端只重拍已在本地确认过构图、台词、节奏的段，并把本地中选 take 的首帧作为云端的首帧或参考，保证接得上。
3. 三条调用路径，改动量从小到大：① ComfyUI Partner Nodes（Kling 4.0、Seedance 2.5、Wan 3.0、H3 Max 全家都有节点，继续用 `comfy_submit.py` 提交；需要 Comfy 账号积分，从脚本提交如何带鉴权未实测；计价以节点徽标的积分为准，可能比官方标价贵）；② 官方 agent 工具（可灵 MCP / CLI、即梦 `dreamina` CLI）；③ 直连异步 API（BytePlus ModelArk、DashScope、fal、Gemini API、Runway API），都是「提交 → 轮询」，与仓库 `docs/02-api-reference.md` 的写法一致。
4. 同一份分镜编译到云端时按目标模型改语法，台词文字原样透传：Seedance 用 `@Image N` + `0-5秒` + `{台词}`；Kling 4.0 用 `[Asset Roles] / [Overall Settings] / [Sequence of Events] / [Audio]`；Wan 3.0 用「图N + 第N个镜头[0-3秒] + xx 说："…"」；Omni 加 `In a single continuous shot`。只有送云端时才写 `Do not use…` 排除句，本地 H3 仍靠预处理参考图（白底、裁背景、去文字）。
5. 回收：结果 URL 会过期（Wan 3.0 为 24 小时），生成后立即下载；统一转成 24 fps、1920×1080、−14 LUFS 再进时间线；色调差异在首帧阶段对齐，不指望后期拉回来（另一个模型出的片段和 H3 的差的是整套影调，整幅画面的线性调整拉不齐；H3 自己的两段之间的同场差别按 `qc-and-assembly.md` §3「同一场的两段接起来一亮一暗」）。
6. 合规：即梦 / 火山方舟不收真人脸参考，写实角色先传一张测试是否被判为真人；投国内平台的 AI 标注：发布时打开平台的声明开关（办法原文和它管的是谁见 `publishing.md` §7）；文件元数据里的 `AIGC` 字段是办法对生成服务一侧的要求，`ffprobe -show_entries format_tags=AIGC` 可以看一个文件带没带，本地重新编码之后不会留着。送 Seedance 2.5 且主体超过 5 个时把角色板拆成一视角一张图。
