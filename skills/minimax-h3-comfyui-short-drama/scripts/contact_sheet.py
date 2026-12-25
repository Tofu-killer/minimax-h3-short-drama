#!/usr/bin/env python3
"""Contact sheets for visual QC: frames picked where problems hide, each stamped with its time.

    python3 contact_sheet.py "takes/ep01/s03/**/*.mp4" --episode episodes/ep01.json
    python3 contact_sheet.py final/ep01.mp4 --max 24 --cols 6 --out-dir qc/sheets
    python3 contact_sheet.py --edl edit/ep01.edl.json            (the two sides of every cut of the edit, one row each)

Instead of 12 evenly spaced frames, each sheet holds: the first frame, the last moving frame ("end": with --episode
the declared 1 s end hold of a segment is left out automatically) and the very last
frame, any frame qc_probe would flag as an abrupt change at a clip end, the frame just
before and just after every hard cut (so a shot that never happened, or one that was invented, is visible
at a glance), one or two frames from the middle of every shot, and the first frame of any black / frozen
span. Frames are in time order; the stamp reads "<seconds>s <tag>".
Use the sheet to choose in / out points and to check identity, props and staging shot by shot.

Writes <clip>_sheet.png next to the clip, or <take folder>_<clip>_sheet.png into --out-dir, and prints the legend.

With --episode the legend goes on shot by shot: where each shot of the storyboard is in the clip, which frames of the
sheet show it, and what the storyboard asks of it (framing, camera, action, performance, the lines) - the text to hold
against the picture when a take is judged. --card writes that as a picture too, <clip>_card.png: one row per shot,
its first, middle and last frame, and the storyboard's text under them; above the rows what the segment opens from and
what it has to end on. A shot's limits are the cuts found in the picture when they are the planned ones (as many, each
within half a second of its planned time); otherwise the planned times are used and the legend says so - a frame near
a planned cut may then belong to the neighbouring shot. The card needs a font that can draw the storyboard's text
(Chinese lines: Microsoft YaHei on Windows, PingFang SC on macOS, a Noto / WenQuanYi font on Linux).

--edl <edit list> makes another sheet: one row per cut between two segments - the last frame the film shows of the
one, the first frame it shows of the next. It is the place to see what no single clip shows: a jump in brightness or
tint between two takes of the same room, a person who stands elsewhere, a prop that changed hands. For cuts inside
one scene the legend also says what the picture statistics find (h3lib/look.py: brightness, tint, contrast of the
whole frame - a hint, not a verdict: a close-up and a wide shot differ in them with the light unchanged). The edit
list can be one made from drafts (make_edl.py --selects <folder of chosen drafts>), so the check costs nothing
before the second pass. Writes <edit list name>_cuts.png next to the edit list, or --out <png>.
Files inside _prev_* folders (superseded takes) are skipped.
Needs ffmpeg / ffprobe; standard library only. Stamps need a TrueType font: Arial / DejaVu are found
automatically, or set H3_QC_FONT=<path to .ttf>; without a font the sheet is unstamped and the printed
legend gives the times.
"""
from __future__ import annotations

import argparse
import glob
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import edl as edl_lib  # noqa: E402
import look  # noqa: E402
import signals  # noqa: E402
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

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm"}


