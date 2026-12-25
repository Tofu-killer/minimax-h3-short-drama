# 发布之前：片头字与卡片、封面、预告、多语言字幕、平台参数、AI 标注

> 发完之后做下一集：`storyboard-and-assets.md` §7（`scripts/new_episode.py`）。

> 依据：平台和法规的事实是 2026-12-25 从各自的官方页面读的（每条后面有出处），**会变，发之前自己再看一眼**；没找到官方说法的地方写明了「没找到」，不给数字。本页的脚本（`add_titles.py`、`make_cover.py`、`make_edl.py --free-cut-from`、`retime_subtitles.py` 的英文字幕文件）在合成素材上跑通并进了 `selfcheck.py`，没有在真实成片和真实平台上传过；剪映草稿里的文字轨是按库的说明写的，没在剪映里打开过。
> 许可不是本页的主题：模型许可的条款摘录在 `model-and-modes.md`，配音 / 改嘴工具的在 `audio-and-post.md` §5、配乐工具的在同一页 §2，出图模型的在 `image-stage.md` §1；发之前对一遍的清单和两处条文没说清的地方在本页 §8。

## 1. 成片文件本身：`mix_episode.py` 写出来的是什么

`final/ep01.mp4` 是按上传用的规格写的，一般不用再转一遍。下面左列是脚本的固定做法（在这台机器上混出来的文件里逐项读过），右列是 YouTube「推荐的上传编码设置」页的要求（<https://support.google.com/youtube/answer/1722171>）。**有一处和右列的字面不一致：edit list**（表下第一条）。

| | `mix_episode.py` | YouTube 推荐 |
|---|---|---|
| 容器 | MP4，moov 在文件开头（`+faststart`）；**每条轨有一个 edit list**（见表下） | MP4，moov atom 在前，不要 edit list |
| 视频编码 | H.264 High，逐行，CABAC，4:2:0，2 个连续 B 帧，闭合 GOP = 帧率的一半（24 fps 时 12 帧） | 同左（逐项一致） |
| 码率控制 | 质量恒定 `--crf 16`（默认），不设上限 | 可变码率，「No bitrate limit is required」；给了参考码率（下表） |
| 帧率 | 剪辑单的 `fps`（默认 24，和 H3 生成的一致） | 按拍摄 / 生成时的帧率上传，不要转 |
| 色彩 | BT.709，有限范围，三个标签都写 | SDR 用 BT.709 |
| 音频 | AAC-LC，48 kHz，立体声，按 320 kbps 编码（声音简单时实际码率更低）；响度 −14 LUFS、真峰值 ≤ −1 dBTP（剪辑单的 `loudness`，混音结尾会核对） | AAC-LC 或 Opus，48 kHz，立体声建议 384 kbps |

YouTube 的 SDR 参考码率（同一页）：1080p 8 Mbps（24 / 25 / 30 fps）/ 12 Mbps（48 / 50 / 60 fps）；1440p 16 / 24；2160p 35–45 / 53–68；720p 5 / 7.5。`--crf 16` 的码率随画面变：暗、静的片子低，颗粒重、运动多的高。看实际数字：`ffprobe -v error -show_entries format=bit_rate,size -of default=nw=1 final/ep01.mp4`。

- **edit list：文件里有，YouTube 那一页写「不要」。** ffmpeg 写 MP4 时默认给每条轨写一个 edit list：视频轨的抵掉 B 帧带来的起始偏移（2 帧），音频轨的剪掉 AAC 开头的一帧填充（1024 个采样）。横屏片、竖屏片、下面那份上传用的拷贝都一样（在这台机器上读过文件里的 `edts/elst`）。**平台实际在不在乎，没有上传验证过，本 skill 不下结论。** 想交一份字面上符合的：
  `ffmpeg -i final/ep01.mp4 -c copy -movflags +faststart+negative_cts_offsets -use_editlist 0 final/ep01_noedit.mp4`
  不重编码。在这台机器上量过（ffmpeg 6.1）：两条轨都没有 edit list 了，画面仍从 0 开始，声音比原片晚 21 ms（开头那一帧填充不再被剪掉；远小于看得出口型不对的量）。它靠的是 `ctts` 第 1 版的负偏移——比 edit list 新的写法，平台收不收同样没验证过。**不要只加 `-use_editlist 0` 而不加 `negative_cts_offsets`**：那样画面整体晚 83 ms（量过）。这一份和原片一样不在总览里，剪辑改了之后要自己重出。
