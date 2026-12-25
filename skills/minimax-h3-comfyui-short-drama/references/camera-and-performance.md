# 运镜、表演、空间层与台词排播（实跑数据版）

> 来源：`docs/13-github-survey/09-long-tail-skills-and-misc.md`——swan7-py `h3-camera-motion-lib`（46 镜 × 130 条实跑逐镜 ✅/🟡/❌）、loopforge0 英文对照实验、forest-laoli-h3（`h3_lint.py` H1–H36）、garycaogan 盲评、3ALLBUY14、muse-collective / MacroSony 源码级发现、egguy886 h3-drama-kit（60 集量产结论，下文标（egguy886））。

## 1. 运镜能不能出来，取决于步数

- **4 步 Turbo 几乎抹掉运镜**，只能用于抽卡构图；有运镜的镜头精修用 **20 步、关 Turbo、`res_multistep/simple`、帧数 ≥ 124（三段式动作 192）、`ref_image_size = max`**（附带的工作流上：`--set 146.value=false --set 123.sampler_name=res_multistep --set 136.ref_image_size=max`；`max` 让每张参考图按原图大小进模型，token 多几倍、更慢）。
- 场景参考板是一笔交换：挂上后场景漂移降到约 1/4，运镜幅度减半（0.81× → 0.47×）。短剧的同一个场景要跨段保持，所以分镜默认挂（`use_scene_reference` 默认 true）；**运镜是主体的段**、或只出现一次的场景，在该段写 `"use_scene_reference": false`——不挂场景图，地点由场景描述的文字带入。
- 开场景别决定方向：运镜要收紧就从大全景开，要放宽就从近景开（dolly zoom / snorricam 例外，开在结束处）。镜头 / 机身型号是装饰，要宽就写宽景别。
- 开场全景必须**动**（运镜 + 持续动作）：固定全景开场首秒动作量 2.9 vs 推 / 跟 19.6；删 `holds a static shot`；`slow motion` 一段最多一次，带台词的镜头不写，整镜慢动作超过约 2.6 s 常常不慢——只让关键一刻慢（egguy886；11 月的版本说的是全片最多一次。§2 另一个来源的说法更严：不写升格）。

## 2. 运镜句写法

- 官方格式是「运动类型 + 幅度 + 速度」写进动词句：`The camera pushes in with small amplitude at slow speed`。幅度和速度照写，但只在两档里选：对白 / 情绪镜用 `small amplitude at slow speed`，要明显运镜才用 `large` / `fast`（`large / fast` 容易过驱且不叠加；`small` 偏惰性——出不来先加步数，见 §1）。
- 推拉写「焦距全程锁定」+ 距离 / 时长双锚（`slides forward 12 cm over three seconds`）；摇镜不写焦距；横移不写「视线锁定主体」；升降写「姿态保持水平」；甩镜必须命名落点；跟拍写相对位移不写 `follow her`。
- 单镜只一次运镜，分阶段拆成两个 `[Shot N]`；景别 / 角度 / 运镜三要素每镜给齐。
- 不写升格 / Hit-Stop / 变速；要「顿」写受力结果（`his head snaps back; the camera holds still`）。
- 打斗**每一击单独一镜、一镜一动作**（egguy886 实测 0.8–1.4 s 一击最利落；但 `lint_prompt.py` 对短于 1.2 s 的镜头报错，所以提示词里每击写 1.2–1.6 s，更碎的切点后期剪），写一次 `All action plays at full real-time speed`（egguy886）。
- 整圈环绕 / 子弹时间必须挂 pablodawson `minimax_h3_flf2v_lora_v1`，写圈数 + `At` 起止 + 「末了回到正面」收束句，不写速度词；荷兰角用 `H3_Dutch_Angle_Slider_v1`（权重 ≈ 倾角，1 ≈ 20°，常用 2.0）；Jojocodex camera_motion LoRA 默认不挂。
- 不命名贴身装置（写 Snorricam rig 会被画出来）；音频字段里不提相机 / 机位。
- **egguy886/h3-drama-kit v4.2（2026-12）新增的几条，都是作者自己的 A/B，这套流程没有在真模型上比过**——上面的写法出不来效果时拿来试，一次只改一样、同 seed 对比：
  - 修饰词：他的做法是普通幅度的运镜**不写**幅度 / 速度（说单独的 `with small amplitude` 没有作用，还会让复合运镜失效），`with large amplitude at fast speed` 只留给整圈环绕、急推、甩镜、急变焦。这和上面第一条的官方格式不一致：小幅运镜出不来时，去掉修饰词是「加步数」之外的另一个可试项。
  - 前景视差：推和横移的镜头，在画面边缘放一两件近处的深色物体（柱子边、垂下来的绳子、箱子），让它们随运镜扫出画面——没有近景参照时推镜容易变成原地放大。
  - 甩镜写三样：起点的主体、中间掠过的东西、落点的主体，并写镜头停在落点上直到最后一帧（他的数字：摇速快到 9 倍）。
  - 急变焦 H3 实际要 2–3.5 s 才推完，提示词写不快；他照常生成，后期把说完话之后的那一截压到 3 帧（他的 `drama_snap.py`，本 skill 没有对应脚本，剪映里对那一截做变速是同一件事）。
  - 连续两段快动作相接：下一段开头有 0.35–0.50 s 的起步慢。`[Shot 1]` 写成动作已经在进行中（`already mid-stride`），装配时把这一段的 `in_frame` 从默认的 2 手调到 9–12（开头这几帧上没有台词时）。

