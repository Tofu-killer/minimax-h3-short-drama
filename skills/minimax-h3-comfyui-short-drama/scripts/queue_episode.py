#!/usr/bin/env python3
"""A night of GPU work for one episode: the waiting takes, one after another, with nobody watching.

    python queue_episode.py episodes/ep01.json --drafts 4 --dry-run                     # what would run, and how long
    python queue_episode.py episodes/ep01.json --drafts 4 --confirm <id> --until 07:30  # run exactly that
    python queue_episode.py episodes/ep01.json --refine --dry-run                       # second passes of what is accepted
    python queue_episode.py --report logs/queue/ep01_<id>.json                          # the morning after

What it queues is what the overview (project_status.py) names as each segment's next GPU step, with the same workflow,
model files and settings:
  --drafts N   N seeds for every segment that is not accepted and whose prompt is built
  --refine     the second pass of every accepted take that has none (a draft the edit list already uses as it is: only
               when the segment is named with --segments)
A segment that needs something else first - a picture, a voice sample, its prompt built, a first frame looked at - is
listed with that step and left out. Nothing here builds prompts, makes pictures or accepts takes.

Every take is one call of comfy_submit.py: the same folders, records and takes log as a take made by hand. The other
scripts cannot tell the difference, and the same comfy_submit.py command typed afterwards finds the takes finished.

The preview (--dry-run) is saved under logs/queue/; --confirm <id> runs exactly what that preview showed, and needs the
storyboard to be the file the preview read. Each take also carries its own confirmation: one whose prompt, references
or folder changed after the preview is refused and reported, not made from something else. The same command again goes
on where a run stopped - takes that are made are skipped, a job that was queued and never fetched is collected, a take
that failed is tried again.

It stops by itself, says why and how to go on, when
  * the time given with --until has passed (the take that is running finishes; no new one starts)
  * --max-failures takes in a row have failed (default 2: the next would most likely fail the same way)
  * ComfyUI does not answer any more
  * a take is still on the server long after its estimate (ComfyUI may be stuck - nothing more is queued behind it)
  * the disk the takes go to has less than --min-free-gb left (default 2)
  * Ctrl+C (the job on the server keeps running; the same command collects it)

Order: second passes first, then drafts. Drafts go segment after segment - ComfyUI keeps a segment's encoded prompt and
references for its other seeds. --order round makes one seed of every segment before the second seed of any: each take
then starts with encoding again, but when the night is too short every segment still has its first candidates.

On Windows the script asks the system not to go to sleep while it runs. It cannot hold off a restart for updates
(pause Windows Update for the night), and a laptop that is closed sleeps all the same.

Options after a lone `--` are handed to comfy_submit.py for every take, e.g.  -- --poll 30  or  -- --set 146.value=false
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__

HERE = Path(__file__).resolve().parent
QUEUES = Path("logs") / "queue"
SLOW, SLOW_MIN = 4.0, 1800.0        # still on the server after this many estimates, and at least half an hour: stuck
SHOWN = ("done in", "ERROR", "finished but", "/free", "!!", "advice:")       # of comfy_submit.py's indented lines, to the console
OWN = ("--seed", "--batch", "--confirm", "--dry-run", "--plan-json", "--media", "--out", "--tag", "--from-latent",
       "--collect", "--server", "--log", "--force", "--preflight-only", "--write-workflow", "--free-every")


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def die(message: str, code: int = 2):
    print(message, file=sys.stderr)
    sys.exit(code)


def child_env() -> dict:
    env = dict(os.environ)
    env.update(PYTHONIOENCODING="utf-8", PYTHONUTF8="1", PYTHONUNBUFFERED="1", PYTHONDONTWRITEBYTECODE="1")
    return env


def call(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable] + args, capture_output=True, text=True, encoding="utf-8", errors="replace", env=child_env())


def hm(seconds: float) -> str:
    minutes = int(round(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def clock(stamp: float) -> str:
    return datetime.datetime.fromtimestamp(stamp).strftime("%H:%M")


def sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def until_stamp(text: str, now: float) -> float:
    """--until 07:30 -> the next time the clock shows that."""
    try:
        hour, minute = (int(x) for x in text.split(":"))
        at = datetime.datetime.fromtimestamp(now).replace(hour=hour, minute=minute, second=0, microsecond=0)
    except ValueError:
        die(f"--until takes a time of day as HH:MM (24 hours), e.g. --until 07:30 - not {text!r}")
    if at.timestamp() <= now:
        at += datetime.timedelta(days=1)
    return at.timestamp()


class Awake:
    """Windows: the system does not go to sleep while the script runs (the display may turn off). Elsewhere: nothing."""

    def __enter__(self):
        self.on = False
        if sys.platform == "win32":
            try:
                import ctypes
                # ES_CONTINUOUS | ES_SYSTEM_REQUIRED, held by this thread until it is cleared or the script ends
                self.on = bool(ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001))
            except Exception:  # noqa: BLE001
                self.on = False
        return self

    def __exit__(self, *exc):
        if self.on:
            try:
                import ctypes
                ctypes.windll.kernel32.SetThreadExecutionState(0x80000000)
            except Exception:  # noqa: BLE001
                pass


# ---- the preview ---------------------------------------------------------------------------------------------
def overview(a) -> dict:
    """What project_status.py finds: per segment its state and, when it can run as it stands, its GPU step."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "status.json"
        cmd = [str(HERE / "project_status.py"), a.episode, "--json", str(out)]
        for name in ("prompts", "takes", "selects", "edl"):
            if getattr(a, name):
                cmd += [f"--{name}", getattr(a, name)]
        r = call(cmd)
        if r.returncode != 0 or not out.exists():
            die("the overview could not be read (project_status.py):\n  " + (r.stderr.strip() or r.stdout.strip())[-600:])
        return json.loads(out.read_text(encoding="utf-8"))