- **平台都会再压一遍**（「二压」）。上传的文件只是它的输入：给得比它的目标码率高，它压出来的才不会更差；所以默认的 `--crf 16` 保留，不要为了「贴合」平台码率自己先压低。
- **文件太大、平台有体积上限时**才另出一份上传用的拷贝（原片留着）——只重编画面，声音照抄：
  `ffmpeg -i final/ep01.mp4 -c:v libx264 -preset slow -crf 18 -maxrate 12M -bufsize 24M -g 12 -bf 2 -refs 4 -pix_fmt yuv420p -color_primaries bt709 -color_trc bt709 -colorspace bt709 -c:a copy -movflags +faststart final/ep01_upload.mp4`
  （`-g` = 帧率的一半；`-maxrate` 按平台给的数字改；`-refs 4` 让 1080p 的这一份和原片一样是 High@L4.0——`-preset slow` 自己用 5 个参考帧，1080p 下文件会标成 L5.0，量过。）这一份不在总览里，剪辑改了之后要自己重出。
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
- **`--time` 和 `--pos` 管的是「这一条命令里加的字」**：`--pos` 对这一条命令里加的每一条字都生效（片名、caption、卡片上的字——每条的打印里都有 `placed at the …`），只想挪一条就单独跑一条命令；`--time` 一次只能是一种字的时间——片名的是成片的秒数，caption 的是它那一段的秒数——所以 `--title` 和 `--caption` 写在同一条命令里再给 `--time`，脚本拒绝并让你分两条跑（以前它只改片名，caption 不声不响地留在 0–2 s）。
- **样式是固定的**：白字、一圈细的深色描边（卡片上的字不描边）、淡入淡出各最多 0.4 s；颜色、描边、动画没有选项。想要别的样式：导出剪映草稿，在 `titles` 轨上改（那条轨上的字可以继续编辑）；成片要以草稿为准时，从剪映导出，不要再用 `mix_episode.py` 的那一份。
- **卡片是剪辑单里的一个条目**，不是分镜里的段：总览的「N of N segment(s)」不把它算进去；`make_edl.py` 重建剪辑单时它和 `titles` 都留在原处。定格卡记着它定的是哪一帧——前一段的片段或出点变了，`make_edl.py`、`mix_episode.py`、总览都会说「这张卡定的是旧画面」，照提示重做一次即可。
- **改了字要重新混**：字是混音时画进去的。总览会说成片「was mixed with other titles than the edit list holds now」。要一份不带字的成片（给平台自己加标题用）：`mix_episode.py … --no-titles --out final/ep01_clean.mp4`——**片头字和卡片上的字不画，卡片这个条目还在**：片尾会留下一段没有字的黑场（或定格）。不想要它就另起一份不带卡片的剪辑单，或先 `add_titles.py … --remove N` 再混。
- **竖屏版**：竖屏剪辑单（`ep01_9x16`，从横屏那份复制来的）带着同样的 `titles` 和卡片，字的位置自动按竖屏排（上方让开平台顶栏，右侧让开按钮列）；卡片和别的片段一样被裁成竖屏，不用重做。给某一段设了 `focus_x` 的话，它后面那张定格卡也要设成一样的（不一样时会提示），否则进卡片那一下画面会横跳。
- **导出剪辑工程**：剪映草稿里多一条 `titles` 文字轨，可以在剪映里继续改；同一时刻有两条字（片名 0.6–3 s 和第一段的 caption 0–2 s）时各占一条轨（`titles`、`titles_2`…），每条都是它在成片里的完整时长，不会为了挤进一条轨被截短。竖屏草稿里的字和成片一样略偏左（让开右侧的按钮列）。OTIO / XML / EDL 里没有文字，只在 V1 上打黄色标记说明每条字的位置和内容。**改了字之后草稿要重新导出**：草稿是导出那一刻的拷贝，总览会在 `export` 一行写 `a title (its words, time, place or font) changed since it was exported`。
- **caption 跟着它那一段走**：它的时间是从那一段开头算的，到那一段结束为止——段比 caption 短（1 s 的镜头配默认 2 s 的 caption）时字随镜头一起结束，脚本会说 `a caption ends with its entry`；后面要是一张卡，卡上只有卡自己的字。
- **字体**：默认和字幕同一个（Windows 是微软雅黑）。**营利的片子注意字体许可**：系统自带字体能不能用于商业发布的视频，要看字体自己的许可，本 skill 没有逐个核对。拿不准就换成开放许可的思源黑体 / Noto Sans CJK（SIL OFL 1.1，GitHub `notofonts/noto-cjk` 或 `adobe-fonts/source-han-sans` 下载安装），然后 `--font "Noto Sans CJK SC"`，字幕同样用 `retime_subtitles.py --font`。**先装字体再点名**：点了一个没装的字体，渲染器不报错、悄悄换成别的——`add_titles.py`、`make_cover.py`、`retime_subtitles.py` 和 `mix_episode.py` 都会为此给一条 `WARN`（`... font "…" is not installed`），看到就先去装。

