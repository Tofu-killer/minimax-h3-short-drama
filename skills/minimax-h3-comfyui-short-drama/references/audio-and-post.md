# 声音后期：对白从哪来、怎么统一、怎么混

> 依据：仓库里的调研报告 `docs/14-ai-video-workflows/04-audio-lipsync-and-post.md`（不随 skill 安装，见 <https://github.com/Tofu-killer/minimax-h3-short-drama/blob/main/docs/14-ai-video-workflows/04-audio-lipsync-and-post.md>；2026-11-21 快照，许可与文件名来自各仓库 README / 模型卡）。本页的 ffmpeg 混音、字幕对时、工程导出已由 skill 脚本实现并在真实 H3 成片上跑通（见 `qc-and-assembly.md` 页首）；**所有模型（TTS / 变声 / 改嘴 / 拟音 / 配乐）都没有在 4090 上实跑过**，速度与显存是作者自报，标「待 A/B」的先做样片。
> 下载只走 HuggingFace / GitHub；只在 ModelScope 的权重（如 ComplexSync）视为不可用。

## 1. 三条链路，先选再做

差别只在「对白 stem 从哪来、画面要不要动」。

| | A 保留 H3 原声 | B 重配 + 改嘴 | C 先音后画 |
|---|---|---|---|
| 对白 | H3 原生表演，最自然 | TTS / 克隆重配 | TTS / 克隆，生成前就定稿 |
| 画面 | 不动 | 改嘴或重拍 | H3 听着锁定的音频生成 |
| 台词可控 | 只能抽卡（`qc_dialogue.py` 把关） | 文本 100% 可控 | 文本 100% 可控 |
| 最大风险 | 段间音色、响度不齐 | 改嘴糊 / 侧脸与动漫脸失败；两次生成误差叠加 | 音频锁下画面运动变少（待 A/B）；多人时张嘴的人不对 |
| 用在 | **真人向对白短剧默认** | 画面不能重拍、但台词必须改 / 译制 | 漫剧、MV、口播、广告、多语言版本、台词密要卡点的集 |

**能 A 不 B；确定要换声音就在生成前决定（走 C），不要先生成再走 B。**

## 2. 链路 A：skill 现在能直接跑的部分

```
qc_dialogue.py（逐 take 台词把关）→ 精修 → make_edl.py → retime_subtitles.py → mix_episode.py → 导出
```
片段自带的声音（`"audio": "native"`）直接进混音：按台词区间对齐到 −16 LUFS、L-cut 0.25 s、成片 −14 LUFS。命令与字段见 `qc-and-assembly.md` §3。按收益从高到低的加法：