## 3. 表演与静止

- 静止写「站在原地、呼吸、眨眼、衣发微动」，不写 `completely still`；表情写「变化 + 时序」不写状态。
- 禁「刚性单一姿势」类不可能指令（运镜幅度掉 80%）。
- 一镜最好 ≤ 2 人且只给一人写动作（校验器的硬上限是 3 人，见 `storyboard-and-assets.md` §1）；第二人禁 `watches him go` 类跟随句。

## 4. 空间层防崩（forest-laoli）

- 全片一张**空间锚点卡**（单数家具 + 站位 + 门窗初始开闭态），每段复述；每镜末尾一句正向维持句。
- 未开门段写 `the … door stays shut`；开门段场景标 `partially_preserved`；画外敲门只进 `overall_soundscape`。
- 人物不穿门洞 / 窗洞（alpha 融化）；禁 `wall of …` 类堆叠描述。
- **氛围层**：参考图能覆盖的（外形 / 家具）一句带过；覆盖不了的（光源方向、光质、空气介质、三色色板、前景遮挡景深、材质高光）写到死，放在 `[Shot 1]` 之前；至少写光位 + 介质 + 前景。

## 5. 台词排播（与 prompt-format §4 互补）

- H3 把全部 `<d>` **按文本顺序连续铺轨**，`[Shot N]` 不决定发声时刻；字数 ÷ 3.3–4 字/秒 ≈ 镜头时长，前两句定基准；单镜正文 60–120 词为宜（`lint_prompt.py` 在单镜超过 240 词时警告：脚本出的提示词只数分镜自己写的那部分——景别、动作、表演、运镜、台词，脚本加进去的场景、站位、外貌和结束状态不算；手写的提示词分不出来，首末镜放宽到 300）。
- **对白段不要精简提示词**（人声会提前 1.5 s 开口）；动作段可用 < 400 词精简版（动作量 +60%）（egguy886）。
- egguy886 的更保守做法：每镜 ≥ 2.5 s（含末尾停留），`max_shots = floor(duration / 2.5)`（本 skill 的硬下限是每镜 1.2 s、有台词的镜 3 s，镜头数按段长分档，见 `storyboard-and-assets.md` §1）；按台词估时：中文 4.3 字/s + 标点 0.4 字 + 0.25 s 起 + 0.55 s 收，收尾镜 +15%（egguy886 的估时公式；总字数硬上限仍以 `storyboard-and-assets.md` §1 的 (段长 − 2 s) × 4.5 为准）。
- 每个 `<d>` 显式归属三选一：口型同步（露脸、`speaks to the camera`）/ 画外音（`says in an off-screen voiceover … while her lips remain completely closed`）/ 无台词；`<d>` 覆盖全程不留空档。
- 末句与切点留 ≥ 0.2 s；弱读虚词（都 / 也 / 就 / 了）在**定稿台词之前**与用户商量着换成双字实义词——台词一旦锁定就不再改写；音色参考用短样本（模型接受 2–15 s，实测 6–8 s 最稳）；无台词片不接音频参考、不声明 `<Audio N>`（egguy886）。
- 台词里的 `...` 换成逗号（否则停顿处塞乱码插词，换 seed 无用）；总述只写动作不转述台词；英文氛围句删掉并加 `Speak only the quoted dialogue lines`（多说词 9.3% → 1.3%）；个别段被念出声线开头时只对该段去掉 `Name, a man of N:`（egguy886）。
- 生成时声音行全集统一「安静房间底噪 + 动作声 + 干净人声」，环境声 / 音效 / 配乐后期按场景连续铺；原生对白音色每段漂 1.7 半音，用 seed-vc 统一而不是 TTS 重配（egguy886）。
- `fully_copy` 语音有 ~0.45 s 系统位移；`reference` 音色迁移受角色表观性别强拉——`<Subject>` 描述与音色性别要一致；同一个说话人的 `<Subject>`、`(Sx)`、`<Audio>` 在定义行里绑在一起（`<Audio 1> is the voice-timbre reference for <Subject 2> (S1)`），编号各按各的规则，不要求相等；`<Picture N>` / `<Audio N>` 的编号必须与接线顺序一致。

