# 分镜分段与资产（角色卡 / 场景 / 道具）

## 1. 生产单位是「段」不是「镜头」

一次 H3 生成 = 一段 5–13 s（模型支持 4–15 s），内部 1–4 个子镜头，自带对白 + 音效 + 立体声。**这张表是分镜数字的权威口径**——其它文件里出现的不同数字是不同来源的建议，冲突时以这里和校验器为准。正反打在同一上下文里完成，不要再把每个镜头单独生成后拼接。

| 规则 | 数值 |
|------|------|
| 总时长估算 | 剧本字数 ÷ 500 字/分钟 |
| 段数 | 总时长 ÷ 10 s，±20%（段长 5–13 s，对白段偏长、动作段偏短）。交付时长 = 各段帧格时长之和 − 每个 `end_hold` 段 1 s − 每段 2 帧，`validate_episode.py` 会打印；例：要交付 30 s，三段取 11 / 11 / 10 s（≈ 30.0 s），取 10 / 10 / 10 只有约 27 s；**第一次在这台机器上做，用四段 9 / 9 / 8 / 8 s（≈ 30.5 s）**——10 s 以上的段草稿更慢，整段二采在 24 GB 上有没有显存也没有实测（`quality-pipeline.md` §4），等 `first-run-checklist.md` 第 11 项验过 10 s 段再用 11 s 的切法 |
| 段长 | 5–13 的整数秒（帧格：5 s → 124 帧（5.17 s）、6 → 158（6.58）、7 → 175（7.29）、8 → 192（8.00）、9 → 226（9.42）、10 → 243（10.12）、11 → 277（11.54）、12 → 294（12.25）、13 → 328（13.67））：对白段 8–12 s，动作 / 硬切镜头 5–8 s，爆点段最长 13 s。校验器的硬范围是 4–15 s，但 4 s 只有 107 帧、低于开放权重的训练帧数（约 124–362 帧，校验器会警告：生成 5 s 再在剪辑里裁）；14–15 s 在 24 GB 上明显变慢（单段 ≤ 328 帧是 4090 的性能悬崖），只在一个长镜头切不开时用。本地抽卡草稿阶段可先用 5–10 s |
| 子镜头 | 按段长：≤ 6 s 1–2 个，7–10 s 2–3 个，11–13 s 3–4 个（校验器上限 4）。每个 ≥ 1.2 s（机检 ERROR），常规 2.5–6 s；**有台词的镜头 ≥ 3 s**（校验器提醒）。对白段再少一档，数的是**有台词的镜头**：10 s 内 ≤ 2 个、11 s 也按 ≤ 2 个算、12–13 s ≤ 3 个（中间可以夹一个无台词的反应镜，总数仍不超过上面的分档）。`validate_episode.py --rhythm` 按这张表查，表里允许的它不会反对；另外它把「镜头数 + 台词句数」当作拍数，平均每拍不到 1.5 s 才提示过载（表里最密的排法——10 s 三镜三句——是每拍 1.7 s）。打斗每一击单独一镜，但提示词里每镜仍 ≥ 1.2 s（写 1.2–1.6 s），更碎的切点后期剪 |
| 台词预算 | 三个数各管一件事：① 一段的总字数 ≤ (段长 − 2 s) × 4.5（校验器 ERROR，只数说出口的字）；② 一个镜头里的台词 ≤ 这个镜头能用来说话的秒数 × 3 + 1 个字（末镜标了 `end_hold` 的先减去 1.5 s 的收束和定格）——节奏检查和分镜表用的是同一个数，分镜表里每句后面写着「本镜台词 x 字 / 约可容 y 字」，超了会标出来；它是「放不放得下」的估计，不是语速；③ 说话时的语速目标 3.3–4 字/s，快档 ≤ 5 字/s 且连续 ≤ 3 s。放不下就拆段，不要让角色说快 |
| 节奏 | 连续两段静态对话尽量避免，连续三段校验器报错；每 3 段至少一次中/全景调度或动作急转 |
| 人物 | 单镜头有动作 / 台词的人物 ≤ 3（校验器）；推荐一镜只给一个人写动作，其他人写状态（`listens with mouth closed` + 一个反应）。一镜一人开口；**单段说话人 ≤ 2**（≥ 3 人对话拆段）；同性别多说话人高危：声学画像反着写（音高 / 音质 / 语速），删掉 chuckle / 抽气类非对白人声 |
| 台词细预算 | 2 s 镜 ≤ 6 字、3 s ≤ 9、4 s ≤ 12，单镜 > 30 字必拆；标点停顿 ，0.2 s 。0.4 s …0.8 s；同场景连续动作 + 多句对白合成一段，禁一句一镜 |
| 段尾 | 末镜标 `end_hold`：末 1 s 前 0.5 s 运动收束，末 1 s 全体人物保持姿态站位、画面定格，拼接时剪掉这 1 s。**下一段要在同一场景接着演时**，末镜用中 / 中全景装下所有在场人物（禁大远景）、每人身后有一个可辨的背景锚点，这样结束状态看得见、能被 `observe_take.py` 核对；其余情况末镜按戏的需要收（特写、反应都可以） |

## 2. 分镜 JSON（见 `assets/episode.schema.json` 与 `assets/episode.example.json`）

关于示例：`episode.example.json` 引用的图片和音色是 `assets/assets/` 下的占位文件（8×8 的空白图、2 秒的测试音），两段也都没填 `first_frame`——只为让校验、提示词生成和自检不带真素材也能跑通，不要拿这些占位文件去生成。真的做真人对白段时照铁律 17 先出首帧、填进 `first_frame`，不要因为示例没填就直出。

schema 必填：`id`, `duration`, `scene_id`, `character_ids`, `shots[]`（景别 / 运镜 / 动作 / `dialogue[]`）, `soundscape`。校验器另外要求：每段写 `end_state`（本段结束时每个人在房间里的位置、朝向、姿态、持物）；第一段以外写 `continuity`（第一段留空；同场景接着演的段写 `"@observed"`）。`prop_ids`、`music`（默认 `N/A`）可省。逐字段的写法见 `assets/agent-prompts/02-storyboard.md`。

写法规范：
- 资产一律用占位符 `{asset_id}`（如 `{fengyi}`、`{office}`、`{prop_red_loot}`），生成提示词时才替换成 `<Subject N>` / `<Picture N>`。禁止手写编号。
- 动作句 ≥ 8 个英文词（句末的句号可有可无，脚本会补）。
- 状态（`continuity` / `end_state` / 实拍末态）写人在**房间里**的位置——靠着哪件东西、在谁的左 / 右、面朝谁、手里拿着什么；不写「画面左 / 右 / 中」「前景 / 背景」，下一段是另一个机位，这类说法会被当成构图指令（校验器会提醒）。状态里可以提到本集任何资产，下一段没有绑定的会用文字称呼，不必为了接戏把不出场的人绑进下一段。
- 不得发明目录外的角色/场景/道具 ID。
- 用 `scripts/validate_episode.py` 校验后再生成。

