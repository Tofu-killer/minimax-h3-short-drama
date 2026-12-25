# 症状 → 原因 → 修法（禁忌清单）

> 综合：本仓库 `docs/reviews/ep01_test`（真实成片评审）、`docs/11-acceleration.md`（4090 / 4060Ti 实测）、MiniMax 官方生态索引、GitHub 各节点 README 的 Known issues。精读报告见 `docs/13-github-survey/`。

## A. 画质 / 速度

| 症状 | 最常见原因 | 修法 |
|------|-----------|------|
| 控制台刷 51 行 `ERROR lora diffusion_model.blocks.N.adaln_proj.linear.weight shape '[96768, 8]' is invalid for input of size 260112384`（最后一行是 `final_layer`；任务照常跑完，不会中断） | FL2V 8 步 **v1.2** 的 LoRA 挂在了 `pruned` 底模上：它多改的 51 个时间调制层在 `pruned` 底模里是另一种存法，被逐个跳过，只有 208 个模块生效 | 换成 `minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16` + shift 6 / 3（附带的 `h3_fl2va*.api.json`）；正常时控制台是一行 `… 208 patches attached`、没有 `ERROR lora` |
| 同样的 51 行 `ERROR lora … adaln_proj …`，挂的是 Turbo Fusion | 用了不带 `pruned` 的那套 Fusion 文件：它的时间调制层是按完整底模存的，`pruned` 底模上对不上，被逐个跳过 | 换成仓库 `pruned/` 目录里同名、以 `_pruned_comfyui` 结尾的文件（`local-stack-and-acceleration.md` §2）；`comfy_submit.py` 的预览会提前指出这种配错 |
| 片段放大或调色之后有压缩痕迹：暗部渐变出色带、颗粒糊成块、细纹理发虚（ComfyUI 里的预览就是这个文件，所以在界面上看不出差别） | ComfyUI 0.37.2 的 `SaveVideo` 在 `auto` 下用编码器自己的默认质量（H.264 CRF 23）；0.39.0 起默认才是 18。成片阶段 `mix_episode.py` 用的是 CRF 16，损失出在片段这一步 | 要进成片的片段提交时加 `--crf 16`（`comfy_submit.py`；文件会变大——按 H.264 的一般规律是两三倍，颗粒重的画面更多，没有在 H3 的片段上量过）。**这个选项的写法对过 0.37.2 的源码，但没有在真实的服务器上存出过文件，「加了之后痕迹就没了」也没有人看过**——在这台机器上第一次用之前先做 `assets/first-run-checklist.md` 第 2a 项（几秒，不用模型），重跑一段之后先放大看暗部是不是真的好了，再去重跑别的段。已经出好的分三种：**只出了草稿的**不用动——精修从留下的 latent 起步，不经过草稿的 mp4，精修时带 `--crf 16` 就行；**已经精修过、成片里用的就是那个没带 `--crf` 的精修片段**——把二采带着 `--crf 16` 再跑一遍（一采不重跑），换进剪辑单后重新混音，步骤见 `quality-pipeline.md` §2「已经精修过的片段补 CRF」；**没精修、草稿直接进了成片的段**——草稿的 mp4 就是成片用的那个文件，补做精修或者把草稿原样再出一遍（同一节「没精修、草稿直接进了成片的段」）。哪条是带了的：`project_status.py` 的 takes 一行写着 `saved with --crf 16` / `saved without --crf` |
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
| 挂了参考图 / 音色，脸或嗓音还是守不住 | 蒸馏 LoRA 本身会削弱参考的约束——ComfyUI 官方 H3 教程的原话：Turbo「faster, weaker reference/audio」，参考必须守住时建议 20–25 步 | 先确认参考真的接上了（`vae` / `audio_vae`、预览里的接线表）；再把这一段改成不挂 Turbo 的 20–25 步重出（新片段，要重新选片）；风格 LoRA 和参考抢控制权，要守参考时强度降到 0.5 左右（同一页）。**只有一个人守不住、别的都像**：按本页 §D 的顺序查，便宜的先做 |
| 精修出来和草稿不是一个味道：脸或画风变了、角色 LoRA 的特征没了 | 二采用的模型和一采不是同一套：草稿带了 `--lora`、精修命令没带；或者中途换了 Turbo 文件、底模、`ref_image_size` | 提交前看预览：`--from-latent` 那一行出现 `WARNING: … it was sampled with --lora …`（或 `… on <另一个底模>`）就照括号里的写法补上；Turbo 开关不一样只给一句 `Note:`（20 步的片段配 `--set 146.value=false --set 300.steps_override=0`）。已经出了的：`project_status.py` 的 takes 一行会写 `!! not run the way the take was made`，next 一行给出带着那条 take 自己设置的重跑命令；`make_edl.py` 把这种片段放进剪辑单时也会 `WARN` |
| 成片里某一段只剩画面中间一条，或者两边（上下）大黑边 | 这一段的片段和成片不是一个形状——比如竖屏素材进了 16:9 的片子。`--fit cover`（默认）把它放大到铺满再裁，768×1344 的片段在 1920×1080 里只剩高度的中间 32%；`--fit contain` 保全画面、其余涂黑 | `make_edl.py` 和 `mix_episode.py`（含 `--dry-run`）会逐段 `WARN`，写明两种裁法各丢多少。剪辑改不了形状：这一段按成片的形状重做（竖屏源视频先裁成 16:9 再当参考，`beyond-h3.md` §0b），或者认下其中一种损失 |

