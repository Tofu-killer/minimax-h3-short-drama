#!/usr/bin/env python3
"""EDL -> OpenTimelineIO (.otio) plus FCP7 XML / CMX3600 EDL for DaVinci Resolve, Premiere and other editors.

    python export_otio.py edit/ep01.edl.json --out edit/ep01
    python export_otio.py edit/ep01.edl.json --out edit/ep01 --mix final/ep01.mix.wav

Writes <out>.otio always; <out>.xml (FCP7 XML - Resolve: File > Import > Timeline; Premiere: File > Import)
and <out>.cmx3600.edl (CMX3600, picture only) when the adapter packages are installed.
Timeline: V1 picture, A1 the sound of each segment (the clip's own audio, or the dialogue stem named in the
EDL), A2 non-dialogue stems, A3 music, A4 the mastered mix (--mix), A5 the recordings of lines spoken again
(`lines[].audio`), each where the mix puts it. Every dialogue line with times becomes a marker on its clip.
Subtitles are not part of these formats: import the .srt from retime_subtitles.py.
Levels are NOT carried over (the formats have no portable gain); use the mastered mix track, or set clip gains
from the mix report by hand. That includes the clip's own voice under a recorded line: A1 still plays it - the
script names the spans to mute by hand. Nor is the picture's fit carried over: in an edit list of another shape
than its clips (9:16 from 16:9 clips) the editor shows the clips its own way - scale and place them there.

Needs: pip install opentimelineio otio-fcp-adapter otio-cmx3600-adapter
"""
from __future__ import annotations

