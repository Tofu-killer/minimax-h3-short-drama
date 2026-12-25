# 发布之前：片头字与卡片、封面、预告、多语言字幕、平台参数、AI 标注

> 发完之后做下一集：`storyboard-and-assets.md` §7（`scripts/new_episode.py`）。

> 依据：平台和法规的事实是 2026-12-25 从各自的官方页面读的（每条后面有出处），**会变，发之前自己再看一眼**；没找到官方说法的地方写明了「没找到」，不给数字。本页的脚本（`add_titles.py`、`make_cover.py`、`make_edl.py --free-cut-from`、`retime_subtitles.py` 的英文字幕文件）在合成素材上跑通并进了 `selfcheck.py`，没有在真实成片和真实平台上传过；剪映草稿里的文字轨是按库的说明写的，没在剪映里打开过。
> 许可不是本页的主题：模型许可的条款摘录在 `model-and-modes.md`，声音工具的在 `audio-and-post.md` §5，出图模型的在 `image-stage.md` §1。

## 1. 成片文件本身：`mix_episode.py` 写出来的是什么

`final/ep01.mp4` 不用再转一遍。下面左列是脚本的固定做法（在这台机器上混出来的文件里逐项读过），右列是 YouTube「推荐的上传编码设置」页的要求（<https://support.google.com/youtube/answer/1722171>）：

| | `mix_episode.py` | YouTube 推荐 |
|---|---|---|
| 容器 | MP4，moov 在文件开头（`+faststart`） | MP4，moov atom 在前，不要 edit list |
| 视频编码 | H.264 High，逐行，CABAC，4:2:0，2 个连续 B 帧，闭合 GOP = 帧率的一半（24 fps 时 12 帧） | 同左（逐项一致） |
| 码率控制 | 质量恒定 `--crf 16`（默认），不设上限 | 可变码率，「No bitrate limit is required」；给了参考码率（下表） |
| 帧率 | 剪辑单的 `fps`（默认 24，和 H3 生成的一致） | 按拍摄 / 生成时的帧率上传，不要转 |
| 色彩 | BT.709，有限范围，三个标签都写 | SDR 用 BT.709 |
| 音频 | AAC-LC，48 kHz，立体声，按 320 kbps 编码（声音简单时实际码率更低）；响度 −14 LUFS、真峰值 ≤ −1 dBTP（剪辑单的 `loudness`，混音结尾会核对） | AAC-LC 或 Opus，48 kHz，立体声建议 384 kbps |

YouTube 的 SDR 参考码率（同一页）：1080p 8 Mbps（24 / 25 / 30 fps）/ 12 Mbps（48 / 50 / 60 fps）；1440p 16 / 24；2160p 35–45 / 53–68；720p 5 / 7.5。`--crf 16` 的码率随画面变：暗、静的片子低，颗粒重、运动多的高。看实际数字：`ffprobe -v error -show_entries format=bit_rate,size -of default=nw=1 final/ep01.mp4`。

- **平台都会再压一遍**（「二压」）。上传的文件只是它的输入：给得比它的目标码率高，它压出来的才不会更差；所以默认的 `--crf 16` 保留，不要为了「贴合」平台码率自己先压低。
- **文件太大、平台有体积上限时**才另出一份上传用的拷贝（原片留着）——只重编画面，声音照抄：
  `ffmpeg -i final/ep01.mp4 -c:v libx264 -preset slow -crf 18 -maxrate 12M -bufsize 24M -g 12 -bf 2 -pix_fmt yuv420p -color_primaries bt709 -color_trc bt709 -colorspace bt709 -c:a copy -movflags +faststart final/ep01_upload.mp4`
  （`-g` = 帧率的一半；`-maxrate` 按平台给的数字改。）这一份不在总览里，剪辑改了之后要自己重出。
- 60 s、1080p、`--crf 16` 的 H3 成片大约多大：这个容器里没有真实成片可量（真实测试环境没了），不给数字；按上面的 `ffprobe` 看自己的。

## 2. 各平台要什么（只写读到官方原文的）

