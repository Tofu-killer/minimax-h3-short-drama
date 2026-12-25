"""Shared EDL arithmetic. Every script that reads an EDL gets its timeline from here, so that cuts,
subtitles, the mix and the exported editor projects can never disagree about where a segment starts.

EDL frame numbers (in_frame / out_frame, out exclusive) count frames of the SOURCE clip.
`src_fps` (written by make_edl.py) is the clip's own frame rate; when it differs from the timeline
`fps` the clip is conformed, and its length on the timeline is round(source_frames * fps / src_fps).
Timeline positions are sums of whole timeline frames - never sums of rounded seconds.
"""
from __future__ import annotations

from pathlib import Path


class CutError(ValueError):
    """An entry of the edit list that shows no frame (in and out typed the wrong way round, or equal). The guard every
    script runs through says it in one line."""


def seg_times(seg: dict, fps: float) -> dict:
    sf = float(seg.get("src_fps") or fps)
    n_src = int(seg["out_frame"]) - int(seg["in_frame"])
    if n_src <= 0:
        raise CutError(f"segment {seg.get('id')}: out_frame ({seg['out_frame']}) must be greater than in_frame ({seg['in_frame']})")
    frames = n_src if abs(sf - fps) < 1e-3 else max(1, int(round(n_src * fps / sf)))
    return {"src_fps": sf, "frames": frames, "src_in": int(seg["in_frame"]) / sf, "src_out": int(seg["out_frame"]) / sf}


def timeline(edl: dict) -> tuple[float, list[dict], int]:
    """-> (fps, [{id, start_frame, frames, start_s, dur_s, src_fps, src_in, src_out, seg}], total_frames)"""
    fps = float(edl.get("fps", 24))
    out, acc = [], 0
    for s in edl["segments"]:
        t = seg_times(s, fps)
        out.append({"id": s["id"], "start_frame": acc, "start_s": acc / fps, "dur_s": t["frames"] / fps, "seg": s, **t})
        acc += t["frames"]
    return fps, out, acc


def shape_loss(src_size: str, width: int, height: int) -> float:
    """A clip of `src_size` ("768x1344") in a width x height film: the share of the clip's picture that `--fit cover`
    cuts away - which is also the share of the frame that `--fit contain` leaves black. 0.0 when the shapes agree;
    1344x768 in 1920x1080 gives 0.016 (6 rows of 768). ValueError when the size cannot be read."""
    w, h = (int(x) for x in str(src_size).lower().split("x"))
    clip, film = w / h, width / height
    return 1 - min(clip, film) / max(clip, film)


def shape_notes(segments: list, width: int, height: int, fit: str = "") -> list[str]:
    """One line per clip whose shape is far from the film's (more than a tenth lost either way): what each way of
    fitting does to it. `fit` = the way that will be used ('' = not decided yet: both are named)."""
    out = []
    for seg in segments:
        size = str(seg.get("src_size") or "")
        try:
            lost = shape_loss(size, width, height)
            w, h = (int(x) for x in size.lower().split("x"))
        except (ValueError, ZeroDivisionError):
            continue
        if lost <= 0.10:
            continue
        tall = w / h < width / height
        cover = (f"--fit cover shows only {100 - round(lost * 100)} % of its {'height' if tall else 'width'} (the middle; another part "
                 f"with \"{'focus_y' if tall else 'focus_x'}\" on this entry of the edit list: 0 = the {'top' if tall else 'left'} edge, "
                 f"1 = the {'bottom' if tall else 'right'} edge)")
        contain = f"--fit contain leaves {round(lost * 100)} % of the frame black ({'left and right' if tall else 'above and below'})"
        out.append((str(seg.get("id", "?")),
                    f"the clip is {size} ({w / h:.2f}:1), the film {width}x{height} ({width / height:.2f}:1) - "
                    + (cover if fit == "cover" else contain if fit == "contain" else f"{cover}; {contain}")
                    + ". Cutting cannot turn one shape into the other: make the segment in the film's shape, or choose which loss "
                      "you accept (references/qc-and-assembly.md, the --fit entry)"))
    said: dict[str, list] = {}                           # a 9:16 list cut from 16:9 clips: one line for all of them, not one each
    for sid, text in out:
        said.setdefault(text, []).append(sid)
    return [f"{ids[0]}: {text}" if len(ids) == 1 else
            f"{', '.join(ids)}: " + text.replace("the clip is", f"each of these {len(ids)} clips is", 1)
                                        .replace("on this entry of the edit list", "on an entry of the edit list", 1)
                                        .replace("make the segment in", "make the segments in", 1)
            for text, ids in said.items()]