import argparse
import json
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


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("edl")
    ap.add_argument("--out", required=True, help="output path prefix, e.g. edit/ep01")
    ap.add_argument("--mix", help="mastered mix wav to add as track A4")
    ap.add_argument("--report", help="mix_episode.py report (*.mix.report.json): recorded lines are placed where the mix put "
                                     "them. Default: the report beside --mix")
    a = ap.parse_args()
    try:
        import opentimelineio as otio
    except ImportError:
        sys.exit("OpenTimelineIO is not installed: pip install opentimelineio otio-fcp-adapter otio-cmx3600-adapter")

    edl_path = Path(a.edl)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    fps, plan, total_frames = edl_lib.timeline(edl)
    title_items, _title_notes = title_lib.resolve(edl, plan, fps, total_frames)
    titled: list = []
    RT, TR = otio.opentime.RationalTime, otio.opentime.TimeRange

    def url(p) -> str:
        return edl_lib.resolve(edl_path, p).resolve().as_uri()

    def ref(p, frames: float, rate: float):
        return otio.schema.ExternalReference(target_url=url(p), available_range=TR(RT(0, rate), RT(frames, rate)))

    report = a.report
    if not report and a.mix and str(a.mix).lower().endswith(".mix.wav"):  # mix_episode.py writes <name>.mix.wav and <name>.mix.report.json
        report = str(a.mix)[:-len(".wav")] + ".report.json"
    if a.report and not Path(a.report).is_file():            # named and not there: a mistyped path, not "no report"
        raise FileNotFoundError(2, "No such file or directory", str(a.report))
    try:
        rep = json.loads(Path(report).read_text(encoding="utf-8")) if report and Path(report).is_file() else None
    except ValueError:
        rep = None
    recorded = edl_lib.recorded_lines(plan, rep)

    tl = otio.schema.Timeline(name=edl.get("name") or edl_path.stem)
    tl.global_start_time = RT(0, fps)
    tracks = {"V1": otio.schema.Track(name="V1", kind=otio.schema.TrackKind.Video)}
    for n in ("A1", "A2", "A3", "A4", "A5"):
        tracks[n] = otio.schema.Track(name=n, kind=otio.schema.TrackKind.Audio)
    conformed = []
    for p in plan:
        s = p["seg"]
        rate = p["src_fps"]
        n_src = int(s["out_frame"]) - int(s["in_frame"])
        avail = float(s.get("frames_total") or s["out_frame"])
        if abs(rate - fps) > 1e-3:
            conformed.append(p["id"])
        src = TR(RT(int(s["in_frame"]), rate), RT(n_src, rate))
        clip = otio.schema.Clip(name=p["id"], media_reference=ref(s["video"], avail, rate), source_range=src)
        for ln in s.get("lines") or []:
            if ln.get("start") is None or ln.get("end") is None:
                continue
            at = int(s["in_frame"]) + int(round(float(ln["start"]) * rate))
            dur = max(1, int(round((float(ln["end"]) - float(ln["start"])) * rate)))
            clip.markers.append(otio.schema.Marker(name=f"{ln.get('name', '')}: {ln['text']}".strip(": "),
                                                   marked_range=TR(RT(at, rate), RT(dur, rate)),
                                                   color=otio.schema.MarkerColor.CYAN))
        for t in title_lib.overlapping(title_items, p["start_s"], p["dur_s"]):
            # marked once, on the clip it starts over. Counted in frames: in seconds a text that starts exactly on a cut
            # (31/24 + 48/24 against 79/24) also "starts" one frame past the end of the clip before
            first = int(round(t["start"] * fps))
            if not p["start_frame"] <= first < p["start_frame"] + p["frames"]:
                continue
            at = int(s["in_frame"]) + int(round((t["start"] - p["start_s"]) * rate))
            dur = max(1, int(round((min(t["end"], p["start_s"] + p["dur_s"]) - t["start"]) * rate)))
            clip.markers.append(otio.schema.Marker(name=f"{t['kind'].upper()}: {t['text']}" + (f" / {t['sub']}" if t.get("sub") else ""),
                                                   marked_range=TR(RT(at, rate), RT(dur, rate)),
                                                   color=otio.schema.MarkerColor.YELLOW))
            titled.append(t)
        tracks["V1"].append(clip)
        if s.get("audio"):
            media = s["video"] if s["audio"] == "native" else s["audio"]
            tracks["A1"].append(otio.schema.Clip(name=p["id"], media_reference=ref(media, avail, rate), source_range=src))
        else:
            tracks["A1"].append(otio.schema.Gap(source_range=TR(RT(0, fps), RT(p["frames"], fps))))
        if s.get("nondialogue"):
            tracks["A2"].append(otio.schema.Clip(name=p["id"] + " fx", media_reference=ref(s["nondialogue"], avail, rate),
                                                 source_range=src))
        else:
            tracks["A2"].append(otio.schema.Gap(source_range=TR(RT(0, fps), RT(p["frames"], fps))))
    whole = TR(RT(0, fps), RT(total_frames, fps))
    if edl.get("music"):
        tracks["A3"].append(otio.schema.Clip(name="music", media_reference=ref(edl["music"]["file"], total_frames, fps),
                                             source_range=whole))
    if a.mix:
        mix_ref = otio.schema.ExternalReference(target_url=Path(a.mix).resolve().as_uri(), available_range=whole)
        tracks["A4"].append(otio.schema.Clip(name="master mix", media_reference=mix_ref, source_range=whole))
    placed, rows, cut_short = [], [], []
    for r in sorted(recorded, key=lambda r_: r_["film_s"]):  # each recording where the mix puts the file's first sample
        length = r.get("length_s")
        if not length:
            try:
                import signals
                length = signals.probe(edl_lib.resolve(edl_path, r["file"])).get("duration")
            except Exception:  # noqa: BLE001 - no ffprobe: the length of the line stands in
                length = None
        length = float(length or (r["mute"][1] - r["mute"][0]))
        at = max(0, int(round(r["film_s"] * fps)))
        skip = int(round(max(0.0, -r["film_s"]) * fps))
        n_rec = min(int(round(length * fps)) - skip, total_frames - at)
        if n_rec > 0:
            rows.append([at, n_rec, skip, length, r])
    rows.sort(key=lambda x: x[0])
    for x, y in zip(rows, rows[1:]):                         # one track: a recording that runs into the next loses its tail -
        if x[0] + x[1] > y[0]:                               # the next one starts on its line, from its first sample
            cut_short.append(x[4])
            x[1] = y[0] - x[0]
    cursor = 0
    for at, n_rec, skip, length, r in rows:
        if n_rec <= 0:                                       # two recordings on the same frame: the later one is what is left
            continue
        if at > cursor:
            tracks["A5"].append(otio.schema.Gap(source_range=TR(RT(0, fps), RT(at - cursor, fps))))
        tracks["A5"].append(otio.schema.Clip(name=f"{r['id']} recorded line", media_reference=ref(r["file"], round(length * fps), fps),
                                             source_range=TR(RT(skip, fps), RT(n_rec, fps))))
        cursor = at + n_rec
        placed.append(r)
    for n, tr in tracks.items():
        if n in ("V1", "A1") or any(isinstance(c, otio.schema.Clip) for c in tr):
            tl.tracks.append(tr)

    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    otio.adapters.write_to_file(tl, str(out) + ".otio")
    wrote = [str(out) + ".otio"]
    for suffix, adapter, what in ((".xml", "fcp_xml", "otio-fcp-adapter"), (".cmx3600.edl", "cmx_3600", "otio-cmx3600-adapter")):
        if adapter not in otio.adapters.available_adapter_names():
            print(f"skipped {suffix}: pip install {what}")
            continue
        try:
            if adapter == "cmx_3600":                 # the EDL format describes one picture track
                v_only = otio.schema.Timeline(name=tl.name)
                v_only.global_start_time = RT(0, fps)
                v_only.tracks.append(tracks["V1"].deepcopy())
                otio.adapters.write_to_file(v_only, str(out) + suffix, adapter_name=adapter, rate=fps)
            else:
                otio.adapters.write_to_file(tl, str(out) + suffix, adapter_name=adapter)
            wrote.append(str(out) + suffix)
        except Exception as e:  # noqa: BLE001
            print(f"could not write {suffix} ({adapter}): {type(e).__name__}: {str(e)[:200]}")
    dur = tl.duration()
    print(f"timeline {dur.value:g} frames @ {dur.rate:g} fps ({total_frames} planned), "
          f"tracks: {', '.join(t.name + '=' + str(len(t)) for t in tl.tracks)}")
    print("wrote " + ", ".join(wrote))
    if wrote:
        edl_lib.note_export(edl, edl_path, "otio", str(wrote[0]))
    if conformed:
        print(f"NOTE: {', '.join(conformed)} are not {fps:g} fps clips; the editor will conform them - check their length there")
    print("levels are not exported: use the master mix track or apply the gains from the mix report by hand")
    if title_items:
        print(f"NOTE: the {len(title_items)} title(s) of the edit list are not text in these formats: {len(titled)} yellow marker(s) on V1 "
              f"say where each goes and what it reads (TITLE / CAPTION / CARD) - set them as text in the editor, or use the film, "
              f"which has them drawn in")
    if placed:
        by_seg = {p["id"]: p["start_s"] for p in plan}
        print(f"NOTE: {len(placed)} recorded line(s) are on A5 where the mix puts them ("
              + "; ".join(f"{r['id']} from {max(0.0, r['film_s']):.2f} s" for r in placed) + "). A1 still plays the clip's own voice "
              "under each - these formats carry no levels: mute A1 by hand at "
              + "; ".join(f"{by_seg[r['id']] + r['mute'][0]:.2f}-{by_seg[r['id']] + r['mute'][1]:.2f} s" for r in placed)
              + " of the film" + (" and give each recording its level from the mix (" + ", ".join(f"{r['gain_db']:+.1f} dB" for r in placed) + ")"
                                  if all(r["exact"] for r in placed) else "")
              + ", or use the mastered mix track"
              + ("" if all(r["exact"] for r in placed) else ". Without the mix report (--report, or --mix beside it) each "
                 "recording is laid from the start of its line, not from where the mix found its first sound"))
    for r in cut_short:
        print(f"NOTE: the recording of {r['id']} ({r['file']}) runs into the next recorded line: on A5 it is cut where that one "
              f"starts - move one of them to a track of its own in the editor to hear both, as the mix plays them")
    W_, H_ = int(edl.get("width", 1920)), int(edl.get("height", 1080))
    if edl_lib.shape_notes([p["seg"] for p in plan], W_, H_, "contain"):
        print(f"NOTE: this edit list is {W_}x{H_} and its clips are another shape: the film (mix_episode.py) crops them to fill the "
              f"frame, following focus_x / focus_y. These formats carry no such setting - scale and place the clips in the editor, "
              f"or cut with the film itself as the picture")
    copied = edl_lib.borrowed_name(edl, edl_path)
    if copied:
        print("WARN " + copied)
    import takes as take_records                             # what the mix says about this edit list, said again
    for w in take_records.edit_against_storyboard(edl, edl_path):
        print(f"WARN {w} (checked against the storyboard as it is now)")
    for level, sid, why in take_records.subtitles_against_script(edl, edl_path):
        print(f"{'note' if level == 'note' else 'WARN'} {sid}: {why}")
    if edl_lib.subtitles_stale(edl, edl_path):
        print("WARN the cuts or the clips changed after the subtitles were timed: run retime_subtitles.py again before using the .srt / .ass")
    stale = edl_lib.mix_is_stale(edl, report_path=report, mix_path=a.mix, edl_path=edl_path) if a.mix else None
    if stale:
        print("WARN " + stale)
    if report and Path(report).is_file():
        import look
        try:
            evened = look.not_in_export(json.loads(Path(report).read_text(encoding="utf-8")), "the exported timeline")
        except (OSError, ValueError):
            evened = ""
        if evened:
            print("NOTE " + evened)
    print("media paths in the exported files are absolute: export on the machine that holds the clips")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