1. **环境声底**：每个场景一条 30–60 s 的 room tone 循环铺满，填掉段与段之间环境声的断层，比逐段拼 H3 自己的环境声干净。写进 EDL：`"ambience": {"office": {"file": "audio/ep01/office_tone.wav", "gain_db": -34}}`（键 = 分镜的 `scene_id`；脚本带限 150–6500 Hz）。来源有三种，按好坏排：自己录的或现成的干净房间声；Stable Audio 3 small-sfx（`Comfy-Org/stable-audio-3`，ComfyUI 模板，8 步 CFG 1）；手头什么都没有时用 `make_ambience.py` 合成一条——不用下载任何东西。
   - **`make_ambience.py`**：`python make_ambience.py --list` 看 9 个配方（`room` 安静房间、`aircon` 有通风的小间、`machine` 机房 / 车库、`hall` 远处有人的大厅、`night` 夜晚室外、`wind` 白天室外、`car` 行驶的车内、`waves` 水边、`rain` 雨）；`python make_ambience.py room --out audio/ep01/amb_office.wav --edl edit/ep01.edl.json --scene office` 生成文件并把条目写进剪辑单（这个场景已经有一条时要加 `--replace`；不带 `--edl` / `--scene` 就只打印条目）。`project_status.py` 在剪辑单还没有环境声时会把这条命令列出来，哪条环境声的文件不在了也会标 `NOT ON DISK`。
   - 它出的是什么：48 kHz 立体声 16 bit 的 WAV，默认 45 s（`--seconds`，6–600）。**首尾相接**——文件结束之后的 2 s 用等功率叠在开头上，混音循环它的时候没有接缝。量过：不这么做，四个种子、左右两路共八处接缝里有六处，末一个采样到头一个采样的台阶是文件里 99.9% 的台阶的 2.9–7.8 倍（每循环一次一个咔嗒声）；叠过之后九个配方都在 0.6 倍以内，和文件里随便哪两个相邻采样一样。左右声道各有一部分自己的噪声、一部分共用（量出来相关 0.64），所以有宽度，手机把两路加在一起时也不掉电平。电平定在**混音保留的那个频带里** −20 LUFS，每个配方带一个 `gain_db`（−28 到 −18）；九个配方各混了一次，效果声轨量出来在 −48.1 到 −37.8 LUFS，比台词（−16）低 22–32 LU。同一个配方、长度、`--seed` 在同一台机器上出来的文件逐字节相同（换一个 ffmpeg 版本或换一台机器没试过；文件做一次就留着，不相同也不碍事）。
   - 它**不是**什么：不是哪个地方的录音，是滤过的噪声。各层的数值（噪声颜色、频带、层间电平、缓慢起伏）取自 `egguy886/h3-drama-kit` 的 `library/ambience.json`（MIT，那位作者垫在自己的剧下面用；声明在脚本里），这里改了三处：150 Hz 以下、6500 Hz 以上的层挪进频带里或删掉（混音反正会滤掉），持续的纯音去掉，电平改成每个配方一个数。**这些配方只量过（电平、频带、接缝、可复现），没有人听过**：混完自己听一遍，`gain_db` 凭耳朵调——片段自带的房间声少就往上，听得出「沙沙」声就往下。