## 3. 资产定妆图（视觉事实源，整季复用）

| 资产 | 规格 |
|------|------|
| 角色 | 首选**两张单人单视图**：`face.png`（头肩特写，脸占满画面）放第一、`<id>_full.png`（正面全身）放第二，整季复用；白底、无文字无道具，各图年龄 / 脸型 / 发长一致；服装 / 年龄变体登记在角色下面的 `variants` 里（表后「换装与年龄变体」）。把这几张拼成 16:9 设定板（左 1/3 头肩特写 + 右 2/3 正 / 侧 / 背）**给人审**。槽位不够（一段 ≥ 3 个角色）时每人只带一张（头肩特写或半身），不要退回多视图设定板。取舍的依据：`MiniMaxH3ReferenceToVideo` 的 `ref_image_size = match` 把每张参考等比缩到生成画布的像素面积（1344×768 ≈ 1 MP，不裁切、不放大；核心源码）——三视图板里每个人只分到其中一小块，单人图给同一张脸的像素多几倍；代价是每多一张参考，每一步都多带一份参考 token，更慢。两种挂法哪个更稳没有 4090 实测，样片段各跑一次再定；做法见 `image-stage.md` ComfyUI 官方提示词指南写的是多格设定板也能当参考：给整张板单独一个 `<Picture N>`、逐格描述、在镜头里点名用哪一格——本流程没有采用（脚本只按单视图编号，社区反馈多格板容易被整张画进画面），想试就拿同一段和单视图各出一次比。 |
| 服装 | 画进参考图。进视频提示词的文字（`identity_phrase`）只写一眼可辨的不变量：发型发色、主服装与颜色、一个固定饰物；骨相、体型这些只对生图有用，放 `sheet_phrase` |
| 场景 | 备两张、接一张：脚本只把 `reference_images` 里的**第一张**接进参考槽（放第一的用**无人母版**；九宫格带格线和数字，当参考会被画进画面，留着裁单机位图、生首帧和给人对照用）。**无人 16:9 母版**（主机位轴、门窗家具主道具位置、光向）+ **3×3 九宫格多机位**（1 张 = 9 视角 = 1 个参考槽）；场景提示词固定开头「无人纯场景」，不含人名 / 衣物暗示；**会变的东西画成故事动作发生之前的样子**（门关着、灯没开、帘子没拉、屏幕是空的）——参考图里门是开的，片子里门会提前开；要它保持到某一镜再变，在提示词里写出来（`the door stays shut until …`，`camera-and-performance.md`）。这一条是 h3-drama-kit 的资产图写法和它作者的测试（很小的样本），本仓库没有测过 |
| 道具 | 白底单品图；**关键道具**（被拿起、展示、交接、给特写的）必须有图并绑进 `prop_ids`，否则模型一定会编；只带过一句的陈设（碗、抹布、门锁）不必建资产，写进动作描述即可，但不要给它特写 |
| 音色 | 每个主角 2–15 s 干净人声（模型接受的范围；社区实测 ≤ 8 s 的短样本更稳）（无 BGM / 混响 / 削波）；**只给本段有台词的角色传音色**，音频 ≤ 3，音频不能是唯一参考；文件不存在就不引用（LoadAudio 缺文件会让整图被拒） |
| 数量 | 图 ≤ 9 / 视频 ≤ 3 / 音频 ≤ 3 / 总 ≤ 12；实测 ≤ 6 个最稳（校验器超过 6 个提醒，音色也算）。`build_prompts.py` 实际会接的只有这些，顺序固定：首帧锚（填了 `first_frame` 时；它是 `<Picture 1>`）→ 各镜关键帧（镜头上写了 `keyframe` 时，一镜一张，见 `image-stage.md` §5）→ 每个角色最多 3 张 → 场景 1 张 → 每个道具 1 张 → 本段有台词的角色的音色；参考视频目前不接。槽位紧张时的取舍：先保主角的两张，再场景，再配角（每人一张），最后是只带过一眼的道具——在该段写 `"character_refs": {"<配角 id>": 1}` 就只带那个人的第一张图（0 = 这一段不带他的图，改用文字称呼），不用去动资产表。定义了却没在镜头里用到的参考删掉。**带首帧的两人对白段默认就会超过 6 个**（首帧 + 两人各 2–3 张 + 场景 + 两条音色 = 7–9 个），照这个顺序减到 ≤ 6：① 首帧里已经有场景，写 `"use_scene_reference": false`；② 每个人只留脸：`"character_refs": {"<id>": 1}`；③ 还多就去掉这一段不开口的那个人的图（`0`）。已采纳的段之后再加音色超过 6 个不用管，校验器也不再提醒。**整段都背对镜头或不露脸的人**：这一段不带他的脸图——`"character_refs": {"<id>": 0}`，提示词里用文字称呼（参考图里有什么就容易出现什么，一张正脸会被画出来；这条是按这个规律定的，没有做过对比） |
| 含文字 / UI 的图 | 只能作 Ref2VA 弱参考（构图 / 风格），不能当 I2VA 首帧；首帧必须是可直接用的字面首帧，不是拼贴设定板 |

**换装与年龄变体**（同一个人的另一身行头，不是另一个角色）

人还是那一个——脸、嗓音、`id` 都不变，变的是提示词里对服装的那几个词和那张全身图。所以不要为晚礼服另建一个角色条目（出图清单会把它当成新人物、照文字重出一张脸，身份门禁也会报两个角色长得一样），而是在角色下面登记变体，在穿它的段里点名：

```json
"characters": [{
  "id": "lin_lan",
  "identity_phrase": "a woman in her early thirties with short black hair, a fitted black suit jacket over a white shirt, and a thin silver watch",
  "short_phrase": "the woman in the black suit jacket",
  "reference_images": ["bible/chars/lin_lan_face.png", "bible/chars/lin_lan_full.png"],
  "variants": {
    "gown": {
      "outfit": "a floor-length dark green silk evening gown with bare shoulders",
      "identity_phrase": "a woman in her early thirties with short black hair, a floor-length dark green evening gown with bare shoulders, and a thin silver watch",
      "short_phrase": "the woman in the dark green evening gown",
      "sheet_phrase": "（生图用的长外观：把角色那一句里的服装换成这一身）",
      "reference_images": ["bible/chars/lin_lan_face.png", "bible/chars/lin_lan_gown_full.png"]
    }
  }
}],
"segments": [{"id": "s04", "character_ids": ["lin_lan", "dr_zhou"], "wardrobe": {"lin_lan": "gown"}}]
```