## 4. 封面：`make_cover.py`

```
scripts/make_cover.py --from takes/ep01/s03/s03_refine_1001/h3_ref2va_refine_00001_.mp4 --at 2.5 --title "霜刃" --sub "第 1 集" --out covers/ep01
scripts/make_cover.py --image bible/key_art.png --title "霜刃" --out covers/series --shapes 16x9,9x16,3x4
```

- `--from` 给的是成片里那一段用的片段：**文件名照剪辑单里该段条目的 `"video"` 抄**（第二遍存成 `h3_ref2va_refine_00001_.mp4` 这样的名字，草稿是 `h3_ref2va_00001_.mp4`；上面那条只是样子）。
- 默认出 `covers/ep01_16x9.jpg`（1920×1080）和 `covers/ep01_9x16.jpg`（1080×1920）；`--shapes` 还可以要 `3x4`、`4x3`、`1x1`。居中裁切，`--focus-x / --focus-y` 换保留的部分；`--pos`、`--dim`（压暗画面让字更清楚）、`--font`、`--png`。同名的封面已经在了就覆盖，脚本会说（`it was there: written over`）。
- **从片段取帧，不要从成片取**：成片的画面里已经烧了字幕和片头字（从 `final/` 取帧时脚本会提醒）。先用 `contact_sheet.py` 或播放器挑好时间点。
- **放大了多少，脚本每张都报**。横屏片段出 16:9 封面：第二遍的 1920×1088 片段不放大，1344×768 的草稿放大 1.43 倍。**横屏片段裁竖版封面只剩宽度中间的 32 %**（两个人分站两边时，中间正好是空的——用 `--focus-x` 挪到一个人身上），还要放大：第二遍的片段 1.76 倍，草稿 2.5 倍。
- **想要清楚的竖版封面：专门出一张竖构图的剧照，再 `--image`。** 在 ComfyUI 0.37.2 上能走的路线是出首帧的那条（Qwen-Image-Edit 2511，Apache-2.0），画布竖过来：
  `scripts/comfy_submit.py assets/workflows/qwen_edit2511_2ref.api.json --set 41.image=@bible/chars/<id>_face.png --set 42.image=@bible/scenes/<场景>_master.png --set 170:151.prompt=@bible/prompts/cover_9x16.txt --set "170:149.prompt=text, watermark, caption, collage, split panels, extra person, extra fingers, waxy skin" --set 170:300.width=1024 --set 170:300.height=1536 --batch 4 --seed 1 --out covers/candidates --tag cover --dry-run`
  （看过预览再带 `--confirm`。）提示词模板在 `assets/image-prompts.md` §6 末尾「封面 / 海报用的竖构图剧照」——上三分之一留给标题。1024×1536 是 2:3：`make_cover.py --image <选中的那张> --shapes 9x16,3x4` 裁成 9:16 时保留宽度的 84 %、放大 1.25 倍。**这条路线没有在真实 ComfyUI 上为封面跑过**（真实测试环境没了）：工作流和这组 `--set` 就是出正面全身图那一行用的；出来的人像不像，照首帧的门禁看（`image-stage.md` §4）。`image-stage.md` §1 表里写着「海报」的 MiniMax-H3-Image 要 ComfyUI ≥ 0.45，而且不出指定人物——0.37.2 上不是这条。
