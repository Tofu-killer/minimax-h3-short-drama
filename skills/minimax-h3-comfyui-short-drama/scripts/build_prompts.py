#!/usr/bin/env python3
"""Turn a validated episode JSON into one prompt + ordered media list per segment.

    python3 build_prompts.py episodes/ep01.json --out prompts/ep01

Writes <out>/<segment_id>.txt (the final H3 prompt with <Subject N>/<Picture N>
labels filled in) and <out>/<segment_id>.media.json: the frame count on the model's
17k+5 grid and the ordered list of {"type","path","role"} - this order IS the
<Picture N> / <Audio N> numbering. comfy_submit.py --media <that file> puts the prompt,
the frame count and the references into the workflow in exactly this order.  Also writes <out>/planned_cues.srt:
the PLANNED dialogue timings, for previews only (the real subtitles come from retime_subtitles.py after assembly).

A storyboard with validation errors is not built; --force builds it anyway (warnings never block).
A ref2va segment in which nothing has a reference picture or a voice sample is built as plain text-to-video.

A segment whose `continuity` starts with "@observed" opens from where the previous segment's ACCEPTED take
really ended (observe_take.py writes that back into the episode). Until that exists the segment is not
built - use --allow-planned for drafts, and --only s03,s04 to (re)build single segments.

Every build says, per segment, whether the prompt is [unchanged] or [CHANGED] against the files that were there,
and - each time, not only on the build that changed it - how many finished takes in takes/<name of --out>/<segment>
were made from another prompt or other references than the segment has now. Those takes do not show what the
prompt now asks for: re-make them, or look at the one you want and accept it knowingly (observe_take.py --stale-ok).

A prompt file (or media.json) that somebody edited after it was built is NOT replaced: the build leaves it as it is,
shows what the file says differently from the storyboard, and writes the other segments. The storyboard is what every
other step reads, so the lasting fix is to put the change into the storyboard and build again; --discard-edits replaces
the edited files with what the storyboard gives. (Each build records a fingerprint of what it wrote in the media.json;
files built by an earlier version of this script carry none and are replaced as before.) When the storyboard has
changed as well since that build, the segment is listed under NOT BUILT and the exit code is 1.
"""
import argparse, difflib, json, sys
from pathlib import Path
sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
from storyboard import NotObservedYet, load_episode, validate_episode, effective_continuity, frames_for_seconds, voice_plan, handover_state, missing_media  # noqa: E402
import prompt_builder  # noqa: E402
import takes as take_records  # noqa: E402
from prompt_builder import build, dialogue_cues  # noqa: E402


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()


