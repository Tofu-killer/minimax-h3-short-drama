#!/usr/bin/env python3
"""EDL -> an editable 剪映 (JianYing) / CapCut draft: same cuts as the automatic mix, ready for manual polish.

    python export_capcut_draft.py edit/ep01.edl.json --drafts "D:/JianyingPro Drafts"
    python export_capcut_draft.py edit/ep01.edl.json --drafts "D:/JianyingPro Drafts" ^
        --report final/ep01.mix.report.json --mix final/ep01.mix.wav

The drafts folder is the one shown in 剪映 under 全局设置 -> 草稿位置. After the script ran, leave and re-enter
the draft list (or restart 剪映) to see the new draft. Media is referenced by absolute path, not copied:
run this on the machine that holds the clips, and do not move them afterwards.

Tracks written:
  picture      one segment per EDL segment, cut on the same frames mix_episode.py uses. A clip that plays its
               own sound keeps it ATTACHED (it follows the clip when you trim or reorder), at the per-take gain
               mix_episode.py chose when --report is given. A clip that is another shape than the canvas (a 16:9
               clip in a 9:16 edit list, or 1920x1088 on 1920x1080) is enlarged until it fills the canvas and moved
               by the entry's focus_x / focus_y - what mix_episode.py --fit cover does by cropping. --fit contain
               (or a mix report that says the film was made that way) leaves it whole, with bars.
  dialogue_a/b separate dialogue stems named in the EDL, alternating over two tracks so L-cut tails can overlap;
               the picture's own sound is muted for those segments.
  recorded_lines  the recordings of lines spoken again (`lines[].audio`), each where the mix puts it, at the level
               the mix gave it (--report; without the report: from the start of the line, at its own level). The
               clip's own sound is taken down under each with volume keyframes, as the mix does.
  effects      non-dialogue stems named in the EDL.
  music        the EDL score, 8 dB under its mix level: 剪映 has no sidechain ducking, so this static level
               stands in for it - ride it by hand where there is no speech.
  subtitle     one text segment per timed line; the text is the edit list's line, the times come from
               retime_subtitles.py, the place is the one the list's own .ass has (the bottom margin of a 9:16
               list is a quarter of the frame, not the 6 % of a landscape one).
  master_mix   (--mix) the mastered mix from mix_episode.py as a MUTED reference track. If you did not move
               any cut, un-mute it and mute everything else to get exactly the automatic master.

--overwrite replaces a draft of the same name. The new draft is built beside the old one first and takes its
place only when it is complete: a clip that is missing, or anything else that fails, leaves the old draft as it was.

Needs: pip install pyJianYingDraft   (or pycapcut for the international CapCut with --international).
Generating drafts works with current 剪映 versions; this script was verified by inspecting the draft JSON it
writes - opening it in your 剪映 version is the first thing to check. That goes above all for what was written
from the library's description alone: the enlargement of a clip of another shape (剪映 shows a clip at 100 %
fitted INTO the canvas; a 16:9 clip fills a 9:16 canvas at 316 %), the place of the subtitles, and the volume
keyframes under a recorded line.
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
import shutil
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import edl as edl_lib  # noqa: E402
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

STATIC_DUCK_DB = -8.0
MUTE_IN, MUTE_OUT = 0.06, 0.10      # the ramps mix_episode.py uses when the clip's sound gives way to a recording


def fill(cw: int, ch: int, w: int, h: int, fx: float | None, fy: float | None) -> tuple[float, float, float]:
    """A clip of cw x ch on a canvas of w x h, shown the way mix_episode.py --fit cover crops it: (scale, x, y).
    scale 1.0 is the clip fitted INTO the canvas (how the editor shows it at 100 %); x / y move its centre, in half
    canvas widths (right is positive) and half canvas heights (up is positive). fx / fy are the entry's focus_x /
    focus_y: which part of the wider or taller clip stays (0 = left or top, 0.5 = the middle)."""
    a, b = w / cw, h / ch
    big = max(a, b)
    iw, ih = cw * big, ch * big                              # the clip once it covers the canvas, in canvas pixels
    fx, fy = 0.5 if fx is None else float(fx), 0.5 if fy is None else float(fy)
    return big / min(a, b), (iw / w - 1.0) * (1.0 - 2.0 * fx), (ih / h - 1.0) * (2.0 * fy - 1.0)


def subtitle_place(edl: dict, edl_path: Path, w: int, h: int, bilingual: bool) -> tuple[dict, str]:
    """Where this list's subtitles sit: ({"x", "y", "width"}, the file it was read from or ''). Read from the .ass
    retime_subtitles.py wrote for this list (type size and margins of its `Zh` style, when the file is laid out for
    this frame size), else from the layout that script uses for a frame of this shape. x / y are the centre of the
    text in half canvas widths / heights, width the share of the canvas width one line may take."""
    found = None
    for f in (edl.get("subtitles") or {}).get("files") or []:
        if not str(f).lower().endswith(".ass"):
            continue
        try:
            text = edl_lib.resolve(edl_path, f).read_text(encoding="utf-8-sig")
        except OSError:
            continue
        res, rows = {}, {}
        for ln in text.splitlines():
            if ln.startswith("PlayRes") and ":" in ln:
                res[ln.split(":", 1)[0].strip()] = ln.split(":", 1)[1].strip()
            elif ln.startswith("Style:"):
                cells = [c.strip() for c in ln.split(":", 1)[1].split(",")]
                rows[cells[0]] = cells
        zh = rows.get("Zh")
        try:
            if zh and len(zh) >= 22 and (int(res.get("PlayResX", 0)), int(res.get("PlayResY", 0))) == (w, h):
                low = int(rows["En"][21]) if bilingual and "En" in rows else int(zh[21])
                found = ({"zh": int(float(zh[2])), "left": int(zh[19]), "right": int(zh[20]), "low": low, "high": int(zh[21])}, str(f))
                break
        except (ValueError, IndexError):
            continue
    if not found:
        import retime_subtitles                              # the same numbers the .ass would get
        lay = retime_subtitles.layout(w, h, bilingual)
        found = ({"zh": lay["zh"], "left": lay["left"], "right": lay["right"], "low": lay["mv_en"] if bilingual else lay["mv_zh"],
                  "high": lay["mv_zh"]}, "")
    lay, src = found
    # the .ass sets the BOTTOM of the line above the frame's bottom edge; a text segment is placed by its centre
    centre = lay["low"] + (lay["high"] - lay["low"]) / 2.0 + 0.95 * lay["zh"]
    return ({"x": round((lay["left"] - lay["right"]) / w, 3), "y": round(-1.0 + centre / (h / 2.0), 2),
             "width": round(min(1.0, max(0.3, (w - lay["left"] - lay["right"]) / w)), 3)}, src)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("edl")
    ap.add_argument("--drafts", required=True, help="剪映 / CapCut drafts folder (must exist)")
    ap.add_argument("--name", help="draft name (default: EDL name)")
    ap.add_argument("--report", help="mix_episode.py report (*.mix.report.json): use its per-take gains, the places and "
                                     "levels of recorded lines, and the way the film fits clips of another shape")
    ap.add_argument("--mix", help="mastered mix wav to add as a muted reference track")
    ap.add_argument("--fit", choices=("cover", "contain"),
                    help="a clip that is another shape than the canvas: cover = enlarged until it fills the canvas (what "
                         "mix_episode.py does unless told otherwise), contain = left whole, with bars. Default: what the "
                         "mix report says the film was made with, else cover")
    ap.add_argument("--no-subtitles", action="store_true")
    ap.add_argument("--bilingual", action="store_true", help="append each line's `en` text as a second row")
    ap.add_argument("--international", action="store_true", help="write a CapCut (international) draft with pycapcut")
    ap.add_argument("--overwrite", action="store_true",
                    help="replace an existing draft of the same name (the old one stays until the new one is complete)")
    a = ap.parse_args()

    mod = "pycapcut" if a.international else "pyJianYingDraft"
    try:
        lib = importlib.import_module(mod)
    except ImportError:
        sys.exit(f"{mod} is not installed: pip install {mod}")
    edl_path = Path(a.edl)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    fps, plan, total_frames = edl_lib.timeline(edl)
    title_items, _title_notes = title_lib.resolve(edl, plan, fps, total_frames)
    if abs(fps - round(fps)) > 1e-6:
        print(f"NOTE: timeline is {fps:g} fps; the draft is created at {round(fps)} fps (剪映 drafts take whole numbers)")
    drafts = Path(a.drafts)
    if not drafts.is_dir():
        sys.exit(f"drafts folder not found: {drafts}\n(in 剪映: 全局设置 -> 草稿位置)")
    name = a.name or edl.get("name") or edl_path.stem
    W, H = int(edl.get("width", 1920)), int(edl.get("height", 1080))
    gains, rep = {}, None
    if a.report:
        rep = json.loads(Path(a.report).read_text(encoding="utf-8"))
        gains = {s["id"]: float(s.get("gain_db") or 0.0) for s in rep.get("segments", [])}
    fit = a.fit or (rep or {}).get("fit") or "cover"
    copied = edl_lib.borrowed_name(edl, edl_path)

    SEC = lib.SEC

    def us(frames: int) -> int:                       # timeline frames -> microseconds, from the frame count
        return int(round(frames * SEC / fps))

    def absolute(p) -> str:
        return str(edl_lib.resolve(edl_path, p).resolve())

    def lin(db: float) -> float:
        return round(10 ** (db / 20.0), 4)

    existed = (drafts / name).exists()
    if existed and not a.overwrite:
        sys.exit(f"a draft named {name!r} already exists in {drafts} - pass --overwrite to replace it, or --name for another name"
                 + (f"\n({copied})" if copied and not a.name else ""))

    # ---- everything the draft will point at, looked at BEFORE anything in the drafts folder is touched ----------
    recorded = edl_lib.recorded_lines(plan, rep)
    music = edl.get("music")
    wanted = [(p["id"], "clip", p["seg"]["video"]) for p in plan]
    wanted += [(p["id"], "dialogue stem", p["seg"]["audio"]) for p in plan if p["seg"].get("audio") not in (None, "native")]
    wanted += [(p["id"], "effects stem", p["seg"]["nondialogue"]) for p in plan if p["seg"].get("nondialogue")]
    wanted += [(r["id"], "recorded line", r["file"]) for r in recorded]
    wanted += [("music", "score", music["file"])] if music else []
    gone = [f"{sid}: {what} {f}" for sid, what, f in wanted if not Path(absolute(f)).is_file()]
    if a.mix and not Path(a.mix).is_file():
        gone.append(f"--mix {a.mix}")
    if gone:
        print(f"cannot build the draft - {len(gone)} file(s) the edit list names are not on disk:", file=sys.stderr)
        for g in gone[:20]:
            print(f"  {g}", file=sys.stderr)
        print("nothing was written" + (f"; the draft {name!r} that is there was not touched" if existed else ""), file=sys.stderr)
        sys.exit(2)

    # ---- built under a name of its own, beside the draft it may replace ------------------------------------------
    building = f"{name}.building-{os.getpid()}"
    shutil.rmtree(drafts / building, ignore_errors=True)
    script = lib.DraftFolder(str(drafts)).create_draft(building, W, H, fps=int(round(fps)), allow_replace=False)
    notes: list[str] = []
    said: dict = {"filled": [], "focused": [], "barred": [], "unknown_shape": [], "recorded": [], "muted": [], "unmuted": [],
                             "titles": [], "title_tracks": [], "titles_left": [], "cut_away": []}
    total_us_plan = int(round(total_frames / fps * SEC))

    # Texts that show at the same time (a title over the opening and a caption on the first segment) cannot share a
    # track: each goes on the first track where it is free, so none is shortened or left out to make room.
    title_rows: list[tuple[int, int, dict, int]] = []
    ends: list[int] = []
    for t in sorted(title_items, key=lambda t: (t["start"], t["end"])):
        st, en = int(round(t["start"] * SEC)), min(int(round(t["end"] * SEC)), total_us_plan)
        if en - st < 100_000:                         # under a tenth of a second: the editor shows nothing of it
            said["titles_left"].append(t)
            continue
        lane = next((i for i, e in enumerate(ends) if e <= st), len(ends))
        if lane == len(ends):
            ends.append(en)
        else:
            ends[lane] = en
        title_rows.append((st, en, t, lane))
    title_tracks = ["titles" if i == 0 else f"titles_{i + 1}" for i in range(len(ends))]

    def add_track(kind: str, track: str, mute: bool = False) -> None:
        ttype = getattr(lib.TrackType, kind)
        if hasattr(script, "append_track"):           # pyJianYingDraft >= 0.3
            script.append_track(lib.TrackSpec(ttype, track, mute=mute))
        else:                                         # pycapcut / older pyJianYingDraft
            script.add_track(ttype, track, mute=mute)

    def material(kind: str, path: str):
        """The library reads a file's length rounded to the millisecond; asking for the true length (frames
        counted exactly) can exceed that by a fraction of a millisecond and is refused. So every source range
        is clipped to the length the library reports."""
        cls = getattr(lib, kind + "Material", None)
        return cls(path) if cls else path

    def clip_source(mat, start: int, want: int) -> int:
        have = getattr(mat, "duration", None)
        if have is None:
            return want
        return max(1, min(want, int(have) - start))

    def shape(mat, path: str) -> tuple[int, int]:
        cw, ch = getattr(mat, "width", None), getattr(mat, "height", None)
        if not cw or not ch:                          # a library that does not read the picture size: ask ffprobe
            try:
                import signals
                info = signals.probe(Path(path))
                cw, ch = info.get("width"), info.get("height")
            except Exception:  # noqa: BLE001 - no ffprobe: the clip is placed as the editor places it
                cw = ch = None
        return int(cw or 0), int(ch or 0)

    def give_way(seg, level: float, length_us: int, spans: list, video: bool) -> None:
        """Volume keyframes on one segment: its own sound at `level`, down to nothing over each span (seconds from
        the segment's start), with the ramps of the mix. Keyframe values are volumes (1.0 = the file's own level)."""
        pts: dict[int, float] = {0: level, length_us: level}
        silences: list[list[float]] = []
        for w0, w1 in sorted(spans):
            # two lines so close that one's ramp up would cross the other's ramp down: one silence, as in the mix (there the
            # two envelopes multiply). Written apart, the "back at level" point of the first falls inside the second.
            if silences and w0 - MUTE_IN <= silences[-1][1] + MUTE_OUT:
                silences[-1][1] = max(silences[-1][1], w1)
            else:
                silences.append([w0, w1])
        for w0, w1 in silences:
            for sec, val in ((w0 - MUTE_IN, level), (w0, 0.0), (w1, 0.0), (w1 + MUTE_OUT, level)):
                at = min(length_us, max(0, int(round(sec * SEC))))
                pts[at] = min(pts.get(at, val), val)
        for at in sorted(pts):
            if video:
                seg.add_keyframe(lib.KeyframeProperty.volume, at, pts[at])
            else:
                seg.add_keyframe(at, pts[at])

    def build() -> tuple[int, int, dict | None]:
        has_stem = any(p["seg"].get("audio") not in (None, "native") for p in plan)
        has_fx = any(p["seg"].get("nondialogue") for p in plan)
        add_track("video", "picture")
        if has_stem:
            add_track("audio", "dialogue_a")
            add_track("audio", "dialogue_b")
        if recorded:
            add_track("audio", "recorded_lines")
        if has_fx:
            add_track("audio", "effects")
        if music:
            add_track("audio", "music")
        if a.mix:
            add_track("audio", "master_mix", mute=True)
        if not a.no_subtitles:
            add_track("text", "subtitle")
        for track in title_tracks:
            add_track("text", track)

        stem_i = 0
        for i, p in enumerate(plan):
            s = p["seg"]
            t0 = us(p["start_frame"])
            dur = us(p["start_frame"] + p["frames"]) - t0             # contiguous by construction: no 1-microsecond gaps
            src0 = int(round(p["src_in"] * SEC))
            src_dur = dur if abs(p["src_fps"] - fps) < 1e-3 else int(round((p["src_out"] - p["src_in"]) * SEC))
            own_sound = s.get("audio") == "native"
            vol = lin(gains.get(p["id"], 0.0)) if own_sound else 0.0
            vmat = material("Video", absolute(s["video"]))
            extra = {}
            cw, ch = shape(vmat, absolute(s["video"]))
            if not cw or not ch:
                said["unknown_shape"].append(p["id"])
            elif fit != "cover":
                if abs(cw * H - ch * W) > 0.02 * cw * H:
                    said["barred"].append(p["id"])
            elif abs(cw * H - ch * W) > 0.001 * cw * H:
                scale, tx, ty = fill(cw, ch, W, H, s.get("focus_x"), s.get("focus_y"))
                extra["clip_settings"] = lib.ClipSettings(scale_x=round(scale, 5), scale_y=round(scale, 5),
                                                          transform_x=round(tx, 5), transform_y=round(ty, 5))
                said["filled"].append((p["id"], cw, ch, scale))
                if abs(tx) > 1e-6 or abs(ty) > 1e-6:
                    said["focused"].append(p["id"])
            vseg = lib.VideoSegment(vmat, lib.trange(t0, dur), source_timerange=lib.trange(src0, clip_source(vmat, src0, src_dur)),
                                    volume=vol, **extra)
            spans = [r["mute"] for r in recorded if r["id"] == p["id"]]
            if spans and own_sound:
                try:
                    give_way(vseg, vol, dur, spans, video=True)
                    said["muted"].append(p["id"])
                except (AttributeError, TypeError) as e:     # a library without volume keyframes on a clip
                    said["unmuted"].append((p["id"], spans, f"{type(e).__name__}"))
            script.add_segment(vseg, "picture")
            if s.get("audio") not in (None, "native"):
                last = i == len(plan) - 1
                tail = 0 if last else int(round(float(s.get("l_cut", 0) or 0) * SEC))
                amat = material("Audio", absolute(s["audio"]))
                n = clip_source(amat, src0, dur + tail)
                seg = lib.AudioSegment(amat, lib.trange(t0, n), source_timerange=lib.trange(src0, n),
                                       volume=lin(gains.get(p["id"], 0.0)))
                seg.add_fade("0.01s", "0.12s")
                if spans:
                    try:
                        give_way(seg, lin(gains.get(p["id"], 0.0)), n, spans, video=False)
                        said["muted"].append(p["id"])
                    except (AttributeError, TypeError) as e:
                        said["unmuted"].append((p["id"], spans, f"{type(e).__name__}"))
                script.add_segment(seg, "dialogue_a" if stem_i % 2 == 0 else "dialogue_b")
                stem_i += 1
            if s.get("nondialogue"):
                fmat = material("Audio", absolute(s["nondialogue"]))
                n = clip_source(fmat, src0, dur)
                script.add_segment(lib.AudioSegment(fmat, lib.trange(t0, n), source_timerange=lib.trange(src0, n),
                                                    volume=lin(gains.get(p["id"], 0.0))), "effects")
        total_us = us(total_frames)

        # the recordings of lines spoken again: each where the mix puts the file's first sample
        rows = []
        for r in recorded:
            rmat = material("Audio", absolute(r["file"]))
            skip = int(round(max(0.0, -r["film_s"]) * SEC))  # a recording that would start before the film: its head goes
            at = int(round(max(0.0, r["film_s"]) * SEC))
            have = getattr(rmat, "duration", None)
            whole = int(have) if have is not None else int(round(float(r["length_s"] or (r["mute"][1] - r["mute"][0])) * SEC))
            n = min(whole - skip, total_us - at)
            if n > 0:
                rows.append([at, n, skip, rmat, r])
        rows.sort(key=lambda x: x[0])
        for x, y in zip(rows, rows[1:]):                     # segments on one track may not overlap
            if x[0] + x[1] > y[0]:
                notes.append(f"the recording of {x[4]['id']} ({x[4]['file']}) runs into the next recorded line: it is cut where "
                             f"that one starts - move one of them to a track of its own in the editor to hear both")
                x[1] = y[0] - x[0]
        for at, n, skip, rmat, r in rows:
            if n < 50_000:
                continue
            seg = lib.AudioSegment(rmat, lib.trange(at, n), source_timerange=lib.trange(skip, n), volume=lin(r["gain_db"]))
            seg.add_fade("0.01s", "0.06s")
            script.add_segment(seg, "recorded_lines")
            said["recorded"].append(r)

        if music:
            mmat = material("Audio", absolute(music["file"]))
            n = clip_source(mmat, 0, total_us)
            if n < total_us - SEC // 10:
                notes.append(f"the music file is {n / SEC:.1f}s, shorter than the {total_us / SEC:.1f}s programme: it is placed once - "
                             f"copy / loop it in the editor")
            seg = lib.AudioSegment(mmat, lib.trange(0, n), source_timerange=lib.trange(0, n),
                                   volume=lin(float(music.get("gain_db", -6)) + STATIC_DUCK_DB))
            seg.add_fade(f"{float(music.get('fade_in', 0.5))}s", f"{float(music.get('fade_out', 1.0))}s")
            script.add_segment(seg, "music")
        if a.mix:
            xmat = material("Audio", str(Path(a.mix).resolve()))
            n = clip_source(xmat, 0, total_us)
            script.add_segment(lib.AudioSegment(xmat, lib.trange(0, n), source_timerange=lib.trange(0, n)), "master_mix")

        cues, untimed, where = 0, 0, None
        if not a.no_subtitles:
            where, where_from = subtitle_place(edl, edl_path, W, H, a.bilingual)
            where["from"] = where_from
            try:
                style = lib.TextStyle(size=7.0, color=(1.0, 1.0, 1.0), align=1, auto_wrapping=True, max_line_width=where["width"])
            except TypeError:                         # a library whose text style has no line width
                style = lib.TextStyle(size=7.0, color=(1.0, 1.0, 1.0), align=1, auto_wrapping=True)
            place = lib.ClipSettings(transform_x=where["x"], transform_y=where["y"])
            border = lib.TextBorder(color=(0.06, 0.06, 0.06), width=40.0)
            rows = []
            for p in plan:
                for ln in p["seg"].get("lines") or []:
                    if edl_lib.cut_away(edl, ln):                      # a free cut: not spoken in the part that is shown
                        said["cut_away"].append((p["id"], ln))
                        continue
                    if ln.get("start") is None or ln.get("end") is None:
                        untimed += 1
                        continue
                    text = ln["text"] + (f"\n{ln['en']}" if a.bilingual and ln.get("en") else "")
                    rows.append([int(round((p["start_s"] + float(ln["start"])) * SEC)),
                                 int(round((p["start_s"] + float(ln["end"])) * SEC)), text])
            rows.sort()
            for x, y in zip(rows, rows[1:]):                           # segments on one track may not overlap
                x[1] = min(x[1], y[0])
            for st, en, text in rows:
                en = min(en, total_us)
                if en - st < 100_000:
                    continue
                script.add_segment(lib.TextSegment(text, lib.trange(st, en - st), style=style, clip_settings=place,
                                                   border=border), "subtitle")
                cues += 1
        if title_rows:
            # the mix draws these into the film; here they are editable text, sized against the subtitle (7.0 = its type)
            lay = title_lib.layout(W, H)
            # the film centres a title between its side margins, and on an upright frame those differ (the row of buttons
            # at the right): the same shift here, as for the subtitles - transform_x counts in half canvas widths
            title_x = round((lay["left"] - lay["right"]) / W, 3)
            said["title_x"] = title_x
            for st, en, t, lane in title_rows:
                type_px = lay[t["kind"]]
                edge = {"top": 1.0 - (lay["top"] + 0.6 * type_px) / (H / 2.0), "center": 0.0,
                        "bottom": -1.0 + (lay["bottom"] + 0.6 * type_px) / (H / 2.0)}[t["pos"]]
                tstyle = lib.TextStyle(size=round(7.0 * type_px / (58 * lay["k"]), 1), color=(1.0, 1.0, 1.0), align=1)
                script.add_segment(lib.TextSegment(t["text"] + (f"\n{t['sub']}" if t.get("sub") else ""), lib.trange(st, en - st),
                                                   style=tstyle, clip_settings=lib.ClipSettings(transform_x=title_x, transform_y=round(edge, 2)),
                                                   border=lib.TextBorder(color=(0.06, 0.06, 0.06), width=30.0)), title_tracks[lane])
                said["titles"].append(t)
        return cues, untimed, where

    out_dir = drafts / name
    aside = drafts / f"{name}.replaced-{os.getpid()}"
    try:
        cues, untimed, where = build()
        script.save()
        if existed:                                   # only now: the old draft steps aside, the new one takes its name
            os.rename(out_dir, aside)
        try:
            os.rename(drafts / building, out_dir)
        except OSError:
            if existed:
                os.rename(aside, out_dir)
            raise
    except Exception as e:  # noqa: BLE001 - whatever the library raised, do not leave half a draft behind
        shutil.rmtree(drafts / building, ignore_errors=True)
        sys.exit(f"could not build the draft ({type(e).__name__}: {e})"
                 + ("" if not existed else f"\nthe draft {name!r} that was there is untouched"
                    + (" (is it open in the editor? close the draft there and run this again)" if isinstance(e, OSError) else "")))
    if existed:
        shutil.rmtree(aside, ignore_errors=True)

    content = json.loads((out_dir / "draft_content.json").read_text(encoding="utf-8"))
    tracks = [(t.get("name") or t["type"], len(t["segments"])) for t in content["tracks"]]
    print(f"draft written: {out_dir}" + ("  (it replaced the draft of that name)" if existed else ""))
    print(f"  duration {content['duration'] / SEC:.3f}s ({total_frames} frames @ {fps:g} fps), canvas {W}x{H}, tracks: "
          + ", ".join(f"{n}={c}" for n, c in tracks))
    if gains:
        print("  per-take gains from the mix report applied: " + ", ".join(f"{k} {v:+.1f} dB" for k, v in gains.items()))
    else:
        print("  no --report: every take plays at its own level (pass the mix report to carry the level matching over)")
    filled = said["filled"]
    if filled:
        big = [x for x in filled if x[3] > 1.02]
        if big:
            sizes = sorted({f"{cw}x{ch}" for _i, cw, ch, _s in big})
            print(f"  {len(big)} clip(s) are another shape than the {W}x{H} canvas ({', '.join(sizes)}): each is enlarged to "
                  f"{max(x[3] for x in big) * 100:.0f} % so that it fills the canvas, the way mix_episode.py --fit cover crops it"
                  + (f"; {', '.join(said['focused'])} moved by focus_x / focus_y" if said["focused"]
                     else "; the middle of each clip is what stays (set focus_x / focus_y on an entry to keep another part - the "
                          "mix and this draft both follow it)")
                  + ". Written from the library's description (100 % = the clip fitted into the canvas) and not opened in the "
                    "editor here: compare the first clip with the film")
        small = [x for x in filled if x[3] <= 1.02]
        if small:
            print(f"  {len(small)} clip(s) are a few pixels off the canvas shape ({', '.join(sorted({f'{cw}x{ch}' for _i, cw, ch, _s in small}))}): "
                  f"enlarged by {(max(x[3] for x in small) - 1) * 100:.1f} % to fill it, as the mix crops them")
    if said["titles"]:
        many = len(title_tracks) > 1
        print(f"  titles: {len(said['titles'])} text(s) on "
              + (f"{len(title_tracks)} tracks of their own ({', '.join('`' + x + '`' for x in title_tracks)}: texts that show at the same "
                 f"time stand on different tracks, each for its whole time)" if many else "a track of their own (`titles`)")
              + ", editable there - type size and place follow what mix_episode.py draws"
              + (f" (shifted {abs(said['title_x']) / 2 * 100:.1f} % to the {'left' if said['title_x'] < 0 else 'right'}, as the film "
                 f"keeps clear of the buttons at the side)" if abs(said.get("title_x") or 0) > 0.004 else "")
              + ", by the library's description; not opened in the editor here: compare the first one with the film")
    for t in said["titles_left"]:
        print(f"  NOTE the {t['kind']} \"{t['text'][:16]}\" ({t['start']:.2f}-{t['end']:.2f} s) is shorter than a tenth of a second "
              f"inside the film and was left out of the draft - the film mixed by mix_episode.py shows it for those frames")
    if said["barred"]:
        print(f"  {len(said['barred'])} clip(s) are another shape than the {W}x{H} canvas and are left whole, with bars (contain - "
              f"as the film was mixed, or as --fit asked)")
    if said["unknown_shape"]:
        print(f"  NOTE the picture size of {', '.join(said['unknown_shape'])} could not be read: placed as the editor places "
              f"a clip (whole, with bars when it is another shape than the canvas)")
    if said["recorded"]:
        exact = all(r["exact"] for r in said["recorded"])
        print(f"  {len(said['recorded'])} recorded line(s) on the track `recorded_lines`: "
              + "; ".join(f"{r['id']} \"{r['text'][:10]}\" from {max(0.0, r['film_s']):.2f} s, {r['gain_db']:+.1f} dB" for r in said["recorded"]))
        if said["muted"]:
            print(f"  the clip's own sound gives way under each (volume keyframes on {', '.join(dict.fromkeys(said['muted']))}): "
                  + "; ".join(f"{r['id']} {r['mute'][0]:.2f}-{r['mute'][1]:.2f} s of the segment" for r in said["recorded"])
                  + ". Listen to these spots when the draft is first opened - the keyframes were written from the library's "
                    "description and not played in the editor here")
        if not exact:
            print("  NOTE without --report (or with the report of an earlier mix) a recording is laid from the start of its line, "
                  "at its own level, and the clip is muted for the length of the line: pass the mix report to place it where "
                  "the mix did, at the level the mix gave it")
    for sid, spans, why in said["unmuted"]:
        print(f"  WARN {sid}: the clip's own voice could not be taken down under the recorded line ({why} - this library has no "
              f"volume keyframes): both voices play. Lower the clip by hand at "
              + ", ".join(f"{w0:.2f}-{w1:.2f} s" for w0, w1 in spans) + " of the segment")
    if where is not None and cues:
        print(f"  subtitles: {cues} line(s), centred {(where['y'] + 1) / 2 * 100:.0f} % up from the bottom of the frame"
              + (f", shifted {abs(where['x']) / 2 * 100:.0f} % to the {'left' if where['x'] < 0 else 'right'}" if abs(where["x"]) > 0.004 else "")
              + (f" (the margins of {where['from']})" if where["from"] else " (the layout retime_subtitles.py uses for this frame shape)")
              + (". The type size is the editor's own 7 as in a landscape draft - on a portrait canvas compare it with the "
                 "film, whose .ass sets the size by the short side" if H > W else ""))
    if untimed:
        print(f"  {untimed} line(s) have no times and were left out of the subtitle track - run retime_subtitles.py first")
    if said["cut_away"]:
        print(f"  {len(said['cut_away'])} line(s) are not spoken in the part of the clip this cut shows ("
              + "; ".join(f"{sid} \"{ln.get('text', '')[:10]}\"" for sid, ln in said["cut_away"][:4])
              + (" ..." if len(said["cut_away"]) > 4 else "") + "): no subtitle for them, as in the film - nothing to run")
    if music:
        print(f"  music placed {STATIC_DUCK_DB:g} dB under its mix level (no ducking in 剪映) - ride it by hand")
    if a.mix:
        print("  master_mix is muted: un-mute it and mute the rest only if no cut was moved")
    for n_ in notes:
        print("  NOTE " + n_)
    import look
    if look.not_in_export(rep, "the draft"):
        print("  NOTE " + look.not_in_export(rep, "the draft") + " (in 剪映: 调节)")
    edl_lib.note_export(edl, edl_path, "capcut", str(drafts / name))
    if copied:
        print("  WARN " + copied)
    # what the mix says about this edit list, said again: a draft is handed on like a film
    import takes as take_records
    for w in take_records.edit_against_storyboard(edl, edl_path):
        print(f"  WARN {w} (checked against the storyboard as it is now)")
    for level, sid, why in take_records.subtitles_against_script(edl, edl_path):
        print(f"  {'note' if level == 'note' else 'WARN'} {sid}: {why}")
    if edl_lib.subtitles_stale(edl, edl_path):
        print("  WARN the cuts or the clips changed after the subtitles were timed: run retime_subtitles.py again, then export once more")
    stale = edl_lib.mix_is_stale(edl, report_path=a.report, mix_path=a.mix, edl_path=edl_path)
    if stale:
        print("  WARN " + stale)
    print("  open 剪映 and re-enter the draft list to see it; missing fonts / effects load on the second open")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