- **封面多大**：脚本默认的短边是 1080。读到的尺寸要求只有 YouTube（<https://support.google.com/youtube/answer/72431>）：视频封面 16:9、Shorts 封面 9:16，JPG / PNG，建议 3840×2160 / 2160×3840，宽（Shorts 为高）不低于 640 px，50 MB 以内，自定义封面需要验证过的账号；页面还写了竖屏视频配 16:9 自定义封面时首页等处会被换成自动生成的 4:5 封面。1920×1080 高于它的最低要求、低于它的建议值；`--short-side 2160` 写出 3840×2160 / 2160×3840，**只有来源本身那么大时才更清楚**（片段最大 1920×1088，放大到 4K 不会多出细节——所以默认不放大）。抖音 / B 站封面尺寸没找到官方原文：传 9:16 和 16:9 两张，让上传页自己裁。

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
- **台词**：`retime_subtitles.py` 只给「在这个条目截取的那段里说出来的」台词配字幕；截掉了的台词不出字幕（会打印是哪句）。**说到一半被切掉的那句**：字幕还是整句的字，显示到切点为止，标 `ends_at_cut` 并计入「need review」——话没说完字就没了。要么把 `out_frame` 挪到这句说完，要么在这个条目的 `"lines"` 里删掉这一行（手剪的剪辑单里删一行台词是你的决定，脚本只给一条 `note`，不再让你去跑 `make_edl.py`）。预告里不想要任何字幕就不传 `--ass`。
- **总览怎么读**：`project_status.py … --edl edit/ep01_trailer.edl.json` 上半部分说的是这一集的片段（和正片的总览一样），预告没用到的段写 `not in this cut`，不算没做完，也不会再提议 `make_edl.py`；「after the segments」之后才是这份预告自己的字幕、成片、导出。
- **配乐**：预告的 `"music"` 是从正片抄来的，可以换成另一首（`audio-and-post.md` §2 的 ACE-Step 流程；时长按预告的长度）。节奏快的预告把镜头的切点对在鼓点上：这一步没有脚本，在剪映里做更顺手——`export_capcut_draft.py edit/ep01_trailer.edl.json …` 导出后手调。想先在剪辑单里就对个大概，用算术：24 fps 下一拍 = 24 × 60 ÷ BPM 帧——90 BPM 是 16 帧、96 是 15 帧、120 是 12 帧、144 是 10 帧、160 是 9 帧、180 是 8 帧；给配乐选一个「一拍是整数帧」的 BPM（ACE-Step 的 `94.bpm`），每个条目的长度（`out_frame − in_frame`）取一拍的整数倍，卡片的 `--seconds` 也取整拍（120 BPM 时 2 s = 4 拍），切点就落在拍子的格子上。预告用多快的 BPM 没有规则（正片是「全集统一一个 BPM」，预告可以另选）。**这只是算术**：混音把配乐从成片的 0 秒放起，没有挪动配乐的选项；生成的配乐第一拍是不是正好在 0 秒、速度是不是严格等于写的 BPM，没有在真模型上验证过——混出来听一遍，不齐就在剪映里挪。
- 「前情提要」（第 2 集开头放的上集回顾）同理：`--free-cut-from edit/ep01.edl.json --out edit/ep02_recap.edl.json`，混成一个文件；它是独立的片子，不会自动并进第 2 集的成片——在剪映里接在前面，或把它当素材片段处理。

## 6. 英文字幕、中英双语

英文文字写在**分镜**的台词上：`shots[].dialogue[].en`（只当字幕用，不进提示词，不影响已生成的片段；成片之后再补也可以）。然后：

```
scripts/retime_subtitles.py edit/ep01.edl.json --out subs/ep01                # 照常；会写出 subs/ep01.en.srt / .en.ass（只有英文）
scripts/retime_subtitles.py edit/ep01.edl.json --out subs/ep01 --bilingual    # 中文 + 英文两行烧在一起的 .ass / .srt（这时 subs/ep01.srt 里也是两种语言）
scripts/mix_episode.py edit/ep01.edl.json --out final/ep01_en.mp4 --ass subs/ep01.en.ass    # 英文字幕版成片
```