def plan_samples(dur: float, usable: float, fps: float, cuts: list[float], black: list, freeze: list, limit: int,
                 edge_jumps: list[int] = (), n_frames: int = 0) -> list[tuple[float, str]]:
    f = 1.0 / (fps or 24.0)
    must = [(min(2 * f, usable / 2), "start"), (max(0.0, usable - 2 * f), "end")]
    # ffmpeg's seek returns the first frame at or after the time asked for: a quarter frame before frame k's
    # timestamp lands on frame k exactly, also after rounding to milliseconds
    for k in edge_jumps:                            # frames qc_probe flags as an abrupt change at a clip end
        must.append((max(0.0, (k - 0.25) * f), "edge jump"))
    if n_frames and usable >= dur - f:              # the very last frame too: a stray frame there flashes at the join
        must.append((max(0.0, (n_frames - 1.25) * f), "last frame"))
    for c in cuts:
        must += [(max(0.0, c - 2 * f), "before cut"), (min(usable, c + f), "after cut")]
    for s, _e in black:
        must.append((s + f, "black"))
    for s, _e in freeze:
        must.append((s + f, "frozen"))
    bounds = [0.0] + list(cuts) + [usable]
    shots = sorted(((e - s, s, e) for s, e in zip(bounds, bounds[1:])), reverse=True)
    extra = []
    for length, s, e in shots:                       # middles: longest shots first, a second frame for long ones
        if length >= 1.5:
            extra.append((s + length / 2, "mid"))
    for length, s, e in shots:
        if length >= 5.0:
            extra += [(s + length / 4, "mid"), (s + 3 * length / 4, "mid")]
    seen: list[tuple[float, str]] = []                 # one frame, one tile: keep the first label for the same frame
    for item in must:
        if all(abs(item[0] - t) > 0.4 * f for t, _tag in seen):
            seen.append(item)
    picked = seen[:limit]
    for item in extra:
        if len(picked) >= limit:
            break
        if all(abs(item[0] - t) > 3 * f for t, _tag in picked):
            picked.append(item)
    return sorted(picked)


def planned_start(shot) -> float:
    try:
        return float(shot.get("start") or 0.0)
    except (TypeError, ValueError, AttributeError):
        return 0.0


def shot_spans(shots: list, cuts: list[float], dur: float, tolerance: float = 0.5) -> tuple[list[tuple[float, float]], bool]:
    """Where each shot of the storyboard is in the clip: (start, end) in seconds, and whether those limits are the cuts
    found in the picture (True) or the storyboard's own times (False: the cuts found are not the planned ones - one is
    missing, or there is one too many - and nothing better than the plan is known)."""
    planned = [planned_start(s) for s in shots[1:]]
    found = signals.match_cuts(planned, list(cuts), tolerance)
    inner = sorted(x["detected"] for x in found["matched"]) if found["ok"] else planned
    bounds = [0.0] + [min(max(0.0, x), dur) for x in inner] + [dur]
    return list(zip(bounds, bounds[1:])), bool(found["ok"])


def named(text, names: dict) -> str:
    """A text of the storyboard as a person reads it: {hero} becomes the name the storyboard gives."""
    return re.sub(r"\{([A-Za-z0-9_]+)\}", lambda m: str(names.get(m.group(1), m.group(0))), str(text or "")).replace("\n", " ").strip()


def shot_texts(shot: dict, names: dict) -> list[tuple[str, str]]:
    """What the storyboard asks of one shot, as (label, text) - only what is written there."""
    frame = named(shot.get("framing"), names) + (f", {named(shot.get('lens'), names)}" if shot.get("lens") else "")
    out = [(label, text) for label, text in (("framing", frame), ("camera", named(shot.get("camera"), names)),
                                             ("action", named(shot.get("action"), names)),
                                             ("performance", named(shot.get("performance"), names)),
                                             ("light", named(shot.get("lighting"), names))) if text]
    lines = shot.get("dialogue") if isinstance(shot.get("dialogue"), list) else []
    for d in lines:
        if not isinstance(d, dict) or not str(d.get("text") or "").strip():
            continue
        sp = d.get("speaker") if isinstance(d.get("speaker"), str) else "?"
        who = "narrator" if sp == "narrator" else names.get(sp, sp or "?")
        how = f" ({named(d.get('delivery'), names)})" if d.get("delivery") else ""
        out.append(("says", f"{who}{', off screen' if d.get('offscreen') else ''}{how}: {named(d.get('text'), names)}"))
    if shot.get("sound_cue"):
        out.append(("sound", named(shot.get("sound_cue"), names)))
    return out


