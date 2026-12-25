#!/usr/bin/env python3
"""Subtitles from the locked script: text comes from the EDL lines, only the timing comes from the audio.

    python3 retime_subtitles.py edit/ep01.edl.json --out subs/ep01
    python3 retime_subtitles.py edit/ep01.edl.json --out subs/ep01 --model large-v3 --device cuda --bilingual

For every EDL segment that has dialogue lines it decodes the sound that will actually be in the cut
([in_frame, out_frame) plus the L-cut), gets word timings (faster-whisper by default, or any external
forced aligner via --aligner cmd), matches them to the locked lines (by sound when pypinyin is installed,
so ASR homophone slips do not matter) and writes:

    <out>.srt / <out>.ass     timeline subtitles (ASS: 1080p-scaled style, optional second language line)
    <out>.cues.json           every cue with coverage and review flags
    EDL lines[].start/.end    segment-local times written back (skip with --no-write-back)

Timing rules: in = first word - 0.08 s, out = last word + 0.25 s, at least 0.8 s, reading speed capped at
9 characters per second, >= 2 frames between cues, everything snapped to frames.
A recogniser's word times drift (on real H3 takes whisper-small put the first word 0.3-1.2 s before the voice),
so each line's start and end are pulled inwards to where the speech band actually rises and falls
(--no-refine turns that off). It is still an estimate: watch the result once.

To correct a cue by hand, edit that line's "start" / "end" in the EDL (seconds from the segment's in point)
and add "locked": true - later runs keep it and only rewrite the files.
Lines whose words were mostly not heard get `needs_review` (not_heard / low_coverage) and a fallback slot
instead of being dropped; a line whose last word touches the out point gets `ends_at_cut` (move out_frame
later in the EDL, or rely on the L-cut and listen). Run qc_dialogue.py on the takes first if many lines
end up flagged.

Needs ffmpeg/ffprobe; faster-whisper for the default aligner (pypinyin optional but recommended for Chinese).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import edl as edl_lib  # noqa: E402
import signals  # noqa: E402
import speech  # noqa: E402
import titles as title_lib  # noqa: E402


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()

LEAD, TAIL, MIN_DUR, MAX_CPS = 0.08, 0.25, 0.8, 9.0


def srt_time(t: float) -> str:
    """Times are floored, never rounded: a cue snapped to frame k then starts at or just before that frame's
    timestamp and is drawn on frame k. Rounding up by a fraction of a millisecond would show it one frame late."""
    ms = int(math.floor(t * 1000 + 1e-6))
    h, ms = divmod(ms, 3600000)
    m, ms = divmod(ms, 60000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def ass_time(t: float) -> str:
    cs = int(math.floor(t * 100 + 1e-6))       # ASS has centiseconds only: floor keeps the cue on its frame
    h, cs = divmod(cs, 360000)
    m, cs = divmod(cs, 6000)
    s, cs = divmod(cs, 100)
    return f"{h:d}:{m:02d}:{s:02d}.{cs:02d}"


def default_font() -> str:
    """The font subtitles, titles and covers share unless told otherwise (h3lib/titles.py): Microsoft YaHei on Windows,
    PingFang SC on macOS, otherwise the first installed family that can draw Chinese."""
    return title_lib.default_font()


def wrap(text: str, limit: int = 18, cap: int = 0) -> str:
    """A line longer than `limit` characters is broken near the middle, preferring a punctuation mark. `cap` is the most
    characters one line holds in the frame (0 = no bound): no piece gets longer than that, so a line too long for two
    lines gets a third one instead of running out of the picture."""
    if len(text) <= limit:
        return text
    cap = cap or 10 ** 6
    pieces, rest = [], text
    for left in range(max(2, -(-len(text) // cap)), 1, -1):          # lines still to fill, this one included
        mid = len(rest) // left
        lo, hi = max(1, len(rest) - cap * (left - 1)), min(cap, len(rest) - (left - 1))
        best = min((i for i, ch in enumerate(rest) if ch in "，。！？、；：,.!?;: " and lo <= i + 1 <= hi),
                   key=lambda i: abs(i - mid), default=None)
        cut = best + 1 if best is not None and abs(best - mid) <= 6 else min(max(mid, lo), hi)
        pieces.append(rest[:cut].rstrip())
        rest = rest[cut:].lstrip()
    return r"\N".join(pieces + [rest])


def wrap_words(text: str, limit: int) -> str:
    """The second-language line: broken between words so that no piece is longer than `limit` letters."""
    out, line = [], ""
    for word in text.split():
        if line and len(line) + 1 + len(word) > limit:
            out.append(line)
            line = word
        else:
            line = f"{line} {word}".strip()
    return r"\N".join(out + [line])


def layout(w: int, h: int, bilingual: bool, margins: tuple | None = None) -> dict:
    """Type size, margins and line length for a frame of this shape.

    A landscape frame gets the 1080p style scaled by its height (58 px type, 160 px at the sides, the line 64 px above
    the bottom edge). In a portrait frame the SHORT side sets the type size - scaled by the height, the same style would
    be 103 px on 1080x1920 and a line of 12 characters would fill the picture from edge to edge - and the margins are
    those of a phone screen: what a platform draws over the picture (the caption and the account name below, the row of
    buttons at the right) covers roughly the bottom quarter and a strip at the right, so the line sits 24 % up from the
    bottom, 5 % in from the left and 13 % in from the right. `margins` = (bottom, left, right) as fractions of the
    frame, to place it elsewhere."""
    portrait = h > w
    k = min(w, h) / 1080.0
    zh, en = int(round(58 * k)), int(round(36 * k))
    if margins is None and not portrait:
        left = right = int(w * 160 / 1920)
        low, high = int(round(52 * k)), int(round((96 if bilingual else 64) * k))
    else:
        bottom, l_, r_ = margins if margins is not None else (0.24, 0.05, 0.13)
        left, right = int(round(w * l_)), int(round(w * r_))
        low = int(round(h * bottom))
        high = low + (int(round(44 * k)) if bilingual else 0)
    room = w - left - right
    cap = max(4, int(room / zh - 0.5))                   # full-width characters one line holds (half a character spare)
    return {"k": k, "zh": zh, "en": en, "left": left, "right": right, "mv_zh": high, "mv_en": low,
            "cap": cap, "limit": min(18, cap), "cap_en": max(8, int(room / (en * 0.55)))}


def write_ass(path: Path, cues: list[dict], w: int, h: int, font: str, bilingual: bool, margins: tuple | None = None,
              stamp: str = "") -> dict:
    lay = layout(w, h, bilingual, margins)
    k, zh, en, mv_zh = lay["k"], lay["zh"], lay["en"], lay["mv_zh"]
    head = f"""[Script Info]
{stamp}ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Zh,{font},{zh},&H00FFFFFF,&H000000FF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{max(1, round(3 * k))},{max(1, round(1 * k))},2,{lay["left"]},{lay["right"]},{mv_zh},1
Style: En,Arial,{en},&H00F0F0F0,&H000000FF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{max(1, round(2 * k))},{max(1, round(1 * k))},2,{lay["left"]},{lay["right"]},{lay["mv_en"]},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows, long = [], []
    for c in cues:
        text = wrap(c["text"], lay["limit"], lay["cap"])
        if text.count(r"\N") > 1:
            long.append(c)
        if bilingual and c.get("en"):
            # ONE event for the two languages: the Chinese row(s), then the English in its own style (\rEn), the block
            # standing on the lower margin. As two events the renderer kept them apart by itself, and an English text
            # of two rows - common in a portrait frame - was moved ABOVE the Chinese line it belongs under.
            rows.append(f"Dialogue: 0,{ass_time(c['start'])},{ass_time(c['end'])},Zh,{c.get('name', '')},0,0,{lay['mv_en']},,"
                        f"{text}\\N{{\\rEn}}{wrap_words(c['en'], lay['cap_en'])}")
        else:
            rows.append(f"Dialogue: 0,{ass_time(c['start'])},{ass_time(c['end'])},Zh,{c.get('name', '')},0,0,0,,{text}")
    path.write_text(head + "\n".join(rows) + "\n", encoding="utf-8-sig")
    return {**lay, "long": long}