## B. 内容 / 逻辑

| 症状 | 原因 | 修法 |
|------|------|------|
| 道具是虚构的（例：保险柜里的红色物品） | 请求里没有道具参考图，只有人物与场景 | 道具目录化、绑定进 `prop_ids`、`the exact item shown in <Picture N>` + `no other item is substituted` |
| 角色换装、长出喷气背包 | 该段没带该角色的服装参考；否定句被渲染 | 每段都带角色 2 图；正向锁定（`his back is bare except…`） |
| 剧情里该换的衣服没换（或换了一半） | 只在文字里说了新衣服，挂的还是旧衣服的全身图——图压过文字；或者为新衣服另建了一个角色 | 角色下登记 `variants`、段里写 `wardrobe`，变体的全身图由冻结的全身图编辑而来（`storyboard-and-assets.md` §3「换装与年龄变体」） |
| 角色瞬移 / 消失 / 多出一个人 | 多人镜头未写明每人位置与动作；`continuity` 为空 | 每人每镜都写位置/姿态；`end_state`→下一段开场；群像先写人数 |
| 台词复读两遍 | 台词写了两处（动作句 + 对白句）；无 (S1) | 只写一次 `<Subject 1> (S1) says softly, <d>…</d>`（六段式；三段式是 `The woman … (S1) says: <d>…</d>`） |
| 错人张嘴 | 一镜两人开口；听者没写闭嘴 | 一镜一人；`listens with mouth closed`。官方提示词指南承认多说话人加音色参考时会分错人：台词要挂在看得见的动作上而不是只靠时间码；还分错，就把每个人的那句话在外面单独做成音频，用 `fully_copy` / `partially_copy` 引用（`audio-and-post.md` 的先音后画链路） |
| 字幕重复/乱码 | 让模型画字幕 | 后期烧录 |
| 人物站在一片纯色背景里（白 / 灰），场景没出来 | 角色参考图的纯色底被带进了画面：这一段没挂场景图，场景描述又短（egguy886/h3-drama-kit 记录的是灰色棚拍底，它为此写了一个专门的扫描；白底有没有同样的事这套流程没有统计过） | 联络表上一眼能看出来。重抽之前先给这一段挂上场景图（`use_scene_reference` 不要关）或把场景描述写具体，`[Shot 1]` 开头就写出地点里的东西；首帧图最稳（首帧把环境一起钉住） |
| 画幅不对 | 把 16:9 写进文字 | 用节点/参数设定宽高 |
| 跨段空间不连续、背景人物移位 | 用「continue the previous video」做续写 | 默认硬切 + 文字交接（`observe_take.py` + `"@observed"`）；同机位连续动作才用尾帧作 `first_frame`（`ref2va`，同时带角色参考）、latent 续接节点（Motion-Context 类）或 FL2VA 2–4 s 转场段 |
| 拼接处闪帧 | 边界帧重复 / 不同编码参数 concat | 统一转码后 concat；检查首尾重复帧 |
| 接力的两段之间，画面往回跳了一下（上一段的动作多走了几帧，下一段又从前面那一下开始） | 下一段的首帧取自上一段结尾前的某一帧（`extract_tail_frame.py` 默认取结尾前 0.2 s，`--sharpest` 可能更早），上一段却照常播到片尾 | `make_edl.py` 在 `hand-off:` 一行里报出多播了几帧；`--cut-at-handoff` 把上一段落在取帧的那一帧（有台词会被切到时不裁并说明）。见 `continuity-long-video.md`「挑帧和裁上段」 |
| 取出的尾帧其实是上一次的旧图 | 旧版 `extract_tail_frame.py` 按文件时长找帧：音轨比画面长、或 `--back` 小于一帧时什么都没写，却打印成功 | 现在按帧号取帧、帧数是数出来的；没写出文件时退出码 2。用旧版取过尾帧又碰上这两种情况的，重取一次 |
| 同一个房间的两段接起来一亮一暗、一冷一暖（单看哪一条都没毛病） | 每段单独采样，曝光和白平衡各出各的；或者两段的输入不一样（一段带场景图一段没带、镜头的 `lighting` 写得不同、只有一段用了首帧） | 精修前：`make_edl.py … --accepted` 出粗剪 → `contact_sheet.py --edl` 看每个切点两侧，换一条草稿或重抽；片段已经做完：`mix_episode.py --match-scenes` 把同场相邻段拉齐（差太远的不动）；进剪映的要手调。`qc-and-assembly.md` §3「同一场的两段接起来一亮一暗」 |
| 夜戏的片段，质检说「少一个镜头」，联络表上看却是切了的；或者说「多了一个切点」，画面里其实是灯被打开 | 质检量的是像素差，画面越暗数值越小。脚本会按画面亮度放宽（报告行带 `level=`），但亮度低于 0.09（接近全黑）时不再往下跟，两个相近的暗镜头之间的切点可能看不见；反过来，两帧之间出现并保持的亮度变化（开灯、推门进光）在检测器眼里就是硬切，亮场暗场都一样 | 以联络表为准，不要只凭这条 WARN 重出：缺镜的提醒里带 `very dark` 就是这种情况（`qc-and-assembly.md`「暗场」）。暗场的阈值是用压暗的片子标的，不是真实夜戏，头几条夜戏片段都对一下联络表 |
| 在提示词文件里改好的一句话，后来出的片段里又没有了 | 这句话只改在 `prompts/<集>/<段>.txt` 里，没写回分镜；之后用 `--discard-edits` 重建过，或者文件是旧版本脚本建的（没有指纹，重建直接覆盖） | 措辞写回分镜对应的字段再重建（`prompt-format.md` §8b）。哪条片段用的是哪份文字：片段文件夹里的 `prompt.txt` 就是它当时的提示词，`media.json` 里有 `edited_by_hand` 的是按手改的文件出的 |