- **进提示词的是哪一身**：写了 `wardrobe` 的段里，这个人的称呼、第一次出场的描述、挂的参考图都换成变体的；没写的段——包括后来换回原来那身的段——用角色条目自己的。状态和动作里照常写 `{lin_lan}`，每一段按自己的行头替换，不用手改。
- **变体的图**：`reference_images` = 冻结的头肩图放第一 + 这身行头的正面全身。`plan_stills.py` 把那张全身图排成「对冻结的正面全身做一次编辑」（`assets/image-prompts.md` §7 的句子，`outfit` 填进去；变老、换发型这类不是换衣服的变体，用 `edit` 写一句自己的），3 个候选，挑一张存成列在那里的文件名。它不会为变体再出一张定妆照，冻结的那张脸也不会被列进 `MAKE AGAIN`。
- **换装段的首帧**：首帧提示词里这个人用两张图——脸照旧，衣服指向变体的全身图：`Keep exactly the same person as Picture 1: same face and hairstyle (变体的 sheet_phrase), wearing the outfit shown in Picture 2: same cut, color and fabric.`（`image-prompts.md` §6）。不给衣服那张图，每一段首帧里的礼服都是照文字重新画的，段与段对不上——`plan_stills.py` 会在这张首帧下面标 `CHECK`。**换装之前就做好的首帧**（先出了图、后来才加的 `wardrobe`）同样会被点名，图在盘上也一样：`plan_stills.py`（终端里一行 `CHECK <段>`，清单里那张图下面一行）、`validate_episode.py`（`~`）、`build_prompts.py`（`FIRST FRAME - <段>`）、`project_status.py`（`first !!`，下一步先处理这张首帧）。依据是出图记录：这张首帧的输入里没有变体的全身图；没有记录的图看首帧提示词里有没有 `wearing the outfit shown in Picture N` 这一句。只看开场画面里有这个人的段（首帧提示词里写着她，或第一个镜头只有她）。两步出的首帧（第一步人物、衣服和场景，第二步把道具放进去）按第一步的输入算：衣服那张图进了第一步，成品就算有。一张首帧里有两个人都换了装，合成一条 `CHECK` 一起点名，一次 `--fits` 一起确认。同一张首帧既有「上一段实拍结尾变了」又有「没给衣服图」两件事，一次只问一件（先问结尾）：`--fits` 确认的是屏幕上问的那一件，另一件随后才问，再确认一次。两条出路：照 `image-prompts.md` §6 重出这张首帧；或者看过、图上确实已经是新行头——`plan_stills.py <ep.json> --fits <那张首帧>`，之后不再提（`--fits` 后面写的要和分镜里 `first_frame` 的写法一样；写错了什么都不会记，同一条命令里的 `--t2i` 之类也不记）。脸 + 衣服 + 场景裁切正好占满 3 个输入位：换了装的人和另一个人同框的首帧分两步出（同节「两个人 + 道具同框」的做法）。
- **校验器拦的**：变体没写 `short_phrase`（只写了 `identity_phrase` 也拦——第一次出场之后提示词每次用的都是 `short_phrase`，不写就继续叫她「穿黑西装的女人」）；`wardrobe` / `variants` 不是对象（比如把 `"wardrobe": "gown"` 写成了字符串——要写 `{"lin_lan": "gown"}`）；`wardrobe` 点了不存在的变体、不是角色的 id、或不在这一段里的人。**提醒的**：变体没有自己的图、或者 `reference_images` 里列的全是角色原来的图（挂的还是旧衣服的全身图，图会压过文字）；变体只有头肩图、没有这身行头的全身图（衣服每一段都照文字重画，段与段对不上）；变体没写 `identity_phrase`（第一次出场的那句描述还是旧行头）；换装的那一段从上一段的尾帧开场（尾帧上还是旧衣服）；换装的那一段写着 `"@observed"`、在同一个地方接着上一段演（画面上衣服在一帧之间变了——换衣服对应的是换了时间或地点，这一段的开场状态手写）；上一段的末态里用文字写死了旧衣服。
- **一段之内不换装**：一段是一次连续的采样。换衣服的过程要演，就拆成两段，中间切。
- **核对过的和没核对过的**：提示词（换装段只出现新行头、挂的是新全身图，别的段一个字不变）、出图清单、校验，用示例分镜核对过。**换装之后脸稳不稳、同一件礼服跨段像不像同一件，没有在真模型上看过**——先做换装后的第一段样片。冻结的头肩图上还带着旧衣领：草稿里领口总带出旧衣服时，给变体加一张自己的头肩图（如 `lin_lan_gown_face.png`，列进变体的 `reference_images` 并放第一；清单会把它排成对冻结头肩图的编辑）。真人项目里 `identity_gate.py` 把变体的图和角色自己的图当同一个人比，变体的脸跑偏了会报 `bible_inconsistent`（这一处是照代码写的，没有带模型跑过）。

用 H3 自己出角色三视图/场景图/剧照的方法见 `quality-pipeline.md`（Contact-Sheet / OrbitSheets / Still 节点）。

## 4. 一致性三层

1. **片段内**：每个参考文件一个职责（脸 / 服装 / 环境 / 道具 / 音色），职责不重叠；`Never transfer facial traits from <Picture 3>`。
2. **片段间**：命名终态（`end_state`）→ 下一段开场。**计划末态用来写分镜，实拍末态用来写下一段**：take 被采纳后跑 `scripts/observe_take.py`（出首帧 / 中段 / 末帧的观测表，把从末帧上读到的每人位置、朝向、姿态、持物、道具位置写回分镜的 `observed_end_state`，与计划不同处记进 `accepted_deviations`）；下一段的 `continuity` 写 `"@observed"` 就会自动从它开场，没观测过则 `build_prompts.py` 拒绝出这一段的提示词（草稿阶段加 `--allow-planned` 先用计划值）。帧上读不到的东西（动作有没有做完、运镜到哪一相位、声音）不写进去。硬切到别的场景的段不需要这一步。观测的是你**采纳的那条草稿片段**（之后的 latent 二采（LBH 放大 + σ 0.45）不改构图，末态不变；换步数、关 Turbo 或换分辨率重跑出来的是一条新片段，要对它重新选片、重新观测），用 `comfy_submit.py` 存下的原文件即可。**默认就到这里：硬切 + 文字交接**，下一段首镜换一档景别或角度。尾帧接力只作例外——同一机位的连续动作必须接上时，才用 `scripts/extract_tail_frame.py`（末尾往回 0.2 s）截末帧作下一段的 `first_frame`，这时下一段首镜以同档景别起手，并且**同时**带长期母版（角色参考 / 场景母版），只用末帧会传播漂移；上一段失败则回溯更早成功段的末帧，再不行降级 T2V，链不断。latent 续接见 `continuity-long-video.md`。场景描述写一遍后原样粘贴；一次性事件写明次数（`the door opens exactly once`）。
3. **集间**：同一组定妆图 + 同一组识别短语/声音短语逐字复用，存进「系列圣经」。