def first_sentence(text: str, limit: int = 260) -> str:
    """The step a segment waits for, without the command behind it (the overview prints that in full)."""
    text = " ".join(str(text).split())
    cut = text.find(": python ")
    text = text[:cut] if cut > 0 else text
    if len(text) <= limit:
        return text
    stop = max(text.rfind(". ", 0, limit), text.rfind(" - ", 0, limit))
    return (text[:stop + 1] if stop > 80 else text[:limit - 3] + "...") + " (the overview has the rest)"


def preview_take_batch(args: list[str], batch: int, seed, a, extra: list[str]) -> tuple[dict | None, str]:
    """comfy_submit.py's own preview of one segment's batch -> (its plan, '') or (None, why it cannot run)."""
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "plan.json"
        cmd = [str(HERE / "comfy_submit.py")] + args + ["--server", a.server, "--batch", str(batch), "--dry-run", "--plan-json", str(out)]
        if seed is not None:
            cmd += ["--seed", str(seed)]
        r = call(cmd + extra)
        if r.returncode != 0 or not out.exists():
            lines = [x.strip() for x in (r.stderr.strip() or r.stdout.strip()).splitlines() if x.strip()]
            return None, " / ".join(lines[-3:])[:500] or f"comfy_submit.py ended with exit code {r.returncode}"
        return json.loads(out.read_text(encoding="utf-8")), ""


