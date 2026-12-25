#!/usr/bin/env python3
"""Where an episode stands: for every segment what exists and what comes next. Reads only; nothing is changed.

    python project_status.py episodes/ep01.json
    python project_status.py episodes/ep01.json --json logs/status.json

Made for the moment work is picked up again - after a break, a restart, a new conversation: one screen instead of
re-reading folders. For each segment it says
  * whether the pictures and sound files the storyboard names are on disk
  * whether its prompt is built, and whether the storyboard has changed since
  * which takes exist: drafts (how many belong to the prompt of now), second passes
  * which take is accepted, and whether a second pass of exactly that take exists
  * which clip the edit list uses for it, and what that clip is
  * the next step, as a command
and after the segments: the edit list, the subtitle timing, the mix - each with whether it still belongs to the cut.

Folders are found by the names the other scripts use: prompts/<episode>, takes/<episode>, selects/<episode>,
edit/<episode>.edl.json, final/<episode>.mp4 (<episode> = the storyboard's file name without .json). Give another
place with --prompts / --takes / --selects / --edl / --final. Run it from the project root.

A second edit list of the same episode (the 9:16 version: --edl edit/<episode>_9x16.edl.json) is another film: its
subtitles and its mix are looked for, and proposed, under that list's own name (subs/<episode>_9x16, final/<episode>_9x16.mp4).

It reports what the files say. Whether a picture is good or a take is the right one is not something it can see.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "h3lib"))
import edl as edl_lib  # noqa: E402
import prompt_builder  # noqa: E402
import signals  # noqa: E402
import takes as take_records  # noqa: E402
import titles as title_lib  # noqa: E402
from storyboard import NotObservedYet, load_episode, voice_plan, missing_media, stale_join_problems  # noqa: E402

FLOWS = HERE.parent / "assets" / "workflows"


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def cli(path) -> str:
    text = Path(path).as_posix() if not isinstance(path, str) else path
    return f'"{text}"' if re.search(r"\s", text) else text


def option(as_typed: str) -> str:
    """An option as a take's record holds it (`--lora my style.safetensors:0.5`), written for a command line."""
    name, _, value = str(as_typed).partition(" ")
    return f" {name} {cli(value)}" if value else f" {name}"


def py(script: str) -> str:
    return f"python {cli(HERE / script)}"