2. **配乐**：H3 侧 `music: N/A`，剪辑阶段统一铺。写进 EDL：`"music": {"file": "audio/ep01/score.wav", "gain_db": -6, "fade_in": 0.5, "fade_out": 1.0, "loop": false}`。对白处自动压低：脚本按 EDL 里每句台词的起止时间画一条增益包络（默认压 9 dB，句前 0.15 s 开始下压、句后 0.3 s 回升，相隔 < 0.8 s 的句子连成一段），相当于剪辑师手打关键帧；深度改 `"duck": {"depth_db": 12}`。没有台词时间（没跑 `retime_subtitles.py`）时退回 sidechain 压缩，实测在真实对白上只压得动约 3–6 dB，而且片段里的音效也会把配乐压下去——所以先对时再混音。分镜阶段就定 BPM，硬切点落在 1/4 或 1/8 拍、移动 ≤ 3 帧。
   - **本地生成配乐**（剪辑单里每段都齐了再做——配乐的长度就是成片的长度，`project_status.py` 会把秒数和命令列出来）：附带的 `assets/workflows/acestep15_music.api.json` 是 ACE-Step 1.5 XL turbo（MIT；ComfyUI 0.37.2 自带的官方模板 `audio_ace_step1_5_xl_turbo` 导出，8 步 CFG 1），模型约 20 GB，`fetch_models.py --sets music` 查和下。命令：`comfy_submit.py <skill>/assets/workflows/acestep15_music.api.json --set "94.tags=<描述>" --set 120.value=<成片秒数 + 2> --set 94.bpm=<全集统一的 BPM> --set "94.keyscale=D minor" --out audio/ep01 --tag score --dry-run`，看预览（时长、BPM、调、描述都会列出来；描述是空的会被拦下）再带 `--confirm`；出来的文件在 `audio/ep01/score_<seed>/` 下（`score_0000N.flac`，结束时会打印文件名；取回这一步用同一个保存节点在真实的 0.37.2 上试过），要换一版就换 `--seed`。把选中的那个文件名写进上面 EDL 的 `"music"`，再跑一次 `mix_episode.py`。
   - **描述怎么写**（ACE-Step 1.5 的 `tags`，上游 `docs/en/Tutorial.md`；上游接口文档写的上限是 512 个字符）：英文，逗号分开，把几个维度凑齐——流派（`cinematic underscore`、`lo-fi`、`synthwave`）、乐器（`low sustained strings, soft felt piano`）、情绪（`tense`、`melancholic`）、质感（`warm`、`airy`、`dark`）、制作（`studio-polished`）；具体胜过笼统，别把互相打架的风格写在一起。歌词框出厂是 `[Instrumental]`——上游文档规定的纯器乐写法，垫在对白底下的配乐就用它；要带人声的主题曲才换成歌词（`[Verse]` / `[Chorus]` 这类段落标签各占一行）并把 `94.language` 设成 `zh`。这和 H3 提示词里「配乐只写乐器、不写情绪词」是两套规则，别混。
   - **没有验证过的**：这个工作流只在真实的 0.37.2 上通过了提交校验，没有装过模型、没有出过声音；纯器乐稳不稳、几十秒的短配乐收尾收得干不干净都要你听。同一集想换段落情绪就分段各出一条（BPM 和调保持一致）再在剪辑里接，不要指望一条里中途变。
   - **升级 ComfyUI 之后的另一个选择（≥ 0.49；读的是模板和许可，没有执行过）**：ACE Music v1 Flash。0.49.0 起核心自带它的节点（`ACE Music Flash Generate ABC` 先写谱和计划，`ACE Music Flash Generate Music` 出音频）和官方模板 `audio_ace_music_flash`；只要一个文件 `ace_music_v1_flash_int8_convrot.safetensors`（6.92 GB，HF `Comfy-Org/ACE-Music-V1-Flash` 的 `checkpoints/`，放 `models/checkpoints/`）。一条最长 600 s、48 kHz 立体声，**歌词留空就是纯器乐**；时长填的是上限，实际长度由节点返回。全集要统一 BPM 和调时注意模板里的这句说明：只有把 `plan_mode` 设成 `use supplied plan` 并自己给计划，才能钉住确切的 BPM。权重的许可（ACE Music v1 Flash Community License，2026-12-25 读）：允许商用；自己和关联方的年总收入超过 50 万美元要在 30 天内告知对方并另谈授权；对生成的音乐不主张权利，成片里用它也不要求署名（署名链接是对「把模型做进产品或服务」的要求）；不得模仿真实可辨认的歌手。0.37.2 上没有这些节点，继续用上面的 ACE-Step 1.5；附带的工作流和 `fetch_models.py` 也都还是 ACE-Step 1.5。
   - **带歌词的主题曲另有一个模型**：MiniMax Music 3（官方模板 `audio_minimax_music_3`，0.37.2 自带，节点 `MiniMaxMusic3TextEncode`；`Comfy-Org/MiniMax-Music-3` 的 DiT fp16 4.9 GB + 文本编码器 9.2 GB + VAE 0.2 GB；30 步 CFG 1.7）。它是按「歌」设计的：描述分 Global Metadata / Vocal Details / Arrangement 三段写，结构靠歌词里的段落标签，`max_duration` 只是上限、模型可能提前收尾，输出 32 kHz——所以给定长度的器乐底不用它。许可是 MiniMax-Music3 Community License（原文 2026-11-24 读过）：可商用，商用产品界面要显示 “MiniMax-Music3”，年收入超过 2000 万美元另行授权，没有地域条款。本流程没有跑过。
   - **配乐比成片短**（没有设 `"loop": true`）：`mix_episode.py` 在动手之前就会警告它提前多少秒停、片尾的淡出放不出来——重出一条和成片等长的，或者给可以循环的铺底设 `loop`。比成片长没关系，按成片长度截断并淡出。
   - **改了配乐之后**：换了文件（哪怕同名）、调了 `gain_db`、淡入淡出，都要重新混音。`mix_episode.py` 把这次用的配乐、环境声、各句时间和烧进去的字幕文件记在报告里；之后它们任何一个变了，`project_status.py` 和带着混音轨 / 混音报告的导出（`export_otio.py --mix`、`export_capcut_draft.py --report`）会说成片是按旧的混的。