## 5. 镜头设计规避风险

- 要看清脸用中近景/特写；远景用背影、3/4 背面或空镜（`never show a distant frontal face`）。
- 关键脸部镜头与关键道具镜头（拿起 / 展示 / 交接）先做首帧，不要纯靠参考图直出：有脸的按 SKILL.md 第 4 步选模式；没有脸的道具特写用 `ref2va` 挂道具参考图（要「就是这一件」得靠参考图声明，`i2va` 做不到），做了首帧就一起给。
- 一次只改一个变量；一段之内不许变身、换装、换发型（跨段的换装见 §3「换装与年龄变体」）。
- 每镜画面按七层写：精确人数正向锁（`exactly two characters, each appearing once`）→ 身份 / 发型 / 服装与资产表一字不差（六段式由 `build_prompts.py` 自动带入，分镜字段里不写） + 「参考图只继承身份发型服装，排除姿势构图背景光线」→ 空间与唯一道具 → 动作因果链 → 摄影机三件套（起点构图 + 一个主运动 + 终点构图）→ 光色材质 → must_hold / changes_here。
- 拟音禁「啪 / 砰 / 轰 / 炸 / 爆」类词（会触发爆炸视觉）。
- 口型镜头：近景用裁出的半身图而非全身三视图，第一句写景别，一条只给一句台词，3/4 侧脸，不要麦克风挡嘴。
- 物品等级框、UI、字幕后期叠。

## 5b. 写每一段时再过一遍（别的流水线里反复出现的做法，`docs/14-ai-video-workflows/02`）

- **只写这一段发生的事**：动笔前把事件分成「已经发生的 / 只在这一段发生的 / 留给后面的」，提示词只写中间一栏。上一段做完的动作这一段不重演，后面才发生的事这一段不出现（模型会抢戏）。
- **每个镜头至少承担一件事**：改变情绪、推进动作、增加压力三选一；三样都不沾的镜头删掉。写的时候各给一个环境压力、一个身体上的小动作、一个声音或视觉母题。
- **反应镜的写法**：触发 → 一个准确的情绪词 → 两处在当前景别里看得见的身体变化 → 1.5 s 内落定并保持。重大信息的反应分「僵住 → 确认 → 释放」三层，一镜只演一层。
- **标了时码就把时间填满**：各镜时长相加恰好等于段长——超了句尾被截，留白会被慢放拖长。
- **描述目标画面，不下编辑指令**：生成提示词里不用「增加 / 删除 / 替换 / 改成 / 延长 / 续写」这类词（那是编辑模型的语法）；参考图已经给出的外貌和陈设不再用文字重复，文字专心写构图、此刻的位置状态和姿态。
- **改了画面动作就同步改 `soundscape`**：声景也是动作指令，画面里已经没有的东西还留在声景里，模型会把它画回来。
- **开场站位写成数据**：多人场景的第一段在分镜顶层 `stagings` 里登记谁在哪件东西旁、画面哪一侧、站还是坐、面朝哪（字段见 `assets/episode.schema.json`）；`build_prompts.py` 据此在该段开头生成一句固定的走位句（`<Subject 1> sits at the left end of the sofa on the left side of the frame, facing frame right; … Exactly two people are in the scene; the other seats stay empty.`），校验器会拦：没在这一段出场的人被摆了位置、两人挤在同一处、`at` 用了场景描述里没有的东西。`side` 写的是这个人在**开场画面**里的左 / 中 / 右：过肩开场时，背对镜头、压在画面一侧的那个人写他所在的那一侧，正对镜头的人写另一侧或 `centre`。这样同一个站位每次都是同一种说法，不靠每段自由发挥。
- **位置变化必须对应剧本里的移动事件**：谁从哪走到哪要有一句动作交代；相邻两段先判断是「连续」（用 `"@observed"`）、「只继承持续状态」（服装、光线、持物）还是「重新锚定」（换场景，从角色参考与场景母版重来）。
- 首帧模式的对白段常有一段起音延迟：用 `qc_dialogue.py` 报告里的首字时间看自己机器上的分布，再决定给台词留多少预卷、剪辑时裁多少片头（别的团队在云端 H3 上量到 1.3–2.4 s，本地权重未验证）。
- 默认首帧、参考图、音色一起挂（总数按上面「数量」一行减到 ≤ 6）。如果出来的片段开场和首帧对不上，再去掉音色参考重出一次对比：有团队报告 H3 一挂音频或多图参考就不再硬锁首帧（云端 API 经验，本地权重未验证）；确实如此的段就不挂音色，音色一致交给后期。

## 5c. 镜头写法的机检建议（`validate_episode.py --rhythm` 里 `camera -` 开头的行）

都是建议，不改变退出码；不加 `--rhythm` 不出现。读的只是分镜的文字。

