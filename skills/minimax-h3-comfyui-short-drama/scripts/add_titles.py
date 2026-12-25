#!/usr/bin/env python3
"""Put words on the film that nobody speaks: the title over the opening, a caption over a segment, a card.

    python add_titles.py edit/ep01.edl.json --title "霜刃" --sub "第 1 集"          the title, over the opening shot
    python add_titles.py edit/ep01.edl.json --caption s04 "三年后"                 a caption over the start of s04
    python add_titles.py edit/ep01.edl.json --end-card "未完待续"                  two seconds after the last picture
    python add_titles.py edit/ep01.edl.json --card-after s03 "三年后"              a card between s03 and s04
    python add_titles.py edit/ep01.edl.json --list                                what the edit list holds, with times
    python add_titles.py edit/ep01.edl.json --remove 2                            by the number --list shows
    python add_titles.py edit/ep01.edl.json --preview logs/titles                 one picture per title, to look at

Several of them fit into one run. Each is written into the edit list - the texts under "titles", a card as one more
entry of "segments" whose clip this script makes (cards/<name of the edit list>_<card>.mp4: black, or with
--background freeze the last frame of the segment before it, held) - and mix_episode.py draws them into every film
made from that edit list, with or without --ass. They are not subtitles: the .srt does not carry them.

    --title     shows from 0.6 s to 3.0 s of the film (--time 0.6,3.0), at the top; --sub is a smaller second line.
                There is no card before the first shot: the first seconds stay the picture's.
    --caption   shows for the first 2 s of that segment (--time 0,2), in the middle of the frame; it follows the
                segment when the cut changes
    --end-card, --card-after   add picture time: --seconds (default 2). The sound of the shot before it runs out under
                the card by that shot's L-cut, and the music of the edit list plays through it
    --pos       top | center | bottom, for the texts added in this run
    --font      the font of all titles of this edit list (default: the one the subtitles use on this system)

Running an option again replaces what it made before (one title, one caption per segment, one end card, one card
after a segment) - it does not add a second one. The texts can also be edited in the edit list by hand; make_edl.py
keeps them, and the cards, when the entries are built again.

After a card was added, removed or changed in length the cut is another one: run retime_subtitles.py again (the lines
after the card moved), then mix_episode.py. After a change of texts alone: mix_episode.py.

Needs ffmpeg and ffprobe on PATH for cards and --preview. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import edl as edl_lib  # noqa: E402
import titles as title_lib  # noqa: E402
from guard import quoted, run as _guarded  # noqa: E402   a wrong path or a broken file ends in one line, not in a traceback


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()


def die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def ffmpeg(args: list[str], what: str, cwd=None) -> None:
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", *args], capture_output=True, text=True, encoding="utf-8",
                       errors="replace", cwd=cwd)
    if r.returncode != 0:
        die(f"ffmpeg failed while {what}: {r.stderr.strip()[-400:]}", 3)


def pair(text: str, what: str) -> tuple[float, float]:
    try:
        a, b = (float(x) for x in text.split(","))
    except ValueError:
        die(f"{what} takes two numbers of seconds, START,END (e.g. 0.6,3.0) - got {text}")
    if b - a < 0.2:
        die(f"{what} {text}: the end has to be at least 0.2 s after the start")
    return a, b


def card_clip(dest: Path, seconds: float, fps: float, size: tuple[int, int], frozen: tuple[Path, int] | None, dim: float) -> int:
    """Make the clip of a card: `seconds` of black at `size`, or of one frame of another clip (`frozen` = that clip
    and the number of the frame), darkened by `dim`. Returns its frame count."""
    frames = max(1, int(round(seconds * fps)))
    dest.parent.mkdir(parents=True, exist_ok=True)
    enc = ["-frames:v", str(frames), "-r", f"{fps:g}", "-an", "-c:v", "libx264", "-crf", "12", "-preset", "medium", "-pix_fmt", "yuv420p",
           "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709", "-video_track_timescale", "24000", str(dest)]
    if frozen is None:
        ffmpeg(["-f", "lavfi", "-i", f"color=c=black:size={size[0]}x{size[1]}:rate={fps:g}", *enc], f"making the card {dest}")
        return frames
    clip, number = frozen
    keep = max(0.0, min(1.0, 1.0 - dim))
    look = f"format=yuv420p,lutyuv=y=16+(val-16)*{keep:g}:u=128+(val-128)*{keep:g}:v=128+(val-128)*{keep:g}" if dim > 0 else "format=yuv420p"
    # The frame never leaves the clip's own Y'CbCr. Through a picture file (PNG) it went to RGB by the clip's colour tags
    # and came back by the matrix of an untagged picture: for a clip tagged BT.709 the card was not the frame it holds.
    with tempfile.TemporaryDirectory() as td:
        made = Path(td) / "card.mp4"
        ffmpeg(["-i", str(clip), "-vf", f"select=eq(n\\,{number}),setpts=PTS-STARTPTS,tpad=stop_mode=clone:stop={max(0, frames - 1)},{look}",
                *enc[:-1], str(made)], f"making the card {dest} from frame {number} of {clip}")
        got = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames", "-show_entries", "stream=nb_read_frames",
                              "-of", "csv=p=0", str(made)], capture_output=True, text=True).stdout.strip() if made.is_file() else ""
        if not got.isdigit() or int(got) == 0:
            die(f"{clip} has no frame {number}: the edit list's out_frame of that entry does not fit the clip (was the clip replaced? "
                f"run make_edl.py again)", 2)
        shutil.move(str(made), str(dest))
    return frames


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("Several of them"):])
    ap.add_argument("edl")
    ap.add_argument("--title", metavar="TEXT", help="the title of the film, over the opening shot")
    ap.add_argument("--sub", metavar="TEXT", help="a smaller second line under --title (e.g. 第 1 集)")
    ap.add_argument("--caption", nargs=2, action="append", metavar=("SEGMENT", "TEXT"), default=[],
                    help="a caption over the start of this segment; may be given several times")
    ap.add_argument("--end-card", metavar="TEXT", help="a card after the last picture")
    ap.add_argument("--card-after", nargs=2, action="append", metavar=("SEGMENT", "TEXT"), default=[],
                    help="a card between this segment and the next; may be given several times")
    ap.add_argument("--time", metavar="START,END", help="when the --title shows, in seconds from the start of the film, or when "
                                                        "the --caption(s) of this run show, in seconds from the start of their "
                                                        "segment (default 0.6,3.0 for the title, 0,2 for a caption). One of the "
                                                        "two per run: with --title and --caption together it is refused")
    ap.add_argument("--seconds", type=float, default=2.0, help="length of a card (default %(default)s)")
    ap.add_argument("--background", choices=["black", "freeze"], default="black",
                    help="what a card shows behind its text: black, or the last frame of the segment before it, held")
    ap.add_argument("--dim", type=float, default=0.45,
                    help="with --background freeze: how much darker the held frame is, 0..1 (default %(default)s; 0 = as it is)")
    ap.add_argument("--pos", choices=title_lib.POSITIONS, help="where the texts added in this run sit (default: title top, caption and card center)")
    ap.add_argument("--font", help="the font of all titles of this edit list (stored in it)")
    ap.add_argument("--list", action="store_true", help="print the titles and cards of the edit list and stop")
    ap.add_argument("--remove", type=int, nargs="+", metavar="N", help="remove these titles, by the number --list shows")
    ap.add_argument("--preview", metavar="FOLDER", help="write one picture per title (the frame in the middle of its time, with the text)")
    ap.add_argument("--dry-run", action="store_true", help="say what would be written and stop")
    a = ap.parse_args()

    edl_path = Path(a.edl)
    try:
        edl = json.loads(edl_path.read_text(encoding="utf-8"))
        segments = edl["segments"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        die(f"cannot read the edit list {edl_path}: {e}")
    # an edit list, not a storyboard (both have "segments"): asked before anything is written - a card's clip is
    # made first, and would be left behind
    kind = " (a storyboard has \"segments\" too - the edit list is the file make_edl.py writes, edit/<episode>.edl.json)"
    if not isinstance(segments, list) or not segments:
        die(f"{edl_path} is not an edit list: it has no entries" + kind)
    odd = next((s for s in segments if not isinstance(s, dict) or "in_frame" not in s or "out_frame" not in s), None)
    if odd is not None:
        die(f"{edl_path} is not an edit list: its entry {odd.get('id') if isinstance(odd, dict) else repr(odd)[:40]} has no "
            f"in_frame / out_frame" + kind)
    edl_lib.timeline(edl)                                     # an entry cut to nothing is said now, in one line (the guard)
    fps = float(edl.get("fps", 24))
    W, H = int(edl.get("width", 1920)), int(edl.get("height", 1080))
    name = edl_lib.list_name(edl_path)
    adding = bool(a.title or a.caption or a.end_card or a.card_after or a.remove or a.font)
    if a.sub and not a.title:
        die("--sub is the second line of --title: give both")
    if not 0.5 <= a.seconds <= 20:
        die(f"--seconds {a.seconds:g}: a card is between 0.5 and 20 seconds long")
    if not 0 <= a.dim < 1:
        die(f"--dim {a.dim:g}: a number from 0 (the frame as it is) to below 1")
    cards_wanted = bool(a.end_card or a.card_after)
    if (cards_wanted or a.preview) and not a.dry_run and not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        die("ffmpeg / ffprobe not found on PATH (needed for cards and --preview)", 3)

    titles = title_lib.listed(edl)
    said: list[str] = []
    cut_changed = False

    def real_ids() -> list[str]:
        return [str(s.get("id")) for s in segments if not title_lib.is_card(s)]

    def need_segment(sid: str, option: str) -> None:
        if sid not in real_ids():
            die(f"{option} names {sid}, which is not a segment of {edl_path} ({', '.join(real_ids())})")

    def drop_card(cid: str) -> None:
        nonlocal cut_changed
        for s in list(segments):
            if str(s.get("id")) == cid and title_lib.is_card(s):
                segments.remove(s)
                cut_changed = True

    # ---- remove -------------------------------------------------------------------------------------------------
    for n in sorted(set(a.remove or []), reverse=True):
        if not 1 <= n <= len(titles):
            die(f"--remove {n}: the edit list has {len(titles)} title(s) - see --list")
        gone = titles.pop(n - 1)
        card = next((s for s in segments if str(s.get("id")) == str(gone.get("at")) and title_lib.is_card(s)), None)
        if card is not None:
            drop_card(str(card["id"]))
            said.append(f"removed the card \"{gone.get('text')}\" and its entry {card['id']} ({card.get('video')} stays on disk; it can be deleted)")
        else:
            said.append(f"removed title {n} (\"{gone.get('text')}\")")

    # ---- the title -----------------------------------------------------------------------------------------------
    if a.time and a.title and a.caption:
        # a title counts from the start of the film, a caption from the start of its segment: one --time cannot be both,
        # and giving it to the title alone left the caption at 0 to 2 s without a word
        die("--time with --title and --caption in one run: it is the time of one of them. Run it once for the title "
            "(--title ... --time START,END, in seconds of the film) and once for the caption (--caption SEGMENT TEXT "
            "--time START,END, in seconds from the start of that segment); a run without --time gives each its usual "
            "time (title 0.6 to 3 s, caption 0 to 2 s)")
    placed = f", placed at the {a.pos}" if a.pos else ""       # --pos is for every text of the run: say it on each
    if a.title:
        s0, s1 = pair(a.time, "--time") if a.time else (0.6, 3.0)
        new = {"kind": "title", "text": a.title, **({"sub": a.sub} if a.sub else {}), "at": "start", "start": s0, "end": s1,
               **({"pos": a.pos} if a.pos else {})}
        had = [t for t in titles if t.get("kind") == "title"]
        for t in had:
            titles.remove(t)
        titles.insert(0, new)
        said.append((f"the title \"{a.title}\"" + (f" / \"{a.sub}\"" if a.sub else "") + f" shows from {s0:g} to {s1:g} s of the film{placed}")
                    + (f" (it replaces \"{had[0].get('text')}\")" if had else ""))

    # ---- captions ------------------------------------------------------------------------------------------------
    for sid, text in a.caption:
        need_segment(sid, "--caption")
        s0, s1 = pair(a.time, "--time") if a.time else (0.0, 2.0)
        new = {"kind": "caption", "text": text, "at": sid, "start": s0, "end": s1, **({"pos": a.pos} if a.pos else {})}
        had = [t for t in titles if t.get("kind") == "caption" and str(t.get("at")) == sid]
        for t in had:
            titles.remove(t)
        titles.append(new)
        entry = next(s for s in segments if str(s.get("id")) == sid)
        long = edl_lib.seg_times(entry, fps)["frames"] / fps          # a caption ends with its entry
        said.append(f"the caption \"{text}\" shows from {s0:g} to {min(s1, long):g} s of {sid}{placed}"
                    + (f" ({sid} is {long:g} s long: a caption ends with its entry - asked for was {s1:g} s)" if s1 > long + 1e-6 else "")
                    + (f" (it replaces \"{had[0].get('text')}\")" if had else ""))

    # ---- cards ---------------------------------------------------------------------------------------------------
    wanted = [("card_end", real_ids()[-1] if real_ids() else None, a.end_card)] if a.end_card else []
    for sid, text in a.card_after:
        need_segment(sid, "--card-after")
        if real_ids() and sid == real_ids()[-1]:
            die(f"--card-after {sid}: {sid} is the last segment - a card after it is the end card: --end-card \"{text}\"")
        wanted.append((f"card_after_{sid}", sid, text))
    for cid, after, text in wanted:
        if after is None:
            die(f"{edl_path} has no segment yet: a card needs a film to stand in")
        before = next(s for s in reversed(segments) if str(s.get("id")) == after and not title_lib.is_card(s))
        dest = Path("cards") / f"{name}_{cid}.mp4"
        frozen = None
        try:                                                 # the size of the clip before it: the film stays of one size
            size = tuple(int(x) for x in str(before.get("src_size") or "").lower().split("x"))  # type: ignore[assignment]
            assert len(size) == 2 and min(size) > 0
        except (ValueError, AssertionError):
            if a.background == "freeze":
                die(f"--background freeze: the entry of {after} does not say the size of its clip (\"src_size\") - run make_edl.py again", 2)
            size = (W, H)
        if a.background == "freeze":
            clip = edl_lib.resolve(edl_path, before["video"])
            if not Path(clip).is_file():
                die(f"--background freeze: the clip of {after} is not on disk ({before['video']})", 2)
            frozen = (Path(clip), int(before["out_frame"]) - 1)
        frames = max(1, int(round(a.seconds * fps)))
        entry = {"id": cid,
                 "card": {"text": text, "seconds": round(frames / fps, 4), "background": a.background, "after": after,
                          **({"dim": a.dim, "frame_of": {"clip_sha": before.get("clip_sha"), "frame": int(before["out_frame"]) - 1}}
                             if a.background == "freeze" else {})},
                 "video": dest.as_posix(), "clip_sha": "", "frames_total": frames, "src_fps": fps,
                 "src_size": f"{size[0]}x{size[1]}", "in_frame": 0, "out_frame": frames,
                 "audio": None, "nondialogue": None, "l_cut": 0.0, "j_cut": 0.0, "scene": None, "lines": []}
        if a.background == "freeze":                         # framed like the shot it holds
            entry.update({k: before[k] for k in ("focus_x", "focus_y") if before.get(k) is not None})
        had_entry = next((s for s in segments if str(s.get("id")) == cid and title_lib.is_card(s)), None)
        if not a.dry_run:
            card_clip(dest, a.seconds, fps, size, frozen, a.dim if a.background == "freeze" else 0.0)
            entry["clip_sha"] = edl_lib.clip_sha(dest)
        if had_entry is not None:
            if had_entry.get("frames_total") != frames:
                cut_changed = True
            segments[segments.index(had_entry)] = entry
        else:
            segments.insert(segments.index(before) + 1, entry)
            cut_changed = True
        for t in [t for t in titles if str(t.get("at")) == cid]:
            titles.remove(t)
        length = frames / fps
        titles.append({"kind": "card", "text": text, "at": cid, "start": round(min(0.25, length / 4), 3),
                       "end": round(length - min(0.15, length / 8), 3), **({"pos": a.pos} if a.pos else {})})
        said.append(f"the card \"{text}\" ({length:g} s, {a.background}) stands after {after}: entry {cid}, clip {dest.as_posix()}{placed}"
                    + (" - it replaces the card that was there" if had_entry is not None else ""))

    if a.font:
        edl["title_style"] = {**title_lib.style(edl), "font": a.font}
        said.append(f"the titles of this edit list are set in {a.font}")
    import signals
    words = "".join(str(t_.get("text") or "") + str(t_.get("sub") or "") for t_ in titles)
    asked = title_lib.style(edl).get("font")
    font_note = signals.subtitle_font_note(str(asked), signals.has_cjk(words), "title") if asked and titles else None
    if titles or "titles" in edl:
        edl["titles"] = titles

    # ---- what the film will show -----------------------------------------------------------------------------------
    _fps, plan, total_frames = edl_lib.timeline(edl)
    items, problems = title_lib.resolve(edl, plan, fps, total_frames)
    font = title_lib.style(edl).get("font") or title_lib.default_font()
    if a.list or not adding:
        cards = [p for p in plan if title_lib.is_card(p["seg"])]
        print(f"{edl_path}: {len(titles)} title(s), {len(cards)} card(s); film {total_frames / fps:.3f} s, {W}x{H}, font {font}")
        for n, t in enumerate(titles, 1):
            text = " ".join(str(t.get("text") or "").split())
            hit = next((line for it, line in zip(items, title_lib.describe(items))
                        if it["text"] == text and it["at"] == str(t.get("at") or "start")), None)
            print(f"  {n:>2}  " + (hit or f"{t.get('kind', '?'):<7} NOT SHOWN  \"{text}\"  (at {t.get('at')})"))
        for p in cards:
            print(f"  card  {p['start_s']:7.3f}s - {p['start_s'] + p['dur_s']:7.3f}s  {p['id']}  {p['seg'].get('video')}"
                  + ("" if Path(edl_lib.resolve(edl_path, p["seg"].get("video") or "")).is_file() else "  <- NOT ON DISK: add the card again"))
    for w in problems:
        print(f"WARN  {w}")
    if font_note:                                # the film would be set in some other font, and nobody would be told
        print(f"WARN  {font_note}")
    for t in items:                                          # a line too long for the frame is broken - say so once
        main, sub = title_lib.rows(t, W, H)
        if main > 1:
            print(f"note  \"{t['text'][:24]}\" does not fit on one line of a {t['kind']} in a {W}x{H} frame - it is drawn on "
                  f"{main} lines, broken " + ("between words" if " " in t["text"] else "between characters")
                  + " (see it: --preview <folder>)")
        if sub > 1:
            print(f"note  the second line \"{t['sub'][:24]}\" does not fit on one line of a {W}x{H} frame either - it is drawn "
                  f"on {sub} lines (see it: --preview <folder>); a shorter one reads better")

    if a.preview:
        out = Path(a.preview)
        out.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory() as td:
            for n, t in enumerate(items, 1):
                mid = (t["start"] + t["end"]) / 2
                p = next((q for q in plan if q["start_s"] <= mid < q["start_s"] + q["dur_s"]), plan[-1])
                clip = edl_lib.resolve(edl_path, p["seg"]["video"])
                if not Path(clip).is_file():
                    print(f"WARN  no picture for title {n}: the clip of {p['id']} is not on disk ({p['seg']['video']})")
                    continue
                number = int(p["seg"]["in_frame"]) + int(round((mid - p["start_s"]) * float(p["seg"].get("src_fps") or fps)))
                number = min(max(number, int(p["seg"]["in_frame"])), int(p["seg"]["out_frame"]) - 1)
                title_lib.write_ass(Path(td) / "one.ass", [dict(t, start=0.0, end=10.0)], W, H, font, fade=False)
                dest = (out / f"{name}_title{n:02d}.png").resolve()
                ffmpeg(["-i", str(Path(clip).resolve()), "-vf",
                        f"select=eq(n\\,{number}),scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H},"
                        f"setpts=PTS-STARTPTS,subtitles=one.ass", "-frames:v", "1", str(dest)], f"drawing title {n}", cwd=td)
                print(f"preview  {out / dest.name}  (title {n} at {mid:.2f} s; the crop is the middle of the clip - the mix follows focus_x / focus_y)")

    if not adding:
        return
    for line in said:
        print(line)
    if a.dry_run:
        print("dry run: nothing was written")
        return
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    here = Path(__file__).resolve().parent
    record = (edl.get("subtitles") or {}).get("files") or [] if isinstance(edl.get("subtitles"), dict) else []
    nxt = []
    if cut_changed and record:
        prefix, option = edl_lib.retime_options(edl, None, edl_path)   # the files of the last retime run, written the way they were
        nxt.append(f"python {quoted(here / 'retime_subtitles.py')} {quoted(edl_path)} --out {quoted(prefix)}{option}   (the cut has "
                   f"another length now: the lines are timed again. A second set of subtitle files - another --out prefix - "
                   f"needs its own run; project_status.py names a film whose subtitles are of the old cut)")
    nxt.append(f"python {quoted(here / 'mix_episode.py')} {quoted(edl_path)} --out <the film>" + (" --ass <the subtitles>" if record else "")
               + "   (the titles are drawn by the mix)")
    print(f"wrote {edl_path}: {len(titles)} title(s), {sum(1 for s in segments if title_lib.is_card(s))} card(s); "
          f"film {total_frames / fps:.3f} s. See them before a long mix: --preview <folder>. Then:")
    for line in nxt:
        print(f"  {line}")


if __name__ == "__main__":
    _guarded(main)