3. **对白 / 非人声分轨**（某段 `mix_episode.py` 报「对白会偏低」时做）：`pip install "audio-separator[gpu]"`，`audio-separator seg.wav --model_filename model_bs_roformer_ep_317_sdr_12.9755.ckpt --output_dir stems/ --output_format WAV`（先 `ffmpeg -i seg.mp4 -vn -af aresample=48000 -c:a pcm_s24le seg.wav`；H3 原生是 32 kHz），或 ComfyUI 核心 `AudioStemSeparate`。把该段 EDL 的 `"audio"` 指向人声 stem、`"nondialogue"` 指向伴奏 stem，对白就能单独加到位。
4. **音色统一**（先量化再处理）：每个主角存一条用户认可的 H3 原声 ≥ 6 s 作锚点（`bible/voices/<角色>.wav`，也用作 H3 的 `<Audio N>`）。`scripts/voice_check.py edit/ep01.edl.json --episode episodes/ep01.json --out qc/voice` 逐句测中位基频并列出与锚点的半音差，> 0.5 半音的句子才考虑转换；零样本用 seed-vc（`Plachtaa/seed-vc`，`--length-adjust 1.0 --f0-condition True --auto-f0-adjust True --diffusion-steps 30`），转换后时长差 ≤ 1 帧、包络偏移 ≤ 20 ms 才贴回，否则保留原声。连载第 3 集起每个主角攒 5–10 分钟认可对白训 RVC 或 GPT-SoVITS V5（`lj1995/GPT-SoVITS`），替换逐句零样本。**不要全量过变声**——极端情绪句会被转坏。量化这一步有脚本（合成嗓音上误差 < 1.5%；在一支台词下面压着音效的真实 H3 成片上 5 句里只有 1 句读得出基频，其余如实标为 `unreadable`——混音复杂时先做上一步的分轨，在人声 stem 上测）；变声本身 skill 没有脚本，待 A/B。喊叫和耳语本来就高或低，表格只用来决定**先听哪几句**。
   - **手里没有音色样本怎么起步**（按可靠程度排）：① 用户自己或找人录 6–8 s 干净人声（安静房间、单人、无配乐，手机录音即可），转成 wav 放 `bible/voices/<id>.wav`；② 用 H3 自己的声音当锚点——第一段先不挂音色参考出片，用户选中一条嗓音满意的，从里面截该角色说话的那一段：`ffmpeg -i takes/…/x.mp4 -ss <起> -to <止> -vn -ac 1 -ar 32000 bible/voices/<id>.wav`（下面压着音效或配乐就先分离人声），之后所有段都挂它。走这条路时**先别把全集的草稿一次抽完**：先抽每个主角第一次开口的那一段，选定、截样本、写进 `voice_reference`，再出其余段的提示词和草稿——样本一挂上，后面有这个人台词的段提示词就变了（多了 `<Audio N>`），在那之前抽的草稿不带音色锚（`build_prompts.py` 会打印一行 `ORDER` 说是哪几段；已经抽了的会被列为按旧提示词做的）；③ TTS 造声线（下表的 Qwen3-TTS）——没有在这套流程里实跑过，仓库和用法以其官方页面为准。挂上去之前先听一遍：样本里的口音、语气会被带进每一句。
   - **从片段里截音色样本的具体做法**（② 那条路）：先用 `observe_take.py` 把这条片段采纳了，再截样本、写 `voice_reference`——顺序反了的话，样本一挂上这一段自己的提示词就变，刚选好的草稿会被当成「按旧提示词抽的」（脚本会指出是后挂的音色造成的，加 `--stale-ok` 能收，但精修就得用那条片段自己留的 `media.json`）。起止时间不用听着找，`qc_dialogue.py` 的报告（`qc/dialogue/dialogue_report.json`）里每句都有 `first_word_s` / `last_word_s`，各向外放 0.1 s 就是 `-ss` / `-to`。模型接受 2–15 s 的样本，6–8 s 最稳；一句台词按每秒 3.3–4 字、最多 20 字算只有 2.5–5 s，所以：a) 排分镜时让主角在第一段有一句 ≥ 12 字的台词（校验器会提醒；那一镜短到放不下 12 字时它不会让你硬塞——8–11 字的一句约 2.2–3 s，在模型接受的范围内，先用着，之后按 b 接长；不到 8 字就只能按 b 做）；b) 一句不够 6 s 就把同一个人、已采纳片段里的两三句接起来，中间留 0.3 s：`ffmpeg -i 句1.wav -i 句2.wav -filter_complex "[0:a]apad=pad_dur=0.3[a0];[a0][1:a]concat=n=2:v=0:a=1" -ac 1 -ar 32000 bible/voices/<id>.wav`；c) 只有一句 2.5–4 s 的也能先用（在模型接受的范围内），等有了更长的再换——换样本等于换锚点，只对还没采纳的段生效：已采纳段的提示词文件 `build_prompts.py` 不会重写，它们的精修仍按原来的参考复现。样本的采样率和声道数不用讲究：节点会把它重采样到 32 kHz，单声道会复制成双声道（0.37.2 `nodes_minimax_h3.py` 与 `comfy/sd.py`；2026-11-23 用真实的 H3 音频 VAE 实测：一段 16 kHz 单声道 6 s 的样本编码成 `[1, 32, 2, 240]` 的 latent——每秒 40 步、双声道——解码回来是 32 kHz 立体声 6 s）；要讲究的是干净——只有这一个人的声音，没有配乐和别人的话。