## B2. 性能悬崖与隐性错误

| 症状 | 原因 | 修法 |
|------|------|------|
| 某几步突然慢 3–17× | 4090 单段 > 328 帧（345 帧触发） | 段长 ≤ 328 帧；1280 宽改 1216 |
| 某一步突然停几分钟又自己恢复：GPU 占用 100%、功耗只有约 100 W，任务管理器的「共享 GPU 内存」多出几百 MB | Windows 上显存刚好占满时 DynamicVRAM 的停顿（`WASasquatch/ramp-comfyui` 作者在 4090 上的记录：一次 4 分钟，一次 18 分钟） | 启动 ComfyUI 时加 `--vram-headroom 1`（他四次里四次没再出现；`--reserve-vram` 不管用）——便携版加在 `run_nvidia_gpu.bat` 第一行的末尾，怎么和「溢出到系统内存」「真的卡死」分开、等多久算卡死，见 `local-stack-and-acceleration.md` §5b。本流程没有复现过，试完把结果记进 `logs/machine-notes.md` |
| 给 `SaveVideo` 设了 CRF，文件大小没变 | 只写了 `format.codec.encoding.crf`，没有同时把 `format.codec` 设成 `h264`、`format.codec.encoding` 设成 `re-encode`：服务器只读「选项带出来的」那几个输入，其余不报错直接丢掉 | 用 `--crf N`（三项一起设）；自己用 `--set` 写时，连着服务器的预检会报 `… is read by nothing` |
| VAE 解码出格子 | tile > 256 | 保持 256 |
| 右 / 下边缘色条 | 二采 latent 宽高为奇数 | 像素 32 倍数且 latent 偶数 |
| 重噪二采花屏 | stock `AddNoise` 对 CONST 流二次缩放 | rockerBOO `MiniMaxH3AddNoise` |
| 换了一个更小的视频 VAE 之后画面全花，控制台有 `Missing weight for layer decoder.transformer_blocks.NN…` / `Missing VAE keys`，或 `No VAE weights detected, VAE not initalized` | 轻量解码器（Sol-H3-VAE、LynnReal light VAE、LightVAE Lite）要更新的 ComfyUI：0.37.2–0.38.2 把解码器写死成 36 层，层数少的文件缺的层是随机值；Sol 的结构 0.44.0 起才支持 | 0.37.2 上用官方的 `minimax_h3_video_vae_int8_convrot.safetensors`；想用轻量解码器先升级（各自的最低版本见 `local-stack-and-acceleration.md` §2「更快的视频解码」） |
| LoRA 好像没生效 | 日志无 `… 208 patches attached.`（这一行只在默认的 DynamicVRAM 加载路径下有；带 `--disable-dynamic-vram` / `--highvram` / `--gpu-only` 启动的没有，那时看有没有 `ERROR lora`） | 检查加载顺序 / 文件；预览里 LoRA 文件名和开关对不对 |
| 画质微糊、偏噪 | int8 底模上把 LoRA 反量化合并 | 运行时分支 / bypass |
| 采样中途卡 18–43 s | 轮询 HTTP | 轮询间隔 ≥ 20 s |
| 同配置越跑越慢（1.8×） | CUDA 崩溃前兆 | 重启 ComfyUI |
| 成片里字幕写的和嘴里说的不是一句 | 段采纳之后改了分镜的台词，又用 `--pick` / `--overwrite` 重建了剪辑单条目：字幕换成新词，片段念的还是旧词 | `mix_episode.py` 这时以退出码 4 结束并点名是哪一段；四条出路见 `qc-and-assembly.md` §3「采纳之后又改了台词」 |
| 重新混了一次音，烧好的字幕 / `--match-scenes` 调过的亮度没了 | `--ass`、`--match-scenes` 只作用于那一次混音，不记在剪辑单里 | 用 `project_status.py` 打印的混音命令（照盘上成片的报告带齐选项）；自己敲漏了时 `mix_episode.py` 会 `WARN` 并写出要补的选项 |
| 竖屏版混出来是横屏，文件名却叫 `…_9x16.mp4` | 复制了剪辑单，漏了带 `--size 1080x1920` 的那次 `make_edl.py` | 补跑它；`mix_episode.py` / `retime_subtitles.py` / 导出脚本对「还带着原名的拷贝」都会 `WARN`（`qc-and-assembly.md` §3「竖屏（9:16）交付」） |
| 换装的那几段开场还是旧衣服 | 首帧是加 `wardrobe` 之前做的，输入里没有新行头的全身图 | `plan_stills.py` 的 `CHECK <段>`：重出这张首帧，或看过没问题用 `--fits` 确认（`storyboard-and-assets.md` §3） |