## 5c. 补充（`12-fresh-followup.md`）

- 段末的「只说引号里的词」由 `build_prompts.py` 自动加：多人对白 `Speak only the quoted dialogue lines. Those are the only words in the video.`，单人 `… After that nobody says anything else.`；无台词段在 `[Shot 1]` 里写 `Nobody speaks in this video; every mouth stays closed …`（来源做法的原句是 `They speak naturally… Those are the only words.` / `Nobody speaks, there are no words at all`）。
- 一段 ≤ 1 次 `turn / spin`；禁 wink / blow a kiss / raise eyebrow / lick（会切脸特写）；LoRA 触发词不进有台词段（实测会被角色念出来：`DY` 念成 "D.Y."；去掉词，LoRA 照挂）。
- 长独白镜用**四分之三正面**，侧脸近景 ≤ 2 s；Dolly Zoom 单独出 6–7 s 单镜再裁 3.2 s 替入，不在 15 s 多镜段内做。
- 动作镜用首尾帧时写 `Between these two frames the motion is continuous and physically connected, not a cut`。

## 6. 题材判断（garycaogan 盲评）

- 动漫 / cos 题材 H3 直出可胜 Seedance（4:0）；**中文真人对白戏直出 0:4 输，垫首帧后 4:0 赢**——真人对白段必须先出首帧（或每镜一张分镜图，第一张作后续参考）再 I2VA / Ref2VA。
- 有台词的段落成片必跑 OCR 查烧字幕与错字；「不要 BGM / 不要字幕」会把 BGM 与字幕招进来。

## 7. 参考媒体预处理（源码级）

- `MiniMaxH3ReferenceToVideo` / Motion-Context **不重采样参考视频**：输入当 24 fps 序列按帧数截断，30 fps 源被截短且慢放（fps/24）——先按真实时间戳重采到 24 fps；16:9 源会被 `adapt_canvas` 到 1344×768。
- 参考图短边缩到 1024 px（快 15%、画质同）；用哑光均匀照明的角色图（脸部油光来自参考图肤质）。
- 否定式效力排序：不提名字 ＞ 替换式（`不保留 X，改为 Y`）＞ 裸否定（禁）；交付前过 L1 词表（不移动 / 不晃动 / 不转身 / 保持不变…）+ 白名单（不同 / 不仅 / 不断…）两级判定。