链路 A 不改画面，所以任何改变时长的处理（变速、去静音、`length-adjust ≠ 1`）都禁止：每一步之后帧数不变、对白起点不变。

## 3. 链路 C：先定声音，再生成画面

1. 每句台词用 TTS 出 2–3 个 seed，**ASR 回读与锁定原文相似度 ≥ 0.90 才入选**，再人工听一遍——在花 GPU 之前把「台词念错」消掉。
2. 按音频时长排段：每句起点 ≥ 第 18 帧（0.75 s 预卷），句尾留 ≥ 0.2 s + 1 s 定格，段长取 17k+5 帧。
3. 接线（custom node `badgids/ComfyUI-H3-ExactAudioLock`）：`MiniMaxH3TimedAudio(start_frame)` → `MiniMaxH3DialogueAudioLock(protect_before_ms 200, protect_after_ms 250, feather_ms 100, mix_policy prevent_clipping, overflow_policy error)` → 采样 → `VAEDecodeAudio` → `MiniMaxH3DialogueAudioFinalize`；同一个 `start_frame` 同时接 `MiniMaxH3AddGuide.frame_idx` 并喂同一段音频。提示词照常写同一句 `<d>[Chinese] …</d>` 并点名说话人，TTS 文本与 `<d>` 逐字一致。环境声仍由 H3 生成。
4. 歌曲 / 口播整条锁用 `MiniMaxH3ExactAudioLock`，成片音轨接它的 `exact_audio` 输出而不是 `VAEDecodeAudio`。
5. 不装节点的退路：六段式里 `<Audio 1>: fully_copy`（语音有约 0.45 s 的系统位移，排期里预补）；只借音色写 `<Audio 1>: reference - …`（官方的音频标记是 `fully_copy / partially_copy / reference / weak_reference`，`attribute_transfer` 只用于画面）。`build_prompts.py` 给音色样本写的总是 `reference`，分镜里没有字段能换成 `fully_copy`：走这条退路要手改生成出来的 `prompts/…/<段>.txt` 里那一行（重建提示词会把它写回 `reference`），这条路也没有执行过。