| 平台 | 读到的官方要求 | 没找到官方说法的 |
|---|---|---|
| YouTube（横屏长视频） | §1 的表；16:9 是电脑上的标准比例 | — |
| YouTube Shorts | 「square or vertical aspect ratio up to three minutes」算 Shorts（<https://support.google.com/youtube/answer/15424877>，只读到搜索摘要，没打开全文）；不想进 Shorts 就用 16:9 | 码率、分辨率的 Shorts 专门要求 |
| 抖音 | 只找到**开放平台上传接口**的文档（给第三方应用用的，不是 App / 创作者中心的上传页）：推荐 mp4 / webm，总大小 ≤ 4 GB，时长超过 15 分钟报错 2114006，「推荐上传 16:9，分辨率为 720p（1280x720）及以上的竖版视频」（原文如此；<https://developer.open-douyin.com/docs/resource/zh-CN/dop/develop/openapi/video-management/douyin/create-video/upload-video>） | App / 创作者中心上传页的分辨率、码率、帧率上限 |
| B 站 | — | 全部：两次检索没有找到官方页面，用户整理的表互相差几倍（码率、体积上限都不一致），不引用 |
| TikTok、视频号、小红书、快手 | 没查 | 全部 |

没找到官方数字的平台：照 §1 的文件原样上传（1080p、24 fps、H.264、AAC 是各家都收的最常见形态），以它的上传页当时的提示为准。**竖屏平台发竖屏版**：`qc-and-assembly.md` §3「竖屏（9:16）交付」——另起一份 `ep01_9x16` 剪辑单，字幕、片头字的位置都按竖屏避开平台自己盖在画面上的东西。

## 3. 片头字、时间字幕、卡片：`add_titles.py`

写进剪辑单（`"titles"` 和带 `"card"` 的条目），由 `mix_episode.py` 画进成片；不改任何片段。

```
scripts/add_titles.py edit/ep01.edl.json --title "霜刃" --sub "第 1 集"        # 开头 0.6–3.0 s，画面上方
scripts/add_titles.py edit/ep01.edl.json --caption s04 "三年后"                # s04 开头 2 s，画面中间；可重复给多段
scripts/add_titles.py edit/ep01.edl.json --end-card "未完待续"                 # 片尾加一张 2 s 的卡（多出一个条目 card_end）
scripts/add_titles.py edit/ep01.edl.json --card-after s03 "三年后" --seconds 1.5   # 两段之间插一张卡
scripts/add_titles.py edit/ep01.edl.json --list                                # 现在有哪些；--remove 序号 删掉
scripts/add_titles.py edit/ep01.edl.json --preview logs/titles                 # 不混音，先出几张带字的图看位置
→ scripts/retime_subtitles.py …   （加了 / 删了卡片、或改了卡片的长度才需要：成片长度变了。只是把卡片换个底、改个字不用）
→ scripts/mix_episode.py edit/ep01.edl.json --out final/ep01.mp4 --ass subs/ep01.ass
```

