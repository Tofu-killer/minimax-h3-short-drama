#!/usr/bin/env python3
"""What takes the space in a project, and which of it the film no longer rests on. Reads only; nothing is deleted.

    python disk_report.py                    # sizes by kind, for every episode under takes/
    python disk_report.py --paths A          # only the paths of one tier, one per line - to look through, then delete yourself
    python disk_report.py --paths B > logs/can_go.txt

Run it from the project root. It reads the storyboards (episodes/*.json: which take each segment has accepted), the
edit lists (edit/*.edl.json: which clips a film is cut from) and the take folders, and sorts what is under takes/ into

  KEEP  the accepted take of every segment (the storyboard records its path and content; the next segment may open from
        its last frame), every clip an edit list uses, the drafts of segments that are not accepted yet (the candidates
        still to choose from), and jobs that were queued and never collected
  A     nothing reads these: _prev_... folders (an earlier run that a later one pushed aside), *_trimmed copies (the edit
        trims by itself), the records of takes that failed
  B     alternatives that were not chosen: the other drafts of a segment that is accepted, and second passes that no edit
        list uses and that do not belong to the accepted take. Gone means no second look at them. Most of their size is
        the kept latent: deleting only the .latent files of these folders keeps every clip
  C     the kept latent (two .latent files) of an accepted take. Only a later second pass reads it; without it that
        second pass samples the first pass again from the seed - minutes more, and a result that was not checked to be
        the same picture. The report says for each whether a second pass of the segment is already in an edit list

A take folder under an episode that has no storyboard here (episodes/<name>.json) is reported as unknown and is in no
tier. Beside takes/ the report gives the size of the other project folders - most of them can be made again by the
script that wrote them (qc/, final/, subs/). Two places it cannot see are in ComfyUI itself: output/ keeps its own copy
of every take (comfy_submit.py fetched them - that copy can go), and input/ keeps every file that was uploaded
(pictures, voice samples, the latents of --from-latent runs - uploaded again when needed).
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "h3lib"))
import takes as take_records  # noqa: E402

TIERS = {"A": "nothing reads these", "B": "alternatives that were not chosen", "C": "kept latents of accepted takes"}


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def size(path: Path) -> int:
    try:
        if path.is_file():
            return path.stat().st_size
        return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
    except OSError:
        return 0


def gb(n: int) -> str:
    return f"{n / 2**30:.2f} GB" if n >= 2**30 / 100 else f"{n / 2**20:.1f} MB"


def read(path: Path) -> dict:
    try:
        d = json.loads(path.read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def main():
    _utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("Run it from"):])
    ap.add_argument("--takes", default="takes", help="default: takes")
    ap.add_argument("--episodes", default="episodes", help="folder of the storyboards; default: episodes")
    ap.add_argument("--edit", default="edit", help="folder of the edit lists; default: edit")
    ap.add_argument("--paths", choices=sorted(TIERS), help="print only the paths of this tier, one per line")
    ap.add_argument("--json", help="also write the findings to this file")
    a = ap.parse_args()
    takes = Path(a.takes)
    if not takes.is_dir():
        print(f"no folder {takes} here - run this from the project root (the folder that holds episodes/ and takes/)", file=sys.stderr)
        sys.exit(2)

    boards = {p.stem: read(p) for p in sorted(Path(a.episodes).glob("*.json"))}
    accepted: dict = {}                  # resolved take folder -> "<segment> in <storyboard>"
    for name, board in boards.items():
        for seg in board.get("segments") or []:
            if not isinstance(seg, dict) or not str(seg.get("status") or "").startswith("accepted"):
                continue
            rel = Path(str((seg.get("accepted_take") or {}).get("path") or ""))
            if rel.name:
                for base in ([Path()] if rel.is_absolute() else [Path.cwd(), (Path(a.episodes) / name).resolve().parent.parent]):
                    accepted[(base / rel).resolve().parent] = f"{seg.get('id', '?')} in {name}"
    used: dict = {}                      # resolved file -> edit list
    for edl in sorted(Path(a.edit).glob("*.edl.json")):
        for seg in read(edl).get("segments") or []:
            for key in ("video", "audio", "nondialogue"):
                if isinstance(seg, dict) and seg.get(key):
                    used[Path(str(seg[key])).resolve()] = edl.name

    # a clip the edit takes from selects/ is a copy: the take folder it was copied from is what says what it is (the tools
    # trace it by its bytes), so that folder is in use too
    by_size: dict = {}
    for f in takes.glob("*/*/*/*"):
        if f.is_file() and f.suffix.lower() in take_records.VIDEO_EXT:
            by_size.setdefault(f.stat().st_size, []).append(f)
    root = takes.resolve()
    for f, edl_name in list(used.items()):
        if root in f.parents or not f.is_file():
            continue
        same = by_size.get(f.stat().st_size) or []
        digest = take_records.sha256_file(f) if same else ""
        for cand in same:
            if take_records.sha256_file(cand) == digest:
                used[cand.resolve()] = f"{edl_name} (as the copy {f.name})"
    tiers: dict = {t: [] for t in TIERS}                 # (path, bytes, what)
    keep: dict = {"accepted takes (clip, record, the prompt they were made from)": [0, 0],
                  "clips an edit list uses, with their take folders": [0, 0],
                  "drafts of segments that are not accepted yet": [0, 0],
                  "jobs queued and never collected (comfy_submit.py --collect <folder>)": [0, 0]}
    unknown: list = []
    for ep_dir in sorted(p for p in takes.iterdir() if p.is_dir()):
        board = boards.get(ep_dir.name)
        segs = {str(s.get("id")): s for s in (board or {}).get("segments") or [] if isinstance(s, dict)}
        for seg_dir in sorted(p for p in ep_dir.iterdir() if p.is_dir()):
            seg = segs.get(seg_dir.name)
            seg_accepted = bool(seg and str(seg.get("status") or "").startswith("accepted"))
            for take in sorted(p for p in seg_dir.iterdir() if p.is_dir()):
                total = size(take)
                if take.name.startswith("_prev_"):
                    tiers["A"].append((take, total, "an earlier run pushed aside"))
                    continue
                aside = [p for p in take.iterdir() if p.is_dir() and p.name.startswith("_prev_")]
                trimmed = [p for p in take.iterdir() if p.is_file() and "_trimmed" in p.stem]
                for p in aside:
                    tiers["A"].append((p, size(p), "an earlier run pushed aside"))
                for p in trimmed:
                    tiers["A"].append((p, size(p), "a trimmed copy (the edit trims by itself)"))
                rest = total - sum(size(p) for p in aside + trimmed)
                rec = read(take / "run.json")
                here = take.resolve()
                in_edit = next((e for f, e in used.items() if f.parent == here), "")
                if board is None or seg is None:
                    unknown.append((take, rest))
                elif here in accepted or in_edit:
                    if here in accepted:
                        latents = [p for p in take.iterdir() if p.is_file() and p.suffix.lower() == ".latent"]
                        # the edit uses another clip of this segment: the second pass this latent was kept for is made
                        made = any(f.parent != here and f.parent.parent == here.parent for f in used)
                        for p in latents:
                            tiers["C"].append((p, size(p), "the second pass is in an edit list" if made
                                               else "no second pass in an edit list yet - think twice"))
                        rest -= sum(size(p) for p in latents)
                    slot = keep["accepted takes (clip, record, the prompt they were made from)"] if here in accepted \
                        else keep["clips an edit list uses, with their take folders"]
                    slot[0] += 1
                    slot[1] += rest
                elif (take / "handle.json").exists() and not rec:
                    keep["jobs queued and never collected (comfy_submit.py --collect <folder>)"][0] += 1
                    keep["jobs queued and never collected (comfy_submit.py --collect <folder>)"][1] += rest
                elif rec and rec.get("status") != "success":
                    tiers["A"].append((take, rest, f"the record of a take that failed ({rec.get('status')})"))
                elif not seg_accepted:
                    keep["drafts of segments that are not accepted yet"][0] += 1
                    keep["drafts of segments that are not accepted yet"][1] += rest
                else:
                    second = bool(rec.get("second_pass") or rec.get("from_latent")) or "_refine" in take.name
                    tiers["B"].append((take, rest, ("a second pass no edit list uses, not of the accepted take" if second
                                                    else "a draft that was not chosen") + f" ({seg_dir.name} is accepted)"))
    # a second pass of the accepted take that no edit list uses yet is not an alternative: it is the next thing to pick
    kept_back = []
    for item in list(tiers["B"]):
        take, _n, what = item
        rec = read(take / "run.json")
        acc = next((s.get("accepted_take") or {} for b in boards.values() for s in b.get("segments") or []
                    if isinstance(s, dict) and s.get("id") == take.parent.name and b is boards.get(take.parent.parent.name)), {})
        if "second pass" in what and acc.get("inputs_sha") and rec.get("inputs_sha") == acc.get("inputs_sha") \
                and (acc.get("seed") is None or rec.get("seed") == acc.get("seed")):
            tiers["B"].remove(item)
            kept_back.append(item)
    if kept_back:
        keep["second passes of an accepted take that no edit list uses yet (pick one: make_edl.py --pick)"] = \
            [len(kept_back), sum(n for _p, n, _w in kept_back)]

    if a.paths:
        for p, _n, _what in tiers[a.paths]:
            print(p.as_posix())
        return

    here_total = size(takes)
    print(f"{takes}/: {gb(here_total)}")
    print("  KEEP")
    for what, (count, n) in keep.items():
        if count:
            print(f"        {gb(n):>10}  {count:>4} folder(s)  {what}")
    for t, title in TIERS.items():
        n = sum(x[1] for x in tiers[t])
        print(f"  {t}     {gb(n):>10}  {len(tiers[t]):>4} item(s)    {title}"
              + {"A": " - _prev_ folders, _trimmed copies, records of failed takes",
                 "B": " - gone means no second look at them",
                 "C": " - a later second pass then samples the first pass again from the seed"}[t])
        kinds: dict = {}
        for _p, size_, what in tiers[t]:
            key = what.split(" (")[0]
            kinds.setdefault(key, [0, 0])
            kinds[key][0] += 1
            kinds[key][1] += size_
        for key, (count, size_) in sorted(kinds.items(), key=lambda kv: -kv[1][1]):
            print(f"        {gb(size_):>10}  {count:>4}            {key}")
        if t == "B" and tiers[t]:           # the clips are small beside their latents: the latents alone are a middle way
            lat = sum(size(f) for p, _n, _w in tiers[t] if p.is_dir() for f in p.glob("*.latent"))
            if lat:
                print(f"        {gb(lat):>10}                  of that in .latent files - deleting only those keeps every clip to look at "
                      f"(such a draft can no longer get a second pass from its latent)")
    if unknown:
        print(f"  ?     {gb(sum(n for _p, n in unknown)):>10}  {len(unknown):>4} folder(s)  no storyboard here says what they are "
              f"({a.episodes}/<name of the folder under {takes}>.json is missing, or has no such segment) - in no tier: "
              + ", ".join(sorted({p.parent.parent.name for p, _n in unknown})[:6]))
    others = []
    for p in sorted(Path.cwd().iterdir()):
        if p.is_dir() and p.resolve() != takes.resolve() and not p.name.startswith("."):
            n = size(p)
            if n >= 2**20:
                others.append((n, p.name))
    if others:
        print("beside it: " + ", ".join(f"{name}/ {gb(n)}" for n, name in sorted(others, reverse=True)[:10]))
    print("not seen from here: ComfyUI's own output/ (its copy of every take - the take folders have theirs) and input/ "
          "(every uploaded picture, voice sample and latent - uploaded again when a job needs them)")
    print(f"paths of one tier, to look through before deleting anything: python {Path(__file__).resolve()} --paths A   (or B, C)")
    if a.json:
        out = Path(a.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"takes": here_total, "keep": keep, "unknown": [[p.as_posix(), n] for p, n in unknown],
                                   "tiers": {t: [[p.as_posix(), n, w] for p, n, w in v] for t, v in tiers.items()}},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"written: {out}")


if __name__ == "__main__":
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