def second_pass_target(workflow: Path) -> tuple[str, int, int]:
    """(node id, width, height) of the node that holds a refine workflow's target size."""
    try:
        wf = json.loads(Path(workflow).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return "300", 1920, 1088
    for k, v in wf.items():
        inp = v.get("inputs", {}) if isinstance(v, dict) else {}
        if v.get("class_type") in ("H3HiresFix", "H3LatentUpscaleLBH") and isinstance(inp.get("width"), int) and isinstance(inp.get("height"), int):
            return k, inp["width"], inp["height"]
    return "300", 1920, 1088


def args_of(command: str) -> list[str]:
    """The arguments of a command as this script prints it (what follows `python <script>`), as a list - cli() and
    option() read backwards, for a program that runs the command instead of a person who pastes it."""
    return [t[1:-1] if len(t) > 1 and t[0] == t[-1] == '"' else t for t in re.findall(r'"[^"]*"|\S+', command)][2:]


def is_url(f: str) -> bool:
    return str(f).startswith(("http://", "https://", "mm_file://", "data:"))


def missing_files(ep, seg, base: Path) -> list[str]:
    """Pictures and sound files this segment needs that are not on disk, named as the storyboard writes them."""
    return missing_media(ep, seg, base)


def prompt_state(ep, seg, prompts: Path) -> tuple[str, str]:
    """(state, sentence): missing | kept | waits | blocked | built | edited | changed.
    `edited`: somebody changed the prompt files after the build and the storyboard still gives what was built - drafts
    can be made from them, the build leaves them alone. With a storyboard that has moved on as well the state is `blocked`."""
    txt, media = prompts / f"{seg.id}.txt", prompts / f"{seg.id}.media.json"
    if not txt.exists() or not media.exists():
        return "missing", "not built yet"
    if seg.status.startswith("accepted"):
        return "kept", "kept as it was built (the segment is accepted)"
    try:
        spec = json.loads(media.read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        spec = None
    if not isinstance(spec, dict):
        return "changed", f"{media} cannot be read - build it again"
    planned = ((spec.get("opens_from") or {}).get("source") == "planned")
    prompt_builder.ALLOW_PLANNED = planned        # compare with a build of the same kind as the one on disk
    try:
        built = prompt_builder.build(ep, seg)
        now = next(c["text"] for c in built.content if c["type"] == "text")
    except NotObservedYet:
        return "waits", "built from the plan; the segment before it is not accepted yet"
    except FileNotFoundError as e:
        return "blocked", f"cannot be built now: {e}"
    except ValueError as e:
        return "blocked", f"cannot be built now: {str(e)[:160]}"
    finally:
        prompt_builder.ALLOW_PLANNED = False
    touched = take_records.hand_edited(media)
    if touched == [txt.name] and take_records.text_sha(now) == take_records.text_sha(take_records.read_prompt(txt)):
        # the edit was written into the storyboard since: the file says what the storyboard gives, and a plain build
        # takes it back as its own
        return "changed", ("the hand edit is in the storyboard now: the file says what the storyboard gives - build once more and "
                           "it counts as built from it again")
    if touched:                                     # a person changed the files: the build does not replace them unasked
        files = " and ".join(touched)
        drop = f"build_prompts.py ... --only {seg.id} --discard-edits writes what the storyboard gives"
        if take_records.text_sha(now) != spec.get("built_sha"):
            return "blocked", (f"{files} edited by hand after the build, and the storyboard has changed since as well: the build "
                               f"leaves the file alone, so the storyboard's change is not in it. Put the hand edit into the "
                               f"storyboard and build again ({drop})")
        return "edited", (f"!! {files} edited by hand after the build - drafts are made from the edited file, and nothing else "
                          f"knows of the edit (validation, the table, the next segment and the subtitles read the storyboard). "
                          f"Put it into the storyboard and build again ({drop})")
    # by the words, as the build judges it: a file an editor saved again (line ends, a final newline) says the same
    if take_records.text_sha(now) != take_records.text_sha(take_records.read_prompt(txt)):
        return "changed", "out of date: the storyboard (or the end of the segment before it) changed after it was built"

    def files(items) -> list:                       # the files sent along, each with what it is sent as
        out = []
        for c in items if isinstance(items, list) else []:
            if isinstance(c, dict) and c.get("type") != "text":
                where = take_records.find_media(c["path"]) if c.get("path") else None
                out.append(({k: v for k, v in c.items() if k != "path"}, str(where.resolve()) if where is not None else ""))
        return out

    try:
        other_files = files(json.loads(json.dumps(built.content))) != files(spec.get("media"))
    except (OSError, TypeError, ValueError):
        other_files = False
    if other_files:                                 # the same words, another picture or voice sample behind them
        return "changed", ("out of date: the storyboard gives this segment other reference files than the build wrote into "
                           f"{media.name} (the text is the same)")
    return "built", "built" + (" from the planned end of the segment before it" if planned else "")


def clip_size(clip: Path) -> str:
    try:
        info = signals.probe(clip)
        return f"{info['width']}x{info['height']}" if info.get("width") else ""
    except Exception:  # noqa: BLE001 - ffprobe missing or a broken file: the size is a convenience
        return ""


def main_clip(folder: Path, rec: dict) -> Path | None:
    """The video file of a take: the one its record names, else the first video in the folder."""
    for f in rec.get("files") or []:
        p = Path(f)
        if p.suffix.lower() in take_records.VIDEO_EXT and "_trimmed" not in p.stem:
            return p if p.exists() else folder / p.name
    hits = sorted(p for p in folder.glob("*") if p.suffix.lower() in take_records.VIDEO_EXT and "_trimmed" not in p.stem)
    return hits[0] if hits else None


def saved_crf(rec: dict):
    """The file quality a take was written at, as its command gave it: '16' for --crf 16, '' when the command had no
    --crf (the server's own default), None when the record kept no command (made by an earlier version of the script)."""
    if "overrides" not in rec:
        return None
    return next((str(o).split(" ", 1)[1] for o in rec.get("overrides") or [] if str(o).startswith("--crf ")), "")


def segment_report(ep, seg, raw_seg: dict, ep_path: Path, prompts: Path, takes: Path, entry: dict | None,
                   free_cut: bool = False) -> dict:
    rep: dict = {"id": seg.id, "seconds": seg.duration, "mode": seg.mode, "status": seg.status}
    rep["missing_files"] = missing_files(ep, seg, ep_path.resolve().parent)
    rep["prompt"], rep["prompt_note"] = prompt_state(ep, seg, prompts)
    folder = takes / seg.id
    # what --media sends now. Whether a take shows what the prompt asks for is judged by the words (a prompt file saved
    # again is the same prompt); whether a second pass repeats a take, further down, by the recorded fingerprints alone
    sent = take_records.Sent(prompts / f"{seg.id}.media.json")
    current = sent.sha
    drafts, passes = [], []
    for name, rec in take_records.finished_takes(folder):
        # a second pass says so in its record; takes made before that was written are told by their workflow or folder name
        second = bool(rec.get("second_pass") or rec.get("from_latent")) or "refine" in Path(str(rec.get("workflow") or "")).name \
            or "_refine" in name
        (passes if second else drafts).append((name, rec))
    # a draft is a clip that can be looked at: a record whose clip was deleted (to free the disk) is counted apart
    rep["drafts_without_clip"] = [n for n, r in drafts if not ((main_clip(folder / n, r) or folder / n / "-").exists())]
    drafts = [(n, r) for n, r in drafts if n not in rep["drafts_without_clip"]]
    rep["drafts"] = [n for n, _r in drafts]
    # queued and never fetched (the script was stopped, the conversation lost): invisible to everything that reads records
    rep["pending"] = [{"take": n, "folder": str(folder / n), "seed": h.get("seed"), "queued_at": h.get("queued_at")}
                      for n, h in take_records.pending_takes(folder)]
    rep["failed"] = [{"take": n, "status": st, "error": err} for n, st, err in take_records.failed_takes(folder)]
    rep["drafts_out_of_date"] = [n for n, r in drafts if sent.other(r, folder / n)]
    acc = raw_seg.get("accepted_take") or {}
    accepted = seg.status.startswith("accepted") and bool(acc.get("path"))
    rep["accepted"] = None
    if accepted:
        p = Path(str(acc["path"]))
        in_take = (p.parent / "run.json").exists()            # else a file accepted from somewhere else: name the file itself
        rep["accepted"] = {"take": p.parent.name if in_take else str(p), "file": str(p), "seed": acc.get("seed"), "on_disk": p.exists(),
                           # made here (the acceptance kept what it was made from) and the record files beside it are gone
                           "record_lost": bool(p.exists() and acc.get("inputs_sha") and not in_take),
                           "deviation": seg.status == "accepted_with_deviation",
                           "deviations": [str(d) for d in raw_seg.get("accepted_deviations") or []],
                           # the file was replaced since it was accepted: everything built on it was built on something else
                           "changed": bool(p.exists() and acc.get("sha256") and take_records.sha256_file(p) != acc["sha256"])}
        if sent.other(*take_records.accepted_as_take(acc, ep_path)) and rep["prompt"] == "kept":
            # two ways there: the take was accepted although its prompt had already moved on (observe_take.py --stale-ok: a
            # decision, the take stays), or the prompt was built again AFTER the acceptance (the segment is being made again).
            # The acceptance records the prompt of that moment; a storyboard written before it did is read by the file times
            then, then_words = acc.get("prompt_then"), acc.get("prompt_then_words")
            try:
                later = (prompts / f"{seg.id}.media.json").stat().st_mtime > float(acc.get("accepted_at") or 0) + 1.0
            except (OSError, TypeError, ValueError):
                later = False
            if then and then == current:
                moved = False
            elif then and then_words and sent.words:        # the file saved again since, or built again: the same prompt
                moved = then_words != sent.words
            else:
                moved = bool(then) or later
            if moved:
                rep["prompt"] = "rebuilt"
                rep["prompt_note"] = ("built again after the take was accepted (build_prompts.py --only): the accepted take was made "
                                      "from the prompt before it")
                touched = take_records.hand_edited(prompts / f"{seg.id}.media.json")
                if touched:                         # not built again: somebody changed the files themselves
                    rep["hand_edit"] = touched
                    rep["prompt_note"] = (f"!! {' and '.join(touched)} edited by hand after the take was accepted: the accepted take "
                                          f"was made from the prompt before the edit, and the storyboard does not contain the edit")
                rep["redrafts"] = [n for n, r in drafts if sent.made(r, folder / n) and n != p.parent.name]
            else:
                rep["prompt"] = "moved_on"
                rep["prompt_note"] = ("not the prompt the accepted take was made from - the take was accepted as it is, with the "
                                      "prompt already built again (--stale-ok): it stays, and a second pass takes the media.json "
                                      "kept in its folder")
    rep["second_passes"] = []
    base = (take_records.accepted_record(acc, ep_path) or {}) if accepted else {}
    if accepted:
        rep["accepted"]["crf"] = saved_crf(base) if base else None
        # a second pass that was itself accepted (the draft it came from deleted, and "the take that is there" accepted)
        rep["accepted"]["is_second_pass"] = bool(base.get("second_pass") or base.get("from_latent")
                                                 or "refine" in Path(str(base.get("workflow") or "")).name
                                                 or "_refine" in Path(str(acc.get("path") or "")).parent.name)
    for name, rec in passes:
        of_accepted = bool(accepted and acc.get("inputs_sha") and rec.get("inputs_sha") == acc["inputs_sha"]
                           and (acc.get("seed") is None or rec.get("seed") == acc.get("seed")))
        clip = main_clip(folder / name, rec)
        try:
            when = (folder / name / "run.json").stat().st_mtime
        except OSError:
            when = 0.0
        rep["second_passes"].append({"take": name, "of_accepted": of_accepted, "size": clip_size(clip) if clip else "",
                                     "file": str(clip) if clip else "", "warnings": rec.get("warnings") or [], "when": when,
                                     # the file quality it was written at, as its command gave it ('' = the server's default)
                                     "crf": saved_crf(rec),
                                     # same prompt, references and seed - and the model the take was made with?
                                     "mismatch": take_records.second_pass_mismatch(rec, base) if of_accepted else []})
    rep["edit"] = None
    if entry:
        clip = Path(str(entry.get("video") or ""))
        level, why = take_records.provenance(raw_seg, clip, ep_path) if clip.is_file() else ("WARN", "the clip is not on disk")
        # the file quality of the clip that is in the edit - not of the accepted take, which may have been made again
        # with --crf under another tag and that copy picked (None = no record beside the clip)
        in_edit = take_records.take_record(clip) if clip.is_file() else None
        rep["edit"] = {"clip": str(clip), "size": entry.get("src_size") or "", "level": level, "note": why,
                       "crf": saved_crf(in_edit) if in_edit else None}
        if accepted and level == "" and not rep["accepted"]["on_disk"]:
            # the recorded file is gone: is the clip in the film that very take (a copy of it), or a second pass of it?
            try:
                rep["edit"]["is_the_take"] = take_records.sha256_file(clip) == (raw_seg.get("accepted_take") or {}).get("sha256")
            except OSError:
                rep["edit"]["is_the_take"] = False
    rep["script_drift"] = take_records.script_drift(raw_seg, ep_path, entry) if accepted else ""
    # the subtitles of this entry: its own copy of the lines against what the clip speaks and what the storyboard says
    rep["subtitle_text"] = [list(x) for x in take_records.subtitle_text_notes(entry, raw_seg, ep_path, free_cut)] \
        if accepted and entry else []
    return rep


CARRIED = ("--lora", "--crf")        # options of a take's command, other than --set, that the commands printed here repeat
CHAIN_INPUTS = ("unet_name", "lora_name", "strength_model")      # --set that choose the files the model chain loads
REFINE_CRF = "16"                    # the file quality second passes are saved at (SKILL.md step 6), unless the project has its own


def ways_so_far(takes: Path, accepted: set | None = None) -> dict:
    """What the finished takes tell about how this project is run - the workflow file, the size overrides, the
    --lora / --crf and the files of the model chain (another speed-up LoRA, another base model) - per family:
    {'h3_ref2va': {'draft': (file name, [--set ...], time, ['--lora x:0.5', ...], [--set of the chain], take, accepted?,
    [the other --set of that take, which are named and not repeated]), ...}}.
    The commands printed here repeat them: a bare command would fall back to the workflow's own 1344x768, and to a
    model without the LoRA the other takes of the episode were made with.
    For drafts the ACCEPTED takes decide (the most recent of them): they are what the film is made of. A draft made
    another way and not accepted - one arm of a comparison - does not change the commands; it is kept as
    'latest_draft' so that the overview can say so. Before anything is accepted the most recent draft decides."""
    found: dict = {}
    accepted = accepted or set()
    for rj in takes.glob("*/*/run.json"):
        if rj.parent.name.startswith("_prev_"):
            continue
        try:
            rec = json.loads(rj.read_text(encoding="utf-8"))
            when = rj.stat().st_mtime
        except (OSError, json.JSONDecodeError):
            continue
        name = Path(str(rec.get("workflow") or "")).name
        family = next((f for f in ("h3_ref2va", "h3_fl2va") if name.startswith(f)), None)
        if rec.get("status") != "success" or not family:
            continue
        kind = "refine" if rec.get("second_pass") or rec.get("from_latent") or "refine" in name else "draft"
        typed = [str(o) for o in rec.get("overrides") or [] if not str(o).startswith("--") and "=@" not in str(o)]
        sizes = [o for o in typed if o.split("=", 1)[0].rsplit(".", 1)[-1] in ("width", "height")]
        chain = [o for o in typed if o.split("=", 1)[0].rsplit(".", 1)[-1] in CHAIN_INPUTS]
        # the other --set of that command (a sampler, the Turbo switch, the reference size): the project's way or one
        # segment's exception - the record cannot tell, so they are named beside the command and not repeated in it
        rest = [o for o in typed if o not in sizes and o not in chain and o.split("=", 1)[0].rsplit(".", 1)[-1] != "length"]
        more = [str(o) for o in rec.get("overrides") or [] if str(o).split(" ", 1)[0] in CARRIED]
        chosen = kind == "draft" and rj.parent.resolve() in accepted
        entry = (name, sizes, when, more, chain, rj.parent.name, chosen, rest)
        have = found.setdefault(family, {}).get(kind)
        if have is None or (chosen, when) > (have[6], have[2]):
            found[family][kind] = entry
        if kind == "draft" and ("latest_draft" not in found[family] or when > found[family]["latest_draft"][2]):
            found[family]["latest_draft"] = entry
        if chosen:                           # every accepted draft: were they all made one way?
            found[family].setdefault("accepted_drafts", []).append(entry)
    return found


def way_of(entry: tuple) -> list:
    """What a draft's record says about the way it was made, as the commands printed here would repeat it."""
    return [entry[0]] + sorted(entry[1]) + sorted(entry[4]) + sorted(o for o in entry[3] if o.startswith("--lora "))


def voice_first(voices: list[dict]) -> str:
    """What has to happen before a segment is drafted when someone who speaks in it has no voice sample yet."""
    parts = []
    for v in voices:
        if v["first_accepted"]:
            parts.append(f"{v['character']}'s voice sample is still to cut from the accepted take of {v['first']} and to write to "
                         f"voice_reference (the block at the top)")
        else:
            parts.append(f"{v['character']} first speaks in {v['first']}, which is not accepted yet - accept it and cut the voice "
                         f"sample there (the block at the top)")
    return "; ".join(parts)


# what next_step() says when a segment's clip is to go into the edit list - the steps a free cut does not have
EDIT_STEPS = ("put it into the edit:", "the edit list holds another clip", "the edit list does not use the second pass yet",
              "refine the accepted take:")


def next_step(rep: dict, ep_path: Path, prompts: Path, takes: Path, selects: Path, edl_path: Path, prev: dict | None,
              from_plan: bool = False, voices: list[dict] | None = None, ways: dict | None = None) -> str:
    sid, media = rep["id"], prompts / f"{rep['id']}.media.json"
    family = "h3_ref2va" if rep["mode"] == "ref2va" else "h3_fl2va"
    way = (ways or {}).get(family, {})
    draft_wf, draft_sets, draft_more, as_before = FLOWS / f"{family}.api.json", "", "", ""
    if "draft" in way:                       # the workflow file (Sage or not) and the canvas of the drafts this project has
        if (FLOWS / way["draft"][0]).exists():
            draft_wf = FLOWS / way["draft"][0]
        draft_sets = "".join(f" --set {cli(o)}" for o in list(way["draft"][1]) + list(way["draft"][4]))
        draft_more = "".join(option(o) for o in way["draft"][3])          # the LoRA the episode's other drafts were made with
        names = sorted({o.split(" ", 1)[0] for o in way["draft"][3]}) + (["the model files"] if way["draft"][4] else [])
        left = (f"; {way['draft'][5]} was also made with " + " ".join(f"--set {cli(o)}" for o in way["draft"][7])
                + ", not repeated here - add it when it is how the whole episode is made, leave it when it was for that one segment") \
            if way["draft"][7] else ""
        origin = way["draft"][8] if len(way["draft"]) > 8 else ""       # borrowed from another episode of the project
        as_before = (" (workflow" + (f", size and {' / '.join(names)}" if names else " and size")
                     + (f" as in the accepted take {way['draft'][5]}" if way["draft"][6]
                        else " as in the drafts this project already has" if not origin else f" as in the latest draft, {way['draft'][5]},")
                     + (f" of {origin} - this episode has no take of its own yet" if origin else "") + left + ")")
    ratio = str((ways or {}).get("ratio") or "")
    if "draft" not in way and ratio in ("9:16", "3:4"):
        # no take yet to copy the way from, and a portrait episode: the workflows' own canvas lies the other way. Turned
        # on its side it is the same number of pixels (1344x768 -> 768x1344)
        try:
            flow = json.loads(draft_wf.read_text(encoding="utf-8"))
            nid, cw, ch = next((k, v["inputs"]["width"], v["inputs"]["height"]) for k, v in flow.items()
                               if str(v.get("class_type", "")).startswith("MiniMaxH3") and isinstance(v.get("inputs", {}).get("width"), int)
                               and isinstance(v["inputs"].get("height"), int))
        except (OSError, json.JSONDecodeError, StopIteration, KeyError):
            nid = ""
        if nid and cw > ch and ratio == "9:16":
            draft_sets = f" --set {nid}.width={ch} --set {nid}.height={cw}"
            as_before = f" (the canvas turned for a {ratio} episode: {ch}x{cw}; with Sage installed: the _sage file)"
    refine_wf, refine_sets = FLOWS / (draft_wf.name.replace(".api.json", "_refine.api.json")), ""
    if not refine_wf.exists():
        refine_wf = FLOWS / f"{family}_refine.api.json"
    if "refine" in way:
        if (FLOWS / way["refine"][0]).exists():
            refine_wf = FLOWS / way["refine"][0]
        refine_sets = "".join(f" --set {o}" for o in way["refine"][1])
    log = " --log logs/takes.csv"            # every take goes into the takes log (qc-and-assembly.md)
    # comfy_submit.py files a take under takes/<name of the prompts folder>/<segment>; an overview read with another
    # --takes says where, or the drafts would land beside the folder it is looking at
    try:
        elsewhere = takes.resolve() != (Path("takes") / prompts.resolve().name).resolve()
    except OSError:
        elsewhere = False
    draft_head = f"{py('comfy_submit.py')} {cli(draft_wf)} --media {cli(media)}" + (f" --out {cli(takes / sid)}" if elsewhere else "")
    draft_tail = f" --keep-latent{draft_sets}{draft_more}{log}"
    if rep.get("pending"):               # before anything else: a new job would queue behind it, and it may be the take wanted
        return (f"fetch the job(s) queued earlier and never collected: {py('comfy_submit.py')} --collect "
                + " ".join(cli(Path(x["folder"])) for x in rep["pending"])
                + " (it waits if the job is still running; nothing is queued) - then run this overview again")
    # a sample attached later changes this segment's prompt: whatever is drafted before that has to be drafted again
    before = f"first the voice: {voice_first(voices)}. This segment's prompt changes with the sample, so drafts come after it. Then: " if voices else ""
    if rep["missing_files"]:
        return (f"make the missing file(s) first - pictures: {py('plan_stills.py')} {cli(ep_path)} lists each with its command; "
                f"a voice sample is recorded, or cut from an accepted take (references/audio-and-post.md)"
                + (f". Also before this segment is drafted: {voice_first(voices)}" if voices else ""))
    reread = "first re-read this segment's first shot (the `shot 1` line above) and edit it in the storyboard. Then: " \
        if rep.get("unread_shot") else ""
    if rep["prompt"] in ("missing", "changed"):
        return reread + before + f"build the prompts: {py('build_prompts.py')} {cli(ep_path)} --out {cli(prompts)}" \
            + (" --allow-planned" if from_plan else "")
    if rep["prompt"] == "blocked":
        return "fix what stops the build (see the prompt line), then build the prompts again"
    if not rep["accepted"]:
        good = [d for d in rep["drafts"] if d not in rep["drafts_out_of_date"]]
        held = bool((rep.get("unread_shot") or rep.get("first_check")) and not good)
        if not before and not held:          # what queue_episode.py runs unattended: this command, the seeds are its own
            rep["gpu_step"] = {"kind": "draft", "args": args_of(draft_head + draft_tail)}
        if rep.get("unread_shot") and not good:      # the prompt is built, from a first shot nobody has read again
            return ("before any draft: re-read this segment's first shot (the `shot 1` line above), edit it in the storyboard where "
                    f"it no longer follows, and build the prompts again: {py('build_prompts.py')} {cli(ep_path)} --out {cli(prompts)}"
                    + (" --allow-planned" if from_plan else ""))
        if rep.get("first_check") and not good and rep["first_check"].get("fix"):
            return f"before any draft, the first frame: {rep['first_check']['why']}. {rep['first_check']['fix']}"
        if rep.get("first_check") and not good:      # drafts come from this picture: settle it before any GPU time is spent
            return (f"before any draft, the first frame: {rep['first_check']['why']}. Look at it against that ending - make it "
                    f"again (change this segment's first_frame_prompt and its first shot to the observed ending, then "
                    f"{py('plan_stills.py')} {cli(ep_path)} lists it under MAKE AGAIN), or, if it still fits: "
                    f"{py('plan_stills.py')} {cli(ep_path)} --fits {rep['first_check']['picture']}")
        if not good:
            return before + (f"make drafts: {draft_head} --batch 3{draft_tail} --dry-run"
                             + (as_before if as_before else " (with Sage installed: the _sage file)")
                             + ", then the same command with --confirm <batch id>")
        unanchored = (f" These drafts were made without a voice sample ({voice_first(voices)}): the voice in them is not anchored - "
                      f"keep one and measure the voices after the mix (voice_check.py), or attach the sample and draft again.") if voices else ""
        if prev and not str(prev["status"]).startswith("accepted"):
            return (f"{len(good)} draft(s) wait - choose one after {prev['id']} is accepted (its real ending decides whether they still fit)"
                    + unanchored)
        pattern = f'"{(takes / sid).as_posix()}/**/*.mp4"'
        return (f"look at the {len(good)} draft(s), then choose one. Checks (SKILL.md step 7): {py('qc_probe.py')} {pattern} "
                f"--episode {cli(ep_path)} --out qc/probe; {py('qc_dialogue.py')} --episode {cli(ep_path)} --targets {pattern} "
                f"--out qc/dialogue; {py('contact_sheet.py')} {pattern} --episode {cli(ep_path)} (faces: identity_gate.py). "
                f"Write the chosen one back: {py('observe_take.py')} <the clip> --episode {cli(ep_path)} "
                f"--segment {sid} (look), then --as-planned or --write \"...\" --confidence ..." + unanchored)
    if not rep["accepted"]["on_disk"]:
        if rep["edit"] and rep["edit"]["level"] == "" and rep["edit"].get("is_the_take"):
            # the film is cut from a copy of that very take: only the path in the storyboard leads nowhere
            rep["optional"] = (f"the file the storyboard records as the accepted take ({rep['accepted']['file']}) is no longer on "
                               f"disk, but the clip in the edit list ({rep['edit']['clip']}) is that take - the same content: "
                               f"nothing more is needed for the film. To have the record point at a file again, copy that clip "
                               f"back to the recorded path. What a copy does not bring back is the take's folder (run.json, kept "
                               f"latent): a second pass of this take would have to run its first pass again from the seed")
            return ""
        if rep["edit"] and rep["edit"]["level"] == "":       # ... and its second pass is what the film is made of
            rep["optional"] = (f"the accepted draft ({rep['accepted']['file']}) is no longer on disk - deleted to free the disk? The "
                               f"edit list uses its second pass, which is there: nothing more is needed for the film. What went "
                               f"with the draft: another second pass of this take can only be made by running its first pass "
                               f"again from the seed (references/quality-pipeline.md section 2), and the storyboard names a file "
                               f"that is gone - leave it so; accepting the second pass in its place changes nothing for the film")
            return ""
        return (f"the accepted take is not on disk (moved, pushed into a _prev_... folder by another run, or deleted) - put the file "
                f"back, or accept the take that is there now: {py('observe_take.py')} <the clip> --episode {cli(ep_path)} --segment {sid}")
    if rep["accepted"].get("changed"):
        return (f"the accepted take's file has other content than when it was accepted (it was replaced): look at it and accept it "
                f"again - {py('observe_take.py')} {cli(Path(rep['accepted']['file']))} --episode {cli(ep_path)} --segment {sid}")
    if rep.get("join"):
        return (f"look at the cut from the segment before: {rep['join']}")
    if rep["prompt"] == "rebuilt":           # the segment is being made again: the accepted take belongs to the prompt before
        new = "edited" if rep.get("hand_edit") else "rebuilt"
        back = (f"To stay with {rep['accepted']['take']} instead: write the storyboard back as that take was made and build this "
                f"prompt again ({py('build_prompts.py')} {cli(ep_path)} --out {cli(prompts)} --only {sid})")
        if rep.get("hand_edit"):
            back = (f"To stay with {rep['accepted']['take']} instead: drop the edit ({py('build_prompts.py')} {cli(ep_path)} --out "
                    f"{cli(prompts)} --only {sid} --discard-edits). To keep it: write it into the storyboard as well, or nothing but "
                    f"this file knows of it")
        again_ = rep.get("redrafts") or []
        if again_:
            globs = " ".join(f'"{(takes / sid / n).as_posix()}/*.mp4"' for n in again_[:6])
            return (f"{len(again_)} draft(s) were made from the {new} prompt ({', '.join(again_[:4])}{' ...' if len(again_) > 4 else ''}): "
                    f"look at them and accept one in place of {rep['accepted']['take']}. Checks (SKILL.md step 7): {py('qc_probe.py')} "
                    f"{globs} --episode {cli(ep_path)} --out qc/probe; {py('qc_dialogue.py')} --episode {cli(ep_path)} --targets {globs} "
                    f"--out qc/dialogue; {py('contact_sheet.py')} {globs} --episode {cli(ep_path)}. Write the chosen one back: "
                    f"{py('observe_take.py')} <the clip> --episode {cli(ep_path)} --segment {sid}. {back}")
        tag = next((f"{sid}_{c}" for c in "bcdefgh" if not any((takes / sid).glob(f"{sid}_{c}_*"))), f"{sid}_h")
        if not before:
            rep["gpu_step"] = {"kind": "draft", "args": args_of(f"{draft_head} --tag {tag}{draft_tail}")}
        return (before + f"make drafts from the {new} prompt, beside the accepted take: {draft_head} --tag {tag} --batch 3{draft_tail} "
                f"--dry-run{as_before}, then the same command with --confirm <batch id>. The tag is what keeps them apart: without "
                f"one, a new take with the accepted take's seed would go into that take's folder. {back}")
    if rep["accepted"].get("is_second_pass"):
        # a second pass was accepted itself (its draft is gone): it is the clip of the film - no second pass of a second pass
        mine_ = f"{py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} --out {cli(edl_path)} --pick {sid}={cli(rep['accepted']['file'])}"
        if not rep["edit"]:
            rep["pick"] = rep["accepted"]["file"]
            return f"put it into the edit: {mine_}"
        if rep["edit"]["level"] == "WARN":
            return f"the edit list holds another clip than the accepted one (the edit line above): {mine_}"
        return ""
    mine = sorted((p for p in rep["second_passes"] if p["of_accepted"]), key=lambda p: p.get("when") or 0)     # the latest last
    # (3e) a second pass whose clip was deleted is a record, not a clip that can go into the edit
    lost = [p for p in mine if not (p["file"] and Path(p["file"]).exists())]
    mine = [p for p in mine if p not in lost]
    odd = [p for p in mine if p.get("mismatch")]
    mine = [p for p in mine if not p.get("mismatch")]
    again = (f"the second pass there is ({odd[-1]['take']}) did not run the way the accepted take was made "
             f"({'; '.join(odd[-1]['mismatch'])[:220]}) - run it again with the take's own settings: ") if odd else ""
    if not mine:
        folder = Path(rep["accepted"]["file"]).parent
        has_latent = any(folder.glob("*video*.latent"))
        own = folder / "media.json"
        target = ""
        try:
            made_rec = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            made_rec = {}
        # the second pass works on this take: the LoRAs it was sampled with (and, when its first pass is run again from
        # the seed, the frames --anchor pinned); the file quality is the one the project's second passes are written at
        same = "".join(option(o) for o in made_rec.get("overrides") or [] if str(o).startswith("--lora "))
        pinned = any(x.startswith("MiniMaxH3AddGuide [--anchor]") for x in take_records.comparable_settings(made_rec))
        # (--crf 16 unless the second passes this project already has were given another value: without it ComfyUI 0.37.2
        # writes the clip at CRF 23, and that file is the one that goes into the film)
        crf = "".join(option(o) for o in (way["refine"][3] if "refine" in way else []) if o.startswith("--crf ")) \
            or f" --crf {REFINE_CRF}"
        # ... and the --set its own command carried (the Turbo switch, a sampler, the reference size). Run again from the seed,
        # all of them make the first pass; continued from the latent, canvas and length come from the take's record and the
        # rest decides which model the second pass runs. Without the speed-up LoRA the second pass takes steps_override 0
        typed = [str(o) for o in made_rec.get("overrides") or [] if not str(o).startswith("--") and "=@" not in str(o)]
        sized = [o for o in typed if o.split("=", 1)[0].rsplit(".", 1)[-1] in ("width", "height", "length")]
        own_sets = "".join(f" --set {cli(o)}" for o in typed if not (has_latent and o in sized))
        if "overrides" not in made_rec and not has_latent:       # a record that kept no command: the size the drafts have
            own_sets = draft_sets
        slow = any(re.fullmatch(r"(146|105:126)\.value=(false|0)", o.lower()) for o in typed)
        if slow and "_split" not in refine_wf.name and "steps_override" not in own_sets + refine_sets:
            own_sets += " --set 300.steps_override=0"
        if not refine_sets:                  # a draft that is not 1344x768: the workflow's own 1920x1088 target is not for it
            made = re.search(r"(\d+)x(\d+), \d+ frames", str(made_rec.get("first_pass")))
            tid, own_w, own_h = second_pass_target(refine_wf)
            if made and (int(made.group(1)), int(made.group(2))) == (768, 1344) and own_w > own_h \
                    and f"{tid}.width" not in own_sets:
                # the default canvas turned on its side: the workflow's own target turned the same way
                own_sets += f" --set {tid}.width={own_h} --set {tid}.height={own_w}"
            elif made and (int(made.group(1)), int(made.group(2))) not in ((1344, 768), (768, 1344)):
                dw, dh = int(made.group(1)), int(made.group(2))
                tw = max(32, round(dw * 10 / 7 / 32) * 32)
                th = max(32, round(tw * dh / dw / 32) * 32)
                target = (f" - this draft is {dw}x{dh}: the workflow's own second-pass target ({own_w}x{own_h}) belongs to 1344x768 drafts. "
                          f"Give yours, about 1.4 times the draft in multiples of 32: --set {tid}.width={tw} --set {tid}.height={th}")
        seed_of = rep["accepted"]["seed"] if rep["accepted"].get("seed") is not None \
            else "<the seed this clip was made with - nothing on disk records it>"
        refine = (f"{py('comfy_submit.py')} {cli(refine_wf)} --media {cli(own if own.exists() else media)} "
                  + (f"--from-latent {cli(folder)}" if has_latent
                     else f"--seed {seed_of}" + (" --anchor" if pinned else ""))
                  + f"{own_sets}{same}{crf}{refine_sets}{log} --dry-run"
                  + (" (target size as in the second passes this project already has)" if refine_sets else target))
        if not made_rec and not has_latent and rep["accepted"].get("seed") is None:
            # no record beside the clip: a copy of a take, or a clip made outside comfy_submit.py (by hand in the ComfyUI
            # window, another workflow or model). A second pass repeats or continues a first pass of these workflows -
            # for the hand-made clip there is none, and the command above would make another clip from the segment's prompt
            unrecorded = ("this clip has no take record (no run.json beside it). Made outside comfy_submit.py - by hand in the "
                          "ComfyUI window, with another workflow or model - it has no second pass in this skill: the refine "
                          "workflow would make another clip from this segment's prompt. It goes into the film as it is (the mix "
                          "scales it to the film's size) or through a pixel upscaler first (references/quality-pipeline.md "
                          "section 5). If it is a copy of a take made here, refine that take from its own folder instead: "
                          f"{py('comfy_submit.py')} {cli(refine_wf)} --media <that take's folder>/media.json --from-latent "
                          f"<that take's folder>{crf}{refine_sets}{log} --dry-run")
            edl_cmd = f"{py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} --out {cli(edl_path)} --pick {sid}="
            if rep["edit"] and rep["edit"]["level"] != "WARN":
                rep["optional"] = "no second pass: " + unrecorded
                return ""
            return (f"put it into the edit: {edl_cmd}{cli(rep['accepted']['file'])}"
                    + (" - the edit list holds another clip for this segment (the edit line above)" if rep["edit"] else "")
                    + f". No second pass first: {unrecorded}")
        # the same command for queue_episode.py - when it can run as it stands: the take's seed or latent is on record
        # (a draft of another size waits for its target size, a clip without a record has no second pass here)
        runs = (has_latent or rep["accepted"].get("seed") is not None) and not target \
            and not (not made_rec and not has_latent and rep["accepted"].get("seed") is None)
        core = refine.split(" --dry-run", 1)[0]
        if again:                           # --tag: beside the one there is, so that the two can be compared
            if runs:
                rep["gpu_step"] = {"kind": "refine", "args": args_of(f"{core} --tag {sid}_refine_b")}
            return (again + refine.replace(" --dry-run", f" --tag {sid}_refine_b --dry-run", 1)
                    + f" - or, if {odd[-1]['take']} is the clip you want, accept it as it is: {py('observe_take.py')} "
                      f"{cli(odd[-1]['file'])} --episode {cli(ep_path)} --segment {sid}")
        if rep["edit"] and rep["edit"]["level"] != "WARN":      # the draft is in the edit: a decision, not an open step
            if runs:                         # ... so a queue refines it only when the segment is named
                rep["gpu_step"] = {"kind": "refine", "args": args_of(core), "optional": True}
            plain = (" (it was saved without --crf, at ComfyUI's own file quality: references/quality-pipeline.md section 2 tells "
                     "how to save the same take again with --crf 16)") if rep["edit"].get("crf") == "" else ""
            draft_size = clip_size(Path(rep["accepted"]["file"]))
            if rep["edit"]["level"] == "note" and rep["edit"]["size"] and draft_size and rep["edit"]["size"] != draft_size:
                # a copy whose take folder is gone (deleted to free the disk): by its size it is not the draft
                rep["optional"] = (f"no second pass of this take is on record, and the clip in the edit ({rep['edit']['size']}) is not the "
                                   f"accepted draft ({draft_size}) - most likely a second pass whose take folder was deleted: then "
                                   f"nothing more is needed here (the copy in the edit is the only one left - keep it). To make a "
                                   f"second pass again: {refine}")
                return ""
            rep["optional"] = f"no second pass: the draft is in the edit as it is{plain}. To refine it after all: {refine}"
            return ""
        edl_cmd = f"{py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} --out {cli(edl_path)} --pick {sid}="
        if runs:
            rep["gpu_step"] = {"kind": "refine", "args": args_of(core)}
        if rep["edit"]:                                         # the edit list has this segment, with a clip that is not this take
            return (f"refine the accepted take: {refine} - the edit list holds another clip for this segment (the edit line above), so "
                    f"afterwards put the refined clip in its place: {edl_cmd}<the refined clip>; to use the accepted draft as it is: "
                    f"{edl_cmd}{cli(rep['accepted']['file'])}")
        if lost:                            # made before, the clip deleted since: the same command makes it again
            return (f"the second pass {lost[-1]['take']} is on record but its clip is no longer on disk: run it again - {refine} "
                    f"(the preview says `this take finished before but its files are no longer in the folder`), then "
                    f"{edl_cmd}<the refined clip>; or put the draft into the edit as it is: {edl_cmd}{cli(rep['accepted']['file'])}")
        return f"refine the accepted take: {refine} (or put the draft into the edit as it is: {edl_cmd}{cli(rep['accepted']['file'])})"
    if not rep["edit"]:
        rep["pick"] = mine[-1]["file"]           # main() offers one command for every segment that waits like this
        return (f"put it into the edit: {py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} --out {cli(edl_path)} "
                f"--pick {sid}={cli(mine[-1]['file'])}")
    if rep["edit"]["level"] == "WARN" or (mine and Path(rep["edit"]["clip"]).resolve() == Path(rep["accepted"]["file"]).resolve()):
        return (f"the edit list does not use the second pass yet: {py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} "
                f"--out {cli(edl_path)} --pick {sid}={cli(mine[-1]['file'])}")
    # the edit holds a second pass of this take and a later one is on disk (run again with --crf, or to compare): a choice
    used = next((p for p in mine if p["file"] and Path(p["file"]).resolve() == Path(rep["edit"]["clip"]).resolve()), None)
    if used and mine[-1] is not used and mine[-1]["file"]:
        def how(p):
            return "" if p.get("crf") is None else f", saved with --crf {p['crf']}" if p["crf"] else ", saved without --crf"
        rep["optional"] = (f"the edit list uses {used['take']}{how(used)}; {mine[-1]['take']} is a later second pass of the same take"
                           f"{how(mine[-1])}. To put that one into the edit: {py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} "
                           f"--out {cli(edl_path)} --pick {sid}={cli(mine[-1]['file'])} (cut points and sound settings stay; "
                           f"subtitles, mix and exports are then made again)")
    return ""


def main():
    _utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("episode")
    ap.add_argument("--prompts", help="default: prompts/<episode>")
    ap.add_argument("--takes", help="default: takes/<name of the prompts folder>")
    ap.add_argument("--selects", help="default: selects/<episode>")
    ap.add_argument("--edl", help="default: edit/<episode>.edl.json")
    ap.add_argument("--final", help="default: final/<episode>.mp4 (for a second edit list of the episode, named after it: "
                                    "--edl edit/ep01_9x16.edl.json -> final/ep01_9x16.mp4)")
    ap.add_argument("--json", help="also write the findings to this file")
    a = ap.parse_args()

    ep_path = Path(a.episode)
    ep = load_episode(ep_path)
    raw = json.loads(ep_path.read_text(encoding="utf-8"))
    name = ep_path.stem
    prompts = Path(a.prompts) if a.prompts else Path("prompts") / name
    takes = Path(a.takes) if a.takes else Path("takes") / prompts.resolve().name
    selects = Path(a.selects) if a.selects else Path("selects") / name
    edl_path = Path(a.edl) if a.edl else Path("edit") / f"{name}.edl.json"
    edl = {}
    if edl_path.exists():
        try:
            edl = json.loads(edl_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            edl = {}
    entries = {s["id"]: s for s in edl.get("segments", []) if not title_lib.is_card(s)}   # a card is no segment of the storyboard
    free_cut = bool(edl.get("free_cut"))                 # a trailer, a recap: cut by hand, never built from the storyboard
    # a second edit list of the episode (edit/ep01_9x16.edl.json, named ep01_9x16 by make_edl.py) is another film: its
    # subtitles and its mix have their own files, or the commands printed here would write over those of the first
    # The name is the FILE's (as make_edl.py prints its commands): a recap edit/ep02_recap.edl.json or "ep01 trailer" is
    # not named after the storyboard given here, and took the episode's own film and subtitle names before
    cut = edl_lib.list_name(edl_path)
    final = Path(a.final) if a.final else Path("final") / f"{cut}.mp4"

    def retime(burned=None) -> str:
        """The command that times the lines again: the prefix and the option of the files it wrote last, or of `burned`."""
        prefix, option = edl_lib.retime_options(edl, burned, edl_path)
        return f"{py('retime_subtitles.py')} {cli(edl_path)} --out {cli(Path(prefix))}{option}"

    total = sum(s.duration for s in ep.segments)
    print(f"{ep.title} - {len(ep.segments)} segment(s), {total} s  ({ep_path})")
    print(f"  prompts {prompts} | takes {takes} | selects {selects} | edit list {edl_path}"
          + ("" if edl_path.exists() else " (not made yet)"))
    before_it = raw.get("previous_episode") if isinstance(raw.get("previous_episode"), dict) else None
    if before_it and before_it.get("storyboard"):                # an episode of a series: where the story stood
        print(f"  follows {before_it['storyboard']}, which ended with {before_it.get('last_segment')}"
              + (f": \"{str(before_it['ended_with'])[:140]}\" [{before_it.get('ended_with_source') or '?'}]"
                 if before_it.get("ended_with") else ""))
    if not ep.segments:
        print(f"\nno segments yet: write them into {ep_path} (assets/agent-prompts/02-storyboard.md), then "
              f"{py('validate_episode.py')} {cli(ep_path)}")
        if a.json:
            Path(a.json).parent.mkdir(parents=True, exist_ok=True)
            Path(a.json).write_text(json.dumps({"episode": str(ep_path), "voices": {}, "segments": [], "post": {}, "next": ""},
                                               ensure_ascii=False, indent=1), encoding="utf-8")
        return
    record = take_records.project_record()
    if record:                               # kept by hand, read by no other script: shown so that it is not dug for
        short = [f"{k}: {record[k][:60]}" for k in ("canvas", "commercial", "comfyui") if k in record]
        long = [f"{k}: {record[k][:300]}" for k in ("draft", "draft_ref2va", "draft_fl2va", "refine", "camera") if k in record]
        if short or long:
            print("  project.yaml (the project's own record, kept by hand; the commands below take their settings from the takes "
                  "already made, not from it): " + " | ".join(short))
            for line in long:
                print("      " + line)
    # voice samples come before everything they change: say so at the top and again at each segment that waits for one
    status_of = {seg.id: seg.status for seg in ep.segments}
    accepted_file = {r["id"]: str((r.get("accepted_take") or {}).get("path") or "") for r in raw["segments"]}
    voices = [dict(v, first_accepted=status_of[v["first"]].startswith("accepted"), first_file=accepted_file.get(v["first"], ""))
              for v in voice_plan(ep) if v["later"]]
    if voices:
        print("\nfirst (a voice sample changes the prompts of the segments named here - drafts made before it is attached have to be made again)")
        for v in voices:
            later = ", ".join(v["later"])
            if v["first_accepted"]:
                print(f"     voice      {v['character']} has no sample: {v['first']}, where the character first speaks, is accepted - cut the sample "
                      f"from its take now" + (f" ({v['first_file']})" if v["first_file"] else "") + f", write it to voice_reference "
                      f"(references/audio-and-post.md §2), then build the prompt of {later}")
            else:
                print(f"     voice      {v['character']} has no sample: first speaks in {v['first']}, which is not accepted yet - draft and accept "
                      f"{v['first']}, cut the sample from that take, write voice_reference (references/audio-and-post.md §2), and only "
                      f"then draft {later}")
    reports, prev = [], None
    chosen = {Path(f).parent.resolve() for f in accepted_file.values() if f}
    ways = ways_so_far(takes, chosen)
    for family, way in sorted(ways.items()):         # a draft made another way than the accepted ones: say which the commands follow
        d, latest = way.get("draft"), way.get("latest_draft")
        if d and latest and d[6] and latest[5] != d[5] and way_of(latest) != way_of(d):
            there = [x for x in way_of(latest) if x not in way_of(d)]
            here = [x for x in way_of(d) if x not in way_of(latest)]
            print(f"\nnote: the latest draft ({latest[5]}) was made another way than the accepted takes "
                  f"({'; '.join(there) or 'without ' + '; '.join(here)}"
                  + (f" instead of {'; '.join(here)}" if there and here else "")
                  + f"). The draft commands below follow the accepted take {d[5]}: an episode is made one way. To change the way "
                    f"for the segments still to come, give the options yourself - and read references/lora-and-style.md section 3 "
                    f"on what a change in the middle of an episode does")
        # ... and accepted takes that differ among themselves (a LoRA for one character, a trial on one segment): the
        # commands follow the most recent one, so what belonged to that segment alone is named for taking out
        groups: dict = {}
        for e in sorted(way.get("accepted_drafts") or [], key=lambda e: e[5]):
            groups.setdefault(tuple(way_of(e)), []).append(e[5])
        if d and d[6] and len(groups) > 1:
            shared = set.intersection(*(set(k) for k in groups))
            told = "; ".join(f"{', '.join(names[:4])}{' ...' if len(names) > 4 else ''} - "
                             f"{' '.join(x for x in k if x not in shared) or 'none of these'}"
                             for k, names in sorted(groups.items(), key=lambda kv: kv[1]))
            print(f"\nnote: the accepted takes were not all made one way ({told}). The draft commands below repeat the most recent "
                  f"one, {d[5]}: take out of them what belonged to that segment alone (a LoRA for one character goes on the segments "
                  f"this character is in - references/lora-and-style.md section 3)")
    # an episode nothing has been made for yet is made the way the project's other episodes are: their accepted takes
    # first, else their latest draft (takes/<episode>/ beside this one, episodes/<episode>.json beside this storyboard)
    borrowed: dict = {}
    try:
        others = sorted(p for p in takes.parent.iterdir() if p.is_dir() and p.resolve() != takes.resolve())
    except OSError:
        others = []
    for other in others:
        theirs = set()
        board = ep_path.parent / f"{other.name}.json"
        try:
            for s_ in json.loads(board.read_text(encoding="utf-8")).get("segments") or []:
                clip = take_records.accepted_clip(s_.get("accepted_take") or {}, board) \
                    if str(s_.get("status") or "").startswith("accepted") else None
                if clip:
                    theirs.add(clip.parent.resolve())
        except (OSError, json.JSONDecodeError, AttributeError):
            pass
        for family, way in ways_so_far(other, theirs).items():
            for kind in ("draft", "refine"):
                have = borrowed.get(family, {}).get(kind)
                if kind in way and kind not in ways.get(family, {}) \
                        and (have is None or (way[kind][6], way[kind][2]) > (have[6], have[2])):
                    borrowed.setdefault(family, {})[kind] = way[kind] + (other.name,)
    for family, way in borrowed.items():
        ways.setdefault(family, {}).update(way)
    first_checks = take_records.stale_first_frames(raw, ep_path)
    unread = take_records.unread_first_shots(raw)
    joins = {}                               # an accepted take that opens from a state the segment before it no longer ends in
    for line in stale_join_problems(ep):
        m_join = re.match(r"segment (\S+): WARN (.*)", line)
        if m_join:
            joins[m_join.group(1)] = m_join.group(2)
    # one build command for the whole episode: drafts made in one go open from the PLANNED end of a segment that is not accepted yet
    from_plan = any((b.continuity or "").strip().startswith("@observed") and not a_.status.startswith("accepted")
                    for a_, b in zip(ep.segments, ep.segments[1:]))
    for seg, raw_seg in zip(ep.segments, raw["segments"]):
        rep = segment_report(ep, seg, raw_seg, ep_path, prompts, takes, entries.get(seg.id), free_cut)
        rep["first_check"] = first_checks.get(seg.id)
        rep["join"] = joins.get(seg.id, "")
        rep["unread_shot"] = unread.get(seg.id, "")
        rep["next"] = next_step(rep, ep_path, prompts, takes, selects, edl_path, prev, from_plan,
                                [v for v in voices if seg.id in v["later"]], {**ways, "ratio": raw.get("ratio")})
        if free_cut and "make_edl.py" in rep["next"] and (rep["next"].startswith(EDIT_STEPS) or not rep["edit"]):
            # a cut made by hand holds what its maker put into it: a segment it leaves out is not open work, and
            # make_edl.py - which these steps name - never builds a free cut again
            rep.pop("pick", None)
            rep["next"] = "" if not rep["edit"] or rep["edit"]["level"] != "WARN" else (
                f"this cut still shows another clip of {seg.id} than the accepted one (the edit line below): set that entry's "
                f"\"video\" by hand in {edl_path}, or make the cut again from the episode's edit list (delete the file, then "
                f"{py('make_edl.py')} {cli(ep_path)} --free-cut-from <the episode's edit list> --out {cli(edl_path)}) - "
                f"make_edl.py does not rebuild a free cut")
        reports.append(rep)
        acc = rep["accepted"]
        head = (f"accepted{' with a deviation' if acc['deviation'] else ''}: {acc['take']}"
                + (f", seed {acc['seed']}" if acc.get("seed") is not None else "")
                + (f" (ends differently from the plan: {'; '.join(acc['deviations'])[:220]})" if acc.get("deviations") else "")
                + ("" if acc["on_disk"] else "  (the file is no longer on disk)" if not rep["next"] else "  !! NOT ON DISK")
                + ("  !! THE FILE WAS REPLACED since" if acc.get("changed") else "")
                + ("  (its take record - run.json, media.json, prompt.txt - is gone from the folder: a second pass of it cannot "
                   "be made any more, and nothing can check a clip against it)" if acc.get("record_lost") else "")) \
            if acc else ("rejected" if seg.status == "rejected" else "not accepted")
        print(f"\n{seg.id}  {seg.duration} s {seg.mode}  -  {head}")
        if rep["missing_files"]:
            print(f"     files      {len(rep['missing_files'])} missing: {', '.join(rep['missing_files'][:4])}"
                  + (" ..." if len(rep["missing_files"]) > 4 else ""))
        if rep["first_check"]:
            print(f"     first      !! {rep['first_check']['why']}")
        if rep["join"]:
            print(f"     cut        !! {rep['join'][:260]}")
        if rep["unread_shot"]:
            print(f"     shot 1     !! {rep['unread_shot']}")
        print(f"     prompt     {rep['prompt_note']}")
        if rep["script_drift"]:
            print(f"     !!         {rep['script_drift']}")
        stale = [] if acc else rep["drafts_out_of_date"]         # once a take is accepted the other drafts no longer matter
        line = f"{len(rep['drafts'])} draft(s)" + (f", {len(stale)} of them made from an earlier prompt ({', '.join(stale[:3])})" if stale else "")
        if rep["drafts_without_clip"]:
            line += (f" (+ {len(rep['drafts_without_clip'])} record(s) whose clip is no longer on disk: "
                     f"{', '.join(rep['drafts_without_clip'][:3])}{' ...' if len(rep['drafts_without_clip']) > 3 else ''})")
        if not acc and rep["prompt"] == "changed" and len(rep["drafts"]) > len(stale):
            line += " - made from the prompt on disk, which is out of date (the prompt line): once it is rebuilt they count as made from an earlier prompt"
        if acc and acc["take"] in rep["drafts_out_of_date"]:
            line += " (the accepted one was made from an earlier prompt: a second pass takes the media.json kept in its folder)"
        if rep["pending"]:
            line += (f"; !! {len(rep['pending'])} job(s) queued and never collected (" + ", ".join(x["take"] for x in rep["pending"][:3])
                     + ") - running, finished or gone on the server")
        if rep["failed"]:
            line += (f"; {len(rep['failed'])} take(s) ended without a result (" + "; ".join(
                f"{x['take']}: {x['status']}" + (f" - {x['error'][:90]}" if x["error"] else "") for x in rep["failed"][:3]) + ")")
        for p in rep["second_passes"]:
            line += (f"; second pass {p['take']}" + (f" {p['size']}" if p["size"] else "")
                     + (" of the accepted take" if p["of_accepted"] else " (not of the accepted take)")
                     + ("" if p.get("crf") is None else f", saved with --crf {p['crf']}" if p["crf"] else ", saved without --crf")
                     + ("" if p["file"] and Path(p["file"]).exists() else " - its clip is no longer on disk (the record is all that is left)")
                     + (" - made in spite of a warning" if p["warnings"] else "")
                     + (f" - !! not run the way the take was made: {'; '.join(p['mismatch'])[:260]}" if p.get("mismatch") else ""))
        print(f"     takes      {line}")
        if rep["edit"]:
            e = rep["edit"]
            what = {"": "the accepted take or a second pass of it", "note": "a file that cannot be traced to a take"}.get(e["level"], "!! " + e["note"][:200])
            print(f"     edit       {e['clip']}" + (f" {e['size']}" if e["size"] else "") + f" - {what}")
        elif edl and free_cut:
            under = [str(e.get("id")) for e in edl.get("segments", []) if str(e.get("segment") or "") == seg.id]
            print(f"     edit       in this cut as {', '.join(under)}" if under else
                  "     edit       not in this cut (a free cut holds the entries its maker gave it)")
        elif edl:
            print("     edit       not in the edit list")
        for level, why in rep["subtitle_text"]:
            if not rep["script_drift"]:
                print(f"     subtitle   {'' if level == 'note' else '!! '}{why}")
            elif level == "STOP":                # the `!!` line above names both versions: here, that the edit already has the new one
                print("     subtitle   !! the entry in the edit list already carries the storyboard's new words: as it stands the film "
                      "shows words the clip does not speak (mix_episode.py ends with exit code 4 until the line above is settled)")
        if rep["next"]:
            print(f"     next       {rep['next']}")
        elif rep.get("optional"):
            print(f"     optional   {rep['optional']}")
        prev = rep

    # ---- the episode as a whole ---------------------------------------------------------------------------
    print("\nafter the segments")
    post = {"edit_list": edl_path.exists(), "segments_in_edit": len(entries), "subtitles": None, "mix": None}
    todo = ""
    if not edl:
        print("     edit       no edit list yet")
        rough = edl_path.with_name(f"{name}_rough.edl.json")
        if len(reports) > 1 and all(r["accepted"] for r in reports) and not rough.exists():
            # the cheapest moment to see that two takes of one room do not sit together: before the second pass
            print(f"     rough cut  optional, before the second pass - the accepted drafts as one film, and both sides of every cut "
                  f"on one sheet (brightness and tint between segments of one scene are compared): "
                  f"{py('make_edl.py')} {cli(ep_path)} --accepted --out {cli(rough)}, then {py('contact_sheet.py')} --edl {cli(rough)}")
        if all(r["accepted"] for r in reports):
            todo = f"{py('make_edl.py')} {cli(ep_path)} --selects {cli(selects)} --out {cli(edl_path)}"
        waiting = [(r["id"], r["pick"]) for r in reports if r.get("pick")]
        if len(waiting) > 1:
            # each segment's own line names its --pick; run one by one, every command but the last ends with exit code 2
            # (the other segments have no clip yet). One command for all of them:
            print(f"     edit       all {len(waiting)} segment(s) that wait for it in one command: {py('make_edl.py')} {cli(ep_path)} "
                  f"--selects {cli(selects)} --out {cli(edl_path)} " + " ".join(f"--pick {sid_}={cli(c)}" for sid_, c in waiting)
                  + ("" if len(waiting) == len(reports) else " (it ends with exit code 2 while other segments have no clip yet)"))
        if waiting and len(waiting) == len(reports):         # the picks build the whole edit list: what follows is the subtitles
            todo = f"{py('retime_subtitles.py')} {cli(edl_path)} --out {cli(Path('subs') / edl_lib.list_name(edl_path))}"
    else:
        absent = [r["id"] for r in reports if not r["edit"]]
        if edl.get("free_cut"):                               # a cut of its own (a trailer): what it holds, not what it lacks
            _f, plan_, total_ = edl_lib.timeline(edl)
            print(f"     edit       {edl_path} is a free cut: {len(plan_)} entr{'y' if len(plan_) == 1 else 'ies'} "
                  f"({', '.join(str(p_['id']) for p_ in plan_[:8])}{', ...' if len(plan_) > 8 else ''}), {total_ / _f:.1f} s - cut by "
                  f"hand in the file; the lines above are about the episode's takes")
        else:
            print(f"     edit       {len(entries)} of {len(reports)} segment(s) in {edl_path}" + (f"; missing: {', '.join(absent)}" if absent else ""))
        words, cards = title_lib.listed(edl), [s for s in edl.get("segments", []) if title_lib.is_card(s)]
        if words or cards:
            _f, plan_, total_ = edl_lib.timeline(edl)
            shown, unshown = title_lib.resolve(edl, plan_, _f, total_)
            gone = [str(s.get("video")) for s in cards if not edl_lib.resolve(edl_path, str(s.get("video") or "")).is_file()]
            amiss = title_lib.card_notes(edl, edl_path)
            print(f"     titles     {len(shown)} text(s) on the picture" + (f", {len(cards)} card(s)" if cards else "")
                  + " - drawn by mix_episode.py from the edit list (list them: " + f"{py('add_titles.py')} {cli(edl_path)} --list)"
                  + (f"; !! {len(words) - len(shown)} of the edit list's titles cannot be shown: {unshown[0]}" if len(words) > len(shown) else "")
                  + (f"; !! the clip of a card is not on disk ({', '.join(gone)}): add the card again" if gone else "")
                  + "".join(f"; !! {x}" for x in amiss))
            post["titles"], post["cards"] = len(shown), len(cards)
        sub = edl.get("subtitles")
        free = bool(edl.get("free_cut"))
        # in a cut made by hand a line that is not spoken inside the part its entry shows has no time on purpose
        lines = [ln for s in edl.get("segments", []) for ln in s.get("lines") or []
                 if not (free and ln.get("needs_review") == "not_heard" and ln.get("start") is None)]
        if not lines:
            post["subtitles"] = "no lines"
            print("     subtitles  the episode has no lines")
        elif not sub:
            post["subtitles"] = "not timed"
            print("     subtitles  not timed yet")
            todo = todo or retime()
        elif edl_lib.subtitles_stale(edl, edl_path):
            post["subtitles"] = "stale"
            print("     subtitles  !! timed on another cut (a clip or an in / out frame changed since): the times in the edit list "
                  "and the .srt / .ass belong to the old one")
            todo = todo or retime()
        elif any(ln.get("start") is None or ln.get("end") is None for ln in lines):
            # an entry rebuilt since (make_edl.py --pick / --overwrite): same clip and frames, its lines without their times
            bare = sorted({s["id"] for s in edl.get("segments", []) for ln in s.get("lines") or []
                           if (ln.get("start") is None or ln.get("end") is None)
                           and not (free and ln.get("needs_review") == "not_heard")})
            post["subtitles"] = "stale"
            print(f"     subtitles  !! {len(bare)} segment(s) have lines without a time ({', '.join(bare[:6])}) - their entries were "
                  f"rebuilt after the subtitles were timed")
            todo = todo or retime()
        else:
            review = [ln for ln in lines if ln.get("needs_review")]
            post["subtitles"] = "timed"
            print("     subtitles  timed for this cut" + (f"; {len(review)} line(s) marked for review" if review else ""))
        report = final.with_suffix(".mix.report.json")
        if not final.exists():
            post["mix"] = "not made"
            print(f"     mix        not made yet ({final})")
            if not absent and post["subtitles"] in ("timed", "no lines"):
                # with the list's own subtitle file when it is there and of this cut; else with the .ass the last retime
                # run wrote (the lines may have been timed under another prefix than the list's name)
                own = Path("subs") / (cut + ".ass")
                timed = next((str(f) for f in (sub or {}).get("files") or []
                              if str(f).lower().endswith(".ass") and not str(f).lower().endswith(".en.ass")), None)
                fits = own.is_file() and not edl_lib.subtitle_file_stale(edl, edl_path, own)
                todo = todo or f"{py('mix_episode.py')} {cli(edl_path)} --out {cli(final)}" \
                               + (f" --ass {cli(own if fits or not timed else Path(timed))}" if post["subtitles"] == "timed" else "")
        else:
            stale = edl_lib.mix_is_stale(edl, report_path=report if report.exists() else None, edl_path=edl_path)
            post["mix"] = "stale" if stale else "made"
            unfinished = bool(absent) or any(r["edit"] and r["edit"]["level"] == "WARN" for r in reports)
            unspoken = any(level == "STOP" for r in reports for level, _why in r.get("subtitle_text") or [])
            print(f"     mix        {final}" + (f" - !! {stale}" if stale else " belongs to this cut")
                  + (" - a cut that is not the final one (see the edit lines above)" if unfinished and not stale else "")
                  + (" - !! with a subtitle that shows words the clip does not speak (the `subtitle` line of that segment)"
                     if unspoken and not stale else ""))
            if stale:                    # mixed again the way it was mixed: with the subtitles it had burned in ...
                try:
                    made_as = json.loads(report.read_text(encoding="utf-8")) if report.exists() else {}
                except (OSError, ValueError):
                    made_as = {}
                burned = made_as.get("subtitles_file")
                if not report.exists() and post["subtitles"] == "timed":
                    burned = str(Path("subs") / (cut + ".ass"))
                evened = made_as.get("match_scenes") if isinstance(made_as.get("match_scenes"), dict) else None
                if burned and edl_lib.subtitle_file_stale(edl, edl_path, edl_lib.resolve(edl_path, burned)):
                    todo = todo or retime(burned)        # the file it burns is of the old cut: that file first, then the mix
                todo = todo or f"{py('mix_episode.py')} {cli(edl_path)} --out {cli(final)}" + (f" --ass {cli(Path(burned))}" if burned else "") \
                    + (f" --match-scenes --match-strength {evened.get('strength', 0.7):g}" if evened and evened.get("fixes") else "")
                if evened and evened.get("fixes"):       # ... and evened out between takes, if it was
                    post["mix_match_scenes"] = evened.get("strength")
        # other films mixed from this edit list: another subtitle language, a version without burned text
        for other in sorted(final.parent.glob("*.mix.report.json")) if final.parent.is_dir() else []:
            if other.resolve() == report.resolve():
                continue
            try:
                rep2 = json.loads(other.read_text(encoding="utf-8"))
                same_list = isinstance(rep2, dict) and rep2.get("edl") and Path(rep2["edl"]).resolve() == Path(edl_path).resolve()
            except (OSError, ValueError):
                continue
            film2 = Path(str(rep2.get("output") or "")) if same_list else None
            if not film2 or not film2.exists():
                continue
            stale2 = edl_lib.mix_is_stale(edl, report_path=other, edl_path=edl_path)
            burned2 = rep2.get("subtitles_file")
            print(f"     also mixed {film2} (" + (f"subtitles {burned2}" if burned2 else "no burned subtitles") + ")"
                  + (f" - !! {stale2}" if stale2 else " - belongs to this cut"))
            post.setdefault("other_films", []).append({"file": str(film2), "subtitles": burned2, "state": "stale" if stale2 else "made"})
        by_size: dict = {}
        for sid_, e in entries.items():
            if e.get("src_size"):
                by_size.setdefault(e["src_size"], []).append(sid_)
        if len(by_size) > 1:                 # one refine among drafts: every segment is "done", the film is not even
            order = sorted(by_size, key=lambda z: -int(z.split("x")[0]) * int(z.split("x")[1]))
            print("     sizes      " + "; ".join(f"{z}: {', '.join(by_size[z])}" for z in order) + " - the film mixes clips of "
                  "different size (second passes and drafts): the smaller ones are scaled up and look softer beside the others. "
                  "Give them a second pass too (their `optional` lines), or accept the difference")
            post["sizes"] = {z: by_size[z] for z in order}
        for kind, where, why in edl_lib.exports_state(edl, edl_path):
            print(f"     export     {kind}: {where}" + (f" - !! {why}: export again" if why else " - made from this cut"))
            post.setdefault("exports", {})[kind] = why or "current"
        # clips in the selects folder that the edit does not use (a rough cut's leftovers): --overwrite would take them back
        used = {Path(str(e.get("video") or "")).resolve() for e in entries.values()}
        spare = []
        if selects.is_dir():
            for r in reports:
                for c in sorted(selects.glob(f"{r['id']}*")):
                    if c.suffix.lower() in take_records.VIDEO_EXT and c.is_file() and c.resolve() not in used:
                        raw_seg = next(x for x in raw["segments"] if x["id"] == r["id"])
                        level, _why = take_records.provenance(raw_seg, c, ep_path)
                        spare.append(c.name + (" (not the accepted take)" if level == "WARN" else ""))
        if spare:
            print(f"     selects    {selects} holds {len(spare)} clip(s) the edit list does not use: {', '.join(spare[:6])} - take out the "
                  f"ones that are not accepted takes; make_edl.py offers them by name and a rebuild from that folder would use them")
        # the score is optional and belongs to the finished cut: its length is the length of the cut
        music = edl.get("music") if isinstance(edl.get("music"), dict) else None
        if music and music.get("file"):
            there = edl_lib.resolve(edl_path, music["file"]).exists()
            post["music"] = "set" if there else "missing"
            print(f"     music      {music['file']}" + ("" if there else "  !! NOT ON DISK - the mix stops on a missing file"))
        else:
            post["music"] = "none"
            try:
                fps_cut, _plan, n_frames = edl_lib.timeline(edl)
            except (KeyError, ValueError, TypeError):
                fps_cut, n_frames = 24.0, 0
            if (absent and not edl.get("free_cut")) or not n_frames:
                print("     music      none in the edit list (optional) - make a score once every segment is in the cut: the cut's length "
                      "is the length to ask for")
            else:
                print(f"     music      none in the edit list (optional). The cut is {n_frames / fps_cut:.1f} s; a score for it: "
                      f"{py('comfy_submit.py')} {cli(FLOWS / 'acestep15_music.api.json')} --set \"94.tags=<genre, instruments, mood>\" "
                      f"--set 120.value={max(10, math.ceil(n_frames / fps_cut) + 2)} --out {cli(Path('audio') / cut)} --tag score --dry-run; "
                      f"then name the file under \"music\" in {edl_path} and mix again (references/audio-and-post.md §2)")
        # a bed under a scene is optional as well: one steady room under segments that were made one by one
        beds = edl.get("ambience") if isinstance(edl.get("ambience"), dict) else {}
        scenes = []
        for s_ in edl.get("segments") or []:
            sc = s_.get("scene") if isinstance(s_, dict) and not title_lib.is_card(s_) else None
            if isinstance(sc, str) and sc and sc not in scenes:
                scenes.append(sc)
        gone = [f"{k}: {v.get('file')}" for k, v in beds.items()
                if isinstance(v, dict) and v.get("file") and not edl_lib.resolve(edl_path, v["file"]).exists()]
        bare = [sc for sc in scenes if sc not in beds]
        post["ambience"] = "missing" if gone else "none" if not beds else "set" if not bare else "some"
        if gone:
            print(f"     ambience   {'; '.join(gone)}  !! NOT ON DISK - the mix stops on a missing file")
        elif beds:
            print(f"     ambience   a bed under {'every scene' if not bare else 'scene ' + ', '.join(k for k in scenes if k in beds)}"
                  + (f"; none under {', '.join(bare)} (optional)" if bare else ""))
        elif scenes:
            print(f"     ambience   none in the edit list (optional): one steady bed under a scene hides the steps between the rooms of "
                  f"segments that were made one by one. A recording of a room, or one made from noise - {py('make_ambience.py')} --list, "
                  f"then {py('make_ambience.py')} <recipe> --out {cli(Path('audio') / cut / ('amb_' + scenes[0] + '.wav'))} --edl {cli(edl_path)} "
                  f"--scene {cli(scenes[0])}" + (f" (the scenes of this cut: {', '.join(scenes)})" if len(scenes) > 1 else "")
                  + " and mix again (references/audio-and-post.md §2)")
    if todo and not any(r["next"] for r in reports):
        print(f"     next       {todo}")
    elif todo:                                   # segments are open: theirs come first, this one is what follows
        print(f"     then       {todo}")
    open_segments = [r["id"] for r in reports if r["next"]]
    # a !! line that comes with no command (a line edited after its take was accepted, a subtitle that shows other words
    # than the clip speaks): a decision, not "nothing more"
    undecided = [r["id"] for r in reports if not r["next"]
                 and (r["script_drift"] or any(level != "note" for level, _why in r.get("subtitle_text") or []))]
    behind = [k for k in ("subtitles", "mix") if post.get(k) in ("stale", "not timed", "not made")] \
        + [f"the film {x['file']}" for x in post.get("other_films") or [] if x["state"] == "stale"] \
        + (["export"] if any(v != "current" for v in (post.get("exports") or {}).values()) else [])
    print(f"\n{len(reports) - len(open_segments) - len(undecided)} of {len(reports)} segment(s) need nothing more"
          + (f"; open: {', '.join(open_segments)}" if open_segments else "")
          + (f"; a `!!` line above waits for a decision: {', '.join(undecided)}" if undecided else "")
          + (f"; after the segments, still to make (again): {', '.join(behind)}" if behind and edl else ""))
    if a.json:
        out = Path(a.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"episode": str(ep_path), "voices": voices, "segments": reports, "post": post, "next": todo},
                                  ensure_ascii=False, indent=1),
                       encoding="utf-8")
        print(f"written: {out}")


if __name__ == "__main__":
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
