#!/usr/bin/env python3
"""What takes the space in a project, and which of it the film no longer rests on. Reads only; nothing is deleted.

    python disk_report.py                    # sizes by kind, for every episode under takes/
    python disk_report.py --paths A          # only the paths of one tier, one per line - to look through, then delete yourself
    python disk_report.py --paths B > logs/can_go.txt
    python disk_report.py --comfyui D:\\ComfyUI_windows_portable\\ComfyUI      # also measure ComfyUI's own folders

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
script that wrote them (qc/, final/, subs/). Two places it cannot see by itself are in ComfyUI: output/ keeps its own
copy of every take (comfy_submit.py fetched them - that copy can go), and input/ keeps every file that was uploaded
(pictures, voice samples, the latents of --from-latent runs - uploaded again when needed).

--comfyui <the ComfyUI folder> measures those too, still reading only: models/ (the files the shipped workflows
load, set by set, with the workflows that load each set and how many takes and pictures of this project were made
with them; the files no shipped workflow names; unfinished downloads), output/ (and how much of it this project
already holds a copy of - same file name and size), input/, temp/, and the HuggingFace cache of this user. It works
without a project too (run anywhere; the project part is left out).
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


SKILL = HERE.parent


def files_under(root: Path) -> list[tuple[Path, int]]:
    out = []
    try:
        for f in root.rglob("*"):
            try:
                if f.is_file():
                    out.append((f, f.stat().st_size))
            except OSError:
                continue
    except OSError:
        pass
    return out


def comfyui_report(given: Path, project: Path | None) -> tuple[list[str], dict]:
    """What ComfyUI's own folders hold. Reads only. -> (lines to print, the same as data)"""
    root = given
    if not (root / "models").is_dir() and (root / "ComfyUI" / "models").is_dir():
        root = root / "ComfyUI"                              # the portable build: the folder above was given
    if not (root / "models").is_dir() and not (root / "main.py").is_file():
        return [f"--comfyui {given}: no models/ folder and no main.py in it - give the ComfyUI folder itself (in the portable "
                f"build: ...\\ComfyUI_windows_portable\\ComfyUI)"], {}
    lines = [f"ComfyUI at {root}  (read only - nothing is deleted)"]
    data: dict = {"root": str(root)}

    # which shipped workflow loads which model file, and which workflows this project's takes and pictures were made with
    listed = read(SKILL / "assets" / "workflows" / "models.json")
    flows = {}
    for wf in sorted((SKILL / "assets" / "workflows").glob("*.api.json")):
        try:
            flows[wf.name] = wf.read_text(encoding="utf-8")
        except OSError:
            continue
    made_with: dict = {}
    if project is not None:
        for rec in project.rglob("run.json"):
            if "_prev_" in rec.as_posix():
                continue
            name = Path(str(read(rec).get("workflow") or "")).name
            if name:
                made_with[name] = made_with.get(name, 0) + 1
    models = root / "models"
    found = files_under(models)
    total = sum(n for _f, n in found)
    known = {(str(item.get("folder")), Path(str(item.get("path"))).name): item for item in listed.get("files") or []}
    lines.append(f"  models/   {gb(total)}")
    mine = 0
    sets: dict = {}
    for (folder, name), item in known.items():
        f = models / folder / name
        entry = sets.setdefault(item.get("set", "?"), {"have": 0, "of": 0, "bytes": 0, "loaded_by": set()})
        entry["of"] += 1
        entry["loaded_by"].update(w for w, text in flows.items() if f'"{name}"' in text)
        try:
            if f.is_file():
                entry["have"] += 1
                entry["bytes"] += f.stat().st_size
                mine += f.stat().st_size
        except OSError:
            pass
    data["sets"] = {}
    for key, entry in sets.items():
        if not entry["have"]:
            continue
        loaders = sorted(entry["loaded_by"])
        takes_n = sum(made_with.get(w, 0) for w in loaders)
        used = "" if project is None else (f"; {takes_n} take(s) / picture(s) of this project were made with them" if takes_n else
                                           "; nothing in this project was made with them (as far as the run.json records here show)")
        families: dict = {}                                  # h3_ref2va_sage_refine.api.json -> h3_ref2va*
        for w in loaders:
            fam = "_".join(w.replace(".api.json", "").split("_")[:2]) + "*"
            families[fam] = families.get(fam, 0) + 1
        named = ", ".join(f"{fam} ({n})" for fam, n in sorted(families.items(), key=lambda kv: (key not in kv[0], kv[0])))
        lines.append(f"      {gb(entry['bytes']):>10}  set {key:<7} {entry['have']} of {entry['of']} file(s) - loaded by "
                     f"{len(loaders)} shipped workflow(s): {named}{used}")
        data["sets"][key] = {"bytes": entry["bytes"], "files": entry["have"], "of": entry["of"], "workflows": loaders,
                             "made_with_them": takes_n if project is not None else None}
    here = {(f.parent.name, f.name) for f, _n in found}
    other = sorted(((n, f) for f, n in found if (f.parent.name, f.name) not in known and not f.name.endswith(".part")
                    and n >= 100 * 2**20), reverse=True)
    parts = [(n, f) for f, n in found if f.name.endswith(".part")]
    if other:
        lines.append(f"      {gb(sum(n for n, _f in other)):>10}  {len(other)} other file(s) of 100 MB or more - no workflow of this skill "
                     f"names them (models of other workflows, older versions): yours to judge")
        for n, f in other[:8]:
            lines.append(f"          {gb(n):>10}  {f.relative_to(models).as_posix()}")
        if len(other) > 8:
            lines.append(f"          ... and {len(other) - 8} more")
    if parts:
        lines.append(f"      {gb(sum(n for n, _f in parts)):>10}  {len(parts)} unfinished download(s) (*.part) - fetch_models.py --download "
                     f"carries on from them; delete one only if its set is not wanted")
    lines.append("      a set can go when you run none of the workflows that load it (the line of each set names them: a set is "
                 "often loaded by the workflows of another one too) - its files come back with fetch_models.py --sets <set> "
                 "--download; the download is the price, the sizes are in assets/workflows/models.json")
    data["models"] = {"bytes": total, "of_this_skill": mine, "other": [[f.as_posix(), n] for n, f in other],
                      "unfinished": [[f.as_posix(), n] for n, f in parts]}

    # output/: ComfyUI's copy of everything it rendered. What this project fetched has the same name and size here.
    # A file is never its own copy: with ComfyUI's folder inside the project, its files are not the project's; with the
    # project inside output/, the project's files are not ComfyUI's renders
    def within(f: Path, folder: Path) -> bool:
        return folder == f or folder in f.parents
    root_dir = root.resolve()
    proj_dir = project.resolve() if project is not None else None
    comfy_in_project = proj_dir is not None and within(root_dir, proj_dir)
    mine_by_name: dict = {}
    if proj_dir is not None:
        for f, n in files_under(proj_dir):
            if n >= 1024 and not (comfy_in_project and within(f, root_dir)):
                mine_by_name.setdefault((f.name, n), f)
    out_files = files_under(root_dir / "output")
    own = [(f, n) for f, n in out_files if proj_dir is not None and not comfy_in_project and within(f, proj_dir)]
    renders = [x for x in out_files if x not in own] if own else out_files
    copies = [(f, n) for f, n in renders if (f.name, n) in mine_by_name]
    out_total = sum(n for _f, n in out_files)
    line = f"  output/   {gb(out_total)}  {len(out_files)} file(s) - ComfyUI's own copy of what it rendered"
    if own:
        line += (f"; {len(own)} of them ({gb(sum(n for _f, n in own))}) are THIS PROJECT itself - its folder lies inside output/: "
                 f"they are the project, not copies, and stay. Of the other {len(renders)}, ")
    if project is not None and out_files:
        line += (f"{'' if own else '; '}{len(copies)} {'' if own else 'of them '}({gb(sum(n for _f, n in copies))}) "
                 f"{'is' if len(copies) == 1 else 'are'} in this project too (same file name and size): that part can go. The rest "
                 f"is not in this project (other projects, runs started in the browser) - look before deleting")
    lines.append(line)
    in_files = files_under(root / "input")
    kinds: dict = {}
    for f, n in in_files:
        kinds[f.suffix.lower() or "(none)"] = kinds.get(f.suffix.lower() or "(none)", 0) + n
    top = ", ".join(f"{k} {gb(n)}" for k, n in sorted(kinds.items(), key=lambda kv: -kv[1])[:4])
    lines.append(f"  input/    {gb(sum(n for _f, n in in_files))}  {len(in_files)} file(s)" + (f" ({top})" if top else "")
                 + " - every picture, voice sample and latent a job was given; comfy_submit.py uploads a file again when a job "
                   "needs it, so this can go (files you put there by hand for workflows run in the browser are yours to judge)")
    tmp_files = files_under(root / "temp")
    lines.append(f"  temp/     {gb(sum(n for _f, n in tmp_files))}  {len(tmp_files)} file(s) - previews; ComfyUI removes this folder itself "
                 f"each time it starts and when it closes (read in its source, v0.37.2)")
    data.update({"output": {"bytes": out_total, "files": len(out_files), "in_project_too": [len(copies), sum(n for _f, n in copies)],
                            "the_project_itself": [len(own), sum(n for _f, n in own)]},
                 "input": {"bytes": sum(n for _f, n in in_files), "files": len(in_files)},
                 "temp": {"bytes": sum(n for _f, n in tmp_files), "files": len(tmp_files)}})

    import os
    # where huggingface_hub keeps what it downloads: HF_HOME (else XDG_CACHE_HOME/huggingface, else ~/.cache/huggingface),
    # its models in hub/ below that - unless HF_HUB_CACHE (or the older HUGGINGFACE_HUB_CACHE) names another folder for them
    cache = Path(os.environ.get("HF_HOME") or (Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "huggingface"))
    hub = Path(os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE") or cache / "hub")
    if not cache.is_dir() and hub.is_dir():
        cache = hub
    if cache.is_dir():
        # snapshots/ holds links into blobs/ where the system allows links: a link is not a second copy
        real = [(f, x) for f, x in files_under(cache) if not f.is_symlink()]
        if hub.is_dir() and cache != hub and cache not in hub.parents:               # the models live somewhere else
            real += [(f, x) for f, x in files_under(hub) if not f.is_symlink()]
        n = sum(x for _f, x in real)
        repos: dict = {}                                     # <hub>/models--<owner>--<name>/...
        for f, x in real:
            try:
                inside = f.relative_to(hub).parts
            except ValueError:
                continue
            if len(inside) > 1:
                repos[inside[0]] = repos.get(inside[0], 0) + x
        if n >= 100 * 2**20:
            apart = hub.is_dir() and cache != hub and cache not in hub.parents
            lines.append(f"  HuggingFace cache {cache}{' and ' + str(hub) if apart else ''}: {gb(n)} - kept by tools that download through huggingface_hub "
                         f"(fetch_models.py does not use it). A model that is in models/ as well is there twice: the copy in "
                         f"the cache can go, and a tool that wants it downloads it again")
            for repo, size in sorted(repos.items(), key=lambda kv: -kv[1])[:6]:
                if size < 50 * 2**20:
                    break
                lines.append(f"          {gb(size):>10}  {repo}"
                             + ("  <- the speech model of retime_subtitles.py / qc_dialogue.py: without it the next run of "
                                "either downloads it again" if "faster-whisper" in repo.lower() else ""))
        data["huggingface_cache"] = {"path": str(cache), "bytes": n,
                                     "largest": [[r_, s_] for r_, s_ in sorted(repos.items(), key=lambda kv: -kv[1])[:6]]}
    lines.append("  before deleting anything there: close ComfyUI, or at least let its queue run empty - a job reads input/ when "
                 "it starts and writes output/ when it ends, and Windows does not delete a model file that is open")
    return lines, data


def main():
    _utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("Run it from"):])
    ap.add_argument("--takes", default="takes", help="default: takes")
    ap.add_argument("--episodes", default="episodes", help="folder of the storyboards; default: episodes")
    ap.add_argument("--edit", default="edit", help="folder of the edit lists; default: edit")
    ap.add_argument("--paths", choices=sorted(TIERS), help="print only the paths of this tier, one per line")
    ap.add_argument("--json", help="also write the findings to this file")
    ap.add_argument("--comfyui", help="the ComfyUI folder (the one that holds main.py and models/): also measure its models/, "
                                      "output/, input/ and temp/, and the HuggingFace cache. Reads only")
    a = ap.parse_args()
    takes = Path(a.takes)
    if a.comfyui:                                            # a wrong folder is said before anything is measured
        given = Path(a.comfyui)
        if not any(((r / "models").is_dir() or (r / "main.py").is_file()) for r in (given, given / "ComfyUI")):
            print(comfyui_report(given, None)[0][0], file=sys.stderr)
            sys.exit(2)
    if not takes.is_dir():
        if a.comfyui and not a.paths:                        # ComfyUI's folders can be measured from anywhere
            comfy_lines, comfy = comfyui_report(Path(a.comfyui), None)
            print("\n".join(comfy_lines))
            print(f"(no folder {takes} here, so nothing is said about a project: run this from the project root to see which "
                  f"takes can go and how much of output/ the project already holds)")
            if a.json:
                Path(a.json).parent.mkdir(parents=True, exist_ok=True)
                Path(a.json).write_text(json.dumps({"comfyui": comfy}, ensure_ascii=False, indent=1), encoding="utf-8")
            return
        print(f"no folder {takes} here - run this from the project root (the folder that holds episodes/ and takes/)", file=sys.stderr)
        sys.exit(2)

    boards = {p.stem: read(p) for p in sorted(Path(a.episodes).glob("*.json"))}
    import storyboard
    for name, board in list(boards.items()):
        said = storyboard.raw_problem(board) if board else ""
        if said:                             # which takes it has accepted cannot be read off it: none of its folders is
            print(f"WARN  {a.episodes}/{name}.json cannot be read as a storyboard ({said}). Which takes it has accepted is "   # called free
                  f"not known, so the take folders under {takes}/{name} are in no tier below - run validate_episode.py on "
                  f"the file, repair it, and run this again")
            boards[name] = {}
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
    comfy: dict = {}
    if a.comfyui:
        comfy_lines, comfy = comfyui_report(Path(a.comfyui), Path.cwd())
        print("\n".join(comfy_lines))
    else:
        print("not seen from here: ComfyUI's own output/ (its copy of every take - the take folders have theirs) and input/ "
              "(every uploaded picture, voice sample and latent - uploaded again when a job needs them), and the models. "
              "To measure them too: add --comfyui <the ComfyUI folder>")
    print(f"paths of one tier, to look through before deleting anything: python {Path(__file__).resolve()} --paths A   (or B, C)")
    if a.json:
        out = Path(a.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"takes": here_total, "keep": keep, "unknown": [[p.as_posix(), n] for p, n in unknown],
                                   "tiers": {t: [[p.as_posix(), n, w] for p, n, w in v] for t, v in tiers.items()},
                                   **({"comfyui": comfy} if comfy else {})},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"written: {out}")


if __name__ == "__main__":
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