def build_plan(a, extra: list[str]) -> dict:
    ep_path = Path(a.episode)
    status = overview(a)
    named = [s.strip() for s in (a.segments or "").split(",") if s.strip()]
    known = [s["id"] for s in status["segments"]]
    for sid in named:
        if sid not in known:
            die(f"--segments names {sid}, which is not a segment of {ep_path} ({', '.join(known)})")
    jobs, left = [], []
    for seg in status["segments"]:
        sid, step = seg["id"], seg.get("gpu_step") or {}
        if named and sid not in named:
            continue
        accepted = str(seg.get("status") or "").startswith("accepted")
        want = None
        if a.refine and step.get("kind") == "refine" and (not step.get("optional") or sid in named):
            want = ("refine", 1, None)
        elif a.drafts and step.get("kind") == "draft":
            want = ("draft", a.drafts, a.seed)
        if not want:
            if a.refine and step.get("kind") == "refine":
                left.append({"segment": sid, "why": "its draft is in the edit list as it is - a decision; to refine it all the "
                                                    f"same, name it: --segments {sid}"})
            elif a.refine and accepted and not a.drafts:
                if seg.get("second_passes"):
                    left.append({"segment": sid, "why": "has a second pass already"})
                else:
                    left.append({"segment": sid, "why": "its second pass cannot run as it stands: "
                                                        + first_sentence(seg.get("next") or seg.get("optional") or "see the overview")})
            elif a.drafts and accepted:
                if named:
                    left.append({"segment": sid, "why": "is accepted - no drafts are made for it"})
            elif a.drafts:
                nxt = " ".join(str(seg.get("next") or "see the overview").split())
                item = {"segment": sid, "why": "first: " + first_sentence(nxt)}
                if "build_prompts.py" in nxt and ": python " in nxt:      # the step is one command: keep it, with its options
                    item["command"] = nxt[nxt.find(": python ") + 2:]
                    if "--allow-planned" in item["command"]:
                        item["why"] += (" with --allow-planned - it opens from the end of the segment before it, which has no "
                                        "accepted take yet, so it is built from the planned ending")
                left.append(item)
            elif a.refine:
                left.append({"segment": sid, "why": "is not accepted yet - a second pass works on the accepted take"})
            continue
        kind, batch, seed = want
        plan, why = preview_take_batch(step["args"], batch, seed, a, extra)
        if plan is None:
            left.append({"segment": sid, "why": f"comfy_submit.py would not run it: {why}"})
            continue
        jobs.append({"segment": sid, "kind": kind, "args": step["args"], "workflow": Path(plan["workflow"]).name,
                     "seconds_per_take": plan.get("seconds_per_take"), "estimate_basis": plan.get("estimate_basis", ""),
                     "server_answered": plan.get("server_answers", False), "drafts_there": seg.get("drafts") or [],
                     "takes": [dict(t, result="") for t in plan["takes"]]})
    jobs.sort(key=lambda j: j["kind"] != "refine")          # second passes first; the sort keeps the storyboard's order
    told = "|".join(f"{j['kind']}>{j['segment']}>{t['seed']}>{t['confirm']}" for j in jobs for t in j["takes"])
    options = {"drafts": a.drafts, "refine": bool(a.refine), "segments": named, "seed": a.seed, "extra": extra, "server": a.server}
    return {"id": hashlib.sha256((told + json.dumps(options, sort_keys=True)).encode()).hexdigest()[:12],
            "episode": ep_path.as_posix(), "episode_sha256": sha(ep_path), "previewed_at": time.time(), "options": options,
            "folders": {n: getattr(a, n) for n in ("prompts", "takes", "selects", "edl") if getattr(a, n)},
            "jobs": jobs, "left_out": left, "runs": []}


def waiting(take: dict) -> bool:
    """A take the queue still has to deal with: not there yet, and not held back - by a warning, by a job that was
    never collected, or because its folder holds another run (made with other settings), which a run with nobody
    watching does not push aside."""
    if take.get("result") == "made":
        return False
    return take["state"] in ("new", "resume") and not take.get("warning") and not take.get("replaces_another_run")


def ordered(plan: dict, order: str) -> list[tuple[dict, dict]]:
    refine = [(j, t) for j in plan["jobs"] if j["kind"] == "refine" for t in j["takes"]]
    drafts = [j for j in plan["jobs"] if j["kind"] == "draft"]
    if order == "round":
        deep = max((len(j["takes"]) for j in drafts), default=0)
        rest = [(j, j["takes"][i]) for i in range(deep) for j in drafts if i < len(j["takes"])]
    else:
        rest = [(j, t) for j in drafts for t in j["takes"]]
    return [(j, t) for j, t in refine + rest if waiting(t)]