- 每次跑 `retime_subtitles.py` 都会把分镜里新写 / 改过的 `en` 同步进剪辑单（打印「English text of N line(s) taken from the storyboard」）。没有 `en` 的台词会列出来；`--bilingual` 而一句英文都没有时会警告，不会悄悄只出中文。在剪辑单里手改过中文字幕文字的那一句，英文不会自动对上——把 `"en"` 直接写在剪辑单那一行上。
- **三种成片各用各的 `.ass`**：中文版 `subs/ep01.ass`、英文版 `subs/ep01.en.ass`；双语版会**改写** `subs/ep01.ass`（中文版成片随之被标为过期）——要同时保留中文版和双语版，双语的用另一个前缀：`--out subs/ep01_bi --bilingual`。
- **两套字幕文件各跑各的**：`retime_subtitles.py` 一次只写一个 `--out` 前缀的文件。剪辑改了之后（换了片段、动了切点、加了卡片）每个前缀都要重跑一次，双语的那次带上 `--bilingual`。忘了的那一套不会悄悄混进成片：每个 `.ass` 的开头记着它是给哪一次剪辑定的时（`; h3-cut:` 一行），`mix_episode.py --ass` 发现不是当前这次会警告，总览在那部成片后面写 `!! the subtitles in … were timed for another cut` 并给出该跑的命令。把双语的 `.ass` 不带 `--bilingual` 重写一遍，脚本也会警告「held both languages」；`add_titles.py` 和总览打印的重跑命令会带着上一次用过的 `--bilingual`。
- **另一份剪辑单的成片不会被覆盖**：`mix_episode.py … --out final/ep01.mp4` 而那个文件是别的剪辑单混出来的（比如拿预告的剪辑单往正片的文件名上混），脚本停下并说明；确实要覆盖加 `--replace-film`。总览 `--edl` 给第二份剪辑单提议的文件名一律跟着剪辑单自己的文件名（`edit/ep02_recap.edl.json` → `final/ep02_recap.mp4`、`subs/ep02_recap`）。
- **同一份剪辑单混出的第二部成片**（`final/ep01_en.mp4`）总览会跟踪：`also mixed final/ep01_en.mp4 (subtitles subs/ep01.en.ass) - belongs to this cut`，剪辑改了之后它和正片一样被标为过期。
- **不烧字幕、上传字幕文件**（观众可开关，平台可翻译）：YouTube 收 SubRip（`.srt`），要求「plain UTF-8」「No style info (markup) is recognized」（<https://support.google.com/youtube/answer/2734698>）——`subs/ep01.srt` 和 `subs/ep01.en.srt` 就是这种文件（**当中文字幕上传的 `subs/ep01.srt` 要是不带 `--bilingual` 写的那一份**：带了 `--bilingual`，这个文件每条是中英两行；双语的用另一个前缀，见上一条）。步骤（<https://support.google.com/youtube/answer/2734796>）：YouTube Studio → 左侧 Subtitles → 选视频 → ADD LANGUAGE → Subtitles 下点 ADD → Upload file → With timing → 选文件 → Save；每种语言加一次。这时成片用不带字幕的：`mix_episode.py …` 不传 `--ass`（另存一个文件名）。抖音 / B 站能不能上传字幕文件没查，按烧进画面处理。
- **竖屏版的英文 / 双语**：对竖屏那份剪辑单做同样的事，前缀用它自己的——`retime_subtitles.py edit/ep01_9x16.edl.json --out subs/ep01_9x16` 同时写出 `subs/ep01_9x16.en.srt / .en.ass`（竖屏的版式），再 `mix_episode.py edit/ep01_9x16.edl.json --out final/ep01_9x16_en.mp4 --ass subs/ep01_9x16.en.ass`；双语同样另用一个前缀（`--out subs/ep01_9x16_bi --bilingual`）。竖屏一行放得下的英文更少（脚本打印这份版式一行多少个字母，超过两行照样警告）：竖屏版的译文要更短。
- 字号（按 1080p，其他尺寸等比）：只有英文的 `.en.ass` 是 46 px；双语的 `.ass` 里中文 58 px、英文 36 px。双语的一句是**一条**字幕（中文在上、英文在下，整块立在下边距上）：英文折成两行时中文那一行跟着上移一行，英文始终在中文下面——以前两种语言各是一条，竖屏里英文一折行就被渲染器挪到中文上面。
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

**模型许可自己也有一条**：MiniMax H3 社区许可的附件 A 第 12 条，把在公开环境传播机器生成的内容而不清楚、显著地说明列为禁止的用法（它列举的是图片、代码、帖子、文章，没有写视频——`model-and-modes.md` 的「许可」一段）。照上面两条在平台上声明，就不用去争它包不包括视频。