def resolve(edl_path: Path, p: str | Path) -> Path:
    """Paths in an EDL are used as written when they exist (absolute, or relative to the working
    directory - that is how make_edl.py writes them); otherwise they are tried relative to the EDL file."""
    q = Path(p)
    if q.is_absolute() or q.exists():
        return q
    alt = Path(edl_path).parent / q
    return alt if alt.exists() else q


def mix_is_stale(edl: dict, report_path=None, mix_path=None, edl_path=None) -> str | None:
    """A sentence when the mix report / mix wav was made from another cut than the one in this edit list, else None.
    The report carries the cut signature; a wav on its own is judged by its length."""
    import json as _json
    import subprocess
    from pathlib import Path as _P
    fps, _plan, total_frames = timeline(edl)
    if report_path and _P(report_path).exists():
        try:
            rep = _json.loads(_P(report_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            rep = {}
        # the subtitle file this film burned, as it is NOW: one of a second set (another --out prefix) is not written
        # again when the cut changes and one set is timed anew
        burned = rep.get("subtitles_file")
        old_file = bool(burned) and edl_path is not None and subtitle_file_stale(edl, edl_path, resolve(edl_path, burned))
        first = ""
        if old_file:
            prefix, option = retime_options(edl, burned)
            first = (f" - its subtitle file ({burned}) is of an earlier cut too: write that again first "
                     f"(retime_subtitles.py <this edit list> --out {prefix}{option})")
        made = rep.get("cut_signature")
        if made and made != cut_signature(edl):
            return (f"{report_path} was made from another cut (in / out frames changed since): run mix_episode.py again, "
                    f"then export once more" + first)
        clips = rep.get("clips_signature")
        if clips and edl_path is not None and clips != clips_signature(edl, edl_path):
            return (f"{report_path} was made from other clips than the edit list points at now (a clip was replaced under the "
                    f"same name): run mix_episode.py again, then export once more" + first)
        if not made and rep.get("total_frames") not in (None, total_frames):
            return f"{report_path} describes a {rep.get('total_frames')}-frame programme, this edit list has {total_frames} frames: mix again"
        sound = rep.get("sound_signature")                      # absent in reports written by an earlier version
        if sound and edl_path is not None and sound != sound_signature(edl, edl_path):
            return (f"{report_path} was mixed before the sound in the edit list changed (the music or an ambience bed - its file or "
                    f"its settings -, a stem, a level, the time of a line, which retime_subtitles.py or a hand edit set again, a "
                    f"line's own recording - or the frame size, or the part of the picture a focus_x / focus_y keeps): "
                    f"run mix_episode.py again, then export once more")
        import titles as _titles
        drawn = rep.get("titles_signature") or ""               # absent in reports written before titles existed: none drawn
        if drawn != _titles.signature(edl) and not (rep.get("titles") == 0 and rep.get("titles_left_out")):
            return (f"{report_path} was mixed " + ("with other titles than the edit list holds now" if drawn else
                                                    "before the edit list had titles")
                    + " (add_titles.py, or a hand edit of \"titles\"): the film does not show them as they are - run "
                      "mix_episode.py again, then export once more")
        film, film_sha = rep.get("output"), rep.get("output_sha")          # the film itself: replaced, re-encoded, copied over?
        if film and film_sha:
            there = resolve(edl_path, film) if edl_path is not None else _P(film)
            if _P(there).exists() and clip_sha(there) != film_sha:
                return (f"{film} is not the file this mix made (it was replaced or encoded again since): what is in it cannot be "
                        f"told from the report - run mix_episode.py again")
        if rep.get("subtitles_stale"):                          # the mix said so when it ran; the report remembers
            return (f"{rep.get('output') or 'the film'} was mixed while the line times belonged to another cut (a clip or an in / out "
                    f"frame had changed and retime_subtitles.py had not run again): what it burned in, its level matching and its "
                    f"music ducking follow the old times - "
                    + ("run retime_subtitles.py, then mix_episode.py again" if subtitles_stale(edl, edl_path)
                       else "the lines are timed for this cut now, so run mix_episode.py again") + ", then export once more")
        if old_file:                                            # the list's own times are this cut's - this file's are not
            return (f"the subtitles in {rep.get('output') or 'the film'} ({burned}) were timed for another cut of this edit list: "
                    f"the file was not written again after the cut changed - its lines show at the old times. Write it again "
                    f"(retime_subtitles.py <this edit list> --out {prefix}{option}), then run mix_episode.py again with "
                    f"--ass {burned}, then export once more")
        burned, burned_sha = rep.get("subtitles_file"), rep.get("subtitles_sha")
        if burned and burned_sha:
            now = subtitle_sha(resolve(edl_path, burned) if edl_path is not None else burned)
            if now and now != burned_sha:                       # '' = the file is gone: nothing can be said
                return (f"the subtitles burned into the picture are an earlier version of {burned} (the file was written again "
                        f"after the mix): run mix_episode.py again with --ass {burned}, then export once more")
    if mix_path and _P(mix_path).exists():
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(mix_path)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            dur = float(r.stdout.strip())
        except ValueError:
            return None
        if abs(dur - total_frames / fps) > 1.5 / fps:
            return (f"{mix_path} is {dur:.3f}s long, this edit list is {total_frames / fps:.3f}s: the mix was made from another "
                    f"cut - run mix_episode.py again, then export once more")
    return None


def cut_signature(edl: dict) -> str:
    """Changes whenever a cut moves: line times are stored relative to each segment's in point, so they are
    only valid for the cut they were measured on."""
    import hashlib
    key = ";".join(f"{s['id']}:{s['in_frame']}:{s['out_frame']}:{s.get('src_fps', '')}:{s.get('video')}:{s.get('audio')}"
                   for s in edl.get("segments", []))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


def sound_signature(edl: dict, edl_path) -> str:
    """Changes whenever something the MIX is made from changes while the cut stays where it is: the music bed and the
    ambience beds (their files, by content, and their settings), a stem, an L-cut, the loudness targets, a line's time or
    gain. cut_signature() and clips_signature() see none of these."""
    import hashlib
    import json as _json

    def file_sig(name) -> str:
        return clip_sha(resolve(edl_path, name)) if name and name != "native" else ""

    music = edl.get("music") or None
    beds = edl.get("ambience") or {}
    key = {"size": [edl.get("width"), edl.get("height")],
           "music": dict(music, _sha=file_sig(music.get("file"))) if isinstance(music, dict) else music,
           "ambience": {k: (dict(v, _sha=file_sig(v.get("file"))) if isinstance(v, dict) else v) for k, v in sorted(beds.items())}
           if isinstance(beds, dict) else beds,
           "loudness": edl.get("loudness"),
           "segments": [{"id": s.get("id"), "audio": s.get("audio"), "audio_sha": file_sig(s.get("audio")),
                         "nondialogue": s.get("nondialogue"), "nondialogue_sha": file_sig(s.get("nondialogue")),
                         "l_cut": s.get("l_cut"), "j_cut": s.get("j_cut"), "scene": s.get("scene"),
                         # fields added later count only where they are set: the reports of earlier mixes stay valid
                         **{k: s[k] for k in ("focus_x", "focus_y") if s.get(k) is not None},
                         "lines": [[ln.get("start"), ln.get("end"), ln.get("gain_db"), bool(ln.get("locked")), ln.get("needs_review")]
                                   + ([ln["audio"], file_sig(ln["audio"]), ln.get("audio_shift")] if ln.get("audio") else [])
                                   for ln in s.get("lines") or []]}
                        for s in edl.get("segments", [])]}
    return hashlib.sha1(_json.dumps(key, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:12]


def list_name(edl_path) -> str:
    """The name an edit-list file would give itself: edit/ep01_9x16.edl.json -> ep01_9x16."""
    name = Path(edl_path).name
    return name[:-len(".edl.json")] if name.endswith(".edl.json") else Path(edl_path).stem


def borrowed_name(edl: dict, edl_path) -> str:
    """'' - or what is wrong when this file looks like a COPY of another edit list that make_edl.py has not been run on
    yet: it is named like a second edit list of an episode (edit/ep01_9x16.edl.json) and still carries the first one's
    `name` (ep01). Its size, its subtitle record and the name of its editor draft are then still the other list's - a
    film mixed from it is the same film again under a new file name."""
    stem, name = list_name(edl_path), str(edl.get("name") or "")
    if not name or name == stem or not stem.startswith(name):
        return ""
    return (f"{edl_path} still carries the name `{name}`: it looks like a copy of that edit list which make_edl.py has not been "
            f"run on yet (or it was written by an earlier version of these scripts, which named every edit list after the "
            f"episode). Under that name its subtitles, its mix and its editor draft are taken for the other list's, or written "
            f"over them; its size is {edl.get('width', '?')}x{edl.get('height', '?')}. For the same film in another shape, run "
            f"make_edl.py <storyboard> --out {edl_path} [--size WIDTHxHEIGHT] first: it gives this list its own name and keeps "
            f"what is its own (and puts the entries in the storyboard's order). For a cut of your own - a trailer, a recap - do "
            f"not copy the file: make_edl.py <storyboard> --free-cut-from <the edit list> --out {edl_path} makes one that keeps "
            f"the order and the cuts you give it")


def _same_file_key(f) -> str:
    """One spelling for a file named in a record or on a command line: subs/ep01.ass, ./subs/ep01.ass, an absolute path
    to it and (on Windows) another letter case are the same file."""
    import os
    return os.path.normcase(os.path.abspath(str(f)))


def owned_elsewhere(edl: dict, edl_path, files: list) -> str:
    """'' - or the other edit list (a *.edl.json beside this one) whose subtitles record names one of `files`, when this
    list's own record does not: writing them would replace the other film's subtitles."""
    import json as _json
    mine = {_same_file_key(f) for f in ((edl.get("subtitles") or {}).get("files") or [])}
    want = {_same_file_key(f) for f in files}
    if want & mine:
        return ""
    here = Path(edl_path)
    try:
        others = sorted(q for q in here.parent.glob("*.edl.json") if q.resolve() != here.resolve())
    except OSError:
        return ""
    for other in others:
        try:
            theirs = {_same_file_key(f) for f in ((_json.loads(other.read_text(encoding="utf-8")).get("subtitles") or {}).get("files") or [])}
        except (OSError, ValueError, AttributeError):
            continue
        if want & theirs:
            return str(other)
    return ""


def recorded_lines(plan: list, report: dict | None = None) -> list[dict]:
    """Lines spoken again by the user (`lines[].audio`), as mix_episode.py places them - for the exporters, which
    otherwise write a timeline where the clip still speaks the old line. One dict per line:
      id, file, text   the segment, the recording, the line
      film_s           where the file's first sample goes, in seconds of the film (negative: its head is cut off)
      gain_db          the level change the mix gave it
      mute             (from, to) in seconds of the segment: where the clip's own sound gives way
      length_s         the length of the recording, when known (else None)
      exact            True when place, level and span are the mix's own (from its report, `line_audio`); False when
                       there is no report: laid from the line's start, at its own level, muted for the line's length
    A line without times is left out (the mix refuses such an edit list)."""
    by_seg = {s.get("id"): list(s.get("line_audio") or []) for s in (report or {}).get("segments", [])}
    out = []
    for p in plan:
        mixed = by_seg.get(p["id"], [])
        for ln in p["seg"].get("lines") or []:
            if not ln.get("audio") or ln.get("start") is None or ln.get("end") is None:
                continue
            start, end = float(ln["start"]), float(ln["end"])
            shift = float(ln.get("audio_shift") or 0.0)
            hit = next((m for m in mixed if str(m.get("file")) == str(ln["audio"])), None)
            if hit is not None:
                mixed.remove(hit)
                out.append({"id": p["id"], "file": ln["audio"], "text": str(ln.get("text") or ""),
                            "film_s": p["start_s"] + float(hit["at_s"]), "gain_db": float(hit.get("gain_db") or 0.0),
                            "mute": tuple(float(x) for x in hit["muted_s"]), "length_s": hit.get("length_s"), "exact": True})
            else:
                out.append({"id": p["id"], "file": ln["audio"], "text": str(ln.get("text") or ""),
                            "film_s": p["start_s"] + start + shift, "gain_db": 0.0,
                            "mute": (start + min(0.0, shift), start + shift + (end - start)), "length_s": None, "exact": False})
    return out


def exports_file(edl_path) -> Path:
    return Path(str(edl_path)[:-len(".edl.json")] + ".exports.json") if str(edl_path).endswith(".edl.json") \
        else Path(edl_path).with_suffix(".exports.json")


def note_export(edl: dict, edl_path, kind: str, target: str) -> None:
    """Remember that the edit list was exported (an editor project is a copy: it does not follow later changes).
    Kept beside the edit list as <name>.exports.json; project_status.py compares it with the cut of now."""
    import json as _json
    import time as _time
    f = exports_file(edl_path)
    try:
        rec = _json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rec = {}
    import titles as _titles
    rec[kind] = {"path": str(target), "at": round(_time.time(), 1), "cut_signature": cut_signature(edl),
                 "clips_signature": clips_signature(edl, edl_path), "sound_signature": sound_signature(edl, edl_path),
                 "titles_signature": _titles.signature(edl)}     # an editor project carries the titles as texts of its own
    try:
        f.write_text(_json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError:
        pass


def exports_state(edl: dict, edl_path) -> list[tuple[str, str, str]]:
    """[(kind, path, '' or why it is out of date)] for the exports recorded beside the edit list."""
    import json as _json
    import titles as _titles
    try:
        rec = _json.loads(exports_file(edl_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    out = []
    for kind, e in sorted(rec.items()):
        if not isinstance(e, dict):
            continue
        why = ""
        if e.get("cut_signature") != cut_signature(edl):
            why = "exported from another cut (a clip or an in / out frame changed since)"
        elif e.get("clips_signature") and e["clips_signature"] != clips_signature(edl, edl_path):
            why = "a clip was replaced under the same name since it was exported"
        elif e.get("sound_signature") and e["sound_signature"] != sound_signature(edl, edl_path):
            why = "the music, a level or the time of a line changed since it was exported"
        elif e.get("titles_signature") is not None and e["titles_signature"] != _titles.signature(edl):
            # absent in a record written before titles were noted: nothing can be said about those
            why = "a title (its words, time, place or font) changed since it was exported - it still shows the old ones"
        out.append((kind, str(e.get("path") or ""), why))
    return out


def clip_sha(path) -> str:
    """First 12 hex digits of a file's SHA-256, '' when it cannot be read."""
    import hashlib
    h = hashlib.sha256()
    try:
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
    except OSError:
        return ""
    return h.hexdigest()[:12]


def clips_signature(edl: dict, edl_path, cards: bool = True) -> str:
    """Changes whenever a clip's CONTENT changes. cut_signature() only sees names and frame numbers: a new take copied
    over selects/s03.mp4 keeps both, and the line times measured on the old take would pass as current.

    `cards=False` leaves the title cards out - for the subtitles: what a card SHOWS has no bearing on when a line is
    spoken (how long it stands has, and cut_signature() sees that), so a card made again with another background does
    not make the line times stale. Without cards in the list both forms give the same value."""
    import hashlib
    import titles as _titles
    key = ";".join(f"{s['id']}:{clip_sha(resolve(edl_path, s.get('video', '')))}" for s in edl.get("segments", [])
                   if cards or not _titles.is_card(s))
    return hashlib.sha1(key.encode("utf-8")).hexdigest()[:12]


# ---- which cut a subtitle file was timed for -----------------------------------------------------------------------
# The edit list records the cut its lines were timed on, and the files of the LAST retime run. A second set of files
# (retime_subtitles.py --out subs/ep01_bi --bilingual beside subs/ep01) is not in that record: after the cut changed and
# one set was written again, the other still held the old times and nothing said so. So every .ass says it itself, in
# two comment lines of its [Script Info] (a renderer skips lines that start with ";").

def cut_away(edl: dict, ln: dict) -> bool:
    """In a cut made by hand (a trailer, a recap) an entry shows a part of its clip. A line that is not spoken inside
    that part was left without a time by retime_subtitles.py on purpose: there is nothing to subtitle, and nothing for
    a recording of the line to replace. Such a line is not one that still waits for retime_subtitles.py."""
    return bool(edl.get("free_cut")) and ln.get("needs_review") == "not_heard" and ln.get("start") is None


STAMP_LINES = (b"; written by retime_subtitles.py", b"; h3-cut:", b"; h3-text:")


def subtitle_sha(path) -> str:
    """clip_sha() of a subtitle file without the lines of its stamp (subtitle_stamp): what the film shows. A file
    written again by a version that stamps it - the same lines at the same times - is the file an earlier mix burned,
    and a stamp of another cut on unchanged lines (the cut changed in a place that moves no line) is no other picture."""
    import hashlib
    try:
        data = Path(path).read_bytes()
    except OSError:
        return ""
    kept = b"".join(ln for ln in data.splitlines(keepends=True) if not ln.startswith(STAMP_LINES))
    return hashlib.sha256(kept).hexdigest()[:12]


def subtitle_stamp(edl: dict, edl_path, text: str) -> str:
    """The comment lines retime_subtitles.py writes into an .ass: the cut it was timed for, and which text it holds
    ("zh", "zh+en" - both languages in one picture -, "en")."""
    return ("; written by retime_subtitles.py - the two lines below say which cut of the edit list this file was timed for\n"
            f"; h3-cut: {cut_signature(edl)} {clips_signature(edl, edl_path, cards=False)}\n"
            f"; h3-text: {text}\n")


def read_subtitle_stamp(path) -> dict:
    """{"cut", "clips", "text"} of an .ass written by retime_subtitles.py; {} when the file is not there or carries no
    stamp (written by an earlier version, by another tool, or an .srt)."""
    try:
        head = Path(path).read_text(encoding="utf-8-sig", errors="replace")[:3000]
    except OSError:
        return {}
    found: dict = {}
    for line in head.splitlines():
        if line.startswith("; h3-cut:"):
            parts = line.split(":", 1)[1].split()
            if parts:
                found["cut"], found["clips"] = parts[0], (parts[1] if len(parts) > 1 else "")
        elif line.startswith("; h3-text:"):
            found["text"] = line.split(":", 1)[1].strip()
        elif line.startswith("[") and "Script Info" not in line:
            break
    return found if found.get("cut") else {}


def subtitle_file_stale(edl: dict, edl_path, path) -> bool:
    """True when `path` says which cut it was timed for and the edit list is no longer that cut. False when it is
    that cut - and when the file says nothing (no stamp: nothing can be told from it)."""
    stamp = read_subtitle_stamp(path)
    if not stamp:
        return False
    if stamp["cut"] != cut_signature(edl):
        return True
    return bool(stamp.get("clips")) and edl_path is not None and stamp["clips"] != clips_signature(edl, edl_path, cards=False)


def subtitle_prefix(path) -> str:
    """subs/ep01_bi.ass, subs/ep01_bi.en.ass, subs/ep01_bi.srt -> subs/ep01_bi: what retime_subtitles.py takes as --out."""
    name = Path(path).as_posix()
    for end in (".en.ass", ".en.srt", ".cues.json", ".ass", ".srt"):
        if name.lower().endswith(end):
            return name[:-len(end)]
    return name


def retime_options(edl: dict, path=None, edl_path=None) -> tuple[str, str]:
    """(prefix, options) for the retime_subtitles.py run that writes `path` again - or, without a path, the files of
    the edit list's own record. The option is " --bilingual" when the .ass of that prefix holds both languages (its
    stamp says so; for the recorded files the record does), else "". With `edl_path`: a list that is a copy of another
    one (borrowed_name) still carries THAT list's record - its files are not this list's, and the prefix is the list's
    own name (subs/<name of the edit-list file>)."""
    rec = edl.get("subtitles") if isinstance(edl.get("subtitles"), dict) else {}
    files = [str(f) for f in rec.get("files") or []]
    recorded = subtitle_prefix(files[0]) if files else ""
    if edl_path is not None and (not recorded or borrowed_name(edl, edl_path)):
        recorded = (Path("subs") / list_name(edl_path)).as_posix()
    prefix = subtitle_prefix(path) if path else recorded
    both = read_subtitle_stamp(prefix + ".ass").get("text") == "zh+en" or (bool(rec.get("bilingual")) and prefix == recorded)
    return prefix, (" --bilingual" if both else "")


def subtitles_stale(edl: dict, edl_path=None) -> bool:
    """True when retime_subtitles.py recorded the cut it timed and the edit list is no longer that cut: an in or
    out frame moved, a clip was exchanged, or - when `edl_path` is given, so the files can be read - a clip was
    replaced under the same name."""
    sub = edl.get("subtitles") or {}
    made = sub.get("cut_signature")
    if made and made != cut_signature(edl):
        return True
    clips = sub.get("clips_signature")                      # absent in edit lists timed by an earlier version
    return bool(clips) and edl_path is not None and clips != clips_signature(edl, edl_path, cards=False)