长旁白和画外音直接 TTS 进混音，不经 H3；H3 的画外音只用于 15 s 内 ≤ 20 字的贴画面短句。

## 4. 链路 B：只在画面不能重拍时用

- **首选仍是 H3 重拍**：原首帧作 `first_frame` + 同提示词 + 上面的音频锁。
- 事后改嘴只救**真人中近景**：LatentSync 1.6（`ByteDance/LatentSync-1.6`，512 px，≥ 18 GB，`--inference_steps 20 --guidance_scale 1.5`）；MuseTalk 1.5（`TMElyralab/MuseTalk`，256 px，中远景 / 预览）。动漫脸、遮挡、大侧脸直接重拍。
- 这两个模型按 25 fps 训练。24 fps 素材用**时间戳重解释**往返，不重编码：`ffmpeg -itsscale 0.96 -i in.mp4 -an -c:v copy -video_track_timescale 25000 in25.mp4`，音频 `atempo=1.0416667`；改完 `-itsscale 1.0416667 … -video_track_timescale 24000` 转回，前后帧数必须相等，成片只混原速音频（ffmpeg 6.1 实跑：362 帧往返后逐帧一致）。
- 定长配音贴回原时间窗：IndexTTS-2.5 的 `duration_factor` 限制在 0.85–1.15，超出就改词；必须定长用 OmniVoice `duration=秒`。

## 4b. 只换一句：把片段里的某句台词换成自己录的

**先把边界告诉用户：声音能换，嘴形不跟着变。** 画面里的嘴是照 H3 自己生成的那句话动的。录的是同一句、语速差不多，中景和远景里基本看不出来；特写里口型的细节对不上，是看得见的。换了字、或者特写里要严丝合缝，就不是混音能办的事——重抽这一段（§3 的音频锁是让 H3 听着录音生成），或者事后改嘴（§4）；这两条路在这套流程里都只有说明，**没有执行过**，也没有附带工作流。

做法（只动剪辑单，片段不动）：

1. 录这一句。只录这一句就行，wav，前后带一点静音无所谓。字幕显示的是剪辑单里这一句的 `text`（建条目时从分镜抄来），录的字要和它一样；要顺便换词，就把分镜和剪辑单里这一句都改成录音说的——带 `audio` 的句子由录音来念，不会再被拿去和片段原来念的词比。语速贴着原片：先 `retime_subtitles.py` 对时，剪辑单里这一句的 `end − start` 就是嘴动的时长。
2. 在剪辑单里这一句上加 `audio`：
   ```json
   "lines": [{"speaker": "lin_lan", "text": "你到底瞒了我多久？", "start": 4.33, "end": 6.46, "audio": "rec/line_s03.wav"}]
   ```
3. `mix_episode.py edit/ep01.edl.json --out final/ep01.mp4 --ass subs/ep01.ass --dry-run` 先看它打算怎么放，再去掉 `--dry-run` 混（上一次怎么混的这一次照样带——烧了字幕就带 `--ass`，用过 `--match-scenes` 也带上；漏了哪样混音会 WARN 并写出要补的选项，`project_status.py` 打印的重混命令本身就是带齐的）。它做三件事：在录音里找到人声开始的地方（按语音频段的能量），把这个点放到这一句的 `start` 上；把录音的电平对到对白目标（最多 ±20 dB，峰值不过 −1 dBTP）；片段自己的声音只在这一句的时间里压掉（两头各有不到 0.1 s 的渐变），这一段其余的时间原样——别人的台词、脚步、关门声都还在。放在哪、加了多少，记在混音报告每段的 `line_audio` 里。
4. 听一遍。早了、晚了：在这一句上加 `"audio_shift": 0.12`（秒，正数往后挪）再混。
5. 导出要带上混音报告：`export_capcut_draft.py edit/ep01.edl.json --drafts <草稿目录> --report final/ep01.mix.report.json --mix final/ep01.mix.wav --overwrite`。草稿里录音在单独一条轨 `recorded_lines` 上，位置和电平取报告里的 `line_audio`；片段自己的声音在这一句用音量关键帧压到 0，两头的渐变和混音一样；挨得很近的两句录音（间隔不到渐变的长度）之间不抬回来，从第一句压到第二句结束。不带 `--report` 时只能从这一句的 `start` 放起、按录音原来的电平，脚本会说；`--report` 写了一个不存在的文件是报错，不会悄悄按没有报告来导。`export_otio.py`（给 Resolve / Premiere）把录音放在 A5，这类格式不带电平：A1 里片段的原声要在编辑器里手动静音，脚本打印是成片的第几秒到第几秒。一条录音比它那一句长、伸进了下一句录音：A5 一条轨放不下两条同时响，前一条在后一条开始的地方截断，后一条从头放在它那一句上，导出时有一行 `NOTE` 说明（混音里两条是叠着放的，以混音为准）。