def srt_time(t: float) -> str:
    h, m = divmod(int(t), 3600); m, s = divmod(m, 60)
    ms = int(round((t - int(t)) * 1000))
    if ms >= 1000:
        return srt_time(int(t) + 1.0)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def said_differently(built: str, on_disk: str, limit: int = 4) -> list[str]:
    """What a prompt file says that the build would not write, in short phrases (word level, with the words before for orientation)."""
    a, b = built.split(), on_disk.split()
    out = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        gone, came = " ".join(a[i1:i2])[:160], " ".join(b[j1:j2])[:160]
        after = " ".join(a[max(0, i1 - 5):i1])
        where = f' (after "...{after}")' if after else " (at the start)"
        if tag == "insert":
            out.append(f'the file adds "{came}"{where}')
        elif tag == "delete":
            out.append(f'the file leaves out "{gone}"{where}')
        else:
            out.append(f'the file says "{came}" where the storyboard gives "{gone}"')
    return out[:limit] + ([f"and {len(out) - limit} more difference(s)"] if len(out) > limit else [])


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("episode")
    ap.add_argument("--out", required=True)
    ap.add_argument("--force", action="store_true", help="build even if validation fails")
    ap.add_argument("--allow-planned", action="store_true",
                    help='drafts only: a continuity of "@observed" may use the previous segment\'s PLANNED end_state '
                         "when its accepted take has not been observed yet")
    ap.add_argument("--only", help="comma-separated segment ids to build (others are left untouched)")
    ap.add_argument("--discard-edits", action="store_true",
                    help="replace prompt files that were edited by hand after the last build (default: such a file is left "
                         "as it is and reported)")
    a = ap.parse_args()
    ep = load_episode(a.episode)
    problems = [p for p in validate_episode(ep) if ": WARN " not in p]
    if problems and not a.force:
        print("validation failed, fix first (or --force):"); [print(" -", p) for p in problems]
        sys.exit(1)
    prompt_builder.ALLOW_PLANNED = a.allow_planned
    only = set(a.only.split(",")) if a.only else None
    out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    blocked, waiting = [], []
    kept = []
    kept_stale = []
    edited = []                                              # segments whose files somebody changed after the last build
    takes_root = Path("takes") / out.resolve().name          # where comfy_submit.py --media puts a segment's takes by default
    for seg in ep.segments:
        if only and seg.id not in only:
            continue
        if seg.status.startswith("accepted") and not only and (out / f"{seg.id}.txt").exists():
            kept.append(seg.id)        # its take was rendered from these files: a same-seed refine run needs them unchanged
            sent = take_records.Sent(out / f"{seg.id}.media.json")
            if sent.other(*take_records.accepted_as_take(seg.accepted_take or {}, Path(a.episode))):
                kept_stale.append(seg.id)
            continue
        try:
            _text, source = effective_continuity(ep, seg, a.allow_planned)
            bp = build(ep, seg)
        except NotObservedYet as e:
            waiting.append(str(e) + (f" (the {seg.id} files in {out} are from an earlier build and were left as they are)"
                                     if (out / f"{seg.id}.txt").exists() else ""))
            continue
        except ValueError as e:
            blocked.append(str(e))
            continue
        except FileNotFoundError as e:                 # a reference file named in the storyboard is not on disk
            gone = missing_media(ep, seg, Path(a.episode).resolve().parent)
            blocked.append(f"{seg.id}: not on disk: {', '.join(gone) if gone else e} (as the storyboard writes "
                           f"{'them' if len(gone) > 1 else 'it'}; a relative name is looked for in the folder this runs from - the "
                           f"project root, where the other pictures of the project are - and then beside the storyboard). Make the "
                           f"file (pictures: plan_stills.py lists each with its command) or fix the name in the storyboard; "
                           f"validate_episode.py lists every missing file at once")
            continue
        text = next(c["text"] for c in bp.content if c["type"] == "text")
        # reference paths as they are from the project root (the folder every script runs from): a project that is moved
        # to another drive or machine keeps working, and so do the copies kept beside each take
        media = [dict(c, path=take_records.portable(c["path"])) if c.get("path") else c for c in bp.content if c["type"] != "text"]
        frames = frames_for_seconds(seg.duration)
        target = out / f"{seg.id}.txt"
        media_file = out / f"{seg.id}.media.json"
        before = take_records.read_prompt(target) if target.exists() else None
        try:
            old_spec = json.loads(media_file.read_text(encoding="utf-8-sig"))
            old_spec = old_spec if isinstance(old_spec, dict) else None
        except (OSError, json.JSONDecodeError):
            old_spec = None
        # the state the earlier build opened from: only a change of THAT makes the first frame stale
        opened_before = ((old_spec or {}).get("opens_from") or {}).get("sha")
        spec = {"segment": seg.id, "mode": bp.mode or seg.mode, "ratio": ep.ratio, "duration": seg.duration, "frames": frames,
                "effective_seconds": round(frames / 24, 3),
                "prompt_file": f"{seg.id}.txt", "labels": bp.labels, "media": media,
                # per shot: the words that come from that shot's own fields (framing, action, performance, camera, lines) -
                # lint_prompt.py judges a shot's length on these, not on the set-up and end state the builder adds
                "shot_words": {str(k): v for k, v in bp.own_words.items()}}
        if source != "authored":            # which state of the previous segment this prompt opens from (observe_take.py compares it later)
            kind, prev_id = source.split(":", 1)
            spec["opens_from"] = {"segment": prev_id, "source": kind, "sha": take_records.text_sha(handover_state(ep, seg, a.allow_planned))}
        # what this build writes, recorded in the file itself: the next build can then tell a file that a person
        # changed from one that only an older storyboard explains
        spec["built_sha"] = take_records.text_sha(text)
        spec["built_spec_sha"] = take_records.spec_fingerprint(spec)
        touched = take_records.hand_edited(media_file) if old_spec else []
        # does each file a person changed say exactly what the storyboard gives now? (The edit was written into the
        # storyboard - what the tool asks for.) A file nobody touched is the builder's own record and is simply written
        # again: the words counted per shot change with the text, and that is not a second edit
        says_now = {target.name: before is not None and take_records.text_sha(before) == spec["built_sha"],
                    media_file.name: old_spec is not None and take_records.spec_fingerprint(old_spec) == spec["built_spec_sha"]}
        agree = bool(touched) and all(says_now.get(n, False) for n in touched)
        what = []                                                      # what the edited files say that this build would not write
        if touched and not agree:
            what = said_differently(text, before) if target.name in touched and before is not None else []
            if media_file.name in touched:
                then = {k: v for k, v in old_spec.items() if k not in take_records.FINGERPRINTS}
                now_ = {k: v for k, v in json.loads(json.dumps(spec)).items() if k not in take_records.FINGERPRINTS}
                keys = sorted(k for k in set(then) | set(now_) if then.get(k) != now_.get(k))
                what.append(f"{media_file.name} differs in: {', '.join(keys) if keys else 'nothing the storyboard gives'}")
        if touched and not agree and not a.discard_edits:
            moved = old_spec.get("built_sha") != spec["built_sha"] or \
                (old_spec.get("built_spec_sha") or spec["built_spec_sha"]) != spec["built_spec_sha"]
            edited.append({"id": seg.id, "files": touched, "moved": moved})
            print(f"{seg.id}: NOT WRITTEN - {' and '.join(str(out / n) for n in touched)} "
                  f"{'was' if len(touched) == 1 else 'were'} edited by hand after the last build and "
                  f"{'is' if len(touched) == 1 else 'are'} left as "
                  f"{'it is' if len(touched) == 1 else 'they are'}"
                  + ("; THE STORYBOARD HAS CHANGED SINCE THAT BUILD AS WELL - that change is not in the file" if moved else ""))
            for w in what:
                print(f"      {w}")
            continue
        target.write_text(text, encoding="utf-8")
        media_file.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
        note = {"authored": ""}.get(source, f"  [opens from {source.replace(':', ' end of ')}]")
        if touched and not agree:
            note += f"  [replaced: {' and '.join(touched)} had been edited by hand (--discard-edits)]"
        if len(text) > 7000:
            note += f"  [{len(text)} characters: over the hosted API's 7000 limit - fine for the local node, but trim if it can be]"
        built_as = bp.mode or seg.mode
        if built_as != seg.mode:
            note += f"  [built as {built_as}: nothing bound to this segment has a reference picture or voice sample]"
        if before is not None:              # takes made from the earlier text stay valid only when nothing changed
            # judged as the takes are: by the words. A file that was only saved again (line ends, spaces at the ends of
            # lines) says the same, and the takes made from it still match - it is written back in the builder's own layout
            same = take_records.text_sha(before) == take_records.text_sha(text)
            note += "  [unchanged]" if same else "  [CHANGED since the last build - takes made from the earlier prompt no longer match it]"
            opened_now = (spec.get("opens_from") or {}).get("sha")
            if not same and seg.first_frame and source != "authored" and opened_now != opened_before:
                note += (f"  [its first frame {seg.first_frame} was made for the earlier opening: re-make it too if the pose or the "
                         f"positions differ, and re-read this segment's first shot - its action was written for the planned state]")
        # said on every build, not only on the one that changed the prompt: takes that belong to an earlier version of it
        old_takes = take_records.stale_takes(takes_root / seg.id, take_records.Sent(out / f"{seg.id}.media.json"))
        if old_takes:
            shown = ", ".join(old_takes[:4]) + (f" and {len(old_takes) - 4} more" if len(old_takes) > 4 else "")
            # what the first of them was made from that the segment does not send now (a picture replaced, another text)
            first_old = takes_root / seg.id / old_takes[0]
            differs = take_records.what_changed(take_records.take_record(first_old / "-") or {}, out / f"{seg.id}.media.json", first_old)
            if differs:
                shown += (": " if len(old_takes) == 1 else f" - {old_takes[0]}: ") + "; ".join(differs)[:260]
            note += (f"  [{len(old_takes)} finished take(s) in {takes_root / seg.id} were made from an EARLIER prompt or other references "
                     f"({shown}): they do not show what this prompt asks for - re-make them from this build]")
        print(f"{seg.id}: {built_as} {seg.duration}s = {frames} frames, {len(text.split())} words, {len(media)} media{note}")
        for w in what:                                                 # --discard-edits: what went with the old file
            print(f"      dropped - {w}")
    # planned subtitle cues for the whole episode (they depend on the storyboard only, not on which prompts were built)
    srt, idx, offset = [], 1, 0.0
    for seg in ep.segments:
        for start, end, who, line in dialogue_cues(ep, seg, offset):
            srt.append(f"{idx}\n{srt_time(start)} --> {srt_time(end)}\n{line}\n")
            idx += 1
        offset += frames_for_seconds(seg.duration) / 24.0
    (out / "planned_cues.srt").write_text("\n".join(srt), encoding="utf-8")       # a preview of the PLAN, not the subtitles
    stale = out / "cues.srt"                                                       # name used by earlier versions
    if stale.exists():
        stale.unlink()
    if kept:
        print(f"kept as they are: {', '.join(kept)} - accepted, and a refine run must start from the prompt the accepted take was "
              f"made from. To rebuild one on purpose (its take then has to be made again): --only <segment>")
    if kept_stale:
        print(f"note: the accepted take of {', '.join(kept_stale)} was made from an earlier version of its prompt files (it was accepted "
              f"with --stale-ok, or the prompt was rebuilt with --only after it was accepted, or a reference file was replaced). "
              f"Refine it with what it was made from - comfy_submit.py keeps that beside every take: "
              f"--media <take folder>/media.json (plus --from-latent <take folder>, or --seed <its seed>). The files in {out} "
              f"as they are now would steer the second pass with other text.")
    # said on every build, not only on the one that changed the prompt: a first frame made for the planned ending of a
    # segment that was then accepted with another one
    raw_now: dict = {}
    try:
        raw_now = json.loads(Path(a.episode).read_text(encoding="utf-8"))
        first_checks = take_records.stale_first_frames(raw_now, Path(a.episode))
        for sid, why in take_records.unread_first_shots(raw_now).items():
            print(f"FIRST SHOT - {why}; then build again")
    except (OSError, json.JSONDecodeError):
        first_checks = {}
    for sid, c in first_checks.items():
        if c.get("fix"):                                     # made without a picture of the look worn in this segment
            print(f"FIRST FRAME - {sid}: {c['why']}. {c['fix']}")
            continue
        print(f"FIRST FRAME - {sid}: {c['why']}. Drafts of {sid} start from this picture: look at it against that ending before "
              f"making them - make it again (change {sid}'s first_frame_prompt and its first shot, then plan_stills.py), or confirm "
              f"that it fits: plan_stills.py {a.episode} --fits {c['picture']}")
    pending = [v for v in voice_plan(ep) if v["later"]]
    if pending and not only:
        who = "; ".join(f"{v['character']} first speaks in {v['first']}" for v in pending)
        later = sorted({s for v in pending for s in v["later"]})
        print(f"ORDER - voice samples still to come ({who}): draft and accept the segment(s) a sample is cut from first, cut the sample "
              f"(references/audio-and-post.md §2), set voice_reference and build again - only then batch {', '.join(later)}. "
              f"Their prompts change when a sample is attached, and drafts made before that carry no voice anchor.")
    status = {seg.id: seg.status for seg in ep.segments}
    once = [v for v in voice_plan(ep) if not v["later"] and not status[v["first"]].startswith("accepted")] if not only else []
    if once:
        who = "; ".join(f"{v['character']} speaks only in {v['first']}" for v in once)
        print(f"note - voice ({who}): no later segment needs a sample of that voice. If you cut one anyway (for the next episode), "
              f"accept that take first and write voice_reference afterwards: attached before, it changes the prompt of a ref2va "
              f"segment and puts the drafts already made for it out of date (i2va / fl2va / t2va segments take no voice sample).")
    if edited:
        names = ", ".join(e["id"] for e in edited)
        print(f"EDITED BY HAND, left as they are: {names}. A draft made now is made from the edited file, and its take keeps that "
              f"text beside it. But validation, the storyboard table, the opening of the next segment and the subtitles all read "
              f"the storyboard, not these files. To keep the edit, write it into the storyboard field it belongs to; then - or to "
              f"drop it - write the files from the storyboard: build_prompts.py {a.episode} --out {a.out} "
              f"--only {','.join(e['id'] for e in edited)} --discard-edits" + (" --allow-planned" if a.allow_planned else "")
              + " (it lists once more what the old file said differently)")
        for e in edited:
            if e["moved"]:
                blocked.append(f"{e['id']}: the storyboard has changed since {' and '.join(e['files'])} was built, and the file was "
                               f"edited by hand in between. It was left as it is, so what changed in the storyboard is NOT in it - "
                               f"move the hand edit into the storyboard and build again, or build with --only {e['id']} --discard-edits")
    for seg_raw in raw_now.get("segments", []) if isinstance(raw_now, dict) else []:
        # an accepted segment keeps the prompt its take was made from: a line edited since is in no prompt, and nothing
        # above says so
        if str(seg_raw.get("status") or "").startswith("accepted") and (not only or seg_raw.get("id") not in only):
            drift = take_records.script_drift(seg_raw, Path(a.episode))
            if drift:
                print(f"LINES - {seg_raw['id']}: {drift}. (This build left the prompt of {seg_raw['id']} as it was - the segment is "
                      f"accepted. For a new take with the new line: --only {seg_raw['id']})")
    if waiting:
        print("WAITING for a take to be accepted (expected at this stage, the other segments were written):")
        for w in waiting:
            print(" -", w)
    if blocked:
        print("NOT BUILT (the other segments were written):")
        for b in blocked:
            print(" -", b)
        sys.exit(1)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