## B3. 写法级的缺陷词（别的 H3 流水线的返工记录）

**这一节没有一条在本仓库的 H3 出片上验证过。** 全部转述自 `egguy886/h3-drama-kit`（MIT）示例项目里的规则——那位作者在云端竖屏短剧（一部现代都市、一部古装武打）上看片返工攒出来的；「会怎样」一栏是他的说法。「他说会怎样」一栏只写他写明了的后果，「—」表示他的规则里只有改法。用法：片子里出了毛病、又正好是左栏的写法，先改写法再换 seed。前五条 `validate_episode.py --rhythm` 会提示（`wording -` 开头，`storyboard-and-assets.md` §5d），其余只在这里。

| 这么写 | 他说会怎样 | 改成 |
|--------|------------|------|
| 给皮肤写颜色：`cheeks flush`、`goes pale`、`the colour drains from her face` | 发红「会画成皮炎红斑」 | 写脸和身体做了什么；最多 `a faint warm pink` |
| `eyes light up / shine / sparkle` | — | `the corners of his eyes crinkle`、`her eyes widen` |
| 这一段只绑了一个角色，文字里却有 `two hooded figures`、`a stranger` | 「H3 会凭空造黑衣人」 | 登记成角色并配图；或留在画外（墙上的影子、门外的声音） |
| 一镜里三个以上快动作（`slips, falls and kicks …`） | — | 一镜一个动作 |
| 进出门 / 电梯 / 车，没写相对机位的方向 | — | `away from the camera` / `toward the camera` / `seen from behind` |
| 第 2 镜以后的镜头里没写到人或手（`The camera cuts to a wide shot of the hall.`） | 「容易被渲染成空场景」 | 每一镜都点到人：谁、在哪、在做什么 |
| 一段的第一镜里人就在走动 | — | 第一镜让人定在上一段结束的位置，走动放到后面的镜头 |
| 门、车门「自己打开」（`the door swings open`，没写谁开的） | — | 让开门的人入画 |
| 全景里写一群人的剧烈动作 | — | 全景只让一个人动，群体反应拆到近一些的镜头 |
| 车内戏没写机位（从哪个座位、朝哪看） | — | 写明机位：`from the back seat, looking at the driver's profile` |
| 同一场戏里两个不同的角落（吧台 / 卡座）共用一张场景图 | — | 每个子空间一张场景图，各自一个 `scene_id` |
| 会变的道具没写当前状态：拉链、雨伞（室内要写 `closed`）、门、杯子 | 他的审片清单里有一项就是「物件状态和描述相反」 | 每次出现都写状态 |
| 一样东西在一镜里改变形态（合着的包裹打开、露出里面的人） | 「会在半空提前长出双腿」 | 拆成两镜：合着的一镜，已经打开的一镜 |
| 戒指和吊坠写在同一镜 | 审片清单：「戒指 / 项链 / 吊坠数量或位置不对」 | 一镜只让一件小饰品入画 |
| 身体上的痕迹（痣、疤、指印）出现在非特写镜头，或没有对应的特写参考图 | 审片清单：「伤痕像溃烂 / 缝线 / 纹身」 | 只在特写里出现，并给一张特写参考图 |
| 键盘 / 打字的特写；镜片上有字；屏幕上要有可读的字 | — | 拍拇指和屏幕边缘、或拍脸；镜片只写反光；屏幕上的字后期叠 |
| 笔记本电脑没写屏幕朝哪 | — | 写明机位在屏幕前还是屏幕后 |
| 写「画面倒置」 | 审片清单里「画面倒置」是一类硬伤 | 摄影机正放，写人的头朝下 |
| 尸体、装昏的人 | — | `completely frozen motionless, zero breathing or swaying` |
| 闭着眼闻、听（没有可见的东西在动） | 「易像犯困发呆」 | 睁眼，加一个可见的动作（手指捻起东西凑近鼻子） |
| 多人镜头里一个人有异常的特征（白瞳） | 「会把对手眼睛也串色成白眼」 | 特征交给角色图；提示词里写明其他人的眼睛是正常的 |
| `curved saber` 这类「弯的」器物 | 「会连同木刀柄一起掰弯」 | 写直的部分是直的：`a straight … hilt` |
| 咳血 / 吐血的镜头里有兵器或金属词 | 「会在吐血时生成挥剑金属声」 | 拆镜，有血的那一镜不写兵器 |
| 风格行里写了胶片或器材的牌子；人物表里的衣服带牌子 | 牌子印到了道具和衣服上，而且一连很多集都有（见下） | 风格行只写质感（颗粒、反差、色温），不写牌子 |