def segment_texts(seg: dict, names: dict) -> list[tuple[str, str]]:
    """What the storyboard says of the segment as a whole: what it opens from, what it has to end on."""
    out = []
    opens = named(seg.get("continuity"), names)
    if opens.startswith("@observed"):               # the storyboard's word for: where the accepted take before it ended
        opens = ("the end of the segment before it, as its accepted take was observed" + (": " if opens[9:].strip() else "")
                 + opens[9:].strip())
    for label, text in (("opens from", opens), ("has to end on", named(seg.get("end_state"), names))):
        if text:
            out.append((label, text))
    return out


CARD_BG, CARD_HEAD, CARD_TEXT, CARD_DIM = "0x161616", "&H0066CCFF&", "&H00E8E8E8&", "&H00A0A0A0&"


def shot_card(clip: Path, info: dict, spans: list, shots: list, names: dict, seg: dict, card: Path, width: int, as_found: bool,
              found_shots: int) -> list[list[float]]:
    """The card of one clip: a strip of text over the whole width, then for each shot of the storyboard a row of its
    frames - the first, the middle, the last (five of an upright clip) - and under them what the storyboard asks of it.
    A shot the clip is too short to hold gets its text and no frames. -> the times of the frames, per shot.
    Raises RuntimeError when ffmpeg fails. The text is drawn by the subtitle renderer (as titles are), so it can be
    Chinese; the lines are broken here, by the widths h3lib/titles.py reckons with, and each is placed by itself."""
    import subprocess
    import tempfile
    card = Path(card).resolve()
    card.parent.mkdir(parents=True, exist_ok=True)
    f = 1.0 / (info.get("fps") or 24.0)
    full = 3 * width
    cols = 3 if (info.get("width") or 16) >= (info.get("height") or 9) else 5      # an upright clip: narrower tiles, more of them
    tile_w = full // cols // 2 * 2
    full = tile_w * cols
    size = max(16, width // 22)                       # 21 px for tiles of 480: read at full size, legible at half
    pitch, pad = round(size * 1.4), round(size * 0.6)  # every line is placed by itself: the pitch is this one, whatever the font's
    room = full - 2 * pad

    def block(rows: list[tuple[str, str, str]]) -> list[str]:
        """(colour, label, text) rows -> the lines as the renderer takes them."""
        out = []
        for colour, label, text in rows:
            got = title_lib.fill_lines((f"{label}  " if label else "") + text, room, size)
            for i, ln in enumerate(got):
                ln = title_lib._clean(ln)
                if i == 0 and label:                 # the label in a dimmer tone, the text in its own
                    ln = f"{{\\c{CARD_DIM}}}{ln[:len(label)]}{{\\c{colour}}}{ln[len(label):]}"
                else:
                    ln = f"{{\\c{colour}}}{ln}"
                out.append(ln)
        return out

    dur = spans[-1][1]
    top_rows = [(CARD_HEAD, "", f"{seg.get('id', '?')}  {clip.parent.name}/{clip.name}  -  {dur:.2f} s, {found_shots} shot(s) found in "
                                f"the picture, the storyboard has {len(shots)}"
                                + ("" if as_found else "  -  the cuts found are not the planned ones: the rows below follow the "
                                                       "storyboard's times, and a frame near a planned cut may show the neighbouring shot"))]
    top_rows += [(CARD_TEXT, label, text) for label, text in segment_texts(seg, names)]
    blocks, times = [block(top_rows)], []
    for k, ((t0, t1), shot) in enumerate(zip(spans, shots)):
        number = shot.get("index", k + 1)
        if t1 - t0 < 2 * f:                           # the clip ends before this shot begins
            times.append([])
            rows = [(CARD_HEAD, "", f"shot {number}   not in the clip: it was to begin at {planned_start(shot):.2f} s, the clip is {dur:.2f} s long")]
        else:
            last = max(t0, t1 - 2 * f)
            at = [min(last, t0 + f)] + [t0 + (t1 - t0) * j / (cols - 1) for j in range(1, cols - 1)] + [last]
            times.append([round(x, 3) for x in at])
            rows = [(CARD_HEAD, "", f"shot {number}   {t0:.2f}-{t1:.2f} s   frames at {', '.join(f'{x:.2f}' for x in at)} s")]
        rows += [(CARD_TEXT, label, text) for label, text in shot_texts(shot, names)]
        blocks.append(block(rows))
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        for i, at in enumerate(times):
            for j, x in enumerate(at):
                dest = tmp / f"t{i}_{j}.png"
                if not signals.grab_frame(clip.resolve(), max(0.0, x - 0.25 * f), dest, tile_w):   # a quarter frame early: the frame meant
                    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-sseof", "-1", "-i", str(clip.resolve()), "-vf", f"scale={tile_w}:-2",
                                        "-update", "1", str(dest)], capture_output=True, text=True, encoding="utf-8", errors="replace")
                    if r.returncode != 0 or not dest.exists():
                        raise RuntimeError(f"ffmpeg could not extract a frame at {x:.2f}s from {clip}: {r.stderr.strip()[-300:]}")
        first = next((tmp / f"t{i}_0.png" for i, at in enumerate(times) if at), None)
        tile_h = (int(signals.probe(first)["height"] or 0) if first else 0) or round(tile_w * 9 / 16 / 2) * 2
        heights = [(len(lines) * pitch + 2 * pad + 1) // 2 * 2 for lines in blocks]
        inputs, graph, stack, events, y, n_in = [], [], [], [], 0, 0
        for k, lines in enumerate(blocks):
            at = times[k - 1] if k else []
            if at:                                    # the frames of the shot, the room for its text under them
                for j in range(len(at)):
                    inputs += ["-i", f"t{k - 1}_{j}.png"]
                row = "".join(f"[{n_in + j}:v]" for j in range(len(at)))
                graph.append(f"{row}hstack=inputs={len(at)},pad={full}:{tile_h + heights[k]}:0:0:color={CARD_BG},setsar=1[r{k}]")
                n_in += len(at)
                y += tile_h
            else:                                     # text alone: the strip at the top, or a shot the clip does not hold
                inputs += ["-f", "lavfi", "-i", f"color=c={CARD_BG}:s={full}x{heights[k]}:d=1"]
                graph.append(f"[{n_in}:v]setsar=1[r{k}]")
                n_in += 1
            stack.append(f"[r{k}]")
            events += [f"Dialogue: 0,0:00:00.00,0:00:10.00,T,,0,0,0,,{{\\an7\\pos({pad},{y + pad + i * pitch})}}{ln}" for i, ln in enumerate(lines)]
            y += heights[k]
        (tmp / "card.ass").write_text(
            "[Script Info]\nScriptType: v4.00+\n" + f"PlayResX: {full}\nPlayResY: {y}\n" + "WrapStyle: 2\nScaledBorderAndShadow: yes\n\n"
            "[V4+ Styles]\nFormat: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
            "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
            f"Style: T,{title_lib.default_font()},{size},{CARD_TEXT},&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,0,0,7,0,0,0,1\n\n"
            "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n" + "\n".join(events) + "\n",
            encoding="utf-8")
        graph.append(f"{''.join(stack)}vstack=inputs={len(stack)},subtitles=card.ass[out]")
        r = subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", ";".join(graph), "-map", "[out]", "-frames:v", "1",
                            "-update", "1", str(card)], capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=str(tmp))
        if r.returncode != 0 or not card.exists():
            raise RuntimeError(f"ffmpeg could not build the card: {r.stderr.strip()[-300:]}")
    return times