- **三种东西的区别**：`--title` / `--caption` 是叠在已有画面上的字，不改成片长度；`--end-card` / `--card-after` 是**多出来的一段画面**（黑底，或 `--background freeze` 定格前一段最后一帧并压暗），成片变长，它后面的字幕时间跟着后移，所以要再跑 `retime_subtitles.py`。「三年后」叠在画面上用 `--caption`，要单独黑场停一下用 `--card-after`。
- **同一个选项再跑一次是替换**（一个片名、每段一条 caption、一张片尾卡、每个段后一张卡），不会越加越多。`--time 起,止`、`--pos top|center|bottom`、`--seconds`、`--dim`、`--font` 调细节。
- **卡片是剪辑单里的一个条目**，不是分镜里的段：总览的「N of N segment(s)」不把它算进去；`make_edl.py` 重建剪辑单时它和 `titles` 都留在原处。定格卡记着它定的是哪一帧——前一段的片段或出点变了，`make_edl.py`、`mix_episode.py`、总览都会说「这张卡定的是旧画面」，照提示重做一次即可。
- **改了字要重新混**：字是混音时画进去的。总览会说成片「was mixed with other titles than the edit list holds now」。要一份不带字的成片（给平台自己加标题用）：`mix_episode.py … --no-titles --out final/ep01_clean.mp4`。
- **竖屏版**：竖屏剪辑单（`ep01_9x16`，从横屏那份复制来的）带着同样的 `titles` 和卡片，字的位置自动按竖屏排（上方让开平台顶栏，右侧让开按钮列）；卡片和别的片段一样被裁成竖屏，不用重做。给某一段设了 `focus_x` 的话，它后面那张定格卡也要设成一样的（不一样时会提示），否则进卡片那一下画面会横跳。
- **导出剪辑工程**：剪映草稿里多一条 `titles` 文字轨，可以在剪映里继续改；OTIO / XML / EDL 里没有文字，只在 V1 上打黄色标记说明每条字的位置和内容。
- **字体**：默认和字幕同一个（Windows 是微软雅黑）。**营利的片子注意字体许可**：系统自带字体能不能用于商业发布的视频，要看字体自己的许可，本 skill 没有逐个核对。拿不准就换成开放许可的思源黑体 / Noto Sans CJK（SIL OFL 1.1，GitHub `notofonts/noto-cjk` 或 `adobe-fonts/source-han-sans` 下载安装），然后 `--font "Noto Sans CJK SC"`，字幕同样用 `retime_subtitles.py --font`。

## 4. 封面：`make_cover.py`

```
scripts/make_cover.py --from takes/ep01/s03/s03_refine_1001/refined.mp4 --at 2.5 --title "霜刃" --sub "第 1 集" --out covers/ep01
scripts/make_cover.py --image bible/key_art.png --title "霜刃" --out covers/series --shapes 16x9,9x16,3x4
```

- 默认出 `covers/ep01_16x9.jpg`（1920×1080）和 `covers/ep01_9x16.jpg`（1080×1920）；`--shapes` 还可以要 `3x4`、`4x3`、`1x1`。居中裁切，`--focus-x / --focus-y` 换保留的部分；`--pos`、`--dim`（压暗画面让字更清楚）、`--font`、`--png`。
- **从片段取帧，不要从成片取**：成片的画面里已经烧了字幕和片头字（从 `final/` 取帧时脚本会提醒）。先用 `contact_sheet.py` 或播放器挑好时间点。
- **横屏片段裁竖版封面只剩宽度中间的 32 %，还要放大 2.5 倍**——脚本会报这个数。想要清楚的竖版封面，按 `image-stage.md` 的流程用出图模型直接出一张竖构图的图（同一套角色 / 场景参考），再 `--image`。
- 尺寸要求读到的只有 YouTube（<https://support.google.com/youtube/answer/72431>）：视频封面 16:9、Shorts 封面 9:16，JPG / PNG，建议 3840×2160 / 2160×3840，宽（Shorts 为高）不低于 640 px，50 MB 以内，自定义封面需要验证过的账号；页面还写了竖屏视频配 16:9 自定义封面时首页等处会被换成自动生成的 4:5 封面。抖音 / B 站封面尺寸没找到官方原文：传 9:16 和 16:9 两张，让上传页自己裁。

## 5. 预告片 / 前情提要：自己剪的第二份剪辑单

预告是**另一份剪辑单**，从正片的剪辑单起头，手工改：

```
scripts/make_edl.py episodes/ep01.json --free-cut-from edit/ep01.edl.json --out edit/ep01_trailer.edl.json
（编辑 edit/ep01_trailer.edl.json 的 "segments"：删掉不要的条目、调顺序、改 in_frame / out_frame）
scripts/add_titles.py edit/ep01_trailer.edl.json --title "霜刃" --end-card "12 月 30 日上线"   # 先加卡片：它改成片的长度
scripts/retime_subtitles.py edit/ep01_trailer.edl.json --out subs/ep01_trailer        # 有台词才需要；在卡片之后跑
scripts/mix_episode.py edit/ep01_trailer.edl.json --out final/ep01_trailer.mp4 --ass subs/ep01_trailer.ass
scripts/project_status.py episodes/ep01.json --edl edit/ep01_trailer.edl.json          # 这份剪辑单的状态
```