def free_gb(plan: dict) -> float | None:
    spot = Path(plan["jobs"][0]["takes"][0]["folder"]) if plan["jobs"] and plan["jobs"][0]["takes"] else Path.cwd()
    while not spot.exists() and spot != spot.parent:
        spot = spot.parent
    try:
        return shutil.disk_usage(spot if spot.exists() else Path.cwd()).free / 2**30
    except OSError:
        return None


def show(plan: dict, a, until: float | None) -> None:
    todo = ordered(plan, a.order)
    total = sum(len(j["takes"]) for j in plan["jobs"])
    print(f"queue {plan['id']} for {plan['episode']}: {len(plan['jobs'])} segment(s), {total} take(s) -> {len(todo)} to run")
    known, unknown = 0.0, 0
    for j in plan["jobs"]:
        mine = [t for t in j["takes"] if waiting(t)]
        seeds = [t["seed"] for t in j["takes"]]
        span = f"seed {seeds[0]}" if len(seeds) == 1 else f"seeds {seeds[0]}-{seeds[-1]}" if seeds else "no seed"
        there = sum(t["state"] == "done" or t.get("result") == "made" for t in j["takes"])
        if j["seconds_per_take"]:
            known += j["seconds_per_take"] * len(mine)
            est = f"about {hm(j['seconds_per_take'] * len(mine))} ({j['seconds_per_take']:.0f} s per take)" if mine else "nothing to do"
        else:
            unknown += len(mine)
            est = "no estimate yet" if mine else "nothing to do"
        what = "second pass" if j["kind"] == "refine" else "draft"
        print(f"  {j['segment']:<6}{what:<12}{span:<18}{there} there, {len(mine)} to run   {est}   [{j['workflow']}]")
        others = [d for d in j["drafts_there"] if j["kind"] == "draft" and not any(Path(t["folder"]).name == d for t in j["takes"])]
        if others:
            print(f"        this segment already has {len(others)} other draft(s): {', '.join(others[:6])}"
                  + (" ..." if len(others) > 6 else "") + " - the seeds above are made beside them")
        for t in j["takes"]:
            if t.get("warning"):
                print(f"        seed {t['seed']} is NOT queued - WARNING from comfy_submit.py: {t['warning'][:300]}")
            elif t.get("replaces_another_run"):
                print(f"        seed {t['seed']} is NOT queued - {t['folder']} holds another run (another workflow, other settings "
                      f"or another prompt), and a queue does not push it aside. For new drafts beside it give another first "
                      f"seed (--seed {(max(x['seed'] for x in j['takes']) // 1000 + 1) * 1000 + 1}); to replace it, run that take "
                      f"by hand with comfy_submit.py")
            elif t["state"] == "pending":
                print(f"        seed {t['seed']} is NOT queued - its folder holds a job that was never collected: "
                      f"python {HERE / 'comfy_submit.py'} --collect {t['folder']}  - then preview again")
    if plan["left_out"]:
        asked = len(plan["jobs"]) + len(plan["left_out"])
        print(f"  not queued ({len(plan['left_out'])} of the {asked} segment(s) looked at - the headline above counts only what is queued):")
        for item in plan["left_out"]:
            print(f"  {item['segment']:<6}{item['why']}")
        for cmd in dict.fromkeys(i["command"] for i in plan["left_out"] if i.get("command")):
            print(f"        the command for that: {cmd}  - then preview again")
    if not todo:
        print("nothing to run.")
        return
    now = time.time()
    line = f"sampling time: about {hm(known)} for {len(todo) - unknown} take(s)" if known else "sampling time: no estimate"
    if unknown:
        line += (f"; {unknown} take(s) have no estimate - no take of that workflow has finished in this project yet. Make one "
                 f"draft by hand first (the overview prints the command): it gives the time, and shows that this setup "
                 f"produces a clip before a night depends on it")
    elif known:
        line += f" - done near {clock(now + known)} if started now (queueing and model loading come on top)"
    print(line)
    if until and known:
        room = until - now
        if known > room:
            per = known / max(1, len(todo) - unknown)
            fit = int(room // per)
            print(f"  --until {clock(until)} leaves {hm(room)}: about {max(0, fit)} of the {len(todo)} take(s) fit. "
                  + ("With --order round every segment gets its first seeds before any gets its last."
                     if a.order != "round" and any(j["kind"] == "draft" for j in plan["jobs"]) else
                     "The same command on another night makes the rest."))
    if any(not j["server_answered"] for j in plan["jobs"]):
        print(f"  ComfyUI does not answer at {a.server}: node classes and model file names could not be checked. Start it and "
              f"preview again before the night - otherwise the first take finds out")
    gb = free_gb(plan)
    if gb is not None:
        print(f"  free disk where the takes go: {gb:.0f} GB" + (f" - below --min-free-gb {a.min_free_gb:g}: the run would stop at "
                                                              f"once" if gb < a.min_free_gb else ""))


# ---- the run -------------------------------------------------------------------------------------------------
def save(plan: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(plan, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(path)


def take_record(folder: Path, since: float) -> dict | None:
    """The take's run.json when this call wrote it."""
    rj = folder / "run.json"
    try:
        if rj.stat().st_mtime < since - 2:
            return None
        return json.loads(rj.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def run_take(job: dict, take: dict, a, extra: list[str], log, free: bool) -> tuple[str, str]:
    """-> (result, note); result: made | failed | changed | stuck | server | interrupted"""
    import comfy_submit
    cmd = [sys.executable, str(HERE / "comfy_submit.py")] + job["args"] + [
        "--server", a.server, "--seed", str(take["seed"]), "--batch", "1", "--confirm", take["confirm"]]
    if "--timeout" not in extra and job.get("seconds_per_take"):
        cmd += ["--timeout", f"{max(SLOW_MIN, SLOW * job['seconds_per_take']):.0f}"]
    if free:
        cmd += ["--free-every", "1"]
    started, tail = time.time(), []
    proc = subprocess.Popen(cmd + extra, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                            errors="replace", env=child_env())
    stopped = False
    while True:
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                if not line.startswith(" ") or line.lstrip().startswith(SHOWN):
                    print("    " + line.strip(), flush=True)
                log.write(line + "\n")
                log.flush()
                tail = (tail + [line.strip()])[-6:]
            proc.wait()
            break
        except KeyboardInterrupt:          # the child got it too and says what it left on the server
            stopped = True
    folder = Path(take["folder"])
    if stopped or proc.returncode == 130:
        return "interrupted", ""
    rec = take_record(folder, started)
    if rec and rec.get("status") == "success" and rec.get("files") and all(Path(f).exists() for f in rec["files"]):
        take["seconds"] = rec.get("seconds")
        return "made", f"{rec.get('seconds')} s"
    said = " / ".join(x for x in tail[-2:] if x)
    if proc.returncode == 0 and not rec:   # nothing was run: comfy_submit.py found the take finished with identical inputs
        take["seconds"] = None
        return "made", "was there already"
    if rec:
        return "failed", str(rec.get("error") or rec.get("status") or said)[:400]
    if any("the batch is now" in x for x in tail):
        return "changed", "its prompt, references, settings or folder are no longer what the preview showed"
    if comfy_submit.get_json(a.server, "/system_stats") is None:
        return "server", said[:300]
    try:
        pid = json.loads((folder / "handle.json").read_text(encoding="utf-8")).get("prompt_id")
    except (OSError, json.JSONDecodeError):
        pid = None
    if pid and take_record(folder, 0) is None:        # queued, never fetched: where is it now?
        state, _entry = comfy_submit.lookup_stable(a.server, pid)
        if state == "queued":
            return "stuck", f"job {pid} is still on the server after {hm(time.time() - started)}"
        if state == "unreachable":
            return "server", said[:300]
    return "failed", said[:400] or f"comfy_submit.py ended with exit code {proc.returncode}"


def run_plan(plan: dict, path: Path, a, extra: list[str], until: float | None) -> int:
    import comfy_submit
    todo = ordered(plan, a.order)
    if not todo:
        print("nothing to run: every take of this queue is made (or held back - see the preview).")
        return 0
    if comfy_submit.get_json(a.server, "/system_stats") is None:
        die(f"ComfyUI does not answer at {a.server} - start it, then give the same command again. Nothing was queued")
    run = {"started": time.time(), "ended": None, "stopped": "", "made": 0, "failed": 0, "changed": 0}
    plan["runs"].append(run)
    log_path = path.with_suffix(".log")
    in_a_row, done, why = 0, 0, ""
    with Awake() as awake, open(log_path, "a", encoding="utf-8") as log:
        log.write(f"\n==== {datetime.datetime.now().isoformat(timespec='seconds')} queue {plan['id']} ====\n")
        print(f"queue {plan['id']}: {len(todo)} take(s)" + (f", no new take after {clock(until)}" if until else "")
              + (" - the system is kept awake" if awake.on else "") + f". Log: {log_path}")
        for n, (job, take) in enumerate(todo, 1):
            now = time.time()
            if until and now >= until:
                why = f"--until {clock(until)} has passed"
                break
            gb = free_gb(plan)
            if gb is not None and gb < a.min_free_gb:
                why = f"only {gb:.1f} GB are free where the takes go (--min-free-gb {a.min_free_gb:g})"
                break
            answers = False
            for _try in range(3):           # a server that is loading a model can be slow to answer once
                if comfy_submit.get_json(a.server, "/system_stats") is not None:
                    answers = True
                    break
                time.sleep(a.retry_wait)
            if not answers:
                why = f"ComfyUI does not answer at {a.server} any more"
                break
            per = job.get("seconds_per_take")
            head = (f"[{n}/{len(todo)}] {job['segment']} {'second pass' if job['kind'] == 'refine' else 'draft'} seed {take['seed']}"
                    f"  ({clock(now)}" + (f", about {hm(per)}" if per else "") + ")")
            print(head, flush=True)
            log.write(head + "\n")
            done += 1
            result, note = run_take(job, take, a, extra, log, bool(a.free_every and done % a.free_every == 0))
            take.update(result=result if result in ("made", "failed", "changed") else take.get("result", ""), note=note, at=time.time())
            line = {"made": f"    -> made ({note})", "failed": f"    -> FAILED: {note}",
                    "changed": f"    -> NOT RUN: {note}"}.get(result, f"    -> stopped ({result}): {note}")
            print(line, flush=True)
            log.write(line + "\n")
            if result in ("made", "failed", "changed"):
                run[result] += 1
            in_a_row = in_a_row + 1 if result == "failed" else 0
            save(plan, path)
            if result == "interrupted":
                why = "stopped by hand (Ctrl+C) - a job already on the server keeps running there"
                break
            if result == "server":
                why = f"ComfyUI does not answer at {a.server} any more ({note})" if note else f"ComfyUI does not answer at {a.server} any more"
                break
            if result == "stuck":
                why = (f"{note}: ComfyUI may be stuck or many times slower than usual, so nothing more was queued behind it "
                       f"(references/local-stack-and-acceleration.md tells the three cases apart)")
                break
            if in_a_row >= a.max_failures:
                why = f"{in_a_row} take(s) in a row failed (--max-failures {a.max_failures}) - the next would most likely fail the same way"
                break
    run.update(ended=time.time(), stopped=why)
    save(plan, path)
    print()
    report(plan, a.order)
    return 0 if not why and not run["failed"] and not run["changed"] else 1


def report(plan: dict, order: str = "segment") -> None:
    runs = plan.get("runs") or []
    if not runs:
        print(f"queue {plan['id']} for {plan['episode']}: previewed {clock(plan['previewed_at'])}, never run")
    for r in runs[-1:]:
        took = (r["ended"] or time.time()) - r["started"]
        print(f"queue {plan['id']} for {plan['episode']}: {clock(r['started'])} - {clock(r['ended'] or time.time())} ({hm(took)}); "
              f"{r['made']} made, {r['failed']} failed" + (f", {r['changed']} not run (changed since the preview)" if r["changed"] else ""))
        if r["stopped"]:
            print(f"  stopped: {r['stopped']}")
    for j in plan["jobs"]:
        made = [t for t in j["takes"] if t.get("result") == "made" or t["state"] == "done"]
        bad = [t for t in j["takes"] if t.get("result") == "failed"]
        moved = [t for t in j["takes"] if t.get("result") == "changed"]
        open_ = [t for t in j["takes"] if waiting(t) and t.get("result") not in ("failed", "changed")]
        held = [t for t in j["takes"] if not waiting(t) and t not in made]
        what = "second pass" if j["kind"] == "refine" else "draft"
        times = [t["seconds"] for t in made if t.get("seconds")]
        print(f"  {j['segment']:<6}{what:<12}{len(made)} there" + (f" ({'/'.join(f'{s:.0f}' for s in times)} s)" if times else "")
              + (f", {len(bad)} failed" if bad else "") + (f", {len(moved)} not run (changed since the preview)" if moved else "")
              + (f", {len(open_)} not started" if open_ else "") + (f", {len(held)} held back (see the preview)" if held else ""))
        for t in bad + moved:
            print(f"        seed {t['seed']}: {t.get('note', '')[:300]}")
    left = ordered(plan, order)
    episode = plan["episode"]
    again = (f"python {HERE / 'queue_episode.py'} {episode}"
             + (f" --drafts {plan['options']['drafts']}" if plan["options"].get("drafts") else "")
             + (" --refine" if plan["options"].get("refine") else "")
             + (f" --segments {','.join(plan['options']['segments'])}" if plan["options"].get("segments") else "")
             + (f" --seed {plan['options']['seed']}" if plan["options"].get("seed") is not None else "")
             + (f" --server {plan['options']['server']}" if plan["options"].get("server") not in (None, "http://127.0.0.1:8188") else "")
             + "".join(f" --{n} {v}" for n, v in (plan.get("folders") or {}).items()))
    extra = plan["options"].get("extra") or []
    if left:
        print(f"  {len(left)} take(s) are still to make. The same queue again (what is made is skipped): {again} --confirm {plan['id']}"
              + (" -- " + " ".join(extra) if extra else "")
              + "  - valid while the storyboard is unchanged; after accepting takes or editing it, preview again (--dry-run)")
    folders = "".join(f" --{n} {v}" for n, v in (plan.get("folders") or {}).items())
    print(f"  what to look at now, segment by segment: python {HERE / 'project_status.py'} {episode}{folders}")


def main():
    _utf8_console()
    argv = sys.argv[1:]
    extra: list[str] = []
    if "--" in argv:
        cut = argv.index("--")
        argv, extra = argv[:cut], argv[cut + 1:]
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("What it queues"):])
    ap.add_argument("episode", nargs="?", help="the storyboard (episodes/ep01.json)")
    ap.add_argument("--drafts", type=int, metavar="N", help="N seeds for every segment that is not accepted and whose prompt is built")
    ap.add_argument("--refine", action="store_true", help="the second pass of every accepted take that has none")
    ap.add_argument("--segments", metavar="s03,s05", help="only these segments")
    ap.add_argument("--seed", type=int, help="first seed of each segment's drafts; default: the workflow's own, as comfy_submit.py does")
    ap.add_argument("--order", choices=("segment", "round"), default="segment",
                    help="drafts: segment after segment (default), or one seed of every segment before the next seed of any")
    ap.add_argument("--until", metavar="HH:MM", help="start no new take after this time of day (the one running finishes)")
    ap.add_argument("--max-failures", type=int, default=2, help="stop after this many failed takes in a row (default 2)")
    ap.add_argument("--min-free-gb", type=float, default=2.0, help="stop when less than this is free where the takes go (default 2)")
    ap.add_argument("--free-every", type=int, default=0, metavar="N",
                    help="ask ComfyUI to unload its models after every N takes (the next take loads them again); 0 = never")
    ap.add_argument("--server", default="http://127.0.0.1:8188")
    ap.add_argument("--prompts", help="as for project_status.py; default: prompts/<episode>")
    ap.add_argument("--takes", help="as for project_status.py; default: takes/<name of the prompts folder>")
    ap.add_argument("--selects", help="as for project_status.py")
    ap.add_argument("--edl", help="as for project_status.py")
    ap.add_argument("--dry-run", action="store_true", help="show what would run and save it as the preview; queue nothing")
    ap.add_argument("--confirm", metavar="ID", help="run the preview with this id")
    ap.add_argument("--report", metavar="FILE", help="print what a saved queue did (logs/queue/<episode>_<id>.json); nothing else is read or run")
    ap.add_argument("--retry-wait", type=float, default=20.0, help=argparse.SUPPRESS)
    a = ap.parse_args(argv)

    if a.report:
        report(json.loads(Path(a.report).read_text(encoding="utf-8")))
        return
    if not a.episode:
        die("give the storyboard: python queue_episode.py episodes/ep01.json --drafts 4 --dry-run")
    if not a.drafts and not a.refine:
        die("say what to queue: --drafts N (N seeds per segment that is not accepted) and / or --refine (the second pass of "
            "every accepted take)")
    if a.drafts is not None and a.drafts < 1:
        die("--drafts takes the number of seeds per segment, 1 or more")
    for x in extra:
        if x.split("=", 1)[0] in OWN:
            die(f"{x.split('=', 1)[0]} after `--` is set by the queue itself for every take - leave it out"
                + (" (the queue's own --free-every N does it)" if x.startswith("--free-every") else "")
                + (" (the queue's own --seed gives the first seed)" if x.startswith("--seed") else ""))
    if a.dry_run == bool(a.confirm):
        die("give --dry-run to see what would run, or --confirm <id> with the id a preview printed" if not a.dry_run
            else "--dry-run and --confirm do not go together: the preview shows the id, --confirm runs it")
    now = time.time()
    until = until_stamp(a.until, now) if a.until else None
    name = Path(a.episode).stem

    if a.dry_run:
        plan = build_plan(a, extra)
        show(plan, a, until)
        if not ordered(plan, a.order):
            return
        path = QUEUES / f"{name}_{plan['id']}.json"
        save(plan, path)
        print(f"nothing queued (--dry-run); this preview is saved as {path}. To run exactly this: the same command with "
              f"--confirm {plan['id']} in place of --dry-run" + ("" if a.until else " (and --until HH:MM to stop at a time)"))
        return

    path = QUEUES / f"{name}_{a.confirm}.json"
    if not path.exists():
        die(f"no preview with the id {a.confirm} for this storyboard ({path} is not there): run the command with --dry-run "
            f"first - the preview saves what --confirm runs")
    plan = json.loads(path.read_text(encoding="utf-8"))
    asked = {"drafts": a.drafts, "refine": bool(a.refine), "segments": [s.strip() for s in (a.segments or "").split(",") if s.strip()],
             "seed": a.seed, "extra": extra, "server": a.server}
    if asked != plan.get("options"):
        differs = ", ".join(k for k in asked if asked[k] != plan["options"].get(k))
        die(f"the id {a.confirm} belongs to a preview made with other options ({differs} differ): give the command as it was "
            f"previewed, or preview this one (--dry-run) and confirm its own id")
    if sha(Path(a.episode)) != plan.get("episode_sha256"):
        die(f"{a.episode} has changed since this queue was previewed (a take accepted, a line edited ...): what is still worth "
            f"making may have changed with it. Preview again (--dry-run) - takes that are made stay and are skipped")
    sys.exit(run_plan(plan, path, a, extra, until))


if __name__ == "__main__":
    sys.path.insert(0, str(HERE / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