| 它说什么 | 什么时候出现 | 怎么改 |
|----------|--------------|--------|
| `the camera line names two moves (push in + pan)` | 一镜的 `camera` 里有两种运镜（推 / 拉 / 变焦 / 摇 / 俯仰 / 横移 / 升降 / 环绕 / 跟拍 / 翻滚）。`pans left, following her` 算一种；`handheld` / `shake slightly` 是修饰，不算 | 第二个运镜另起一镜（`camera-and-performance.md` §2「单镜只一次运镜」） |
| `says static and names a move` | 同一句里既写了 `static` / `locked-off` 又写了运镜（「先定住再推」） | 这是两镜，拆开 |
| `a pan in a 1.6s shot` | 推 / 拉 / 变焦 / 摇 / 俯仰 / 横移 / 升降的镜头不到 2 s；环绕不到 3 s。跟拍和翻滚不查 | 加长这一镜，或者改成固定机位 |
| `a push in that starts on an extreme close-up` | 景别是极特写，运镜是推或变焦推 | 从更宽的景别起推，或者不推 |
| `slow motion in a shot with a spoken line` | 写了 `slow motion` 的镜头里有台词 | 台词放到正常速度的镜头里 |
| `4.0s of slow motion` | 没有台词的慢动作镜头超过 2.6 s；写成 `the moment … plays in slow motion`（只慢一刻）的不算 | 只让关键一刻慢，或者缩短这一镜 |
| `"as if" - a camera films what is there` | `action` / `performance` 里有 `seems to`、`appears to`、`as if`、`as though`、`realizes`、`suddenly understands` | 写成看得见的动作或表情 |
| `segment s03 opens at the shot size segment s02 ends at` | 同一个 `scene_id` 的相邻两段，上一段末镜和下一段首镜景别相同，而且拍的是同一个主体：都是全景 / 中全景（主体是房间），或者景别句里先点名的是同一个人。正反打（`a close-up of {A} over the shoulder of {B}` 接 `a close-up of {B} …`）不算；下一段自带 `first_frame` 的不查——开场由那张图决定 | 下一段换一档景别开场，或者开在另一个人身上（`continuity-long-video.md` §1「硬切 + 换景别」） |

依据和边界：

- 这些规则本来就以文字形式写在 `camera-and-performance.md` 和 `continuity-long-video.md` 里（各有来源），这里只是让机器先查一遍。
- 三个数字——2 s、3 s、2.6 s——取自 `egguy886/h3-drama-kit`（MIT）的 `shot_lint.py`，是那位作者在云端竖屏短剧上的经验值（他的原表是推 2.2、拉 2.4、摇 2.0、移 2.2、环绕 3.0）。**本仓库没有在 H3 上量过**，打印出来的句子里也这样写着。
- 没有出片验证过「不这么写就会坏」。逐条读完觉得某一条不适用于这一镜（比如有意的跳切），可以不改。
- 它查不了的：切镜有没有带来新信息、运镜有没有动机、视线接不接得上——这些留给 `assets/agent-prompts/03-rhythm-audit.md` 的审计提示词和人。
- 上游还有哪些检查没搬过来、为什么：`docs/13-github-survey/17-h3-drama-kit-rest-2026-12-25.md`。

## 5d. 写法的机检建议（同一条命令里 `wording -` 开头的行）

别的流水线发现「写了这个词，画出来是另一回事」的几样。同样都是建议，不改变退出码；不加 `--rhythm` 不出现。读的是每一镜的 `action` 和 `performance`（人影和进出门两条还读 `framing` / `camera`）。

| 它说什么 | 什么时候出现 | 怎么改 |
|----------|--------------|--------|
| `"cheeks flush" - a colour named on skin` | 皮肤部位（脸、脸颊、耳朵、脖子、喉咙、额头）后面跟着发红 / 发白的说法（`flush`、`blush`、`burns`、`turns red / pale`），`flushed cheeks`、`pale face` 这类搭配，`the colour drains from her face`，或者一个人 `goes pale / turns red`（he / she / they、`{占位符}`、角色表里的名字之后才算——`the screen turns white` 不算；彩色的光照在脸上不算） | 写脸或身体做了什么（咬住下唇、垂下眼、攥紧手），最多写 `a faint warm pink`（带这个说法就不提示） |
| `"eyes light up" - eyes that light up or shine` | `eyes` 后面 30 个字符内有 `light up`、`brighten`、`glow`、`gleam`、`shine`、`sparkle`，或 `a spark / light in her eyes`；`eyes on the glowing screen` 这种「发光的是别的东西」不算 | 写脸上看得见的变化：`the corners of his eyes crinkle`、`her eyes widen` |
| `"Two hooded figures" - people who are in no list of this segment` | 这一段只绑了 0–1 个角色，镜头文字里却有 `two / three / four / several / multiple` + 人影类的词（`figures`、`silhouettes`、`strangers`、`intruders`、`guards`、`men`、`women`），或 `a stranger / an intruder / a hooded figure / a masked man` | 要出现在画面里的人就登记成角色、配图；不登记的留在画外（墙上的影子、门外的声音） |
| `3 fast actions in one shot (fall, kick, slip)` | 一镜的 `action` 里有三个以上不同的快动作词（`slip`、`slide`、`trip`、`fall`、`lunge`、`stumble`、`fly`、`scatter`、`catch`、`spin`、`throw`、`kick`、`fling`） | 一镜一个动作，其余各开一镜 |
| `"walks into the room" - the shot does not say which way that is for the camera` | 人走进 / 走出 / 穿过门、电梯、车、房间、走廊，而这一镜的景别、运镜、动作里都没有相对机位的方向 | 写 `away from the camera`、`toward the camera` 或 `seen from behind` |
| `"hands the letter to Anna" - a thing that goes from one hand into another` | 一镜的 `action` 里有人把东西直接交到另一个人手上：`hands / passes / gives` + 物 + `to` + 人（`{占位符}`、角色表里的名字、`him / her / them`），`hands / passes` + 人 + 物，或 `hands it over`；`passes the table to her left`、`lifts her hands to her face`、`gives her a long look` 不算 | 改成「放下、再拿起」：`sets it on the table; she picks it up` |
| `"whispers" - a word of speaking in a shot that has no line` | **这一镜没有台词**，`action` / `performance` 里却有说话类的词：`speaks`、`says`、`talks`、`tells`、`asks`、`replies`、`answers`、`whispers`、`murmurs`、`mutters`、`mouthing`、`mouths the words`、`recites`、`shouts`、`yells`、`calls out`、`sings`、`chats`、`argues`；名词 `mouth`、`loudspeaker`、`calls a taxi`、`the saying on the wall` 不算 | 要他说话就把那句话写成这一镜的台词；不要他说话就只写身体做了什么（`leans to his ear`、`presses her lips together`） |
| `"mouth half open" - an open or moving mouth in a shot that has no line` | **这一镜没有台词**，却写了张着或在动的嘴：`mouth (half / wide) open`、`her mouth opens`、`opens his mouth`、`open-mouthed`、`mouth agape`、`his jaw drops`、`lips part`、`lips moving`；`the corners of his mouth lift`、`her mouth closed`、`presses his lips together` 不算 | 把嘴写成闭着的（`his lips pressed together`），或者给这一镜一句台词 |
| `soundscape: "Heavy breathing" - a sound of the voice in a segment in which nobody has a line` | **整段没有一句台词**，这一段的 `soundscape` 或某一镜的 `sound_cue` 却点了人声类的声音：`breathing`、`a breath`、`panting`、`sigh`、`muttering`、`mumbling`、`laughter`、`giggle`、`chuckle`、`cough`、`gasp`、`sob`、`whisper`、`murmur`、`chatter`、`humming`、`scream`、`shout`、`yell`、`cheer`、`wail`、`groan`、`voices`；风声水声车流和机器不算（`the wind sighs`、`the murmur of traffic`、`a refrigerator hums`、`the radiator coughs`、`a steady hum`）；段里有台词时不查 | 把它从声音栏里拿掉，这个声音放到剪辑里铺（剪辑单里这一段的 `nondialogue` 文件，或者这个场景的环境声底——`qc-and-assembly.md` §3 的字段表、`audio-and-post.md` §2）；或者留着，但这一段的每条片段都要听一遍——`qc_dialogue.py` 的 `unexpected_speech` 会点出无台词段里听得出词的人声；含糊的咕哝识别器不一定给得出词，它就不一定报 |