**同一个毛病在三段以上出现，就不是抽卡的运气**：它写在风格行、角色的 `identity_phrase` 或者某张参考图里（上面最后一行是那位作者遇到的两个例子：一个商标出现了 11 集，一个胶片牌子印到了 3 集的道具上）。回去改那一处，不要逐段换 seed。

各运镜最少要多长（同一个项目的镜头词库；`ok` = 作者说在成片里用过，`trial` = 他自己也还没验证）：

| 运镜 / 镜头 | 最短 | 他写的「避免」 |
|-------------|------|----------------|
| 缓推（ok） | 2.4 s | 同一段里用两次 |
| 侧面跟拍（ok） | 2.0 s | 用在对白镜头 |
| 俯拍（ok） | 1.6 s | 人在画面里太小——大俯拍里衣服会画错 |
| 逆光剪影（ok） | 1.6 s | 这个人第一次登场、又要观众认出脸 |
| 极特写（ok） | 0.8 s | 连用两个以上；用在台词镜头（嘴部极特写口型容易崩） |
| 反应插镜（ok） | 1.0 s | 反应镜头里的人张着嘴（会被当成说话） |
| 拉出揭示（trial） | 2.6 s | 拉出来之后露出没定义的人或空间——模型会自己补人 |
| 横移揭示（trial） | 2.4 s | 扫过的人超过 3 个 |
| 上摇揭示（trial） | 2.4 s | 摇过的区域有文字或屏幕 |
| 小幅环绕（trial） | 3.0 s | 大幅环绕（背景会重画、脸会漂）；三人以上 |
| 转焦（trial） | 2.4 s | 同时要看清两张脸 |
| 手持轻晃（trial） | 1.6 s | 大晃（容易糊脸，切点检测也会误报） |
| 负空间构图（trial） | 2.0 s | 空出来的区域有门或走廊——会被补上人 |