## 8. 许可和能不能赚钱：发之前对一遍（不是法律意见）

| 查什么 | 在哪 |
|---|---|
| H3 模型许可：适用地区**排除美国、欧盟、英国、韩国**，条款 V.4 管到模型的**输出**；商用的收入门槛；界面上显示「MiniMax H3」的要求；每条草稿都挂的**加速 LoRA 是同一份许可** | `model-and-modes.md` 的「许可」一段（原文是 HF `MiniMaxAI/MiniMax-H3` 和 `lightx2v/Minimax-h3-Turbo` 的 `LICENSE`） |
| 出图模型（Qwen-Image 2.1 非商用；商用换 Z-Image-Turbo）、门禁用的人脸权重 | `image-stage.md` §1、§6 的禁忌 17、22；下面「底图是用非商用模型出的」 |
| 配音 / 改嘴工具各自的许可 | `audio-and-post.md` §5 的表 |
| 配乐工具的许可（ACE-Step 1.5 是 MIT；MiniMax Music 3 的条款另算） | `audio-and-post.md` §2 |
| 挂在底模上的其他 LoRA | `lora-and-style.md` §3「营利的片子用哪一枚之前」 |
| 字幕和片头字的字体 | 本页 §3 末条 |
| 音色样本、参考图里的真人 | 用了真实的人的脸或声音：要有本人同意；平台的 AI 标注规则对「让真人说了没说过的话」最严（§7） |

**YouTube、TikTok 这类全球平台和 H3 许可的地区条款**：片子发在全球平台上，被排除的四个地区的观众也看得到——这算不算在适用地区以外「展示输出」，是许可条文的解释问题，本 skill 不下结论。可选的做法：让用户自己读原文 V.4 再决定；只发适用地区内的平台；或取得商用许可（`model-and-modes.md` 写了官方转售方）。用户在澳大利亚、发国内平台，在适用范围内。

**「界面上显示 MiniMax H3」对一部片子意味着什么**：条文（IV.2）说的是商业「产品或服务」的「用户界面」，没有要求视频本身带这个名字；接广告或收费的片子算不算这样的产品，条文没有说，本 skill 不下结论。简介或片尾卡写一句「画面由 MiniMax H3 生成」不费事（`add_titles.py --end-card`），是建议，不是条文的要求。

**底图是用非商用模型出的，片子已经做完，现在想营利**——`plan_stills.py` 不加 `--t2i zimage` 时，定妆照、场景母版、道具图排的是 Qwen-Image 2.1。它的许可（Qwen Research License，2026-12-25 读的 `Qwen/Qwen-Image-2.1` 的 `LICENSE`，摘句）：只授权非商用，而「Non-Commercial」的定义是「for research or evaluation purposes only」——比「不赚钱」窄；s.2(b)：未另取商用许可，不得把 Materials 用于任何商业目的（同一条写了申请商用许可的邮箱）。**条文没有写输出归谁，也没有写这条限制管不管输出**——更没有写「拿它的输出当参考图、再由别的模型生成的视频」。所以这种情况条文本身给不出答案，本 skill 不下结论。能做的：
- 按非营利发这一集，营利的从下一集起改用 `--t2i zimage`（Z-Image-Turbo，Apache-2.0）——但系列共用的角色图还是原来那套，问题没有消失；
- 用 Z-Image-Turbo 重出底图再重做：角色的脸会变，等于整集重做（`storyboard-and-assets.md` §7 说了跨集的脸靠同一套图）；
- 向许可里写的地址申请商用许可，或让用户自己读原文后决定。
哪张图是哪个模型出的：`bible/candidates/` 下每个候选文件夹的 `run.json` 记着工作流文件名（`qwen21_t2i` / `zimage_turbo_t2i`）。**还没开工、有可能营利的系列：第一条命令就带 `--t2i zimage`**（`SKILL.md` 步骤 2 要求先问清楚，就是为这个）。

「能不能接广告、开付费」取决于：上表每一项许可都允许商用 + 平台自己的创作者变现条件（粉丝数、原创度、AI 内容政策——各平台不同、常改，没查）。本 skill 能回答的只有前一半，而且前一半里有上面两处条文没说清的地方。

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