录音里量不出声音（空文件、麦克风没开，低于 −60 LUFS）它直接拒绝混（`cannot mix`，退出码 2）——片段的声音在这一句是压掉的，混出来就是一段空白。只有一个字、不到半秒的录音照样量得出、照样混（响度计要 0.4 s 以上才出数，短的会先循环着量）。另外它会提醒三件事：录音伸到了这一段的出点之外；录音里人声的长度和对时量出来的差得多（语速不一样，嘴会先停或者后停）；压掉片段声音的那一两秒里没有别的声音垫着（这条提醒现在会把给这个场景做环境声底的 `make_ambience.py` 命令一起打出来；场景有了环境声就不再提）——自带声音的片段，对白、房间声、音效在一条轨上，压的时候一起没了，换上去的又是另一个房间录的干声，听上去像掉进真空。治法是给这个场景铺一条环境声（§2 第 1 点的 `ambience`）；用了分离对白 stem + `nondialogue` 的段只压对白那一路，没有这个问题。

**不要用 `segments[].audio` 做这件事**：它是把整段的声音换成一个文件（照视频换人之后把原来的音乐贴回去那种用法），文件得和片段一样长、从同一帧开始，这一段里其余的声音全没了；一句 2 s 的录音填进去会从段的第一帧放起。`mix_episode.py` 发现文件比用到的那几秒短会 `WARN` 并指到这里。

**嗓音**：换上去的是录音的嗓音，这个角色别的句子还是 H3 的。整集只换一句，听得出是两个人——`voice_check.py` 对写了 `audio` 的句子量的是录音本身（行尾标 `your recording`），和这个角色别的句子差出音区就报 `different_register`，这是预期的。三个办法：这个角色的台词都换（每一句都有嘴形的风险）；把录音当音色样本写进 `voice_reference`、重抽这个角色的段（§2 第 4 点——这才是这套流程里「用自己的声音」的正路，嘴也对得上）；用变声把这一句转到角色的音色（下表的 seed-vc，没有执行过）。

核对过的范围：用合成的片段和一句合成的「录音」，放的位置（人声起点落在 `start` 上，差不到一帧）、压掉与保留的时间段、电平、报告；导出的草稿和时间线只核对了写出来的文件（录音那条轨的位置和音量、片段上的音量关键帧、A5 上的片段）。没有用真人录音和真实的 H3 片段听过，草稿没有在剪映里打开过——音量关键帧在你那个版本的剪映里起不起作用，第一次打开时听这一句就知道。

## 5. 工具速查