本 skill 的 `camera -` 建议用的是 2.0 s（运镜）和 3.0 s（环绕），来自同一位作者更早的检查脚本；上表更细，两套都没有在本仓库量过。读的记录：`docs/13-github-survey/19-h3-drama-kit-example-project-2026-12-25.md`。

## C. 组合禁忌（不要同时做）

- 两个蒸馏 LoRA（Turbo + PDD / FastH3 / Hyperflow / DMAD）叠加 → 过蒸馏。Turbo Fusion 本身是 lightx2v Turbo + Pika Flex + Larry v4 合并出来的，再叠其中任何一个也算。
- VDN / PDD 的量化权重 + 另一个加速 LoRA → 这些权重已折叠蒸馏。
- SageAttention + `MiniMaxLowVRAMAttention`。
- 原生 `ModelAttentionBackend(comfy kitchen)` + FeiHou 流式块模式。
- 精修档开 Spectrum / BlockSparse / FirstBlockCache / ForecastCache / TE-Speed 等有损加速；两种跳步缓存同开。
- 一个镜头内多个运镜；一个镜头内两人说话；一段内给角色换装。
- Image-VAE（单帧图专用）用于视频解码。
- 删除节点来「关掉」功能（后面想用找不回）→ 用旁路 / Fast Groups Bypasser。

## D. 一个角色的脸守不住，别的都像：按这个顺序查

