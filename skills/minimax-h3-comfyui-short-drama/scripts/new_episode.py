#!/usr/bin/env python3
"""Start the next episode of a series from the one before it - or check that an episode still uses the same assets.

    python new_episode.py episodes/ep01.json --out episodes/ep02.json --title "霜刃 第 2 集"
    python new_episode.py episodes/ep01.json --check episodes/ep02.json

The first form writes a storyboard for the next episode that carries what a series shares - `ratio`, `style`, every
character, scene and prop exactly as the earlier episode has them (identity phrases, reference pictures, voice
samples, other looks) - and NO segments: none of the earlier episode's shots, acceptance records or takes come along
(a plain copy of the file would bring them, and the overview would call the new episode's segments accepted). The
`stagings` stay behind too: each one says where people stand when ONE segment of that episode opens, and the new
episode counts its segments from s01 again - carried over, it would put those positions into whichever segment of
the new episode happens to have the same number. It also
notes where the story stands, as `previous_episode` in the new file: the last segment, the state it ended in (as
observed on its accepted take when that was done, else as planned), and - with --last-frame - that segment's last
picture, saved under bible/handover/ for a first segment that goes on in the same moment.

The second form compares the assets two episodes share by id and lists every difference (a phrase reworded, another
reference picture, another voice sample): across episodes these are meant to stay the same word for word. It changes
nothing and ends with exit code 0; what differs on purpose (a character who has aged) is yours to judge.

Standard library only; ffmpeg / ffprobe are needed for --last-frame alone.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
from guard import quoted, run as _guarded  # noqa: E402   a wrong path or a broken file ends in one line, not in a traceback
SHARED = ("characters", "scenes", "props")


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


def read(path: Path) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except OSError as e:
        die(f"cannot read {path}: {e}", 2)
    except json.JSONDecodeError as e:
        die(f"{path} is not valid JSON: {e}", 2)
    if not isinstance(raw, dict) or not isinstance(raw.get("segments"), list):
        die(f"{path} is not a storyboard (no \"segments\" list)", 2)
    if "characters" not in raw and "scenes" not in raw:          # an edit list has "segments" too
        cut = any(isinstance(s, dict) and "in_frame" in s for s in raw["segments"])
        die(f"{path} is not a storyboard: it has neither \"characters\" nor \"scenes\""
            + (" - it is an edit list (its entries have in_frame / out_frame). Give the episode's own JSON, the file "
               "build_prompts.py reads (episodes/<episode>.json)" if cut else ""), 2)
    for key in SHARED:                                            # read below as lists of objects
        if key in raw and not (isinstance(raw[key], list) and all(isinstance(x, dict) for x in raw[key])):
            die(f"{path}: \"{key}\" is a list of objects ([{{...}}, ...]), found {type(raw[key]).__name__} - "
                f"validate_episode.py lists what else is wrong with the file", 2)
    return raw


def by_id(items) -> dict:
    return {str(x.get("id")): x for x in items or [] if isinstance(x, dict) and x.get("id")}


def speakers(ep: dict) -> set:
    return {str(d.get("speaker")) for s in ep.get("segments") or [] if isinstance(s, dict)
            for sh in s.get("shots") or [] if isinstance(sh, dict)
            for d in sh.get("dialogue") or [] if isinstance(d, dict) and d.get("speaker") not in (None, "narrator")}


def named_files(item: dict) -> list[str]:
    """Every file an asset names: its reference pictures, its voice sample, those of its other looks."""
    out = [str(f) for f in item.get("reference_images") or []]
    if item.get("voice_reference"):
        out.append(str(item["voice_reference"]))
    for look in (item.get("variants") or {}).values() if isinstance(item.get("variants"), dict) else []:
        if isinstance(look, dict):                           # the same person in other clothes, at another age
            out += [str(f) for f in look.get("reference_images") or [] if str(f) not in out]
    return out


def check(prev: dict, prev_path: Path, other_path: Path) -> None:
    other = read(other_path)
    n = 0
    for kind in SHARED:
        a, b = by_id(prev.get(kind)), by_id(other.get(kind))
        for key in sorted(set(a) & set(b)):
            fields = sorted(f for f in set(a[key]) | set(b[key]) if a[key].get(f) != b[key].get(f))
            for f in fields:
                n += 1
                was, now = (json.dumps(x.get(f), ensure_ascii=False) for x in (a[key], b[key]))
                print(f"differs  {kind[:-1]} {key}.{f}:\n    {prev_path.name}: {was[:200]}\n    {other_path.name}: {now[:200]}")
        new = sorted(set(b) - set(a))
        if new:
            print(f"new in {other_path.name}: {kind} {', '.join(new)}")
        gone = sorted(set(a) - set(b))
        if gone:
            print(f"only in {prev_path.name}: {kind} {', '.join(gone)}  (fine when the episode does not need them)")
    for f in ("ratio", "style"):
        if prev.get(f) != other.get(f):
            n += 1
            print(f"differs  {f}: {prev_path.name} {json.dumps(prev.get(f), ensure_ascii=False)[:160]} | "
                  f"{other_path.name} {json.dumps(other.get(f), ensure_ascii=False)[:160]}")
    print(f"{n} difference(s) in what the two episodes share" + (
        " - across episodes the same character is the same phrase, the same pictures and the same voice sample, word for word: "
        "a reworded phrase is a slightly different face. Keep a difference only where it is meant - and a change that "
        "is meant (older, other clothes) is better entered as a variant of the character, so that the two lists stay the "
        "same (references/storyboard-and-assets.md §7, §3)" if n else ": the assets with the same id are identical"))


def last_frame(prev: dict, prev_path: Path, seg: dict, dest: Path) -> tuple[str, str]:
    """Save the last picture the film shows of `seg`: (the file written or '', what was done or why not)."""
    clip, frame = None, None
    edl_path = Path("edit") / f"{prev_path.stem}.edl.json"
    try:
        edl = json.loads(edl_path.read_text(encoding="utf-8"))
        entry = next(e for e in edl["segments"] if e.get("id") == seg.get("id") and not isinstance(e.get("card"), dict))
        clip, frame = Path(str(entry["video"])), int(entry["out_frame"]) - 1
        via = f"the edit list {edl_path} (frame {frame} of {clip})"
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        acc = seg.get("accepted_take") if isinstance(seg.get("accepted_take"), dict) else {}
        if acc.get("path"):
            clip = Path(str(acc["path"]))
            via = f"the accepted take {clip} (its last frame; no edit list entry was found)"
    if clip is None or not clip.is_file():
        return "", f"no clip of {seg.get('id')} was found (no edit list entry, no accepted take on disk)"
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            return "", f"{tool} is not on PATH"
    if frame is None:
        r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_packets", "-show_entries",
                            "stream=nb_read_packets", "-of", "csv=p=0", str(clip)], capture_output=True, text=True)
        try:
            frame = int(r.stdout.strip().split(",")[0]) - 1
        except ValueError:
            return "", f"the frames of {clip} could not be counted"
    dest.parent.mkdir(parents=True, exist_ok=True)
    r = subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-vf", f"select=eq(n\\,{max(0, frame)})", "-frames:v", "1",
                        str(dest)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0 or not dest.is_file():
        return "", f"ffmpeg could not read frame {frame} of {clip}: {r.stderr.strip()[-200:]}"
    return str(dest.as_posix()), via


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("The first form"):])
    ap.add_argument("previous", help="the storyboard of the episode before (episodes/ep01.json)")
    ap.add_argument("--out", help="the storyboard to write for the next episode (episodes/ep02.json); never written over")
    ap.add_argument("--title", help="the new episode's title (default: the earlier title, to be changed by hand)")
    ap.add_argument("--last-frame", action="store_true",
                    help="also save the last picture of the earlier episode's last segment under bible/handover/ (needs ffmpeg)")
    ap.add_argument("--check", metavar="EPISODE", help="compare the shared assets of this storyboard with the earlier one's; writes nothing")
    a = ap.parse_args()

    prev_path = Path(a.previous)
    prev = read(prev_path)
    if a.check:
        if a.out:
            die("--check compares two storyboards and writes nothing: leave --out away")
        check(prev, prev_path, Path(a.check))
        return
    if not a.out:
        die("give --out <the next episode's storyboard>, or --check <an episode> to compare")
    out = Path(a.out)
    if out.exists():
        die(f"{out} is already there and is not written over (its segments would be lost). To compare its assets with "
            f"{prev_path}: --check {out}")
    if out.resolve() == prev_path.resolve():
        die("--out is the earlier episode itself")

    new = {"title": a.title or prev.get("title", ""), "ratio": prev.get("ratio"), "style": prev.get("style"), "synopsis": ""}
    for kind in SHARED:
        if prev.get(kind) is not None:
            new[kind] = json.loads(json.dumps(prev[kind]))
    segs = [s for s in prev["segments"] if isinstance(s, dict)]
    last = segs[-1] if segs else None
    where = None
    if last is not None:
        observed = str(last.get("observed_end_state") or "").strip()
        planned = str(last.get("end_state") or "").strip()
        where = {"storyboard": prev_path.as_posix(), "title": prev.get("title", ""), "last_segment": last.get("id"),
                 "scene_id": last.get("scene_id"), "character_ids": last.get("character_ids") or [],
                 "ended_with": observed or planned, "ended_with_source": "observed" if observed else ("planned" if planned else "")}
        if a.last_frame:
            saved, how = last_frame(prev, prev_path, last, Path("bible/handover") / f"{prev_path.stem}_{last.get('id')}_last.png")
            if saved:
                where["last_frame"] = saved
        new["previous_episode"] = where
    new["segments"] = []
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(new, ensure_ascii=False, indent=1), encoding="utf-8")

    counts = ", ".join(f"{len(new.get(k) or [])} {k}" for k in SHARED if new.get(k))
    print(f"wrote {out}: {counts or 'no assets'} carried over from {prev_path} exactly as they are; no segments "
          f"({len(segs)} of the earlier episode stay where they are - their takes, picks and edit list are not touched)")
    left = [st for st in prev.get("stagings") or [] if isinstance(st, dict)]
    if left:
        print(f"not carried: the {len(left)} staging(s) of {prev_path.name} ("
              + ", ".join(f"{st.get('scene_id')} / {st.get('segment')}" for st in left[:6]) + (" ..." if len(left) > 6 else "")
              + ") - each says where people stand when that segment of the earlier episode opens. Write the opening positions "
                "of this episode's scenes anew in \"stagings\", bound to its own segments (validate_episode.py asks for one "
                "where a scene opens with two or more people)")
    # what the next episode will lean on: do the files exist, does everyone who spoke have a voice sample?
    talk = speakers(prev)
    for c in new.get("characters") or []:
        missing = [f for f in named_files(c) if not Path(f).is_file()]
        if missing:
            print(f"WARN  {c.get('id')}: {', '.join(missing[:4])} not found from here - run this in the project folder, or the "
                  f"pictures / samples this character rests on are gone")
        if str(c.get("id")) in talk and not c.get("voice_reference"):
            print(f"WARN  {c.get('id')} speaks in {prev_path.name} and has no voice_reference: nothing holds the voice from one "
                  f"episode to the next. Cut a sample from an accepted take of that episode first and write it into BOTH "
                  f"storyboards (references/audio-and-post.md §2, the passage on cutting a sample from a take)")
    for kind in ("scenes", "props"):
        for item in new.get(kind) or []:
            missing = [f for f in named_files(item) if not Path(f).is_file()]
            if missing:
                print(f"WARN  {kind[:-1]} {item.get('id')}: {', '.join(missing[:4])} not found from here")
    if where:
        print(f"the earlier episode ends with {where['last_segment']} (scene {where['scene_id']}): "
              + (f"\"{where['ended_with'][:200]}\" [{where['ended_with_source']}"
                 + (" - not looked at on the accepted take: observe_take.py does that" if where["ended_with_source"] == "planned" else "")
                 + "]" if where["ended_with"] else "no end state is written for it"))
        if a.last_frame:
            print(f"  last picture: {where.get('last_frame') or 'not saved - ' + how}" + (f"  (from {how})" if where.get("last_frame") else ""))
    print("next:")
    print(f"  1. write the segments into {out} (assets/agent-prompts/02-storyboard.md; give the model the earlier episode's "
          f"synopsis and the end state above). New characters / scenes: add them here with their pictures first.")
    print("  2. the first segment - if the story goes on in the same place and moment: put the end state above into its "
          "\"continuity\" as text (\"@observed\" reaches back inside one episode only)"
          + (", and name the saved picture as its \"first_frame\" when the same shot continues" if where and where.get("last_frame") else
             "; --last-frame saves the last picture for a \"first_frame\"")
          + ". A new place or a later time: leave \"continuity\" empty and open like any first segment.")
    print(f"  3. frame pictures (first_frame, keyframe) of this episode: give them names with the episode in them, e.g. "
          f"bible/{out.stem}_first_s01.png - bible/ is shared and the segments count from s01 again; a name the earlier "
          f"episode uses is refused by validate_episode.py. What plan_stills.py names itself (frame prompt files, scene "
          f"crops) carries {out.stem}_ for this episode.")
    print(f"  4. validate_episode.py {quoted(out)} ; then project_status.py {quoted(out)} - prompts, takes, selects and the edit "
          f"list of this episode get folders of their own, named after the file ({out.stem}): build_prompts.py {quoted(out)} "
          f"--out {quoted('prompts/' + out.stem)}. QC reports that share a folder (qc/probe, qc/sheets ...) are best given one per "
          f"episode: --out {quoted('qc/' + out.stem + '/probe')}.")
    print(f"  later, before generating: new_episode.py {quoted(prev_path)} --check {quoted(out)} lists every shared asset that no longer "
          f"reads the same in the two files.")


if __name__ == "__main__":
    _guarded(main)