| 用途 | 工具（仓库） | 许可 | 结论 |
|------|-------------|------|------|
| 字幕 / 质检的词级时间 | faster-whisper（skill 脚本默认）；`Qwen/Qwen3-ForcedAligner-0.6B`（已知文本强制对齐，更准） | MIT / Apache-2.0 | 采用。强制对齐器装在自己的环境里，包一个输出 `[{"text","start","end"}]` JSON 的小脚本，用 `--aligner cmd --aligner-cmd "python align.py {audio} {text}"` 接进 `retime_subtitles.py` / `qc_dialogue.py`（包装脚本需自写，未随 skill 提供） |
| 中文配音（默认） | IndexTTS-2.5（`IndexTeam/IndexTTS-2.5`，代码 `index-tts/index-tts`） | bilibili 模型许可：可商用，超大体量另授权 | 采用：音色与情感分开给（`spk_audio_prompt` = 锚点，`emo_audio_prompt` = 情绪样本，`emo_alpha 0.6–0.8`），多音字 `<行\|HANG2>` |
| 配音备选 / 方言 | Fun-CosyVoice3（`FunAudioLLM/Fun-CosyVoice3-0.5B-2512`）；VoxCPM2（`openbmb/VoxCPM2`，48 kHz） | Apache-2.0 | 采用 |
| 造声线 | Qwen3-TTS VoiceDesign → Clone | Apache-2.0 | 采用：出 6–8 s 单人干声（模型接受 2–15 s，短样本更稳），既作 H3 `<Audio N>` 又作克隆参考 |
| 定长配音 | OmniVoice（`k2-fsa/OmniVoice`） | 见仓库 | 试用 |
| 变声统一 | seed-vc；长连载 RVC / GPT-SoVITS V5 | 见仓库 | 采用（只转漂移句） |
| 拟音 | HunyuanVideo-Foley XL（`--enable_offload` 约 8 GB） | 见仓库 | 试用；商单别用 MMAudio（权重 CC-BY-NC） |
| 口播 / 唱歌整段重生成 | InfiniteTalk（`MeiGen-AI/InfiniteTalk`）、LongCat-Video-Avatar 1.6 | Apache-2.0 / MIT | InfiniteTalk 的用法见 `beyond-h3.md`；LongCat 只记了名字，没有评估 |
| 事后改嘴（§4） | LatentSync（代码 `bytedance/LatentSync`，权重 `ByteDance/LatentSync-1.6`） | 代码 Apache-2.0；权重的模型卡标的是 OpenRAIL++ | 没有执行过。OpenRAIL 类许可允许商用、附带使用限制条款，营利项目用之前把模型卡上的条款读一遍 |
| 事后改嘴（§4，中远景 / 预览） | MuseTalk 1.5（`TMElyralab/MuseTalk`） | 代码 MIT；README 写明权重可用于任何目的、包括商用，同时写着权重是在 HDTF 数据集上训练的、商用要向 HDTF 的所有者确认 | 没有执行过。它还用到 whisper、sd-vae-ft-mse、dwpose 等模型，各按各的许可 |
| 让 H3 听着给定音频生成（§3） | `badgids/ComfyUI-H3-ExactAudioLock` | MIT | 只有接线说明，没有执行过 |

上面三行改嘴 / 音频锁的许可是 2026-12-25 从各仓库的 LICENSE、README 和模型卡上读的，会变，用之前再看一眼。许可陷阱：MMAudio、F5-TTS 权重 CC-BY-NC；Fish S2-Pro 为 Research License；Fish Audio Drama 3 表演最强但 int4 也要 22 GB、商用限年收入 < 50 万美元——不在本机跑。

**显存纪律**：音频模型（5–17 GB）不能和 H3 同驻。TTS / 变声 / 分离 / 改嘴开始前先让 ComfyUI `/api/free`（`comfy_submit.py --free-every 1` 会在每个任务后发），整批做完再回去生成；`faster-whisper` 默认跑 CPU 就是为了不抢显存。

## 6. 没验证的（样片阶段各做一次 A/B）

seed-vc 44 kHz F0 模型在 H3 对白上的听感；音频锁 + Turbo 8 步对画面运动的影响；LatentSync 在 1344×768 H3 画面上的成功率；各 TTS 在 4090 上的速度与中文听感；TTS-Audio-Suite 与 H3 的 ComfyUI 环境是否有依赖冲突。