- **怎么剪**（都在文件里手改）：成片按 `"segments"` 里的顺序播；`in_frame` / `out_frame` 是片段的帧号（`out` 不含）；同一段用两次——复制条目，给副本另一个 `"id"`（如 `s02_b`）并加 `"segment": "s02"`。15 s 的预告 = 6–10 个 1–3 s 的镜头：挑每段里动作 / 表情最强的那一两秒，不讲完整的句子。
- **它带 `"free_cut": true`，`make_edl.py` 从此不重建它**（重建会按分镜的顺序把你的剪法冲掉——脚本直接拒绝并说明）。代价：正片里某段换了片段，预告里对应条目的 `"video"` 要自己改，或者删掉文件重新 `--free-cut-from`。
- **不要用「复制文件」的办法起头**：复制出来的剪辑单没有标记，`make_edl.py` 发现它的顺序和分镜不一样或同一段出现两次时会拒绝重建并提示加标记；`--free-cut-from` 一步做对（自己的名字、去掉旧的字幕时间、不带正片的片头字和卡片）。
- **台词**：`retime_subtitles.py` 只给「在这个条目截取的那段里说出来的」台词配字幕；截掉了的台词不出字幕（会打印是哪句）。预告里不想要任何字幕就不传 `--ass`。
- **配乐**：预告的 `"music"` 是从正片抄来的，可以换成另一首（`audio-and-post.md` §2 的 ACE-Step 流程；时长按预告的长度）。节奏快的预告把镜头的切点对在鼓点上：这一步没有脚本，在剪映里做更顺手——`export_capcut_draft.py edit/ep01_trailer.edl.json …` 导出后手调。
- 「前情提要」（第 2 集开头放的上集回顾）同理：`--free-cut-from edit/ep01.edl.json --out edit/ep02_recap.edl.json`，混成一个文件；它是独立的片子，不会自动并进第 2 集的成片——在剪映里接在前面，或把它当素材片段处理。

## 6. 英文字幕、中英双语

英文文字写在**分镜**的台词上：`shots[].dialogue[].en`（只当字幕用，不进提示词，不影响已生成的片段；成片之后再补也可以）。然后：

```
scripts/retime_subtitles.py edit/ep01.edl.json --out subs/ep01                # 照常；会写出 subs/ep01.en.srt / .en.ass（只有英文）
scripts/retime_subtitles.py edit/ep01.edl.json --out subs/ep01 --bilingual    # 中文 + 英文两行烧在一起的 .ass / .srt
scripts/mix_episode.py edit/ep01.edl.json --out final/ep01_en.mp4 --ass subs/ep01.en.ass    # 英文字幕版成片
```