参考图、提示词、步数、首帧各有一个办法，散在几份文档里；这里只排顺序——**不花 GPU 的先做，要重出片的后做**，每一步只改一样，改完出 2–3 个 seed 再看。两种常见的情况其实是两个原因：「这个人不像、场景倒很像」多半是别的参考把他压住了（第 3 步）；「谁都不太像」多半是 Turbo 削弱了参考（第 5 步）。

1. **参考真的进了模型吗**（不花 GPU）：`comfy_submit.py … --dry-run` 的预览里有接线表——这个人的图是第几张、提示词里他的 `<Subject N>` 写的是不是那张 `<Picture N>`；`vae` / `audio_vae` 接着没有。参考总数超过 6 个时校验器会提醒，超了先减（`storyboard-and-assets.md` §3 的「数量」一行）。
2. **他的参考图本身**（不花 GPU）：两张单人单视图——`face.png`（头肩特写，脸占满画面）放第一、正面全身放第二；白底、无字无道具；一张图只管一件事，脸占画面 ≥ 1/3、正面。三视图拼板、合影、带场景的剧照都会把他的脸分到很少的像素（`storyboard-and-assets.md` §3「角色」一行）。图不合格就重做图，后面几步都救不回来。**每人只带了一张图的**，先看他那张是哪一种：全身或半身（脸只占一小块）——补一张头肩特写放在它前面，这是这一步里最值的改动；已经是头肩特写——不用为了凑数再加全身，多一张图就多一份和别人抢的份量，服装交给文字或首帧。
3. **让别的参考让一让**（改分镜、重建这一段的提示词，然后重出草稿）：一段里参考的份量是「重者胜」。先拿掉场景图——`"use_scene_reference": false`，场景改由文字和首帧交代；别的角色只带脸——`"character_refs": {"<另一个人>": 1}`；这一段不开口、不露脸的人不带图（`0`）。写法都在 `storyboard-and-assets.md` §3「数量」一行；改完 `build_prompts.py <分镜> --out <提示词目录> --only <段>`。**代价要先想好**：场景图拿掉之后，房间只剩文字在管——「场景倒很像」的那份像会丢掉一部分。每个人本来就只带一张图时，这一步能动的也只有场景图；要让脸回来、房间又不丢，就和第 6 步一起做：首帧里房间和这个人的脸都是对的，用 `--anchor` 钉在第 0 帧，场景由首帧带着，不用再占一张参考。
4. **风格 LoRA**：挂着的话降到 0.5 左右，或者先摘掉出一条对比——它和参考抢控制权（`lora-and-style.md` §3）。
5. **这一段不用 Turbo**：`--set 146.value=false`（20 步，`h3_fl2va*` 里是 `105:126.value`），需要时再加 `--set 136.ref_image_size=max` 让参考按原图大小进模型（更慢；`assets/workflows/README.md` 的参数表）。官方教程的说法是 Turbo「faster, weaker reference/audio」。这样出的是新片段，要重新选片；它的精修也要关 Turbo 并配 `--set 300.steps_override=0`——`project_status.py` 打印的精修命令已经带着这条 take 自己的 `--set`，`--from-latent` 时参考尺寸自动跟着那条 take 的记录走。
6. **把脸交给首帧**：先在出图阶段把这一段的首帧做对（Edit 2511，这个人的 `face.png` 当参考；构图都对只有脸不像就【换头】，`image-stage.md` §4 第 4 步），过身份门禁（`identity_gate.py`），再让 H3 从这张首帧开拍：`ref2va` 加 `--anchor` 把它钉在第 0 帧，或者这一段改成 `i2va`。H3 只需要把一张已经对的脸保持住，比凭参考图画出来容易。
7. **拆镜头**：三个人同框、这个人又站得远，脸只有几十个像素时谁也守不住——把他的戏拆成他自己的近景段（参考少、脸大），群像镜头里让他背身或处在景深外。
8. **还不行才试逐参考强度**：`RAMP Reference (H3)` 给这一张参考单独加强（`beyond-h3.md` §0b 的表）。要手工接节点，本流程没有跑过，放在最后。

连续两批都是同一个毛病 = 不是运气（铁律 10）：回到上面往下走一步，不要继续换 seed。