依据和边界：

- **前五条全部来自 `egguy886/h3-drama-kit`（MIT）给自己的分镜做编译前检查的规则**（`templates/project/plans/defect_rules.py`、`plans/pw.py`），是那位作者在云端竖屏短剧（一部现代都市、一部古装武打）上看片返工攒出来的。**本仓库没有在 H3 上验证过其中任何一条**，每一行提示里都写着 `not measured here`。
- 他那边写了后果的只有两条：皮肤发红「会画成皮炎红斑」；没挂角色图却写了人影，「H3 会凭空造黑衣人」。另外三条在他的规则里只有改法，没有写不改会怎样。
- **「手递手」来自 `forest-laoli-h3` v3.1.0 的机检 H42（MIT）**：作者的说法是手对手直接递接「易手部穿模」，处方是「落地放置式」。他的正则只认十几种道具名；这里不看是什么东西、只看句式。**「没有台词却写了说话」来自 `zmbeacon/minimax-h3-drama-studio`（MIT）**：它的流水线在渲染「纯音效镜头」前把 `mouthing / silently reciting / whispering / muttering / speaking softly / talking to herself` 从画面描述里删掉，理由是「否则 H3 音频分支会脑补怪异杂音」。这里不替你删，只提示。两条同样**没有在这里验证过**。
- **「张嘴」和「声音栏里的人声」来自 `gomy888/local-h3-short-drama`（MIT）的 `scripts/nodlg-voice-scan.mjs` 和它的事故记录 2.16**：那条流水线（本地 Intel 显卡、10 秒一镜、三个交付过的项目）在没有台词的镜上写了 `heavy breathing`，出来的不是喘息而是一整段听不懂的话；脚本头上写着「实测 4 镜里 3 镜」。它在后期把这段人声压掉，结果是「嘴在动、没声音」被观众报了回来，于是定了三条：无台词镜不给发声线索、不写张嘴的动作、不写情绪词。前两条做成了这里的提示，词表比它的宽一些（它没有列 `scream`、`shout`、`cheer`、`whisper`、`murmur` 这几类，`voice` 只认 `a low / quiet / soft voice`；它还单列了开着的电视——`television muttering` 一类，这里靠 `muttering`、`murmuring`、`chatter`、`voices` 这些词带到），排除项也是这里自己写的。第三条（它的事故记录 2.20）没有做成机检——它的情绪词表（`beam`、`grin`、`laugh`、`wide-eyed`、`shock`、`astonished`、`in disbelief` 一类）在它那边会带出大张的嘴，但这些词在反应镜里太常见，和 §5b 的写法也冲突：**无台词的反应镜里用了这类词，就把那条片段的脸放大逐帧看一遍嘴**。同样**没有在这里验证过**：它的提示词格式和这里的六段式不同，模型是同一个。
- 正则只认英文、只认上面列的那些词，漏报多于误报；读到一行觉得不适用（比如妆面本来就该苍白），不用改。
- 上游还有十几条更窄的规则没有做成机检，列在 `pitfalls.md`「写法级的缺陷词」里；读的记录在 `docs/13-github-survey/19-h3-drama-kit-example-project-2026-12-25.md`。

## 5e. 不加任何开关也会说的四条（` ~ ` 开头，不改变退出码）

| 它说什么 | 什么时候出现 | 怎么改 |
|----------|--------------|--------|
| `"speaks" - the line is written by the dialogue field` | **有台词的镜**，`action` / `performance` 里又写了一遍说话（`speaks`、`says`、`talks`、`whispers`、`shouts` 这类） | 台词已经由 `dialogue` 写进提示词；这里只写身体做了什么（`leans forward`、`his jaw tightens`） |
| `a shot with a line lasts 2.6s - give a spoken shot at least 3 s` | 有台词的镜在生成出来的片段里不足 3 秒（按实际帧数算：6 s 的段生成 158 帧 = 6.58 s，最后一镜算到片段结束） | 把这一镜的 `start` 往前挪，或把台词放进更长的镜 |
| `the last line of the segment ends on "，"` | 一段的最后一句台词停在逗号、顿号、分号或冒号上——这句话要到下一段才说完（停在破折号上、被人打断的半句话不算，那是有意的） | 让每一段在整句上结束，或者把切点挪到句子说完的地方。出处是 `forest-laoli-h3` 的 C10 / H39（MIT）：每个生成单元各自出声，「逗号悬空跨镜」的那句话尾巴会被吞；它另给了一条估算——台词字数 ÷ 3.5 + 逗号数 × 0.25 s + 动作前摇 0.8 s + 闭口余量 0.6 s 不超过这一段的时长（本 skill 的时长检查用的是字数 ÷ 4.5 + 2 s）。**没有在这里验证过** |
| `"at frame centre" is a place in one camera's picture` | `end_state` / `continuity` 里用了画面坐标（`at frame left`、`in the foreground` 这类） | 交接状态写房间里的位置（`by the window`、`on the chair by the door`）：下一段的机位不一样，画面左边就不是同一个地方 |

## 5f. 多人同框、无台词的镜、带字的表面：一条本地流水线的事故记录

来源是 `gomy888/local-h3-short-drama`（MIT）：一套本地 H3 的生产 skill，背后是三个交付过的项目（101 集 / 909 镜、17 集、9 集 / 81 镜），事故记录里每条都写着哪一镜、渲了几版、怎么定位的。**它的条件和这里不一样**：Intel 显卡、10 秒一镜的单镜提示词、自己的字段格式（`Cast:` / `Layout:` / `Camera:` 行），不是官方六段式；ComfyUI 是 0.34.0。下面每一条都是它的实测，**没有在这里重做过**——当成「出了这种毛病先查什么」来用，不是当成规则背。读的记录在 `docs/13-github-survey/21-local-h3-production-skill-and-four-more-2026-12-25.md`。