def cut_sheet(edl_path: Path, out: Path | None, width: int, font) -> None:
    """One row per cut of the edit list: the frame the film leaves a segment on, the frame it enters the next on."""
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    segs = [x for x in edl.get("segments") or [] if x.get("video")]
    if len(segs) < 2:
        sys.exit(f"{edl_path}: fewer than two segments with a clip - there is no cut to show")
    fps = float(edl.get("fps") or 24)

    def clip(seg: dict) -> Path:
        return edl_lib.resolve(edl_path, seg["video"])

    def word(text: str) -> str:                      # stamps are plain words: the filter takes no punctuation
        return re.sub(r"[^A-Za-z0-9]+", " ", str(text)).strip()

    absent = [x["id"] for x in segs if not clip(x).is_file()]
    if absent:
        sys.exit(f"{edl_path}: the clip of {', '.join(absent)} is not on disk - run make_edl.py again, or name the clip with --pick")
    found = look.plan(edl, lambda q: edl_lib.resolve(edl_path, q))
    seams = {(x["a"], x["b"]): x for x in found["seams"]}
    samples, legend = [], []
    for i, (a, b) in enumerate(zip(segs, segs[1:]), 1):
        fa, fb = float(a.get("src_fps") or fps), float(b.get("src_fps") or fps)
        # ffmpeg's seek returns the first frame at or after the time asked for: a quarter frame early lands on the frame meant
        ta, tb = max(0.0, (int(a["out_frame"]) - 1.25) / fa), max(0.0, (int(b["in_frame"]) - 0.25) / fb)
        samples += [(clip(a), ta, f"{word(a['id'])} last"), (clip(b), tb, f"{word(b['id'])} first")]
        seam = seams.get((a["id"], b["id"]))
        if seam:
            what = f"same scene ({a.get('scene')}): " + (f"{b['id']} is {seam['said']}" if seam["said"] else
                                                         "the two clips agree in brightness and tint")
        elif a.get("scene") and a.get("scene") == b.get("scene"):
            what = (f"same scene ({a.get('scene')}), not compared: " +
                    ('"match": false is set on one side' if False in (a.get("match"), b.get("match")) else "a clip could not be read"))
        elif isinstance(a.get("card"), dict) or isinstance(b.get("card"), dict):
            card = b if isinstance(b.get("card"), dict) else a
            how = (card.get("card") or {}).get("background")
            what = (f"{card['id']} is a card (add_titles.py, {how}): "
                    + ("the two pictures should be the same frame, the card's darker" if how == "freeze" and card is b
                       else "a cut to or from a plain card"))
        else:
            what = f"scene changes ({a.get('scene') or '?'} -> {b.get('scene') or '?'})"
        legend.append(f"  row {i}: {a['id']} -> {b['id']}  {what}")
    sheet = (out or edl_path.with_name(edl_path.name.split(".")[0] + "_cuts.png")).resolve()
    w, h = int(edl.get("width") or 1920), int(edl.get("height") or 1080)
    try:
        signals.mixed_sheet(samples, sheet, width, 2, font, height=max(2, round(width * h / w / 2) * 2))
    except RuntimeError as e:
        sys.exit(str(e))
    print(f"{sheet}")
    print(f"  {len(segs) - 1} cut(s), one row each: left = the last frame the film shows of the segment, right = the first frame of the next")
    print("\n".join(legend))
    for sid, why in found["apart"].items():
        print(f"  {sid}: {why}")
    if any(x["said"] for x in found["seams"]) or found["apart"]:
        print("  The numbers describe the whole frame - look at the row before deciding. A real jump is cheapest to cure before the "
              "second pass (another draft of that segment); in the finished film: mix_episode.py --match-scenes "
              "(references/qc-and-assembly.md, section 3)")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("files", nargs="*", help="clips or glob patterns (quote them on Windows)")
    ap.add_argument("--edl", help="an edit list instead of clips: one sheet with the two sides of every cut")
    ap.add_argument("--out", help="with --edl: the sheet to write (default: <edit list name>_cuts.png next to the edit list)")
    ap.add_argument("--freeze-tail", type=float, default=None,
                    help="length of the declared end freeze to leave out, so that \"end\" is the last MOVING frame. Default: 1.0 "
                         "with --episode, on the segments whose last shot has end_hold (the rule make_edl.py, qc_probe.py and "
                         "observe_take.py use); 0 without --episode. Given without --episode it applies to every clip")
    ap.add_argument("--episode", help="storyboard JSON (the segment id is read from each clip's path)")
    ap.add_argument("--max", type=int, default=12, help="frames per sheet")
    ap.add_argument("--cols", type=int, default=4)
    ap.add_argument("--width", type=int, default=480, help="width of one frame in the sheet")
    ap.add_argument("--out-dir", help="for clips: the folder the sheets go to (default: next to each clip)")
    ap.add_argument("--card", action="store_true",
                    help="with --episode: also write <clip>_card.png - one row per shot of the storyboard, three frames of it and "
                         "the storyboard's text under them")
    a = ap.parse_args()
    if a.freeze_tail is None:
        a.freeze_tail = 1.0 if a.episode else 0.0
    if a.card and (a.edl or not a.episode):
        sys.exit("--card puts the storyboard's text under the frames of each shot: it goes with clips and --episode <storyboard>"
                 + (" (an edit list has cuts between clips, not shots: --edl makes the sheet of those)" if a.edl else ""))
    if a.edl:
        if a.files:
            sys.exit("--edl makes the sheet of an edit list's cuts; give clips in a separate run")
        font = signals.find_font()
        if not font:
            print("NOTE: no TrueType font found (set H3_QC_FONT) - the sheet is unstamped, use the legend below")
        cut_sheet(Path(a.edl), Path(a.out) if a.out else None, a.width, font)
        return
    if a.out:                                # it was taken without a word, and the sheet went somewhere else
        sys.exit(f"--out {a.out} names the sheet of an edit list (with --edl). The sheet of a clip is written next to the "
                 f"clip under the clip's name; to collect the sheets in one folder: --out-dir {Path(a.out).parent.as_posix() or '.'}")
    if not a.files:
        sys.exit("give clips (or glob patterns), or --edl <edit list>")

    paths: list[Path] = []
    for pat in a.files:
        hits = sorted(glob.glob(pat, recursive=True)) or ([pat] if Path(pat).exists() else [])
        paths += [Path(h) for h in hits if Path(h).suffix.lower() in VIDEO_EXT]
    paths, skipped = signals.live_takes(paths)
    if skipped:
        print(f"note: {skipped} file(s) skipped: superseded takes in _prev_* folders, and *_trimmed.mp4 copies (extract_tail_frame.py) of takes that are in the list")
    if not paths:
        sys.exit("no clips matched")
    if signals.stale_note(paths):
        print(signals.stale_note(paths))
    used: set[str] = set()
    stems = [x.stem for x in paths]
    segs = {}
    names: dict = {}
    if a.episode:
        from storyboard import read_checked                  # a text where a list of objects belongs: one line, no traceback
        board = read_checked(a.episode)
        segs = {x["id"]: x for x in board["segments"]}
        for kind in ("characters", "scenes", "props"):
            for x in board.get(kind) or []:
                if isinstance(x, dict) and isinstance(x.get("id"), str) and x["id"]:
                    names[x["id"]] = x.get("name") or x["id"]
        if a.card and title_lib.default_font() not in signals.cjk_fonts() and signals.has_cjk(json.dumps(board, ensure_ascii=False)):
            print(f"NOTE: the storyboard has Chinese text (names, lines) and the font the card is drawn with ({title_lib.default_font()}) was "
                  f"not found on this machine: on the card that text may show as empty boxes - the legend printed here has it in full. "
                  f"(Windows: Microsoft YaHei comes with the system; Linux: install fonts-noto-cjk)")
    font = signals.find_font()
    if not font:
        print("NOTE: no TrueType font found (set H3_QC_FONT) - sheets are unstamped, use the legend below")
    told: set[str] = set()
    for p in paths:
        info = signals.probe(p)
        if not info["width"]:
            print(f"skip {p}: no video stream")
            continue
        dur = info["duration"]
        seg = next((segs[t] for t in re.split(r"[^A-Za-z0-9]+", str(p)) if t in segs), None)
        shots = (seg or {}).get("shots") or []
        hold = a.freeze_tail > 0 and (not segs or bool(shots and shots[-1].get("end_hold")))
        usable = max(0.2, dur - a.freeze_tail) if hold else dur
        det = signals.detect_cuts(p, info["fps"], usable if hold else None)
        bf = signals.black_and_freeze(p, usable if hold else None, level=det["level"])
        samples = plan_samples(dur, usable, info["fps"], [c["t"] for c in det["cuts"]], bf["black"], bf["freeze"], a.max,
                               [e["frame"] for e in det["edge_jumps"]], det["frames"])
        dest_dir = Path(a.out_dir) if a.out_dir else p.parent
        name = p.stem
        take_folder = re.fullmatch(r".+_\d+", p.parent.name)             # "<tag>_<seed>": the folder comfy_submit.py makes per take
        if a.out_dir and p.parent.name not in name and (take_folder or stems.count(p.stem) > 1):
            name = f"{p.parent.name}_{name}"                              # "s03_101/ComfyUI_00001_.mp4" -> s03_101_ComfyUI_00001_
        base, k = name, 2
        while name in used:                                               # never overwrite a sheet made in this run
            name, k = f"{base}_{k}", k + 1
        used.add(name)
        sheet = (dest_dir / f"{name}_sheet.png").resolve()
        try:
            signals.stamped_sheet(p, samples, sheet, a.width, a.cols, font)
        except RuntimeError as e:
            sys.exit(str(e))
        print(f"{sheet}")
        planned = f" (the storyboard has {len(shots)})" if shots and len(shots) != len(det["cuts"]) + 1 else ""
        murky = (f"; very dark picture (level {det['level']:.2f}): a cut between two similar shots can be missing from this count"
                 if planned and det["level"] is not None and det["level"] < signals.LEVEL_MIN else "")
        print(f"  {dur:.2f}s, {len(det['cuts']) + 1} shot(s) found{planned}, cuts at {[c['t'] for c in det['cuts']] or 'none'}"
              + (f", black {bf['black']}" if bf["black"] else "") + (f", frozen {bf['freeze']}" if bf["freeze"] else "") + murky)
        print("  " + " | ".join(f"{i + 1}: {t:.2f}s {tag}" for i, (t, tag) in enumerate(samples)))
        if a.card and not seg:
            print(f"  no card: no segment id of {a.episode} is in the path of this clip (a take's folder carries it: takes/<episode>/<segment>/...)")
        if not seg or not shots:
            continue
        spans, as_found = shot_spans(shots, [c["t"] for c in det["cuts"]], dur)
        print("  by shot - what the storyboard asks for, and the frames above that show it ("
              + ("the limits are the cuts found in the picture" if as_found else
                 "the limits are the storyboard's times: the cuts found are not the planned ones, and a frame near a planned cut may "
                 "show the neighbouring shot - qc_probe.py --episode says which cut is missing or too many") + "):")
        again = seg["id"] in told                   # several takes of one segment: its text is printed with the first
        told.add(seg["id"])
        for k, ((t0, t1), shot) in enumerate(zip(spans, shots)):
            inside = [str(i + 1) for i, (x, _tag) in enumerate(samples) if t0 <= x < t1 or (k == len(spans) - 1 and x >= t1)]
            if t1 - t0 < 2.0 / (info["fps"] or 24.0):
                print(f"    shot {shot.get('index', k + 1)}  NOT IN THE CLIP: it was to begin at {planned_start(shot):.2f} s, the clip is {dur:.2f} s long")
            else:
                print(f"    shot {shot.get('index', k + 1)}  {t0:.2f}-{t1:.2f} s  " + (f"frame(s) {', '.join(inside)}" if inside else
                                                                                   "no frame of this sheet (--max allows more)"))
            for label, text in ([] if again else shot_texts(shot, names)):
                print(f"        {label:<12}{text}")
        for label, text in ([] if again else segment_texts(seg, names)):
            print(f"    {label}: {text}")
        if again:
            print(f"    (what the storyboard asks of each shot of {seg['id']}: as printed above, with the first clip of the segment)")
        if a.card:
            card = sheet.with_name(sheet.name[:-len("_sheet.png")] + "_card.png")
            try:
                shot_card(p, info, spans, shots, names, seg, card, a.width, as_found, len(det["cuts"]) + 1)
            except RuntimeError as e:
                sys.exit(str(e))
            print(f"  card: {card}")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