- 每次跑 `retime_subtitles.py` 都会把分镜里新写 / 改过的 `en` 同步进剪辑单（打印「English text of N line(s) taken from the storyboard」）。没有 `en` 的台词会列出来；`--bilingual` 而一句英文都没有时会警告，不会悄悄只出中文。在剪辑单里手改过中文字幕文字的那一句，英文不会自动对上——把 `"en"` 直接写在剪辑单那一行上。
- **三种成片各用各的 `.ass`**：中文版 `subs/ep01.ass`、英文版 `subs/ep01.en.ass`；双语版会**改写** `subs/ep01.ass`（中文版成片随之被标为过期）——要同时保留中文版和双语版，双语的用另一个前缀：`--out subs/ep01_bi --bilingual`。
- **两套字幕文件各跑各的**：`retime_subtitles.py` 一次只写一个 `--out` 前缀的文件。剪辑改了之后（换了片段、动了切点、加了卡片）每个前缀都要重跑一次，双语的那次带上 `--bilingual`。忘了的那一套不会悄悄混进成片：每个 `.ass` 的开头记着它是给哪一次剪辑定的时（`; h3-cut:` 一行），`mix_episode.py --ass` 发现不是当前这次会警告，总览在那部成片后面写 `!! the subtitles in … were timed for another cut` 并给出该跑的命令。把双语的 `.ass` 不带 `--bilingual` 重写一遍，脚本也会警告「held both languages」；`add_titles.py` 和总览打印的重跑命令会带着上一次用过的 `--bilingual`。
- **另一份剪辑单的成片不会被覆盖**：`mix_episode.py … --out final/ep01.mp4` 而那个文件是别的剪辑单混出来的（比如拿预告的剪辑单往正片的文件名上混），脚本停下并说明；确实要覆盖加 `--replace-film`。总览 `--edl` 给第二份剪辑单提议的文件名一律跟着剪辑单自己的文件名（`edit/ep02_recap.edl.json` → `final/ep02_recap.mp4`、`subs/ep02_recap`）。
- **同一份剪辑单混出的第二部成片**（`final/ep01_en.mp4`）总览会跟踪：`also mixed final/ep01_en.mp4 (subtitles subs/ep01.en.ass) - belongs to this cut`，剪辑改了之后它和正片一样被标为过期。
- **不烧字幕、上传字幕文件**（观众可开关，平台可翻译）：YouTube 收 SubRip（`.srt`），要求「plain UTF-8」「No style info (markup) is recognized」（<https://support.google.com/youtube/answer/2734698>）——`subs/ep01.srt` 和 `subs/ep01.en.srt` 就是这种文件。步骤（<https://support.google.com/youtube/answer/2734796>）：YouTube Studio → 左侧 Subtitles → 选视频 → ADD LANGUAGE → Subtitles 下点 ADD → Upload file → With timing → 选文件 → Save；每种语言加一次。这时成片用不带字幕的：`mix_episode.py …` 不传 `--ass`（另存一个文件名）。抖音 / B 站能不能上传字幕文件没查，按烧进画面处理。
- 英文译文的长度：一行约 42 个字母，超过两行会警告——译短一点，短剧的字幕停留只有一两秒。翻译本身由写分镜的 LLM 做（意译、口语化，不逐字译）。

## 7. AI 生成内容的标注

**中国大陆的平台**（抖音、B 站、视频号、小红书、快手……）——《人工智能生成合成内容标识办法》（国信办通字〔2025〕2 号，<https://www.cac.gov.cn/2025-03/14/c_1743654684782215.htm>）：
- 第十四条：「本办法自2025年9月1日起施行。」
- 第十条管的是发布的人：「用户使用网络信息内容传播服务发布生成合成内容的，应当主动声明并使用服务提供者提供的标识功能进行标识。」同条还写：任何组织和个人不得恶意删除、篡改、伪造、隐匿标识。
- 全文不区分写实和动画 / 虚构：漫剧同样要声明。
- 做法：上传时打开平台自己的「AI 生成」/「内容由 AI 生成」声明开关（各平台叫法和位置不同，没逐个核对）。第四条要求的画面内显著标识、第五条的文件元数据标识约束的是「服务提供者」（生成服务），不是在自己电脑上跑模型的人——所以本 skill 不往文件里写元数据标识；想在片头片尾自己加一行「本片由 AI 生成」可以用 §3 的 `--caption` / `--end-card`，这是自愿的，不能代替平台的声明开关。

**YouTube**（<https://support.google.com/youtube/answer/14328491>）：
- 「We require creators to disclose AI-generated or altered content that seems realistic.」要披露的包括：让真人看起来说了 / 做了没说没做的事、改动真实事件或地点的影像、**生成一个看起来真实但没有发生过的场景**；示例里有「AI generated music」。
- 不需要披露：「non-realistic content」（示例：在奇幻世界里骑独角兽、全动画视频里的 AI 动画）和小改动（调色、放大 / 修复、字幕、脚本、封面、标题）。
- 位置：YouTube Studio 上传 → Attributes → 「AI use」→ Yes / No。
- 「Disclosing AI content alone won't limit a video's audience or impact its eligibility to earn money.」反复不披露：YouTube 可以自己加标签，或处罚，包括移除内容、暂停 YouTube Partner Program 资格。
- 对这套流程的判断（是我们对页面条文的理解，不是 YouTube 的裁定）：**电影质感（写实）的 H3 短剧选 Yes**——它就是「看起来真实但没发生过的场景」。漫剧按页面的例子属于「not realistic」，可以不选；页面自己说清单「并不完整」，拿不准就选 Yes，按它的说法这不影响分发和变现。配乐是 ACE-Step 生成的：页面的示例点了「AI generated music」，选 Yes 更稳。