**多人同框**

- **画面里多出一个一模一样的人、或者一颗没有身体的头**：先看渲染用的参考图是不是多视图卡。它的角色卡上同一个人出现 4–5 次，「H3 照着参考图的数量把人放进画面」；`no duplicated face` 这类否定句挡不住，换成从同一张卡里裁出来的单张正面全身就好了。这里本来就要求单人单视图（§3），这是不能破例的又一个理由。
- **两个人长成同一张脸，另一个人不见了**：先查顺序。在它的格式里，第 N 张角色图配给「动作段里第 N 个被写到的人」；它有一组干净的对照——同一集、同一场景、同样的镜头，只有「参考图顺序和文字里出场顺序是否一致」不同，一条对、一条错——加 `there is no second boy` 没有用。这里的六段式每个 `<Subject N>` 有自己的标签和图，这条不一定适用；但遇到同样的症状，把这一段 `character_ids` 的顺序改成和第一镜里先后写到的顺序一致，是不花 GPU 的第一步。
- **每个人只「定位」一次**：位置和姿态写一遍，之后用代词，第二个动作用 `and he …` 接在同一句里。同一个人在一镜里被写了两处位置（先 `the … schoolboy … on the left of the pair`，后面又 `the boy leans forward on his toes to look at the banknotes …`），它那边渲成了两个男孩；只被写了一次的妈妈没有被复制。
- **不拿集合词当方位参照**：`on the left of the pair`、`between the two of them`、`in front of them`——画面里还没有「这一对」，模型先造出一对。用具名互指（`the boy` ↔ `the woman`）。集合词只留在约束句里（`both of them are visible together in one frame`）。文字里出现的人数必须等于这一段在场的人数（它的两人镜里写了 `all four of them`）。
- **「人多 + 同一个表情 + 脸占满画面」三样同时出现**（三人大特写，`identical astonished expressions`）渲出了第四个人，人数句和禁复制句都在也没用；只改一样（只换景别、只换焦点）还是复制。一起改才行：站位分开写、表情分开写、景别放到中景、焦点落在道具上而不是「三张脸」上。
- **大块、轮廓独特的单品**（白围裙、红围巾、格子衫、校服）容易被单独复制成画面边缘的半个人：写明这件东西只有一件、穿在谁身上，写明画面左右边缘是空墙，把景别收紧。
- **手势不要用道具名**：石头剪刀布写成 `scissors` / `paper`，出来的是一把真剪刀在剪一张纸。写指型（`a V shape made of two spread fingers`、`an open flat palm`），并写明手里没有东西。

**无台词的镜**

- 它的三条：不给发声线索、不写张嘴的动作、不写情绪词——前两条是 §5d 的两行提示，第三条见 §5d「依据和边界」。
- **看得见的正脸在无台词镜里还是会「说话」**：同一镜它连换三套写法（集合闭口句；雕像式定格加逐人的唇线描述；再加整镜时间域的闭口句和锁死机位），脸部放大带 60 格里仍有约 40 格在张嘴。确定有效的只有让脸读不出来：背影，远到头只有几十个像素，或者把主体换成手和道具的特写。
- 验这一条要把脸放大，每 4–8 帧一格看；整帧的联络表缩小之后判不了嘴型。

**带字的表面**（书架、书脊、书封、黑板、公告栏、试卷、包装、标签、路牌、手机屏、钞票）

- 写 `no writing` 对书没有用，管用的是构图：不进画；小到读不出；背对镜头（手机背面朝镜头，书封折在下面只露内页）。背景里的书架也算。它的记录前后不一样——早一条写着这类句子在一块黑板和一本书的封面上「已验证有效」，晚一条是书脊、书封、黑板三镜「3/3 全部失败」，结论改成「句子照写，但只当加分项，不能当保证」。这里的模型没有负向分支，`no X` 本来就不写（`prompt-format.md` §0），所以只剩构图这一条。
- 没有参考图的道具会被配上自造的界面（手机屏上的数字和彩色按钮）。道具图上被抹平的那块字，到了正面大特写里模型会自己补上，补出来的是乱码——道具图干净不等于安全，要它小或者斜。
- 判定办法：先量那行字在交付帧里的大小，高不到 10 px 或总长不到 80 px 的放过；够大的裁出来放大 4–8 倍——读得出字形（汉字、字母串、数字、实心方块）就是缺陷，只有灰糊的笔画可以接受。
- 这类字机检抓不住：它做过一个通用的伪文字检测，暖气片、窗棂、远处楼房的窗比伪文字更像文字，放弃了。所以写分镜时就把含这些表面的镜头记下来，出片后逐镜看（它的 4 集 36 个这样的镜头里 3 个中招）。局部、成排、不动的字它用自己项目里的一个矩形修补脚本在后期抹掉（那个脚本不在它公开的仓库里，这里也没有对应的工具——要抹就在剪映里盖，没有试过）；满屏的换构图重拍。

**镜头**

- 它每一镜都写一句锁机位的话（`the camera is completely locked off and never moves or zooms at any time, the framing and the lighting stay identical in every single frame`）。起因是一个只写了景别和焦段的 10 秒镜，画面自己换了四次取景（过肩中景 → 窗边空镜 → 侧面近景 → 回到中景），人物的表演跟着变。这里一段有几镜、切点写着时间，模型多切或少切由 `qc_probe.py` 的「镜头数与分镜不符」报出来；固定镜头的 `camera` 照 `camera-and-performance.md` 写静止即可，不必照抄那一句。

## 6. 风格包

- 电影质感 / 漫剧两套风格句与反例见 `../assets/style-cinematic.md`、`../assets/style-manga.md`（来自仓库 `templates/`）。
- 漫剧补充：先按题材选风格总表一行（美术风格 / 主色 / 光影 / 渲染后缀），全片统一禁混用；3D 国漫加「3D国漫渲染、卡通材质、描边、赛璐璐」，三渲二加「3D 模型精度 + 2D 手绘笔触、强逆光轮廓光」；角色参考图全 3D 不出真人版；不用真人负面词，改锁比例 / 轮廓 / 线宽 / 色板 / 变形边界；五官按词表逐人写具体；夸张表情用「表情符号式」描述（`eyes widen into round white circles, sweat drop`）。
- 合规替换（不删剧情只换词）：血 → 金色血液 / 衣领红痕 / 光影符文；暴力 → 格挡弹开光点消散；裸露 → 高领一字肩立体剪裁。
- Ref2VA 视频编辑 / 换人：短提示会原样照抄参考视频；必须六段式且 `summary` 以 `[video editing + reference generation] The target video is an edited version of <Video 1>.` 开头，写「原片是 X，换成 Y」对比句，一次只加一句修改。这是不挂专用 LoRA 时的经验；挂了换人 LoRA 用它作者的短句，脚本目前也不接参考视频——整条路的现状见 `beyond-h3.md` §0b「照一段现成的视频换人」。