def write_ass_english(path: Path, cues: list[dict], w: int, h: int, margins: tuple | None = None, stamp: str = "") -> dict:
    """The English text alone, where the single Chinese line sits: for a film with English subtitles only."""
    lay = layout(w, h, False, margins)
    k = lay["k"]
    size = int(round(46 * k))
    cap = max(12, min(42, int((w - lay["left"] - lay["right"]) / (size * 0.5))))        # letters one row holds
    head = f"""[Script Info]
{stamp}ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: En,Arial,{size},&H00FFFFFF,&H000000FF,&H00101010,&H80000000,0,0,0,0,100,100,0,0,1,{max(1, round(3 * k))},{max(1, round(1 * k))},2,{lay["left"]},{lay["right"]},{lay["mv_zh"]},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    rows, long = [], []
    for c in cues:
        text = wrap_words(c["en"], cap)
        if text.count(r"\N") > 1:
            long.append(c)
        rows.append(f"Dialogue: 0,{ass_time(c['start'])},{ass_time(c['end'])},En,{c.get('name', '')},0,0,0,,{text}")
    path.write_text(head + "\n".join(rows) + "\n", encoding="utf-8-sig")
    return {"cap": cap, "size": size, "long": long}


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("edl")
    ap.add_argument("--out", required=True, help="output path prefix, e.g. subs/ep01")
    ap.add_argument("--aligner", choices=["faster-whisper", "cmd", "units"], default="faster-whisper")
    ap.add_argument("--model", default="small", help="faster-whisper model (large-v3 is clearly better when the GPU is free)")
    ap.add_argument("--device", default="cpu", help="cpu | cuda | auto (cpu by default so it never fights ComfyUI for VRAM)")
    ap.add_argument("--language", default="zh")
    ap.add_argument("--aligner-cmd", help='external aligner: command template using {audio} and {text}, prints units JSON')
    ap.add_argument("--units-dir", help="folder with <segment_id>.units.json for --aligner units")
    ap.add_argument("--bilingual", action="store_true", help="put the lines' `en` text under the Chinese line in the .ass / .srt (one subtitle, two languages)")
    ap.add_argument("--font", default=default_font(),
                    help="font for the Chinese line in the .ass (default: Microsoft YaHei on Windows, PingFang SC on macOS, elsewhere the "
                         "first installed family that can draw Chinese; on this machine: %(default)s)")
    ap.add_argument("--margins", metavar="BOTTOM,LEFT,RIGHT",
                    help="where the line sits in the .ass, as fractions of the frame, e.g. 0.06,0.08,0.08. Default: for a landscape "
                         "film the 1080p style (0.06 up from the bottom, 0.083 in from each side); for a portrait film 0.24,0.05,0.13 "
                         "- clear of what a phone platform draws over the bottom quarter and the right edge")
    ap.add_argument("--no-refine", action="store_true",
                    help="keep the recogniser's word times as they are (default: pull each line's start and end to where the "
                         "voice actually rises and falls)")
    ap.add_argument("--no-write-back", action="store_true")
    ap.add_argument("--hint", action="store_true", help="feed the locked text to whisper as a prompt (off by default: it made "
                                                        "whisper-small hallucinate on real takes)")
    a = ap.parse_args()
    margins = None
    if a.margins:
        try:
            margins = tuple(float(x) for x in a.margins.split(","))
            if len(margins) != 3 or not all(0 <= x < 0.5 for x in margins):
                raise ValueError
        except ValueError:
            sys.exit(f"--margins takes three fractions below 0.5: BOTTOM,LEFT,RIGHT (e.g. 0.06,0.08,0.08) - got {a.margins}")

    edl_path = Path(a.edl)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    import takes as take_records
    en_differing: list = []                                   # lines the edit list words differently: their `en` lives there
    en_taken, en_notes = take_records.english_from_storyboard(edl, edl_path, en_differing)     # `en` added to the storyboard since
    fps, plan, total_frames = edl_lib.timeline(edl)
    frame = 1.0 / fps
    # two edit lists of one episode (16:9 and 9:16) have their own subtitle files: one written over the other's is found
    # out only when the other film is mixed again
    copied = edl_lib.borrowed_name(edl, edl_path)
    # a copy that make_edl.py has not been run on still carries the other list's record: that record is not its own
    theirs = edl_lib.owned_elsewhere({} if copied else edl, edl_path, [a.out + ".srt", a.out + ".ass"])
    if theirs:                                               # with --no-write-back too: the files would be replaced all the same
        own = Path(a.out).with_name(edl_lib.list_name(edl_path))
        sys.exit(f"{a.out}.srt / .ass are the subtitle files of another edit list ({theirs} names them). Written from "
                 f"{edl_path}, they would replace that film's subtitles. Nothing was written - give this edit list its own "
                 f"files: --out {own.as_posix()}" + (f"\n({copied})" if copied else ""))
    cues, review = [], 0
    left_out: list[tuple] = []
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for p in plan:
            seg, t0 = p["seg"], p["start_s"]
            lines = seg.get("lines") or []
            if lines:
                pinned = [ln.get("locked") and ln.get("start") is not None and ln.get("end") is not None for ln in lines]
                mapped, env, hop = None, None, 0.01
                if not all(pinned):
                    src = edl_lib.resolve(edl_path, seg["audio"] if seg.get("audio") not in (None, "native") else seg["video"])
                    a0 = p["src_in"]
                    a1 = p["src_out"] + float(seg.get("l_cut", 0.0) or 0.0)
                    wav = tmp / f"{seg['id']}.wav"
                    if speech.extract_wav(src, wav, a0, a1):
                        units, _ = speech.get_units(a.aligner, wav, lines, model=a.model, language=a.language, device=a.device,
                                                    cmd=a.aligner_cmd, tmp=tmp, bias=a.hint,
                                                    units_file=Path(a.units_dir) / f"{seg['id']}.units.json" if a.units_dir else None)
                        mapped = speech.map_lines(lines, units)
                        if not a.no_refine:
                            try:
                                env, hop = speech.envelope(wav)
                            except ImportError:                      # numpy missing: keep the recogniser's times
                                env = None
                cursor = 0.3                                      # fallback slot start for lines that were not heard
                for i, ln in enumerate(lines):
                    m = mapped["lines"][i] if mapped else {"coverage": 0.0, "first_s": None, "last_s": None, "confidence": None}
                    chars = len(speech.norm(ln["text"]))
                    extra = {}
                    if pinned[i]:                                 # corrected by hand: keep it
                        s, e, flag = float(ln["start"]), float(ln["end"]), None
                        m = {"coverage": ln.get("coverage", 1.0)}
                        extra["locked"] = True
                    elif m["first_s"] is not None:
                        first, last, shift = m["first_s"], m["last_s"], 0.0
                        if env is not None:
                            first, last, shift = speech.refine_span(env, hop, first, last)
                        s = max(0.0, first - LEAD)
                        e = max(last + TAIL, s + MIN_DUR, s + chars / MAX_CPS)
                        e = min(e, p["dur_s"] + float(seg.get("l_cut", 0.0) or 0.0))      # a cue does not outlive its picture
                        flag = None if m["coverage"] >= 0.6 else "low_coverage"
                        conf = m.get("confidence")
                        if flag is None and conf is not None and conf < 0.65:
                            flag = "low_confidence"               # the recogniser was not sure these words were said here
                        if flag is None and chars >= 2 and (last - first) > 0 and chars / (last - first) < 1.2:
                            flag = "timing_suspect"               # far too slow for speech: the span includes something else
                        if flag is None and last > p["dur_s"] - 0.10:
                            flag = "ends_at_cut"                  # the last word touches the out point: listen to it
                        before = ln.get("start")                  # where the last run put this line, from the same in-point
                        if (flag is None and before is not None and seg.get("subtitles_in_frame") == seg.get("in_frame")
                                and abs(s - float(before)) > 0.3):
                            flag = "moved"                        # same in-point, different answer: the recogniser is not sure
                            extra["previous_start"] = float(before)
                        if shift > 0.3:
                            extra["adjusted_s"] = shift           # how far the recogniser's times were pulled to the voice
                        if conf is not None:
                            extra["confidence"] = conf
                    elif edl.get("free_cut"):
                        # a cut made by hand shows part of a clip: a line that is not spoken inside that part has no
                        # subtitle there (in the episode's own list an unheard line keeps a place, to be looked at)
                        left_out.append((seg["id"], i, ln["text"]))
                        continue
                    else:
                        s = cursor
                        e = s + max(MIN_DUR, chars / 5.0)
                        flag = "not_heard"
                    cursor = e + 2 * frame
                    review += flag is not None
                    cues.append({"segment": seg["id"], "line": i, "speaker": ln.get("speaker"), "name": ln.get("name", ""),
                                 "text": ln["text"], **({"en": ln["en"]} if ln.get("en") else {}),
                                 "local_start": s, "local_end": e, "start": t0 + s, "end": t0 + e,
                                 "coverage": m["coverage"], **extra, **({"needs_review": flag} if flag else {})})
    for sid_, _i, text_ in left_out:
        print(f"note  {sid_}: \"{text_[:24]}\" is not spoken inside the part of the clip this entry shows - no subtitle for it "
              f"(a free cut; move the entry's in / out frames to take the line in)")
    total = total_frames / fps
    cues.sort(key=lambda c: c["start"])
    for x, y in zip(cues, cues[1:]):                              # keep >= 2 frames between consecutive cues
        if x["end"] > y["start"] - 2 * frame:
            x["end"] = max(x["start"] + 0.3, y["start"] - 2 * frame)
    for c in cues:                                               # snap to frames, clamp to the programme
        c["start"] = min(max(0.0, round(c["start"] * fps) / fps), max(0.0, total - 0.3))
        c["end"] = min(max(c["start"] + frame, round(c["end"] * fps) / fps), total)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    srt = [f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['text']}" + (f"\n{c['en']}" if a.bilingual and c.get("en") else "") + "\n"
           for i, c in enumerate(cues, 1)]
    Path(str(out) + ".srt").write_text("\n".join(srt), encoding="utf-8")
    fw, fh = int(edl.get("width", 1920)), int(edl.get("height", 1080))
    english = [c for c in cues if c.get("en")]
    both = bool(a.bilingual and english)                          # the .ass of this run holds the two languages
    held = edl_lib.read_subtitle_stamp(str(out) + ".ass").get("text")       # what the file this run replaces held
    lay = write_ass(Path(str(out) + ".ass"), cues, fw, fh, a.font, a.bilingual, margins,
                    edl_lib.subtitle_stamp(edl, edl_path, "zh+en" if both else "zh"))
    Path(str(out) + ".cues.json").write_text(json.dumps(cues, ensure_ascii=False, indent=1), encoding="utf-8")
    en_files, en_lay = [], None
    recorded = {str(Path(f)) for f in ((edl.get("subtitles") or {}).get("files") or [])}
    if english:                                                   # the English text alone: a second film, or a caption track
        Path(str(out) + ".en.srt").write_text(
            "\n".join(f"{i}\n{srt_time(c['start'])} --> {srt_time(c['end'])}\n{c['en']}\n" for i, c in enumerate(english, 1)),
            encoding="utf-8")
        en_lay = write_ass_english(Path(str(out) + ".en.ass"), english, fw, fh, margins,
                                   edl_lib.subtitle_stamp(edl, edl_path, "en"))
        en_files = [str(out) + ".en.srt", str(out) + ".en.ass"]
    else:                                                         # none any more: this script's earlier ones would be stale
        for old in (str(out) + ".en.srt", str(out) + ".en.ass"):
            if str(Path(old)) in recorded and Path(old).is_file():
                Path(old).unlink()
    if not a.no_write_back:
        seg_start = {p["id"]: p["start_s"] for p in plan}
        by = {(c["segment"], c["line"]): c for c in cues}
        for seg in edl["segments"]:
            for i, ln in enumerate(seg.get("lines") or []):
                c = by.get((seg["id"], i))
                if (seg["id"], i) in {(x, y) for x, y, _t in left_out}:
                    for key in ("start", "end", "coverage", "confidence", "adjusted_s", "previous_start", "locked"):
                        ln.pop(key, None)
                    ln["needs_review"] = "not_heard"         # not in this part of the clip: no time, no subtitle
                if c:
                    ln["start"] = round(c["start"] - seg_start[seg["id"]], 3)
                    ln["end"] = round(c["end"] - seg_start[seg["id"]], 3)
                    ln["coverage"] = c["coverage"]
                    for key in ("needs_review", "confidence", "adjusted_s", "previous_start"):
                        if c.get(key) is not None:
                            ln[key] = c[key]
                        else:
                            ln.pop(key, None)
        for seg in edl["segments"]:
            if seg.get("lines"):
                seg["subtitles_in_frame"] = seg.get("in_frame")          # so the next run can tell "moved" from "re-cut"
        edl["subtitles"] = {"cut_signature": edl_lib.cut_signature(edl), "clips_signature": edl_lib.clips_signature(edl, edl_path, cards=False),      # a card's picture times no line
                            "files": [str(out) + ".srt", str(out) + ".ass"] + en_files,
                            "aligner": a.aligner if a.aligner != "faster-whisper" else f"faster-whisper {a.model}",
                            **({"bilingual": True} if both else {})}      # so the commands other tools print repeat the option
        edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    for c in cues:
        mark = f"  <-- {c['needs_review']}" if c.get("needs_review") else ""
        mark += "  (locked)" if c.get("locked") else ""
        mark += f"  (start / end pulled {c['adjusted_s']:.2f}s to the voice)" if c.get("adjusted_s") else ""
        mark += f"  (the last run started this line at {c['previous_start']:.2f}s of its segment)" if c.get("previous_start") is not None else ""
        print(f"{srt_time(c['start'])} --> {srt_time(c['end'])}  [{c['segment']}] {c['text']}  (coverage {c['coverage']}){mark}")
    note = signals.subtitle_font_note(a.font, any("\u4e00" <= ch <= "\u9fff" for c in cues for ch in c["text"]))
    if note:
        print("WARN ", note)
    if copied:
        print("WARN ", copied)
    # the second language
    if en_taken:
        print(f"note  English text of {en_taken} line(s) taken from the storyboard (it was added or changed there after the edit "
              f"list was built)" + ("" if not a.no_write_back else " - not written to the edit list (--no-write-back)"))
    for why in en_notes:
        print("WARN ", why)
    if english:
        bare = [c for c in cues if not c.get("en")]
        print(f"English: {len(english)} of {len(cues)} line(s) carry `en` text -> {out}.en.srt / .en.ass (English only, "
              f"{en_lay['size']} px type). A film with English subtitles: mix_episode.py {edl_path} --out "
              f"final/{edl_lib.list_name(edl_path)}_en.mp4 --ass {out}.en.ass ; as a caption track on an upload page: {out}.en.srt"
              + ("" if a.bilingual else " ; both languages in one picture: run this again with --bilingual"))
        if bare:
            # where the English text of a line is written: in the storyboard - unless the edit list words the line
            # differently (it was edited there), in which case nothing is taken from the storyboard for it
            here = [c for c in bare if (str(c["segment"]), str(c["text"])) in en_differing]
            there = [c for c in bare if c not in here]
            names = lambda cs: "; ".join(f"[{c['segment']}] {c['text'][:14]}" for c in cs[:6]) + (" ..." if len(cs) > 6 else "")  # noqa: E731
            print(f"WARN  {len(bare)} line(s) have no `en` text and are missing from the English files: "
                  + " ; ".join(x for x in (
                      f"{names(there)} - write \"en\" on the line in the storyboard (shots[].dialogue[].en)" if there else "",
                      f"{names(here)} - worded differently in the edit list than in the storyboard: write \"en\" on that line "
                      f"in the edit list" if here else "") if x)
                  + ", then run this again")
        if en_lay["long"]:
            print(f"WARN  {len(en_lay['long'])} English line(s) need three rows or more (a row holds {en_lay['cap']} letters): "
                  + "; ".join(f"[{c['segment']}] {c['en'][:24]}..." for c in en_lay["long"][:4]) + " - shorten the translation")
    if held == "zh+en" and not both:
        print(f"WARN  {out}.ass held both languages (it was written with --bilingual); this run wrote the Chinese lines only, so "
              f"a film mixed with it loses its English row. To keep both: run this again with --bilingual"
              + ("" if english else " (and the lines need their \"en\" text again)"))
    if not english and a.bilingual and cues:
        print("WARN  --bilingual: no line of this edit list carries English text, so the subtitles are Chinese only. Write "
              "\"en\" on each dialogue line of the storyboard (shots[].dialogue[].en - it is subtitle text only, in no prompt), "
              "then run this again")
    # the words: a subtitle shows this edit list's copy of a line - is that what the clip speaks, and what the storyboard says?
    for level, sid, why in take_records.subtitles_against_script(edl, edl_path):
        print(("note " if level == "note" else "WARN ") + f" {sid}: {why}")
    if fh > fw or margins is not None:
        print(f"layout for {fw}x{fh}: {lay['zh']} px type, a line holds {lay['cap']} characters, the line sits {lay['mv_en']} px above "
              f"the bottom edge, {lay['left']} px in from the left and {lay['right']} px from the right"
              + ("" if margins is not None else " (portrait: clear of what a phone platform draws over the picture - --margins places it elsewhere)"))
    if lay["long"]:
        print(f"WARN  {len(lay['long'])} line(s) need three rows or more in this {fw}x{fh} frame (one row holds {lay['cap']} "
              f"characters): " + "; ".join(f"[{c['segment']}] {c['text'][:14]}... ({len(c['text'])} characters)" for c in lay["long"][:4])
              + ". Three rows cover a lot of a face: shorten the line in the storyboard, or accept it")
    print(f"{len(cues)} cue(s), {review} need review -> {out}.srt / .ass / .cues.json"
          f"{'' if a.no_write_back else ' ; times written back to ' + str(edl_path)}"
          f"  [matching: {'pinyin' if speech.PHONETIC else 'exact characters - pip install pypinyin for homophone-proof matching'}]")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