其他平台（TikTok 等）有各自的 AI 标注规则，没查：上传页有「AI-generated」开关就打开。

## 8. 许可和能不能赚钱：发之前对一遍（不是法律意见）

| 查什么 | 在哪 |
|---|---|
| H3 模型许可：适用地区**排除美国、欧盟、英国、韩国**，条款 V.4 管到模型的**输出**；商用的收入门槛；界面上显示「MiniMax H3」的要求 | `model-and-modes.md` 的「许可」一段（原文是 HF `MiniMaxAI/MiniMax-H3` 的 `LICENSE`） |
| 出图模型（Qwen-Image 2.1 非商用；商用换 Z-Image-Turbo）、门禁用的人脸权重 | `image-stage.md` §1、§6 的禁忌 17、22 |
| 配音 / 改嘴 / 配乐工具各自的许可 | `audio-and-post.md` §5 的表 |
| 挂在底模上的 LoRA | `lora-and-style.md` §3「营利的片子用哪一枚之前」 |
| 字幕和片头字的字体 | 本页 §3 末条 |
| 音色样本、参考图里的真人 | 用了真实的人的脸或声音：要有本人同意；平台的 AI 标注规则对「让真人说了没说过的话」最严（§7） |

**YouTube、TikTok 这类全球平台和 H3 许可的地区条款**：片子发在全球平台上，被排除的四个地区的观众也看得到——这算不算在适用地区以外「展示输出」，是许可条文的解释问题，本 skill 不下结论。可选的做法：让用户自己读原文 V.4 再决定；只发适用地区内的平台；或取得商用许可（`model-and-modes.md` 写了官方转售方）。用户在澳大利亚、发国内平台，在适用范围内。

「能不能接广告、开付费」取决于：上表每一项许可都允许商用 + 平台自己的创作者变现条件（粉丝数、原创度、AI 内容政策——各平台不同、常改，没查）。本 skill 能回答的只有前一半。

## 9. 发布前检查单

1. `project_status.py episodes/ep01.json`：`mix` 一行是「belongs to this cut」，没有 `!!`；竖屏版、预告各自 `--edl` 看一遍；`also mixed` 的各语言版本同样没有 `!!`。
2. 最后一次 `mix_episode.py` 的结尾一行是 `OK  final/ep01.mp4  picture_sound_same_length=ok frame_count_matches_plan=ok loudness_within_1LU=ok true_peak_at_most_-1dBTP=ok`，后面没有「(N warning(s) above …)」——有的话每条 WARN 都看过、知道为什么可以留。
3. 从头到尾**看一遍、听一遍**成片（脚本查不出表演和剧情问题）：片头字的字、集数对不对；卡片和字幕有没有挡脸；竖屏版的字有没有被平台界面盖住（传一条仅自己可见的试一下最准）。
4. 字幕文字和念出来的一致（`retime_subtitles.py` / `mix_episode.py` 的 WARN 都处理过）。
5. 封面两种比例都有，文字在缩略图大小下看得清。
6. AI 标注：国内平台打开声明开关；YouTube 写实的选 Yes（§7）。
7. 许可表（§8）逐项过一遍，尤其是出图模型和字体；发全球平台前把 H3 许可的地区条款给用户看。
8. 标题、简介、标签：平台各自的规则，没查；简介里写一句「AI 生成」不能代替声明开关。
9. 留底：`edit/*.edl.json`、`subs/`、`final/*.mix.report.json`、`takes/` 里被采纳的片段先别删（`disk_report.py` 会标出成片依赖哪些文件）——平台要求改一个字幕或重新导出时不必重做。