## 7. 下一集（同一部剧的第 2 集）

```
scripts/new_episode.py episodes/ep01.json --out episodes/ep02.json --title "霜刃 第 2 集" --last-frame
（把各段写进 episodes/ep02.json → validate_episode.py → plan_stills.py → build_prompts.py episodes/ep02.json --out prompts/ep02 → 照第 1 集的流程）
scripts/new_episode.py episodes/ep01.json --check episodes/ep02.json        # 两集共有的资产还是不是一字不差
```

- **带过来的**：`ratio`、`style`、全部 `characters` / `scenes` / `props`，原样——身份短语、参考图、音色样本、`variants` 都在里面。**不带**：第 1 集的任何一段、任何采纳记录、任何片段，**也不带 `stagings`**——每条开场站位绑的是第 1 集的某一段（`"segment": "s05"`），新一集的段号从 s01 重新数：带过来要么校验报「unknown segment」，要么正好落在新一集同号的段上、把第 1 集的站位悄悄写进它的提示词。脚本会列出没带的那几条；新一集的场景开场站位照 §5b「开场站位写成数据」重新登记（多人开场而没登记，校验器会提醒；登记在「接着上一段演」的段上，校验器也会警告）。所以不要用「复制 ep01.json 再删改」起头：复制出来的文件里每一段都还写着「已采纳」，指向第 1 集的片段。`--out` 已经存在时不覆盖。
- **沿用什么、怎么沿用**：H3 的一致性是「短语 + 参考图 + 音色样本」锁的，三样都在资产表里，一个词、一张图都不要改；画风是 `style` 那一句；出片的做法（工作流、画布、蒸馏 LoRA 的版本、挂的 LoRA）不在分镜里——`project_status.py episodes/ep02.json` 给出的草稿命令在这一集还没有片段时，沿用的是第 1 集已采纳片段的做法（命令后面写着 `as in the accepted take … of ep01`），`project.yaml` 是给人看的那一份。seed 不需要沿用。
- **音色**：角色在第 1 集开过口而资产表里没有 `voice_reference` 时，`new_episode.py` 会 `WARN`——跨集没有任何东西管住嗓音。先从第 1 集已采纳的片段里截一段样本（`audio-and-post.md` §2「从片段里截音色样本的具体做法」），写进**两集**的分镜，再开始第 2 集。
- **`previous_episode`**：新文件里记着上一集停在哪——最后一段是谁、它结束时的状态（采纳片段上观测到的；没观测过就是计划的 `end_state`，会注明 `planned`）、`--last-frame` 存下的最后一帧 `bible/handover/ep01_<段>_last.png`（取成片实际用的那一帧：剪辑单里这一段的片段和出点）。总览第一屏有一行 `follows episodes/ep01.json, which ended with …`。
- **第 2 集开头接第 1 集结尾**：
  - 同一个地方、同一刻接着演：第一段的 `continuity` 手写上一集结束时的状态（就是 `previous_episode.ended_with` 那一句）。`"@observed"` 只在一集之内往回找，写在第一段校验器会报错并给出该写的那句话。有 `previous_episode` 的分镜里，第一段的 `continuity` 会进提示词（`As the video opens, …`）；没有它的分镜（第 1 集）里第一段的 `continuity` 只是备注。
  - 同一个镜头接着拍：再把 `bible/handover/…_last.png` 写成第一段的 `first_frame`（不用写 `first_frame_prompt`，图已经在了；`plan_stills.py` 会注明「原样使用」）。它是上一集片段的一帧，带着那条片段的压缩和运动模糊——能用，但不如专门出的首帧干净；差别大的话照 `image-stage.md` 用它当参考重出一张。
  - 隔了一段时间、换了地方：第一段的 `continuity` 留空，照普通的开场写（`stagings` 定站位）。
- **两集共用一个项目文件夹，段号都从 s01 起**——同名的东西要分开：
  - 每集自己的：`prompts/ep02/`、`takes/ep02/`、`selects/ep02/`、`edit/ep02.edl.json`、`subs/ep02.*`、`final/ep02.mp4`（脚本按分镜的文件名取）。
  - 共用的：`bible/`。**这一集的首帧 / 关键帧图名字里带上集号**（`bible/ep02_first_s01.png`）：和上一集某张首帧同名、提示词又不一样时，`validate_episode.py` 报错并给出建议的名字（同名同提示词是同一张图，不报）。`plan_stills.py` 自己起名的东西——首帧提示词文件、候选文件夹、每段的场景裁切——在有 `previous_episode` 的分镜里自动带集号（`bible/prompts/first_ep02_s01.txt`、`first/candidates/ep02_s01`、`<场景>_ep02_s01_crop.png`），第 1 集的文件不动。`bible/stills_plan.md` 是「最近一次为哪一集列的清单」，两集轮流跑会互相覆盖，用哪集跑哪集。
  - 放在同一个文件夹里的 QC 报告（`qc/probe`、带 `--out-dir` 的联络表）按集分开：`--out qc/ep02/probe`。
  - **采纳时别拿错集的片段**：两集都有 s01，`observe_take.py takes/ep01/s01/…mp4 --episode episodes/ep02.json --segment s01` 这种手滑以前会把第 1 集的片段记成第 2 集的采纳。现在它按片段所在的 `takes/<集名>/` 和片段记录里的提示词文件夹认出这是另一份分镜的片段，拒绝并说明（退出码 1，什么都不写）；确实要这么做（把上一集的片段当这一集的素材）才加 `--force`。
- **新角色、新场景**：加进 ep02 的资产表，照第 1 集的流程出定妆图；`plan_stills.py episodes/ep02.json` 只把还没有的图列为要做的。
- **`--check`**：只读，退出码总是 0。列出两集里同一个 id 的资产不一样的地方（短语改了词、换了参考图、换了音色样本）和只在一边有的 id。跨集想保持一致的都应该一字不差；有意的变化（角色老了十岁）更适合登记成 `variants`（§3），那样两集的资产表仍然相同。
- **前情提要**（第 2 集开头放的上集回顾）是从第 1 集的片段另剪的一份：`publishing.md` §5。
- **没有验证过的**：跨集的脸和嗓音在真实 H3 上稳不稳（这一节的脚本只在合成素材上跑过）；用上一集最后一帧当首帧接着拍的观感。
