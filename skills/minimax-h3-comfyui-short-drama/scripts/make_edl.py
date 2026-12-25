#!/usr/bin/env python3
"""Build the edit decision list (EDL) for an episode from the storyboard and the selected takes.

    python3 make_edl.py episodes/ep01.json --selects selects/ep01 --out edit/ep01.edl.json
    python3 make_edl.py episodes/ep01.json --accepted --out edit/ep01_rough.edl.json      (rough cut from the accepted drafts)

"Selecting" a take means copying (or moving) the chosen, refined clip into the selects folder under a name that
starts with its segment id - one clip per segment. For every storyboard segment the script takes the first match of
    <selects>/<seg_id>.mp4, <selects>/<seg_id>_*.mp4, <selects>/<seg_id>/*.mp4,
    or any video under <selects> whose file name contains the segment id as a token
(or the clip named with --pick <seg_id>=<clip>, which also replaces an existing entry) -
counts its frames with ffprobe and writes one entry:

    in_frame   frames dropped at the head (default 2: H3 takes often open on a stray onset syllable)
    out_frame  exclusive end frame = frame count minus the declared end freeze
               (both count frames of the clip itself; src_fps records the clip's frame rate)
               (--freeze-tail seconds, applied to segments whose last shot has "end_hold": true,
               or to every segment with --freeze-tail-all)
    lines      the locked dialogue lines (speaker name + text) - subtitle text always comes from here;
               retime_subtitles.py adds "start" / "end" in seconds FROM THE SEGMENT'S IN POINT
    l_cut / j_cut, scene, audio ("native" = the take's own sound, or a path to a dialogue stem)

Everything downstream reads this single file: retime_subtitles.py (fills line times),
mix_episode.py (cuts, mixes, masters), export_capcut_draft.py / export_otio.py (editable projects).
Hand edits belong here too: nudge a cut, add "music" / "ambience", set an L-cut.
Re-running keeps your manual edits for segments that already exist in --out unless --overwrite is given
(--overwrite rebuilds the segment entries; name, ambience, music and loudness of the edit list stay). When an entry is
rebuilt, what was set by hand about its sound stays and is said: a separate sound file ("audio": a path), a
non-dialogue stem, a J-cut, a clip muted by hand. --pick on a clip of the same length also keeps the earlier cut
points and L-cut (the clip was replaced, the edit was not); --overwrite applies the rule again and names an earlier
cut that the rule does not give. A clip added to
the selects folder later does not replace a kept entry by itself - the script says that it is there and gives the
--pick that switches to it. Two clips for one segment in the selects folder are not guessed at: AMBIGUOUS, exit 2.

Each clip is compared with the take the storyboard records as accepted (observe_take.py): the accepted file itself and
a second pass of it (same prompt, references and seed) pass in silence; anything else - another seed, a draft made from
an earlier prompt, a segment without an accepted take - gets a WARN line. The edit list is written either way.

After the edit list is written, neighbouring segments that play in the same scene are compared in overall
brightness and tint (h3lib/look.py; needs ffmpeg, skipped without it). Where two sides of a cut differ, a "look:" line
says so and names the two ways on: see both sides (contact_sheet.py --edl) and choose another draft, or let the mix
even them out (mix_episode.py --match-scenes). An entry with "match": false set by hand is left out of that comparison
(the light changes there on purpose) and keeps the mark when the entry is built again.

Hand-offs. A segment whose storyboard `first_frame` is a picture taken out of the clip before it
(extract_tail_frame.py) opens on that picture, so the film has to leave the earlier clip AT the frame the picture
shows: every frame shown after it is followed by a step back. The script finds that frame by comparing the picture
file with the last two seconds of the earlier clip (h3lib/handoff.py; needs ffmpeg, skipped without it) and says
how many frames run past it ("hand-off:" lines). --cut-at-handoff ends the earlier segment there ("out_frame" =
that frame + 1, recorded as "handoff" in the entry) - unless one of its lines is not timed yet or ends after that
frame, which it says instead of cutting. Give the option on every rebuild that should keep the cut: the rule alone
would run the clip to its end again. A picture that no frame of that stretch shows (a painted first frame, a
frame of another clip) is no hand-off and is passed over in silence.

Needs ffprobe on PATH. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import edl as edl_lib  # noqa: E402
import handoff  # noqa: E402
import look  # noqa: E402
import takes as take_records  # noqa: E402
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

VIDEO_EXT = take_records.VIDEO_EXT


def probe(path: Path) -> dict:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-count_frames",
                        "-show_entries", "stream=nb_read_frames,r_frame_rate,width,height",
                        "-of", "json", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        st = json.loads(r.stdout)["streams"][0]
        num, den = st["r_frame_rate"].split("/")
        frames = int(st["nb_read_frames"])
    except Exception:  # noqa: BLE001
        sys.exit(f"ffprobe could not read {path}: {r.stderr.strip()[:200]}")
    a = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return {"frames": frames, "fps": float(num) / float(den or 1), "width": int(st["width"]),
            "height": int(st["height"]), "has_audio": bool(a.stdout.strip())}


def candidates(selects: Path, seg_id: str) -> list[Path]:
    """Every clip in the selects folder that belongs to this segment by its name: <id>.mp4, <id>_*.mp4, <id>/*.mp4, or
    the id as a word of the file name. One per segment is the rule; more than one is reported, not guessed at."""
    pools = [[selects / f"{seg_id}{e}" for e in sorted(VIDEO_EXT)], sorted(selects.glob(f"{seg_id}_*")),
             sorted((selects / seg_id).glob("*")) if (selects / seg_id).is_dir() else [],
             [p for p in sorted(selects.rglob("*")) if seg_id in re.split(r"[^A-Za-z0-9]+", p.stem)]]
    out: list[Path] = []
    for pool in pools:
        for p in pool:
            if p.suffix.lower() in VIDEO_EXT and p.is_file() and p not in out:
                out.append(p)
    return out


def find_clip(selects: Path, seg_id: str) -> Path | None:
    found = candidates(selects, seg_id)
    return found[0] if found else None


def keep_locked_lines(new: dict, before: dict | None) -> str:
    """An entry is built again (--pick, --overwrite): line times fixed by hand ("locked") are carried over when the
    clip is the same file content and starts on the same frame - then they are still true. Returns a sentence when
    locked times had to be left behind."""
    locked = [ln for ln in (before or {}).get("lines") or [] if ln.get("locked")]
    if not locked:
        return ""
    same = before.get("clip_sha") and before.get("clip_sha") == new.get("clip_sha") and before.get("in_frame") == new.get("in_frame")
    if not same:
        return (f"{len(locked)} line time(s) locked by hand in the earlier entry were not carried over: the clip or its in point is "
                f"another one, so those times no longer point at the words - run retime_subtitles.py and lock them again")
    for ln in new.get("lines") or []:
        old = next((o for o in locked if o.get("speaker") == ln.get("speaker") and o.get("text") == ln.get("text")), None)
        if old:
            ln.update({k: old[k] for k in ("start", "end", "locked", "gain_db") if k in old})
    return ""


DELIVERY = {"16:9": (1920, 1080), "9:16": (1080, 1920), "1:1": (1080, 1080), "4:3": (1440, 1080), "3:4": (1080, 1440),
            "21:9": (2520, 1080)}


def keep_hand_edits(new: dict, before: dict | None, picked: bool, rule) -> list[str]:
    """An entry is built again (--pick, --overwrite). Returns what to tell about the hand edits of the earlier entry.

    Sound: a separate sound file ("audio": a path), a non-dialogue stem, a J-cut and a clip muted by hand ("audio": null
    on a clip that has sound - told by the clip being the same file) stay in either case. The builder itself writes only
    "native" / null, no stem and no J-cut, so each of these was somebody's decision, and dropping one in silence would
    put the clip's own sound back into the film.
    Cut points and the L-cut are the builder's own fields. --pick replaces the clip, not the edit: on a clip of the same
    length the earlier values stay. --overwrite applies the rule again; a different earlier value is then named, so that
    a cut nudged by hand is not lost unseen. `rule(frames)` is what the builder writes for a clip of that many frames."""
    if not before:
        return []
    said = []
    old = before.get("audio")
    if isinstance(old, str) and old != "native":
        new["audio"] = old
        said.append(f'the sound of this segment stays {old} (set by hand in the earlier entry; it is cut at the same in and out '
                    f'points as the picture, so it has to start on the same frame as the clip) - write "audio": "native" to use '
                    f"the clip's own sound")
    elif (old is None and "audio" in before and new.get("audio") == "native"
          and before.get("clip_sha") and before.get("clip_sha") == new.get("clip_sha")):
        new["audio"] = None
        said.append('this segment stays silent ("audio": null was set by hand in the earlier entry)')
    if before.get("nondialogue"):
        new["nondialogue"] = before["nondialogue"]
        said.append(f"the non-dialogue stem of the earlier entry stays ({before['nondialogue']})")
    if float(before.get("j_cut") or 0):
        new["j_cut"] = before["j_cut"]
        said.append(f"the J-cut of the earlier entry stays ({before['j_cut']} s)")
    if before.get("match") is False:
        new["match"] = False
        said.append('"match": false of the earlier entry stays (this segment is not evened out with its neighbours)')
    for key in ("focus_x", "focus_y"):                        # which part of the picture a crop keeps: set by hand
        if before.get(key) is not None:
            new[key] = before[key]
            said.append(f'"{key}": {before[key]} of the earlier entry stays')
    # a line spoken again by the user ("audio" on the line): the recording belongs to the words, not to the clip
    dubbed = [ln for ln in before.get("lines") or [] if ln.get("audio")]
    for old_ln in dubbed:
        now_ln = next((ln for ln in new.get("lines") or []
                       if ln.get("speaker") == old_ln.get("speaker") and ln.get("text") == old_ln.get("text")), None)
        if now_ln is None:
            said.append(f'the recording {old_ln["audio"]} of the earlier entry is NOT carried over: its line ("{str(old_ln.get("text"))[:12]}") '
                        f"is no longer in the storyboard as it was")
            continue
        now_ln["audio"] = old_ln["audio"]
        if old_ln.get("audio_shift"):
            now_ln["audio_shift"] = old_ln["audio_shift"]
        said.append(f'the recording of the line "{str(old_ln.get("text"))[:12]}" stays ({old_ln["audio"]}) - it is laid where the '
                    f"line is spoken in the clip, so time the lines of this entry again (retime_subtitles.py) before mixing")
    was = {k: before.get(k) for k in ("in_frame", "out_frame", "l_cut")}
    now = {k: new.get(k) for k in was}
    if None in (was["in_frame"], was["out_frame"]):
        return said
    frames_differ = (was["in_frame"], was["out_frame"]) != (now["in_frame"], now["out_frame"])
    l_differs = was["l_cut"] is not None and was["l_cut"] != now["l_cut"]
    if not frames_differ and not l_differs:
        return said
    same_length = before.get("frames_total") == new.get("frames_total") and before.get("src_fps") == new.get("src_fps")

    def told(frames: bool, values: dict) -> str:
        return ", ".join(([f"frames [{values['in_frame']}, {values['out_frame']})"] if frames else [])
                         + ([f"L-cut {values['l_cut']} s"] if l_differs else []))

    made_for = before.get("handoff") if isinstance(before.get("handoff"), dict) else None
    if picked and same_length:
        new.update({k: v for k, v in was.items() if v is not None})
        if made_for:
            new["handoff"] = made_for
        said.append(f"the cut of the earlier entry stays ({told(frames_differ, was)}; the rule gives {told(frames_differ, now)}): "
                    f"the new clip has the same {new.get('frames_total')} frames, so --pick replaced the clip and left the edit. "
                    f"--overwrite applies the rule again")
        return said
    if made_for and not l_differs and was["in_frame"] == now["in_frame"] and was["out_frame"] == int(made_for.get("frame", -2)) + 1:
        return said        # that end was the hand-off frame (--cut-at-handoff), not a hand: the hand-off lines deal with it
    by_hand = (was["in_frame"], was["out_frame"]) != rule(int(before.get("frames_total") or 0))   # not what the rule writes
    if by_hand or l_differs:
        why = "this clip has another length" if not same_length else "--overwrite applies the rule again"
        said.append(f"the earlier entry had {told(by_hand, was)} on a clip of {before.get('frames_total')} frames, which is not what "
                    f"the rule gives - set by hand? This entry is built by the rule ({told(by_hand, now)}, "
                    f"{new.get('frames_total')} frames; {why}): set it again if the earlier value was meant")
    return said


def line_ends(entry: dict, earlier: dict | None) -> list[tuple[str, int | None]]:
    """[(text, the clip frame the line ends on, or None when nobody timed it)] for the lines of an entry. An entry built
    again in this run has lost the times retime_subtitles.py wrote; the earlier entry still has them, and they hold
    as long as it shows the same clip from the same in point."""
    fps = float(entry.get("src_fps") or 0) or 24.0
    first = int(entry.get("in_frame") or 0)
    same = bool(earlier) and earlier.get("clip_sha") and earlier.get("clip_sha") == entry.get("clip_sha") \
        and earlier.get("in_frame") == entry.get("in_frame")
    known = {(ln.get("speaker"), ln.get("text")): ln.get("end") for ln in (earlier.get("lines") or [])} if same else {}
    out = []
    for ln in entry.get("lines") or []:
        end = ln.get("end")
        if end is None:
            end = known.get((ln.get("speaker"), ln.get("text")))
        out.append((str(ln.get("text") or ""), None if end is None else first + int(round(float(end) * fps))))
    return out


def handoffs(segments: list, ep: dict, ep_path: Path, out_path: Path, before: dict, a) -> list[str]:
    """The joins where the later segment starts from a picture taken out of the earlier one's clip: what to say about
    each, after cutting the earlier segment at that frame when --cut-at-handoff asks for it (see the module text)."""
    board = {str(s.get("id")): s for s in ep.get("segments", [])}
    said = []
    for one, two in zip(segments, segments[1:]):
        if title_lib.is_card(one) or title_lib.is_card(two):
            continue                                         # a card stands between them: there is no join
        first = (board.get(str(two.get("id"))) or {}).get("first_frame")
        total, fps = int(one.get("frames_total") or 0), float(one.get("src_fps") or 0)
        if not first or not isinstance(first, str) or not total or not fps or one.get("out_frame") is None:
            continue
        picture = handoff.resolve_picture(first, ep_path)
        if picture is None:
            continue
        seg = board.get(str(one.get("id"))) or {}
        hold = a.freeze_tail_all or bool(seg.get("shots") and seg["shots"][-1].get("end_hold"))
        usable = total - (int(round(a.freeze_tail * fps)) if hold else 0)    # where the rule ends this clip
        try:
            found = handoff.find_in_clip(picture, edl_lib.resolve(out_path, one["video"]), fps, usable)
        except OSError:                                      # no ffmpeg on PATH
            return said
        was = one.get("handoff") if isinstance(one.get("handoff"), dict) else None
        if not found:
            if was:                                          # cut for a picture that is no longer the one the next segment starts from
                said.append(f"{one['id']} > {two['id']}: {one['id']} was ended at frame {was.get('frame')} for the picture {was.get('picture')}, "
                            f"and no frame of its last two seconds shows {first} as it is now - the end stays where it is "
                            f"(\"out_frame\": {one['out_frame']}); --overwrite applies the rule again")
            continue
        frame, out_now = int(found["frame"]), int(one["out_frame"])
        pair = f"{one['id']} > {two['id']}"
        if out_now == frame + 1:
            continue                                         # it ends on the picture already
        if out_now < frame + 1:
            if was and int(was.get("frame", -1)) != frame:   # ended for an earlier picture; the picture was taken again
                if a.cut_at_handoff:
                    one["out_frame"], one["handoff"] = frame + 1, {"picture": first, "frame": frame, "for": two["id"]}
                    said.append(f"{pair}: {first} is frame {frame} of {one['id']}'s clip now (it was frame {was.get('frame')} when "
                                f"the segment was last ended there) - {one['id']} ends at frame {frame} now")
                else:
                    said.append(f"{pair}: {one['id']} ends at frame {out_now - 1}, where an earlier {first} was taken from; the "
                                f"picture is frame {frame} of the clip now. --cut-at-handoff moves the end there")
            continue                                         # left before the picture by hand: the user's cut
        after = out_now - 1 - frame
        if after < 2 or found["at_cut"] < handoff.STEP:
            continue                                         # a frame or a step too small to see
        where = (f"{first} is frame {frame} of {one['id']}'s clip, and {one['id']} runs on to frame {out_now - 1}: the film shows "
                 f"{after} more frame(s) and then steps back to that picture")
        if not a.cut_at_handoff:
            said.append(f"{pair}: {where}. Leave {one['id']} at the picture - this command again with --cut-at-handoff "
                        f"(or \"out_frame\": {frame + 1} in its entry, which the next rebuild does not keep)")
            continue
        ends = line_ends(one, before.get(str(one.get("id"))))
        untimed = [text for text, end in ends if end is None]
        late = [(text, end) for text, end in ends if end is not None and end > frame + 1]
        if untimed:
            said.append(f"{pair}: NOT cut - {where}, but the line \"{untimed[0][:16]}\" of {one['id']} is not timed yet and may be "
                        f"spoken in those frames. Time the lines (retime_subtitles.py {out_path} ...), then run this again")
            continue
        if late:
            text, end = late[0]
            said.append(f"{pair}: NOT cut - {where}, but the line \"{text[:16]}\" of {one['id']} ends at frame {end}, after the "
                        f"picture: ending the segment there takes the end of the line. Take the picture after the line "
                        f"(extract_tail_frame.py) and make {two['id']} from it, or keep the step")
            continue
        one["out_frame"], one["handoff"] = frame + 1, {"picture": first, "frame": frame, "for": two["id"]}
        said.append(f"{pair}: {one['id']} ends at frame {frame}, the frame {first} was taken from - [{one.get('in_frame')}, {frame + 1}), "
                    f"{after} frame(s) less than before. The film is that much shorter: time the subtitles and mix again")
    return said


source_take, lines_of_take, script_drift, provenance = (take_records.source_take, take_records.lines_of_take,
                                                         take_records.script_drift, take_records.provenance)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("episode")
    ap.add_argument("--selects", help="folder holding one chosen (refined) clip per segment (not needed with --accepted)")
    ap.add_argument("--accepted", action="store_true",
                    help="a rough cut before the second pass: every segment uses the take the storyboard records as accepted "
                         "(the draft itself) instead of a clip from --selects. Give it its own file: --out edit/<episode>_rough.edl.json")
    ap.add_argument("--out", required=True)
    ap.add_argument("--fps", type=float, help="default: what the edit list at --out already has, else 24")
    ap.add_argument("--size", help="delivery size WxH. Default: the size the edit list at --out already has; for a new edit list "
                                   "the storyboard's `ratio` at 1080 lines (16:9 -> 1920x1080, 9:16 -> 1080x1920, 1:1 -> 1080x1080, "
                                   "4:3 -> 1440x1080, 3:4 -> 1080x1440, 21:9 -> 2520x1080). A second version of a finished film in "
                                   "another shape is a second edit list: --out edit/<episode>_9x16.edl.json --size 1080x1920")
    ap.add_argument("--in-place", action="store_true",
                    help="with --size: turn THIS edit list into the other shape (landscape <-> portrait) although it already has "
                         "subtitles - its subtitles, mix and exports are then made again in the new shape, over the old film's. "
                         "Without it such a change is refused: the usual wish is a second edit list beside the first")
    ap.add_argument("--lead-trim-frames", type=int, default=2)
    ap.add_argument("--freeze-tail", type=float, default=1.0, help="seconds of declared end freeze to cut")
    ap.add_argument("--freeze-tail-all", action="store_true", help="cut the freeze tail on every segment, not only end_hold ones")
    ap.add_argument("--l-cut", type=float, default=0.25, help="seconds the sound of a segment outlasts its picture")
    ap.add_argument("--pick", action="append", default=[], metavar="SEG=CLIP",
                    help="use this clip for this segment instead of looking in --selects (repeatable), e.g. --pick s03=takes/ep01/s03/s03_103/out.mp4")
    ap.add_argument("--overwrite", action="store_true", help="rebuild entries even if --out already has them")
    ap.add_argument("--cut-at-handoff", action="store_true",
                    help="where a segment starts from a picture taken out of the clip before it (its first_frame), end that "
                         "earlier segment at the frame the picture shows - not when one of its lines is untimed or ends later")
    ap.add_argument("--free-cut-from", metavar="EDIT_LIST",
                    help="start a cut of your own (a trailer, a recap) from this edit list: --out gets its entries, a name of its "
                         "own and the mark \"free_cut\": true. Which entries stay, in which order and from which frame to which "
                         "is then set by hand in that file - this script never rebuilds it")
    ap.add_argument("--storyboard-order", action="store_true",
                    help="the segments were reordered in the storyboard after the edit list was made: put its entries in the "
                         "new order (without this, a list in another order than the storyboard is left untouched)")
    a = ap.parse_args()

    ep_path = Path(a.episode)
    from storyboard import read_checked                  # a text where a list of objects belongs: one line, no traceback
    ep = read_checked(ep_path)
    names = {c["id"]: c.get("name", c["id"]) for c in ep.get("characters", [])}
    out_path = Path(a.out)
    # the earlier edit list: its entries are kept unless --overwrite / --pick rebuilds them; its name, size, frame rate,
    # ambience, music, loudness and subtitle record are the project's settings and stay in either case
    prev = json.loads(out_path.read_text(encoding="utf-8")) if out_path.exists() else {}
    had = (int(prev["width"]), int(prev["height"])) if prev.get("width") and prev.get("height") else None
    # a second edit list of the same episode (edit/ep01_9x16.edl.json, edit/ep01_rough.edl.json) is another film: its own
    # name, so that its editor draft and its files do not land on those of the first
    own_name = out_path.name[:-len(".edl.json")] if out_path.name.endswith(".edl.json") else out_path.stem
    second = own_name != ep_path.stem and own_name.startswith(ep_path.stem)
    if a.size:
        try:
            w, h = (int(x) for x in a.size.lower().split("x"))
        except ValueError:
            sys.exit(f"--size takes WIDTHxHEIGHT in pixels, e.g. 1920x1080 or 1080x1920 - got {a.size}")
        turned = bool(had) and abs((w / h) / (had[0] / had[1]) - 1) > 0.02
        if had and had != (w, h) and turned and prev.get("subtitles") and not second and not a.in_place:
            beside = out_path.parent / (ep_path.stem + ("_9x16" if (w, h) == (1080, 1920) else f"_{w}x{h}") + ".edl.json")
            sys.exit(f"--size {w}x{h} would turn {out_path} - the edit list of a {had[0]}x{had[1]} film that already has subtitles - "
                     f"into another shape in place: its subtitles, its mix and its exports would then be made again over the "
                     f"{had[0]}x{had[1]} film's. Nothing was written.\n"
                     f"  to make the {w}x{h} film BESIDE the other one (the usual wish): copy {out_path} to {beside} and run this "
                     f"command with --out {beside}\n"
                     f"  to really turn this edit list: add --in-place")
        if had and had != (w, h):
            print(f"note: the delivery size of {out_path} changes from {had[0]}x{had[1]} to {w}x{h}. Subtitles are laid out for a "
                  f"frame size: run retime_subtitles.py on this edit list again before mixing."
                  + ("" if second else f" (To go back: --size {had[0]}x{had[1]}. To keep the {had[0]}x{had[1]} film and make this "
                                       f"one beside it, go back first, then copy this edit list to "
                                       f"{out_path.parent / (ep_path.stem + f'_{w}x{h}.edl.json')} and run this command on the copy)"))
    elif had:
        w, h = had
    else:
        w, h = DELIVERY.get(str(ep.get("ratio") or ""), (1920, 1080))
        if (w, h) != (1920, 1080):
            print(f"delivery size {w}x{h} (the storyboard's ratio is {ep.get('ratio')}; --size sets another)")
    if a.free_cut_from:
        src_path = Path(a.free_cut_from)
        if out_path.exists():
            sys.exit(f"{out_path} is already there: a free cut is edited by hand and never built again. To start over, delete the "
                     f"file first. Nothing was written.")
        try:
            src = json.loads(src_path.read_text(encoding="utf-8"))
            taken = [json.loads(json.dumps(s)) for s in src["segments"] if not title_lib.is_card(s)]
        except (OSError, ValueError, KeyError) as e:
            sys.exit(f"cannot read the edit list {src_path}: {e}")
        if out_path.resolve() == src_path.resolve():
            sys.exit("--free-cut-from and --out are the same file")
        for s in taken:                                      # line times belong to an in point: this cut sets its own
            s.pop("subtitles_in_frame", None)
            for ln in s.get("lines") or []:
                for key in ("start", "end", "coverage", "confidence", "adjusted_s", "previous_start", "needs_review", "locked"):
                    ln.pop(key, None)
        cut = {"name": own_name, "free_cut": True, "title": src.get("title", ep.get("title", "")),
               "fps": float(src.get("fps") or 24.0),
               "width": w if a.size else int(src.get("width") or w), "height": h if a.size else int(src.get("height") or h),
               "episode": str(ep_path), "segments": taken,
               "ambience": src.get("ambience", {}), "music": src.get("music"),
               "loudness": src.get("loudness", {"dialogue_lufs": -16, "program_lufs": -14, "true_peak": -1.5})}
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(cut, ensure_ascii=False, indent=1), encoding="utf-8")
        _f, _p, total = edl_lib.timeline(cut)
        print(f"wrote {out_path}: a free cut named {own_name}, {len(taken)} entr{'y' if len(taken) == 1 else 'ies'} from {src_path}, "
              f"{total / _f:.3f}s as it stands. It is yours to cut, in the file itself:")
        print("  - order: the film plays the entries in the order they stand in \"segments\"; take out the ones you do not want")
        print("  - length: \"in_frame\" / \"out_frame\" count frames of the clip (out is exclusive); a trailer's shots are 1-3 s")
        print("  - the same segment twice: copy its entry, give the copy another \"id\" (s02_b) and \"segment\": \"s02\"")
        print("  - lines: an entry keeps its \"lines\"; retime_subtitles.py leaves out the ones not spoken inside the new range")
        print("  - music: \"music\" of this file (the first list's was copied); titles and cards were not copied: add_titles.py")
        print(f"  then: retime_subtitles.py {out_path} --out subs/{own_name} (if it has lines), mix_episode.py {out_path} --out "
              f"final/{own_name}.mp4. make_edl.py leaves this file alone from now on.")
        return
    a.fps = a.fps or float(prev.get("fps") or 24.0)
    before = {s["id"]: s for s in prev.get("segments", [])}
    # a cut made by hand - marked as one, or recognisable as one - is not rebuilt: the storyboard's sequence would replace it
    theirs = [str(s.get("id")) for s in prev.get("segments", []) if not title_lib.is_card(s)]
    board = [str(s.get("id")) for s in ep.get("segments", [])]
    twice = sorted({x for x in theirs if theirs.count(x) > 1})
    known = [x for x in theirs if x in board]
    if prev.get("free_cut"):
        print(f"{out_path} is a free cut (\"free_cut\": true): its entries are chosen and ordered by hand, and building it "
              f"again would put the storyboard's sequence in their place. Nothing was written. A clip that was replaced: set "
              f"\"video\" (and the frames) of its entry by hand, or start the cut again with --free-cut-from.", file=sys.stderr)
        sys.exit(2)
    if twice:
        print(f"{out_path} holds {', '.join(twice)} more than once: that is a cut made by hand, and building it again would keep "
              f"one entry of each and put them in the storyboard's order. Nothing was written. If it is a cut of your own (a "
              f"trailer), mark it - add \"free_cut\": true to the file, and give each repeated entry its own \"id\" (s02_b) plus "
              f"\"segment\": \"s02\" - and this script leaves it alone.", file=sys.stderr)
        sys.exit(2)
    if known != [x for x in board if x in known] and not a.storyboard_order:
        print(f"the entries of {out_path} are in another order ({', '.join(known)}) than the storyboard's segments "
              f"({', '.join(x for x in board if x in known)}). Nothing was written. Were the segments reordered in the storyboard? "
              f"Then run this again with --storyboard-order. Is this list a cut of your own (a trailer)? Then mark it - add "
              f"\"free_cut\": true to the file - and this script leaves it alone.", file=sys.stderr)
        sys.exit(2)
    old = {} if a.overwrite else before

    if not a.selects and not a.accepted:
        # an edit list that already has every segment (or gets the rest named with --pick) needs no folder to look in:
        # its entries are kept and checked again, only the settings given on this command line change
        named = {item.partition("=")[0].strip() for item in a.pick}
        open_ = [seg["id"] for seg in ep["segments"] if seg["id"] not in before and seg["id"] not in named]
        if open_:
            sys.exit("give --selects <folder with one chosen clip per segment>, or --accepted for a rough cut from the accepted takes"
                     + (f" - {out_path} has no entry yet for {', '.join(open_[:6])}{' ...' if len(open_) > 6 else ''}"
                        f" (--pick <segment>=<clip> names a clip directly)" if before or named else ""))
    selects = Path(a.selects) if a.selects else Path("(no --selects folder)")
    picks = {}
    for item in a.pick:
        k, _, v = item.partition("=")
        if not Path(v).exists():
            sys.exit(f"--pick {k}: clip not found: {v}")
        picks[k.strip()] = Path(v)
    if a.accepted:
        # the accepted takes themselves, as they lie in takes/: what the film is before any second pass
        mine = {seg["id"]: take_records.accepted_clip(seg.get("accepted_take") or {}, ep_path) for seg in ep["segments"]}
        if not any(mine.values()) and not picks:
            sys.exit("--accepted: the storyboard records no accepted take that is on disk. A take is accepted with "
                     "observe_take.py <clip> --episode <storyboard> --segment <id> --write \"<what its last frames show>\" "
                     "(or --as-planned); until then --pick <segment>=<clip> names the clips one by one")
        other = [f"{sid}: {before[sid].get('video')}" for sid, clip in mine.items()
                 if clip and sid in before and sid not in picks and before[sid].get("video")
                 and Path(str(before[sid]["video"])).resolve() != clip.resolve()]
        if other and not a.overwrite:
            sys.exit(f"{out_path} already holds other clips than the accepted takes ({'; '.join(other[:3])}{' ...' if len(other) > 3 else ''}): "
                     f"--accepted would put the drafts in their place. A rough cut gets its own file "
                     f"(--out {out_path.with_name(out_path.name.split('.')[0] + '_rough.edl.json')}); "
                     f"to replace these entries on purpose add --overwrite")
        for sid, clip in mine.items():
            if clip and sid not in picks:
                picks[sid] = clip
    segments, missing, doubts, untraced, replaced, ambiguous, drifted = [], [], [], [], [], [], []
    any_accepted = any(seg.get("accepted_take") for seg in ep["segments"])

    def check(seg: dict, clip: Path, entry: dict, kept: bool = False) -> None:
        level, doubt = provenance(seg, clip, ep_path)
        if level == "WARN" and not any_accepted:
            level = ""                                       # an episode made without observe_take.py: said once, below
        entry.pop("take_check", None)
        if level:
            (doubts if level == "WARN" else untraced).append(seg["id"])
            where = f" (entry kept from {out_path.name}: {clip})" if kept else ""
            print(f"  {level} {seg['id']}{where}: {doubt}")
        if level == "WARN":
            entry["take_check"] = doubt                      # mix_episode.py repeats it: the master should not pass in silence

    def also_there(seg: dict, used: Path) -> None:
        """Clips of this segment in the selects folder that the edit does not use: say what each one is. A rough cut's
        clip left there is offered back by name on every run, and --overwrite would put it into the film."""
        sid = seg["id"]
        for c in candidates(selects, sid):
            if used.exists() and c.resolve() == used.resolve():
                continue
            level, why = provenance(seg, c, ep_path)
            if level == "WARN" and any_accepted:
                print(f"  note {sid}: {selects} also holds {c.name}, which is not the accepted take nor a second pass of it "
                      f"({why[:150]}). It is not used - take it out of the folder, so that nothing picks it up again")
            elif level == "note":
                print(f"  note {sid}: {selects} also holds {c.name} (nothing says what it was made from); the edit uses {used}. "
                      f"To use it instead: --pick {sid}={c}")
            else:
                print(f"  note {sid}: the edit list uses {used}; {selects} also holds {c.name}. To use it instead: --pick {sid}={c}")

    def in_selects(clip: Path) -> bool:
        try:
            clip.resolve().relative_to(selects.resolve())
            return True
        except ValueError:
            return False

    def words(seg: dict, entry: dict) -> None:
        """What this entry's subtitles will show against what the clip speaks and what the storyboard says now: the text
        is the entry's own copy, taken from the storyboard when the entry is built - a kept entry does not follow a
        later edit of the storyboard, a rebuilt one takes words the clip may not speak."""
        if not str(seg.get("status") or "").startswith("accepted"):
            return
        for level, why in take_records.subtitle_text_notes(entry, seg, ep_path):
            print(f"  {'note' if level == 'note' else 'WARN'} {seg['id']}: {why}")
            if level != "note" and seg["id"] not in drifted:
                drifted.append(seg["id"])

    for seg in ep["segments"]:
        sid = seg["id"]
        drift = script_drift(seg, ep_path, before.get(sid))
        if drift:
            drifted.append(sid)
            print(f"  WARN {sid}: {drift}")
        if sid in old and sid not in picks:
            segments.append(old[sid])
            if not drift:                                    # said once: the line above names both versions already
                words(seg, old[sid])
            kept_clip = Path(str(old[sid].get("video") or ""))
            if kept_clip.is_file():                          # the accepted take may have changed since this entry was made
                check(seg, kept_clip, old[sid], kept=True)
                was = old[sid].get("clip_sha")
                if was and was != edl_lib.clip_sha(kept_clip):
                    replaced.append(sid)
                    print(f"  WARN {sid} (entry kept from {out_path.name}): {kept_clip} has other content than when this entry was made - "
                          f"its in / out frames and line times were measured on the old clip. Rebuild the entry: --pick {sid}={kept_clip}")
            also_there(seg, kept_clip)                       # a clip added to selects/ later does not replace a kept entry by itself
            continue
        found = [picks[sid]] if sid in picks else candidates(selects, sid)
        earlier = Path(str((before.get(sid) or {}).get("video") or ""))
        if a.overwrite and sid not in picks and earlier.is_file() and not in_selects(earlier):
            # the entry was made from a clip named with --pick (a take in its own folder): --overwrite measures that clip
            # again, it does not fall back to whatever lies in the selects folder
            found = [earlier]
            print(f"  note {sid}: rebuilt from {earlier} (the clip this entry was picked from)"
                  + (f", not from {selects}" if a.selects else ""))
        if len(found) > 1:                                   # which of them is the film? not for this script to guess
            ambiguous.append(sid)
            kinds = {c: provenance(seg, c, ep_path)[0] for c in found}
            clean = [c for c in found if kinds[c] == ""]         # the accepted take, a second pass of it, or a copy of either
            said = ", ".join(c.name + (" (the accepted take or a second pass of it)" if kinds[c] == "" else
                                       " (not the accepted take)" if kinds[c] == "WARN" and any_accepted else "") for c in found)
            offer = clean[-1] if clean else found[-1]
            print(f"AMBIGUOUS {sid}: {len(found)} clips in {selects} belong to this segment ({said}) - "
                  f"one per segment. Take out the ones that are not the final clip, or name it: --pick {sid}={offer}")
            if sid in before:
                segments.append(before[sid])                 # the entry of the earlier edit list stays until it is decided
            continue
        clip = found[0] if found else None
        if clip is None:
            missing.append(sid)
            continue
        info = probe(clip)
        if abs(info["fps"] - a.fps) > 0.01:
            print(f"NOTE {sid}: clip is {info['fps']:.3f} fps, timeline is {a.fps:g} fps - mix_episode.py conforms it "
                  f"(frame numbers in the EDL stay in clip frames; src_fps records the clip rate)")
        hold = a.freeze_tail_all or bool(seg["shots"] and seg["shots"][-1].get("end_hold"))
        cut = int(round(a.freeze_tail * info["fps"])) if hold else 0
        in_f = min(a.lead_trim_frames, max(0, info["frames"] - 1))
        out_f = max(in_f + 1, info["frames"] - cut)
        lines = []
        for sh in seg["shots"]:
            for d in sh.get("dialogue", []):
                lines.append({"speaker": d["speaker"], "name": "旁白" if d["speaker"] == "narrator" else names.get(d["speaker"], d["speaker"]),
                              "text": d["text"], "shot": sh["index"], **({"en": d["en"]} if d.get("en") else {})})
        segments.append({"id": sid, "video": str(clip), "clip_sha": edl_lib.clip_sha(clip), "frames_total": info["frames"],
                         "src_fps": round(info["fps"], 4), "src_size": f"{info['width']}x{info['height']}",
                         "in_frame": in_f, "out_frame": out_f,
                         "audio": "native" if info["has_audio"] else None, "nondialogue": None,
                         "l_cut": a.l_cut if lines else 0.0, "j_cut": 0.0, "scene": seg.get("scene_id"), "lines": lines})
        print(f"{sid}: {clip.name} {info['width']}x{info['height']}, {info['frames']} frames -> use [{in_f}, {out_f}) = "
              f"{(out_f - in_f) / info['fps']:.3f}s{' (end freeze cut)' if cut else ''}, {len(lines)} line(s)")
        def rule(total: int, cut=cut) -> tuple[int, int]:      # what this run writes for a clip of `total` frames
            first = min(a.lead_trim_frames, max(0, total - 1))
            return first, max(first + 1, total - cut)
        for kept in keep_hand_edits(segments[-1], before.get(sid), sid in picks, rule):
            print(f"  note {sid}: {kept}")
        lost = keep_locked_lines(segments[-1], before.get(sid))
        if lost:
            print(f"  note {sid}: {lost}")
        check(seg, clip, segments[-1])
        if not drift:
            words(seg, segments[-1])
        elif any(level == "STOP" for level, _why in take_records.subtitle_text_notes(segments[-1], seg, ep_path)):
            # rebuilt while the storyboard's line is not what the take speaks: the entry now carries the storyboard's words.
            # (Not when a line was only taken OUT of the storyboard: every subtitle that is left is spoken by the clip.)
            print(f"  WARN {sid}: this entry was built with the storyboard's line as it is now - its subtitle shows words the "
                  f"clip was not made to speak, and mix_episode.py ends with exit code 4 until the line above is settled")
        if not in_selects(clip) or len(candidates(selects, sid)) > 1:
            also_there(seg, clip)

    # cards (add_titles.py) are no segments of the storyboard: each goes back behind the segment it stood after
    for card in [s for s in prev.get("segments", []) if title_lib.is_card(s)]:
        ids = [e["id"] for e in segments]
        after = str(card["card"].get("after") or "")
        if card["id"] == "card_end" or after not in ids:
            if card["id"] != "card_end" and segments:
                print(f"  note {card['id']}: the segment it stood after ({after}) is not in the edit list - the card is kept at the end; "
                      f"move or remove it: add_titles.py {out_path} --list")
            segments.append(card)
        else:
            segments.insert(ids.index(after) + 1, card)
    for line in title_lib.card_notes({"segments": segments, "titles": prev.get("titles")}, out_path):
        print(f"  WARN {line}")
    handed = handoffs(segments, ep, ep_path, out_path, before, a)
    if handed:
        print("hand-off: a segment that starts from a picture taken out of the clip before it -")
        for line in handed:
            print(f"  {line}")

    name = prev.get("name") or (own_name if second else ep_path.stem)
    if second and name == ep_path.stem:
        # a copy of the episode's first edit list, still carrying that list's name
        name = own_name
        print(f"note: this edit list is named {own_name} from now on (it carried the name of {ep_path.stem}'s first edit list - "
              f"a copy of it, or a list written before edit lists were named after their file): its editor draft gets that name "
              f"and does not land on the other one")
        theirs = (prev.get("subtitles") or {}).get("files") or []
        other = edl_lib.owned_elsewhere({}, out_path, theirs) if theirs else ""
        if other:                                            # the record names the OTHER film's subtitle files
            prev = {k: v for k, v in prev.items() if k != "subtitles"}
            print(f"note: the subtitles record it carried names the files of {other} ({', '.join(str(f) for f in theirs[:2])}) and "
                  f"was dropped - this list gets its own: retime_subtitles.py {out_path} --out "
                  f"{(Path(str(theirs[0])).parent / own_name).as_posix()}")
        # a record that names files no other list names is this list's own (a second edit list written before lists
        # were named after their file): it stays
    edl = {"name": name,
           "title": ep.get("title", ""), "fps": a.fps, "width": w, "height": h,
           "episode": str(ep_path),                          # mix_episode.py compares the clips with it again, at mix time
           "segments": segments,
           "ambience": prev.get("ambience", {}),
           "music": prev.get("music"),
           "loudness": prev.get("loudness", {"dialogue_lufs": -16, "program_lufs": -14, "true_peak": -1.5})}
    if prev.get("subtitles"):
        edl["subtitles"] = prev["subtitles"]
    for key in ("titles", "title_style"):                    # words on the picture (add_titles.py): the project's, like the music
        if prev.get(key):
            edl[key] = prev[key]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    _fps, _plan, total = edl_lib.timeline(edl)
    print(f"wrote {out_path}: {len(segments)} segment(s), {total} frames = {total / a.fps:.3f}s")
    sizes: dict[str, list[str]] = {}
    shapes = edl_lib.shape_notes(segments, int(edl["width"]), int(edl["height"]))
    other_shape = {line.split(":", 1)[0] for line in shapes}  # a clip of another shape is no unrefined draft: it has its own line
    for e in segments:                                       # one size for the whole film, or some segments were left unrefined
        if e.get("src_size") and e["id"] not in other_shape:
            sizes.setdefault(e["src_size"], []).append(e["id"])
    if len(sizes) > 1:
        biggest = max(sizes, key=lambda z: int(z.split("x")[0]) * int(z.split("x")[1]))
        rest = "; ".join(f"{z}: {', '.join(ids)}" for z, ids in sizes.items() if z != biggest)
        print(f"note: the clips are not all the same size - {biggest}: {', '.join(sizes[biggest])}; {rest}. mix_episode.py scales "
              f"everything to the delivery size, so a smaller clip is shown enlarged: if it is a draft whose refine was not made or "
              f"not picked, the film will be soft there")
    for line in shapes:
        print(f"WARN {line}")
    try:
        found = look.plan(edl, lambda q: edl_lib.resolve(out_path, q))
    except OSError:                                          # no ffmpeg on PATH: the edit list itself needs only ffprobe
        found = None
    differ = look.lines(found) if found else []
    if differ:
        print("look: neighbouring segments of one scene that differ in overall brightness, tint or contrast -")
        for line in differ:
            print(f"  {line}")
        print(f"  These numbers describe the whole frame (a close-up and a wide shot differ in them with the light unchanged). "
              f"See both sides of each cut: python {Path(__file__).resolve().parent / 'contact_sheet.py'} --edl {out_path}. "
              f"A real jump: another draft of that segment before the second pass, or mix_episode.py --match-scenes on the "
              f"finished clips (references/qc-and-assembly.md section 3)")
    if doubts:
        print(f"CHECK: {', '.join(doubts)} - the clip in the edit is not a clean second pass of the take that was accepted "
              f"(WARN lines above say what it is). To use another clip: --pick <segment>=<clip> (rebuilds that segment's entry only)")
    if not any_accepted:
        print("note: the storyboard records no accepted takes (observe_take.py was not used), so the clips are taken as given")
    if missing and not a.selects:
        print(f"MISSING: {', '.join(missing)} - no accepted take on disk for these (observe_take.py records one; "
              f"--pick <segment>=<clip> names a clip directly)")
    elif missing:
        print(f"MISSING selected clips for: {', '.join(missing)} (looked under {selects}) - {out_path} was written with the "
              f"{len(segments)} segment(s) that have a clip; give the others one each with --pick <segment>=<clip> (one command "
              f"can carry several --pick, and entries that are there stay). Exit code 2 until every segment has a clip")
    if ambiguous:
        print(f"NOT DECIDED: {', '.join(ambiguous)} - more than one clip each (AMBIGUOUS lines above); the edit list "
              + ("keeps their earlier entries" if all(x in before for x in ambiguous) else "has no entry for them yet") + " until you choose")
    if missing or ambiguous:
        sys.exit(2)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
