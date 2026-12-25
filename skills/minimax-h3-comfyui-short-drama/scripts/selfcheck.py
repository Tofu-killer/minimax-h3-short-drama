#!/usr/bin/env python3
"""Check this machine can run the skill's QC and post-production scripts - no GPU, no models, some minutes.

(About seven minutes on a four-core machine; a line is printed as each step ends, so a long run is not a stuck one.)

    python selfcheck.py                # everything that needs only ffmpeg
    python selfcheck.py --keep work    # keep the generated files to look at

It makes three short synthetic clips with ffmpeg (two shots in one of them, a declared freeze tail in
another), writes a matching storyboard, and runs the real scripts on them: validate_episode ->
build_prompts -> qc_probe (cut check) -> contact_sheet -> make_edl -> retime_subtitles and qc_dialogue (fed
ready-made word timings, so no speech model is needed) -> voice_check -> mix_episode (with music and a burned
subtitle) -> export_otio / export_capcut_draft when their packages are installed. Each step prints PASS,
FAIL or SKIP with the reason. Optional packages are reported, not required.

Run it once after installing the skill, and again after changing ffmpeg or Python. It does not test
ComfyUI, speech recognition itself or face recognition - only that the tool chain works here. The scripts'
side of talking to ComfyUI (ask what it has, upload, queue, wait, fetch, collect) is run against a small
stand-in server inside this script; the real connection test is step 2 of assets/first-run-checklist.md.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()
HERE = Path(__file__).resolve().parent
RESULTS: list[tuple[str, str, str]] = []


def record(name: str, status: str, note: str = "") -> None:
    RESULTS.append((name, status, note))
    print(f"{status:4s} {name}" + (f" - {note}" if note else ""), flush=True)


class in_dir:
    """Paths in an edit list are relative to the project root the scripts run from: checks made inside this process
    have to stand there too, or every file reads as missing."""
    def __init__(self, path: Path):
        self.path, self.back = path, None

    def __enter__(self):
        self.back = os.getcwd()
        os.chdir(self.path)

    def __exit__(self, *exc):
        os.chdir(self.back)


def run(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace")


def script(name: str, args: list[str], cwd: Path, ok_codes=(0,)) -> tuple[bool, str]:
    r = run([sys.executable, str(HERE / name), *args], cwd)
    tail = (r.stdout.strip().splitlines() or [""])[-1] if r.returncode in ok_codes else \
        " | ".join((r.stderr.strip() or r.stdout.strip()).splitlines()[-3:])
    return r.returncode in ok_codes, tail[:300]


def stand_in_comfyui(video: bytes):
    """A stand-in for ComfyUI's HTTP interface: just enough of it to take a job and hand a file back, and - like the
    releases to come - it answers under /api only. -> (server, state); state["seen"] lists every request made.
    Every job's file has a name and content of its own, as on a real server (the counter in the name goes up, and the
    same picture gets a few bytes that differ): two takes are never the same file."""
    import http.server
    import re
    import struct
    import threading
    import time
    import urllib.parse
    import uuid

    # "fail": the jobs (counted from 1 as they are queued) that end in an error; "hang": no job finishes any more
    state: dict = {"seen": [], "uploads": set(), "jobs": {}, "freed": 0, "fail": set(), "hang": False}
    # SaveVideo as ComfyUI 0.37.2 reports it: a choice brings further inputs with it (format -> codec -> encoding -> crf)
    nothing = {"key": "auto", "inputs": {"required": {}}}

    def encoding(default: float, top: float) -> list:
        return ["COMFY_DYNAMICCOMBO_V3", {"options": [nothing, {"key": "re-encode", "inputs": {"required": {
            "crf": ["FLOAT", {"default": default, "min": 0.0, "max": top, "step": 1.0}]}}}]}]

    def codec(names: str) -> list:
        own = {"h264": {"key": "h264", "inputs": {"required": {}, "optional": {"encoding": encoding(23.0, 51.0)}}},
               "av1": {"key": "av1", "inputs": {"required": {}, "optional": {"encoding": encoding(30.0, 63.0)}}}}
        return ["COMFY_DYNAMICCOMBO_V3", {"options": [nothing] + [own[n] for n in names.split()]}]

    container = ["COMFY_DYNAMICCOMBO_V3", {"options": [{"key": k, "inputs": {"required": {"codec": codec(c)}}} for k, c in (
        ("auto", "h264 av1"), ("mp4", "h264 av1"), ("mkv", "h264 av1"), ("webm", "av1"))]}]
    spec = {"LoadImage": ({"image": [["example.png"], {"image_upload": True}]}, {}, False),
            "RepeatImageBatch": ({"image": ["IMAGE"], "amount": ["INT", {"default": 1}]}, {}, False),
            "CreateVideo": ({"images": ["IMAGE"], "fps": ["FLOAT", {"default": 30.0}]}, {}, False),
            "SaveVideo": ({"video": ["VIDEO", {}], "filename_prefix": ["STRING", {"default": "video/ComfyUI", "multiline": False}],
                           "format": container}, {"codec": codec("h264 av1")}, True),
            "PrimitiveInt": ({"value": ["INT", {"default": 0}]}, {}, False),
            "RandomNoise": ({"noise_seed": ["INT", {"default": 0}]}, {}, False)}
    info = {k: {"input": {"required": req, "optional": opt}, "output_node": out, "name": k, "display_name": k}
            for k, (req, opt, out) in spec.items()}
    state["object_info"] = info
    stats = {"system": {"os": "nt", "comfyui_version": "0.37.2", "python_version": "3.12.10", "pytorch_version": "2.10.0+cu130",
                        "ram_total": 64 * 2**30, "ram_free": 48 * 2**30, "argv": ["ComfyUI\\main.py", "--windows-standalone-build"]},
             "devices": [{"name": "cuda:0 NVIDIA GeForce RTX 4090 : cudaMallocAsync", "type": "cuda", "index": 0,
                          "vram_total": 24 * 2**30, "vram_free": 23 * 2**30}]}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):              # keep the check's output to its own lines
            pass

        def answer(self, code: int, body, ctype: str = "application/json") -> None:
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def route(self, method: str) -> None:
            url = urllib.parse.urlparse(self.path)
            state["seen"].append(f"{method} {url.path}")
            body = self.rfile.read(int(self.headers.get("Content-Length") or 0)) if method == "POST" else b""
            if not url.path.startswith("/api/"):
                return self.answer(404, {"error": "only /api routes are served"})
            path, query = url.path[4:], urllib.parse.parse_qs(url.query)
            if method == "GET" and path == "/system_stats":
                return self.answer(200, stats)
            if method == "GET" and path == "/object_info":
                return self.answer(200, info)
            if method == "POST" and path == "/upload/image":
                name = re.search(rb'filename="([^"]+)"', body)
                if not name:
                    return self.answer(400, {"error": "no file"})
                state["uploads"].add(name[1].decode())
                return self.answer(200, {"name": name[1].decode(), "subfolder": "", "type": "input"})
            if method == "POST" and path == "/prompt":
                job = json.loads(body or b"{}")
                if not isinstance(job.get("prompt"), dict) or not job.get("client_id"):
                    return self.answer(400, {"error": {"message": "no prompt"}, "node_errors": {}})
                pid = uuid.uuid4().hex
                state["jobs"][pid] = {"asked": 0, "start": int(time.time() * 1000), "prompt": job["prompt"]}
                return self.answer(200, {"prompt_id": pid, "number": len(state["jobs"]), "node_errors": {}})
            if method == "GET" and path.startswith("/history/"):
                pid = path.rsplit("/", 1)[1]
                job = state["jobs"].get(pid)
                if not job:
                    return self.answer(200, {})
                job["asked"] += 1
                if state["hang"] or job["asked"] < 3:               # still running the first two times it is asked about
                    return self.answer(200, {})
                if list(state["jobs"]).index(pid) + 1 in state["fail"]:
                    job["asked"] = 99
                    return self.answer(200, {pid: {"outputs": {}, "status": {"status_str": "error", "completed": False, "messages": [
                        ["execution_start", {"prompt_id": pid, "timestamp": job["start"]}],
                        ["execution_error", {"prompt_id": pid, "node_id": "0", "node_type": "SamplerCustomAdvanced",
                                             "exception_type": "torch.OutOfMemoryError", "exception_message": "Allocation on device"}]]}}})
                save = next((k for k, v in job["prompt"].items() if v.get("class_type") == "SaveVideo"), "5")
                made = f"selftest_{list(state['jobs']).index(pid) + 1:05d}_.mp4"
                return self.answer(200, {pid: {
                    "outputs": {save: {"images": [{"filename": made, "subfolder": "video", "type": "output"}], "animated": [True]}},
                    "status": {"status_str": "success", "completed": True, "messages": [
                        ["execution_start", {"prompt_id": pid, "timestamp": job["start"]}],
                        ["execution_success", {"prompt_id": pid, "timestamp": job["start"] + 2500}]]}}})
            if method == "GET" and path == "/queue":
                running = [[n, pid, {}, {}, []] for n, (pid, job) in enumerate(state["jobs"].items())
                           if job["asked"] < 3 or (state["hang"] and job["asked"] < 99)]
                return self.answer(200, {"queue_running": running, "queue_pending": []})
            if method == "GET" and path == "/view":
                name, kind = (query.get("filename") or [""])[0], (query.get("type") or [""])[0]
                made = re.fullmatch(r"selftest_(\d{5})_\.mp4", name)
                if kind == "output" and made:        # the picture, and a `free` box that players skip: this job's own bytes
                    return self.answer(200, video + struct.pack(">I4s", 16, b"free") + made[1].encode().ljust(8, b"."), "video/mp4")
                if kind == "input" and name in state["uploads"]:
                    return self.answer(200, b"picture", "image/png")
                return self.answer(404, {})
            if method == "POST" and path == "/free":
                state["freed"] += 1
                return self.answer(200, {})
            return self.answer(404, {"error": "unknown route"})

        def do_GET(self):  # noqa: N802
            self.route("GET")

        def do_POST(self):  # noqa: N802
            self.route("POST")

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, state


# ---- a finished episode in a project folder of its own, and what gets asked for once it is finished ------------------
def small_project(root: Path, src: Path, url: str) -> list[str]:
    """Two segments of one scene taken through every step in the order a user runs them: storyboard, prompts, drafts
    (through the stand-in server), acceptance, edit list, subtitles, film. Each case below starts from a copy of it.
    -> what went wrong on the way ([] = the episode is there)."""
    py, notes = sys.executable, []
    flow = HERE.parent / "assets" / "workflows" / "h3_ref2va_sage.api.json"
    for d in ("episodes", "units"):
        (root / d).mkdir(parents=True, exist_ok=True)
    shutil.copytree(src / "bible", root / "bible")

    def shot(framing: str, action: str, text: str | None = None) -> dict:
        d = {"index": 1, "start": 0, "framing": framing, "camera": "The camera holds a static shot", "action": action,
             "on_screen_characters": ["hero"]}
        if text:
            d["dialogue"] = [{"speaker": "hero", "language": "Chinese", "text": text}]
        return d
    ep = {"title": "small", "ratio": "16:9", "style": "Live-action, cinematic",
          "characters": [{"id": "hero", "name": "Hero", "identity_phrase": "a tall man in a grey coat",
                          "short_phrase": "the man in the grey coat", "reference_images": ["bible/face.png"]}],
          "scenes": [{"id": "room", "name": "the test room", "description": "A plain room with one window",
                      "reference_images": ["bible/room.png"]}],
          "segments": [
              {"id": "s01", "duration": 4, "scene_id": "room", "character_ids": ["hero"],
               "soundscape": "A steady electrical hum fills the room.",
               "continuity": "Opening segment: establish the room and the grey coat.",
               "end_state": "Hero stands at the window with his back to the door, hands at his sides.",
               "shots": [shot("a wide shot of the room", "Hero walks from the door to the window and stops there, looking out.")]},
              {"id": "s02", "duration": 4, "scene_id": "room", "character_ids": ["hero"],
               "soundscape": "The hum continues under one calm voice.", "continuity": "@observed",
               "end_state": "Hero stands at the window facing the door, hands in his coat pockets.",
               "shots": [shot("a close-up on Hero's face", "Hero turns from the window toward the door and speaks one calm sentence.",
                              "开始吧")]}]}
    (root / "episodes/ep01.json").write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")

    def step(name: str, *args: str):
        r = run([py, str(HERE / name), *args], root)
        if r.returncode != 0:
            notes.append(f"{name} {' '.join(args)[:70]}: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
        return r
    step("validate_episode.py", "episodes/ep01.json")
    step("build_prompts.py", "episodes/ep01.json", "--out", "prompts/ep01", "--allow-planned")
    for seg, seed in (("s01", 1001), ("s01", 1002), ("s02", 1001)):
        step("comfy_submit.py", *draft_args(flow, seg, seed, url))
    step("observe_take.py", str(take_clip(root, "s01", "s01_1002")), "--episode", "episodes/ep01.json", "--segment", "s01", "--as-planned",
         "--out", "qc/observe")
    step("build_prompts.py", "episodes/ep01.json", "--out", "prompts/ep01")
    step("observe_take.py", str(take_clip(root, "s02", "s02_1001")), "--episode", "episodes/ep01.json", "--segment", "s02", "--as-planned",
         "--out", "qc/observe")
    step("make_edl.py", "episodes/ep01.json", "--out", "edit/ep01.edl.json", "--pick", f"s01={take_clip(root, 's01', 's01_1002')}",
         "--pick", f"s02={take_clip(root, 's02', 's02_1001')}")
    units = [{"text": c, "start": 1.5 + 0.3 * i, "end": 1.8 + 0.3 * i} for i, c in enumerate("开始吧")]
    (root / "units/s02.units.json").write_text(json.dumps(units, ensure_ascii=False), encoding="utf-8")
    step("retime_subtitles.py", "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units")
    step("mix_episode.py", "edit/ep01.edl.json", "--out", "final/ep01.mp4", "--ass", "subs/ep01.ass", "--preset", "ultrafast")
    return notes


def draft_args(flow: Path, seg: str, seed: int, url: str, tag: str | None = None) -> list[str]:
    """The arguments of one draft of the small project (comfy_submit.py)."""
    return [str(flow), "--media", f"prompts/ep01/{seg}.media.json", "--out", f"takes/ep01/{seg}", "--tag", tag or seg, "--seed", str(seed),
            "--batch", "1", "--server", url, "--poll", "0.2", "--no-preflight", "--log", "logs/takes.csv"]


def take_clip(root: Path, seg: str, take: str) -> Path:
    """The clip of a take of the small project, relative to the project root."""
    folder = root / "takes/ep01" / seg / take
    clip = next((f for f in sorted(folder.glob("*.mp4")) if "_trimmed" not in f.stem), folder / "missing.mp4")
    return clip.relative_to(root)


def batch_id(r) -> str:
    return next((ln.split()[1].rstrip(":") for ln in r.stdout.splitlines() if ln.startswith("batch ")), "")


def case_full_disk(root: Path, url: str, state: dict) -> list[str]:
    """The disk is full: what the report sorts where, and what a deleted file does to the take it belonged to."""
    py, notes = sys.executable, []
    flow = HERE.parent / "assets" / "workflows" / "h3_ref2va_sage.api.json"
    board = root / "episodes/ep01.json"
    ep = json.loads(board.read_text(encoding="utf-8"))
    ep["segments"][1]["status"] = "planned"                         # s02: a draft is there, nothing is chosen yet
    ep["segments"][1].pop("accepted_take", None)
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    (root / "edit/ep01.edl.json").unlink()
    takes = root / "takes/ep01"
    for folder in (takes / "s01/s01_1001", takes / "s01/s01_1002", takes / "s02/s02_1001"):     # as --keep-latent leaves them
        rec = json.loads((folder / "run.json").read_text(encoding="utf-8"))
        for kind in ("video", "audio"):
            (folder / f"h3_{kind}_00001_.latent").write_bytes(b"latent " * 4096)
            rec["files"].append(str((folder / f"h3_{kind}_00001_.latent").relative_to(root)))
        (folder / "run.json").write_text(json.dumps(rec, ensure_ascii=False, indent=1), encoding="utf-8")
    aside = takes / "s01/s01_1001/_prev_0a1b2c3d"
    aside.mkdir()
    (aside / "old.mp4").write_bytes(b"an earlier run" * 100)
    chosen = root / take_clip(root, "s01", "s01_1002")
    shutil.copyfile(chosen, chosen.with_name(chosen.stem + "_trimmed.mp4"))
    (takes / "s02/s02_1003").mkdir()
    (takes / "s02/s02_1003/run.json").write_text(json.dumps({"status": "error", "error": "out of memory"}), encoding="utf-8")
    second = takes / "s01/s01_refine_1002"                          # a second pass of the accepted take, not yet in an edit
    second.mkdir()
    shutil.copyfile(chosen, second / "refined.mp4")
    acc = ep["segments"][0]["accepted_take"]
    (second / "run.json").write_text(json.dumps({"status": "success", "seed": acc.get("seed"), "segment": "s01", "second_pass": True,
                                                 "inputs_sha": acc.get("inputs_sha"), "files": ["takes/ep01/s01/s01_refine_1002/refined.mp4"]}),
                                     encoding="utf-8")

    def report() -> dict:
        r = run([py, str(HERE / "disk_report.py"), "--json", "logs/disk.json"], root)
        try:
            d = json.loads((root / "logs/disk.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            d = {}
        return {"rc": r.returncode, "out": r.stdout, "keep": {k.split(" (")[0].split(",")[0]: v[0] for k, v in (d.get("keep") or {}).items()},
                **{t: sorted((Path(x[0]).as_posix().split("takes/ep01/")[-1], x[2]) for x in (d.get("tiers") or {}).get(t, [])) for t in "ABC"}}
    rep = report()
    want_a = ["s01/s01_1001/_prev_0a1b2c3d", f"s01/s01_1002/{chosen.stem}_trimmed.mp4", "s02/s02_1003"]
    if rep["rc"] != 0 or [x[0] for x in rep["A"]] != want_a \
            or rep["B"] != [("s01/s01_1001", "a draft that was not chosen (s01 is accepted)")] \
            or [x[0] for x in rep["C"]] != ["s01/s01_1002/h3_audio_00001_.latent", "s01/s01_1002/h3_video_00001_.latent"] \
            or any("think twice" not in x[1] for x in rep["C"]) \
            or rep["keep"].get("accepted takes") != 1 or rep["keep"].get("drafts of segments that are not accepted yet") != 1 \
            or rep["keep"].get("second passes of an accepted take that no edit list uses yet") != 1 \
            or "of that in .latent files" not in rep["out"]:
        notes.append(f"disk_report.py: exit {rep['rc']}, A {rep['A']}, B {rep['B']}, C {rep['C']}, keep {rep['keep']}")
    listed = run([py, str(HERE / "disk_report.py"), "--paths", "A"], root).stdout.split()
    if sorted(x.split("takes/ep01/")[-1] for x in listed) != want_a:
        notes.append(f"--paths A: {listed}")
    # only the small record files of the accepted take deleted (they look like clutter): the clip plays, and the overview
    # says what went with them - nothing else would notice until a second pass is wanted
    record = takes / "s01/s01_1002/run.json"
    record.rename(record.with_suffix(".away"))
    bare = run([py, str(HERE / "project_status.py"), "episodes/ep01.json"], root).stdout.split("\ns02 ")[0]
    record.with_suffix(".away").rename(record)
    whole = run([py, str(HERE / "project_status.py"), "episodes/ep01.json"], root).stdout.split("\ns02 ")[0]
    gone = "its take record - run.json, media.json, prompt.txt - is gone from the folder"
    if gone not in bare or "a second pass of it cannot be made any more" not in bare or gone in whole:
        notes.append(f"the accepted take without its record files: {bare.strip()[:300]} | with them: {whole.strip()[:200]}")
    r = run([py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out", "edit/ep01.edl.json", "--pick",
             "s01=takes/ep01/s01/s01_refine_1002/refined.mp4", "--pick", f"s02={take_clip(root, 's02', 's02_1001')}"], root)
    rep = report()
    if r.returncode != 0 or any("the second pass is in an edit list" not in x[1] for x in rep["C"]) or len(rep["C"]) != 2 \
            or rep["keep"].get("clips an edit list uses") != 2 or rep["B"] != [("s01/s01_1001", "a draft that was not chosen (s01 is accepted)")]:
        notes.append(f"with the second pass in the edit: exit {r.returncode}, B {rep['B']}, C {rep['C']}, keep {rep['keep']}")

    # what a deleted file does to its take: the latent gone leaves the take made; the clip gone is a take to make again -
    # under another batch id, so that an approval given before the deletion does not start it
    cmd = [py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s01", 1002, url)]
    before = run(cmd + ["--dry-run"], root)
    forced = run(cmd + ["--dry-run", "--force"], root)
    other = run(cmd + ["--dry-run", "--set", "124.steps=9"], root)
    for f in (takes / "s01/s01_1002").glob("*.latent"):
        f.unlink()
    lighter = run(cmd + ["--dry-run"], root)
    jobs = len(state["jobs"])
    chosen.unlink()
    gone = run(cmd + ["--dry-run"], root)
    late = run(cmd + ["--confirm", batch_id(before)], root)
    if "already finished with identical inputs" not in before.stdout or "kept latent is no longer" in before.stdout \
            or "already finished with identical inputs" not in lighter.stdout or "its kept latent is no longer in the folder" not in lighter.stdout \
            or not batch_id(before) or batch_id(lighter) != batch_id(before):
        notes.append(f"a deleted latent: ids {batch_id(before)} {batch_id(lighter)}: {lighter.stdout.strip()[-300:]}")
    if "will be queued" not in gone.stdout or "its files are no longer in the folder" not in gone.stdout \
            or "This was the ACCEPTED take of s01 in episodes/ep01.json" not in gone.stdout or "accept it again" not in gone.stdout \
            or batch_id(gone) in ("", batch_id(before)) or late.returncode != 2 or len(state["jobs"]) != jobs:
        notes.append(f"a deleted clip: ids {batch_id(before)} {batch_id(gone)}, --confirm of the old id: exit {late.returncode}, "
                     f"{len(state['jobs']) - jobs} job(s): {gone.stdout.strip()[-300:]} | {(late.stderr.strip() or late.stdout.strip())[-160:]}")
    for r, what in ((forced, "this take finished before: made again"), (other, "(another workflow or other inputs than this run)")):
        if "WARNING: this folder holds the ACCEPTED take of s01 in episodes/ep01.json" not in r.stdout or what not in r.stdout \
                or "--tag s01_b" not in r.stdout or batch_id(r) in ("", batch_id(before)):
            notes.append(f"a run into the accepted take's folder ({what[:24]}): {r.stdout.strip()[-300:]}")
    # the accepted draft is gone and the film is cut from what stands for it - a copy of that very take, or its second
    # pass: the segment asks for nothing more (no command that would loop), and the overview says which of the two it is
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]

    def s01_of(r) -> str:
        return r.stdout.split("\ns02 ")[0]
    as_copy = s01_of(run(status, root))                              # refined.mp4 was written as a copy of the take
    run(["ffmpeg", "-v", "error", "-y", "-i", str(second / "refined.mp4"), "-c", "copy", "-metadata", "title=second pass",
         str(second / "other.mp4")], root)
    (second / "other.mp4").replace(second / "refined.mp4")           # the same pictures in another file: a second pass
    as_pass = s01_of(run(status, root))
    if "(the file is no longer on disk)" not in as_copy or "is that take - the same content" not in as_copy \
            or "deleted to free the disk?" not in as_pass or "nothing more is needed for the film" not in as_pass \
            or any("NOT ON DISK" in x or "\n     next " in x for x in (as_copy, as_pass)):
        notes.append(f"the accepted draft gone, the film cut from a copy of it: {as_copy.strip()[-300:]} | from its second pass: "
                     f"{as_pass.strip()[-300:]}")
    # a second pass by seed would land in the folder of the clip the film uses: warned about, with a tag of its own offered;
    # and a draft command for a take folder that is gone altogether says what that folder was
    again = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow.with_name("h3_ref2va_sage_refine.api.json"), "s01", 1002, url, "s01_refine"),
                 "--dry-run"], root)
    shutil.rmtree(takes / "s01/s01_1002")
    lost = run(cmd + ["--dry-run"], root)
    if "WARNING: this folder holds the clip the film uses for s01 in edit/ep01.edl.json" not in again.stdout or "--tag s01_refine_b" not in again.stdout \
            or "this folder was the ACCEPTED take of s01 in episodes/ep01.json and is no longer on disk" not in lost.stdout \
            or "WARNING" in lost.stdout:
        notes.append(f"a second pass into the folder of the film's clip: {again.stdout.strip()[-300:]} | the accepted take's folder gone: "
                     f"{lost.stdout.strip()[-300:]}")
    # ComfyUI's own folders, measured on request: the model sets with the workflows that load them and whether this
    # project used them, how much of output/ the project already holds, and a folder that is not ComfyUI's refused
    comfy = root / "comfy/ComfyUI"
    for d in ("models/diffusion_models", "output", "input", "temp"):
        (comfy / d).mkdir(parents=True)
    for name in ("minimax_h3_ref2va_pruned_int8_convrot.safetensors", "minimax_h3_fl2va_pruned_int8_convrot.safetensors"):
        (comfy / "models/diffusion_models" / name).write_bytes(b"0" * 2048)
    fetched = root / take_clip(root, "s02", "s02_1001")
    shutil.copyfile(fetched, comfy / "output" / fetched.name)
    (comfy / "output/elsewhere.mp4").write_bytes(b"1" * 4096)
    (comfy / "input/ref.png").write_bytes(b"2" * 4096)
    measured = run([py, str(HERE / "disk_report.py"), "--comfyui", "comfy", "--json", "logs/disk_comfy.json"], root)
    not_it = run([py, str(HERE / "disk_report.py"), "--comfyui", "bible"], root)
    try:
        found = json.loads((root / "logs/disk_comfy.json").read_text(encoding="utf-8")).get("comfyui") or {}
    except (OSError, ValueError):
        found = {}
    sets = found.get("sets") or {}
    if measured.returncode != 0 or "ComfyUI at" not in measured.stdout or (sets.get("ref2va") or {}).get("made_with_them", 0) < 1 \
            or (sets.get("fl2va") or {}).get("made_with_them") != 0 or "h3_fl2va*" not in measured.stdout \
            or (found.get("output") or {}).get("files") != 2 or ((found.get("output") or {}).get("in_project_too") or [0])[0] != 1 \
            or "ComfyUI removes this folder itself" not in measured.stdout or "close ComfyUI" not in measured.stdout \
            or not_it.returncode != 2 or "give the ComfyUI folder itself" not in not_it.stderr:
        notes.append(f"disk_report.py --comfyui: exit {measured.returncode}, sets {sets.keys()}, made with them "
                     f"{[(k, v.get('made_with_them')) for k, v in sets.items()]}, output {found.get('output')}; a folder that is "
                     f"not ComfyUI: exit {not_it.returncode}: {(measured.stderr.strip() or measured.stdout.strip())[-300:]}")
    # the HuggingFace cache as huggingface_hub lays it out: a blob and a link to it are one file, and the speech model
    # this skill's own subtitle timing keeps there is pointed out. The folder is found the way huggingface_hub finds it:
    # HF_HOME, else XDG_CACHE_HOME/huggingface - and the models in HF_HUB_CACHE when that names another place
    hub = root / "cache/huggingface/hub"
    blob = hub / "models--Systran--faster-whisper-small/blobs/abc"
    blob.parent.mkdir(parents=True)
    with open(blob, "wb") as fh:
        fh.truncate(120 * 2**20)                                     # sparse: takes no room on disk
    snap = hub / "models--Systran--faster-whisper-small/snapshots/1/model.bin"
    snap.parent.mkdir(parents=True)
    try:
        os.symlink(blob, snap)
    except OSError:                                                  # no links on this system: one file then
        pass
    hf_env = {k: v for k, v in os.environ.items() if k not in ("HF_HOME", "HF_HUB_CACHE", "HUGGINGFACE_HUB_CACHE", "XDG_CACHE_HOME")}
    for how, where in (("HF_HOME", {"HF_HOME": str(root / "cache/huggingface")}),
                       ("XDG_CACHE_HOME", {"XDG_CACHE_HOME": str(root / "cache")}),
                       ("HF_HUB_CACHE", {"HF_HOME": str(root / "no_such_folder"), "HF_HUB_CACHE": str(hub)})):
        cached = subprocess.run([py, str(HERE / "disk_report.py"), "--comfyui", "comfy", "--json", "logs/disk_hf.json"], cwd=root,
                                capture_output=True, text=True, encoding="utf-8", errors="replace", env=dict(hf_env, **where))
        try:
            hf = (json.loads((root / "logs/disk_hf.json").read_text(encoding="utf-8")).get("comfyui") or {}).get("huggingface_cache") or {}
        except (OSError, ValueError):
            hf = {}
        (root / "logs/disk_hf.json").unlink(missing_ok=True)
        if cached.returncode != 0 or hf.get("bytes") != 120 * 2**20 \
                or (hf.get("largest") or [[""]])[0][0] != "models--Systran--faster-whisper-small" \
                or "the speech model of retime_subtitles.py / qc_dialogue.py" not in cached.stdout:
            notes.append(f"the HuggingFace cache, found through {how}: exit {cached.returncode}, {hf}: "
                         f"{(cached.stderr.strip() or cached.stdout.strip())[-300:]}")
    # a project kept inside ComfyUI's output/ folder: its own files are not offered as copies that can go
    inner = comfy / "output/myfilm"
    (inner / "takes/ep01/s02/s02_1001").mkdir(parents=True)
    shutil.copyfile(fetched, inner / "takes/ep01/s02/s02_1001" / fetched.name)
    inside = run([py, str(HERE / "disk_report.py"), "--comfyui", "../..", "--json", "disk.json"], inner)
    try:
        held = (json.loads((inner / "disk.json").read_text(encoding="utf-8")).get("comfyui") or {}).get("output") or {}
    except (OSError, ValueError):
        held = {}
    if inside.returncode != 0 or (held.get("the_project_itself") or [0])[0] != 1 or (held.get("in_project_too") or [0])[0] != 1 \
            or "are THIS PROJECT itself" not in inside.stdout:
        notes.append(f"a project inside output/: exit {inside.returncode}, {held}: {(inside.stderr.strip() or inside.stdout.strip())[-300:]}")
    return notes


def case_vertical(root: Path, url: str) -> list[str]:
    """A 9:16 version of a finished 16:9 film: a second edit list with its own name, subtitles laid out for the tall
    frame, a film beside the first one - and a second pass that is not pressed into a frame of the other shape."""
    py, notes = sys.executable, []
    flows = HERE.parent / "assets" / "workflows"
    first, tall = root / "edit/ep01.edl.json", root / "edit/ep01_9x16.edl.json"
    edl = json.loads(first.read_text(encoding="utf-8"))
    edl["segments"][0]["out_frame"] -= 7                              # a cut set by hand: it has to come along
    first.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    cut = edl["segments"][0]["out_frame"]
    shutil.copyfile(first, tall)
    mk = [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out"]
    # the copy before make_edl.py --size has run on it: still the 16:9 list under another file name. It is called what it
    # is, and it does not write over the first film's subtitle files; turning the FIRST list in place is refused too
    subs_were, first_was = (root / "subs/ep01.ass").read_bytes(), first.read_bytes()
    slip_mix = run([py, str(HERE / "mix_episode.py"), "edit/ep01_9x16.edl.json", "--out", "final/ep01_9x16.mp4", "--dry-run"], root)
    slip_sub = run([py, str(HERE / "retime_subtitles.py"), "edit/ep01_9x16.edl.json", "--aligner", "units", "--units-dir", "units",
                    "--out", "subs/ep01"], root)
    # (--no-write-back keeps the edit list as it is; the subtitle FILES are written all the same, so it is refused as well)
    slip_quiet = run([py, str(HERE / "retime_subtitles.py"), "edit/ep01_9x16.edl.json", "--aligner", "units", "--units-dir", "units",
                      "--out", "subs/ep01", "--no-write-back"], root)
    if slip_quiet.returncode != 1 or "Nothing was written" not in (slip_quiet.stderr + slip_quiet.stdout):
        notes.append(f"a copy's subtitles onto the first film's files with --no-write-back: exit {slip_quiet.returncode}: "
                     f"{(slip_quiet.stderr.strip() or slip_quiet.stdout.strip())[-200:]}")
    turn_first = run(mk + ["edit/ep01.edl.json", "--size", "1080x1920"], root)
    if "it looks like a copy of that edit list which make_edl.py has not been run on yet" not in slip_mix.stdout \
            or slip_sub.returncode != 1 or "Nothing was written" not in (slip_sub.stderr + slip_sub.stdout) \
            or (root / "subs/ep01.ass").read_bytes() != subs_were or turn_first.returncode != 1 \
            or "add --in-place" not in turn_first.stderr or first.read_bytes() != first_was:
        notes.append(f"a copy without --size, and --size on the first list: {slip_mix.stdout.strip()[-200:]} | retime exit "
                     f"{slip_sub.returncode}: {(slip_sub.stderr.strip() or slip_sub.stdout.strip())[-200:]} | make_edl exit "
                     f"{turn_first.returncode}: {turn_first.stderr.strip()[-200:]}")
    made = run(mk + ["edit/ep01_9x16.edl.json", "--size", "1080x1920"], root)
    now = json.loads(tall.read_text(encoding="utf-8"))
    # (the copy carried the first list's subtitles record - files that are the first film's: dropped, and said)
    if made.returncode != 0 or now.get("name") != "ep01_9x16" or (now.get("width"), now.get("height")) != (1080, 1920) \
            or now["segments"][0]["out_frame"] != cut or "is named ep01_9x16 from now on" not in made.stdout \
            or (now.get("subtitles") or {}).get("files") or "the subtitles record it carried names the files of" not in made.stdout \
            or [e["video"] for e in now["segments"]] != [e["video"] for e in edl["segments"]]:
        notes.append(f"the copy: exit {made.returncode}, name {now.get('name')}, {now.get('width')}x{now.get('height')}, s01 ends at "
                     f"{now['segments'][0]['out_frame']} (set: {cut}): {(made.stderr.strip() or made.stdout.strip())[-240:]}")
    again = run(mk + ["edit/ep01_9x16.edl.json"], root)
    now = json.loads(tall.read_text(encoding="utf-8"))
    one = json.loads(first.read_text(encoding="utf-8"))
    if again.returncode != 0 or (now.get("width"), now.get("height"), now.get("name")) != (1080, 1920, "ep01_9x16") \
            or "from now on" in again.stdout or (one.get("width"), one.get("height"), one.get("name", "ep01")) != (1920, 1080, "ep01") \
            or one["segments"][0]["out_frame"] != cut:
        notes.append(f"run again without --size: {now.get('name')} {now.get('width')}x{now.get('height')}; the first list "
                     f"{one.get('name')} {one.get('width')}x{one.get('height')}: {again.stdout.strip()[-200:]}")
    part = run(mk + ["edit/new.edl.json", "--pick", f"s01={take_clip(root, 's01', 's01_1002')}"], root)
    if part.returncode == 0 or "has no entry yet for s02" not in (part.stderr + part.stdout) or (root / "edit/new.edl.json").exists():
        notes.append(f"a new list with one clip: exit {part.returncode}: {(part.stderr.strip() or part.stdout.strip())[-200:]}")
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01_9x16.edl.json", "--out", "final/ep01_9x16.mp4", "--preset", "ultrafast", "--ass"]
    wide = run(mix + ["subs/ep01.ass"], root)
    if wide.returncode != 2 or "was laid out for a 1920x1080 frame" not in (wide.stderr + wide.stdout) or (root / "final/ep01_9x16.mp4").exists():
        notes.append(f"the 16:9 subtitles on the 9:16 film: exit {wide.returncode}: {(wide.stderr.strip() or wide.stdout.strip())[-200:]}")
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01_9x16.edl.json", "--aligner", "units", "--units-dir", "units", "--out"]
    onto_first = run(sub + ["subs/ep01"], root)                      # the tall list onto the first film's subtitle files
    if onto_first.returncode != 1 or "are the subtitle files of another edit list" not in (onto_first.stderr + onto_first.stdout) \
            or (root / "subs/ep01.ass").read_bytes() != subs_were:
        notes.append(f"the tall list's subtitles onto the first film's files: exit {onto_first.returncode}: "
                     f"{(onto_first.stderr.strip() or onto_first.stdout.strip())[-240:]}")
    onto_first_quiet = run(sub + ["subs/ep01", "--no-write-back"], root)
    if onto_first_quiet.returncode != 1 or (root / "subs/ep01.ass").read_bytes() != subs_were:
        notes.append(f"the tall list's subtitles onto the first film's files with --no-write-back: exit {onto_first_quiet.returncode}, the "
                     f"first film's subtitles {'as they were' if (root / 'subs/ep01.ass').read_bytes() == subs_were else 'WRITTEN OVER'}: "
                     f"{(onto_first_quiet.stderr.strip() or onto_first_quiet.stdout.strip())[-200:]}")
    laid = run(sub + ["subs/ep01_9x16"], root)
    # ... and under a name of its own --no-write-back does what it says: the files are written, the edit list is not
    list_was = tall.read_bytes()
    own_quiet = run(sub + ["subs/ep01_9x16_try", "--no-write-back"], root)
    if own_quiet.returncode != 0 or not (root / "subs/ep01_9x16_try.ass").is_file() or tall.read_bytes() != list_was:
        notes.append(f"--no-write-back under the list's own name: exit {own_quiet.returncode}, the edit list "
                     f"{'as it was' if tall.read_bytes() == list_was else 'CHANGED'}: {(own_quiet.stderr.strip() or own_quiet.stdout.strip())[-200:]}")
    # a second list that an earlier version of these scripts wrote: named after the episode like every list was then,
    # with a size and a subtitles record of its own. make_edl.py gives it its own name - and keeps what is its own
    older = json.loads(tall.read_text(encoding="utf-8"))
    older["name"] = "ep01"
    for ext in ("srt", "ass"):
        shutil.copyfile(root / f"subs/ep01_9x16.{ext}", root / f"subs/ep01_older.{ext}")
    older["subtitles"] = dict(older.get("subtitles") or {}, files=["subs/ep01_older.srt", "subs/ep01_older.ass"])
    (root / "edit/ep01_older.edl.json").write_text(json.dumps(older, ensure_ascii=False, indent=1), encoding="utf-8")
    renamed = run(mk + ["edit/ep01_older.edl.json"], root)
    older_now = json.loads((root / "edit/ep01_older.edl.json").read_text(encoding="utf-8"))
    if renamed.returncode != 0 or older_now.get("name") != "ep01_older" or (older_now.get("width"), older_now.get("height")) != (1080, 1920) \
            or (older_now.get("subtitles") or {}).get("files") != ["subs/ep01_older.srt", "subs/ep01_older.ass"] \
            or "the subtitles record it carried" in renamed.stdout or "is named ep01_older from now on" not in renamed.stdout:
        notes.append(f"a second list written by an earlier version: exit {renamed.returncode}, name {older_now.get('name')}, "
                     f"{older_now.get('width')}x{older_now.get('height')}, subtitles record {(older_now.get('subtitles') or {}).get('files')}: "
                     f"{(renamed.stderr.strip() or renamed.stdout.strip())[-300:]}")
    moved = run(sub + ["subs/ep01_9x16_m", "--margins", "0.3,0.1,0.1"], root)

    def style(path: Path) -> list:
        try:
            text = path.read_text(encoding="utf-8-sig")
        except OSError:
            return []
        res = [int(ln.split(":")[1]) for ln in text.splitlines() if ln.startswith(("PlayResX", "PlayResY"))]
        row = next((ln.split(":", 1)[1].split(",") for ln in text.splitlines() if ln.startswith("Style:")), [])
        return res + ([int(float(row[2]))] + [int(row[i]) for i in (-4, -3, -2)] if len(row) > 6 else [])   # size, left, right, bottom
    if laid.returncode != 0 or "layout for 1080x1920: 58 px type, a line holds 14 characters" not in laid.stdout \
            or style(root / "subs/ep01_9x16.ass") != [1080, 1920, 58, 54, 140, 461] \
            or style(root / "subs/ep01_9x16_m.ass") != [1080, 1920, 58, 108, 108, 576] or style(root / "subs/ep01.ass")[:2] != [1920, 1080]:
        notes.append(f"subtitles for the tall frame: exit {laid.returncode}, {style(root / 'subs/ep01_9x16.ass')}, with --margins "
                     f"{style(root / 'subs/ep01_9x16_m.ass')}, the first film's {style(root / 'subs/ep01.ass')}: {laid.stdout.strip()[-200:]}")
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json", "--edl", "edit/ep01_9x16.edl.json"]
    todo = run(status, root)
    if "--out final/ep01_9x16.mp4 --ass subs/ep01_9x16.ass" not in todo.stdout or "--out final/ep01.mp4" in todo.stdout:
        notes.append(f"the overview of the second list: {todo.stdout.strip()[-300:]}")
    film = run(mix + ["subs/ep01_9x16.ass"], root)
    size = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                "final/ep01_9x16.mp4"], root).stdout.strip()
    try:
        rep = json.loads((root / "final/ep01_9x16.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    done = run(status, root)
    both = run([py, str(HERE / "project_status.py"), "episodes/ep01.json"], root)
    if film.returncode != 0 or size != "1080,1920" or not rep.get("checks") or not all(rep["checks"].values()) \
            or "final/ep01_9x16.mp4 belongs to this cut" not in done.stdout or "final/ep01.mp4" not in both.stdout \
            or "ep01_9x16" in both.stdout:
        notes.append(f"the 9:16 film: exit {film.returncode}, {size}, checks {rep.get('checks')}: {(film.stderr.strip() or film.stdout.strip())[-200:]} | "
                     f"{done.stdout.strip()[-200:]}")
    # the part of the wide picture a tall frame keeps: the middle unless the entry says otherwise - and a film mixed before
    # that was set is mixed again the way it was mixed, with its subtitles
    now = json.loads(tall.read_text(encoding="utf-8"))
    for value in (1.4, 0.8):
        now["segments"][0]["focus_x"] = value
        tall.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
        tried = run([py, str(HERE / "mix_episode.py"), "edit/ep01_9x16.edl.json", "--out", "final/ep01_9x16.mp4", "--dry-run"], root)
        if value > 1 and (tried.returncode == 0 or '"focus_x" in the edit list takes a number from 0 to 1' not in (tried.stderr + tried.stdout)):
            notes.append(f"focus_x out of range: exit {tried.returncode}: {(tried.stderr.strip() or tried.stdout.strip())[-160:]}")
    moved_on = run(status, root)
    if tried.returncode != 0 or "final/ep01_9x16.mp4 - !!" not in moved_on.stdout \
            or not re.search(r'mix_episode\.py"? edit/ep01_9x16\.edl\.json --out final/ep01_9x16\.mp4 --ass subs/ep01_9x16\.ass', moved_on.stdout):
        notes.append(f"another part of the picture kept after the mix: exit {tried.returncode}: {moved_on.stdout.strip()[-300:]}")
    if importlib.util.find_spec("pyJianYingDraft"):
        # the editor draft of the tall list is the tall film's framing: every clip enlarged to cover the canvas and moved
        # by its focus_x, the subtitles where this list's own .ass has them (not at the height of a 16:9 frame)
        (root / "drafts").mkdir()
        out = run([py, str(HERE / "export_capcut_draft.py"), "edit/ep01_9x16.edl.json", "--drafts", "drafts"], root)
        try:
            draft = json.loads((root / "drafts/ep01_9x16/draft_content.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            draft = {}
        tracks = {tr.get("name"): tr["segments"] for tr in draft.get("tracks") or []}
        clips = [s.get("clip") or {} for s in tracks.get("picture") or []]
        text_y = [(s.get("clip") or {}).get("transform", {}).get("y") for s in tracks.get("subtitle") or []]
        probe = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0",
                     now["segments"][0]["video"]], root).stdout.strip().split(",")
        grow = (int(probe[0]) / int(probe[1])) / (1080 / 1920) if len(probe) == 2 and all(x.isdigit() for x in probe) else 0.0
        if out.returncode != 0 or (draft.get("canvas_config") or {}).get("height") != 1920 or len(clips) != 2 or grow < 2 \
                or any(abs(c["scale"]["x"] - grow) > 0.01 or abs(c["scale"]["y"] - grow) > 0.01 for c in clips) \
                or abs(clips[0]["transform"]["x"] - (grow - 1) * (1 - 2 * 0.8)) > 0.01 or abs(clips[1]["transform"]["x"]) > 0.001 \
                or not text_y or any(y is None or not -0.65 < y < -0.3 for y in text_y) or "not opened in the editor" not in out.stdout or "moved by focus_x" not in out.stdout:
            notes.append(f"the editor draft of the tall list: exit {out.returncode}, clips {clips} (enlarged by {grow:.4f}, focus_x 0.8 on the "
                         f"first), subtitles at y {text_y}: {(out.stderr.strip() or out.stdout.strip())[-300:]}")
        # a title on the tall list: the film centres it between side margins that differ on an upright frame (8 % left,
        # 13 % right - the buttons), so it stands left of the middle; the draft's text is shifted the same way
        kept_list = tall.read_bytes()
        run([py, str(HERE / "add_titles.py"), "edit/ep01_9x16.edl.json", "--title", "霜刃"], root)
        out = run([py, str(HERE / "export_capcut_draft.py"), "edit/ep01_9x16.edl.json", "--drafts", "drafts", "--name", "ep01_9x16_t"], root)
        try:
            draft = json.loads((root / "drafts/ep01_9x16_t/draft_content.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            draft = {}
        title_x = [(s.get("clip") or {}).get("transform", {}).get("x") for tr in draft.get("tracks") or []
                   if tr.get("name") == "titles" for s in tr["segments"]]
        if out.returncode != 0 or title_x != [-0.05] or "shifted 2.5 % to the left" not in out.stdout:
            notes.append(f"a title in the editor draft of the tall list: exit {out.returncode}, transform x {title_x} (the film "
                         f"draws it 2.5 % left of the middle = -0.05): "
                         f"{[ln.strip()[:200] for ln in out.stdout.splitlines() if 'titles:' in ln][:1]}")
        tall.write_bytes(kept_list)                              # the rest of this case goes on with the list as it was
    # a second pass of a portrait take with the workflow's own landscape target is not queued
    turn = [py, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va_refine.api.json"), "--media", "prompts/ep01/s01.media.json",
            "--out", "takes/ep01/s01", "--tag", "s01_tall_refine", "--seed", "1002", "--server", url, "--no-preflight", "--dry-run",
            "--set", "136.width=768", "--set", "136.height=1344"]
    flat = run(turn, root)
    upright = run(turn + ["--set", "300.width=1088", "--set", "300.height=1920"], root)
    if flat.returncode != 2 or "is set to 1920x1088 (landscape), the first pass is 768x1344 (portrait)" not in flat.stderr \
            or "--set 300.width=1088 --set 300.height=1920" not in flat.stderr or upright.returncode != 0 or not batch_id(upright):
        notes.append(f"a portrait second pass: exits {flat.returncode} {upright.returncode}: {(flat.stderr.strip() or flat.stdout.strip())[-240:]} | "
                     f"{(upright.stderr.strip() or upright.stdout.strip())[-160:]}")
    return notes


def band_db(path: Path, t0: float, t1: float, hz: int, cwd: Path) -> float:
    """Mean level around one frequency in a stretch of a file's sound, in dB (-120 when it cannot be read)."""
    import re
    r = run(["ffmpeg", "-v", "info", "-nostats", "-i", str(path), "-vn", "-af",
             f"atrim=start={t0:.3f}:end={t1:.3f},bandpass=f={hz}:width_type=h:w={max(20, hz // 12)},volumedetect", "-f", "null", "-"], cwd)
    m = re.search(r"mean_volume:\s*(-?[\d.]+) dB", r.stderr)
    return float(m[1]) if m else -120.0


def case_own_recording(root: Path) -> list[str]:
    """One line spoken again by the user: the recording goes on the line, the clip's own sound gives way for exactly
    that long, and a recording put where a whole segment's sound belongs is called what it is."""
    py, notes = sys.executable, []
    (root / "audio").mkdir(exist_ok=True)
    # 0.3 s of room tone, then 0.9 s of "voice" (a tone the clips do not have)
    made = run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.3", "-f", "lavfi", "-i",
                "sine=frequency=1250:sample_rate=48000:duration=0.9", "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1,volume=0.5[a]",
                "-map", "[a]", "audio/line.wav"], root)
    edl_path = root / "edit/ep01.edl.json"
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    entry = edl["segments"][1]
    line = entry["lines"][0]
    start, end = float(line["start"]), float(line["end"])
    seg_at = (edl["segments"][0]["out_frame"] - edl["segments"][0]["in_frame"]) / 24.0        # where s02 begins in the film
    plain = root / "final/ep01.mp4"                                    # the film as it was mixed without the recording
    line["audio"] = "audio/line.wav"
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.ass", "--preset", "ultrafast", "--out"]
    said = run(mix + ["final/ep01_dub.mp4"], root)
    try:
        rep = json.loads((root / "final/ep01_dub.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    spots = next((s.get("line_audio") for s in rep.get("segments") or [] if s.get("id") == "s02"), None) or [{}]
    heard = importlib.util.find_spec("numpy") is not None             # with numpy the first word is found in the file
    lead = 0.3 if heard else 0.0
    at = spots[0].get("at_s")
    w0, w1 = seg_at + start + 0.15, seg_at + start + 0.75             # inside the line; q0-q1: s02 before the line
    q0, q1 = seg_at + 0.2, seg_at + start - 0.3
    dub = root / "final/ep01_dub.mp4"
    lv = {"voice in": band_db(dub, w0, w1, 1250, root), "voice out": band_db(dub, q0, q1, 1250, root),
          "clip in": band_db(dub, w0, w1, 180, root), "clip out": band_db(dub, q0, q1, 180, root),
          "clip in before": band_db(plain, w0, w1, 180, root)}
    if made.returncode != 0 or said.returncode != 0 or at is None or abs(at - (start - lead)) > 0.06 \
            or "is spoken by audio/line.wav" not in said.stdout or spots[0].get("file") != "audio/line.wav" \
            or abs(spots[0]["muted_s"][0] - start) > 0.01 or spots[0]["muted_s"][1] < end - 0.01:
        notes.append(f"the recording on its line: exit {said.returncode}, placed {spots}, the line is {start}-{end} s: "
                     f"{(said.stderr.strip() or said.stdout.strip())[-240:]}")
    if not (lv["voice in"] > lv["voice out"] + 25 and lv["clip out"] > lv["clip in"] + 25 and lv["clip in before"] > lv["clip in"] + 25):
        notes.append(f"what is heard (dB around the recording's 1250 Hz and the clip's 180 Hz, inside the line and before it): {lv}")
    # the same file where a whole segment's sound belongs: it would play at the start of the segment
    line.pop("audio")
    entry["audio"] = "audio/line.wav"
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    whole = run(mix + ["final/ep01_whole.mp4", "--dry-run"], root)
    if "the sound file line.wav is 1.2 s long" not in whole.stdout or "plays at the START of the segment" not in whole.stdout \
            or "section 4b" not in whole.stdout:
        notes.append(f"a line recording under \"audio\": {whole.stdout.strip()[-300:]}")
    # the recording stays on its line when the entry is rebuilt and when the lines are timed again
    entry.pop("audio")
    line["audio"], line["audio_shift"] = "audio/line.wav", 0.2
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    run([py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"], root)
    timed = json.loads(edl_path.read_text(encoding="utf-8"))["segments"][1]["lines"][0]
    run([py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out", "edit/ep01.edl.json", "--pick",
         f"s02={take_clip(root, 's02', 's02_1001')}"], root)
    rebuilt = json.loads(edl_path.read_text(encoding="utf-8"))["segments"][1]["lines"][0]
    untimed = run(mix + ["final/ep01_shift.mp4", "--dry-run"], root)
    run([py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"], root)
    at = float(json.loads(edl_path.read_text(encoding="utf-8"))["segments"][1]["lines"][0].get("start") or 0)
    shifted = run(mix + ["final/ep01_shift.mp4", "--dry-run"], root)
    if (timed.get("audio"), timed.get("audio_shift")) != ("audio/line.wav", 0.2) \
            or (rebuilt.get("audio"), rebuilt.get("audio_shift")) != ("audio/line.wav", 0.2) or rebuilt.get("start") is not None \
            or untimed.returncode != 2 or "has a recording (audio/line.wav) but no time" not in (untimed.stderr + untimed.stdout) \
            or f"goes on {at + 0.2:.2f} s of the segment" not in shifted.stdout:
        notes.append(f"the recording after the lines were timed again {timed} and the entry rebuilt {rebuilt}: exit {untimed.returncode}: "
                     f"{(untimed.stderr.strip() or untimed.stdout.strip())[-160:]} | {shifted.stdout.strip()[-200:]}")
    # the exported timelines carry the recording too: on a track of its own where the mix put it, the clip's own sound
    # taken down for that line - an editor that plays the clips as they are would play the old voice
    film = run(mix + ["final/ep01_dub2.mp4"], root)
    try:
        rep = json.loads((root / "final/ep01_dub2.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    # (for the exports further down: a cut of one clip with two recorded lines two frames apart - and the same with a
    # first recording that is longer than its line and runs into the second)
    for name, seconds in (("l1.wav", 1.0), ("l1long.wav", 1.4), ("l2.wav", 1.0)):
        run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"sine=frequency=1250:sample_rate=48000:duration={seconds}", "-af",
             "volume=0.5", f"audio/{name}"], root)
    for name, first in (("pair", "audio/l1.wav"), ("pairlong", "audio/l1long.wav")):
        (root / f"edit/{name}.edl.json").write_text(json.dumps({
            "name": name, "fps": 24, "width": 1920, "height": 1080, "segments": [{
                "id": "s01", "video": edl["segments"][0]["video"], "audio": "native", "in_frame": 0, "out_frame": 96, "src_fps": 24,
                "src_size": "1344x768", "lines": [
                    {"speaker": "hero", "text": "第一句话", "start": 0.5, "end": 1.5, "audio": first},
                    {"speaker": "hero", "text": "第二句话", "start": 1.5833, "end": 2.6, "audio": "audio/l2.wav"}]}]},
            ensure_ascii=False, indent=1), encoding="utf-8")
    spot = (next((s.get("line_audio") for s in rep.get("segments") or [] if s.get("id") == "s02"), None) or [{}])[0]
    film_s = seg_at + float(spot.get("at_s") or 0)
    if film.returncode != 0 or spot.get("file") != "audio/line.wav":
        notes.append(f"the mix the exports are made from: exit {film.returncode}, {spot}: {(film.stderr.strip() or film.stdout.strip())[-200:]}")
    elif importlib.util.find_spec("pyJianYingDraft"):
        (root / "drafts").mkdir()
        cap = [py, str(HERE / "export_capcut_draft.py"), "edit/ep01.edl.json", "--drafts", "drafts", "--report",
               "final/ep01_dub2.mix.report.json", "--mix", "final/ep01_dub2.mix.wav"]
        out = run(cap, root)
        content = root / "drafts/ep01/draft_content.json"
        try:
            tracks = {tr.get("name"): tr["segments"] for tr in json.loads(content.read_text(encoding="utf-8"))["tracks"]}
        except (OSError, ValueError, KeyError):
            tracks = {}
        rec = (tracks.get("recorded_lines") or [{}])[0]
        s02 = (tracks.get("picture") or [{}, {}])[1]
        dips = [k["values"][0] for kf in s02.get("common_keyframes") or [] for k in kf.get("keyframe_list") or []]
        if out.returncode != 0 or abs(float((rec.get("target_timerange") or {}).get("start", -1)) / 1e6 - film_s) > 0.03 \
                or not dips or min(dips) != 0 or max(dips) <= 0 or "recorded_lines" not in out.stdout:
            notes.append(f"the recording in the editor draft: exit {out.returncode}, on its track at "
                         f"{(rec.get('target_timerange') or {}).get('start')} (the mix: {film_s:.3f} s), volume keyframes of the clip {dips}: "
                         f"{(out.stderr.strip() or out.stdout.strip())[-240:]}")
        # two recorded lines two frames apart: the clip's own sound stays down from the start of the first to the end of
        # the second. Each line taken down by itself would bring it back up for those two frames - ramps that cross, and
        # the old voice between the lines
        (root / "drafts_pair").mkdir()
        close = run([py, str(HERE / "export_capcut_draft.py"), "edit/pair.edl.json", "--drafts", "drafts_pair"], root)
        levels: list = []

        def volume_keys(x) -> None:
            if isinstance(x, dict):
                if x.get("property_type") == "KFTypeVolume":
                    levels.extend((k["time_offset"] / 1e6, k["values"][0]) for k in x.get("keyframe_list") or [])
                for v in x.values():
                    volume_keys(v)
            elif isinstance(x, list):
                for v in x:
                    volume_keys(v)
        try:
            volume_keys(json.loads((root / "drafts_pair/pair/draft_content.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        between = [(round(at, 3), v) for at, v in levels if 0.5 + 0.005 < at < 2.6 - 0.005]
        if close.returncode != 0 or not any(abs(at - 0.5) < 0.01 and v == 0 for at, v in levels) \
                or not any(abs(at - 2.6) < 0.01 and v == 0 for at, v in levels) or any(v > 0 for _at, v in between) \
                or not any(v > 0 for at, v in levels if at < 0.5) or not any(v > 0 for at, v in levels if at > 2.6):
            notes.append(f"two recorded lines two frames apart in the editor draft: exit {close.returncode}, the clip's volume keyframes "
                         f"{[(round(at, 3), v) for at, v in sorted(levels)]} (the lines run 0.5-1.5 s and 1.583-2.6 s): "
                         f"{(close.stderr.strip() or close.stdout.strip())[-200:]}")
        # replacing a draft: a clip that is not on disk stops the export before the draft that is there is touched
        was = content.read_bytes() if content.is_file() else b""
        s01 = root / take_clip(root, "s01", "s01_1002")
        s01.rename(s01.with_suffix(".away"))
        broken = run(cap + ["--overwrite"], root)
        s01.with_suffix(".away").rename(s01)
        left = sorted(x.name for x in (root / "drafts").iterdir())
        if broken.returncode != 2 or "was not touched" not in broken.stderr or not was or content.read_bytes() != was or left != ["ep01"]:
            notes.append(f"--overwrite with a clip missing: exit {broken.returncode}, the draft folder holds {left}, the draft that was "
                         f"there is {'as it was' if was and content.is_file() and content.read_bytes() == was else 'CHANGED'}: "
                         f"{broken.stderr.strip()[-200:]}")
    if film.returncode == 0 and importlib.util.find_spec("opentimelineio"):
        out = run([py, str(HERE / "export_otio.py"), "edit/ep01.edl.json", "--out", "edit/ep01", "--mix", "final/ep01_dub2.mix.wav"], root)
        try:
            timeline = (root / "edit/ep01.otio").read_text(encoding="utf-8")
        except OSError:
            timeline = ""
        if out.returncode != 0 or '"name": "A5"' not in timeline or "line.wav" not in timeline or "A5" not in out.stdout \
                or "mute" not in out.stdout:
            notes.append(f"the recording in the exported timeline: exit {out.returncode}: {(out.stderr.strip() or out.stdout.strip())[-300:]}")
        # a recording that runs into the next recorded line: one track cannot hold both at once. The first loses its tail,
        # the second starts on its line from its first sample (pushed later it would come in late - and cut at the front
        # it would lose its first word), and the export says so
        over = run([py, str(HERE / "export_otio.py"), "edit/pairlong.edl.json", "--out", "edit/pairlong"], root)
        placed: list = []

        def a5(x) -> None:
            if isinstance(x, dict):
                if x.get("name") == "A5" and isinstance(x.get("children"), list):
                    at = 0.0
                    for child in x["children"]:
                        rng = child.get("source_range") or {}
                        length = float((rng.get("duration") or {}).get("value") or 0)
                        if str(child.get("OTIO_SCHEMA", "")).startswith("Clip"):
                            placed.append((round(at), round(float((rng.get("start_time") or {}).get("value") or 0)), round(length)))
                        at += length
                for v in x.values():
                    a5(v)
            elif isinstance(x, list):
                for v in x:
                    a5(v)
        try:
            a5(json.loads((root / "edit/pairlong.otio").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            pass
        # (frame in the timeline, first frame of the recording that is used, frames): 0.5 s = 12, 1.5833 s = 38
        if over.returncode != 0 or placed != [(12, 0, 26), (38, 0, 24)] or "runs into the next recorded line" not in over.stdout:
            notes.append(f"a recording that runs into the next recorded line, in the exported timeline: exit {over.returncode}, on A5 "
                         f"{placed} (expected the first cut where the second starts: [(12, 0, 26), (38, 0, 24)]): "
                         f"{(over.stderr.strip() or over.stdout.strip())[-240:]}")
        # --report names where the mix put each recording: a file that is not there is an error, not a timeline quietly
        # built from the lines' own times
        lost = run([py, str(HERE / "export_otio.py"), "edit/ep01.edl.json", "--out", "edit/ep01_lost", "--report",
                    "final/no_such.mix.report.json"], root)
        if lost.returncode != 2 or "Traceback" in lost.stderr or (root / "edit/ep01_lost.otio").exists():
            notes.append(f"export_otio.py --report with a file that is not there: exit {lost.returncode}: {lost.stderr.strip()[-200:]}")
    if importlib.util.find_spec("numpy"):
        # the voice check measures the recording for that line - it is what the cut plays
        voice = run([py, str(HERE / "voice_check.py"), "edit/ep01.edl.json", "--out", "qc/voice"], root)
        try:
            heard = json.loads((root / "qc/voice/voice_report.json").read_text(encoding="utf-8"))["lines"][0].get("f0_hz")
        except (OSError, ValueError, KeyError, IndexError):
            heard = None
        # the recording is a 1250 Hz tone, read as its third subharmonic (about 420 Hz); the clip's own sound there reads 180 Hz
        if voice.returncode != 0 or "[your recording audio/line.wav]" not in voice.stdout or not heard or not 400 <= heard <= 440:
            notes.append(f"voice_check.py on a line with its own recording: exit {voice.returncode}, measured {heard} Hz (the "
                         f"recording reads about 420 Hz, the clip's own sound in that place about 180 Hz): "
                         f"{(voice.stderr.strip() or voice.stdout.strip())[-240:]}")
    # a recording with nothing in it (a dead microphone, the wrong file) would leave the line silent: not mixed
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=1.0", "audio/silent.wav"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][1]["lines"][0]["audio"] = "audio/silent.wav"
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    mute = run(mix + ["final/ep01_mute.mp4"], root)
    if mute.returncode != 2 or "holds no sound" not in (mute.stderr + mute.stdout) or (root / "final/ep01_mute.mp4").exists():
        notes.append(f"a recording without sound: exit {mute.returncode}: {(mute.stderr.strip() or mute.stdout.strip())[-240:]}")
    # one word, a third of a second: too short for the loudness meter to read as it is - it is measured all the same and
    # mixed, and a file that short with nothing in it is still refused
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=1250:sample_rate=48000:duration=0.35", "-af", "volume=0.5",
         "audio/word.wav"], root)
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.35", "audio/word_silent.wav"], root)
    short = {}
    for name in ("word", "word_silent"):
        edl["segments"][1]["lines"][0]["audio"] = f"audio/{name}.wav"
        edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
        short[name] = run(mix + [f"final/ep01_{name}.mp4"], root)
    if short["word"].returncode != 0 or "holds no sound" in short["word"].stderr + short["word"].stdout \
            or not (root / "final/ep01_word.mp4").exists() or short["word_silent"].returncode != 2 \
            or "holds no sound" not in short["word_silent"].stderr + short["word_silent"].stdout:
        notes.append(f"a recording of a third of a second: exit {short['word'].returncode} "
                     f"({(short['word'].stderr.strip() or short['word'].stdout.strip())[-200:]}); the same length with nothing in it: "
                     f"exit {short['word_silent'].returncode}")
    return notes


def case_other_look(root: Path) -> list[str]:
    """A character in other clothes for some segments: the same person in the storyboard, the prompt of those segments
    names and shows the other look, the picture of it is planned as an edit of the frozen one."""
    py, notes = sys.executable, []
    shutil.copyfile(root / "bible/face.png", root / "bible/hero_full.png")
    base = json.loads((root / "episodes/ep01.json").read_text(encoding="utf-8"))
    for seg in base["segments"]:
        seg.pop("accepted_take", None)
        seg.pop("status", None)
        seg.pop("observed_end_state", None)
    hero = base["characters"][0]
    hero["reference_images"] = ["bible/face.png", "bible/hero_full.png"]
    hero["sheet_phrase"] = "a tall man in his forties with short grey hair, a long grey wool coat over a dark shirt"
    hero["variants"] = {"gown": {
        "outfit": "a dark green velvet dressing gown with a rope belt",
        "identity_phrase": "a tall man in a dark green dressing gown", "short_phrase": "the man in the green dressing gown",
        "sheet_phrase": "a tall man in his forties with short grey hair, a dark green velvet dressing gown with a rope belt",
        "reference_images": ["bible/face.png", "bible/hero_gown_full.png"]}}
    s2 = base["segments"][1]
    s2.update({"wardrobe": {"hero": "gown"}, "continuity": "Later that night. Hero stands at the window with his back to the door.",
               "first_frame": "bible/first_s02.png",
               "first_frame_prompt": "Keep exactly the same person as Picture 1: same face and hairstyle (a tall man in his forties with "
                                     "short grey hair, a dark green velvet dressing gown with a rope belt), wearing the outfit shown in "
                                     "Picture 2: same cut, color and fabric. The room is the one in Picture 3: same walls, furniture "
                                     "and light direction. New photo: a medium close-up, he stands at the window, turned toward the door."})
    third = json.loads(json.dumps(base["segments"][0]))
    third.update({"id": "s03", "continuity": "The next morning. Hero stands at the window with his back to the door."})
    base["segments"].append(third)
    board = root / "episodes/ep02.json"

    def write(ep: dict, to: Path = board) -> None:
        to.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    write(base)
    val = run([py, str(HERE / "validate_episode.py"), "episodes/ep02.json"], root)
    plan = run([py, str(HERE / "plan_stills.py"), "episodes/ep02.json"], root)
    try:
        listed = (root / "bible/stills_plan.md").read_text(encoding="utf-8")
        asked = (root / "bible/prompts/hero_gown_full.txt").read_text(encoding="utf-8")
    except OSError:
        listed = asked = ""
    edit_line = next((ln for ln in listed.splitlines() if "--tag gown_full" in ln), "")
    frame_line = next((ln for ln in listed.splitlines() if "comfy_submit.py" in ln and "first_s02" in ln), "")
    if val.returncode != 0 or "hero_gown_full.png" not in val.stdout or plan.returncode != 0 \
            or "hero, look gown: full (an edit of the frozen full picture" not in listed \
            or "qwen_edit2511_1ref.api.json" not in edit_line or "41.image=@bible/hero_full.png" not in edit_line \
            or not asked.startswith("Keep exactly the same person as Picture 1") \
            or "Change only the clothing to a dark green velvet dressing gown with a rope belt." not in asked \
            or listed.count("hero_gown_full") < 2 or "hero_gown_face" in listed or "MAKE AGAIN" in listed:
        notes.append(f"the other look's picture: validate {val.returncode}, plan {plan.returncode}: {edit_line[-240:]} | {asked[:120]} | "
                     f"{(plan.stderr.strip() or plan.stdout.strip())[-160:]}")
    if "41.image=@bible/face.png" not in frame_line or "42.image=@bible/hero_gown_full.png" not in frame_line \
            or "43.image=@" not in frame_line or "wearing the outfit shown in Picture" in plan.stdout:
        notes.append(f"the first frame of the segment in the other look: {frame_line[-300:]} | {plan.stdout.strip()[-200:]}")
    bare = json.loads(json.dumps(base))                               # the frame prompt without the outfit sentence
    bare["segments"][1]["first_frame_prompt"] = ("Keep exactly the same person as Picture 1: same face and hairstyle (a tall man in his "
                                                 "forties with short grey hair, a dark green velvet dressing gown with a rope belt). The "
                                                 "room is the one in Picture 2: same walls, furniture and light direction. New photo: a "
                                                 "medium close-up, he stands at the window.")
    write(bare, root / "episodes/ep02_bare.json")
    plan_bare = run([py, str(HERE / "plan_stills.py"), "episodes/ep02_bare.json", "--out", "bible/plan_bare.md"], root)
    told = plan_bare.stdout + ((root / "bible/plan_bare.md").read_text(encoding="utf-8") if (root / "bible/plan_bare.md").is_file() else "")
    if "wearing the outfit shown in Picture" not in told or "hero_gown_full.png" not in told:
        notes.append(f"a frame prompt that shows no outfit picture: {plan_bare.stdout.strip()[-300:]} {plan_bare.stderr.strip()[-200:]}")
    shutil.copyfile(root / "bible/face.png", root / "bible/hero_gown_full.png")
    shutil.copyfile(root / "bible/first_s03.png", root / "bible/first_s02.png")          # a picture of the canvas size
    built = run([py, str(HERE / "build_prompts.py"), "episodes/ep02.json", "--out", "prompts/ep02", "--allow-planned"], root)
    text, media = {}, {}
    for sid in ("s01", "s02", "s03"):
        try:
            text[sid] = (root / f"prompts/ep02/{sid}.txt").read_text(encoding="utf-8")
            media[sid] = json.dumps(json.loads((root / f"prompts/ep02/{sid}.media.json").read_text(encoding="utf-8")))
        except (OSError, ValueError):
            text[sid] = media[sid] = ""
    if built.returncode != 0 or "green dressing gown" not in text["s02"] or "grey coat" in text["s02"] \
            or "hero_gown_full.png" not in media["s02"] or "hero_full.png" in media["s02"] \
            or any("dressing gown" in text[k] or "grey coat" not in text[k] or "hero_gown" in media[k] or "hero_full.png" not in media[k]
                   for k in ("s01", "s03")):
        notes.append(f"the prompts: exit {built.returncode}: s02 {text['s02'][:200]!r} {media['s02'][:200]} | s03 {text['s03'][:160]!r}: "
                     f"{(built.stderr.strip() or built.stdout.strip())[-160:]}")
    # entries that cannot work are errors; a change of clothes in the middle of a continuing scene is pointed out
    for name, change, expect, code in (
            ("unknown", lambda e: e["segments"][1].update(wardrobe={"hero": "tuxedo"}), "tuxedo", 1),
            ("stranger", lambda e: e["segments"][1].update(wardrobe={"nobody": "gown"}), "nobody", 1),
            ("nameless", lambda e: [e["characters"][0]["variants"]["gown"].pop(k) for k in ("identity_phrase", "short_phrase")], "gown", 1),
            # the short_phrase is what every later mention uses: a look that has only its first description is an error too
            ("no_short", lambda e: e["characters"][0]["variants"]["gown"].pop("short_phrase"), "give it a short_phrase", 1),
            ("string", lambda e: e["segments"][1].update(wardrobe="gown"), "wardrobe must be an object", 1),
            ("list", lambda e: e["segments"][1].update(wardrobe={"hero": ["gown"]}), "the name of ONE of that character's variants", 1),
            ("frozen_only", lambda e: e["characters"][0]["variants"]["gown"].update(reference_images=["bible/face.png", "bible/hero_full.png"]),
             "are only hero's own pictures", 0),
            ("face_only", lambda e: e["characters"][0]["variants"]["gown"].update(reference_images=["bible/face.png"]),
             "hold a face and no full-body picture", 0),
            ("no_identity", lambda e: e["characters"][0]["variants"]["gown"].pop("identity_phrase"), "variant gown: no identity_phrase - where the person first appears", 0),
            ("same_scene", lambda e: e["segments"][1].update(continuity="@observed"), "the clothes change from one frame to the next", 0)):
        bad = json.loads(json.dumps(base))
        change(bad)
        write(bad, root / f"episodes/ep02_{name}.json")
        r = run([py, str(HERE / "validate_episode.py"), f"episodes/ep02_{name}.json"], root)
        if (r.returncode != 0) != bool(code) or expect not in (r.stdout + r.stderr) or "Traceback" in r.stderr \
                or ("wardrobe" not in (r.stdout + r.stderr) and code and name not in ("nameless", "no_short")):
            notes.append(f"validate_episode.py on '{name}': exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-240:]}")
    # a first frame made BEFORE the change of clothes was written (the picture is on disk, its prompt shows the edit model
    # no picture of the outfit): named until it is made again or someone confirms that it does show the look
    val = [py, str(HERE / "validate_episode.py")]
    proper = json.loads(json.dumps(base))                             # the prompt that does name the outfit picture
    proper["segments"][1]["first_frame"] = "bible/first_s02_b.png"
    shutil.copyfile(root / "bible/first_s02.png", root / "bible/first_s02_b.png")
    write(proper, root / "episodes/ep02_proper.json")
    quiet, old = run(val + ["episodes/ep02_proper.json"], root), run(val + ["episodes/ep02_bare.json"], root)
    listed = run([py, str(HERE / "plan_stills.py"), "episodes/ep02_bare.json", "--out", "bible/plan_bare.md"], root)
    built = run([py, str(HERE / "build_prompts.py"), "episodes/ep02_bare.json", "--out", "prompts/ep02_bare", "--allow-planned"], root)
    seen = run([py, str(HERE / "project_status.py"), "episodes/ep02_bare.json", "--prompts", "prompts/ep02_bare"], root)
    plan_text = (root / "bible/plan_bare.md").read_text(encoding="utf-8") if (root / "bible/plan_bare.md").is_file() else ""
    why = "hero wears the look `gown` in s02"
    if why in quiet.stdout or old.returncode != 0 or why not in old.stdout or "hero_gown_full.png" not in old.stdout \
            or "CHECK s02: bible/first_s02.png is on disk" not in listed.stdout or "  - CHECK: bible/first_s02.png is on disk" not in plan_text \
            or "FIRST FRAME - s02: bible/first_s02.png is on disk" not in built.stdout \
            or "first      !! bible/first_s02.png is on disk" not in seen.stdout or "before any draft, the first frame" not in seen.stdout:
        notes.append(f"a first frame made before the change of clothes: validate {old.returncode}: {old.stdout.strip()[-200:]} | "
                     f"{listed.stdout.strip()[:200]} | {built.stdout.strip()[-200:]} | {seen.stdout.strip()[-200:]} | with the outfit "
                     f"picture in its prompt: {quiet.stdout.strip()[-160:]}")
    # (a name that is no first frame is refused before the plan is made: the record keeps nothing of that command - not
    # its --t2i either, which a run that goes through remembers)
    record_file = root / "bible/prompts/.stills_plan.json"
    record_then = record_file.read_bytes() if record_file.is_file() else b""
    wrong = run([py, str(HERE / "plan_stills.py"), "episodes/ep02_bare.json", "--out", "bible/plan_bare.md", "--t2i", "zimage",
                 "--fits", "bible/first_s03.png"], root)
    untouched = (record_file.read_bytes() if record_file.is_file() else b"") == record_then
    fits = run([py, str(HERE / "plan_stills.py"), "episodes/ep02_bare.json", "--out", "bible/plan_bare.md", "--fits", "bible/first_s02.png"], root)
    after = run(val + ["episodes/ep02_bare.json"], root)
    if wrong.returncode == 0 or fits.returncode != 0 or why in after.stdout or "CHECK s02" in fits.stdout or not untouched:
        notes.append(f"--fits for that first frame: exits {wrong.returncode} {fits.returncode}, the record left alone by the refused one "
                     f"{untouched}: {(wrong.stderr.strip() or wrong.stdout.strip())[-160:]} | {after.stdout.strip()[-200:]}")
    import time
    plan_py = [py, str(HERE / "plan_stills.py")]

    def checks(r) -> list[str]:
        return [ln for ln in r.stdout.splitlines() if ln.startswith("CHECK ")]
    # a frame that needs more pictures than one edit takes is made in two steps: the outfit picture goes into the first,
    # and the finished frame is made from the step picture. That frame WAS made with the outfit picture
    shutil.copyfile(root / "bible/face.png", root / "bible/cup.png")
    steps = json.loads(json.dumps(base))
    steps["props"] = [{"id": "cup", "name": "cup", "name_en": "white cup", "description": "a plain white cup", "reference_images": ["bible/cup.png"]}]
    steps["segments"][1].update({
        "prop_ids": ["cup"], "first_frame": "bible/first_s02_c.png",
        "first_frame_prompt": [base["segments"][1]["first_frame_prompt"],
                               "Keep everything in Picture 1 exactly as it is: the same person, his face, clothes and position, the same "
                               "room and light. Change one thing only: the man in the green dressing gown now holds the exact item shown "
                               "in Picture 2 in his right hand."]})
    write(steps, root / "episodes/ep02_steps.json")
    planned = run(plan_py + ["episodes/ep02_steps.json", "--out", "bible/plan_steps.md"], root)
    for name in ("first_s02_c_step1.png", "first_s02_c.png"):
        shutil.copyfile(root / "bible/first_s03.png", root / "bible" / name)
    two_step, two_step_val = run(plan_py + ["episodes/ep02_steps.json", "--out", "bible/plan_steps.md"], root), run(val + ["episodes/ep02_steps.json"], root)
    try:
        seen_ = json.loads(record_file.read_text(encoding="utf-8")).get("pictures") or {}
    except (OSError, ValueError):
        seen_ = {}
    if "bible/first_s02_c_step1.png" not in planned.stdout + (root / "bible/plan_steps.md").read_text(encoding="utf-8") \
            or "bible/hero_gown_full.png" not in ((seen_.get("bible/first_s02_c_step1.png") or {}).get("inputs") or {}) \
            or "bible/first_s02_c_step1.png" not in ((seen_.get("bible/first_s02_c.png") or {}).get("inputs") or {}) \
            or checks(two_step) or "wears the look" in two_step_val.stdout:
        notes.append(f"a first frame made in two steps, the outfit picture in the first: {' | '.join(checks(two_step))[:300]} | validate: "
                     f"{two_step_val.stdout.strip()[-200:]} | recorded: {list((seen_.get('bible/first_s02_c.png') or {}).get('inputs') or {})}")
    # two people in other looks in one frame, made without either outfit picture: one question that names both, and one
    # --fits answers it (a confirmation kept per person would replace the other's, and the check would never settle)
    for name in ("friend_face", "friend_full", "friend_coat_full"):
        shutil.copyfile(root / "bible/face.png", root / f"bible/{name}.png")
    shutil.copyfile(root / "bible/first_s03.png", root / "bible/first_s02_t.png")
    pair = json.loads(json.dumps(bare))
    pair["characters"].append({
        "id": "friend", "name": "Friend", "identity_phrase": "a short woman with red hair in a blue dress",
        "short_phrase": "the woman in the blue dress", "sheet_phrase": "a short woman in her thirties with red hair, a blue dress",
        "reference_images": ["bible/friend_face.png", "bible/friend_full.png"],
        "variants": {"coat": {"outfit": "a long black coat", "identity_phrase": "a short woman with red hair in a long black coat",
                              "short_phrase": "the woman in the black coat",
                              "sheet_phrase": "a short woman in her thirties with red hair, a long black coat",
                              "reference_images": ["bible/friend_face.png", "bible/friend_coat_full.png"]}}})
    pair["segments"][1].update({
        "character_ids": ["hero", "friend"], "wardrobe": {"hero": "gown", "friend": "coat"}, "first_frame": "bible/first_s02_t.png",
        "first_frame_prompt": "Keep exactly the same people as Pictures 1 and 2: same faces and hairstyles (a tall man in his forties with "
                              "short grey hair, a dark green velvet dressing gown with a rope belt; a short woman in her thirties with red "
                              "hair, a long black coat). The room is the one in Picture 3: same walls, furniture and light direction. New "
                              "photo: a medium shot, they stand at the window."})
    write(pair, root / "episodes/ep02_pair.json")
    asked_pair = run(plan_py + ["episodes/ep02_pair.json", "--out", "bible/plan_pair.md"], root)
    told_pair = run(plan_py + ["episodes/ep02_pair.json", "--out", "bible/plan_pair.md", "--fits", "bible/first_s02_t.png"], root)
    settled = run(plan_py + ["episodes/ep02_pair.json", "--out", "bible/plan_pair.md"], root)
    pair_val = run(val + ["episodes/ep02_pair.json"], root)
    both_named = "hero wears the look `gown` and friend wears the look `coat` in s02"
    if len(checks(asked_pair)) != 1 or both_named not in asked_pair.stdout or "hero_gown_full.png, friend_coat_full.png" not in asked_pair.stdout \
            or told_pair.returncode != 0 or checks(told_pair) or checks(settled) or "wears the look" in pair_val.stdout:
        notes.append(f"two people in other looks in one first frame: asked {' | '.join(checks(asked_pair))[:260]} | after one --fits (exit "
                     f"{told_pair.returncode}): {' | '.join(checks(told_pair) + checks(settled))[:200]} | validate: {pair_val.stdout.strip()[-160:]}")
    # two things to look at in one frame - the segment before it was accepted with another ending, and the frame has no
    # picture of the look: one at a time, the ending first. --fits answers the question that was shown; the outfit is
    # asked next, and answered by a --fits of its own
    ending = json.loads(json.dumps(bare))
    ending["segments"][0].update({"status": "accepted_with_deviation", "accepted_deviations": ["he keeps one hand on the window frame"],
                                  "observed_end_state": "Hero stands at the window with one hand on the frame, his back to the door.",
                                  "accepted_take": {"path": str(take_clip(root, "s01", "s01_1002")), "accepted_at": round(time.time(), 1)}})
    ending["segments"][1].update({"continuity": "@observed", "first_frame": "bible/first_s02_e.png"})
    shutil.copyfile(root / "bible/first_s03.png", root / "bible/first_s02_e.png")
    os.utime(root / "bible/first_s02_e.png", (time.time() - 86400, time.time() - 86400))       # made the day before that acceptance
    write(ending, root / "episodes/ep02_ending.json")
    turn = [run(plan_py + ["episodes/ep02_ending.json", "--out", "bible/plan_ending.md"] + more, root)
            for more in ([], ["--fits", "bible/first_s02_e.png"], ["--fits", "bible/first_s02_e.png"])]
    try:
        kept_ = json.loads(record_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        kept_ = {}
    if len(checks(turn[0])) != 1 or "is older than the accepted take of s01" not in turn[0].stdout \
            or len(checks(turn[1])) != 1 or why not in turn[1].stdout or turn[1].returncode != 0 \
            or checks(turn[2]) or turn[2].returncode != 0 \
            or "bible/first_s02_e.png" not in (kept_.get("fits") or {}) or "bible/first_s02_e.png" not in (kept_.get("fits_look") or {}):
        notes.append(f"a first frame with two questions (the ending, then the outfit): first {' | '.join(checks(turn[0]))[:160]} || after "
                     f"one --fits {' | '.join(checks(turn[1]))[:200] or 'nothing asked'} || after the second "
                     f"{' | '.join(checks(turn[2]))[:120] or 'nothing asked'}")
    # a `wardrobe` written as a string is that one error line for the validator, and no script that reads the storyboard
    # stops with a traceback (last in this case: plan_stills.py writes the prompt files all these storyboards share)
    # - and the same for a list where the name of the look belongs ({"hero": ["gown"]})
    for slip in ("string", "list"):
        for tool, args in (("build_prompts.py", ["--out", f"prompts/ep02_{slip}", "--allow-planned"]),
                           ("plan_stills.py", ["--out", f"bible/plan_{slip}.md"]), ("project_status.py", [])):
            r = run([py, str(HERE / tool), f"episodes/ep02_{slip}.json", *args], root)
            if "Traceback" in r.stderr + r.stdout:
                notes.append(f"{tool} on a wardrobe that is a {slip}: {r.stderr.strip()[-200:]}")
    return notes


def case_picks_into_the_edit(root: Path) -> list[str]:
    """Every segment has its second pass and there is no edit list yet. The overview names one --pick per segment - and
    one command that carries them all, because each of them run alone ends with exit code 2 (the other segment has no
    clip yet), which reads like a failure to someone who copied the first line."""
    py, notes = sys.executable, []
    ep = json.loads((root / "episodes/ep01.json").read_text(encoding="utf-8"))
    for d in ("edit", "subs", "final"):
        shutil.rmtree(root / d)
    picks = []
    for seg in ep["segments"]:
        acc = seg["accepted_take"]
        folder = root / "takes/ep01" / seg["id"] / f"{seg['id']}_refine_{acc['seed']}"
        folder.mkdir()
        shutil.copyfile(root / acc["path"], folder / "refined.mp4")
        (folder / "run.json").write_text(json.dumps({"status": "success", "seed": acc.get("seed"), "segment": seg["id"], "second_pass": True,
                                                     "inputs_sha": acc.get("inputs_sha"),
                                                     "files": [str((folder / "refined.mp4").relative_to(root))]}), encoding="utf-8")
        picks += ["--pick", f"{seg['id']}={(folder / 'refined.mp4').relative_to(root)}"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
    mk = [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--selects", "selects/ep01", "--out", "edit/ep01.edl.json"]
    seen = run(status, root)
    both = next((ln for ln in seen.stdout.splitlines() if "in one command" in ln), "")
    then = next((ln for ln in seen.stdout.splitlines() if ln.strip().startswith("then ")), "")
    if "all 2 segment(s) that wait for it in one command:" not in both or any(x not in both for x in picks[1::2]) \
            or seen.stdout.count("put it into the edit:") != 2 or "retime_subtitles.py" not in then or "make_edl.py" in then:
        notes.append(f"the overview with every second pass made and no edit list: {both[:300]} | {then[:200]} | {seen.stdout.strip()[-200:]}")
    alone = run(mk + picks[:2], root)
    held = [s["id"] for s in json.loads((root / "edit/ep01.edl.json").read_text(encoding="utf-8"))["segments"]] \
        if (root / "edit/ep01.edl.json").is_file() else []
    if alone.returncode != 2 or held != ["s01"] or "was written with the 1 segment(s) that have a clip" not in (alone.stderr + alone.stdout) \
            or "Exit code 2 until every segment has a clip" not in (alone.stderr + alone.stdout):
        notes.append(f"one --pick alone: exit {alone.returncode}, the edit list holds {held}: {(alone.stderr.strip() or alone.stdout.strip())[-300:]}")
    shutil.rmtree(root / "edit")
    whole = run(mk + picks, root)
    held = [s["id"] for s in json.loads((root / "edit/ep01.edl.json").read_text(encoding="utf-8"))["segments"]] \
        if (root / "edit/ep01.edl.json").is_file() else []
    if whole.returncode != 0 or held != ["s01", "s02"] or "MISSING" in whole.stdout + whole.stderr:
        notes.append(f"the one command with both picks: exit {whole.returncode}, the edit list holds {held}: "
                     f"{(whole.stderr.strip() or whole.stdout.strip())[-300:]}")
    # the film mixed while the line times belonged to another cut (an out frame moved after the subtitles were timed):
    # the mix says so, its report remembers it, and the overview goes on saying it until the film is mixed again -
    # also once the lines have been timed again, when only the film is still the old one
    edl_path = root / "edit/ep01.edl.json"
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"]
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--out", "final/ep01.mp4", "--ass", "subs/ep01.ass", "--preset", "ultrafast"]

    def film_line() -> str:
        return next((ln for ln in run(status, root).stdout.splitlines() if ln.strip().startswith("mix ")), "")

    def flagged():
        try:
            return json.loads((root / "final/ep01.mix.report.json").read_text(encoding="utf-8")).get("subtitles_stale")
        except (OSError, ValueError):
            return "no report"
    timed = run(sub, root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][0]["out_frame"] -= 6                             # the cut moves; the subtitles are not timed again
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    early = run(mix, root)
    said_early, flag_early = film_line(), flagged()
    run(sub, root)
    said_timed = film_line()
    again = run(mix, root)
    said_again, flag_again = film_line(), flagged()
    if timed.returncode != 0 or early.returncode != 0 or "the cut changed after the lines were timed" not in early.stdout \
            or flag_early is not True or "was mixed while the line times belonged to another cut" not in said_early \
            or "run retime_subtitles.py, then mix_episode.py again" not in said_early \
            or "the lines are timed for this cut now, so run mix_episode.py again" not in said_timed \
            or again.returncode != 0 or flag_again or "belongs to this cut" not in said_again or "!!" in said_again:
        notes.append(f"a film mixed with the subtitles of another cut: mix exits {early.returncode} {again.returncode}, the report says "
                     f"{flag_early} then {flag_again}: {early.stdout.strip()[-200:]} | {said_early[:260]} | after timing again: "
                     f"{said_timed[:260]} | after mixing again: {said_again[:200]}")
    return notes


def case_words_on_screen(root: Path) -> list[str]:
    """A line changed after its take was accepted. The clip goes on speaking the old words: changed in the storyboard
    alone, the change is not in the film at all; once the edit-list entry is rebuilt, the subtitle shows words nobody
    says. Every step says which of the two it is, and the mix of the second ends with exit code 4 until it is settled."""
    py, notes = sys.executable, []
    board, edl_path = root / "episodes/ep01.json", root / "edit/ep01.edl.json"
    clip = str(take_clip(root, "s02", "s02_1001"))
    mk = [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out", "edit/ep01.edl.json"]
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"]
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--out", "final/ep01.mp4", "--preset", "ultrafast"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
    obs = [py, str(HERE / "observe_take.py"), "--episode", "episodes/ep01.json", "--segment", "s02", "--out", "qc/observe"]

    def line(text: str) -> None:
        ep = json.loads(board.read_text(encoding="utf-8"))
        ep["segments"][1]["shots"][0]["dialogue"][0]["text"] = text
        board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")

    def shown() -> str:
        return json.loads(edl_path.read_text(encoding="utf-8"))["segments"][1]["lines"][0]["text"]

    def confirmed():
        return json.loads(board.read_text(encoding="utf-8"))["segments"][1]["accepted_take"].get("lines")
    # the film on disk has its subtitles burned in: a mix command without --ass is told what it would drop
    with_subs, bare = run(mix + ["--ass", "subs/ep01.ass", "--dry-run"], root), run(mix + ["--dry-run"], root)
    if "had its subtitles burned in" in with_subs.stdout or "had its subtitles burned in (subs/ep01.ass)" not in bare.stdout \
            or "add: --ass subs/ep01.ass" not in bare.stdout or "words" in with_subs.stdout:
        notes.append(f"a mix without the --ass of the film it replaces: {bare.stdout.strip()[-300:]} | {with_subs.stdout.strip()[-200:]}")
    # 1. the storyboard alone: the entry keeps the words the clip speaks, and every step says the change is not in the film
    line("现在出发")
    kept, timed, dry = run(mk, root), run(sub, root), run(mix + ["--ass", "subs/ep01.ass", "--dry-run"], root)
    built, seen = run([py, str(HERE / "build_prompts.py"), "episodes/ep01.json", "--out", "prompts/ep01"], root), run(status, root)
    still = 'the storyboard\'s line reads "现在出发" now; this entry was built before that and its subtitle still shows "开始吧"'
    if shown() != "开始吧" or "in the take: 开始吧 - in the storyboard now: 现在出发" not in kept.stdout \
            or any(still not in r.stdout for r in (timed, dry)) or timed.returncode != 0 or dry.returncode != 0 \
            or "words nobody says" in timed.stdout + dry.stdout or "LINES - s02:" not in built.stdout \
            or "a `!!` line above waits for a decision: s02" not in seen.stdout:
        notes.append(f"the line changed in the storyboard alone: subtitle {shown()!r}: {kept.stdout.strip()[-200:]} | {timed.stdout.strip()[-200:]} | "
                     f"{dry.stdout.strip()[-200:]} | {built.stdout.strip()[-160:]} | {seen.stdout.strip()[-160:]}")
    # 2. the entry rebuilt: the subtitle now shows the new words, the clip does not speak them
    rebuilt, timed = run(mk + ["--pick", f"s02={clip}"], root), run(sub, root)
    film = run(mix + ["--ass", "subs/ep01.ass"], root)
    try:
        rep = json.loads((root / "final/ep01.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    rough, seen = run(mix[:4] + ["final/ep01_rough.mp4"] + mix[5:] + ["--ass", "subs/ep01.ass", "--rough-cut"], root), run(status, root)
    if shown() != "现在出发" or "its subtitle shows words the clip was not made to speak" not in rebuilt.stdout \
            or "the film would show words nobody says" not in timed.stdout or film.returncode != 4 \
            or "exit code 4" not in film.stdout or rep.get("lines_not_spoken") != 1 or not (root / "final/ep01.mp4").is_file() \
            or rough.returncode != 0 or "as it stands the film shows words the clip does not speak" not in seen.stdout \
            or "!! with a subtitle that shows words the clip does not speak" not in seen.stdout:
        notes.append(f"the entry rebuilt with the new line: subtitle {shown()!r}, mix exit {film.returncode} (--rough-cut: {rough.returncode}), "
                     f"report {rep.get('lines_not_spoken')}: {rebuilt.stdout.strip()[-200:]} | {timed.stdout.strip()[-200:]} | "
                     f"{(film.stderr.strip() or film.stdout.strip())[-200:]} | {seen.stdout.strip()[-200:]}")
    # 3. the clip does speak the new words (the storyboard was corrected to what was said): recorded for the accepted
    #    clip only, and then nothing asks any more
    wrong = run(obs + [str(take_clip(root, "s01", "s01_1001")), "--lines-ok"], root)
    before = confirmed()
    right = run(obs + [clip, "--lines-ok"], root)
    dry, seen = run(mix + ["--ass", "subs/ep01.ass", "--dry-run"], root), run(status, root)
    if wrong.returncode != 1 or "Nothing was written" not in (wrong.stderr + wrong.stdout) or before is not None \
            or right.returncode != 0 or confirmed() != ["现在出发"] or "words nobody says" in dry.stdout \
            or "waits for a decision" in seen.stdout or "2 of 2 segment(s) need nothing more" not in seen.stdout:
        notes.append(f"--lines-ok: exits {wrong.returncode} {right.returncode}, recorded {before} -> {confirmed()}: "
                     f"{(wrong.stderr.strip() or wrong.stdout.strip())[-160:]} | {dry.stdout.strip()[-200:]} | {seen.stdout.strip()[-160:]}")
    # 4. another spelling of the same words is a note; words written into the edit list by hand are named as such
    line("现在出发！")
    respelt = run(mk, root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][1]["lines"][0]["text"] = "随便写的"
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    by_hand = run(sub, root)
    # ... and an entry that still shows the words of the take's prompt, after the clip was confirmed to say others
    edl["segments"][1]["lines"][0]["text"] = "开始吧"
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    as_prompted = run(sub, root)
    if "WARN" in respelt.stdout or "the same words by sound" not in respelt.stdout \
            or "it was changed in the edit list" not in by_hand.stdout or by_hand.stdout.count("WARN") != 1 \
            or "the words of the take's prompt" not in as_prompted.stdout or "this entry was built before that" not in as_prompted.stdout:
        notes.append(f"another spelling / a subtitle written by hand / the prompt's words after --lines-ok: "
                     f"{respelt.stdout.strip()[-240:]} | {by_hand.stdout.strip()[-300:]} | {as_prompted.stdout.strip()[-300:]}")

    def spoken(now: list, heard: list) -> None:      # the storyboard's lines of s02, and what its clip was heard to say
        ep = json.loads(board.read_text(encoding="utf-8"))
        ep["segments"][1]["shots"][0]["dialogue"] = [{"speaker": "hero", "language": "Chinese", "text": x} for x in now]
        ep["segments"][1]["accepted_take"]["lines"] = heard
        board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    # 5. a line taken OUT of the storyboard after the take: the clip says a sentence more than the storyboard has. That is
    #    said - but every subtitle that is left is spoken by the clip, so the rebuilt entry is not one "whose subtitle shows
    #    words the clip was not made to speak", and nothing announces exit code 4
    spoken(["你别走了"], ["你别走了", "我们回头再说"])
    fewer = run(mk + ["--pick", f"s02={clip}"], root)
    if "in the take: 我们回头再说" not in fewer.stdout or "its subtitle shows words the clip was not made to speak" in fewer.stdout \
            or "exit code 4" in fewer.stdout:
        notes.append(f"a line taken out of the storyboard after the take, the entry rebuilt: {fewer.stdout.strip()[-400:]}")
    # 6. two lines changed after the take, the SECOND spoken again by the user: the recording stands for the line in its
    #    place. The line still open is the first - named with its own words in the take, not with the other line's
    (root / "audio").mkdir(exist_ok=True)
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=1250:sample_rate=48000:duration=0.9", "-af", "volume=0.5",
         "audio/again.wav"], root)
    spoken(["你别走了", "我们明天再说"], ["你先走吧", "我们回头再说"])
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][1]["lines"] = [
        {"speaker": "hero", "name": "Hero", "text": "你别走了", "shot": 1, "start": 0.5, "end": 1.2},
        {"speaker": "hero", "name": "Hero", "text": "我们明天再说", "shot": 1, "start": 1.5, "end": 2.6, "audio": "audio/again.wav"}]
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    one_open, seen = run(mk, root), run(status, root)
    pair = "in the take: 你先走吧 - in the storyboard now: 你别走了"
    if pair not in one_open.stdout or pair not in seen.stdout or "我们回头再说" in one_open.stdout + seen.stdout:
        notes.append(f"two changed lines, the second with its own recording: make_edl.py {one_open.stdout.strip()[-300:]} | overview "
                     f"{next((ln.strip()[:200] for ln in seen.stdout.splitlines() if 'in the take' in ln), seen.stdout.strip()[-200:])}")
    return notes


def case_prompt_edited_by_hand(root: Path, url: str) -> list[str]:
    """Somebody changes a prompt file after it was built. The next build must not put the storyboard's text over it
    unasked, everything that reads the file says that it is not what the storyboard gives, and the take made from it
    keeps a note of that. A file that was only saved again (other line ends, a byte-order mark, another indentation)
    is not an edit, and neither is a file an earlier version of the builder wrote."""
    py, notes = sys.executable, []
    flow = HERE.parent / "assets" / "workflows" / "h3_ref2va_sage.api.json"
    build = [py, str(HERE / "build_prompts.py"), "episodes/ep01.json", "--out", "prompts/ep01"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
    board, txt, media = root / "episodes/ep01.json", root / "prompts/ep01/s02.txt", root / "prompts/ep01/s02.media.json"
    hand = "Hero keeps one hand on the window frame."

    def s02_line(r) -> str:
        return next((ln for ln in r.stdout.splitlines() if ln.startswith("s02:")), r.stdout.strip()[-200:])

    def s02_part(r) -> str:                           # what the overview says about the second segment, and nothing after it
        lines = r.stdout.split("\ns02  ")[-1].splitlines() if "\ns02  " in r.stdout else []
        return "\n".join(lines[:1] + [ln for ln in lines[1:] if ln.startswith("     ")][:12]) if lines else r.stdout.strip()[-300:]

    # the second segment is not accepted any more: the builder writes it on every run
    ep = json.loads(board.read_text(encoding="utf-8"))
    for key in ("status", "accepted_take", "observed_end_state", "observation_confidence"):
        ep["segments"][1].pop(key, None)
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    first = run(build, root)
    built_text = txt.read_text(encoding="utf-8")
    if first.returncode != 0 or "NOT WRITTEN" in first.stdout or not json.loads(media.read_text(encoding="utf-8")).get("built_sha"):
        notes.append(f"the build before any edit: exit {first.returncode}: {s02_line(first)[:200]}")
    # saved again by an editor that changes line ends, leaves spaces at the ends of lines, adds an empty line at the end
    # and puts a byte-order mark in front: no word differs
    txt.write_bytes(b"\xef\xbb\xbf" + (built_text.rstrip("\n").replace("\n", "  \r\n") + "\r\n\r\n").encode("utf-8"))
    spec = json.loads(media.read_text(encoding="utf-8"))
    media.write_bytes(b"\xef\xbb\xbf" + json.dumps(spec, ensure_ascii=False, indent=4, sort_keys=True).encode("utf-8"))
    # ... and they ask for the same film. Every script reads them (the byte-order mark in front of the media list too);
    # the overview does not call the prompt out of date; the draft made before the files were saved again is not a draft
    # of an earlier prompt, and neither is one made FROM the saved file once the build has written it back in its own
    # layout - a take is compared with the prompt by the words of the text kept beside it
    as_saved = run(status, root)
    linted = run([py, str(HERE / "lint_prompt.py"), "prompts/ep01/s02.txt"], root)
    from_saved = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s02", 1003, url, "s02_r")], root)
    resaved = run(build, root)
    as_built = run(status, root)
    looked = run([py, str(HERE / "observe_take.py"), str(take_clip(root, "s02", "s02_r_1003")), "--episode", "episodes/ep01.json",
                  "--segment", "s02"], root)
    if resaved.returncode != 0 or "NOT WRITTEN" in resaved.stdout or "[unchanged]" not in s02_line(resaved) \
            or txt.read_bytes().startswith(b"\xef\xbb\xbf"):
        notes.append(f"files only saved again were taken for edited ones: exit {resaved.returncode}: {s02_line(resaved)[:240]}")
    if "cannot be read" in s02_part(as_saved) or "not valid JSON" in linted.stdout + linted.stderr or from_saved.returncode != 0:
        notes.append(f"a media.json saved with a byte-order mark: overview {s02_part(as_saved)[:200]} | lint "
                     f"{(linted.stderr.strip() or linted.stdout.strip())[-120:]} | draft exit {from_saved.returncode}: "
                     f"{(from_saved.stderr.strip() or from_saved.stdout.strip())[-160:]}")
    if "out of date" in s02_part(as_saved) or "made from an earlier prompt" in s02_part(as_saved):
        notes.append(f"the overview on a prompt file that was only saved again: {s02_part(as_saved)[:400]}")
    if "EARLIER prompt" in s02_line(resaved) or "made from an earlier prompt" in s02_part(as_built) or "OUT OF DATE" in looked.stdout \
            or looked.returncode != 0:
        notes.append(f"a draft made from the saved file, after the build wrote the file back: build {s02_line(resaved)[:260]} | overview "
                     f"{s02_part(as_built)[:200]} | observe_take.py (exit {looked.returncode}): {looked.stdout.strip()[-200:]}")
    # a sentence written into the prompt file by hand
    txt.write_text(built_text.rstrip("\n") + "\n" + hand + "\n", encoding="utf-8")
    kept = run(build, root)
    if kept.returncode != 0 or "s02: NOT WRITTEN" not in kept.stdout or f'the file adds "{hand}"' not in kept.stdout \
            or "EDITED BY HAND, left as they are: s02" not in kept.stdout or "--only s02 --discard-edits" not in kept.stdout \
            or hand not in txt.read_text(encoding="utf-8"):
        notes.append(f"the build after a hand edit: exit {kept.returncode}, the sentence still in the file "
                     f"{hand in txt.read_text(encoding='utf-8')}: {kept.stdout.strip()[-360:]}")
    seen = run(status, root)
    if "s02.txt edited by hand after the build" not in seen.stdout or "next       build the prompts" in seen.stdout.split("s02  ")[-1]:
        notes.append(f"the overview with a hand-edited prompt: {seen.stdout.strip()[-400:]}")
    # the draft made from it says so before it is queued, and its folder keeps the text and a note
    shown = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s02", 1001, url, "s02_h"), "--dry-run"], root)
    made = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s02", 1001, url, "s02_h")], root)
    folder = root / "takes/ep01/s02/s02_h_1001"
    try:
        record_ = json.loads((folder / "media.json").read_text(encoding="utf-8"))
        text_there = hand in (folder / "prompt.txt").read_text(encoding="utf-8")
    except (OSError, json.JSONDecodeError):
        record_, text_there = {}, False
    if "s02.txt was edited by hand" not in shown.stdout or made.returncode != 0 or record_.get("edited_by_hand") != ["s02.txt"] \
            or "built_sha" in record_ or not text_there:
        notes.append(f"the draft from a hand-edited prompt: exit {made.returncode}, record {record_.get('edited_by_hand')}, "
                     f"fingerprint kept {'built_sha' in record_}, text beside it {text_there}: {shown.stdout.strip()[-240:]}")
    # the storyboard is changed as well: two versions, each without the other's change - that is not a finished build
    ep = json.loads(board.read_text(encoding="utf-8"))
    ep["segments"][1]["shots"][0]["action"] = "Hero turns from the window toward the door, takes one step and speaks one calm sentence."
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    both = run(build, root)
    stuck = run(status, root)
    now_text = txt.read_text(encoding="utf-8")
    if both.returncode != 1 or "THE STORYBOARD HAS CHANGED SINCE THAT BUILD AS WELL" not in both.stdout or "NOT BUILT" not in both.stdout \
            or hand not in now_text or "takes one step" in now_text \
            or "the storyboard has changed since as well" not in stuck.stdout or "fix what stops the build" not in stuck.stdout:
        notes.append(f"a hand edit and a changed storyboard: exit {both.returncode}: {both.stdout.strip()[-300:]} | {stuck.stdout.strip()[-200:]}")
    # asked for, the storyboard's text replaces the file - and what went with it is listed
    dropped = run(build + ["--only", "s02", "--discard-edits"], root)
    again = run(build, root)
    now_text = txt.read_text(encoding="utf-8")
    if dropped.returncode != 0 or "replaced: s02.txt had been edited by hand" not in dropped.stdout \
            or f'dropped - the file adds "{hand}"' not in dropped.stdout or hand in now_text or "takes one step" not in now_text \
            or again.returncode != 0 or "[unchanged]" not in s02_line(again) or "NOT WRITTEN" in again.stdout:
        notes.append(f"--discard-edits: exit {dropped.returncode}: {dropped.stdout.strip()[-300:]} | then {s02_line(again)[:160]}")
    # the edit is written where the tool asks for it - into the storyboard - while the file still carries it by hand: the
    # two say the same now. The overview sends to a plain build (not to "fix what stops the build"), and that build takes
    # the file back as its own, although the words it counts per shot are new
    txt.write_text(txt.read_text(encoding="utf-8").replace("takes one step", "takes one slow step"), encoding="utf-8")
    ep = json.loads(board.read_text(encoding="utf-8"))
    ep["segments"][1]["shots"][0]["action"] = ep["segments"][1]["shots"][0]["action"].replace("takes one step", "takes one slow step")
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    agreed, taken, settled = run(status, root), run(build, root), run(status, root)
    if "the hand edit is in the storyboard now" not in s02_part(agreed) or "next       build the prompts" not in s02_part(agreed) \
            or taken.returncode != 0 or "NOT WRITTEN" in taken.stdout or "[unchanged]" not in s02_line(taken) \
            or "takes one slow step" not in txt.read_text(encoding="utf-8") or "edited by hand" in s02_part(settled) \
            or "hand edit" in s02_part(settled):
        notes.append(f"a hand edit that was written into the storyboard as well: overview {s02_part(agreed)[:300]} | build (exit "
                     f"{taken.returncode}) {s02_line(taken)[:200]} | then {s02_part(settled)[:160]}")
    # the media list is guarded the same way - also when the tool that changed it put a byte-order mark in front (Windows
    # PowerShell 5 writes UTF-8 like that): it is an edited file, not an unreadable one, and the drafts made from the
    # earlier prompts are still called that
    spec = json.loads(media.read_text(encoding="utf-8"))
    spec["frames"] = 90
    media.write_bytes(b"\xef\xbb\xbf" + json.dumps(spec, ensure_ascii=False, indent=1).encode("utf-8"))
    marked = run(status, root)
    listed = run(build, root)
    if "s02: NOT WRITTEN" not in listed.stdout or "s02.media.json differs in: frames" not in listed.stdout \
            or json.loads(media.read_text(encoding="utf-8-sig")).get("frames") != 90:
        notes.append(f"a hand-edited media.json: {listed.stdout.strip()[-300:]}")
    if "s02.media.json edited by hand" not in s02_part(marked) or "s02_h_1001" not in s02_part(marked) \
            or "made from an earlier prompt" not in s02_part(marked):
        notes.append(f"a hand-edited media.json with a byte-order mark, and the drafts of the earlier prompts: {s02_part(marked)[:500]}")
    run(build + ["--only", "s02", "--discard-edits"], root)
    # files an earlier version of the builder wrote carry no fingerprint: they are written as before, not held back
    spec = json.loads(media.read_text(encoding="utf-8"))
    media.write_text(json.dumps({k: v for k, v in spec.items() if k not in ("built_sha", "built_spec_sha")}, ensure_ascii=False, indent=1),
                     encoding="utf-8")
    txt.write_text(txt.read_text(encoding="utf-8").rstrip("\n") + "\n" + hand + "\n", encoding="utf-8")
    older = run(build, root)
    if older.returncode != 0 or "NOT WRITTEN" in older.stdout or hand in txt.read_text(encoding="utf-8") \
            or not json.loads(media.read_text(encoding="utf-8")).get("built_sha"):
        notes.append(f"files of an earlier version: exit {older.returncode}: {s02_line(older)[:240]}")
    # an accepted segment is not rebuilt unless it is named; named, its hand-edited file is left alone all the same - and
    # the overview says that the file was edited, not that it was built again
    first = root / "prompts/ep01/s01.txt"
    first.write_text(first.read_text(encoding="utf-8").rstrip("\n") + "\n" + hand + "\n", encoding="utf-8")
    quiet, asked, told = run(build, root), run(build + ["--only", "s01"], root), run(status, root)
    if hand not in first.read_text(encoding="utf-8") or "kept as they are: s01" not in quiet.stdout \
            or "s01: NOT WRITTEN" not in asked.stdout or "s01.txt edited by hand after the take was accepted" not in told.stdout \
            or "built again after the take was accepted" in told.stdout or "make drafts from the edited prompt" not in told.stdout \
            or "--only s01 --discard-edits" not in told.stdout:
        notes.append(f"a hand edit in an accepted segment: {asked.stdout.strip()[:160]} | {told.stdout.strip()[:500]}")
    # the storyboard names another picture for the scene and no word of the prompt changes: the prompt is out of date all
    # the same - the build would send another file - and the build says which file the earlier takes were made without
    (root / "bible/room_b.png").write_bytes((root / "bible/room.png").read_bytes() + b"\n")
    ep = json.loads(board.read_text(encoding="utf-8"))
    ep["scenes"][0]["reference_images"] = ["bible/room_b.png"]
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    swapped, rebuilt, after = run(status, root), run(build, root), run(status, root)
    if "other reference files" not in s02_part(swapped) or "next       build the prompts" not in s02_part(swapped) \
            or "[unchanged]" not in s02_line(rebuilt) or "room_b.png was added since" not in s02_line(rebuilt) \
            or "other reference files" in s02_part(after):
        notes.append(f"another reference picture and the same text: overview {s02_part(swapped)[:260]} | build {s02_line(rebuilt)[:420]} | "
                     f"then {s02_part(after)[:160]}")
    return notes


def case_changed_after_acceptance(root: Path, url: str) -> list[str]:
    """Two things done to an episode whose takes are accepted: another clip chosen for the first segment, and a line
    of the second one changed. Each leaves the neighbour or the take to be looked at again, and says so until it is."""
    py, notes = sys.executable, []
    flow = HERE.parent / "assets" / "workflows" / "h3_ref2va_sage.api.json"
    obs = [py, str(HERE / "observe_take.py"), "--episode", "episodes/ep01.json", "--out", "qc/observe"]
    val = [py, str(HERE / "validate_episode.py"), "episodes/ep01.json"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
    board = root / "episodes/ep01.json"

    def seg(sid: str) -> dict:
        return next(s for s in json.loads(board.read_text(encoding="utf-8"))["segments"] if s["id"] == sid)
    quiet = run(val, root)
    # the other draft of s01 is chosen after all; it ends the way the plan says, so the words s02 opens from are the same
    swapped = run(obs + [str(take_clip(root, "s01", "s01_1001")), "--segment", "s01", "--as-planned"], root)
    warned, seen = run(val, root), run(status, root)
    if "accepted beside another clip" in quiet.stdout or swapped.returncode != 0 \
            or "CHECK THE CUT: s02 is already accepted, and it was accepted beside another clip of s01" not in swapped.stdout \
            or "segment s02: it was accepted beside another clip of s01" not in warned.stdout \
            or "look at the cut" not in seen.stdout:
        notes.append(f"another clip for s01: exit {swapped.returncode}: {swapped.stdout.strip()[-240:]} | {warned.stdout.strip()[-240:]} | "
                     f"{seen.stdout.strip()[-200:]}")
    again = run(obs + [str(take_clip(root, "s02", "s02_1001")), "--segment", "s02", "--as-planned"], root)
    cleared, seen = run(val, root), run(status, root)
    if again.returncode != 0 or "accepted beside another clip" in cleared.stdout or "look at the cut" in seen.stdout \
            or seg("s02")["accepted_take"].get("follows_clip") != seg("s01")["accepted_take"].get("sha256"):
        notes.append(f"s02 confirmed beside the new clip: exit {again.returncode}: {cleared.stdout.strip()[-240:]} | {seen.stdout.strip()[-160:]}")
    # the line of s02 is changed: first the storyboard alone, then its prompt is built again
    ep = json.loads(board.read_text(encoding="utf-8"))
    ep["segments"][1]["shots"][0]["dialogue"][0]["text"] = "现在开始"
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    drifted = run(status, root)
    if "!!" not in drifted.stdout or "a `!!` line above waits for a decision: s02" not in drifted.stdout:
        notes.append(f"the line changed in the storyboard: {drifted.stdout.strip()[-300:]}")
    run([py, str(HERE / "build_prompts.py"), "episodes/ep01.json", "--out", "prompts/ep01", "--only", "s02"], root)
    rebuilt = run(status, root)
    if "built again after the take was accepted" not in rebuilt.stdout or "make drafts from the rebuilt prompt" not in rebuilt.stdout \
            or "--tag s02_b" not in rebuilt.stdout:
        notes.append(f"the prompt built again: {rebuilt.stdout.strip()[-400:]}")
    # the draft of the new line goes beside the accepted take, under its own tag - into the accepted take's folder it would
    # push that take aside
    over = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s02", 1001, url), "--dry-run"], root)
    beside = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s02", 1001, url, "s02_b"), "--dry-run"], root)
    if "WARNING: this folder holds the ACCEPTED take of s02" not in over.stdout or "--tag s02_b" not in over.stdout \
            or "WARNING" in beside.stdout or "will be queued" not in beside.stdout:
        notes.append(f"the draft of the new line: {over.stdout.strip()[-240:]} | {beside.stdout.strip()[-160:]}")
    # the old take kept on purpose: refused as it is, accepted with --stale-ok - and then it is no longer a prompt to redo
    old = str(take_clip(root, "s02", "s02_1001"))
    refused = run(obs + [old, "--segment", "s02", "--as-planned"], root)
    kept = run(obs + [old, "--segment", "s02", "--as-planned", "--stale-ok"], root)
    settled = run(status, root)
    if refused.returncode == 0 or "EARLIER version" not in (refused.stderr + refused.stdout) or kept.returncode != 0 \
            or not seg("s02")["accepted_take"].get("prompt_then") \
            or "not the prompt the accepted take was made from" not in settled.stdout \
            or "make drafts from the rebuilt prompt" in settled.stdout or "built again after the take was accepted" in settled.stdout:
        notes.append(f"the old take kept with --stale-ok: exits {refused.returncode} {kept.returncode}, prompt_then "
                     f"{seg('s02')['accepted_take'].get('prompt_then')}: {settled.stdout.strip()[-400:]}")
    # the other way: the line is changed once more and the segment is made again. The draft goes beside the accepted take,
    # the overview finds it, and once it is accepted the first take is still where it was and the edit is to be told
    ep = json.loads(board.read_text(encoding="utf-8"))
    ep["segments"][1]["shots"][0]["dialogue"][0]["text"] = "马上开始"
    board.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    run([py, str(HERE / "build_prompts.py"), "episodes/ep01.json", "--out", "prompts/ep01", "--only", "s02"], root)
    made = run([py, str(HERE / "comfy_submit.py"), *draft_args(flow, "s02", 1001, url, "s02_b")], root)
    found = run(status, root)
    fresh = take_clip(root, "s02", "s02_b_1001")
    taken = run(obs + [str(fresh), "--segment", "s02", "--as-planned"], root)
    after = run(status, root)
    first = root / old
    if made.returncode != 0 or "1 draft(s) were made from the rebuilt prompt (s02_b_1001)" not in found.stdout \
            or taken.returncode != 0 or Path(seg("s02")["accepted_take"]["path"]).parent.name != "s02_b_1001" \
            or not first.is_file() or any(x.name.startswith("_prev_") for x in first.parent.iterdir()) \
            or "accepted: s02_b_1001" not in after.stdout or "rebuilt prompt" in after.stdout \
            or "!! this is not the accepted take (s02_b_1001)" not in after.stdout:
        notes.append(f"the segment made again from the new line: exits {made.returncode} {taken.returncode}: {found.stdout.strip()[-300:]} | "
                     f"{after.stdout.strip()[-300:]}")
    # s01 accepted once more, this time with another ending: the hint names what confirms s02 beside it (--stale-ok with
    # the acceptance - --as-planned alone is refused, since that take opens from the earlier ending)
    ended = run(obs + [str(take_clip(root, "s01", "s01_1002")), "--segment", "s01", "--write", "Hero sits on the floor under the window.",
                       "--confidence", "high", "--deviation", "he sat down"], root)
    alone = run(obs + [str(fresh), "--segment", "s02", "--as-planned"], root)
    both = run(obs + [str(fresh), "--segment", "s02", "--as-planned", "--stale-ok"], root)
    if ended.returncode != 0 or "--stale-ok together with --as-planned" not in ended.stdout \
            or "without --stale-ok it is refused" not in ended.stdout or alone.returncode == 0 or both.returncode != 0:
        notes.append(f"another ending for s01: exit {ended.returncode}: {ended.stdout.strip()[-300:]} | s02 confirmed with --as-planned "
                     f"alone: exit {alone.returncode}, with --stale-ok: exit {both.returncode}: {(both.stderr.strip() or both.stdout.strip())[-160:]}")
    return notes


def picture_gap(a: str, b: str, t: float | None, area: str, cwd: Path) -> int:
    """The largest difference in brightness (0-255) between two pictures inside an area (an ffmpeg crop): the frames of
    two films at time `t`, or two stills (t None). -1 when it could not be measured. Text drawn into one of two
    otherwise equal pictures reads above 150, two encodes of the same picture below 10."""
    at = [] if t is None else ["-ss", f"{t:.3f}"]
    r = run(["ffmpeg", "-v", "error", *at, "-i", a, *at, "-i", b, "-filter_complex",
             f"[0:v]crop={area}[x];[1:v]crop={area}[y];[x][y]blend=all_mode=difference,signalstats,metadata=print:file=-",
             "-frames:v", "1", "-f", "null", "-"], cwd)
    m = re.search(r"lavfi\.signalstats\.YMAX=(\d+)", r.stdout)
    return int(m.group(1)) if m else -1


def case_titles(root: Path) -> list[str]:
    """A title over the opening, a line over the start of one segment, a card after the last one: they are part of the
    edit list, the mix draws them, and every step that reads the list knows them."""
    py, notes = sys.executable, []
    edl_path = root / "edit/ep01.edl.json"
    add = [py, str(HERE / "add_titles.py"), "edit/ep01.edl.json"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"]
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.ass", "--preset", "ultrafast", "--out"]
    before = json.loads(edl_path.read_text(encoding="utf-8"))
    fps = float(before.get("fps") or 24)
    frames = [int(s["out_frame"]) - int(s["in_frame"]) for s in before["segments"]]
    made = run(add + ["--title", "霜刃", "--sub", "第 1 集", "--caption", "s02", "三年后", "--end-card", "未完待续"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    card = edl["segments"][-1]
    kinds = [t.get("kind") for t in edl.get("titles") or []]
    if made.returncode != 0 or kinds != ["title", "caption", "card"] or [s["id"] for s in edl["segments"]] != ["s01", "s02", "card_end"] \
            or not isinstance(card.get("card"), dict) or not (root / str(card.get("video"))).is_file() \
            or int(card["out_frame"]) != int(round(2 * fps)) or card.get("src_size") != before["segments"][-1].get("src_size") \
            or "retime_subtitles.py" not in made.stdout:
        notes.append(f"a title, a caption and an end card: exit {made.returncode}, titles {kinds}, entries "
                     f"{[s['id'] for s in edl['segments']]}, the card {({k: card.get(k) for k in ('video', 'out_frame', 'src_size')})}: "
                     f"{(made.stderr.strip() or made.stdout.strip())[-260:]}")
    # the overview: the card is no segment, the titles have a line of their own, the lines are to be timed again
    seen = run(status, root).stdout
    line = next((ln for ln in seen.splitlines() if ln.strip().startswith("titles ")), "")
    if "3 text(s) on the picture, 1 card(s)" not in line or "2 of 2 segment(s) in" not in seen or "3 of 2" in seen \
            or "retime_subtitles.py" not in next((ln for ln in seen.splitlines() if ln.strip().startswith("next ")), ""):
        notes.append(f"the overview of a list with titles and a card: {line[:200]} | {seen.strip()[-300:]}")
    run(sub, root)
    film = run(mix + ["final/ep01.mp4"], root)
    plain = run(mix + ["final/ep01_plain.mp4", "--no-titles"], root)
    try:
        rep = json.loads((root / "final/ep01.mix.report.json").read_text(encoding="utf-8"))
        rep_plain = json.loads((root / "final/ep01_plain.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep, rep_plain = {}, {}
    s02_at = frames[0] / fps
    card_at = sum(frames) / fps
    gaps = {"title, top": picture_gap("final/ep01.mp4", "final/ep01_plain.mp4", 1.5, "iw:ih/3:0:0", root),
            "title, middle": picture_gap("final/ep01.mp4", "final/ep01_plain.mp4", 1.5, "iw:ih/3:0:ih/3", root),
            "no title yet": picture_gap("final/ep01.mp4", "final/ep01_plain.mp4", 0.2, "iw:ih:0:0", root),
            "caption, middle": picture_gap("final/ep01.mp4", "final/ep01_plain.mp4", s02_at + 0.8, "iw:ih/3:0:ih/3", root),
            "caption over": picture_gap("final/ep01.mp4", "final/ep01_plain.mp4", s02_at + 2.6, "iw:ih/3:0:ih/3", root),
            "card, middle": picture_gap("final/ep01.mp4", "final/ep01_plain.mp4", card_at + 1.0, "iw:ih/3:0:ih/3", root)}
    want_text = ("title, top", "caption, middle", "card, middle")
    if film.returncode != 0 or plain.returncode != 0 or rep.get("titles") != 3 or not rep.get("titles_signature") \
            or rep_plain.get("titles") != 0 or not rep_plain.get("titles_left_out") \
            or abs(float(rep.get("duration_s") or 0) - (sum(frames) / fps + 2.0)) > 0.05 \
            or any(gaps[k] < 100 for k in want_text) or any(gaps[k] > 40 or gaps[k] < 0 for k in gaps if k not in want_text) \
            or "titles: 3" not in film.stdout:
        notes.append(f"the film with titles against the same film without (--no-titles): exit {film.returncode} / {plain.returncode}, "
                     f"report titles {rep.get('titles')} / {rep_plain.get('titles')}, {rep.get('duration_s')} s, brightness differences {gaps}: "
                     f"{(film.stderr.strip() or film.stdout.strip())[-200:]}")
    seen = run(status, root).stdout
    bare = next((ln for ln in seen.splitlines() if ln.strip().startswith("also mixed") and "ep01_plain.mp4" in ln), "")
    if "final/ep01.mp4 belongs to this cut" not in seen or "belongs to this cut" not in bare:     # left out on purpose: not stale
        notes.append(f"the overview after the mix with titles: {next((ln for ln in seen.splitlines() if ln.strip().startswith('mix ')), '')[:260]}"
                     f" | the film mixed with --no-titles: {bare.strip()[:200] or 'not listed'}")
    # the same option again replaces what it made; another title text: the film no longer shows what the list holds
    again = run(add + ["--title", "霜刃 贰", "--sub", "第 1 集"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    seen = run(status, root).stdout
    if again.returncode != 0 or [t.get("text") for t in edl.get("titles") or [] if t.get("kind") == "title"] != ["霜刃 贰"] \
            or "it replaces" not in again.stdout or "was mixed with other titles than the edit list holds now" not in seen:
        notes.append(f"the title given again with another text: exit {again.returncode}, titles "
                     f"{[t.get('text') for t in edl.get('titles') or []]}: "
                     f"{next((ln for ln in seen.splitlines() if ln.strip().startswith('mix ')), '')[:260]} | {again.stdout.strip()[-160:]}")
    # the edit list built again: titles and the card stay where they were
    rebuilt = run([py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out", "edit/ep01.edl.json", "--overwrite"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    if rebuilt.returncode != 0 or [s["id"] for s in edl["segments"]] != ["s01", "s02", "card_end"] or len(edl.get("titles") or []) != 3:
        notes.append(f"the edit list built again (--overwrite): exit {rebuilt.returncode}, entries {[s['id'] for s in edl['segments']]}, "
                     f"{len(edl.get('titles') or [])} title(s): {(rebuilt.stderr.strip() or rebuilt.stdout.strip())[-240:]}")
    # a card that holds the last frame of the segment before it: said to be out of date once that segment's end moves
    frozen = run(add + ["--end-card", "未完待续", "--background", "freeze"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    held = (edl["segments"][-1].get("card") or {}).get("frame_of") or {}
    quiet = run(mix + ["final/ep01.mp4", "--dry-run"], root)
    edl["segments"][1]["out_frame"] = int(edl["segments"][1]["out_frame"]) - 6
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    loud = run(mix + ["final/ep01.mp4", "--dry-run"], root)
    seen = run(status, root).stdout
    said = "this card holds the last frame of s02 as that segment was"
    if frozen.returncode != 0 or held.get("frame") is None or not held.get("clip_sha") or said in quiet.stdout + quiet.stderr \
            or said not in loud.stdout + loud.stderr or said not in seen or "--background freeze" not in seen:
        notes.append(f"a frozen end card and a moved out point: exit {frozen.returncode}, frame_of {held}, warned before the move "
                     f"{said in quiet.stdout + quiet.stderr}, after it in the mix {said in loud.stdout + loud.stderr}, in the overview "
                     f"{said in seen}: {(frozen.stderr.strip() or frozen.stdout.strip())[-200:]}")
    # what cannot be placed is refused; nothing is written
    was = edl_path.read_bytes()
    nowhere = run(add + ["--caption", "s09", "多年以后"], root)
    last = run(add + ["--card-after", "s02", "三年后"], root)
    if nowhere.returncode != 1 or "s09" not in nowhere.stderr or last.returncode != 1 or "--end-card" not in last.stderr \
            or edl_path.read_bytes() != was:
        notes.append(f"a caption on a segment that is not there: exit {nowhere.returncode} ({nowhere.stderr.strip()[-120:]}); a card "
                     f"after the last segment: exit {last.returncode} ({last.stderr.strip()[-120:]}); the edit list "
                     f"{'as it was' if edl_path.read_bytes() == was else 'CHANGED'}")
    # a card between two segments moves everything after it; taking a card away takes its entry along
    between = run(add + ["--card-after", "s01", "三年后", "--seconds", "1.5"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    order = [s["id"] for s in edl["segments"]]
    listed = run(add + ["--list"], root).stdout
    number = next((ln.split()[0] for ln in listed.splitlines() if "card_after_s01" in ln and ln.split()[0].isdigit()), "")
    gone = run(add + ["--remove", number], root) if number else None
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    if between.returncode != 0 or order != ["s01", "card_after_s01", "s02", "card_end"] or gone is None or gone.returncode != 0 \
            or [s["id"] for s in edl["segments"]] != ["s01", "s02", "card_end"] \
            or any(t.get("at") == "card_after_s01" for t in edl.get("titles") or []):
        notes.append(f"a card after s01, then removed: exit {between.returncode}, entries {order}, its number in --list "
                     f"{number or 'not found'}, after --remove {[s['id'] for s in edl['segments']]}: "
                     f"{(between.stderr.strip() or between.stdout.strip())[-200:]}")
    # the exporters carry them: text on a track of its own in the editor draft, markers in the timeline
    run(sub, root)
    run(mix + ["final/ep01.mp4"], root)
    if importlib.util.find_spec("pyJianYingDraft"):
        (root / "drafts").mkdir(exist_ok=True)
        out = run([py, str(HERE / "export_capcut_draft.py"), "edit/ep01.edl.json", "--drafts", "drafts", "--report",
                   "final/ep01.mix.report.json", "--overwrite"], root)
        try:
            draft = json.loads((root / "drafts/ep01/draft_content.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            draft = {}
        tracks = {t.get("name"): t for t in draft.get("tracks") or []}
        n = len((tracks.get("titles") or {}).get("segments") or [])
        if out.returncode != 0 or n != 3 or "titles: 3 text(s) on a track of their own" not in out.stdout:
            notes.append(f"the titles in the editor draft: exit {out.returncode}, {n} text(s) on the `titles` track: "
                         f"{(out.stderr.strip() or out.stdout.strip())[-260:]}")
    if importlib.util.find_spec("opentimelineio"):
        out = run([py, str(HERE / "export_otio.py"), "edit/ep01.edl.json", "--out", "edit/ep01"], root)
        try:
            timeline = (root / "edit/ep01.otio").read_text(encoding="utf-8")
        except OSError:
            timeline = ""
        if out.returncode != 0 or "TITLE: 霜刃 贰 / 第 1 集" not in timeline or "CARD: 未完待续" not in timeline \
                or "3 yellow marker(s)" not in out.stdout:
            notes.append(f"the titles in the exported timeline: exit {out.returncode}: {(out.stderr.strip() or out.stdout.strip())[-260:]}")
    return notes


def case_free_cut(root: Path) -> list[str]:
    """A trailer: a second edit list cut by hand - some segments, in another order, one of them twice. It is made by an
    option, marked as a cut of its own, and never rebuilt from the storyboard."""
    py, notes = sys.executable, []
    cut_path = root / "edit/ep01_trailer.edl.json"
    mk = [py, str(HERE / "make_edl.py"), "episodes/ep01.json"]
    made = run(mk + ["--free-cut-from", "edit/ep01.edl.json", "--out", "edit/ep01_trailer.edl.json"], root)
    cut = json.loads(cut_path.read_text(encoding="utf-8")) if cut_path.is_file() else {}
    timed = [ln for s in cut.get("segments") or [] for ln in s.get("lines") or [] if ln.get("start") is not None]
    if made.returncode != 0 or cut.get("free_cut") is not True or cut.get("name") != "ep01_trailer" or timed or cut.get("subtitles") \
            or [s["id"] for s in cut.get("segments") or []] != ["s01", "s02"] or "a free cut named ep01_trailer" not in made.stdout:
        notes.append(f"--free-cut-from: exit {made.returncode}, free_cut {cut.get('free_cut')}, name {cut.get('name')}, "
                     f"{len(timed)} line(s) still timed: {(made.stderr.strip() or made.stdout.strip())[-260:]}")
        return notes
    # cut by hand: s02 alone, its second half first, then its first half (s01 is left out on purpose)
    s02 = cut["segments"][1]
    cut["segments"] = [dict(json.loads(json.dumps(s02)), in_frame=30, out_frame=66),
                       dict(json.loads(json.dumps(s02)), id="s02_b", segment="s02", in_frame=70, out_frame=94)]
    cut_path.write_text(json.dumps(cut, ensure_ascii=False, indent=1), encoding="utf-8")
    was = cut_path.read_bytes()
    # building it again is refused - with or without --overwrite -, and so is starting it over on top of the file
    refused = [run(mk + ["--out", "edit/ep01_trailer.edl.json"] + extra, root) for extra in ([], ["--overwrite"])]
    over = run(mk + ["--free-cut-from", "edit/ep01.edl.json", "--out", "edit/ep01_trailer.edl.json"], root)
    if any(r.returncode != 2 or "is a free cut" not in r.stderr for r in refused) or over.returncode != 1 \
            or "never built again" not in over.stderr or cut_path.read_bytes() != was:
        notes.append(f"building a free cut again: exit {[r.returncode for r in refused]} ({refused[0].stderr.strip()[-140:]}); "
                     f"--free-cut-from on top of it: exit {over.returncode}; the file "
                     f"{'as it was' if cut_path.read_bytes() == was else 'CHANGED'}")
        if cut_path.read_bytes() != was:                         # the cut made by hand is gone: nothing below can be read off it
            return notes
    # the lines: the one spoken inside the part an entry shows gets its time, the other entry has no subtitle
    (root / "units_trailer").mkdir(exist_ok=True)
    (root / "units_trailer/s02.units.json").write_text(json.dumps(
        [{"text": "开", "start": 0.3, "end": 0.6}, {"text": "始", "start": 0.6, "end": 0.9}, {"text": "吧", "start": 0.9, "end": 1.2}],
        ensure_ascii=False), encoding="utf-8")
    (root / "units_trailer/s02_b.units.json").write_text("[]", encoding="utf-8")
    sub = run([py, str(HERE / "retime_subtitles.py"), "edit/ep01_trailer.edl.json", "--out", "subs/ep01_trailer", "--aligner", "units",
               "--units-dir", "units_trailer"], root)
    cut = json.loads(cut_path.read_text(encoding="utf-8"))
    first, second = (s["lines"][0] for s in cut["segments"])
    srt = (root / "subs/ep01_trailer.srt").read_text(encoding="utf-8") if (root / "subs/ep01_trailer.srt").is_file() else ""
    if sub.returncode != 0 or first.get("start") is None or second.get("start") is not None or srt.count("-->") != 1 \
            or "is not spoken inside the part of the clip this entry shows" not in sub.stdout:
        notes.append(f"the lines of a free cut: exit {sub.returncode}, the first entry's line at {first.get('start')}, the second "
                     f"entry's at {second.get('start')}, {srt.count('-->')} cue(s): {(sub.stderr.strip() or sub.stdout.strip())[-260:]}")
    # the mix takes it as it is: a segment left out is no reason to stop, the entry without its line is not a warning
    film = run([py, str(HERE / "mix_episode.py"), "edit/ep01_trailer.edl.json", "--ass", "subs/ep01_trailer.ass", "--preset",
                "ultrafast", "--out", "final/ep01_trailer.mp4"], root)
    try:
        rep = json.loads((root / "final/ep01_trailer.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    if film.returncode != 0 or rep.get("total_frames") != 60 or "not in the film" in film.stdout + film.stderr \
            or "level matched on the whole take" in film.stdout + film.stderr:
        notes.append(f"the mix of a free cut: exit {film.returncode}, {rep.get('total_frames')} frames (60 were cut): "
                     f"{(film.stderr.strip() or film.stdout.strip())[-300:]}")
    seen = run([py, str(HERE / "project_status.py"), "episodes/ep01.json", "--edl", "edit/ep01_trailer.edl.json"], root).stdout
    if "edit/ep01_trailer.edl.json is a free cut: 2 entries (s02, s02_b)" not in seen or "timed for this cut" not in seen \
            or "final/ep01_trailer.mp4 belongs to this cut" not in seen or "lines without a time" in seen:
        notes.append(f"the overview of a free cut: {seen.strip()[-420:]}")
    # the segment the trailer leaves out is not open work, and make_edl.py - which never builds a free cut again - is
    # not proposed for it: a trailer could never reach "N of N" otherwise
    last = seen.strip().splitlines()[-1] if seen.strip() else ""
    score = next((ln for ln in seen.splitlines() if ln.strip().startswith("music")), "")
    if "not in this cut" not in seen or "put it into the edit" in seen or "open:" in last \
            or "2 of 2 segment(s) need nothing more" not in last \
            or "The cut is 2.5 s" not in score or "--out audio/ep01_trailer --tag score" not in score:
        notes.append(f"the overview of a free cut that leaves s01 out: s01 is "
                     f"{'named as not in this cut' if 'not in this cut' in seen else 'NOT named as left out'}, make_edl.py is "
                     f"{'PROPOSED' if 'put it into the edit' in seen else 'not proposed'}: {last[:200]!r}; the score for this "
                     f"cut (2.5 s, its own folder): {score.strip()[:160]!r}")
    # a recording on the line: laid where the line is spoken (the first entry); the entry that does not hold the line is
    # mixed without it - a note, not a refusal - and the editor draft counts that line apart from lines nobody timed
    (root / "audio").mkdir(exist_ok=True)
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=1250:sample_rate=48000:duration=0.6", "-af",
         "volume=0.5", "audio/trailer_line.wav"], root)
    cut = json.loads(cut_path.read_text(encoding="utf-8"))
    for s in cut["segments"]:
        s["lines"][0]["audio"] = "audio/trailer_line.wav"
    cut_path.write_text(json.dumps(cut, ensure_ascii=False, indent=1), encoding="utf-8")
    dub = run([py, str(HERE / "mix_episode.py"), "edit/ep01_trailer.edl.json", "--ass", "subs/ep01_trailer.ass", "--preset",
               "ultrafast", "--out", "final/ep01_trailer.mp4"], root)
    told = dub.stdout + dub.stderr
    if dub.returncode != 0 or "s02_b: the line" not in told or "is not spoken in the part of the clip this entry shows" not in told \
            or "is not laid here" not in told or "has a recording (audio/trailer_line.wav) but no time" in told:
        notes.append(f"a recorded line in a free cut, one entry of which does not hold the line: exit {dub.returncode}: "
                     f"{told.strip()[-300:]}")
    if importlib.util.find_spec("pyJianYingDraft"):
        (root / "drafts_trailer").mkdir(exist_ok=True)
        out = run([py, str(HERE / "export_capcut_draft.py"), "edit/ep01_trailer.edl.json", "--drafts", "drafts_trailer"], root)
        if out.returncode != 0 or "1 line(s) are not spoken in the part of the clip this cut shows" not in out.stdout \
                or "run retime_subtitles.py first" in out.stdout:
            notes.append(f"the editor draft of a free cut with a line that is cut away: exit {out.returncode}: "
                         f"{(out.stderr.strip() or out.stdout.strip())[-300:]}")
    # a line taken out of an entry by hand is the maker's choice in a free cut: a note, and no advice to run make_edl.py
    cut = json.loads(cut_path.read_text(encoding="utf-8"))
    cut["segments"][1]["lines"] = []
    cut_path.write_text(json.dumps(cut, ensure_ascii=False, indent=1), encoding="utf-8")
    bare = run([py, str(HERE / "retime_subtitles.py"), "edit/ep01_trailer.edl.json", "--out", "subs/ep01_trailer", "--aligner", "units",
                "--units-dir", "units_trailer"], root)
    about = [ln for ln in bare.stdout.splitlines() if "s02_b:" in ln and "the storyboard has" in ln]
    if bare.returncode != 0 or not about or not about[0].startswith("note") or "the maker's choice" not in about[0] \
            or "make_edl.py" in about[0]:
        notes.append(f"a line taken out of an entry of a free cut by hand: exit {bare.returncode}: "
                     f"{(about[0] if about else bare.stdout.strip())[-300:]}")
    # the episode's own list and film are untouched by all of it
    seen = run([py, str(HERE / "project_status.py"), "episodes/ep01.json"], root).stdout
    if "2 of 2 segment(s) in edit/ep01.edl.json" not in seen or "final/ep01.mp4 belongs to this cut" not in seen \
            or "also mixed" in seen:                             # the trailer is a film of ANOTHER edit list
        notes.append(f"the episode's own film beside the trailer: {seen.strip()[-300:]}")
    # a cut made by hand WITHOUT the mark - a copy, reordered, one segment twice - is not rebuilt silently either
    copy_path = root / "edit/ep01_recap.edl.json"
    base = json.loads((root / "edit/ep01.edl.json").read_text(encoding="utf-8"))
    a_, b_ = base["segments"]
    for name, segs, word in (("twice", [b_, a_, b_], "more than once"), ("order", [b_, a_], "--storyboard-order")):
        copy_path.write_text(json.dumps(dict(base, segments=segs), ensure_ascii=False, indent=1), encoding="utf-8")
        was = copy_path.read_bytes()
        r = run(mk + ["--out", "edit/ep01_recap.edl.json"], root)
        if r.returncode != 2 or word not in r.stderr or "free_cut" not in r.stderr or copy_path.read_bytes() != was:
            notes.append(f"a hand-made cut without the mark ({name}) built again: exit {r.returncode}, the file "
                         f"{'as it was' if copy_path.read_bytes() == was else 'CHANGED'}: {r.stderr.strip()[-200:]}")
    # ... and when the storyboard itself was reordered, the option that says so puts the entries in the new order
    r = run(mk + ["--out", "edit/ep01_recap.edl.json", "--storyboard-order"], root)
    held = [s["id"] for s in json.loads(copy_path.read_text(encoding="utf-8"))["segments"]]
    if r.returncode != 0 or held != ["s01", "s02"]:
        notes.append(f"--storyboard-order: exit {r.returncode}, entries {held}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
    return notes


def case_english(root: Path) -> list[str]:
    """English subtitles asked for when the film is finished: the text is written into the storyboard, the subtitles take
    it from there, the English alone gets files of its own, and a second film mixed with them is followed."""
    py, notes = sys.executable, []
    ep_path, edl_path = root / "episodes/ep01.json", root / "edit/ep01.edl.json"
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
    # --bilingual with no English anywhere: said, not silent
    none = run(sub + ["--bilingual"], root)
    if none.returncode != 0 or "no line of this edit list carries English text" not in none.stdout \
            or (root / "subs/ep01.en.srt").exists():
        notes.append(f"--bilingual without any English text: exit {none.returncode}: {(none.stderr.strip() or none.stdout.strip())[-260:]}")
    run(sub, root)                                               # the subtitles as the film has them burned in
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    for seg in ep["segments"]:
        for sh in seg.get("shots") or []:
            for d in sh.get("dialogue") or []:
                d["en"] = "Let us begin."
    ep_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    took = run(sub, root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    line = edl["segments"][1]["lines"][0]
    en_srt = (root / "subs/ep01.en.srt").read_text(encoding="utf-8") if (root / "subs/ep01.en.srt").is_file() else ""
    en_ass = (root / "subs/ep01.en.ass").read_text(encoding="utf-8-sig") if (root / "subs/ep01.en.ass").is_file() else ""
    zh_srt = (root / "subs/ep01.srt").read_text(encoding="utf-8")
    files = (edl.get("subtitles") or {}).get("files") or []
    if took.returncode != 0 or line.get("en") != "Let us begin." or "English text of 1 line(s) taken from the storyboard" not in took.stdout \
            or "Let us begin." not in en_srt or "开始吧" in en_srt or "Let us begin." not in en_ass or "开始吧" in en_ass \
            or "Let us begin." in zh_srt or files != ["subs/ep01.srt", "subs/ep01.ass", "subs/ep01.en.srt", "subs/ep01.en.ass"] \
            or "--ass subs/ep01.en.ass" not in took.stdout:
        notes.append(f"English text added to the storyboard of a finished episode: exit {took.returncode}, the entry's line "
                     f"{line.get('en')!r}, the record {files}, the English .srt {en_srt[:80]!r}: "
                     f"{(took.stderr.strip() or took.stdout.strip())[-300:]}")
    seen = run(status, root).stdout
    if "final/ep01.mp4 belongs to this cut" not in seen:        # the Chinese film was not touched by any of this
        notes.append(f"the first film after the English files were written: "
                     f"{next((ln for ln in seen.splitlines() if ln.strip().startswith('mix ')), '')[:260]}")
    # a second film from the same edit list, with the English subtitles: the overview follows it
    film = run([py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.en.ass", "--preset", "ultrafast",
                "--out", "final/ep01_en.mp4"], root)
    seen = run(status, root).stdout
    also = next((ln for ln in seen.splitlines() if ln.strip().startswith("also mixed")), "")
    if film.returncode != 0 or "final/ep01_en.mp4 (subtitles subs/ep01.en.ass) - belongs to this cut" not in also \
            or "final/ep01.mp4 belongs to this cut" not in seen:
        notes.append(f"a second film with the English subtitles: exit {film.returncode}: {also[:260]} | "
                     f"{(film.stderr.strip() or film.stdout.strip())[-160:]}")
    # both languages in one picture
    both = run(sub + ["--bilingual"], root)
    zh_srt = (root / "subs/ep01.srt").read_text(encoding="utf-8")
    if both.returncode != 0 or "开始吧\nLet us begin." not in zh_srt:
        notes.append(f"--bilingual with English text: exit {both.returncode}, the .srt {zh_srt[:120]!r}")
    # ... and the English stands UNDER the Chinese line also when it needs two rows, as it often does in a portrait frame
    # (as two subtitle events the renderer moved it above). Measured on a rendered frame: the rows of the picture that
    # go dark when the English is made invisible are the English rows.
    sys.path.insert(0, str(HERE))
    import retime_subtitles as rs
    (root / "logs").mkdir(exist_ok=True)
    cue = [{"text": "一壶热酒再借你的后院一用", "en": "A pot of hot wine, and lend me your backyard for one night.",
            "start": 0.0, "end": 2.0, "name": "A"}]
    rs.write_ass(root / "logs/two.ass", cue, 1080, 1920, rs.default_font(), True)
    two = (root / "logs/two.ass").read_text(encoding="utf-8-sig")
    (root / "logs/two_zh.ass").write_text(two.replace("{\\rEn}", "{\\rEn\\alpha&HFF&}"), encoding="utf-8-sig")

    def text_rows(name: str) -> set:
        raw = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=c=black:s=1080x1920:r=24:d=1", "-vf",
                              f"subtitles=logs/{name}", "-frames:v", "1", "-pix_fmt", "gray", "-f", "rawvideo", "-"],
                             cwd=root, capture_output=True).stdout
        return {y for y in range(1920) if max(raw[y * 1080:(y + 1) * 1080]) > 128} if len(raw) == 1080 * 1920 else set()

    every, chinese = text_rows("two.ass"), text_rows("two_zh.ass")
    english = every - chinese
    events = [ln for ln in two.splitlines() if ln.startswith("Dialogue:")]
    if len(events) != 1 or "{\\rEn}" not in two or r"\N" not in two.split("{\\rEn}")[-1] or not chinese or not english \
            or min(english) <= max(chinese):
        notes.append(f"two languages in a portrait frame, the English on two rows: {len(events)} subtitle event(s) for the cue; "
                     f"in the picture the Chinese is on rows {min(chinese, default=-1)}-{max(chinese, default=-1)}, the English "
                     f"on rows {min(english, default=-1)}-{max(english, default=-1)} (it belongs below)")
    run(sub, root)
    # a cut that moved: the second film is named as out of date too
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][0]["out_frame"] = int(edl["segments"][0]["out_frame"]) - 6
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    run(sub, root)
    run([py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.ass", "--preset", "ultrafast", "--out",
         "final/ep01.mp4"], root)
    seen = run(status, root).stdout
    also = next((ln for ln in seen.splitlines() if ln.strip().startswith("also mixed")), "")
    if "final/ep01_en.mp4" not in also or "!!" not in also or "still to make (again): the film final/ep01_en.mp4" not in seen:
        notes.append(f"the English film after the cut moved and only the first film was mixed again: {also[:240]} | {seen.strip()[-200:]}")
    # a line worded by hand in the edit list is not the storyboard's line any more: its English is not taken, and that is said
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][1]["lines"][0]["text"] = "开始罢"
    edl["segments"][1]["lines"][0].pop("en", None)
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    hand = run(sub, root)
    if "is worded differently in the storyboard, so its English text was not taken" not in hand.stdout \
            or (root / "subs/ep01.en.srt").exists():
        notes.append(f"a line worded by hand in the edit list: {(hand.stderr.strip() or hand.stdout.strip())[-300:]}; the English "
                     f".srt of the run before {'is still there' if (root / 'subs/ep01.en.srt').exists() else 'was removed'}")
    # ... beside a line that has its English text: the list of lines without one says for each WHERE to write it - a line
    # worded by hand gets nothing from the storyboard, so "write it into the storyboard" was the wrong advice for it
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    ep["segments"][1]["shots"][0]["dialogue"].append({"speaker": "hero", "language": "Chinese", "text": "走吧", "en": "Let us go."})
    ep_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    edl["segments"][1]["lines"].append({"speaker": "hero", "name": "Hero", "text": "走吧", "shot": 1, "start": 2.9, "end": 3.4,
                                        "locked": True})
    edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
    two = run(sub, root)
    lacking = next((ln for ln in two.stdout.splitlines() if "have no `en` text" in ln), "")
    if two.returncode != 0 or "开始罢" not in lacking or "write \"en\" on that line in the edit list" not in lacking \
            or "in the storyboard (shots[].dialogue[].en)" in lacking \
            or "Let us go." not in ((root / "subs/ep01.en.srt").read_text(encoding="utf-8") if (root / "subs/ep01.en.srt").is_file() else ""):
        notes.append(f"a line worded by hand beside a line with English text: exit {two.returncode}: {lacking.strip()[:300]!r}")
    return notes


def case_cover(root: Path) -> list[str]:
    """Cover pictures in the shapes the platforms ask for, with the title on them, from a frame of a take."""
    py, notes = sys.executable, []
    clip = json.loads((root / "edit/ep01.edl.json").read_text(encoding="utf-8"))["segments"][0]["video"]
    cover = [py, str(HERE / "make_cover.py")]
    made = run(cover + ["--from", clip, "--at", "1.0", "--title", "霜刃", "--sub", "第 1 集", "--out", "covers/ep01",
                        "--shapes", "16x9,9x16,3x4"], root)
    bare = run(cover + ["--from", clip, "--at", "1.0", "--out", "covers/bare", "--shapes", "16x9,9x16"], root)
    sizes = {}
    for shape in ("16x9", "9x16", "3x4"):
        r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
                 f"covers/ep01_{shape}.jpg"], root)
        sizes[shape] = r.stdout.strip()
    gaps = {shape: (picture_gap(f"covers/ep01_{shape}.jpg", f"covers/bare_{shape}.jpg", None, "iw:ih/3:0:0", root),
                    picture_gap(f"covers/ep01_{shape}.jpg", f"covers/bare_{shape}.jpg", None, "iw:ih/3:0:ih*2/3", root))
            for shape in ("16x9", "9x16")}
    if made.returncode != 0 or bare.returncode != 0 or sizes != {"16x9": "1920x1080", "9x16": "1080x1920", "3x4": "1080x1440"} \
            or any(top < 100 or not 0 <= low <= 40 for top, low in gaps.values()) \
            or "shows 32 % of the picture's width" not in made.stdout:
        notes.append(f"covers from a frame of a take: exit {made.returncode} / {bare.returncode}, sizes {sizes}, brightness "
                     f"difference to the cover without a title (top third, bottom third) {gaps}: "
                     f"{(made.stderr.strip() or made.stdout.strip())[-260:]}")
    # a frame of the finished film carries its subtitles: said; a time outside the clip and no source are refused
    final = run(cover + ["--from", "final/ep01.mp4", "--at", "1.0", "--title", "霜刃", "--out", "covers/film", "--shapes", "16x9"], root)
    late = run(cover + ["--from", clip, "--at", "99", "--title", "霜刃", "--out", "covers/late"], root)
    none = run(cover + ["--title", "霜刃", "--out", "covers/none"], root)
    if final.returncode != 0 or "a finished film carries its subtitles and titles in the picture" not in final.stdout \
            or late.returncode != 2 or "--at 99" not in late.stderr or (root / "covers/late_16x9.jpg").exists() \
            or none.returncode != 1 or "give one source" not in none.stderr:
        notes.append(f"a frame from final/: exit {final.returncode} ({final.stdout.strip()[-120:]}); --at past the end: exit "
                     f"{late.returncode}; no source: exit {none.returncode}")
    # the size can be chosen (the page that asks for 3840x2160 is quoted in the documents); a cover that is there is
    # written over and that is said; a picture of the cover's own shape that is merely small is told so - not that a
    # still "made in this shape" would be sharper; a size that is no size is refused
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=gray:s=540x960", "-frames:v", "1", "covers/small_9x16.png"], root)
    big = run(cover + ["--from", clip, "--at", "1.0", "--out", "covers/ep01", "--shapes", "16x9", "--short-side", "2160"], root)
    r = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
             "covers/ep01_16x9.jpg"], root)
    small = run(cover + ["--image", "covers/small_9x16.png", "--out", "covers/small", "--shapes", "9x16"], root)
    odd = run(cover + ["--from", clip, "--out", "covers/odd", "--short-side", "99"], root)
    if big.returncode != 0 or r.stdout.strip() != "3840x2160" or "(it was there: written over)" not in big.stdout \
            or "(it was there: written over)" in made.stdout or small.returncode != 0 \
            or "the picture has this shape and is smaller than the cover" not in small.stdout \
            or "a still made in this shape is sharper" in small.stdout or "a still made in this shape is sharper" not in made.stdout \
            or odd.returncode != 1 or "--short-side 99" not in odd.stderr or list((root / "covers").glob("odd_*")):
        notes.append(f"--short-side 2160 over a cover that was there: exit {big.returncode}, {r.stdout.strip()}, "
                     f"{big.stdout.strip()[:160]!r}; a small picture of the cover's shape: {small.stdout.strip()[:200]!r}; "
                     f"--short-side 99: exit {odd.returncode}")
    # a font that is not installed: the renderer would take another one without a word - the cover tool says so
    font = run(cover + ["--from", clip, "--at", "1.0", "--title", "霜刃", "--font", "No Such Font H3", "--out", "covers/font",
                        "--shapes", "16x9"], root)
    if font.returncode != 0 or ("font \"No Such Font H3\" is not installed" not in font.stdout
                                and "no font with Chinese glyphs was found" not in font.stdout):
        notes.append(f"a cover in a font that is not installed: exit {font.returncode}: {font.stdout.strip()[:260]!r}")
    return notes


def case_handoff(root: Path) -> list[str]:
    """A segment that goes on from a frame of the one before it: extract_tail_frame.py takes the sharpest of the last
    frames when asked and always a frame the clip has; make_edl.py finds the frame the picture was taken from, says how
    far the earlier clip runs past it, and ends it there with --cut-at-handoff unless a line would be cut."""
    py, notes = sys.executable, []
    tail = [py, str(HERE / "extract_tail_frame.py")]
    build = [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--selects", "sel", "--out", "edit/ep01.edl.json"]
    ep_path, edl_path, pic = root / "episodes/ep01.json", root / "edit/ep01.edl.json", "bible/handover/s01_last.png"
    for folder in ("sel", "other", "h"):
        (root / folder).mkdir(exist_ok=True)
    src = ["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i"]
    enc = ["-c:v", "libx264", "-crf", "14", "-pix_fmt", "yuv420p", "-c:a", "aac"]

    def sound(seconds: float) -> list[str]:
        return ["-f", "lavfi", "-i", f"sine=frequency=330:sample_rate=48000:duration={seconds}"]

    moving = "testsrc2=s=1344x768:r=24:d="
    made = [run(src + [moving + "4"] + sound(4) + enc + ["-shortest", "sel/s01_move.mp4"], root),
            # the last six frames smeared, all but frame 44
            run(src + [moving + "2"] + sound(2) + ["-vf", "boxblur=6:1:enable='between(n,42,43)+between(n,45,47)'"] + enc
                + ["-shortest", "other/blur.mp4"], root),
            # two seconds of picture under three seconds of sound, as an mp4 (which states its frame count) and as an mkv
            run(src + [moving + "2"] + sound(3) + enc + ["other/long_sound.mp4"], root),
            run(src + [moving + "2"] + sound(3) + enc + ["other/long_sound.mkv"], root),
            # moves for two seconds, then stands still for one
            run(src + [moving + "2"] + sound(3) + ["-vf", "tpad=stop_mode=clone:stop_duration=1"] + enc + ["-shortest", "other/still.mp4"], root)]
    edl0 = json.loads(edl_path.read_text(encoding="utf-8"))
    shutil.copyfile(root / edl0["segments"][1]["video"], root / "sel/s02.mp4")
    if any(m.returncode != 0 for m in made):
        return [f"the clips for this case could not be made: {[m.stderr.strip()[-120:] for m in made if m.returncode != 0]}"]

    def entry(sid: str = "s01") -> dict:
        return next(e for e in json.loads(edl_path.read_text(encoding="utf-8"))["segments"] if e["id"] == sid)

    def board(change) -> None:
        ep = json.loads(ep_path.read_text(encoding="utf-8"))
        change(ep)
        ep_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")

    # ---- the frame itself
    plain = run(tail + ["sel/s01_move.mp4", "--out", pic], root)
    if plain.returncode != 0 or "it is frame 92 of 96: 3 frame(s) of the clip come after it" not in plain.stdout \
            or "--cut-at-handoff" not in plain.stdout:
        notes.append(f"the frame 0.2 s before the end, and what follows from it: exit {plain.returncode}: {plain.stdout.strip()[-300:]}")
    sharp = run(tail + ["other/blur.mp4", "--out", "h/sharp.png", "--sharpest"], root)
    for n in (44, 45):                                       # the frames by their number, to compare the picture with
        run(["ffmpeg", "-v", "error", "-y", "-i", "other/blur.mp4", "-vf", f"select='eq(n,{n})'", "-frames:v", "1", f"h/truth{n}.png"], root)
    same, other = (picture_gap("h/sharp.png", f"h/truth{n}.png", None, "iw:ih:0:0", root) for n in (44, 45))
    if sharp.returncode != 0 or "(the sharpest of the last 6)" not in sharp.stdout or "it is frame 44 of 48" not in sharp.stdout \
            or not 0 <= same <= 6 or other < 40:
        notes.append(f"--sharpest on a clip whose last frames are smeared, all but frame 44: exit {sharp.returncode}, the picture "
                     f"differs from frame 44 by {same} and from frame 45 by {other} (0-255): {sharp.stdout.strip()[-300:]}")
    even = run(tail + ["sel/s01_move.mp4", "--out", "h/even.png", "--sharpest"], root)
    if even.returncode != 0 or "it is frame 95 of 96" not in even.stdout:
        notes.append(f"--sharpest where the last frames are all as sharp (the last one, nothing given up): {even.stdout.strip()[-260:]}")
    held_back = run(tail + ["other/blur.mp4", "--out", "h/held.png", "--sharpest", "4", "--trim-freeze", "1.0", "--no-trimmed-clip"], root)
    if "(the sharpest of the last 4)" not in held_back.stdout or "it is frame 23 of 48 (the last 1s are the freeze)" not in held_back.stdout:
        notes.append(f"--sharpest with a declared freeze chooses among the last frames before the freeze: {held_back.stdout.strip()[-260:]}")
    one = run(tail + ["sel/s01_move.mp4", "--out", "h/one.png", "--sharpest", "1"], root)
    both = run(tail + ["sel/s01_move.mp4", "--out", "h/both.png", "--sharpest", "--after-cut", "1"], root)
    if one.returncode == 0 or "2 to 240" not in one.stderr or both.returncode == 0 or "give one of the two" not in both.stderr \
            or (root / "h/one.png").exists() or (root / "h/both.png").exists():
        notes.append(f"--sharpest 1 and --sharpest with --after-cut are refused: exit {one.returncode} / {both.returncode}: "
                     f"{one.stderr.strip()[-100:]} | {both.stderr.strip()[-100:]}")
    # the end is the end of the picture: --back 0 gives the last frame, and a sound track that runs on for another second
    # moves nothing - in an mp4, which states its frame count, and in an mkv, which states none
    last = run(tail + ["sel/s01_move.mp4", "--out", "h/last.png", "--back", "0"], root)
    longer = [run(tail + [f"other/long_sound.{kind}", "--out", f"h/longer_{kind}.png"], root) for kind in ("mp4", "mkv")]
    run(["ffmpeg", "-v", "error", "-y", "-ss", f"{43.5 / 24:.4f}", "-i", "other/long_sound.mp4", "-frames:v", "1", "h/by_time.png"], root)
    gap = picture_gap("h/longer_mp4.png", "h/by_time.png", None, "iw:ih:0:0", root)
    if last.returncode != 0 or "it is frame 95 of 96" not in last.stdout or not (root / "h/last.png").is_file() \
            or any(r.returncode != 0 or "it is frame 44 of 48: 3 frame(s)" not in r.stdout for r in longer) \
            or not all((root / f"h/longer_{kind}.png").is_file() for kind in ("mp4", "mkv")) or not 0 <= gap <= 6:
        notes.append(f"--back 0 gives the last frame; a clip whose sound is a second longer than its picture gives the frame "
                     f"0.2 s before the end of the picture (frame 44 of 48, as mp4 and as mkv): exit {last.returncode} "
                     f"({last.stdout.strip()[-60:]}) / "
                     + " / ".join(f"exit {r.returncode} ({(r.stderr.strip() or r.stdout.strip())[:110]})" for r in longer)
                     + f"; the mp4's picture differs from its frame 44 by {gap} (0-255)")
    # a file without a picture: nothing is claimed, and a picture that was there before stays what it was
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=2", "-c:a", "aac", "other/only_sound.m4a"], root)
    (root / "h/kept.png").write_bytes(b"the file that was there before")
    lost = run(tail + ["other/only_sound.m4a", "--out", "h/kept.png"], root)
    if lost.returncode != 2 or "no frame of picture could be read from it - nothing was written" not in lost.stderr \
            or (root / "h/kept.png").read_bytes() != b"the file that was there before":
        notes.append(f"a file that has no picture: exit {lost.returncode}: {(lost.stderr.strip() or lost.stdout.strip())[-260:]}")

    # ---- the cut
    quiet = run(build + ["--overwrite"], root)
    if quiet.returncode != 0 or "hand-off" in quiet.stdout:
        notes.append(f"no segment has a first_frame yet: exit {quiet.returncode}: {quiet.stdout.strip()[-200:]}")
    board(lambda ep: ep["segments"][1].__setitem__("first_frame", pic))
    said = run(build + ["--overwrite"], root)
    if "s01 > s02: bible/handover/s01_last.png is frame 92 of s01's clip, and s01 runs on to frame 95: the film shows 3 more frame(s)" \
            not in said.stdout or "--cut-at-handoff" not in said.stdout or entry()["out_frame"] != 96:
        notes.append(f"the earlier clip runs three frames past the picture the next one starts from: {said.stdout.strip()[-400:]}")
    cut = run(build + ["--cut-at-handoff"], root)
    e = entry()
    if "s01 ends at frame 92" not in cut.stdout or e["out_frame"] != 93 or (e.get("handoff") or {}).get("frame") != 92 \
            or "185 frames" not in cut.stdout:
        notes.append(f"--cut-at-handoff: out_frame {e.get('out_frame')}, record {e.get('handoff')}: {cut.stdout.strip()[-300:]}")
    again = run(build, root)
    by_rule = run(build + ["--overwrite"], root)
    if "hand-off" in again.stdout or "s01 runs on to frame 95" not in by_rule.stdout or "set by hand" in by_rule.stdout \
            or entry()["out_frame"] != 96:
        notes.append(f"a kept entry stays cut in silence; built by the rule again it runs to its end, which is said (and not "
                     f"called a hand edit): {again.stdout.strip()[-160:]} | {by_rule.stdout.strip()[-300:]}")

    # a line of the earlier segment: not timed, ending after the picture, ending before it
    board(lambda ep: ep["segments"][0]["shots"][0].__setitem__("dialogue", [{"speaker": ep["characters"][0]["id"], "text": "等一下"}]))

    def timed(end: float | None) -> None:
        edl = json.loads(edl_path.read_text(encoding="utf-8"))
        for ln in edl["segments"][0]["lines"]:
            ln.update({"start": max(0.0, end - 0.8), "end": end})
        edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")

    untimed = run(build + ["--overwrite", "--cut-at-handoff"], root)
    if "NOT cut" not in untimed.stdout or "is not timed yet" not in untimed.stdout or entry()["out_frame"] != 96:
        notes.append(f"a line that nobody timed may be spoken in those frames: {untimed.stdout.strip()[-300:]}")
    timed(3.85)
    late = run(build + ["--cut-at-handoff"], root)
    late_rebuilt = run(build + ["--overwrite", "--cut-at-handoff"], root)
    if any("NOT cut" not in r.stdout or 'the line "等一下" of s01 ends at frame 94, after the picture' not in r.stdout
           for r in (late, late_rebuilt)) or entry()["out_frame"] != 96:
        notes.append(f"a line that ends after the picture is not cut off (kept entry, and an entry built again, whose times are "
                     f"the earlier entry's): {late.stdout.strip()[-260:]} | {late_rebuilt.stdout.strip()[-260:]}")
    timed(1.5)
    early = run(build + ["--overwrite", "--cut-at-handoff"], root)
    if "s01 ends at frame 92" not in early.stdout or entry()["out_frame"] != 93:
        notes.append(f"a line that ends before the picture is no obstacle (its time is the earlier entry's - the entry was built "
                     f"again): {early.stdout.strip()[-300:]}")
    board(lambda ep: ep["segments"][0]["shots"][0].pop("dialogue"))
    run(build + ["--overwrite", "--cut-at-handoff"], root)

    # the picture taken again: earlier, then later
    run(tail + ["sel/s01_move.mp4", "--out", pic, "--back", "0.5"], root)
    earlier = run(build, root)
    moved = run(build + ["--cut-at-handoff"], root)
    if "is frame 84 of s01's clip, and s01 runs on to frame 92: the film shows 8 more frame(s)" not in earlier.stdout \
            or entry()["out_frame"] != 85:
        notes.append(f"the picture taken again from an earlier frame: {earlier.stdout.strip()[-260:]} | out_frame {entry()['out_frame']}")
    run(tail + ["sel/s01_move.mp4", "--out", pic], root)
    later = run(build, root)
    back = run(build + ["--cut-at-handoff"], root)
    if "s01 ends at frame 84, where an earlier" not in later.stdout or "frame 92 of the clip now" not in later.stdout \
            or "s01 ends at frame 92 now" not in back.stdout or entry()["out_frame"] != 93 or moved.returncode != 0:
        notes.append(f"the picture taken again from a later frame than the one the segment was ended at: {later.stdout.strip()[-260:]} "
                     f"| {back.stdout.strip()[-200:]} | out_frame {entry()['out_frame']}")
    # a picture of another shape (a square crop of the frame) is found all the same
    run(tail + ["sel/s01_move.mp4", "--out", pic, "--size", "768x768"], root)
    square = run(build + ["--overwrite"], root)
    if "is frame 92 of s01's clip" not in square.stdout:
        notes.append(f"a hand-off picture cropped to another shape (--size 768x768): {square.stdout.strip()[-260:]}")
    # the declared freeze: the clip ends a second early, and a picture from 1.5 s before that is still in reach
    board(lambda ep: ep["segments"][0]["shots"][-1].__setitem__("end_hold", True))
    held = run(tail + ["sel/s01_move.mp4", "--out", pic, "--trim-freeze", "1.0", "--back", "1.5", "--no-trimmed-clip"], root)
    frozen = run(build + ["--overwrite"], root)
    if "it is frame 36 of 96: 35 frame(s) of the clip come after it before the 1s freeze" not in held.stdout \
            or "is frame 36 of s01's clip, and s01 runs on to frame 71: the film shows 35 more frame(s)" not in frozen.stdout:
        notes.append(f"a segment with a declared freeze: {held.stdout.strip()[-200:]} | {frozen.stdout.strip()[-300:]}")
    board(lambda ep: ep["segments"][0]["shots"][-1].pop("end_hold"))

    # ---- what is no hand-off
    # a tail that stands still: every frame is the picture, there is no step and nothing to cut
    run(tail + ["other/still.mp4", "--out", pic], root)
    still = run(build + ["--overwrite", "--pick", "s01=other/still.mp4", "--cut-at-handoff"], root)
    if "hand-off" in still.stdout or entry()["out_frame"] != 72:
        notes.append(f"a clip that stands still at its end: out_frame {entry()['out_frame']}: {still.stdout.strip()[-260:]}")
    # the picture replaced by another one: said where a segment was ended for it, silence where none was
    run(tail + ["sel/s01_move.mp4", "--out", pic], root)
    run(build + ["--overwrite", "--pick", "s01=sel/s01_move.mp4", "--cut-at-handoff"], root)
    run(src + ["smptebars=s=1344x768:d=1", "-frames:v", "1", pic], root)
    gone = run(build + ["--cut-at-handoff"], root)
    kept_end = entry()["out_frame"]
    fresh = run(build + ["--overwrite", "--cut-at-handoff"], root)
    if "s01 was ended at frame 92 for the picture" not in gone.stdout or "no frame of its last two seconds shows" not in gone.stdout \
            or kept_end != 93 or "hand-off" in fresh.stdout or entry()["out_frame"] != 96:
        notes.append(f"the first frame is another picture now: {gone.stdout.strip()[-260:]} | out_frame {kept_end}, then "
                     f"{entry()['out_frame']}: {fresh.stdout.strip()[-160:]}")
    # a card between the two segments: there is no join
    run(tail + ["sel/s01_move.mp4", "--out", pic], root)
    run([py, str(HERE / "add_titles.py"), "edit/ep01.edl.json", "--card-after", "s01", "三天后"], root)
    carded = run(build + ["--cut-at-handoff"], root)
    if carded.returncode != 0 or "hand-off" in carded.stdout or entry()["out_frame"] != 96:
        notes.append(f"a card stands between the two segments: exit {carded.returncode}, out_frame {entry()['out_frame']}: "
                     f"{carded.stdout.strip()[-260:]}")
    return notes


def case_broken_storyboard(root: Path) -> list[str]:
    """A storyboard with a slip a writing model makes - a field left out, a number written as text, an id that is in
    no list, no segments at all: the validator lists it in words and the other scripts stop with one line. None of
    them ends in a Python traceback."""
    py, notes = sys.executable, []
    good = json.loads((root / "episodes/ep01.json").read_text(encoding="utf-8"))

    def broken(name: str, change) -> tuple:
        ep = json.loads(json.dumps(good))
        change(ep)
        (root / f"episodes/{name}.json").write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
        v = run([py, str(HERE / "validate_episode.py"), f"episodes/{name}.json"], root)
        s = run([py, str(HERE / "project_status.py"), f"episodes/{name}.json"], root)
        return v, s

    slips = (("no_framing", lambda e: e["segments"][0]["shots"][0].pop("framing"),
              "segment s01 shot 1: required field(s) missing: framing", 2),
             ("duration_text", lambda e: e["segments"][0].__setitem__("duration", "4"),
              "segment s01: \"duration\" is a whole number, found str", 2),
             ("ids_text", lambda e: e["segments"][0].__setitem__("character_ids", "hero"),
              "segment s01: \"character_ids\" is a list of texts", 2),
             ("lines_text", lambda e: e["segments"][1]["shots"][0].__setitem__("dialogue", ["开始吧"]),
              "segment s02 shot 1 dialogue: a dialogue is an object", 2),
             ("unknown_character", lambda e: e["segments"][0].__setitem__("character_ids", ["nobody"]),
              "segment s01: unknown character_id nobody", 2),
             ("unknown_scene", lambda e: e["segments"][0].__setitem__("scene_id", "nowhere"),
              "segment s01: unknown scene_id nowhere", 2),
             ("unknown_prop", lambda e: e["segments"][0].__setitem__("prop_ids", ["sword"]),
              "segment s01: unknown prop_id sword", 2),
             # three more of the same kind: one picture written as a list of pictures, the stagings as one object, a voice
             # sample that is no text - each used to end in a traceback in the validator or in the tool behind it
             ("frame_list", lambda e: e["segments"][0].__setitem__("first_frame", ["bible/a.png"]),
              "segment s01: \"first_frame\" is one file path (a text in quotes), found list", 2),
             ("stagings_object", lambda e: e.__setitem__("stagings", {"scene_id": "room", "segment": "s01"}),
              "episode: \"stagings\" is a list of objects", 2),
             ("voice_list", lambda e: e["characters"][0].__setitem__("voice_reference", ["audio/hero.wav"]),
              "character hero: \"voice_reference\" is text, found list", 2),
             # ... and two that the validator itself ended in a traceback on
             ("accepted_text", lambda e: e["segments"][0].__setitem__("accepted_take", "takes/x.mp4"),
              "segment s01: \"accepted_take\" is an object", 2),
             ("places_text", lambda e: e.__setitem__("stagings", [{"scene_id": "room", "segment": "s01", "places": "hero left"}]),
              "staging 1 (room/s01): \"places\" is a list of objects", 2),
             ("no_segments", lambda e: e.__setitem__("segments", []), "episode: no segments yet", 0))
    for name, change, said, status_code in slips:
        v, s = broken(name, change)
        if v.returncode != 1 or said not in v.stdout or "Traceback" in v.stderr + s.stderr or s.returncode != status_code \
                or (status_code == 2 and ("validate_episode.py" not in s.stderr or len(s.stderr.strip().splitlines()) != 1)) \
                or (name == "no_segments" and "no segments yet: write them into" not in s.stdout):
            notes.append(f"{name}: the validator ends with exit {v.returncode} and says "
                         f"{(v.stdout.strip().splitlines() or [''])[min(1, len(v.stdout.strip().splitlines()) - 1)][:160]!r} "
                         f"({'a traceback' if 'Traceback' in v.stderr else 'no traceback'}); the overview: exit {s.returncode}, "
                         f"{(s.stderr.strip() or s.stdout.strip())[-200:]!r}")
    # the storyboard as it is still passes, and a whole number written as 4.0 is taken
    v, s = broken("fine", lambda e: e["segments"][0].__setitem__("duration", 4.0))
    if v.returncode != 0 or s.returncode != 0:
        notes.append(f"a storyboard with nothing wrong (duration 4.0): the validator exit {v.returncode}, the overview exit "
                     f"{s.returncode}: {(v.stderr.strip() or v.stdout.strip())[-200:]}")
    # the tools that read the storyboard as plain JSON - the stills plan, the edit list, and through the edit list the
    # subtitles and the mix - end in the same one line. The slip is put into the episode's own file for these: the
    # edit list names that file.
    ep_file = root / "episodes/ep01.json"
    kept = ep_file.read_bytes()
    readers = {"plan_stills.py": [py, str(HERE / "plan_stills.py"), "episodes/ep01.json"],
               "make_edl.py": [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out", "edit/slip.edl.json"],
               "retime_subtitles.py": [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/slip", "--aligner",
                                       "units", "--units-dir", "units", "--no-write-back"],
               "mix_episode.py": [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--out", "final/slip.mp4", "--dry-run"]}
    raw_slips = (("a segment that is a text", lambda e: e["segments"].__setitem__(0, "s01"), tuple(readers)),
                 ("characters as a text", lambda e: e.__setitem__("characters", "hero"), ("plan_stills.py", "make_edl.py")),
                 ("first_frame as a list", lambda e: e["segments"][0].__setitem__("first_frame", ["bible/a.png"]), ("plan_stills.py",)),
                 ("a dialogue that is a text", lambda e: e["segments"][1]["shots"][0].__setitem__("dialogue", ["开始吧"]),
                  ("retime_subtitles.py", "mix_episode.py")),
                 ("accepted_take as a text", lambda e: e["segments"][0].__setitem__("accepted_take", "takes/x.mp4"),
                  ("retime_subtitles.py", "mix_episode.py")))
    for what, change, which in raw_slips:
        ep = json.loads(json.dumps(good))
        change(ep)
        ep_file.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
        for name in which:
            r = run(readers[name], root)
            if r.returncode != 2 or "Traceback" in r.stderr or "the storyboard cannot be used as it is - episodes/ep01.json:" not in r.stderr \
                    or "validate_episode.py" not in r.stderr or len(r.stderr.strip().splitlines()) != 1:
                notes.append(f"{what}, read by {name}: exit {r.returncode} ({'a traceback' if 'Traceback' in r.stderr else 'no traceback'}): "
                             f"{r.stderr.strip()[-200:]!r}")
        if what == "accepted_take as a text":
            # the disk report goes on - other episodes are measured - but calls none of this one's take folders free
            d = run([py, str(HERE / "disk_report.py")], root)
            unknown = next((ln for ln in d.stdout.splitlines() if ln.strip().startswith("?")), "")
            if d.returncode != 0 or "Traceback" in d.stderr or "episodes/ep01.json cannot be read as a storyboard" not in d.stdout \
                    or "ep01" not in unknown or re.search(r"^\s+[ABC]\s+\d+\.\d MB\s+[1-9]", d.stdout, re.M):
                notes.append(f"the disk report with a storyboard it cannot read: exit {d.returncode}, its take folders "
                             f"{'in no tier' if 'ep01' in unknown else 'NOT set aside'}: {(d.stderr.strip() or d.stdout.strip())[:260]!r}")
    ep_file.write_bytes(kept)
    for junk in ("edit/slip.edl.json", "subs/slip.srt", "subs/slip.ass"):
        if (root / junk).exists():
            notes.append(f"{junk} was written from a storyboard that cannot be used")
    # an outline - assets and no "segments" yet - is no slip for the stills plan: the pictures are made from it
    outline = {k: v for k, v in good.items() if k != "segments"}
    (root / "episodes/outline.json").write_text(json.dumps(outline, ensure_ascii=False, indent=1), encoding="utf-8")
    r = run([py, str(HERE / "plan_stills.py"), "episodes/outline.json"], root)
    if r.returncode != 0 or "plan with every command" not in r.stdout:
        notes.append(f"plan_stills.py on an outline without segments: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
    # a file to write into a folder that is not there: made where the tool writes one file, said truthfully elsewhere;
    # an --out the tool does not use for this input is refused, not dropped
    board = run([py, str(HERE / "render_storyboard.py"), "episodes/ep01.json", "--out", "newfolder/board.md"], root)
    gone = run([py, str(HERE / "validate_episode.py"), "nofolder/ep01.json"], root)
    clip = json.loads((root / "edit/ep01.edl.json").read_text(encoding="utf-8"))["segments"][0]["video"]
    sheet = run([py, str(HERE / "contact_sheet.py"), clip, "--out", "sheets/one.jpg"], root)
    if board.returncode != 0 or not (root / "newfolder/board.md").is_file() or gone.returncode != 2 \
            or "the folder nofolder does not exist" not in gone.stderr or sheet.returncode == 0 or "--out-dir sheets" not in sheet.stderr \
            or "Traceback" in board.stderr + gone.stderr + sheet.stderr:
        notes.append(f"an output folder that is not there yet: render_storyboard.py exit {board.returncode} "
                     f"({board.stderr.strip()[-100:]!r}); a storyboard in a folder that does not exist: {gone.stderr.strip()[-120:]!r}; "
                     f"contact_sheet.py <clip> --out: exit {sheet.returncode}, {sheet.stderr.strip()[-140:]!r}")
    return notes


def case_next_episode(root: Path) -> list[str]:
    """Episode 2 of a series: started from episode 1 with what a series shares and nothing else, told where the story
    stood, and checked later for assets that no longer read the same."""
    py, notes = sys.executable, []
    new = [py, str(HERE / "new_episode.py"), "episodes/ep01.json"]
    first_path, next_path = root / "episodes/ep01.json", root / "episodes/ep02.json"
    first = json.loads(first_path.read_text(encoding="utf-8"))
    # the accepted last take ended a little differently than planned: what was SEEN is where the next episode starts
    first["segments"][-1]["observed_end_state"] = "Hero stands at the window facing the door, one hand on the window sill."
    first_path.write_text(json.dumps(first, ensure_ascii=False, indent=1), encoding="utf-8")
    was = first_path.read_bytes()
    made = run(new + ["--out", "episodes/ep02.json", "--title", "small 2", "--last-frame"], root)
    ep = json.loads(next_path.read_text(encoding="utf-8")) if next_path.is_file() else {}
    before = ep.get("previous_episode") or {}
    if made.returncode != 0 or ep.get("segments") != [] or ep.get("characters") != first["characters"] or ep.get("scenes") != first["scenes"] \
            or ep.get("title") != "small 2" or ep.get("ratio") != first["ratio"] or before.get("last_segment") != "s02" \
            or before.get("ended_with") != first["segments"][-1]["observed_end_state"] or before.get("ended_with_source") != "observed" \
            or not (root / str(before.get("last_frame") or "none")).is_file() or first_path.read_bytes() != was \
            or "hero speaks in ep01.json and has no voice_reference" not in made.stdout:
        notes.append(f"the next episode started from the first: exit {made.returncode}, {len(ep.get('segments') or [])} segment(s), "
                     f"previous_episode {before}, the first storyboard {'as it was' if first_path.read_bytes() == was else 'CHANGED'}: "
                     f"{(made.stderr.strip() or made.stdout.strip())[-260:]}")
        return notes
    # nothing of the first episode's takes or acceptance came along; the overview says where the story stood and what is next
    seen = run([py, str(HERE / "project_status.py"), "episodes/ep02.json"], root)
    val = run([py, str(HERE / "validate_episode.py"), "episodes/ep02.json"], root)
    if seen.returncode != 0 or "follows episodes/ep01.json, which ended with s02" not in seen.stdout \
            or "no segments yet: write them into" not in seen.stdout or "accepted" in seen.stdout \
            or val.returncode != 1 or "no segments yet" not in val.stdout or "unknown field" in val.stdout:
        notes.append(f"the new episode before its segments are written: the overview exit {seen.returncode} "
                     f"({seen.stdout.strip()[-220:]!r}), the validator exit {val.returncode} ({val.stdout.strip()[-160:]!r})")
    # it is never written over
    kept = next_path.read_bytes()
    again = run(new + ["--out", "episodes/ep02.json"], root)
    if again.returncode != 1 or "is already there and is not written over" not in again.stderr or next_path.read_bytes() != kept:
        notes.append(f"the same command again: exit {again.returncode}, the file "
                     f"{'as it was' if next_path.read_bytes() == kept else 'CHANGED'}: {again.stderr.strip()[-160:]}")
    # the shared assets, compared: identical now; a reworded phrase and a new character later
    same = run(new + ["--check", "episodes/ep02.json"], root)
    ep["characters"][0]["identity_phrase"] = "a tall man in a dark grey coat"
    ep["characters"].append({"id": "rival", "name": "Rival", "identity_phrase": "a woman in a red scarf",
                             "short_phrase": "the woman in the red scarf", "reference_images": ["bible/face.png"]})
    next_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    kept = next_path.read_bytes()
    moved = run(new + ["--check", "episodes/ep02.json"], root)
    if same.returncode != 0 or "0 difference(s)" not in same.stdout or moved.returncode != 0 \
            or "differs  character hero.identity_phrase" not in moved.stdout or "a tall man in a dark grey coat" not in moved.stdout \
            or "new in ep02.json: characters rival" not in moved.stdout or "1 difference(s)" not in moved.stdout \
            or next_path.read_bytes() != kept or first_path.read_bytes() != was:
        notes.append(f"--check: on the fresh file {same.stdout.strip()[-80:]!r}; after a phrase was reworded and a character "
                     f"added: exit {moved.returncode}, {moved.stdout.strip()[-300:]!r}")
    # the first segment goes on where the earlier episode stopped: its written state opens the prompt and the saved
    # picture is its first frame. (In an episode that follows nothing, the first segment's note stays a note.)
    ended = before["ended_with"]
    ep["characters"] = ep["characters"][:1]
    ep["segments"] = [{"id": "s01", "duration": 5, "scene_id": first["segments"][-1]["scene_id"], "character_ids": ["hero"],
                       "soundscape": "The room is quiet; a clock ticks.", "continuity": ended,
                       "first_frame": before["last_frame"], "end_state": "Hero stands at the open door, one hand on the handle.",
                       "shots": [{"index": 1, "start": 0, "framing": "a medium shot of Hero at the window",
                                  "camera": "The camera holds a static shot", "on_screen_characters": ["hero"],
                                  "action": "Hero walks from the window to the door and opens it."}]}]
    next_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    built = run([py, str(HERE / "build_prompts.py"), "episodes/ep02.json", "--out", "prompts/ep02"], root)
    text = (root / "prompts/ep02/s01.txt").read_text(encoding="utf-8") if (root / "prompts/ep02/s01.txt").is_file() else ""
    media = json.loads((root / "prompts/ep02/s01.media.json").read_text(encoding="utf-8"))["media"] \
        if (root / "prompts/ep02/s01.media.json").is_file() else []
    if built.returncode != 0 or f"As the video opens, {ended.rstrip('. ')}." not in text \
            or not any(m.get("anchor") == "first_frame" and m.get("path") == before["last_frame"] for m in media):
        notes.append(f"the first segment of the next episode, written to go on from the earlier one's end: build_prompts.py exit "
                     f"{built.returncode}, the prompt {'opens from' if 'As the video opens' in text else 'does NOT name'} that state, "
                     f"media {[(m.get('anchor'), m.get('path')) for m in media]}: {(built.stderr.strip() or built.stdout.strip())[-200:]}")
    alone = json.loads(was.decode("utf-8"))
    for seg in alone["segments"]:
        for key in ("status", "accepted_take", "observed_end_state", "observation_confidence"):
            seg.pop(key, None)
    alone["segments"][0]["continuity"] = "Hero sits on the floor."
    (root / "episodes/alone.json").write_text(json.dumps(alone, ensure_ascii=False, indent=1), encoding="utf-8")
    solo = run([py, str(HERE / "build_prompts.py"), "episodes/alone.json", "--out", "prompts/alone", "--allow-planned"], root)
    text = (root / "prompts/alone/s01.txt").read_text(encoding="utf-8") if (root / "prompts/alone/s01.txt").is_file() else ""
    if solo.returncode != 0 or not text or "sits on the floor" in text:
        notes.append(f"an episode that follows nothing, its first segment with a continuity note: build_prompts.py exit "
                     f"{solo.returncode}, the note {'IS' if 'sits on the floor' in text else 'is not'} in the prompt: "
                     f"{(solo.stderr.strip() or solo.stdout.strip())[-160:]}")
    # "@observed" reaches back inside one episode only: in the first segment the validator says what to write instead
    ep["segments"][0]["continuity"] = "@observed"
    (root / "episodes/ep02_obs.json").write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    val = run([py, str(HERE / "validate_episode.py"), "episodes/ep02_obs.json"], root)
    if val.returncode != 1 or "write that state as text" not in val.stdout or ended[:40] not in val.stdout:
        notes.append(f"\"@observed\" in the first segment of an episode that follows another: exit {val.returncode}, "
                     f"{val.stdout.strip()[-260:]!r}")
    # an earlier episode whose last take was never looked at: the end state is the planned one, and that is said
    ep1 = json.loads(was.decode("utf-8"))
    ep1["segments"][-1].pop("observed_end_state", None)
    ep1["characters"][0]["variants"] = {"coat": {"reference_images": ["bible/hero_coat.png"], "designation": "Hero in the coat"}}
    (root / "episodes/ep01b.json").write_text(json.dumps(ep1, ensure_ascii=False, indent=1), encoding="utf-8")
    planned = run([py, str(HERE / "new_episode.py"), "episodes/ep01b.json", "--out", "episodes/ep02b.json"], root)
    got = (json.loads((root / "episodes/ep02b.json").read_text(encoding="utf-8")).get("previous_episode") or {}) \
        if (root / "episodes/ep02b.json").is_file() else {}
    if planned.returncode != 0 or got.get("ended_with_source") != "planned" or got.get("ended_with") != ep1["segments"][-1]["end_state"] \
            or "not looked at on the accepted take" not in planned.stdout or "last_frame" in got \
            or "bible/hero_coat.png not found from here" not in planned.stdout:
        notes.append(f"an earlier episode without an observed end, one of its characters with another look whose picture is "
                     f"gone: exit {planned.returncode}, previous_episode {got}: {planned.stdout.strip()[-300:]}")
    # the two episodes share bible/ and both count their segments from s01. A frame picture of this episode named like a
    # frame of the earlier one is refused by the validator; what the stills planner names itself (the prompt file of a
    # frame, its candidates folder, the crop of the scene) carries the episode's name here, and the earlier episode's
    # files stay as they are. The picture saved from the earlier episode's end is there already: nothing asks for a
    # prompt to make it from
    frame_of = lambda where: ("Keep exactly the same person as Picture 1. The room is the one in Picture 2. "  # noqa: E731
                              f"He stands {where}.")
    one = json.loads(was.decode("utf-8"))
    one["segments"][1].update(first_frame="bible/first_s02.png", first_frame_prompt=frame_of("at the window"))
    first_path.write_text(json.dumps(one, ensure_ascii=False, indent=1), encoding="utf-8")
    ep["segments"][0]["continuity"] = ended
    ep["segments"].append({"id": "s02", "duration": 5, "scene_id": first["segments"][-1]["scene_id"], "character_ids": ["hero"],
                           "soundscape": "The room is quiet.", "continuity": "Hero stands at the open door, one hand on the handle",
                           "first_frame": "bible/first_s02.png", "first_frame_prompt": frame_of("at the open door"),
                           "end_state": "Hero stands in the corridor, the door closed behind him",
                           "shots": [{"index": 1, "start": 0, "framing": "a medium shot of Hero at the door",
                                      "camera": "The camera holds a static shot", "on_screen_characters": ["hero"],
                                      "action": "Hero steps through the door, pulls it shut behind him and stops in the corridor."}]})
    next_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    plan = [py, str(HERE / "plan_stills.py")]
    run(plan + ["episodes/ep01.json"], root)
    theirs = root / "bible/prompts/first_s02.txt"
    text_one = theirs.read_bytes() if theirs.is_file() else b""
    clash = run([py, str(HERE / "validate_episode.py"), "episodes/ep02.json"], root)
    planned_two = run(plan + ["episodes/ep02.json"], root)
    sheet = (root / "bible/stills_plan.md").read_text(encoding="utf-8") if (root / "bible/stills_plan.md").is_file() else ""
    if "first_frame bible/first_s02.png is a frame picture of s02 in episodes/ep01.json" not in clash.stdout \
            or "bible/ep02_first_s02.png" not in clash.stdout or not text_one or theirs.read_bytes() != text_one \
            or not (root / "bible/prompts/first_ep02_s02.txt").is_file() or "_ep02_s02_crop.png" not in sheet \
            or "first/candidates/ep02_s02" not in sheet \
            or "is on disk and the storyboard gives no first_frame_prompt" not in planned_two.stdout \
            or "no first_frame_prompt to make it from" in planned_two.stdout:
        notes.append(f"two episodes in one project, both with a segment s02: the validator "
                     f"{'names' if 'is a frame picture of s02' in clash.stdout else 'does NOT name'} the shared frame picture; the "
                     f"earlier episode's frame prompt {'as it was' if text_one and theirs.read_bytes() == text_one else 'CHANGED'}; "
                     f"prompt files {sorted(f.name for f in (root / 'bible/prompts').glob('first_*'))}; the plan names "
                     f"{sorted(set(re.findall(r'[A-Za-z0-9_/]*_crop[.]png|first/candidates/[A-Za-z0-9_]+', sheet)))}: "
                     f"{planned_two.stdout.strip()[-300:]}")
    # the same picture wanted again (the same prompt) is one file and no problem; a name of its own is none either
    ep["segments"][1]["first_frame_prompt"] = frame_of("at the window")
    next_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    same = run([py, str(HERE / "validate_episode.py"), "episodes/ep02.json"], root)
    ep["segments"][1].update(first_frame="bible/ep02_first_s02.png", first_frame_prompt=frame_of("at the open door"))
    next_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    own = run([py, str(HERE / "validate_episode.py"), "episodes/ep02.json"], root)
    if "is a frame picture of" in same.stdout + own.stdout:
        notes.append(f"a frame picture shared on purpose (the same prompt) / named for this episode: "
                     f"{[ln for ln in (same.stdout + own.stdout).splitlines() if 'is a frame picture of' in ln][:2]}")
    # the opening positions of the earlier episode are bound to ITS segments: they stay behind and that is said - carried
    # over, the staging of that episode's s02 would have gone into this episode's s02 without a word. (Bound to a
    # segment that goes on from the one before it, a staging is two statements about one moment: the validator says so.)
    staged = json.loads(was.decode("utf-8"))
    staged["stagings"] = [{"scene_id": "room", "segment": "s02",
                           "places": [{"character": "hero", "at": "by the window", "side": "left", "posture": "stands"}]}]
    (root / "episodes/ep01s.json").write_text(json.dumps(staged, ensure_ascii=False, indent=1), encoding="utf-8")
    left = run([py, str(HERE / "new_episode.py"), "episodes/ep01s.json", "--out", "episodes/ep02s.json"], root)
    got = json.loads((root / "episodes/ep02s.json").read_text(encoding="utf-8")) if (root / "episodes/ep02s.json").is_file() else {}
    held = run([py, str(HERE / "validate_episode.py"), "episodes/ep01s.json"], root)
    if left.returncode != 0 or not got or "stagings" in got or got.get("characters") != staged["characters"] \
            or "not carried: the 1 staging(s) of ep01s.json (room / s02)" not in left.stdout \
            or "s02 goes on from s01 in the same scene" not in held.stdout:
        notes.append(f"an earlier episode with a staging: exit {left.returncode}, the new storyboard "
                     f"{'CARRIES' if 'stagings' in got else 'has no'} stagings: {left.stdout.strip()[:260]!r}; the validator on a "
                     f"staging bound to a segment that goes on from the one before: {held.stdout.strip()[-260:]!r}")
    # a take of the earlier episode is not a take of this one, though both have a segment s01: refused, nothing written
    theirs_take = json.loads(was.decode("utf-8"))["segments"][0]["accepted_take"]["path"]
    kept = next_path.read_bytes()
    wrong = run([py, str(HERE / "observe_take.py"), theirs_take, "--episode", "episodes/ep02.json", "--segment", "s01",
                 "--as-planned"], root)
    if wrong.returncode != 1 or "it is a take of another storyboard" not in wrong.stderr + wrong.stdout \
            or next_path.read_bytes() != kept:
        notes.append(f"a take of the earlier episode given as a take of this one (both count from s01): exit {wrong.returncode}, "
                     f"the storyboard {'as it was' if next_path.read_bytes() == kept else 'CHANGED'}: "
                     f"{(wrong.stderr.strip() or wrong.stdout.strip())[-260:]}")
    # a file of the other kind ends in one line that says which file was meant, and nothing is written
    board_was = first_path.read_bytes()
    as_board = run([py, str(HERE / "new_episode.py"), "edit/ep01.edl.json", "--out", "episodes/from_edl.json"], root)
    as_list = run([py, str(HERE / "add_titles.py"), "episodes/ep01.json", "--title", "X"], root)
    if as_board.returncode == 0 or "is not a storyboard" not in as_board.stderr or "Traceback" in as_board.stderr \
            or (root / "episodes/from_edl.json").exists() or as_list.returncode == 0 \
            or "is not an edit list" not in as_list.stderr or "Traceback" in as_list.stderr or first_path.read_bytes() != board_was:
        notes.append(f"an edit list given to new_episode.py: exit {as_board.returncode}, {as_board.stderr.strip()[-160:]!r}; a "
                     f"storyboard given to add_titles.py: exit {as_list.returncode}, {as_list.stderr.strip()[-160:]!r}, the "
                     f"storyboard {'as it was' if first_path.read_bytes() == board_was else 'CHANGED'}")
    # a name with a space in it: the commands printed for the next steps can be run as they stand
    spaced = run(new + ["--out", "episodes/ep 02.json"], root)
    if spaced.returncode != 0 or 'validate_episode.py "episodes/ep 02.json"' not in spaced.stdout \
            or '--out "prompts/ep 02"' not in spaced.stdout or '--check "episodes/ep 02.json"' not in spaced.stdout:
        notes.append(f"a storyboard name with a space: exit {spaced.returncode}, the printed commands "
                     f"{[ln.strip()[:160] for ln in spaced.stdout.splitlines() if 'ep 02' in ln][-2:]}")
    return notes


def yuv_frame(clip: str, n: int, cwd: Path) -> list:
    """The three planes of frame n of a clip as it is stored (no conversion): [Y, Cb, Cr] as lists of byte values,
    or [] when ffmpeg gave nothing."""
    size = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
                clip], cwd).stdout.strip()
    try:
        w, h = (int(x) for x in size.split("x")[:2])
    except ValueError:
        return []
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", clip, "-vf", f"select=eq(n\\,{n})", "-frames:v", "1", "-f", "rawvideo",
                          "-pix_fmt", "yuv420p", "-"], cwd=cwd, capture_output=True).stdout
    if len(raw) < w * h * 3 // 2:
        return []
    return [raw[:w * h], raw[w * h:w * h + w * h // 4], raw[w * h + w * h // 4:w * h * 3 // 2]]


def plane_gap(a: list, b: list) -> list:
    """Mean absolute difference of each plane of two frames (see yuv_frame); [] when one of them is missing."""
    if not a or not b or any(len(x) != len(y) for x, y in zip(a, b)):
        return []
    return [round(sum(abs(p - q) for p, q in zip(x, y)) / max(1, len(x)), 2) for x, y in zip(a, b)]


def case_second_list(root: Path) -> list[str]:
    """A second edit list of an episode - a recap of episode 1 named for episode 2, a trailer with a space in its file
    name - keeps to files of its own: the overview proposes subtitles and a film named after the LIST, and the mix does
    not write over the film of another list."""
    py, notes = sys.executable, []
    mk = [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--free-cut-from", "edit/ep01.edl.json", "--out"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json", "--edl"]
    mix = [py, str(HERE / "mix_episode.py")]

    def nxt(text: str) -> str:
        return next((ln for ln in text.splitlines() if ln.strip().startswith("next ")), "")

    made = run(mk + ["edit/ep02_recap.edl.json"], root)
    first = nxt(run(status + ["edit/ep02_recap.edl.json"], root).stdout)
    if made.returncode != 0 or "retime_subtitles.py" not in first or "--out subs/ep02_recap" not in first or "subs/ep01" in first:
        notes.append(f"the lines of a list named ep02_recap: the overview proposes {first.strip()[:220]!r}")
    run([py, str(HERE / "retime_subtitles.py"), "edit/ep02_recap.edl.json", "--out", "subs/ep02_recap", "--aligner", "units",
         "--units-dir", "units"], root)
    second = nxt(run(status + ["edit/ep02_recap.edl.json"], root).stdout)
    if "mix_episode.py" not in second or "--out final/ep02_recap.mp4" not in second or "--ass subs/ep02_recap.ass" not in second \
            or "final/ep01.mp4" in second:
        notes.append(f"the film of a list named ep02_recap: the overview proposes {second.strip()[:240]!r}")
    # the recap mixed over the episode's film: refused, the film stays; a film of its own is mixed without a word about it
    film = root / "final/ep01.mp4"
    was = film.read_bytes()
    over = run(mix + ["edit/ep02_recap.edl.json", "--out", "final/ep01.mp4", "--ass", "subs/ep02_recap.ass", "--preset", "ultrafast"], root)
    if over.returncode != 2 or "is the film of another edit list (edit/ep01.edl.json" not in over.stderr \
            or "--replace-film" not in over.stderr or film.read_bytes() != was:
        notes.append(f"the recap mixed over the episode's film: exit {over.returncode}, the film "
                     f"{'as it was' if film.read_bytes() == was else 'REPLACED'}: {(over.stderr.strip() or over.stdout.strip())[-260:]}")
    own = run(mix + ["edit/ep02_recap.edl.json", "--out", "final/ep02_recap.mp4", "--ass", "subs/ep02_recap.ass", "--preset",
                     "ultrafast"], root)
    seen = run(status + ["edit/ep02_recap.edl.json"], root).stdout
    if own.returncode != 0 or "is the film of another edit list" in own.stdout + own.stderr \
            or "final/ep02_recap.mp4 belongs to this cut" not in seen:
        notes.append(f"the recap's own film: exit {own.returncode}: {(own.stderr.strip() or seen.strip())[-260:]}")
    # ... and mixing a list again over its OWN film is what every re-mix does; said on purpose, another list's is replaced
    again = run(mix + ["edit/ep02_recap.edl.json", "--out", "final/ep02_recap.mp4", "--ass", "subs/ep02_recap.ass", "--preset",
                       "ultrafast", "--dry-run"], root)
    shutil.copyfile(film, root / "final/spare.mp4")
    shutil.copyfile(root / "final/ep01.mix.report.json", root / "final/spare.mix.report.json")
    told = run(mix + ["edit/ep02_recap.edl.json", "--out", "final/spare.mp4", "--ass", "subs/ep02_recap.ass", "--preset", "ultrafast",
                      "--replace-film"], root)
    try:
        rep = json.loads((root / "final/spare.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    if again.returncode != 0 or "another edit list" in again.stdout + again.stderr or told.returncode != 0 \
            or "ep02_recap" not in json.dumps(rep.get("edl") or rep.get("edit_list") or rep, ensure_ascii=False)[:4000]:
        notes.append(f"a list mixed again over its own film (dry run): exit {again.returncode}; --replace-film over another "
                     f"list's: exit {told.returncode}: {(told.stderr.strip() or told.stdout.strip())[-200:]}")
    # a file name with a space in it: the commands of the overview can be run as they are printed
    spaced = run(mk + ["edit/ep01 trailer.edl.json"], root)
    line = nxt(run(status + ["edit/ep01 trailer.edl.json"], root).stdout)
    if spaced.returncode != 0 or '"edit/ep01 trailer.edl.json"' not in line or '--out "subs/ep01 trailer"' not in line:
        notes.append(f"a list in a file whose name holds a space: the overview proposes {line.strip()[:240]!r}")
    # the episode's own list is as it was through all of it
    mine = run([py, str(HERE / "project_status.py"), "episodes/ep01.json"], root).stdout
    if "final/ep01.mp4 belongs to this cut" not in mine or "--out subs/ep01 " in nxt(mine) + " ":
        notes.append(f"the episode's own film beside the recap: {mine.strip()[-260:]}")
    return notes


def case_subtitle_sets(root: Path) -> list[str]:
    """Two sets of subtitle files for one film - Chinese, and both languages under another prefix. Each .ass says which
    cut it was timed for, so the set that was not written again after the cut changed is named by the mix and by the
    overview; the command that writes it again keeps --bilingual."""
    py, notes = sys.executable, []
    edl_path, ep_path = root / "edit/ep01.edl.json", root / "episodes/ep01.json"
    ep = json.loads(ep_path.read_text(encoding="utf-8"))
    for seg in ep["segments"]:
        for shot in seg.get("shots") or []:
            for d in shot.get("dialogue") or []:
                d["en"] = "Let us begin."
    ep_path.write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--aligner", "units", "--units-dir", "units", "--out"]
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--preset", "ultrafast"]
    add = [py, str(HERE / "add_titles.py"), "edit/ep01.edl.json"]
    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]

    def ass(name: str) -> str:
        f = root / f"subs/{name}.ass"
        return f.read_text(encoding="utf-8-sig") if f.is_file() else ""

    def said(lines: str, start: str) -> str:
        return next((ln for ln in lines.splitlines() if ln.strip().startswith(start)), "")

    def first_time(name: str) -> str:
        return next((ln.split(",")[1] for ln in ass(name).splitlines() if ln.startswith("Dialogue:")), "")

    run(sub + ["subs/ep01"], root)
    run(mix + ["--out", "final/ep01.mp4", "--ass", "subs/ep01.ass"], root)
    two = run(sub + ["subs/ep01_bi", "--bilingual"], root)
    run(mix + ["--out", "final/ep01_bi.mp4", "--ass", "subs/ep01_bi.ass"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    stamp_zh = [ln for ln in ass("ep01").splitlines() if ln.startswith("; h3-")]
    stamp_bi = [ln for ln in ass("ep01_bi").splitlines() if ln.startswith("; h3-")]
    seen = run(status, root).stdout
    if two.returncode != 0 or len(stamp_zh) != 2 or len(stamp_bi) != 2 or stamp_zh[0] != stamp_bi[0] or not stamp_zh[0].startswith("; h3-cut: ") \
            or stamp_zh[1] != "; h3-text: zh" or stamp_bi[1] != "; h3-text: zh+en" or (edl.get("subtitles") or {}).get("bilingual") is not True \
            or ass("ep01_bi").count("{\\rEn}") != ass("ep01").count("Dialogue:") or not ass("ep01").count("Dialogue:") \
            or "final/ep01_bi.mp4 (subtitles subs/ep01_bi.ass) - belongs to this cut" not in seen:
        notes.append(f"two sets of subtitle files: stamps {stamp_zh} / {stamp_bi}, the record says bilingual "
                     f"{(edl.get('subtitles') or {}).get('bilingual')}: {said(seen, 'also mixed').strip()[:200]}")
    # a card between the two segments: the film is longer, the line of s02 moves; the command that is printed writes the
    # set the list recorded last - with --bilingual - and says that another set needs its own run
    carded = run(add + ["--card-after", "s01", "三年后"], root)
    line = said(carded.stdout, "python")
    if "--out subs/ep01_bi --bilingual" not in line or "A second set of subtitle files" not in line:
        notes.append(f"the command add_titles.py prints after a card: {line.strip()[:260]!r}")
    # one set is written again and its film mixed; the other set is forgotten
    old_time = first_time("ep01_bi")
    run(sub + ["subs/ep01"], root)
    run(mix + ["--out", "final/ep01.mp4", "--ass", "subs/ep01.ass"], root)
    seen = run(status, root).stdout
    other = said(seen, "also mixed")
    if "timed for this cut" not in said(seen, "subtitles") or "final/ep01.mp4 belongs to this cut" not in said(seen, "mix ") \
            or "!!" not in other or "write that again first" not in other or "--out subs/ep01_bi --bilingual" not in other:
        notes.append(f"one set written again, the other forgotten: {said(seen, 'subtitles').strip()[:80]!r} / "
                     f"{said(seen, 'mix ').strip()[:100]!r} / {other.strip()[:320]!r}")
    # the forgotten set mixed as it is: the mix says whose times these are, and the overview does not call that film good
    stale = run(mix + ["--out", "final/ep01_bi.mp4", "--ass", "subs/ep01_bi.ass"], root)
    seen = run(status, root).stdout
    other = said(seen, "also mixed")
    warned = [ln for ln in stale.stdout.splitlines() if ln.startswith("WARN") and "was timed for another cut of this edit list" in ln]
    if stale.returncode not in (0, 4) or len(warned) != 1 or "--out subs/ep01_bi --bilingual" not in warned[0] \
            or first_time("ep01_bi") != old_time or first_time("ep01") == old_time \
            or "the subtitles in final/ep01_bi.mp4 (subs/ep01_bi.ass) were timed for another cut" not in other \
            or "belongs to this cut" in other:
        notes.append(f"a film mixed with the set that was not written again: exit {stale.returncode}, {len(warned)} warning(s) "
                     f"about it, the line of the overview {other.strip()[:260]!r}; first subtitle at {first_time('ep01_bi')} "
                     f"(the set written again: {first_time('ep01')})")
    # written again the way the command says: both languages, the new time, and the film is this cut's
    run(sub + ["subs/ep01_bi", "--bilingual"], root)
    fresh = run(mix + ["--out", "final/ep01_bi.mp4", "--ass", "subs/ep01_bi.ass"], root)
    seen = run(status, root).stdout
    if "was timed for another cut" in fresh.stdout or first_time("ep01_bi") != first_time("ep01") \
            or "final/ep01_bi.mp4 (subtitles subs/ep01_bi.ass) - belongs to this cut" not in seen:
        notes.append(f"the second set written again: first subtitle at {first_time('ep01_bi')} / {first_time('ep01')}: "
                     f"{said(seen, 'also mixed').strip()[:200]!r}")
    # the card made again with another background and the same length: no line moves - nothing to time again; a
    # longer card moves them
    frozen = run(add + ["--card-after", "s01", "三年后", "--background", "freeze"], root)
    seen = run(status, root).stdout
    longer = run(add + ["--card-after", "s01", "三年后", "--background", "freeze", "--seconds", "3"], root)
    after = run(status, root).stdout
    if frozen.returncode != 0 or "retime_subtitles.py" in frozen.stdout or "timed for this cut" not in said(seen, "subtitles") \
            or "retime_subtitles.py" not in longer.stdout or "!!" not in said(after, "subtitles"):
        notes.append(f"a card made again with another background: add_titles.py "
                     f"{'asks for' if 'retime_subtitles.py' in frozen.stdout else 'does not ask for'} the lines to be timed again, "
                     f"the overview says {said(seen, 'subtitles').strip()[:90]!r}; made longer: "
                     f"{said(after, 'subtitles').strip()[:90]!r}")
    # both languages written again WITHOUT the option: the file loses a row, and the run says so
    lost = run(sub + ["subs/ep01_bi"], root)
    if "held both languages" not in lost.stdout or "--bilingual" not in lost.stdout or ass("ep01_bi").count("Dialogue:") != 1 \
            or "{\\rEn}" in ass("ep01_bi") or "held both languages" in run(sub + ["subs/ep01_bi"], root).stdout:
        notes.append(f"a two-language file written again without --bilingual: {ass('ep01_bi').count('Dialogue:')} line(s) left, the "
                     f"English {'still in it' if '{' + chr(92) + 'rEn}' in ass('ep01_bi') else 'gone'}: "
                     f"{[ln for ln in lost.stdout.splitlines() if ln.startswith('WARN')][:2]}")
    return notes


def case_texts_that_meet(root: Path) -> list[str]:
    """Texts that meet each other or the edge of the frame: a title and a caption at the same time, a title in Latin
    letters wider than the frame, a caption longer than its entry, a caption on a cut - and an entry cut backwards."""
    py, notes = sys.executable, []
    edl_path = root / "edit/ep01.edl.json"
    base = edl_path.read_bytes()
    add = [py, str(HERE / "add_titles.py"), "edit/ep01.edl.json"]
    sub = [py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"]
    mix = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.ass", "--preset", "ultrafast", "--out", "final/ep01.mp4"]

    def frames(sid: str, a: int, b: int) -> None:
        edl = json.loads(edl_path.read_text(encoding="utf-8"))
        seg = next(s for s in edl["segments"] if s["id"] == sid)
        seg["in_frame"], seg["out_frame"] = a, b
        edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")

    # the defaults collide: a title shows from 0.6 to 3.0 s, a caption on the first segment from 0 to 2 s. (They are set
    # in a font this machine does not have: the renderer takes another one without a word, so the tools say it.)
    named = run(add + ["--title", "霜刃", "--sub", "第 1 集", "--caption", "s01", "三年前", "--font", "No Such Font H3"], root)
    run(sub, root)
    mixed = run(mix, root)
    missing = ("title font \"No Such Font H3\" is not installed", "no font with Chinese glyphs was found")
    if not any(m in named.stdout for m in missing) or not any(m in mixed.stdout + mixed.stderr for m in missing):
        notes.append(f"titles in a font that is not installed: add_titles.py "
                     f"{[ln.strip()[:140] for ln in named.stdout.splitlines() if ln.startswith('WARN')]}, mix_episode.py "
                     f"{[ln.strip()[:140] for ln in (mixed.stdout + mixed.stderr).splitlines() if 'font' in ln][:2]}")
    # one --time cannot be the time of a title (seconds of the film) and of a caption (seconds of its segment): refused,
    # nothing written - it used to go to the title alone, the caption keeping 0 to 2 s. --pos is said on each text it moves
    held = edl_path.read_bytes()
    both = run(add + ["--title", "霜刃", "--caption", "s02", "三年后", "--time", "0,4"], root)
    low = run(add + ["--caption", "s02", "三年后", "--time", "0.5,1.5", "--pos", "bottom", "--dry-run"], root)
    if both.returncode == 0 or "--time with --title and --caption in one run" not in both.stderr or edl_path.read_bytes() != held \
            or "shows from 0.5 to 1.5 s of s02, placed at the bottom" not in low.stdout:
        notes.append(f"--time with a title and a caption in one run: exit {both.returncode}, the edit list "
                     f"{'as it was' if edl_path.read_bytes() == held else 'CHANGED'}: {both.stderr.strip()[:120]!r}; a caption with "
                     f"--time and --pos: {[ln.strip()[:120] for ln in low.stdout.splitlines() if '三年后' in ln][:1]}")
    if importlib.util.find_spec("pyJianYingDraft"):
        (root / "drafts").mkdir(exist_ok=True)
        out = run([py, str(HERE / "export_capcut_draft.py"), "edit/ep01.edl.json", "--drafts", "drafts", "--report",
                   "final/ep01.mix.report.json", "--overwrite"], root)
        try:
            draft = json.loads((root / "drafts/ep01/draft_content.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            draft = {}
        spans = {t.get("name"): [(s["target_timerange"]["start"], s["target_timerange"]["duration"]) for s in t.get("segments") or []]
                 for t in draft.get("tracks") or [] if t.get("type") == "text" and str(t.get("name")).startswith("titles")}
        if out.returncode != 0 or spans != {"titles": [(0, 2_000_000)], "titles_2": [(600_000, 2_400_000)]} \
                or "2 text(s) on 2 tracks of their own (`titles`, `titles_2`" not in out.stdout:
            notes.append(f"a title and a caption at the same time in the editor draft: exit {out.returncode}, text tracks {spans} "
                         f"(the film shows the caption for 2 s and the title for 2.4 s): "
                         f"{[ln.strip()[:150] for ln in out.stdout.splitlines() if 'titles:' in ln]}")
        # the draft carries the titles as texts of its own: a title changed afterwards leaves it behind, like the film
        status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]
        fresh = next((ln for ln in run(status, root).stdout.splitlines() if ln.strip().startswith("export")), "")
        run(add + ["--title", "霜刃二"], root)
        behind = next((ln for ln in run(status, root).stdout.splitlines() if ln.strip().startswith("export")), "")
        if "made from this cut" not in fresh or "a title (its words, time, place or font) changed since it was exported" not in behind:
            notes.append(f"the editor draft after a title was changed: before {fresh.strip()[:120]!r}, after {behind.strip()[:200]!r}")
    # a title in Latin letters: broken between words, never inside one that fits; its second line is wrapped too
    edl_path.write_bytes(base)
    sys.path.insert(0, str(HERE / "h3lib"))
    import titles as title_lib
    problems = []
    for w, h in ((1920, 1080), (1080, 1920)):
        lay = title_lib.layout(w, h)
        room = w - lay["left"] - lay["right"]
        for text in ("The Frost Blade Returns Again", "Frost Blade 第一集", "霜刃归来之风雪夜归人一二三四五六七八九十"):
            rows = title_lib.wrap_lines(text, room, lay["title"], round(14 * lay["k"]))
            words = text.split(" ")
            if any(title_lib.text_px(r, lay["title"], round(14 * lay["k"])) > room * 1.001 for r in rows) \
                    or "".join(rows).replace(" ", "") != text.replace(" ", "") \
                    or (" " in text and any(piece not in words and not all(ord(c) > 0x2E7F for c in piece)
                                            for r in rows for piece in r.split(" "))):
                problems.append(f"{w}x{h} {text!r} -> {rows}")
        one = title_lib.wrap_lines("霜刃", room, lay["title"], round(14 * lay["k"]))
        cut = title_lib.wrap_lines("Supercalifragilisticexpialidocious" * 2, room, lay["title"], round(14 * lay["k"]))
        if one != ["霜刃"] or len(cut) < 2 or "".join(cut) != "Supercalifragilisticexpialidocious" * 2:
            problems.append(f"{w}x{h}: a short title {one}, one long word on {len(cut)} line(s)")
    item = {"kind": "title", "text": "Frost Blade", "sub": "Episode 1: the long way home again and again", "pos": "top",
            "start": 0.0, "end": 3.0, "at": "start"}
    title_lib.write_ass(root / "logs/wrapped.ass", [item], 1080, 1920)
    shown = next((ln for ln in (root / "logs/wrapped.ass").read_text(encoding="utf-8-sig").splitlines() if ln.startswith("Dialogue:")), "")
    second = shown.split("}")[-1] if shown else ""
    if problems or r"\N" not in second or any(piece not in item["sub"].split(" ") for row in second.split(r"\N") for piece in row.split(" ")):
        notes.append(f"titles wider than the frame: {problems[:3]}; the second line as it is drawn in 1080x1920: {second!r}")
    said = run(add + ["--title", "The Frost Blade Returns Again", "--sub", "Episode 1: the long way home again and again and again"], root)
    clip = json.loads(base.decode("utf-8"))["segments"][0]["video"]
    cover = run([py, str(HERE / "make_cover.py"), "--from", clip, "--at", "1.0", "--title", "The Frost Blade Returns",
                 "--sub", "Episode 1: the long way home again", "--out", "covers/long", "--shapes", "16x9,9x16"], root)
    plain = run([py, str(HERE / "make_cover.py"), "--from", clip, "--at", "1.0", "--title", "霜刃", "--sub", "第 1 集",
                 "--out", "covers/short", "--shapes", "9x16"], root)
    if "it is drawn on 2 lines, broken between words" not in said.stdout or "the second line" not in said.stdout \
            or "note  9x16: the title is drawn on" not in cover.stdout or "(broken between words)" not in cover.stdout \
            or "is drawn on" in plain.stdout:
        notes.append(f"what is said about a title that does not fit: add_titles.py "
                     f"{[ln.strip()[:120] for ln in said.stdout.splitlines() if ln.startswith('note')]}, make_cover.py "
                     f"{[ln.strip()[:120] for ln in cover.stdout.splitlines() if ln.startswith('note')]}; a short title: "
                     f"{[ln.strip()[:80] for ln in plain.stdout.splitlines() if ln.startswith('note')]}")
    # a caption on an entry one second long: it ends with the entry - the card behind it shows its own text alone
    edl_path.write_bytes(base)
    frames("s01", 2, 26)
    short = run(add + ["--caption", "s01", "北京", "--card-after", "s01", "三年后"], root)
    listed = run(add + ["--list"], root).stdout
    row = next((ln for ln in listed.splitlines() if "caption" in ln and "北京" in ln), "")
    if "a caption ends with its entry" not in short.stdout or "0.000s -   1.000s" not in row or "its entry s01" not in listed:
        notes.append(f"a caption on an entry shorter than the caption: {row.strip()[:120]!r}; add_titles.py said "
                     f"{[ln.strip()[:160] for ln in short.stdout.splitlines() if '北京' in ln][:2]}")
    # a caption that starts exactly on a cut is marked once in the timeline, on the clip it shows over - and so is a
    # title that runs on over the next clip (here from s01 into the card): one marker, on the clip it starts over
    edl_path.write_bytes(base)
    frames("s01", 2, 33)
    run(add + ["--title", "霜刃", "--card-after", "s01", "三年后", "--caption", "s02", "北京"], root)
    if importlib.util.find_spec("opentimelineio"):
        out = run([py, str(HERE / "export_otio.py"), "edit/ep01.edl.json", "--out", "edit/ep01"], root)
        timeline = (root / "edit/ep01.otio").read_text(encoding="utf-8") if (root / "edit/ep01.otio").is_file() else ""
        if out.returncode != 0 or "3 yellow marker(s)" not in out.stdout or timeline.count("CAPTION: 北京") != 1 \
                or timeline.count("TITLE: 霜刃") != 1:
            notes.append(f"a caption that starts on a cut and a title that runs over two clips, in the exported timeline: exit "
                         f"{out.returncode}, {timeline.count('CAPTION: 北京')} marker(s) for the caption, "
                         f"{timeline.count('TITLE: 霜刃')} for the title: "
                         f"{[ln.strip()[:120] for ln in out.stdout.splitlines() if 'marker' in ln][:1]}")
    # a freeze card that went stale: the command that makes it again is the card's own - length, darkness, place
    edl_path.write_bytes(base)
    run(add + ["--card-after", "s01", "三年后", "--seconds", "1", "--background", "freeze", "--dim", "0.2", "--pos", "bottom"], root)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    frames("s01", int(edl["segments"][0]["in_frame"]), int(edl["segments"][0]["out_frame"]) - 4)
    dry = run(mix + ["--dry-run"], root)
    repair = next((ln for ln in (dry.stdout + dry.stderr).splitlines() if "card_after_s01: this card holds the last frame" in ln), "")
    if '--card-after s01 "三年后" --seconds 1 --background freeze --dim 0.2 --pos bottom' not in repair:
        notes.append(f"the command that makes a stale card again: {repair.strip()[-200:]!r}")
    # an entry cut backwards (out_frame before in_frame): every tool that reads the list ends in one line that says so
    edl_path.write_bytes(base)
    frames("s02", 60, 40)
    was = edl_path.read_bytes()
    tools = {"the overview": [py, str(HERE / "project_status.py"), "episodes/ep01.json"],
             "add_titles.py": add + ["--end-card", "未完待续"], "retime_subtitles.py": sub,
             "export_otio.py": [py, str(HERE / "export_otio.py"), "edit/ep01.edl.json", "--out", "edit/back"],
             "mix_episode.py": mix + ["--dry-run"]}
    for name, cmd in tools.items():
        r = run(cmd, root)
        err = r.stderr.strip()
        if r.returncode != 2 or "Traceback" in err or "out_frame (40) must be greater than in_frame (60)" not in err \
                or len(err.splitlines()) > 3 or edl_path.read_bytes() != was:
            notes.append(f"an entry cut backwards, {name}: exit {r.returncode}, {'a traceback' if 'Traceback' in err else err[-160:]!r}"
                         + ("" if edl_path.read_bytes() == was else "; the edit list was CHANGED"))
    return notes


def case_freeze_card(root: Path) -> list[str]:
    """A card that holds the last frame of the segment before it: the frame is the clip's own - also for a clip that
    says it is BT.709 -, and under --match-scenes the card moves with the segment it holds."""
    py, notes = sys.executable, []
    edl_path = root / "edit/ep01.edl.json"
    add = [py, str(HERE / "add_titles.py"), "edit/ep01.edl.json"]
    mk = [py, str(HERE / "make_edl.py"), "episodes/ep01.json", "--out", "edit/ep01.edl.json"]
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    clip, last = edl["segments"][1]["video"], int(edl["segments"][1]["out_frame"]) - 1

    def card_gap() -> list:
        made = run(add + ["--end-card", "完", "--background", "freeze", "--dim", "0"], root)
        now = json.loads(edl_path.read_text(encoding="utf-8"))
        card = now["segments"][-1]
        if made.returncode != 0 or not isinstance(card.get("card"), dict):
            return []
        return plane_gap(yuv_frame(clip, last, root), yuv_frame(card["video"], 0, root))

    plain = card_gap()
    # the same pictures, now saying which matrix they are in (the tags a player reads): nothing about the frame changes
    tagged = run(["ffmpeg", "-v", "error", "-y", "-i", clip, "-c", "copy", "-bsf:v",
                  "h264_metadata=colour_primaries=1:transfer_characteristics=1:matrix_coefficients=1", "logs/tagged.mp4"], root)
    if tagged.returncode == 0 and (root / "logs/tagged.mp4").is_file():
        shutil.move(str(root / "logs/tagged.mp4"), str(root / clip))
        run(mk + ["--pick", f"s02={clip}"], root)
    told = card_gap()
    if not plain or not told or max(plain) > 0.5 or max(told) > 0.5:
        notes.append(f"a freeze card against the frame it holds (mean difference of Y, Cb, Cr in 8-bit steps; under 0.5 is the "
                     f"encoder alone): {plain} for the clip as it is, {told} for the same clip tagged BT.709"
                     + ("" if tagged.returncode == 0 else " (the tags could not be set here)"))
    # the segment the card holds is darker than its neighbour of the same scene: --match-scenes lifts it, and the card with it
    dark = run(["ffmpeg", "-v", "error", "-y", "-i", clip, "-vf", "format=gbrp,lutrgb=r=val*0.88:g=val*0.88:b=val*0.88,format=yuv420p",
                "-c:v", "libx264", "-crf", "10", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-c:a", "copy", "logs/dark.mp4"], root)
    if dark.returncode == 0:
        shutil.move(str(root / "logs/dark.mp4"), str(root / clip))
    run(mk + ["--pick", f"s02={clip}"], root)
    run(add + ["--end-card", "完", "--background", "freeze", "--dim", "0"], root)
    run([py, str(HERE / "retime_subtitles.py"), "edit/ep01.edl.json", "--out", "subs/ep01", "--aligner", "units", "--units-dir", "units"], root)
    film = run([py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--preset", "ultrafast", "--out", "final/matched.mp4",
                "--match-scenes"], root)
    now = json.loads(edl_path.read_text(encoding="utf-8"))
    first_of_card = sum(int(s["out_frame"]) - int(s["in_frame"]) for s in now["segments"][:-1])
    before, after = yuv_frame("final/matched.mp4", first_of_card - 1, root), yuv_frame("final/matched.mp4", first_of_card, root)
    step = abs(sum(before[0]) - sum(after[0])) / max(1, len(before[0])) if before and after else -1.0
    try:
        rep = json.loads((root / "final/matched.mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        rep = {}
    moved = "s02" in ((rep.get("match_scenes") or {}).get("fixes") or {})
    if film.returncode != 0 or not moved or not 0 <= step <= 1.5 or "card_end  holds the last frame of s02 and moves with it" not in film.stdout \
            or (rep.get("match_scenes") or {}).get("cards") != {"card_end": "s02"}:
        notes.append(f"--match-scenes with a freeze card behind a segment it moves: exit {film.returncode}, s02 "
                     f"{'moved' if moved else 'NOT moved'}, the mean brightness steps by {step:.2f} of 255 where the card begins "
                     f"(the card is the segment's last frame: no step), cards in the report "
                     f"{(rep.get('match_scenes') or {}).get('cards')}: {(film.stderr.strip() or film.stdout.strip())[-200:]}")
    return notes


def pcm16(path, cwd: Path, band: str = "") -> tuple[list, list]:
    """The two channels of a sound file as whole numbers of 16 bit at 48 kHz (through a filter, when one is given)."""
    import array
    args = ["ffmpeg", "-v", "error", "-i", str(path)] + (["-af", band] if band else []) + ["-f", "s16le", "-ac", "2", "-ar", "48000", "-"]
    raw = subprocess.run(args, cwd=cwd, capture_output=True).stdout
    a = array.array("h")
    a.frombytes(raw[:len(raw) // 4 * 4])
    if sys.byteorder == "big":
        a.byteswap()
    return list(a[0::2]), list(a[1::2])


def level_db(xs: list) -> float:
    import math
    return 10 * math.log10(max(sum(v * v for v in xs) / max(1, len(xs)), 1e-9) / 32768.0 ** 2)


def lufs_of(path, cwd: Path, band: str = "") -> float:
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af", (band + "," if band else "") + "ebur128", "-f", "null", "-"], cwd)
    found = re.findall(r"I:\s+(-?[\d.]+) LUFS", r.stderr)
    return float(found[-1]) if found else 0.0


def case_ambience(root: Path) -> list[str]:
    """A room tone made from noise: the same file for the same seed, at the level the tool states, with an end that
    runs on into its beginning; the edit list gets its entry, the mix lays the bed under the scene at the level the
    tool names and loops it; what cannot be done is refused before anything is written."""
    import hashlib
    py, notes = sys.executable, []
    amb = [py, str(HERE / "make_ambience.py")]
    edl_path = root / "edit/ep01.edl.json"
    before = json.loads(edl_path.read_text(encoding="utf-8"))
    band = "highpass=f=150,lowpass=f=6500"                    # what mix_episode.py keeps of a bed

    def sha(name: str) -> str:
        f = root / name
        return hashlib.sha256(f.read_bytes()).hexdigest() if f.is_file() else ""

    status = [py, str(HERE / "project_status.py"), "episodes/ep01.json"]

    def row(text: str) -> str:
        return next((ln.strip() for ln in text.splitlines() if ln.strip().startswith("ambience ")), "")

    bare = row(run(status, root).stdout)
    if "none in the edit list (optional)" not in bare or "make_ambience.py --list" not in bare.replace('"', "") \
            or "--out audio/ep01/amb_room.wav --edl edit/ep01.edl.json --scene room" not in bare:
        notes.append(f"the overview of a cut without a bed (expected: none, optional, and the command that makes one for the scene of this "
                     f"cut): {bare[:400]}")
    listed = run(amb + ["--list"], root)
    names = [ln.split()[0] for ln in listed.stdout.splitlines()[1:] if ln[:1].isalpha()]
    if listed.returncode != 0 or len(names) < 8 or "room" not in names or "not listened to" not in listed.stdout:
        notes.append(f"--list: exit {listed.returncode}, recipes {names}: {listed.stdout.strip()[-200:]}")
    # the bed of the scene, shorter than the scene (7.8 s) so that the mix has to loop it
    made = run(amb + ["room", "--out", "audio/amb/room.wav", "--seconds", "6", "--edl", "edit/ep01.edl.json", "--scene", "room"], root)
    now = json.loads(edl_path.read_text(encoding="utf-8")) if edl_path.is_file() else {}
    probe = run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate,channels:format=duration", "-of", "json",
                 "audio/amb/room.wav"], root)
    try:
        info = json.loads(probe.stdout)
        shape = (info["streams"][0]["codec_name"], info["streams"][0]["sample_rate"], info["streams"][0]["channels"],
                 round(float(info["format"]["duration"]), 3))
    except (ValueError, KeyError, IndexError):
        shape = ()
    if made.returncode != 0 or shape != ("pcm_s16le", "48000", 2, 6.0) or now.get("ambience") != {"room": {"file": "audio/amb/room.wav", "gain_db": -28.0}} \
            or now.get("segments") != before.get("segments") or "mix again" not in made.stdout or "not listened to" not in made.stdout:
        notes.append(f"a bed for the scene: exit {made.returncode}, the file is {shape} (expected pcm_s16le, 48000, 2 channels, 6.0 s), the edit "
                     f"list's ambience {now.get('ambience')}, its entries {'as they were' if now.get('segments') == before.get('segments') else 'CHANGED'}: "
                     f"{(made.stderr.strip() or made.stdout.strip())[-240:]}")
    told = run(status, root).stdout
    if "a bed under every scene" not in row(told) or "was mixed before the sound in the edit list changed" not in told \
            or "mix_episode.py edit/ep01.edl.json --out final/ep01.mp4" not in told.replace('"', ""):
        notes.append(f"the overview once the scene has its bed (expected: a bed under every scene, the film called older than the sound in "
                     f"the edit list, and the command that mixes it again): {row(told)[:200]} | "
                     f"{next((ln.strip()[:200] for ln in told.splitlines() if ln.strip().startswith('mix ')), '')}")
    first = sha("audio/amb/room.wav")
    again = run(amb + ["room", "--out", "audio/amb/room.wav", "--seconds", "6", "--edl", "edit/ep01.edl.json", "--scene", "room"], root)
    other = run(amb + ["room", "--out", "audio/amb/seed2.wav", "--seconds", "6", "--seed", "2"], root)
    if again.returncode != 0 or not first or sha("audio/amb/room.wav") != first or sha("audio/amb/seed2.wav") in ("", first) \
            or "written over" not in again.stdout or '"ambience": {"<scene id>": {"file": "audio/amb/seed2.wav", "gain_db": -28.0}}' not in other.stdout:
        notes.append(f"the same recipe, length and seed a second time: exit {again.returncode}, the file is "
                     f"{'the same' if first and sha('audio/amb/room.wav') == first else 'ANOTHER'} (expected: the same, byte for byte); with "
                     f"--seed 2 it is {'another' if sha('audio/amb/seed2.wav') not in ('', first) else 'THE SAME or missing'}; without --edl the "
                     f"entry is printed: {other.stdout.strip()[-200:]}")
    # the level the tool states, and a level that stays what it is where the end is folded over the beginning
    loud = lufs_of("audio/amb/room.wav", root, band)
    left, right = pcm16("audio/amb/room.wav", root)
    fold, body = level_db(left[24000:72000]), level_db(left[96000:])
    if abs(loud + 20.0) > 0.5 or abs(fold - body) > 1.5 or len(left) != 288000:
        notes.append(f"the level of the bed: {loud:.1f} LUFS in the band the mix keeps (expected -20 within 0.5), {len(left)} samples (expected "
                     f"288000); the middle second of the folded part is at {fold:.1f} dB, the rest at {body:.1f} dB (expected the same within "
                     f"1.5: the two halves of the fold are unrelated noise, and their powers add)")
    n, ml, mr = max(1, len(left)), sum(left) / max(1, len(left)), sum(right) / max(1, len(right))
    width = sum((a - ml) * (b - mr) for a, b in zip(left, right)) / max(1e-9, (sum((a - ml) ** 2 for a in left) * sum((b - mr) ** 2 for b in right)) ** 0.5)
    if not 0.4 < width < 0.85:
        notes.append(f"left against right: the two channels of the bed go together by {width:.2f} of 1 over {n} samples (expected about 0.64: "
                     f"a part they share, so that nothing is lost when a phone adds them up, and a part of each one's own, so that the bed "
                     f"has width; 1.00 is the same sound twice)")
    run(amb + ["waves", "--out", "audio/amb/waves.wav", "--seconds", "8"], root)
    sea = pcm16("audio/amb/waves.wav", root)[0]
    swell = level_db(sea[72000:120000]) - level_db(sea[264000:312000]) if len(sea) == 384000 else 0.0
    if not 5.0 < swell < 10.0:
        notes.append(f"a recipe that rises and falls (waves, 8 s): the second around 2 s is {swell:.1f} dB over the second around 6 s (expected "
                     f"5-10: one whole turn in the file, the crest a quarter in and the trough three quarters in - a whole number of turns, so "
                     f"that the level at the end is the level at the beginning)")
    # the join of the loop: from the last sample to the first is a step like any other in the file
    joins = []
    for seed in (1, 2, 3, 4):
        name = "audio/amb/room.wav" if seed == 1 else f"audio/amb/j{seed}.wav"
        if seed > 2:
            run(amb + ["room", "--out", name, "--seconds", "6", "--seed", str(seed)], root)
        if seed == 2:
            name = "audio/amb/seed2.wav"
        for chan in pcm16(name, root):
            steps = sorted(abs(b - a) for a, b in zip(chan, chan[1:]))
            usual = steps[int(len(steps) * 0.999)] if steps else 0
            joins.append(round(abs(chan[0] - chan[-1]) / max(1, usual), 2) if chan else 99.0)
    if len(joins) != 8 or max(joins) > 1.5:
        notes.append(f"the join of the loop (the step from the last sample to the first, as a multiple of the step that 999 of 1000 steps inside "
                     f"the file stay under; two channels of four seeds): {joins} - expected all under 1.5; a file whose end does not run on "
                     f"into its beginning gives several times that, and a click every time the mix starts it again")
    # in the mix: under the whole scene, at the level the tool names, and looped where the file ends
    mix = run([py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.ass", "--preset", "ultrafast", "--out",
               "final/ep01.mp4", "--stems-out", "stems"], root)
    stem = root / "stems/ep01.effects.wav"
    in_mix = lufs_of(stem, root) if stem.is_file() else 0.0
    bed = pcm16(stem, root)[0] if stem.is_file() else []
    around = [round(level_db(bed[a:b]), 1) for a, b in ((48000, 240000), (278400, 288000), (288000, 297600), (297600, 345600))] if len(bed) > 345600 else []
    if mix.returncode != 0 or abs(in_mix + 48.0) > 1.5 or not around or max(around) - min(around) > 3.0:
        notes.append(f"the bed in the mix: exit {mix.returncode}, the effects stem is at {in_mix:.1f} LUFS (the tool said about -48: the file's "
                     f"-20 and gain_db -28), its level in dB at 1-5 s, in the 0.2 s before the file's end at 6 s, in the 0.2 s after it and "
                     f"at 6.2-7.2 s: {around} (expected within 3 dB of each other: the bed goes on when the file is over): "
                     f"{(mix.stderr.strip() or mix.stdout.strip())[-200:]}")
    # what is refused, before a file is written or the edit list is touched
    kept = edl_path.read_text(encoding="utf-8")
    refused = {
        "a scene the list does not have": (["rain", "--out", "audio/amb/no1.wav", "--edl", "edit/ep01.edl.json", "--scene", "street"], "its scenes are: room"),
        "a second bed for a scene that has one": (["rain", "--out", "audio/amb/no2.wav", "--edl", "edit/ep01.edl.json", "--scene", "room"], "--replace"),
        "--edl without --scene": (["rain", "--out", "audio/amb/no3.wav", "--edl", "edit/ep01.edl.json"], "go together"),
        "a storyboard where the edit list belongs": (["rain", "--out", "audio/amb/no4.wav", "--edl", "episodes/ep01.json", "--scene", "room"], "is not an edit list"),
        "a recipe that is not in the list": (["thunder", "--out", "audio/amb/no5.wav"], "there are: room"),
        "a file that is not a .wav": (["rain", "--out", "audio/amb/no6.mp3"], "ends in .wav"),
        "a length under what the fold needs": (["rain", "--out", "audio/amb/no7.wav", "--seconds", "3"], "between 6 and 600"),
        "a list that is not there": (["rain", "--out", "audio/amb/no8.wav", "--edl", "edit/none.edl.json", "--scene", "room"], "edit/none.edl.json"),
    }
    for what, (args, word) in refused.items():
        r = run(amb + args, root)
        text = r.stderr.strip() or r.stdout.strip()
        if r.returncode != 2 or word not in text or "Traceback" in text or len(text.splitlines()) != 1 or (root / args[2]).exists() \
                or edl_path.read_text(encoding="utf-8") != kept:
            notes.append(f"{what}: exit {r.returncode} (expected 2, one line that holds \"{word}\", no file written, the edit list as it was): "
                         f"{text[-240:]}{' - the file WAS written' if (root / args[2]).exists() else ''}")
    swapped = run(amb + ["rain", "--out", "audio/amb/rain.wav", "--seconds", "6", "--edl", "edit/ep01.edl.json", "--scene", "room", "--replace",
                         "--gain-db", "-30"], root)
    now = json.loads(edl_path.read_text(encoding="utf-8"))
    if swapped.returncode != 0 or now.get("ambience") != {"room": {"file": "audio/amb/rain.wav", "gain_db": -30.0}} \
            or "in the place of audio/amb/room.wav" not in swapped.stdout or abs(lufs_of("audio/amb/rain.wav", root, band) + 20.0) > 0.5:
        notes.append(f"--replace with --gain-db: exit {swapped.returncode}, the edit list's ambience {now.get('ambience')}, the new file at "
                     f"{lufs_of('audio/amb/rain.wav', root, band):.1f} LUFS in the band (expected -20): {(swapped.stderr.strip() or swapped.stdout.strip())[-240:]}")
    # a line spoken again by the user mutes the clip's own room for its length: with a bed under the scene nothing is said,
    # without one the mix names the command that makes it
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "anullsrc=r=48000:cl=mono:d=0.3", "-f", "lavfi", "-i",
         "sine=frequency=1250:sample_rate=48000:duration=0.9", "-filter_complex", "[0:a][1:a]concat=n=2:v=0:a=1,volume=0.5[a]",
         "-map", "[a]", "audio/line.wav"], root)
    now["segments"][1]["lines"][0]["audio"] = "audio/line.wav"
    edl_path.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
    dry = [py, str(HERE / "mix_episode.py"), "edit/ep01.edl.json", "--ass", "subs/ep01.ass", "--out", "final/ep01.mp4", "--dry-run"]
    with_bed = run(dry, root)
    now.pop("ambience")
    edl_path.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
    without = run(dry, root)
    said = next((ln for ln in (without.stdout + without.stderr).splitlines() if "room is muted too" in ln), "")
    if "room is muted too" in with_bed.stdout + with_bed.stderr or "is spoken by audio/line.wav" not in with_bed.stdout \
            or "make_ambience.py room --out audio/ep01/amb_room.wav --edl edit/ep01.edl.json --scene room" not in said:
        notes.append(f"a recorded line and the room under it: with a bed under the scene the mix "
                     f"{'still warns of a muted room' if 'room is muted too' in with_bed.stdout + with_bed.stderr else 'says nothing of the room'} "
                     f"(expected: nothing); without one it says (expected: the command that makes a bed for the scene): {said[-330:] or '(nothing)'}")
    now["ambience"] = {"room": {"file": "audio/amb/gone.wav", "gain_db": -28.0}}
    edl_path.write_text(json.dumps(now, ensure_ascii=False, indent=1), encoding="utf-8")
    lost = row(run(status, root).stdout)
    if "room: audio/amb/gone.wav" not in lost or "NOT ON DISK" not in lost:
        notes.append(f"the overview of a bed whose file is gone (expected: the scene, the file, NOT ON DISK): {lost[:200]}")
    return notes


def case_review_card(root: Path) -> list[str]:
    """The storyboard held against the picture, shot by shot: with --episode the legend of a contact sheet says where
    each shot is in the clip, which frames show it and what the storyboard asks of it; --card draws that - a row of
    frames per shot, in the order of the clip, with the text under it."""
    py, notes = sys.executable, []
    board = json.loads((root / "episodes/ep01.json").read_text(encoding="utf-8"))
    seg = next(s for s in board["segments"] if s["id"] == "s01")
    seg["shots"] = [
        {"index": 1, "start": 0, "framing": "a wide shot of the room", "camera": "The camera holds a static shot.",
         "action": "{hero} walks from the door to the window.", "on_screen_characters": ["hero"]},
        {"index": 2, "start": 1.5, "framing": "a close-up of the face of {hero}", "lens": "85mm", "camera": "The camera pushes in slowly.",
         "action": "{hero} looks out and breathes in.", "performance": "His jaw tightens.",
         "dialogue": [{"speaker": "hero", "language": "Chinese", "text": "天亮之前我得走。", "delivery": "quietly"}], "on_screen_characters": ["hero"]},
        {"index": 3, "start": 3.0, "framing": "a wide shot from behind {hero}", "camera": "The camera holds a static shot.",
         "action": "{hero} turns from the window.", "lighting": "Grey light from the window.", "on_screen_characters": ["hero"]}]
    seg["end_state"] = "{hero} stands with his back to the window."
    seg["continuity"] = "@observed the coat is unchanged"
    (root / "episodes/card.json").write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
    name = next((c.get("name") for c in board.get("characters") or [] if c.get("id") == "hero"), "hero")

    def clip(folder: str, parts: list[tuple[str, float]], size: str = "1344x768") -> str:
        """A clip of plain colours, one per shot: what is where on a card can be read from the colours."""
        dest = root / folder
        dest.parent.mkdir(parents=True, exist_ok=True)
        args = ["ffmpeg", "-v", "error", "-y"]
        for colour, seconds in parts:
            args += ["-f", "lavfi", "-i", f"color=c={colour}:s={size}:r=24:d={seconds}"]
        args += ["-filter_complex", "".join(f"[{i}:v]" for i in range(len(parts))) + f"concat=n={len(parts)}:v=1:a=0,format=yuv420p[v]",
                 "-map", "[v]", "-c:v", "libx264", "-crf", "18", "-preset", "ultrafast", str(dest)]
        run(args, root)
        return folder

    def column(card: Path, x_of: float = 0.1) -> tuple[int, int, list[tuple[str, int]]]:
        """(width, height, runs) of a card: down one column of it, the runs of red, green and blue - colour and length."""
        probe = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0", str(card)], root)
        try:
            w, h = (int(v) for v in probe.stdout.strip().split(",")[:2])
        except ValueError:
            return 0, 0, []
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(card), "-vf", f"crop=1:{h}:{int(w * x_of)}:0", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                             cwd=root, capture_output=True).stdout
        runs: list[list] = []
        for i in range(0, len(raw) - 2, 3):
            r, g, b = raw[i], raw[i + 1], raw[i + 2]
            c = "red" if r > 180 and g < 70 and b < 70 else "green" if g > 100 and r < 70 and b < 70 else "blue" if b > 180 and r < 70 and g < 70 else ""
            if runs and runs[-1][0] == c:
                runs[-1][1] += 1
            else:
                runs.append([c, 1])
        return w, h, [(c, n) for c, n in runs if c and n > 20]

    sheet = [py, str(HERE / "contact_sheet.py")]
    # the first cut a quarter of a second before its planned time: the shots are where the picture cuts, not where the plan said
    three = clip("takes/ep01/s01/s01_9001/card_00001_.mp4", [("red", 1.25), ("green", 1.75), ("blue", 1.0)])
    # the legend alone: no card is written unless it is asked for
    plain = run(sheet + [three, "--episode", "episodes/card.json", "--out-dir", "qc/plain"], root)
    text = plain.stdout
    shots = re.findall(r"^    shot (\d)  ([\d.]+)-([\d.]+) s  frame\(s\) ([\d, ]+)$", text, re.M)
    frames = [int(n) for _k, _a, _b, got in shots for n in got.split(",")]
    count = len([x for x in next((ln for ln in text.splitlines() if ln.startswith("  1: ")), "").split(" | ") if x.strip()])
    if plain.returncode != 0 or [(k, a, b) for k, a, b, _g in shots] != [("1", "0.00", "1.25"), ("2", "1.25", "3.00"), ("3", "3.00", "4.00")] \
            or sorted(frames) != list(range(1, count + 1)) or not count or "the limits are the cuts found in the picture" not in text \
            or f"action      {name} walks from the door to the window." not in text or f"framing     a close-up of the face of {name}, 85mm" not in text \
            or f"says        {name} (quietly): 天亮之前我得走。" not in text or "light       Grey light from the window." not in text \
            or f"has to end on: {name} stands with his back to the window." not in text \
            or "opens from: the end of the segment before it, as its accepted take was observed: the coat is unchanged" not in text \
            or "{hero}" in text or list((root / "qc/plain").glob("*_card.png")):
        notes.append(f"the legend by shot (expected: three shots at 0-1.25, 1.25-3, 3-4 s - the cuts found, the first a quarter second "
                     f"before the planned 1.5 s -, every frame of the sheet in "
                     f"exactly one of them, the storyboard's text with the name in the place of {{hero}}, the line, what the segment opens "
                     f"from and ends on, and no card without --card): exit {plain.returncode}, shots {shots}, {count} frame(s) on the sheet, "
                     f"cards {[c.name for c in (root / 'qc/plain').glob('*_card.png')]}: {text.strip()[-500:]}")
    # the card: a row per shot, in the order of the clip, three frames wide, with room for the text between the rows
    made = run(sheet + [three, "--episode", "episodes/card.json", "--out-dir", "qc/card", "--card"], root)
    card = root / "qc/card/s01_9001_card_00001__card.png"
    w, h, runs = column(card) if card.is_file() else (0, 0, [])
    right = column(card, 0.9)[2] if card.is_file() else []
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(card), "-vf", "format=gray", "-f", "rawvideo", "-"], cwd=root, capture_output=True).stdout \
        if card.is_file() else b""
    rows = [raw[i * w:(i + 1) * w] for i in range(h)] if w and len(raw) == w * h else []
    lit = [sum(1 for v in row if v > 150) for row in rows]                # pixels of text: light on the dark strip
    top = next((i for i, row in enumerate(rows) if max(row) > 60 and min(row) > 60), 0)   # the first row of a frame (no dark strip in it)
    if made.returncode != 0 or w != 1440 or [c for c, _n in runs] != ["red", "green", "blue"] or [c for c, _n in right] != ["red", "green", "blue"] \
            or any(abs(n - 274) > 3 for _c, n in runs) or f"card: {card.resolve()}" not in made.stdout.replace("\\", "/") \
            or not top or max(lit[:top] or [0]) < 20 or max(lit[top + 280:top + 420] or [0]) < 20 or h < 3 * 274 + 300:
        notes.append(f"the card of a clip with three shots: exit {made.returncode}, {w}x{h} (expected 1440 wide: three frames of 480), down "
                     f"the left and the right frame {runs} / {right} (expected red, green, blue - the shots in the order of the clip - each "
                     f"about 274 high), text above the first row of frames: {max(lit[:top] or [0])} light pixels in its fullest line, under "
                     f"it: {max(lit[top + 280:top + 420] or [0])} (expected some in both: the strip over the card and the first shot's text): "
                     f"{(made.stderr.strip() or made.stdout.strip())[-240:]}")
    # the cuts found are not the planned ones: the rows follow the plan, and both the legend and the run say so
    two = clip("takes/ep01/s01/s01_9002/card_00002_.mp4", [("red", 2.0), ("blue", 2.0)])
    short = clip("takes/ep01/s01/s01_9003/card_00003_.mp4", [("red", 1.5), ("green", 1.0)])
    both = run(sheet + [three, two, short, "--episode", "episodes/card.json", "--out-dir", "qc/more", "--card"], root)
    parts = both.stdout.split("_sheet.png")
    c2, c3 = column(root / "qc/more/s01_9002_card_00002__card.png")[2], column(root / "qc/more/s01_9003_card_00003__card.png")[2]
    if both.returncode != 0 or len(parts) != 4 or "the limits are the storyboard's times" not in parts[2] or "shot 2  1.50-3.00 s" not in parts[2] \
            or "shot 3  NOT IN THE CLIP: it was to begin at 3.00 s, the clip is 2.50 s long" not in parts[3] \
            or both.stdout.count("framing     ") != 3 or both.stdout.count("as printed above, with the first clip of the segment") != 2 \
            or [c for c, _n in c2] != ["red", "red", "blue"] or [c for c, _n in c3] != ["red", "green"]:
        notes.append(f"three takes of one segment - the planned cuts, one cut at 2 s, and a clip that ends before the third shot: exit "
                     f"{both.returncode}; expected for the second \"the limits are the storyboard's times\" and rows by the plan (down its "
                     f"left frame: red, red, blue - found {[c for c, _n in c2]}), for the third \"shot 3  NOT IN THE CLIP\" and two rows of "
                     f"frames (red, green - found {[c for c, _n in c3]}), and the storyboard's text printed once ({both.stdout.count('framing     ')} "
                     f"\"framing\" lines, expected 3): {both.stdout.strip()[-400:]}")
    # an upright clip: five narrower frames to a row, the card as wide as before
    tall = clip("takes/ep01/s01/s01_9004/card_00004_.mp4", [("red", 1.5), ("green", 1.5), ("blue", 1.0)], "768x1344")
    up = run(sheet + [tall, "--episode", "episodes/card.json", "--out-dir", "qc/tall", "--card"], root)
    w, h, runs = column(root / "qc/tall/s01_9004_card_00004__card.png")
    if up.returncode != 0 or w != 1440 or [c for c, _n in runs] != ["red", "green", "blue"] or any(abs(n - 504) > 4 for _c, n in runs):
        notes.append(f"the card of an upright clip: exit {up.returncode}, {w}x{h}, down the left frame {runs} (expected 1440 wide and red, "
                     f"green, blue, each 504 high: five frames of 288x504 to a row): {(up.stderr.strip() or up.stdout.strip())[-200:]}")
    # what the card cannot be made from
    loose = clip("loose/other.mp4", [("red", 1.5), ("green", 1.5)])
    for what, args, word in (("--card without a storyboard", [three, "--card"], "--episode <storyboard>"),
                             ("--card with an edit list", ["--edl", "edit/ep01.edl.json", "--card"], "--edl makes the sheet of those"),
                             ("a clip whose path names no segment", [loose, "--episode", "episodes/card.json", "--card", "--out-dir", "qc/loose"],
                              "no card: no segment id of episodes/card.json is in the path of this clip")):
        r = run(sheet + args, root)
        said = (r.stderr.strip() or "") + r.stdout
        want = 0 if what.startswith("a clip") else 1
        if r.returncode != want or word not in said or "Traceback" in said or list((root / "qc/loose").glob("*_card.png")):
            notes.append(f"{what}: exit {r.returncode} (expected {want}, and \"{word}\"): {said.strip()[-240:]}")
    # a storyboard with a slip in it (a shot written as a text): one line that names the place, not a traceback
    slip = json.loads(json.dumps(board))
    next(s for s in slip["segments"] if s["id"] == "s01")["shots"].append("he leaves the room")
    (root / "episodes/card_slip.json").write_text(json.dumps(slip, ensure_ascii=False), encoding="utf-8")
    r = run(sheet + [three, "--episode", "episodes/card_slip.json", "--out-dir", "qc/slip"], root)
    if r.returncode != 2 or "segment s01: a shot is an object" not in r.stderr or "validate_episode.py" not in r.stderr \
            or "Traceback" in r.stderr or len(r.stderr.strip().splitlines()) != 1 or list((root / "qc/slip").glob("*.png")):
        notes.append(f"a storyboard in which a shot is written as a text (expected: exit 2, one line that names segment s01 and "
                     f"validate_episode.py, no sheet): exit {r.returncode}, {r.stderr.strip()[-300:]}")
    return notes


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--keep", help="keep the working files in this folder")
    a = ap.parse_args()

    print(f"python {sys.version.split()[0]} on {sys.platform}")
    if sys.version_info < (3, 10):
        record("python >= 3.10", "FAIL", "the scripts use 3.10 syntax")
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if not path:
            record(tool, "FAIL", "not on PATH - install ffmpeg (https://ffmpeg.org/download.html) and reopen the terminal")
        else:
            ver = (run([tool, "-version"], HERE).stdout.splitlines() or ["?"])[0]
            record(tool, "PASS", ver[:70])
    if not (shutil.which("ffmpeg") and shutil.which("ffprobe")):
        sys.exit(1)
    filters = run(["ffmpeg", "-hide_banner", "-filters"], HERE).stdout
    for f, why in (("drawtext", "time stamps on contact sheets"), ("subtitles", "burning subtitles"),
                   ("loudnorm", "loudness measurement"), ("alimiter", "limiter"), ("sidechaincompress", "music ducking fallback")):
        record(f"ffmpeg filter {f}", "PASS" if f" {f} " in filters else "FAIL", "" if f" {f} " in filters else f"needed for {why}: use a full ffmpeg build")
    for mod, why in (("faster_whisper", "qc_dialogue.py, retime_subtitles.py"), ("pypinyin", "homophone-proof line matching"),
                     ("cv2", "identity_gate.py, identity_gate_anime.py"), ("numpy", "identity gates, voice_check.py, faster-whisper"),
                     ("onnxruntime", "identity_gate_anime.py"),
                     ("pyJianYingDraft", "export_capcut_draft.py"), ("opentimelineio", "export_otio.py")):
        have = importlib.util.find_spec(mod) is not None
        record(f"optional package {mod}", "PASS" if have else "SKIP", "" if have else f"not installed (only needed for {why})")
    sys.path.insert(0, str(HERE / "h3lib"))
    import signals  # noqa: E402
    font = signals.find_font()
    record("font for stamps", "PASS" if font else "SKIP", str(font) if font else "no TrueType font found: sheets will be unstamped (set H3_QC_FONT)")
    skill_md = HERE.parent / "SKILL.md"
    if skill_md.exists():                                  # the limits an installer checks before it accepts the skill
        head = skill_md.read_text(encoding="utf-8").split("\n---", 1)[0].splitlines()
        size = {k: len(line.split(":", 1)[1].strip()) for line in head for k in ("description", "compatibility") if line.startswith(k + ":")}
        over = [f"{k} {size[k]} > {cap}" for k, cap in (("description", 1024), ("compatibility", 500)) if size.get(k, 0) > cap]
        record("skill header within the install limits", "FAIL" if over else "PASS",
               "; ".join(over) if over else f"description {size.get('description', 0)}/1024, compatibility {size.get('compatibility', 0)}/500 characters")

    with tempfile.TemporaryDirectory() as td:
        work = Path(a.keep).resolve() if a.keep else Path(td)
        work.mkdir(parents=True, exist_ok=True)
        (work / "selects").mkdir(exist_ok=True)
        (work / "bible").mkdir(exist_ok=True)
        # ---- synthetic material ------------------------------------------------------------------
        def clip(name: str, graph: str, seconds: float, tone: int) -> bool:
            # a tone with harmonics, so the pitch check has something voice-like to read
            voice = "+".join(f"{0.24 / k:.3f}*sin(2*PI*{tone * k}*t)" for k in range(1, 6))
            r = run(["ffmpeg", "-v", "error", "-y", "-filter_complex",
                     f"{graph};aevalsrc='{voice}':d={seconds}:s=32000,aformat=channel_layouts=stereo[a]",
                     "-map", "[v]", "-map", "[a]", "-t", f"{seconds}", "-r", "24", "-c:v", "libx264", "-preset", "ultrafast",
                     "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "32000", str(work / "selects" / name)], work)
            return r.returncode == 0
        ok = clip("s01.mp4", "testsrc2=s=1344x768:r=24:d=4[v]", 4, 180)
        ok &= clip("s02.mp4", "testsrc2=s=1344x768:r=24:d=3[x];mandelbrot=s=1344x768:r=24,trim=duration=3,setpts=PTS-STARTPTS[y];"
                             "[x][y]concat=n=2:v=1:a=0[v]", 6, 150)
        ok &= clip("s03.mp4", "smptebars=s=1344x768:r=24:d=4,noise=alls=20:allf=t,trim=duration=4,setpts=PTS-STARTPTS[m];"
                             "[m]tpad=stop_mode=clone:stop_duration=1[v]", 5, 220)
        run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=f=220:d=20,tremolo=f=3:d=0.7", "-ar", "44100",
             str(work / "music.wav")], work)
        for n in ("face.png", "room.png"):
            run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=512x512:d=1", "-frames:v", "1", str(work / "bible" / n)], work)
        run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc2=s=1344x768:d=1", "-frames:v", "1", str(work / "bible" / "first_s03.png")], work)
        shutil.copyfile(work / "bible" / "first_s03.png", work / "bible" / "key_s02_2.png")
        record("make synthetic clips", "PASS" if ok else "FAIL", "" if ok else "ffmpeg could not encode test clips (libx264 / aac missing?)")
        if not ok:
            sys.exit(1)

        cjk = signals.cjk_fonts()
        record("font with Chinese glyphs for burned subtitles", "PASS" if cjk else "FAIL",
               cjk[0] if cjk else "none found: burned subtitles would be empty boxes - install one (Linux: fonts-noto-cjk; "
                                   "Windows and macOS ship one) or pass --font to retime_subtitles.py")

        # three scripts turn "seconds asked for" into "frames H3 really makes" (17k+5): they have to agree, or a
        # correctly generated take is reported as the wrong length
        try:
            def load(name):
                spec = importlib.util.spec_from_file_location(f"_selfcheck_{name}", Path(__file__).parent / f"{name}.py")
                mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(mod)
                return mod
            sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
            import storyboard as _sb
            probe_mod, lint_mod = load("qc_probe"), load("lint_prompt")
            bad = [sec for sec in range(4, 16)
                   if not (abs(probe_mod.grid_seconds(sec) - _sb.frames_for_seconds(sec) / 24.0) < 1e-6
                           and abs(lint_mod.effective_seconds(sec) - _sb.frames_for_seconds(sec) / 24.0) < 1e-6)]
            record("frame grid (17k+5) agrees across validator, linter and qc_probe", "FAIL" if bad else "PASS",
                   f"disagree at {bad} s" if bad else f"13 s -> {_sb.frames_for_seconds(13)} frames = {_sb.frames_for_seconds(13) / 24:.3f} s")
        except Exception as e:  # noqa: BLE001
            record("frame grid (17k+5) agrees across validator, linter and qc_probe", "FAIL", f"{type(e).__name__}: {e}")

        def shot(i, start, framing, action, text=None):
            d = {"index": i, "start": start, "framing": framing, "camera": "The camera holds a static shot",
                 "action": action, "on_screen_characters": ["hero"]}
            if text:
                d["dialogue"] = [{"speaker": "hero", "language": "Chinese", "text": text}]
            return d
        ep = {"title": "selfcheck", "ratio": "16:9", "style": "Live-action, cinematic",
              "characters": [{"id": "hero", "name": "Hero", "identity_phrase": "a tall man in a grey coat", "reference_images": ["bible/face.png"]}],
              "scenes": [{"id": "room", "name": "the test room", "description": "A plain room with one window", "reference_images": ["bible/room.png"]}],
              "segments": [
                  {"id": "s01", "duration": 4, "scene_id": "room", "character_ids": ["hero"], "soundscape": "A steady electrical hum fills the room.",
                   "continuity": "Opening segment: establish the room and the grey coat.", "end_state": "Hero stands at frame centre facing the window, hands at his sides.",
                   "shots": [shot(1, 0, "a wide shot of the room", "Hero walks from the door to the window and stops there, looking out.")]},
                  {"id": "s02", "duration": 6, "scene_id": "room", "character_ids": ["hero"], "soundscape": "The hum continues, a chair creaks once.",
                   "continuity": "Hero stands at frame centre facing the window, hands at his sides.", "end_state": "Hero sits on the chair at frame left, facing the camera.",
                   "shots": [shot(1, 0, "a medium shot from behind Hero", "Hero turns from the window toward the chair and walks to it slowly."),
                             dict(shot(2, 3.0, "a close-up on Hero's face", "Hero sits down, looks into the lens and speaks one calm sentence.", "开始吧"),
                                  keyframe="bible/key_s02_2.png", keyframe_note="{hero} seated, facing the lens")]},
                  {"id": "s03", "duration": 5, "scene_id": "room", "character_ids": ["hero"], "soundscape": "The hum fades under a soft breath.",
                   "first_frame": "bible/first_s03.png",
                   "continuity": "Hero sits on the chair at frame left, facing the camera.", "end_state": "Hero sits still at frame left, eyes closed.",
                   "shots": [dict(shot(1, 0, "a medium close-up on Hero", "Hero breathes out, lowers his shoulders and closes his eyes, then holds still."), end_hold=True)]}]}
        (work / "ep.json").write_text(json.dumps(ep, ensure_ascii=False, indent=1), encoding="utf-8")

        # ---- the real scripts -----------------------------------------------------------------------
        ok, note = script("validate_episode.py", ["ep.json", "--rhythm"], work)
        record("validate_episode.py", "PASS" if ok else "FAIL", note)
        ok, note = script("build_prompts.py", ["ep.json", "--out", "prompts"], work)
        record("build_prompts.py", "PASS" if ok else "FAIL", note)
        ok, note = script("lint_prompt.py", ["prompts/s02.txt", "--seconds", "6", "--images", "3", "--audios", "0"], work)
        record("lint_prompt.py", "PASS" if ok else "FAIL", note)

        # a shot's length is judged on what the storyboard wrote for it, not on the set-up and end state the builder adds;
        # the rhythm audit objects to nothing the shot table allows; the mixer says why a line gives it no speech window
        try:
            words = json.loads((work / "prompts/s02.media.json").read_text(encoding="utf-8")).get("shot_words") or {}
            counted = all(isinstance(words.get(k), dict) and 0 < words[k]["own"] <= words[k]["all"] for k in ("1", "2")) \
                and words["1"]["own"] < words["1"]["all"]                       # shot 1 carries the set-up the builder adds
            (work / "prompts_long").mkdir(exist_ok=True)
            long_text = (work / "prompts/s02.txt").read_text(encoding="utf-8").replace(
                " [Shot 2]", " " + " ".join(["He lifts the cup and puts it down again"] * 32) + ". [Shot 2]", 1).replace(
                "\n[Shot 2]", " " + " ".join(["He lifts the cup and puts it down again"] * 32) + ".\n[Shot 2]", 1)
            (work / "prompts_long/s02.txt").write_text(long_text, encoding="utf-8")
            shutil.copyfile(work / "prompts/s02.media.json", work / "prompts_long/s02.media.json")
            r_ok = run([sys.executable, str(HERE / "lint_prompt.py"), "prompts/s02.txt"], work)
            r_long = run([sys.executable, str(HERE / "lint_prompt.py"), "prompts_long/s02.txt"], work)
            judged = counted and "words of its own" not in r_ok.stdout and "runs to" not in r_ok.stdout and "[Shot 1] carries" in r_long.stdout
            dense = json.loads(json.dumps(ep))
            dense["segments"][2]["shots"] = [shot(1, 0, "a medium close-up on Hero", "Hero looks up and speaks.", "我们开始吧"),
                                             dict(shot(2, 3.0, "a close-up on Hero's hands", "His hands fold on his knees."), end_hold=True)]
            (work / "ep_dense.json").write_text(json.dumps(dense, ensure_ascii=False, indent=1), encoding="utf-8")
            packed = json.loads(json.dumps(dense))
            packed["segments"][2]["shots"][0]["dialogue"] += [{"speaker": "hero", "language": "Chinese", "text": "好"},
                                                              {"speaker": "hero", "language": "Chinese", "text": "走"}]
            (work / "ep_packed.json").write_text(json.dumps(packed, ensure_ascii=False, indent=1), encoding="utf-8")
            a1 = run([sys.executable, str(HERE / "validate_episode.py"), "ep_dense.json", "--rhythm"], work)
            a2 = run([sys.executable, str(HERE / "validate_episode.py"), "ep_packed.json", "--rhythm"], work)
            agrees = "overloaded" not in a1.stdout and "overloaded" in a2.stdout          # 5 s: 2 shots + 1 line is in the table, + 3 lines is not
            mix_mod = load("mix_episode")
            why = [mix_mod.untimed_reason([{"text": "a"}]),
                   mix_mod.untimed_reason([{"text": "a", "start": 0.3, "end": 1.4, "needs_review": "not_heard"}]),
                   mix_mod.heard({"start": 0.3, "end": 1.4, "needs_review": "not_heard", "locked": True})]
            named = "run retime_subtitles.py" in why[0] and "did not hear" in why[1] and "run retime_subtitles.py before" not in why[1] and why[2] is True
            good = judged and agrees and named
            record("advice that does not contradict itself (a shot judged on its own words, rhythm audit vs shot table, why a line has no speech window)",
                   "PASS" if good else "FAIL",
                   "" if good else f"own words {judged} ({words}), rhythm {agrees}, mixer {named}: {r_long.stdout.strip()[-160:]} | {a1.stdout.strip()[-160:]}")
        except Exception as e:  # noqa: BLE001
            record("advice that does not contradict itself", "FAIL", f"{type(e).__name__}: {e}")

        # how the camera is written: each thing the audit names is found where it was put, and the shots written beside
        # them on purpose - a reverse shot, a move with a modifier, one slow moment, a segment opening on its own picture -
        # are left alone
        try:
            def cam(i, start, framing, camera, action, **more):
                return dict({"index": i, "start": start, "framing": framing, "camera": camera, "action": action}, **more)

            def pair(sid, seconds, shots, **more):
                return dict({"id": sid, "duration": seconds, "scene_id": "room", "character_ids": ["hero", "anna"],
                             "soundscape": "A steady hum fills the room.", "continuity": "Hero and Anna stand by the window.",
                             "end_state": "Hero and Anna stand by the window, facing each other.", "shots": shots}, **more)
            still, push = "The camera holds a static shot.", "The camera pushes in with small amplitude at slow speed."
            said = [{"speaker": "hero", "language": "Chinese", "text": "开始吧"}]
            written = json.loads(json.dumps(ep))
            written["characters"].append({"id": "anna", "name": "Anna", "identity_phrase": "a short woman in a red scarf",
                                          "reference_images": ["bible/face.png"]})
            written["scenes"].append({"id": "yard", "name": "the yard", "description": "A paved yard with one tree",
                                      "reference_images": ["bible/room.png"]})
            written["segments"] = [
                pair("t01", 8, [cam(1, 0, "a medium shot of Hero at the window", "The camera pushes in slowly, then pans left to the door.",
                                    "Hero turns from the window and walks to the door with even steps."),
                                cam(2, 4.0, "an extreme close-up of Hero's eyes", push,
                                    "Hero blinks once and narrows his eyes at the door handle in front of him.")]),
                pair("t02", 8, [cam(1, 0, "an extreme close-up of Hero's eyes", "The camera holds a static shot, then tilts up.",
                                    "Hero looks up as if he had heard something above him in the ceiling."),
                                cam(2, 4.0, "a medium shot of Anna", "The camera pans right.",
                                    "Anna crosses from the window to the table with quick, short steps."),
                                cam(3, 5.5, "a wide shot of the room", "The camera arcs around Hero.",
                                    "Hero stands in the middle of the room while Anna waits at the table.")]),
                pair("t03", 8, [cam(1, 0, "a wide shot of the room", still,
                                    "Hero throws the glass at the wall in slow motion and the pieces fly apart.", dialogue=said),
                                cam(2, 4.0, "a close-up of {anna}", still,
                                    "Anna raises her hand to her mouth in slow-motion and steps back to the window.")]),
                pair("t04", 5, [cam(1, 0, "a close-up of Anna's face", still,
                                    "Anna lowers her hand, realizes the glass is broken, and breathes out slowly.",
                                    performance="She seems to calm down, shoulders dropping.")]),
                pair("n01", 8, [cam(1, 0, "a medium close-up of {hero} over the shoulder of {anna}",
                                    "The camera pans left, following Hero to the door.",
                                    "Hero walks from the window to the door and puts his hand on the handle."),
                                cam(2, 4.0, "a medium close-up of {anna} over the shoulder of {hero}",
                                    "The camera holds a static shot with a slight handheld shake.",
                                    "Anna watches him go and folds her arms across her chest, weight on one leg.")]),
                pair("n02", 6, [cam(1, 0, "a medium close-up of {hero} over the shoulder of {anna}", "The camera tracks alongside Hero.",
                                    "Hero walks back from the door to the window and stops beside Anna there."),
                                cam(2, 3.0, "a medium shot of Anna", "The camera holds a static dutch tilt angle.",
                                    "Anna turns her head to the window and lets her arms fall to her sides.")]),
                pair("n03", 5, [cam(1, 0, "a medium shot of Hero", push,
                                    "Hero turns away as the glass hits the wall; the moment the glass breaks plays in slow motion.")],
                     scene_id="yard"),
                pair("n04", 5, [cam(1, 0, "a medium shot of Hero", still,
                                    "Hero stands under the tree with his hands in his coat pockets, looking up.")]),
                pair("n05", 5, [cam(1, 0, "a medium shot of Hero", still,
                                    "Hero keeps standing by the window with his hands in his coat pockets, quiet.")],
                     first_frame="bible/first_s03.png")]
            (work / "ep_camera.json").write_text(json.dumps(written, ensure_ascii=False, indent=1), encoding="utf-8")
            r = run([sys.executable, str(HERE / "validate_episode.py"), "ep_camera.json", "--rhythm"], work)
            lines = [ln.split("camera - ", 1)[1] for ln in r.stdout.splitlines() if " ~ camera - " in ln]
            want = ("segment t01 shot 1: the camera line names two moves (push in + pan)",
                    "segment t01 shot 2: a push in that starts on an extreme close-up",
                    "segment t02 shot 1: the camera line says static and names a move (tilt)",
                    'segment t02 shot 1 action: "as if"',
                    "segment t02 shot 2: a pan in a 1.5s shot",
                    "segment t02 shot 3: an arc in a 2.5s shot",          # long enough for a pan, not for an arc
                    "segment t03 shot 1: slow motion in a shot with a spoken line",
                    "segment t03 shot 2: 4.0s of slow motion",
                    'segment t04 shot 1 action: "realizes"',
                    'segment t04 shot 1 performance: "seems to"',
                    "segment t02 opens at the shot size segment t01 ends at (both are extreme close-up shots of the same person)",
                    "segment t03 opens at the shot size segment t02 ends at (both are wide shots of the same place)",
                    "segment t04 opens at the shot size segment t03 ends at (both are close-up shots of the same person)")
            missed = [w for w in want if not any(ln.startswith(w) for ln in lines)]
            extra = [ln[:70] for ln in lines if not any(ln.startswith(w) for w in want)]
            plain = run([sys.executable, str(HERE / "validate_episode.py"), "ep_camera.json"], work)
            calm = run([sys.executable, str(HERE / "validate_episode.py"), "ep.json", "--rhythm"], work)
            good = not missed and not extra and "camera" not in plain.stdout.replace("camera's picture", "") \
                and "camera check: no findings" in calm.stdout and "camera check" not in r.stdout
            record("validate_episode.py --rhythm (how the camera is written: two moves in a shot, static plus a move, a move in a shot "
                   "too short for it, a push in from an extreme close-up, slow motion with a line or for a whole shot, wording a camera "
                   "cannot film, two segments of a scene meeting at one shot size - and a reverse shot, a modifier, one slow moment, a "
                   "segment opening on its own picture are left alone)", "PASS" if good else "FAIL",
                   "" if good else f"not reported {missed}, reported without cause {extra}; without --rhythm: "
                                   f"{[ln[:60] for ln in plain.stdout.splitlines() if 'camera -' in ln]}; the base storyboard: "
                                   f"{[ln[:60] for ln in calm.stdout.splitlines() if 'camera' in ln and 'picture' not in ln]}")
        except Exception as e:  # noqa: BLE001
            record("validate_episode.py --rhythm (how the camera is written)", "FAIL", f"{type(e).__name__}: {e}")

        # words that come out as something else: each one the audit names is found where it was put, and the sentences
        # written beside them on purpose - coloured light on a face, eyes on a glowing screen, a screen that goes white, two
        # people who are both in the segment's list, a way through a door with its direction, two fast actions - are left alone
        try:
            def said_of(i, start, action, **more):
                return dict({"index": i, "start": start, "framing": "a medium shot of the room", "camera": "The camera holds a static shot.",
                             "action": action}, **more)

            def part(sid, people, shots, **more):
                return dict({"id": sid, "duration": 4 * len(shots), "scene_id": "room", "character_ids": people,
                             "soundscape": "A steady hum fills the room.", "continuity": "Hero stands by the window.",
                             "end_state": "Hero stands by the window, facing the door.", "shots": shots}, **more)
            worded = json.loads(json.dumps(ep))
            worded["characters"].append({"id": "anna", "name": "Anna", "identity_phrase": "a short woman in a red scarf",
                                         "reference_images": ["bible/face.png"]})
            worded["segments"] = [
                part("w01", ["hero"], [said_of(1, 0, "Hero reads the letter by the window; his cheeks flush and his eyes light up at the last line."),
                                       said_of(2, 4.0, "Two hooded figures wait behind him at the far wall, hands at their sides."),
                                       said_of(3, 8.0, "Hero folds the letter, walks into the room and stops at the table.")]),
                part("w02", ["hero", "anna"], [said_of(1, 0, "Anna slips on the wet floor, falls against the table and kicks the chair away."),
                                               said_of(2, 4.0, "Anna goes pale and takes one step back to the window."),
                                               said_of(3, 8.0, "Hero looks at the broken chair and then at her.",
                                                       performance="The colour drains from his face.")]),
                part("n01", ["hero"], [said_of(1, 0, "Red light from the sign outside washes over Hero's face while he waits at the window."),
                                       said_of(2, 4.0, "Hero keeps his eyes on the glowing screen of the phone in his hand, thumb still, until the screen goes white."),
                                       said_of(3, 8.0, "Hero walks into the room, away from the camera, and stops at the table.")]),
                part("n02", ["hero", "anna"], [said_of(1, 0, "Two figures stand at the window, Hero on the left and Anna on the right."),
                                               said_of(2, 4.0, "Anna trips on the step and falls to her knees beside the table."),
                                               said_of(3, 8.0, "Anna's cheeks flush a faint warm pink as she looks down; the lamp behind her turns red.")]),
                # nobody has a line in these two: a word of speaking is named where it stands, and a mouth, a loudspeaker,
                # an answer on a wall, an old saying and a hand that calls a taxi are no speaking
                part("w03", ["hero", "anna"], [said_of(1, 0, "Hero whispers something to himself at the window."),
                                               said_of(2, 4.0, "Anna folds the letter.", performance="She is mouthing a name, her eyes on the page."),
                                               said_of(3, 8.0, "Hero turns to Anna and tells her to leave.")]),
                part("n03", ["hero", "anna"], [said_of(1, 0, "Hero presses his lips together and nods at the loudspeaker on the wall; the corners of his mouth lift."),
                                               said_of(2, 4.0, "Anna reads the old saying carved over the door; the answer is written under it."),
                                               said_of(3, 8.0, "Hero calls a taxi with one raised hand while Anna listens with her mouth closed.")]),
                # a thing that changes hands is named; put down and picked up, a walk past a table, hands lifted to a face
                # and a look that is given are not
                part("w04", ["hero", "anna"], [said_of(1, 0, "Hero hands the letter to Anna."),
                                               said_of(2, 4.0, "Anna reads it, then passes him the cup from the sill."),
                                               said_of(3, 8.0, "Hero drinks and hands it over again.")]),
                part("n04", ["hero", "anna"], [said_of(1, 0, "Hero sets the letter on the table; Anna picks it up."),
                                               said_of(2, 4.0, "Anna passes the table to her left and lifts her hands to her face."),
                                               # with a line of its own the shot is not this hint's business (every run
                                               # names "says" there, section 5e of the storyboard reference)
                                               said_of(3, 8.0, "Hero gives her a long look, says it under his breath and gives the door a push.",
                                                       dialogue=[{"speaker": "hero", "language": "Chinese", "text": "走吧。"}])]),
                # nobody has a line: a sound of the voice in the segment's sound and in a shot's own sound is named, and
                # so is a mouth that opens. The wind that sighs, a fridge that hums, the murmur of traffic and a mouth
                # that stays closed are left alone - and so is laughter beside a line, where a voice is at work anyway
                part("w05", ["hero", "anna"], [said_of(1, 0, "Anna stares at the door, her mouth half open."),
                                               said_of(2, 4.0, "Hero puts the cup down.", sound_cue="A muffled sob behind the wall."),
                                               said_of(3, 8.0, "Anna turns to the window.")],
                     soundscape="Heavy breathing and the hum of the refrigerator fill the kitchen."),
                part("n05", ["hero", "anna"], [said_of(1, 0, "Anna stares at the door, her lips pressed together."),
                                               said_of(2, 4.0, "Hero puts the cup down.", sound_cue="The radiator coughs twice."),
                                               said_of(3, 8.0, "Anna turns to the window.")],
                     soundscape="The wind sighs in the pines; a refrigerator hums in the corner and the murmur of traffic rises from the street."),
                part("n06", ["hero", "anna"], [said_of(1, 0, "Anna stares at the door."),
                                               said_of(2, 4.0, "Hero puts the cup down, his mouth half open.",
                                                       dialogue=[{"speaker": "hero", "language": "Chinese", "text": "你听。"}]),
                                               said_of(3, 8.0, "Anna turns to the window.")],
                     soundscape="Quiet laughter from the next table.")]
            (work / "ep_wording.json").write_text(json.dumps(worded, ensure_ascii=False, indent=1), encoding="utf-8")
            r = run([sys.executable, str(HERE / "validate_episode.py"), "ep_wording.json", "--rhythm"], work)
            lines = [ln.split("wording - ", 1)[1] for ln in r.stdout.splitlines() if " ~ wording - " in ln]
            want = ('segment w01 shot 1: "cheeks flush" - a colour named on skin',
                    'segment w01 shot 1: "eyes light up" - eyes that light up or shine',
                    'segment w01 shot 2: "Two hooded figures" - people who are in no list of this segment (it binds 1 character)',
                    'segment w01 shot 3: "walks into the room" - the shot does not say which way that is for the camera',
                    "segment w02 shot 1: 3 fast actions in one shot (fall, kick, slip)",
                    'segment w02 shot 2: "Anna goes pale" - a colour named on skin',
                    'segment w02 shot 3: "colour drains from his face" - a colour named on skin',
                    'segment w03 shot 1: "whispers" - a word of speaking in a shot that has no line',
                    'segment w03 shot 2: "mouthing" - a word of speaking in a shot that has no line',
                    'segment w03 shot 3: "tells" - a word of speaking in a shot that has no line',
                    'segment w04 shot 1: "hands the letter to Anna" - a thing that goes from one hand into another',
                    'segment w04 shot 2: "passes him the cup" - a thing that goes from one hand into another',
                    'segment w04 shot 3: "hands it over" - a thing that goes from one hand into another',
                    'segment w05 shot 1: "mouth half open" - an open or moving mouth in a shot that has no line',
                    'segment w05 soundscape: "Heavy breathing" - a sound of the voice in a segment in which nobody has a line',
                    'segment w05 shot 2 sound_cue: "sob" - a sound of the voice in a segment in which nobody has a line')
            missed = [w for w in want if not any(ln.startswith(w) for ln in lines)]
            extra = [ln[:70] for ln in lines if not any(ln.startswith(w) for w in want)]
            unsourced = [ln[:50] for ln in lines if "not measured here" not in ln]
            plain = run([sys.executable, str(HERE / "validate_episode.py"), "ep_wording.json"], work)
            # the small project's own storyboard asks for "a soft breath" in its last segment, where nobody has a line:
            # that one line is what it gets, and nothing once the breath is out of the sound
            base = run([sys.executable, str(HERE / "validate_episode.py"), "ep.json", "--rhythm"], work)
            base_lines = [ln for ln in base.stdout.splitlines() if "wording - " in ln]
            quiet = json.loads(json.dumps(ep))
            quiet["segments"][2]["soundscape"] = "The hum fades."
            (work / "ep_quiet.json").write_text(json.dumps(quiet, ensure_ascii=False, indent=1), encoding="utf-8")
            calm = run([sys.executable, str(HERE / "validate_episode.py"), "ep_quiet.json", "--rhythm"], work)
            good = not missed and not extra and not unsourced and "wording" not in plain.stdout \
                and len(base_lines) == 1 and 'segment s03 soundscape: "breath" - a sound of the voice' in base_lines[0] \
                and "wording check: no findings" in calm.stdout and "wording check" not in r.stdout and r.returncode == plain.returncode
            record("validate_episode.py --rhythm (words that come out as something else: a colour named on skin, eyes that light up, "
                   "people who are in no list, three fast actions in a shot, a way through a door without its direction, a word of "
                   "speaking or an open mouth in a shot without a line, a sound of the voice in a segment without lines, a thing "
                   "handed from one person to another - and coloured light on a face, eyes on a glowing screen, two listed people, "
                   "a stated direction, two actions, a mouth that only closes, the wind that sighs, laughter beside a line, a thing "
                   "put down and picked up are left alone; every line names where the rule comes from)",
                   "PASS" if good else "FAIL",
                   "" if good else f"not reported {missed}, reported without cause {extra}, without the source {unsourced}; without "
                                   f"--rhythm: {[ln[:60] for ln in plain.stdout.splitlines() if 'wording' in ln]}; the base storyboard: "
                                   f"{[ln[:70] for ln in base_lines]}; without its breath: "
                                   f"{[ln[:60] for ln in calm.stdout.splitlines() if 'wording' in ln]}; exit {r.returncode} / {plain.returncode}")
        except Exception as e:  # noqa: BLE001
            record("validate_episode.py --rhythm (words that come out as something else)", "FAIL", f"{type(e).__name__}: {e}")

        # what every run says about a spoken shot and about a state that is handed on: speaking named a second time beside a
        # line, a spoken shot under three seconds, a place in one camera's picture inside a state - and none of them once the
        # shot only describes the body, lasts three seconds and the state names a place in the room
        try:
            def said(board):
                (work / "ep_spoken.json").write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
                r = run([sys.executable, str(HERE / "validate_episode.py"), "ep_spoken.json"], work)
                return r.returncode, [ln[3:] for ln in r.stdout.splitlines() if ln.startswith(" ~ ")]
            spoken = json.loads(json.dumps(ep))
            spoken["segments"][1]["shots"][1]["start"] = 4.0                     # the line's shot now runs from 4.0 s to the end of the 158 generated frames
            spoken["segments"][1]["shots"][1]["dialogue"][0]["text"] = "开始吧，” "  # the sentence goes on in the next segment (a closing quote hides nothing)
            code1, lines1 = said(spoken)
            want = ('segment s02 shot 2 action: "speaks" - the line is written by the dialogue field',
                    "segment s02 shot 2: a shot with a line lasts 2.6s - give a spoken shot at least 3 s",
                    'segment s02: the last line of the segment ends on "，" ("…开始吧，") - a sentence that goes on in the next segment',
                    'segment s01 end_state: "at frame centre" is a place in one camera\'s picture',
                    'segment s02 continuity: "at frame centre" is a place in one camera\'s picture',
                    'segment s03 end_state: "at frame left" is a place in one camera\'s picture')
            missed = [w for w in want if not any(ln.startswith(w) for ln in lines1)]
            clean = json.loads(json.dumps(ep))
            clean["segments"][1]["shots"][1]["action"] = "Hero sits down and looks into the lens, his hands on his knees."
            for seg, (handed_on, ends_as) in zip(clean["segments"], (("Opening segment: establish the room and the grey coat.", "Hero stands at the window, facing it, hands at his sides."),
                                                       ("Hero stands at the window, facing it, hands at his sides.", "Hero sits on the chair by the door, facing the window."),
                                                       ("Hero sits on the chair by the door, facing the window.", "Hero sits still on the chair by the door, eyes closed."))):
                seg["continuity"], seg["end_state"] = handed_on, ends_as
            code2, lines2 = said(clean)
            left = [ln[:60] for ln in lines2 if "the line is written by the dialogue field" in ln or "a shot with a line lasts" in ln
                    or "is a place in one camera" in ln or "the last line of the segment ends on" in ln]
            code3 = 0
            for text in ("开始吧。”", "开始吧——"):                                 # a quoted whole sentence; a speaker who is cut off
                closed = json.loads(json.dumps(clean))
                closed["segments"][1]["shots"][1]["dialogue"][0]["text"] = text
                code, lines3 = said(closed)
                code3 = code3 or code
                left += [ln[:60] for ln in lines3 if "the last line of the segment ends on" in ln]
            good = not missed and not left and code1 == code2 == code3 == 0
            record("validate_episode.py (what every run says about a spoken shot and a state that is handed on: speaking named a "
                   "second time beside a line, a spoken shot under three seconds, a segment whose last line stops on a comma, a "
                   "place in one camera's picture inside a state - and none of it for a shot that describes the body, lasts three "
                   "seconds, a line that ends as a sentence and a state that names a place in the room)", "PASS" if good else "FAIL",
                   "" if good else f"not reported {missed}; still reported on the clean storyboard {left}; exit {code1} / {code2} / {code3}")
        except Exception as e:  # noqa: BLE001
            record("validate_episode.py (what every run says about a spoken shot and a state that is handed on)", "FAIL", f"{type(e).__name__}: {e}")

        # the clean-plate sentence against subtitles the model draws: in the style line it reaches the prompt before
        # [Shot 1] and the linter lets exactly that sentence pass there; a negation written right behind it is still named,
        # the same sentence moved into a shot of a prompt is named, and inside a shot of the storyboard the validator
        # still calls it a negation
        try:
            plate = "clean uncaptioned raw cinema footage, text-free visual frame, no subtitles, no on-screen text, no watermarks"

            def linted(name, style=None, action=None, move=False):
                board = json.loads(json.dumps(ep))
                if style:
                    board["style"] = board["style"] + ", " + style
                if action:
                    board["segments"][1]["shots"][0]["action"] += " " + action
                (work / f"{name}.json").write_text(json.dumps(board, ensure_ascii=False, indent=1), encoding="utf-8")
                v = run([sys.executable, str(HERE / "validate_episode.py"), f"{name}.json"], work)
                b = run([sys.executable, str(HERE / "build_prompts.py"), f"{name}.json", "--out", f"prompts_{name}", "--allow-planned"], work)
                target = work / f"prompts_{name}" / "s02.txt"
                text = target.read_text(encoding="utf-8") if b.returncode == 0 else ""
                if move and text:                           # a prompt edited by hand: the sentence now stands inside [Shot 2]
                    target.write_text(text.replace(", " + plate, "").replace("\n[Shot 2] ", "\n[Shot 2] Clean" + plate[5:] + ". ", 1),
                                      encoding="utf-8")
                lint = run([sys.executable, str(HERE / "lint_prompt.py"), f"prompts_{name}/s02.txt"], work)
                return v.stdout, text, [ln for ln in lint.stdout.splitlines() if ln.startswith("WARN  negation:")]
            v1, text1, lint1 = linted("ep_plate", style=plate)
            v2, text2, lint2 = linted("ep_plate_music", style=plate + ", no background music")
            v3, text3, lint3 = linted("ep_plate_shot", action="There are no subtitles, no on-screen text, no watermarks.")
            v4, text4, lint4 = linted("ep_plate_moved", style=plate, move=True)
            lead = (text1.split("\n[Shot 1] ")[0].splitlines() or [""])[-1]       # the line right before the first shot
            good = plate in lead and not lint1 and "negation" not in v1 \
                and len(lint2) == 1 and "no background music" in lint2[0] \
                and "segment s02 shot 1 action:" in v3 and "a negation tends to be drawn" in v3 \
                and plate in text4 and len(lint4) >= 1 and "no subtitles" in lint4[0]
            record("the clean-plate sentence against drawn subtitles (in the style it stands before [Shot 1] and the linter "
                   "accepts that sentence there; a negation right behind it is named, the sentence moved into a shot is named, "
                   "and inside a shot of the storyboard the validator still calls it a negation)", "PASS" if good else "FAIL",
                   "" if good else f"before [Shot 1]: {plate in lead}; lint of the plate: {[ln[:80] for ln in lint1]}; of the plate and "
                                   f"'no background music': {[ln[:110] for ln in lint2]}; of the sentence inside [Shot 2]: "
                                   f"{[ln[:80] for ln in lint4]}; validator on the shot: "
                                   f"{[ln[:90] for ln in v3.splitlines() if 'negation' in ln]}; on the style: "
                                   f"{[ln[:90] for ln in v1.splitlines() if 'negation' in ln]}")
        except Exception as e:  # noqa: BLE001
            record("the clean-plate sentence against drawn subtitles", "FAIL", f"{type(e).__name__}: {e}")

        # the setup check reads a server's own answers: an old CUDA build, a loading flag, a node pack that is not installed,
        # a model file that is missing or sits one folder too deep must each be named
        try:
            setup = load("check_setup")
            facts, warned = setup.system_findings({"system": {"comfyui_version": "0.37.2", "python_version": "3.12.9 (x)", "pytorch_version": "2.8.0+cu126",
                                                               "ram_total": 64 * 2**30, "ram_free": 40 * 2**30,
                                                               "argv": ["main.py", "--windows-standalone-build", "--lowvram", "--use-ck-attention"],
                                                               "comfy_package_versions": [{"name": "comfy-kitchen", "installed": "0.2.30", "required": "0.2.35"}]},
                                                    "devices": [{"name": "cuda:0 NVIDIA GeForce RTX 4090", "type": "cuda",
                                                                 "vram_total": 24 * 2**30, "vram_free": 23 * 2**30}]})
            told = any("CUDA 12.6 build" in w for w in warned) and any("--lowvram" in w for w in warned) \
                and any("--use-ck-attention" in w and "WITHOUT `_sage`" in w for w in warned) \
                and any("comfy-kitchen" in w and "0.2.35" in w for w in warned) and not any("VRAM" in w for w in warned)
            ref = json.loads((HERE.parent / "assets/workflows/h3_ref2va_sage_refine.api.json").read_text(encoding="utf-8"))
            fake = {}
            for node in ref.values():                        # a server that has every core node, none of the packs, and one file in a sub-folder
                if node["class_type"] in setup.PACKS:
                    continue
                spec = fake.setdefault(node["class_type"], {"input": {"required": {}}})["input"]["required"]
                for name, val in node["inputs"].items():
                    if isinstance(val, str) and val.lower().endswith(".safetensors"):
                        offered = ["sub\\" + val] if "lora" in name else ([] if "unet" in name else [val])
                        spec.setdefault(name, [[]])[0].extend(offered)      # two VAE loaders share one class
            classes, files = setup.workflow_state(ref, fake)
            found = set(classes.values()) == {"kijai/ComfyUI-KJNodes", "tazmannner/ComfyUI-H3-ResCascade"} \
                and any(i == "lora_name" and near.startswith("sub") for i, _v, near in files) \
                and any(i == "unet_name" and near == "" for i, _v, near in files) and not any(i == "vae_name" for i, _v, _n in files)
            record("check_setup.py names what a server lacks (old CUDA build, loading flag, node packs, missing or misplaced model files)",
                   "PASS" if told and found else "FAIL", "" if told and found else f"system {told}: {warned} | workflow {found}: {classes} {files}")
        except Exception as e:  # noqa: BLE001
            record("check_setup.py", "FAIL", f"{type(e).__name__}: {e}")

        # a mistyped path or a broken JSON file must end in one line, not in a Python traceback
        (work / "broken.json").write_text('{"segments": ', encoding="utf-8")
        slips = [run([sys.executable, str(HERE / "validate_episode.py"), "no_such_file.json"], work),
                 run([sys.executable, str(HERE / "mix_episode.py"), "broken.json", "--out", "x.mp4"], work)]
        plain = all(r.returncode == 2 and "Traceback" not in (r.stdout + r.stderr) for r in slips)
        record("a wrong path or broken JSON ends in one line", "PASS" if plain else "FAIL",
               "" if plain else " | ".join((r.stderr.strip() or r.stdout.strip())[-120:] for r in slips))
        (work / "broken.json").unlink()

        # the linter must report a broken prompt, not crash on it: full-width brackets are the classic paste accident
        (work / "prompts" / "broken.txt").write_text(
            "integrated_multimodal_description: [Shot 1] Live-action, a medium shot of a man （the doctor） who stops at the door. "
            "The camera holds a static shot.\n\noverall_soundscape: A quiet room tone.\n\nnon_diegetic_music: N/A\n", encoding="utf-8")
        r = run([sys.executable, str(HERE / "lint_prompt.py"), "prompts/broken.txt", "--seconds", "5"], work)
        caught = r.returncode == 1 and "full-width bracket" in r.stdout and "Traceback" not in (r.stdout + r.stderr)
        record("lint_prompt.py rejects a prompt with full-width brackets", "PASS" if caught else "FAIL",
               "" if caught else (r.stderr.strip() or r.stdout.strip())[-200:])
        (work / "prompts" / "broken.txt").unlink()

        # comfy_submit.py without a server: a dry run must wire the references in the numbered order and pin the first frame
        wf = {"1": {"class_type": "UNETLoader", "inputs": {"unet_name": "minimax_h3_ref2va_pruned_int8_convrot.safetensors", "weight_dtype": "default"}},
              "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": "qwen3vl_32b_minimax_h3_nvfp4_awq.safetensors", "type": "minimax"}},
              "4": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_video_vae_int8_convrot.safetensors"}},
              "5": {"class_type": "VAELoader", "inputs": {"vae_name": "minimax_h3_audio_vae_fp32.safetensors"}},
              "3": {"class_type": "MiniMaxH3ReferenceToVideo", "inputs": {"clip": ["2", 0], "vae": ["4", 0], "audio_vae": ["5", 0], "prompt": "",
                                                                          "width": 1344, "height": 768, "length": 124, "ref_image_size": "match"}},
              "10": {"class_type": "RandomNoise", "inputs": {"noise_seed": 1}},
              "11": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": "euler"}},
              "6": {"class_type": "LoraLoaderModelOnly", "inputs": {"model": ["1", 0], "strength_model": 1.0,
                                                                    "lora_name": "minimax_h3_ref2v_turbo_8step_v1.1_768p_comfyui_bf16.safetensors"}},
              "12": {"class_type": "BasicScheduler", "inputs": {"model": ["6", 0], "scheduler": "simple", "steps": 8, "denoise": 1.0}},
              "13": {"class_type": "BasicGuider", "inputs": {"model": ["6", 0], "conditioning": ["3", 0]}},
              "14": {"class_type": "SamplerCustomAdvanced", "inputs": {"noise": ["10", 0], "guider": ["13", 0], "sampler": ["11", 0],
                                                                      "sigmas": ["12", 0], "latent_image": ["3", 1]}}}
        (work / "wf.api.json").write_text(json.dumps(wf), encoding="utf-8")
        base = [sys.executable, str(HERE / "comfy_submit.py"), "wf.api.json", "--server", "http://127.0.0.1:9", "--media", "prompts/s03.media.json",
                "--batch", "2", "--dry-run"]
        r = run(base + ["--write-workflow", "qc/wired.api.json"], work)
        r2 = run(base + ["--anchor", "--write-workflow", "qc/wired_anchor.api.json"], work)
        try:
            wired = json.loads((work / "qc/wired.api.json").read_text(encoding="utf-8"))
            h3 = wired["3"]["inputs"]
            pics = [wired[h3[k][0]]["inputs"]["image"] for k in sorted(k for k in h3 if k.startswith("ref_images."))]
            plain = not any(v["class_type"] == "MiniMaxH3AddGuide" for v in wired.values()) and wired["13"]["inputs"]["conditioning"] == ["3", 0]
            pinned_wf = json.loads((work / "qc/wired_anchor.api.json").read_text(encoding="utf-8"))
            guide = [k for k, v in pinned_wf.items() if v["class_type"] == "MiniMaxH3AddGuide"]
            pinned = len(guide) == 1 and pinned_wf["13"]["inputs"]["conditioning"] == [guide[0], 0] \
                and pinned_wf[pinned_wf[guide[0]]["inputs"]["image"][0]]["inputs"]["image"] == pics[0] \
                and pinned_wf[guide[0]]["inputs"]["frame_idx"] == 0
            # the two-shot segment carries a keyframe for shot 2 (cut at 3.0 s): a <Picture N> by default, pinned at frame 72 with --anchor
            r3 = run([sys.executable, str(HERE / "comfy_submit.py"), "wf.api.json", "--server", "http://127.0.0.1:9", "--media", "prompts/s02.media.json",
                      "--dry-run", "--anchor", "--write-workflow", "qc/wired_key.api.json"], work)
            key_wf = json.loads((work / "qc/wired_key.api.json").read_text(encoding="utf-8"))
            kg = [v["inputs"] for v in key_wf.values() if v["class_type"] == "MiniMaxH3AddGuide"]
            keyed = r3.returncode == 0 and len(kg) == 1 and kg[0]["frame_idx"] == 72 \
                and key_wf[kg[0]["image"][0]]["inputs"]["image"].startswith("key_s02_2_") \
                and "keyframe corresponds to <Picture 1>" in (work / "prompts/s02.txt").read_text(encoding="utf-8")
            good = r.returncode == 0 and r2.returncode == 0 and pics[0].startswith("first_s03_") and len(pics) == 3 and plain and pinned \
                and h3["length"] == 124 and "2 take(s)" in r.stdout and keyed
            record("comfy_submit.py --dry-run (references in order; --anchor pins the first frame and a shot keyframe)", "PASS" if good else "FAIL",
                   f"pictures {pics}; with --anchor: guide {guide}, keyframe at frame {kg[0]['frame_idx']}" if good
                   else (r.stderr.strip() or r2.stderr.strip() or r3.stderr.strip() or r.stdout.strip())[-300:])
        except Exception as e:  # noqa: BLE001
            record("comfy_submit.py --dry-run", "FAIL", f"{type(e).__name__}: {e}; {(r.stderr.strip() or r.stdout.strip())[-200:]}")

        # with no server the checks that need none still run: a frame count off the grid stops the batch, and a seed
        # the workflow takes from a Primitive node (templates often wire it so) can still be set
        try:
            off = json.loads(json.dumps(wf)); off["3"]["inputs"]["length"] = 240
            (work / "wf_off.api.json").write_text(json.dumps(off), encoding="utf-8")
            r = run([sys.executable, str(HERE / "comfy_submit.py"), "wf_off.api.json", "--server", "http://127.0.0.1:9",
                     "--out", "qc/static", "--dry-run"], work)
            said = r.stdout + r.stderr
            stopped = r.returncode == 2 and "17k+5" in said and "226" in said and "243" in said and "Traceback" not in said
            prim = json.loads(json.dumps(wf)); prim["40"] = {"class_type": "PrimitiveInt", "inputs": {"value": 77}}
            prim["10"]["inputs"]["noise_seed"] = ["40", 0]
            (work / "wf_prim.api.json").write_text(json.dumps(prim), encoding="utf-8")
            r2 = run([sys.executable, str(HERE / "comfy_submit.py"), "wf_prim.api.json", "--server", "http://127.0.0.1:9",
                      "--media", "prompts/s03.media.json", "--batch", "2", "--dry-run", "--write-workflow", "qc/wired_prim.api.json"], work)
            seeded = r2.returncode == 0 and "seed 77 " in r2.stdout and "seed 78 " in r2.stdout \
                and json.loads((work / "qc/wired_prim.api.json").read_text(encoding="utf-8"))["10"]["inputs"]["noise_seed"] == ["40", 0]
            record("comfy_submit.py without a server (stops on a frame count off the grid; sets a seed held by a Primitive node)",
                   "PASS" if stopped and seeded else "FAIL",
                   "" if stopped and seeded else f"grid check {stopped}, primitive seed {seeded}: {(said.strip() or r2.stderr.strip() or r2.stdout.strip())[-240:]}")
        except Exception as e:  # noqa: BLE001
            record("comfy_submit.py without a server", "FAIL", f"{type(e).__name__}: {e}")

        # the workflows shipped with the skill: each takes a segment of the matching mode, at the settings the docs state
        flows = HERE.parent / "assets" / "workflows"
        if flows.is_dir():
            try:
                notes = []
                for name, media_file, want in (("h3_ref2va.api.json", "prompts/s03.media.json", ("1344x768", "8 steps", "ref2v_turbo_8step_v1.1_768p")),
                                               ("h3_ref2va_sage.api.json", "prompts/s02.media.json", ("1344x768", "8 steps", "sage_attention auto")),
                                               ("h3_ref2va_refine.api.json", "prompts/s01.media.json", ("second pass to 1920x1088", "steps_override 2")),
                                               ("h3_ref2va_sage_refine.api.json", "prompts/s01.media.json", ("second pass to 1920x1088", "sage_attention auto")),
                                               ("h3_ref2va_refine_split.api.json", "prompts/s01.media.json", ("second pass in chunks", "0.45, 0.225, 0.0", "73 frames"))):
                    r = run([sys.executable, str(HERE / "comfy_submit.py"), str(flows / name), "--server", "http://127.0.0.1:9",
                             "--media", media_file, "--dry-run"], work)
                    if r.returncode != 0 or not all(w in r.stdout for w in want) or "advice:" in r.stdout:
                        notes.append(f"{name}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # another speed-up adapter in the draft workflow: the preview knows which files fit the pruned weights and the canvas
                swap = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va.api.json"), "--server", "http://127.0.0.1:9",
                        "--media", "prompts/s03.media.json", "--dry-run", "--set"]
                for lora, wants, clean in (
                        ("minimax_h3_ref2v_turbo_4step_v0.1_comfyui_bf16", ("544p-tier", "4-step LoRA but the workflow runs 8 steps"), False),
                        ("minimax_h3_ref2v_turbo_fusion_8step_v1.0_pruned_comfyui", (), True),
                        ("minimax_h3_ref2v_turbo_fusion_8step_v1.0_lite_r32_comfyui", ("_pruned_comfyui",), False)):
                    r = run(swap + [f"145.lora_name={lora}.safetensors"], work)
                    said = [x for x in r.stdout.splitlines() if "advice:" in x]
                    if r.returncode != 0 or not all(any(w in x for x in said) for w in wants) or (clean and said) \
                            or ("fusion" in lora and any("544p" in x for x in said)):
                        notes.append(f"advice for {lora}: {' | '.join(said)[-220:] or r.stderr.strip()[-160:]}")
                # --lora: one more LoRA beside the speed-up LoRA, read by every branch - also with the speed-up LoRA switched off
                r = run(swap[:-1] + ["--lora", "h3-realism-people-t2v-i2v-r2v:0.5", "--set", "146.value=false", "--write-workflow", "qc/lora.api.json"], work)
                lw = json.loads((work / "qc/lora.api.json").read_text(encoding="utf-8")) if (work / "qc/lora.api.json").is_file() else {}
                added = [k for k, v in lw.items() if v.get("class_type") == "LoraLoaderModelOnly" and k != "145"]
                direct = [k for k, v in lw.items() for x in v.get("inputs", {}).values() if x == ["127", 0] and k not in added]
                if r.returncode != 0 or len(added) != 1 or direct or lw[added[0]]["inputs"] != {
                        "lora_name": "h3-realism-people-t2v-i2v-r2v.safetensors", "strength_model": 0.5, "model": ["127", 0]} \
                        or "h3-realism-people-t2v-i2v-r2v.safetensors @ 0.5" not in r.stdout or "20 steps" not in r.stdout or "turbo_8step" in r.stdout:
                    notes.append(f"--lora: {(r.stderr.strip() or r.stdout.strip())[-220:]}")
                r = run(swap[:-1] + ["--lora", "a_style.safetensors:0.8", "--lora", "b_motion.safetensors:0.6"], work)
                r2 = run(swap[:-1] + ["--lora", "minimax_h3_ref2v_turbo_fusion_8step_v1.0_pruned_comfyui.safetensors"], work)
                if "add up to strength 1.4" not in r.stdout or "two distillation LoRAs" not in r2.stdout:
                    notes.append(f"--lora advice: {r.stdout.strip()[-160:]} | {r2.stdout.strip()[-160:]}")
                # ... a training checkpoint's `step2000` is no speed-up LoRA; one LoRA above 1.3 is above 1.3 in total; a name
                # with a version dot still gets its extension
                r = run(swap[:-1] + ["--lora", "linlan_step2000:0.6"], work)
                r2 = run(swap[:-1] + ["--lora", "a_style_v1.5:1.5"], work)
                r3 = run(swap[:-1] + ["--lora", "a_style_v1.5:1.2"], work)
                if "distillation" in r.stdout or "advice:" in r.stdout or "advice:" in r3.stdout \
                        or "a_style_v1.5.safetensors is loaded at strength 1.5 beside the speed-up LoRA" not in r2.stdout:
                    notes.append(f"--lora, what counts as a speed-up LoRA / one strong LoRA: {r.stdout.strip()[-160:]} | {r2.stdout.strip()[-160:]}")
                # a speed-up LoRA made for the other weights: named as such, and its own shift is not advised on these weights
                # (Ref2VA at shift 6 came out black); with the character swap LoRA it is that LoRA's own recipe
                fl2v_on_ref = swap + ["145.lora_name=minimax_h3_fl2v_turbo_8step_v1.0_768p_comfyui_bf16.safetensors"]
                r, r2 = run(fl2v_on_ref, work), run(fl2v_on_ref + ["--lora", "h3_character_swap_v1.5:1.0"], work)
                said, said2 = ([x for x in o.stdout.splitlines() if "advice:" in x] for o in (r, r2))
                if len(said) != 1 or "use the LoRA made for those weights" not in said[0] or len(said2) != 1 \
                        or "the pairing the author of h3_character_swap_v1.5.safetensors runs" not in said2[0] or "6 / 3" in r.stdout + r2.stdout:
                    notes.append(f"a FL2V speed-up LoRA on the Ref2VA weights: {' | '.join(said + said2)[-300:]}")
                # a run beside the take that is already in the folder: the tag proposed is one whose folder is free - never the
                # folder of the take's own second pass
                for name in ("s03_7", "s03_refine_7"):
                    (work / "takes/tagged/s03" / name).mkdir(parents=True, exist_ok=True)
                    (work / "takes/tagged/s03" / name / "clip.mp4").write_bytes(b"selfcheck")
                tagged = ["--out", "takes/tagged/s03", "--tag", "s03", "--seed", "7"]
                r, r2 = run(swap[:-1] + tagged, work), run([x.replace("h3_ref2va.api.json", "h3_ref2va_refine.api.json") for x in swap[:-1]] + tagged, work)
                (work / "takes/tagged/s03/s03_refine_7/clip.mp4").unlink()
                (work / "takes/tagged/s03/s03_refine_7").rmdir()
                r3 = run([x.replace("h3_ref2va.api.json", "h3_ref2va_refine.api.json") for x in swap[:-1]] + tagged, work)
                if not all("give this run its own --tag (e.g. --tag s03_b)" in x.stdout for x in (r, r2)) or "--tag s03_refine)" not in r3.stdout:
                    notes.append(f"the tag proposed for a run beside an earlier one: {r.stdout.strip()[-200:]} | {r3.stdout.strip()[-200:]}")
                # ... and when the take in that folder is the one a storyboard records as accepted, pushing it aside is a
                # WARNING, not a remark (the comparison with and without a LoRA, typed without a tag of its own)
                (work / "episodes").mkdir(exist_ok=True)
                (work / "episodes/tagged.json").write_text(json.dumps({"segments": [
                    {"id": "s03", "status": "accepted", "accepted_take": {"path": "takes/tagged/s03/s03_7/clip.mp4"}}]}), encoding="utf-8")
                r4 = run(swap[:-1] + tagged, work)
                (work / "episodes/tagged.json").unlink()
                if "WARNING: this folder holds the ACCEPTED take of s03 in episodes/tagged.json" not in r4.stdout \
                        or "Give this run its own --tag (e.g. --tag s03_b)" not in r4.stdout or "1 take(s) above carry a WARNING" not in r4.stdout \
                        or "WARNING" in r.stdout:
                    notes.append(f"a run that would push the accepted take aside: {r4.stdout.strip()[-300:]}")
                # what --media and --set cannot wire is refused, not dropped: a reference video listed in the media file, a value
                # written into a reference slot
                with_video = json.loads((work / "prompts/s03.media.json").read_text(encoding="utf-8"))
                with_video["media"].append({"type": "video", "path": with_video["media"][0]["path"], "role": "reference_video"})
                (work / "prompts/s03_video.media.json").write_text(json.dumps(with_video, ensure_ascii=False), encoding="utf-8")
                r = run([x.replace("prompts/s03.media.json", "prompts/s03_video.media.json") for x in swap[:-1]], work)
                r2 = run(swap + ["136.ref_videos.ref_video_0=@prompts/s03.txt"], work)
                if r.returncode != 2 or "--media wires pictures and voice samples only" not in r.stderr + r.stdout \
                        or r2.returncode != 2 or "a reference slot takes a connection" not in r2.stderr + r2.stdout:
                    notes.append(f"a reference video in the media file / in --set: exits {r.returncode} {r2.returncode} {(r.stderr.strip() or r.stdout.strip())[-160:]}")
                # --crf: the take's mp4 at a chosen H.264 quality - the three inputs SaveVideo's choices lead to
                r = run(swap[:-1] + ["--crf", "16", "--write-workflow", "qc/crf.api.json"], work)
                cw = json.loads((work / "qc/crf.api.json").read_text(encoding="utf-8")) if (work / "qc/crf.api.json").is_file() else {}
                saved = cw.get("92", {}).get("inputs", {})
                r2 = run(swap[:-1] + ["--crf", "99"], work)
                r3 = run(swap[:-1] + ["--crf", "16", "--set", "92.format.codec=av1"], work)
                if r.returncode != 0 or "takes written as H.264 at CRF 16 (node 92" not in r.stdout or r2.returncode != 2 or r3.returncode != 2 \
                        or [saved.get(k) for k in ("format", "format.codec", "format.codec.encoding", "format.codec.encoding.crf")] \
                        != ["auto", "h264", "re-encode", 16]:
                    notes.append(f"--crf: {saved} | {(r.stderr.strip() or r.stdout.strip())[-160:]} | exits {r2.returncode} {r3.returncode}")
                r = run([sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va.api.json"), "--server", "http://127.0.0.1:9",
                         "--media", "prompts/s03.media.json", "--set", "146.value=false", "--dry-run"], work)
                if r.returncode != 0 or "20 steps" not in r.stdout or "LoraLoaderModelOnly" in r.stdout:
                    notes.append(f"h3_ref2va with the LoRA switched off: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # --keep-latent adds the split and the two SaveLatent nodes; --from-latent feeds the refine node from kept files
                r = run([sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va.api.json"), "--server", "http://127.0.0.1:9",
                         "--media", "prompts/s03.media.json", "--keep-latent", "--dry-run", "--write-workflow", "qc/keep.api.json"], work)
                kept_wf = json.loads((work / "qc/keep.api.json").read_text(encoding="utf-8"))
                saves = [v for v in kept_wf.values() if v["class_type"] == "SaveLatent"]
                split = [v for v in kept_wf.values() if v["class_type"] == "LTXVSeparateAVLatent"]
                if r.returncode != 0 or len(saves) != 2 or len(split) != 1 or split[0]["inputs"]["av_latent"] != ["125", 0]:
                    notes.append(f"--keep-latent: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                (work / "kept_take").mkdir(exist_ok=True)
                for n in ("h3_video_00001_.latent", "h3_audio_00001_.latent"):
                    (work / "kept_take" / n).write_bytes(b"selfcheck")
                r = run([sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va_refine.api.json"), "--server", "http://127.0.0.1:9",
                         "--media", "prompts/s03.media.json", "--from-latent", "kept_take", "--dry-run", "--write-workflow", "qc/from.api.json"], work)
                from_wf = json.loads((work / "qc/from.api.json").read_text(encoding="utf-8"))
                src = from_wf["300"]["inputs"]["latent"]
                if r.returncode != 0 or from_wf[src[0]]["class_type"] != "LTXVConcatAVLatent" or "kept first-pass latent" not in r.stdout \
                        or "BasicScheduler" in r.stdout or "s03_refine_" not in r.stdout:      # a refine files itself beside the draft
                    notes.append(f"--from-latent: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # the job around a kept latent follows the take it belongs to: canvas and length come from its record; a canvas
                # or length the command sets itself against that record is warned about, with the fix
                (work / "kept_take/run.json").write_text(json.dumps({
                    "status": "success", "seed": 7, "frames": 124,
                    "first_pass": "MiniMaxH3ReferenceToVideo [136]: 960x544, 124 frames = 5.17s, ref_image_size match, 2 reference image(s), 0 audio"}),
                    encoding="utf-8")
                from_cmd = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va_refine.api.json"), "--server", "http://127.0.0.1:9",
                            "--media", "prompts/s03.media.json", "--from-latent", "kept_take", "--dry-run"]
                r_auto = run(from_cmd, work)
                r_other = run(from_cmd + ["--set", "136.width=1344", "--set", "136.height=768"], work)
                r_len = run(from_cmd + ["--set", "136.length=73"], work)
                if not ("node 136 set from the kept take's record" in r_auto.stdout and "1344x768 -> 960x544" in r_auto.stdout
                        and "continues the take in kept_take (same canvas, same length)" in r_auto.stdout and "!!" not in r_auto.stdout
                        and "enlarges the first pass 2.00x (960x544 -> 1920x1088)" in r_auto.stdout
                        and "WARNING: continues the take in kept_take" in r_other.stdout and "960x544 canvas" in r_other.stdout
                        and "--set 136.width=960 --set 136.height=544" in r_other.stdout and "!! 1 take(s) above carry a WARNING" in r_other.stdout
                        and "124 frames long and the H3 node is now set to 73" in r_len.stdout):
                    notes.append(f"--from-latent, canvas / length from the take: {r_auto.stdout.strip()[-200:]} | {r_other.stdout.strip()[-160:]}")
                # a second pass is compared with its draft by the first-pass settings. The nodes --anchor and --lora add get other
                # ids in a refine workflow than in the draft workflow: the settings name them by the option that added them
                sys.path.insert(0, str(HERE / "h3lib"))
                import takes as sig_records  # noqa: E402
                spec = importlib.util.spec_from_file_location("_selfcheck_submit_sig", HERE / "comfy_submit.py")
                submit_mod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(submit_mod)
                seg = work / "takes/sig/s03"
                (seg / "s03_7").mkdir(parents=True, exist_ok=True)
                both = ["--server", "http://127.0.0.1:9", "--media", "prompts/s03.media.json", "--out", str(seg), "--seed", "7", "--anchor", "--dry-run"]
                lora = ["--lora", "h3-realism-people-t2v-i2v-r2v:0.5"]
                sig_draft = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va_sage.api.json")] + both
                sig_refine = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va_sage_refine.api.json")] + both
                run(sig_draft + lora + ["--write-workflow", "qc/sig_draft.api.json"], work)
                drawn = json.loads((work / "qc/sig_draft.api.json").read_text(encoding="utf-8"))
                made_with = submit_mod.first_pass_signature({k: v for k, v in drawn.items() if isinstance(v, dict) and "class_type" in v})
                here = os.getcwd()
                os.chdir(work)                      # the references of a .media.json are relative to the project root
                try:
                    sent = sig_records.media_inputs_sha(Path("prompts/s03.media.json"))
                finally:
                    os.chdir(here)
                rec = {"status": "success", "seed": 7, "frames": 124, "first_pass": made_with, "inputs_sha": sent}
                (seg / "s03_7/run.json").write_text(json.dumps(rec), encoding="utf-8")
                r_same, r_less = run(sig_refine + lora, work), run(sig_refine, work)
                before = made_with.replace("[--anchor]", "[1207]").replace("[--lora 1]", "[2201]")       # as a take made before listed them
                (seg / "s03_7/run.json").write_text(json.dumps(dict(rec, first_pass=before, overrides=["--lora h3-realism-people-t2v-i2v-r2v:0.5"])),
                                                    encoding="utf-8")
                r_before = run(sig_refine + lora, work)
                for n in ("h3_video_00001_.latent", "h3_audio_00001_.latent"):
                    (seg / "s03_7" / n).write_bytes(b"selfcheck")
                r_kept_before = run(sig_refine + lora + ["--from-latent", str(seg / "s03_7")], work)
                (seg / "s03_7/run.json").write_text(json.dumps(rec), encoding="utf-8")
                r_kept = run(sig_refine + lora + ["--from-latent", str(seg / "s03_7")], work)
                r_kept_less = run(sig_refine + ["--from-latent", str(seg / "s03_7")], work)
                if not (sent and "[--anchor]: pins a picture at frame 0" in made_with and "[--lora 1]: h3-realism-people-t2v-i2v-r2v.safetensors @ 0.5" in made_with
                        and before != made_with
                        and all("the same first-pass settings: this repeats that take" in r.stdout and "WARNING" not in r.stdout
                                for r in (r_same, r_before))
                        and "will NOT repeat that take" in r_less.stdout and "that take: LoraLoaderModelOnly [--lora 1]" in r_less.stdout
                        and "the same --anchor and --lora" in r_less.stdout
                        and all("continues the take in s03_7" in r.stdout and "it was sampled with" not in r.stdout for r in (r_kept, r_kept_before))
                        and "it was sampled with --lora h3-realism-people-t2v-i2v-r2v.safetensors @ 0.5 and this run has none" in r_kept_less.stdout
                        and "(--lora h3-realism-people-t2v-i2v-r2v.safetensors:0.5)" in r_kept_less.stdout):
                    notes.append(f"a draft and its second pass, --anchor and --lora on both: {r_same.stdout.strip()[-200:]} | "
                                 f"{r_less.stdout.strip()[-160:]} | {r_kept_less.stdout.strip()[-160:]}")
                # the same seed with and without a LoRA in one segment (the comparison lora-and-style.md asks for): a second pass
                # by --seed repeats the take that was made its way, whichever of them the folder lists first
                run(sig_draft + ["--write-workflow", "qc/sig_plain.api.json"], work)
                plain_wf = json.loads((work / "qc/sig_plain.api.json").read_text(encoding="utf-8"))
                plain = submit_mod.first_pass_signature({k: v for k, v in plain_wf.items() if isinstance(v, dict) and "class_type" in v})
                (seg / "a_plain_7").mkdir(exist_ok=True)
                (seg / "a_plain_7/run.json").write_text(json.dumps(dict(rec, first_pass=plain)), encoding="utf-8")
                r_two_lora, r_two_plain = run(sig_refine + lora, work), run(sig_refine, work)
                shutil.rmtree(seg / "a_plain_7")
                if not (plain != made_with
                        and "same prompt and references as s03_7 and the same first-pass settings: this repeats that take" in r_two_lora.stdout
                        and "(not a_plain_7, made with other settings from the same seed)" in r_two_lora.stdout
                        and "same prompt and references as a_plain_7 and the same first-pass settings: this repeats that take" in r_two_plain.stdout
                        and "(not s03_7, made with other settings from the same seed)" in r_two_plain.stdout
                        and "WARNING" not in r_two_lora.stdout + r_two_plain.stdout):
                    notes.append(f"two takes of one seed, with and without a LoRA: {r_two_lora.stdout.strip()[-220:]} | {r_two_plain.stdout.strip()[-220:]}")
                # ... and by what the model ran with: a take sampled without the speed-up LoRA and with ref_image_size max. The
                # reference size follows the take's record like canvas and length; another speed-up setup in the second pass is said
                slow = submit_mod.first_pass_signature(submit_mod.effective(
                    {k: (dict(v, inputs=dict(v["inputs"], **({"value": False} if k == "146" else {"ref_image_size": "max"} if k == "136" else {})))
                         if k in ("146", "136") else v) for k, v in drawn.items() if isinstance(v, dict) and "class_type" in v}))
                (seg / "s03_7/run.json").write_text(json.dumps(dict(rec, first_pass=slow)), encoding="utf-8")
                kept_cmd = sig_refine + lora + ["--from-latent", str(seg / "s03_7")]
                r_slow, r_slow_ok = run(kept_cmd, work), run(kept_cmd + ["--set", "146.value=false", "--set", "300.steps_override=0"], work)
                r_slow_size = run(kept_cmd + ["--set", "136.ref_image_size=match"], work)
                if not ("ref_image_size max" in slow and "turbo" not in slow
                        and "ref_image_size match -> max" in r_slow.stdout and "WARNING" not in r_slow.stdout
                        and "Note: it was sampled with no speed-up LoRA in the chain" in r_slow.stdout
                        and "--set 146.value=false - 105:126.value in h3_fl2va* - together with --set 300.steps_override=0" in r_slow.stdout
                        and "Note:" not in r_slow_ok.stdout and "WARNING" not in r_slow_ok.stdout
                        and "prepared with ref_image_size max and the H3 node now has match" in r_slow_size.stdout
                        and "--set 136.ref_image_size=max" in r_slow_size.stdout):
                    notes.append(f"--from-latent, the model the take was sampled with: {r_slow.stdout.strip()[-260:]} | {r_slow_size.stdout.strip()[-160:]}")
                # ... and on which ComfyUI: after an upgrade in the middle of an episode a first pass run again from the seed is not
                # certain to be that take (the model code changed between 0.37.2 and 0.50.0); a kept latent still is
                old_rec = {"comfyui_version": "0.37.2"}
                v_seed, v_kept = submit_mod.other_version(old_rec, "0.50.0"), submit_mod.other_version(old_rec, "0.50.0", from_latent=True)
                if "made on ComfyUI 0.37.2, this server is 0.50.0" not in v_seed or "--from-latent" not in v_seed \
                        or "the latent is the take" not in v_kept or submit_mod.other_version(old_rec, "0.37.2") \
                        or submit_mod.other_version(old_rec, None) or submit_mod.other_version({}, "0.50.0"):
                    notes.append(f"a take made on another ComfyUI version: {v_seed[-160:]} | {v_kept[-120:]}")
                # a take keeps what it was made from (prompt.txt + media.json): submitting from that copy files beside that take
                made = work / "takes/keep/s03/s03_7"
                made.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(work / "prompts/s03.txt", made / "prompt.txt")
                copy = json.loads((work / "prompts/s03.media.json").read_text(encoding="utf-8"))
                copy.update(prompt_file="prompt.txt", copied_from="prompts/s03.media.json")
                (made / "media.json").write_text(json.dumps(copy, ensure_ascii=False), encoding="utf-8")
                (made / "run.json").write_text(json.dumps({"status": "success", "seed": 7}), encoding="utf-8")
                r = run([sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_ref2va_refine.api.json"), "--server", "http://127.0.0.1:9",
                         "--media", str(made / "media.json"), "--seed", "7", "--dry-run"], work)
                if r.returncode != 0 or "prompt prompt.txt" not in r.stdout or "s03_refine_7" not in r.stdout \
                        or f"output folder: {made.parent}" not in r.stdout:
                    notes.append(f"--media from a take's own copy: {(r.stderr.strip() or r.stdout.strip())[-220:]}")
                # stills: what the workflow still lacks is refused with the --set that supplies it; a complete job shows size and prompt
                (work / "bust.txt").write_text("a studio portrait of a tall man in a grey coat, soft window light", encoding="utf-8")
                t2i = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "qwen21_t2i.api.json"), "--server", "http://127.0.0.1:9", "--out", "qc/t2i", "--dry-run"]
                edit = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "qwen_edit2511_2ref.api.json"), "--server", "http://127.0.0.1:9", "--out", "qc/edit",
                        "--dry-run", "--set", "170:151.prompt=Keep the same person as Picture 1, in the room of Picture 2", "--set", "41.image=@bible/face.png"]
                for what, r, need in (("an empty prompt", run(t2i, work), "prompt is empty"),
                                      ("a misspelt --set name", run(t2i + ["--set", "459:452.text=@bust.txt", "--set", "459:452.prompt=@bust.txt"], work), "no input `text`"),
                                      ("a picture slot left open", run(edit, work), "no file given yet")):
                    if r.returncode != 2 or need not in (r.stdout + r.stderr):
                        notes.append(f"stills, {what}: {(r.stderr.strip() or r.stdout.strip())[-160:]}")
                r = run(edit + ["--set", "42.image=@bible/room.png"], work)
                if r.returncode != 0 or "1344x768" not in r.stdout or "prompt (" not in r.stdout or "image2" not in r.stdout:
                    notes.append(f"stills, a complete edit job: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # the text-to-picture model for projects that earn money: its prompt input is called `text`, not `prompt`
                zt = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "zimage_turbo_t2i.api.json"), "--server", "http://127.0.0.1:9",
                      "--out", "qc/zt2i", "--dry-run"]
                for what, r, need, code in (
                        ("Z-Image, an empty prompt", run(zt, work), "--set 57:27.text=@", 2),
                        ("Z-Image, a master", run(zt + ["--set", "57:27.text=@bust.txt", "--set", "57:13.width=2048", "--set", "57:13.height=1152"], work),
                         "2048x1152", 0)):
                    if r.returncode != code or need not in (r.stdout + r.stderr) or (code == 0 and "advice:" in r.stdout):
                        notes.append(f"stills, {what}: {(r.stderr.strip() or r.stdout.strip())[-160:]}")
                # the score: what a music encoder calls its prompt is `tags`; the preview states the length, tempo and key
                mu = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "acestep15_music.api.json"), "--server", "http://127.0.0.1:9",
                      "--out", "qc/score", "--tag", "score", "--dry-run"]
                for what, r, need, code in (
                        ("music, no description", run(mu, work), "--set 94.tags=@", 2),
                        ("music, a 62 s instrumental", run(mu + ["--set", "94.tags=low strings, felt piano, dark and restrained", "--set", "120.value=62",
                                                                  "--set", "94.bpm=72", "--set", "94.keyscale=D minor"], work),
                         "62 s, 72 BPM, D minor", 0)):
                    if r.returncode != code or need not in (r.stdout + r.stderr) or (code == 0 and "[Instrumental]" not in r.stdout):
                        notes.append(f"{what}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # a job queued into a take folder earlier and never collected (the script was stopped, the conversation lost):
                # another command for the same folder does not queue over it, and names the way to fetch it
                pend = work / "qc/pend/take_1"
                pend.mkdir(parents=True, exist_ok=True)
                (pend / "handle.json").write_text(json.dumps({"prompt_id": "p-1", "fingerprint": "of another command", "seed": 1, "queued_at": 1.0,
                                                              "server": "http://127.0.0.1:9", "command": "x"}), encoding="utf-8")
                st = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "selftest_no_model.api.json"), "--server", "http://127.0.0.1:9",
                      "--set", "1.image=@bible/face.png", "--out", "qc/pend", "--tag", "take", "--dry-run"]
                r_dry = run(st, work)
                r_col = run([sys.executable, str(HERE / "comfy_submit.py"), "--collect", "qc/pend/take_1"], work)
                r_none = run([sys.executable, str(HERE / "comfy_submit.py"), "--collect", "qc/pend/nothing_here"], work)
                if "[pending] NOT queued" not in r_dry.stdout or "--collect" not in r_dry.stdout or "add --confirm" in r_dry.stdout \
                        or not (pend / "handle.json").exists():
                    notes.append(f"an uncollected job in the take folder: {(r_dry.stderr.strip() or r_dry.stdout.strip())[-240:]}")
                if r_col.returncode != 2 or "cannot reach ComfyUI" not in r_col.stderr or r_none.returncode != 1 or "no readable handle.json" not in r_none.stderr:
                    notes.append(f"--collect without a server / without a handle: {r_col.stderr.strip()[-160:]} | {r_none.stderr.strip()[-160:]}")
                # slips the server would accept or answer with a bare HTTP 400: a prompt file named without @, a size typed as WxH,
                # a size this pipeline has no use for (advice only)
                for what, r, need, code in (
                        ("a prompt file without @", run(t2i + ["--set", "459:452.prompt=bust.txt"], work), "that is a file name", 2),
                        ("a size written as WxH", run(t2i + ["--set", "459:452.prompt=@bust.txt", "--set", "459:456.width=2688x1536"], work), "takes a number", 2),
                        ("an unusual size", run(edit + ["--set", "42.image=@bible/room.png", "--set", "170:300.width=1920", "--set", "170:300.height=1080"], work),
                         "not a size this pipeline uses", 0)):
                    if r.returncode != code or need not in (r.stdout + r.stderr):
                        notes.append(f"stills, {what}: {(r.stderr.strip() or r.stdout.strip())[-160:]}")
                # a first-frame segment has its own refine workflow (same second pass, on the FL2VA weights with their shift)
                i2v = json.loads(json.dumps(ep))
                i2v["segments"][2]["mode"] = "i2va"
                (work / "ep_i2v.json").write_text(json.dumps(i2v, ensure_ascii=False, indent=1), encoding="utf-8")
                run([sys.executable, str(HERE / "build_prompts.py"), "ep_i2v.json", "--out", "prompts_i2v", "--only", "s03"], work)
                r = run([sys.executable, str(HERE / "comfy_submit.py"), str(flows / "h3_fl2va_refine.api.json"), "--server", "http://127.0.0.1:9",
                         "--media", "prompts_i2v/s03.media.json", "--dry-run"], work)
                if r.returncode != 0 or not all(w in r.stdout for w in ("second pass to 1920x1088", "first_frame", "shift video 6.0")) or "advice:" in r.stdout:
                    notes.append(f"h3_fl2va_refine with a first-frame segment: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                r = run([sys.executable, str(HERE / "lint_prompt.py"), str(flows / "smoke_test_prompt.txt"), "--seconds", "5", "--images", "0", "--audios", "0"], work)
                if r.returncode != 0:
                    notes.append(f"smoke_test_prompt.txt does not lint: {r.stdout.strip()[-160:]}")
                broken = [f.name for f in sorted(flows.glob("*.api.json"))
                          if not all(isinstance(v, dict) and "class_type" in v and "inputs" in v for v in json.loads(f.read_text(encoding="utf-8")).values())]
                good = not notes and not broken and len(list(flows.glob("*.api.json"))) >= 18
                record("shipped workflows (draft, Sage, refine for both families, LoRA switch, kept latent; stills refuse what is missing or mistyped)", "PASS" if good else "FAIL",
                       f"{len(list(flows.glob('*.api.json')))} workflow files" if good else "; ".join(notes + broken)[:300])
            except Exception as e:  # noqa: BLE001
                record("shipped workflows", "FAIL", f"{type(e).__name__}: {e}")

            # the whole exchange with a server - ask what it has, upload, queue, wait, fetch, free - against a stand-in that,
            # like the ComfyUI releases to come, answers under /api only (0.50.0 already logs a deprecation warning for the
            # spelling without the prefix). It is the documented connection test, minus ComfyUI
            server = None
            try:
                video = (work / "selects" / "s01.mp4").read_bytes()
                server, state = stand_in_comfyui(video)
                url = f"http://127.0.0.1:{server.server_address[1]}"
                notes = []
                r = run([sys.executable, str(HERE / "check_setup.py"), "--server", url + "/"], work)        # a trailing slash is tolerated
                if r.returncode != 1 or "ComfyUI 0.37.2" not in r.stdout or "connection test (no model)" not in r.stdout:
                    notes.append(f"check_setup.py: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                cmd = [sys.executable, str(HERE / "comfy_submit.py"), str(flows / "selftest_no_model.api.json"), "--server", url,
                       "--set", "1.image=@bible/face.png", "--out", "qc/stand_in", "--poll", "0.2", "--free-every", "1"]
                r = run(cmd, work)
                took = work / "qc/stand_in/take_1"
                rec = json.loads((took / "run.json").read_text(encoding="utf-8")) if (took / "run.json").is_file() else {}
                got = took / "selftest_00001_.mp4"
                if r.returncode != 0 or rec.get("status") != "success" or rec.get("seconds") != 2.5 \
                        or not got.is_file() or not got.read_bytes().startswith(video) or "/free sent" not in r.stdout:
                    notes.append(f"comfy_submit.py: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-240:]}")
                jobs = len(state["jobs"])
                r = run(cmd, work)                                   # the same command again: the take is there, nothing is queued
                if r.returncode != 0 or len(state["jobs"]) != jobs or "already finished" not in r.stdout:
                    notes.append(f"the same command again queued a second job: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # a job queued and never fetched is collected from its folder alone
                if (took / "handle.json").is_file():
                    (took / "run.json").unlink(missing_ok=True)
                    got.unlink(missing_ok=True)
                    r = run([sys.executable, str(HERE / "comfy_submit.py"), "--collect", "qc/stand_in/take_1", "--poll", "0.2"], work)
                    if r.returncode != 0 or not got.is_file() or len(state["jobs"]) != jobs:
                        notes.append(f"--collect: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # inputs under a choice (SaveVideo: container -> codec -> encoding -> quality) are named with dots; the server
                # reads only the ones the choices lead to and drops the rest in silence, so the check has to say it
                crf = ["--set", "5.format=mp4", "--set", "5.format.codec=h264", "--set", "5.format.codec.encoding=re-encode",
                       "--set", "5.format.codec.encoding.crf=16"]
                r = run(cmd[:5] + ["--set", "1.image=@bible/face.png", "--out", "qc/stand_in_crf", "--poll", "0.2"] + crf, work)
                sent = list(state["jobs"].values())[-1]["prompt"].get("5", {}).get("inputs", {}) if len(state["jobs"]) > jobs else {}
                if r.returncode != 0 or [sent.get(k) for k in ("format", "format.codec", "format.codec.encoding", "format.codec.encoding.crf")] \
                        != ["mp4", "h264", "re-encode", 16]:
                    notes.append(f"nested --set: exit {r.returncode}, sent {sent}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                jobs = len(state["jobs"])
                r = run(cmd[:5] + ["--set", "1.image=@bible/face.png", "--out", "qc/stand_in_bad", "--preflight-only", "--crf", "16"], work)
                if r.returncode != 0 or "preflight ok" not in r.stdout:
                    notes.append(f"--crf against the node's definition: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                stale = json.loads((flows / "selftest_no_model.api.json").read_text(encoding="utf-8"))      # the file itself is not judged
                stale["5"]["inputs"]["format.codec.encoding.crf"] = 16
                (work / "qc/stale_key.api.json").write_text(json.dumps(stale), encoding="utf-8")
                r = run([cmd[0], cmd[1], "qc/stale_key.api.json"] + cmd[3:5] + ["--set", "1.image=@bible/face.png", "--out", "qc/stand_in_bad",
                                                                              "--preflight-only"], work)
                if r.returncode != 0 or "preflight ok" not in r.stdout:
                    notes.append(f"a workflow file with an unread input was refused: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                for sets, expect in ((crf[6:], "format.codec.encoding.crf is read by nothing - format.codec = 'auto' brings no further inputs"),
                                     (crf[2:4] + ["--set", "5.format.codec.encoding=reencode"], "is not one of its choices ['auto', 're-encode']"),
                                     (crf[:6], "needs the input format.codec.encoding.crf as well"),
                                     (["--set", "5.format.codec=x264"], "is not one of its choices ['auto', 'h264', 'av1']"),
                                     (["--set", "3.amount.step=2"], "`amount` is an ordinary input that brings no further inputs"),
                                     (crf[:2] + ["--set", "5.format.codec.encodng=re-encode"], "format.codec.encodng is read by nothing")):
                    r = run(cmd[:5] + ["--set", "1.image=@bible/face.png", "--out", "qc/stand_in_bad", "--preflight-only"] + sets, work)
                    if r.returncode != 2 or expect not in r.stderr or len(state["jobs"]) != jobs:
                        notes.append(f"nested --set {' '.join(sets)}: exit {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
                # a confirmation is given for the take AND the folder it goes to: the id of one destination does not run the job
                # into another, nor over another run's files; the confirmed command runs, and passes again once the take is there
                conf = cmd[:5] + ["--set", "1.image=@bible/face.png", "--out", "qc/confirm", "--poll", "0.2", "--tag"]

                def batch_of(r) -> str:
                    return next((ln.split()[1].rstrip(":") for ln in r.stdout.splitlines() if ln.startswith("batch ")), "")
                id_one, id_two = batch_of(run(conf + ["one", "--dry-run"], work)), batch_of(run(conf + ["two", "--dry-run"], work))
                jobs = len(state["jobs"])
                r_other = run(conf + ["two", "--confirm", id_one], work)              # approved for `one`, sent to `two`
                r_ok = run(conf + ["one", "--confirm", id_one], work)
                r_again = run(conf + ["one", "--confirm", id_one], work)
                held = work / "qc/confirm/two_1"
                held.mkdir(parents=True, exist_ok=True)
                (held / "clip.mp4").write_bytes(video)
                (held / "run.json").write_text(json.dumps({"status": "success", "fingerprint": "of another job", "files": [str(held / "clip.mp4")]}),
                                               encoding="utf-8")
                r_over = run(conf + ["two", "--dry-run"], work)
                if not id_one or id_one == id_two or r_other.returncode != 2 or "where it would go" not in r_other.stderr \
                        or r_ok.returncode != 0 or r_again.returncode != 0 or "already finished" not in r_again.stdout \
                        or len(state["jobs"]) != jobs + 1 or "_prev_" not in r_over.stdout or batch_of(r_over) in ("", id_two):
                    notes.append(f"--confirm and the take folder: ids {id_one} {id_two} {batch_of(r_over)}, exits {r_other.returncode} "
                                 f"{r_ok.returncode} {r_again.returncode}: {(r_other.stderr.strip() or r_other.stdout.strip())[-200:]}")
                bare = sorted({x for x in state["seen"] if not x.split(" ", 1)[1].startswith("/api/")})
                routes = {x.split(" ", 1)[1].rsplit("/", 1)[0] if "/history/" in x else x.split(" ", 1)[1] for x in state["seen"]}
                missed = sorted({"/api/system_stats", "/api/object_info", "/api/upload/image", "/api/prompt", "/api/history", "/api/queue",
                                 "/api/view", "/api/free"} - routes)
                if bare:
                    notes.append(f"requests without the /api prefix: {bare[:4]}")
                if missed:
                    notes.append(f"routes never asked for: {missed}")
                record("a job through a stand-in server (ask, upload, queue, wait, fetch, collect, free - every request under /api; "
                       "inputs under a choice are checked against the node's definition)",
                       "PASS" if not notes else "FAIL", f"{len(state['seen'])} requests" if not notes else "; ".join(notes)[:600])
            except Exception as e:  # noqa: BLE001
                record("a job through a stand-in server", "FAIL", f"{type(e).__name__}: {e}")
            finally:
                if server is not None:
                    server.shutdown()
                    server.server_close()

        # a misspelt field would otherwise be ignored in silence, and a negation is the instruction the model most often draws
        typo = json.loads(json.dumps(ep))
        typo["segments"][1]["shots"][0]["on_screen_charcters"] = typo["segments"][1]["shots"][0]["on_screen_characters"]
        typo["segments"][0]["shots"][0]["action"] = "Hero walks from the door to the window and does not look back."
        (work / "ep_typo.json").write_text(json.dumps(typo, ensure_ascii=False, indent=1), encoding="utf-8")
        r = run([sys.executable, str(HERE / "validate_episode.py"), "ep_typo.json"], work)
        warned = r.returncode == 0 and "did you mean 'on_screen_characters'" in r.stdout and "negation" in r.stdout
        record("validate_episode.py warns about a misspelt field and a negation", "PASS" if warned else "FAIL",
               "" if warned else (r.stderr.strip() or r.stdout.strip())[-300:])

        # an accepted segment keeps the prompt its take was made from: a same-seed refine run has to start from it
        try:
            script("build_prompts.py", ["ep.json", "--out", "prompts_kept"], work)
            before = (work / "prompts_kept/s01.txt").read_bytes()
            later = json.loads(json.dumps(ep))
            later["segments"][0].update(status="accepted", observed_end_state="Hero stands at frame centre facing the window, hands at his sides.")
            later["segments"][0]["shots"][0]["action"] = "Hero walks from the door to the window, stops there and folds his arms."
            (work / "ep_later.json").write_text(json.dumps(later, ensure_ascii=False, indent=1), encoding="utf-8")
            r = run([sys.executable, str(HERE / "build_prompts.py"), "ep_later.json", "--out", "prompts_kept"], work)
            same = (work / "prompts_kept/s01.txt").read_bytes() == before and "kept as they are: s01" in r.stdout
            r = run([sys.executable, str(HERE / "build_prompts.py"), "ep_later.json", "--out", "prompts_kept", "--only", "s01"], work)
            rebuilt = (work / "prompts_kept/s01.txt").read_bytes() != before
            record("build_prompts.py leaves an accepted segment's prompt alone (rebuilds it with --only)", "PASS" if same and rebuilt else "FAIL",
                   "" if same and rebuilt else f"kept {same}, rebuilt on request {rebuilt}: {(r.stderr.strip() or r.stdout.strip())[-200:]}")
        except Exception as e:  # noqa: BLE001
            record("build_prompts.py leaves an accepted segment's prompt alone", "FAIL", f"{type(e).__name__}: {e}")

        # the model checker tells a missing file from one that did not finish downloading, without touching anything
        try:
            (work / "cf/models/vae").mkdir(parents=True, exist_ok=True)
            (work / "cf/models/vae/minimax_h3_audio_vae_fp32.safetensors").write_bytes(b"x" * 1000)
            r = run([sys.executable, str(HERE / "fetch_models.py"), "--comfyui", "cf", "--sets", "ref2va"], work)
            told = r.returncode == 1 and "INCOMPLETE models/vae/minimax_h3_audio_vae_fp32.safetensors" in r.stdout \
                and "MISSING    models/diffusion_models/minimax_h3_ref2va_pruned_int8_convrot.safetensors" in r.stdout \
                and (work / "cf/models/vae/minimax_h3_audio_vae_fp32.safetensors").stat().st_size == 1000
            record("fetch_models.py (check only: missing and unfinished files told apart)", "PASS" if told else "FAIL",
                   "" if told else (r.stderr.strip() or r.stdout.strip())[-240:])
        except Exception as e:  # noqa: BLE001
            record("fetch_models.py", "FAIL", f"{type(e).__name__}: {e}")

        # plan first, reconcile after: a take confirmed with --as-planned leaves the next segment's prompt (and its drafts) valid
        try:
            flow = json.loads(json.dumps(ep))
            flow["segments"][1]["continuity"] = "@observed"
            (work / "ep_flow.json").write_text(json.dumps(flow, ensure_ascii=False, indent=1), encoding="utf-8")
            r1 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_flow.json", "--out", "prompts_flow"], work)
            r2 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_flow.json", "--out", "prompts_flow", "--allow-planned"], work)
            planned = (work / "prompts_flow/s02.txt").read_bytes()
            r3 = run([sys.executable, str(HERE / "observe_take.py"), "selects/s01.mp4", "--episode", "ep_flow.json", "--segment", "s01",
                      "--as-planned", "--out", "qc/observe_flow"], work)
            r4 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_flow.json", "--out", "prompts_flow"], work)
            kept = "WAITING" in r1.stdout and "planned end of s01" in r2.stdout and r3.returncode == 0 \
                and (work / "prompts_flow/s02.txt").read_bytes() == planned and "[unchanged]" in r4.stdout
            r5 = run([sys.executable, str(HERE / "observe_take.py"), "selects/s01.mp4", "--episode", "ep_flow.json", "--segment", "s01",
                      "--write", "Hero stands by the door with his back to the window, one hand on the handle.", "--confidence", "medium",
                      "--deviation", "he went to the door, not the window", "--out", "qc/observe_flow"], work)
            r6 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_flow.json", "--out", "prompts_flow"], work)
            changed = r5.returncode == 0 and "CHANGED since the last build" in r6.stdout
            record("plan first, reconcile after (--allow-planned, observe_take --as-planned, change report)", "PASS" if kept and changed else "FAIL",
                   "" if kept and changed else f"kept {kept}, change reported {changed}: {(r4.stdout.strip() + ' | ' + r6.stdout.strip())[-260:]}")
        except Exception as e:  # noqa: BLE001
            record("plan first, reconcile after", "FAIL", f"{type(e).__name__}: {e}")

        # the stills planner: every picture the storyboard names gets a prompt file and a command with the right workflow and inputs
        try:
            look = "a Chinese man in his forties, about 180 cm and lean, with a long face, short black hair and a grey wool coat over a white shirt"
            st = json.loads(json.dumps(ep))
            st["characters"][0].update(sheet_phrase=look, reference_images=["bible/chars/hero_face.png", "bible/chars/hero_full.png"])
            st["scenes"][0]["reference_images"] = ["bible/scenes/room_master.png"]          # none of these pictures exists yet
            st["segments"][2]["first_frame"] = "first/s03.png"
            st["segments"][2]["first_frame_prompt"] = (
                f"Keep exactly the same person as Picture 1: same face, hairstyle and clothes ({look}). The room is the one in Picture 2: "
                "same walls, furniture and light direction. New photo: A cinematic film still. A medium close-up, the man sits on the chair "
                "at the window, lips closed. Exactly 1 person in the frame. Soft daylight from the window on the left.")
            (work / "ep_stills.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            plan_cmd = [sys.executable, str(HERE / "plan_stills.py"), "ep_stills.json", "--prompts", "stills/prompts", "--out", "stills/plan.md"]
            r = run(plan_cmd, work)
            plan_text = (work / "stills/plan.md").read_text(encoding="utf-8") if (work / "stills/plan.md").exists() else ""
            files = sorted(x.name for x in (work / "stills/prompts").glob("*.txt")) if (work / "stills/prompts").is_dir() else []
            r2 = run(plan_cmd, work)
            good = r.returncode == 0 and "5 to make = 18 candidates" in r.stdout and "keyframe_prompt" in r.stdout \
                and files == ["first_s03.txt", "hero_bust.txt", "hero_face.txt", "hero_full.txt", "room_master.txt"] \
                and "qwen_edit2511_2ref.api.json" in plan_text and "41.image=@bible/chars/hero_face.png" in plan_text \
                and "42.image=@bible/scenes/room_s03_crop.png" in plan_text and "41.image=@bible/chars/hero_bust.png" in plan_text \
                and "-> `first/s03.png`" in plan_text and "--set 459:456.width=2688 --set 459:456.height=1536" in plan_text \
                and look in (work / "stills/prompts/hero_full.txt").read_text(encoding="utf-8") \
                and "5 kept as they were" in r2.stdout
            rz = run([sys.executable, str(HERE / "plan_stills.py"), "ep_stills.json", "--prompts", "stills/prompts", "--out", "stills/plan_z.md",
                      "--t2i", "zimage"], work)
            plan_z = (work / "stills/plan_z.md").read_text(encoding="utf-8") if (work / "stills/plan_z.md").exists() else ""
            good = good and rz.returncode == 0 and "zimage_turbo_t2i.api.json" in plan_z and "57:27.text=@stills/prompts/hero_bust.txt" in plan_z \
                and "--set 57:13.width=2048 --set 57:13.height=1152" in plan_z and "qwen21_t2i" not in plan_z \
                and "qwen_edit2511_2ref.api.json" in plan_z           # the edit model stays the same
            # a choice made once holds: the bare command another tool prints must not fall back to the research-licence model
            # or to the default canvas; giving the option again changes it, --forget drops what was remembered
            base_cmd = [sys.executable, str(HERE / "plan_stills.py"), "ep_stills.json", "--prompts", "stills/prompts"]
            rz2 = run(base_cmd + ["--out", "stills/plan_z2.md", "--canvas", "1536x864"], work)
            rz3 = run(base_cmd + ["--out", "stills/plan_z3.md"], work)
            rz4 = run(base_cmd + ["--out", "stills/plan_z4.md", "--forget"], work)
            pz = {n: ((work / f"stills/plan_z{n}.md").read_text(encoding="utf-8") if (work / f"stills/plan_z{n}.md").exists() else "") for n in (2, 3, 4)}
            good = good and "as chosen in an earlier run" in rz2.stdout and "--t2i zimage" in rz2.stdout and "qwen21_t2i" not in pz[2] \
                and "170:300.width=1536 --set 170:300.height=864" in pz[2] \
                and "--canvas 1536x864" in rz3.stdout and "zimage_turbo_t2i.api.json" in pz[3] and "170:300.width=1536" in pz[3] \
                and "as chosen in an earlier run" not in rz4.stdout and "qwen21_t2i.api.json" in pz[4] and "170:300.width=1536" not in pz[4] \
                and run(base_cmd + ["--canvas", "1536x860"], work).returncode != 0
            record("plan_stills.py (prompt files and one command per picture, inputs read from the Picture N sentences)", "PASS" if good else "FAIL",
                   "" if good else f"{files} | {(r.stderr.strip() or r.stdout.strip())[-260:]} | {rz.stdout.strip()[-160:]}")
            # pictures the storyboard names but nobody has made yet are a to-do list, not errors: the storyboard is checked before the stills exist
            v = run([sys.executable, str(HERE / "validate_episode.py"), "ep_stills.json"], work)
            listed = v.returncode == 0 and " + bible/chars/hero_face.png" in v.stdout and " + first/s03.png" in v.stdout \
                and "still to make" in v.stdout and "ERROR" not in v.stdout
            record("validate_episode.py lists the pictures still to make (not errors)", "PASS" if listed else "FAIL",
                   "" if listed else (v.stderr.strip() or v.stdout.strip())[-260:])
            # after a picture is made the storyboard changes: the prompt file follows, the picture is listed to make again;
            # a prompt file edited by hand is left as it is
            (work / "first").mkdir(exist_ok=True)
            (work / "first/s03.png").write_bytes(b"selfcheck")
            run(plan_cmd, work)                                   # sees the picture: made from the prompt of now
            st["segments"][2]["first_frame_prompt"] = st["segments"][2]["first_frame_prompt"].replace("sits on the chair", "stands")
            (work / "ep_stills.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            r3 = run(plan_cmd, work)
            (work / "stills/prompts/hero_bust.txt").write_text("my own portrait text\n", encoding="utf-8")
            st["characters"][0]["sheet_phrase"] = look + ", a silver ring on the left hand"       # the storyboard moves on after the hand edit
            (work / "ep_stills.json").write_text(json.dumps(st, ensure_ascii=False, indent=1), encoding="utf-8")
            r4 = run(plan_cmd, work)
            follows = "1 updated from the storyboard (first_s03.txt)" in r3.stdout and "MAKE AGAIN (1)" in r3.stdout \
                and "stands at the window" in (work / "stills/prompts/first_s03.txt").read_text(encoding="utf-8") \
                and (work / "stills/prompts/hero_bust.txt").read_text(encoding="utf-8") == "my own portrait text\n" \
                and "hero_bust.txt differs from what the storyboard gives now and was kept as it is" in r4.stdout.replace("\\", "/") \
                and "silver ring" in (work / "stills/prompts/hero_full.txt").read_text(encoding="utf-8") and "MAKE AGAIN (1)" in r4.stdout
            # a picture made from another picture goes out of date when that input is made again: the first frame of a
            # two-step frame, a frame made from a face picture
            (work / "first/s03.png").write_bytes(b"made from the prompt of now")
            (work / "bible/chars").mkdir(parents=True, exist_ok=True)
            (work / "bible/chars/hero_face.png").write_bytes(b"face v1")
            run(plan_cmd, work)                                   # both on disk: recorded as belonging together
            (work / "bible/chars/hero_face.png").write_bytes(b"face v2")
            r5 = run(plan_cmd, work)
            plan5 = (work / "stills/plan.md").read_text(encoding="utf-8")
            follows = follows and "first/s03.png" in r5.stdout.split("MAKE AGAIN")[-1] \
                and "made from an earlier version of bible/chars/hero_face.png" in plan5 \
                and "For other candidates of the same prompt" in plan5      # a picture on disk keeps its command
            # a scene crop is cut by hand from the scene master: when the master is made again, the crop is listed to cut again
            (work / "bible/scenes").mkdir(parents=True, exist_ok=True)
            (work / "bible/scenes/room_master.png").write_bytes(b"master v1")
            (work / "bible/scenes/room_s03_crop.png").write_bytes(b"crop of v1")
            run(plan_cmd, work)                                   # both on disk: the crop belongs to this master
            (work / "bible/scenes/room_master.png").write_bytes(b"master v2")
            r6 = run(plan_cmd, work)
            follows = follows and "CUT AGAIN (1): bible/scenes/room_s03_crop.png" in r6.stdout \
                and "CUT AGAIN - the scene master was made again" in (work / "stills/plan.md").read_text(encoding="utf-8")
            # a newer version of the skill words a template differently: same storyboard, so the prompt file and the picture stand
            import hashlib as _hl
            mf = work / "stills/prompts/.stills_plan.json"
            man = json.loads(mf.read_text(encoding="utf-8"))
            earlier = "A studio portrait in the wording of an earlier version.\n"
            (work / "stills/prompts/hero_full.txt").write_text(earlier, encoding="utf-8")
            man["prompts"]["hero_full.txt"] = _hl.sha256(earlier.strip().encode("utf-8")).hexdigest()[:16]
            mf.write_text(json.dumps(man), encoding="utf-8")
            r7 = run(plan_cmd, work)
            follows = follows and "written by another version of this script" in r7.stdout and "hero_full.txt" in r7.stdout \
                and (work / "stills/prompts/hero_full.txt").read_text(encoding="utf-8") == earlier and "updated from the storyboard" not in r7.stdout
            # the person an over-the-shoulder frame looks past gets the back view once one is planned, never the face
            ots = json.loads(json.dumps(st))
            ots["characters"].append({"id": "guest", "name": "Guest", "sheet_phrase": "a woman in her thirties with a short bob and a red scarf",
                                      "reference_images": ["bible/chars/guest_face.png"]})
            ots["segments"][2]["character_ids"] = ["hero", "guest"]
            ots["segments"][2]["shots"][0]["framing"] = "a medium shot of {hero} over the shoulder of {guest}"
            ots["segments"][2]["shots"][0]["on_screen_characters"] = ["hero", "guest"]
            ots["segments"][2]["first_frame_prompt"] = (
                f"Keep exactly the same person as Picture 1 ({ots['characters'][0]['sheet_phrase']}). Keep the same person as Picture 2 "
                "(a woman in her thirties with a short bob and a red scarf). New photo: a medium shot of the man over her shoulder.")
            (work / "ep_ots.json").write_text(json.dumps(ots, ensure_ascii=False, indent=1), encoding="utf-8")
            ots_cmd = [sys.executable, str(HERE / "plan_stills.py"), "ep_ots.json", "--prompts", "stills/prompts_ots", "--out", "stills/plan_ots.md"]
            o1 = run(ots_cmd, work)
            p1 = (work / "stills/plan_ots.md").read_text(encoding="utf-8")
            o2 = run(ots_cmd + ["--back", "guest"], work)
            p2 = (work / "stills/plan_ots.md").read_text(encoding="utf-8")
            follows = follows and "over the shoulder of guest" in o1.stdout and "42.image=@bible/chars/guest_face.png" in p1 \
                and "over the shoulder of guest" not in o2.stdout and "42.image=@bible/chars/guest_back.png" in p2
            record("plan_stills.py follows the storyboard (changed prompt rewritten, its picture listed to make again, hand edits kept)",
                   "PASS" if follows else "FAIL", "" if follows else f"{r3.stdout.strip()[-260:]} | {r4.stdout.strip()[-200:]} | {r5.stdout.strip()[-200:]}")
        except Exception as e:  # noqa: BLE001
            record("plan_stills.py", "FAIL", f"{type(e).__name__}: {e}")

        # a take is checked against what it was made from: another segment's take and a draft made from an earlier prompt
        # are refused, the out-of-date drafts are listed on every build, and a changed earlier ending keeps being warned about
        try:
            import takes as take_records  # noqa: E402
            from storyboard import frames_for_seconds as _frames  # noqa: E402
            s1, s2 = flow["segments"][0], flow["segments"][1]
            (work / "ep_guard.json").write_text(json.dumps(flow, ensure_ascii=False, indent=1), encoding="utf-8")
            run([sys.executable, str(HERE / "build_prompts.py"), "ep_guard.json", "--out", "prompts/guard", "--allow-planned"], work)
            spec = json.loads((work / "prompts/guard" / f"{s2['id']}.media.json").read_text(encoding="utf-8"))
            cwd = os.getcwd()
            os.chdir(work)                      # the references of a .media.json are relative to the project root
            try:
                sha0 = take_records.media_inputs_sha(Path("prompts/guard") / f"{s2['id']}.media.json")
            finally:
                os.chdir(cwd)
            draft = work / "takes/guard" / s2["id"] / f"{s2['id']}_1001"
            draft.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(work / "selects/s02.mp4", draft / "clip.mp4")
            (draft / "run.json").write_text(json.dumps({"status": "success", "seed": 1001, "segment": s2["id"], "inputs_sha": sha0,
                                                        "frames": _frames(s2["duration"]), "opens_from": spec.get("opens_from"),
                                                        "media_json": f"prompts/guard/{s2['id']}.media.json"}), encoding="utf-8")
            obs = [sys.executable, str(HERE / "observe_take.py")]
            common = ["--episode", "ep_guard.json", "--out", "qc/observe_guard"]
            g1 = run(obs + ["selects/s01.mp4", "--segment", s1["id"], "--as-planned"] + common, work)
            b1 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_guard.json", "--out", "prompts/guard"], work)
            fresh = g1.returncode == 0 and "[unchanged]" in b1.stdout and "EARLIER" not in b1.stdout and sha0 is not None
            g2 = run(obs + ["selects/s01.mp4", "--segment", s1["id"], "--write",
                            "Hero stands by the door with his back to the window, one hand on the handle.", "--confidence", "medium",
                            "--deviation", "he went to the door"] + common, work)
            b2 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_guard.json", "--out", "prompts/guard"], work)
            b3 = run([sys.executable, str(HERE / "build_prompts.py"), "ep_guard.json", "--out", "prompts/guard"], work)
            lasting = g2.returncode == 0 and "CHANGED since the last build" in b2.stdout and "[unchanged]" in b3.stdout \
                and "1 finished take(s)" in b2.stdout and "1 finished take(s)" in b3.stdout
            g3 = run(obs + [str(draft / "clip.mp4"), "--segment", s2["id"], "--as-planned"] + common, work)
            state3 = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))["segments"][1].get("status", "planned")
            g4 = run(obs + [str(draft / "clip.mp4"), "--segment", s1["id"], "--as-planned"] + common, work)
            refused = g3.returncode != 0 and "EARLIER version" in (g3.stderr + g3.stdout) and not state3.startswith("accepted") \
                and g4.returncode != 0 and f"made for segment {s2['id']}" in (g4.stderr + g4.stdout)
            g5 = run(obs + [str(draft / "clip.mp4"), "--segment", s2["id"], "--as-planned", "--stale-ok"] + common, work)
            took = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))["segments"][1].get("accepted_take") or {}
            v1 = run([sys.executable, str(HERE / "validate_episode.py"), "ep_guard.json"], work)
            knowingly = g5.returncode == 0 and took.get("inputs_sha") == sha0 and took.get("cut_checked") and "another state than" not in v1.stdout
            g6 = run(obs + ["selects/s01.mp4", "--segment", s1["id"], "--write",
                            "Hero sits on the floor under the window with both hands on his knees, facing the door.", "--confidence", "high",
                            "--deviation", "he sat down"] + common, work)
            v2 = run([sys.executable, str(HERE / "validate_episode.py"), "ep_guard.json"], work)
            g7 = run(obs + [str(draft / "clip.mp4"), "--segment", s2["id"], "--as-planned", "--stale-ok"] + common, work)
            v3 = run([sys.executable, str(HERE / "validate_episode.py"), "ep_guard.json"], work)
            warned = g6.returncode == 0 and "CHECK THE CUT" in g6.stdout and "another state than" in v2.stdout \
                and g7.returncode == 0 and "another state than" not in v3.stdout          # looked at and confirmed: the warning ends
            # the accepted take is a file: the validator says so when it is gone or has other content than when it was accepted
            moved = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))
            moved["segments"][0]["accepted_take"]["path"] = "selects/no_longer_here.mp4"
            moved["segments"][1]["accepted_take"]["sha256"] = "0" * 64
            (work / "ep_guard_moved.json").write_text(json.dumps(moved, ensure_ascii=False, indent=1), encoding="utf-8")
            v4 = run([sys.executable, str(HERE / "validate_episode.py"), "ep_guard_moved.json"], work)
            warned = warned and "is not on disk" in v4.stdout and "has other content than the take that was accepted" in v4.stdout \
                and "is not on disk" not in v3.stdout and "has other content" not in v3.stdout
            good = fresh and lasting and refused and knowingly and warned
            record("takes are checked against what they were made from (wrong segment, out-of-date draft, changed earlier ending)",
                   "PASS" if good else "FAIL",
                   "" if good else f"fresh {fresh}, lasting marker {lasting}, refused {refused}, --stale-ok {bool(knowingly)}, warned {warned}: "
                                   f"{(g3.stderr.strip() or g3.stdout.strip())[-200:]} | {b3.stdout.strip()[-200:]} | {v2.stdout.strip()[-200:]}")
            # the edit list says so when a clip is not the accepted take nor a second pass of it; a copy in a selects folder
            # is traced to the take it was copied from
            seg_takes = work / "takes/guard" / s2["id"]
            other, refine = seg_takes / f"{s2['id']}_1002", seg_takes / f"{s2['id']}_refine_1001"
            for folder, seed, source, tagged in ((other, 1002, "selects/s03.mp4", "other"), (refine, 1001, "selects/s02.mp4", "refine")):
                folder.mkdir(parents=True, exist_ok=True)
                run(["ffmpeg", "-v", "error", "-y", "-i", source, "-c", "copy", "-metadata", f"comment={tagged}", str(folder / "clip.mp4")], work)
                (folder / "run.json").write_text(json.dumps({"status": "success", "seed": seed, "segment": s2["id"], "inputs_sha": sha0}),
                                                 encoding="utf-8")
            (work / "picked").mkdir(exist_ok=True)
            shutil.copyfile(refine / "clip.mp4", work / "picked/final_cut.mp4")                 # a copy without a record beside it
            edl = [sys.executable, str(HERE / "make_edl.py"), "ep_guard.json", "--selects", "selects", "--overwrite"]
            e1 = run(edl + ["--out", "edit/guard_a.edl.json", "--pick", f"{s2['id']}={other / 'clip.mp4'}"], work)
            e2 = run(edl + ["--out", "edit/guard_b.edl.json", "--pick", f"{s2['id']}={refine / 'clip.mp4'}"], work)
            e3 = run(edl + ["--out", "edit/guard_c.edl.json", "--pick", f"{s2['id']}={work / 'picked/final_cut.mp4'}"], work)
            e4 = run(edl + ["--out", "edit/guard_d.edl.json", "--pick", f"{s2['id']}={draft / 'clip.mp4'}"], work)
            e5 = run([sys.executable, str(HERE / "make_edl.py"), "ep_guard.json", "--selects", "selects", "--out", "edit/guard_a.edl.json"], work)
            told = f"WARN {s2['id']}" in e1.stdout and "another seed" in e1.stdout and "CHECK: " in e1.stdout \
                and all(f"WARN {s2['id']}" not in e.stdout and "cannot tell what this file was made from" not in e.stdout
                        and "which is not the accepted take" not in e.stdout and e.returncode == e1.returncode
                        for e in (e2, e3, e4)) \
                and f"WARN {s2['id']} (entry kept from guard_a.edl.json" in e5.stdout    # a kept entry is checked again on every run
            # a line edited in the storyboard after its take was accepted: the subtitles would show words nobody says
            edited = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))
            spoken = edited["segments"][1]["shots"][1]["dialogue"][0]["text"]
            edited["segments"][1]["shots"][1]["dialogue"][0]["text"] = "现在就开始"
            (work / "ep_guard_edited.json").write_text(json.dumps(edited, ensure_ascii=False, indent=1), encoding="utf-8")
            e6 = run([sys.executable, str(HERE / "make_edl.py"), "ep_guard_edited.json", "--selects", "selects", "--out", "edit/guard_e.edl.json",
                      "--pick", f"{s2['id']}={draft / 'clip.mp4'}"], work)
            told = told and "lines are not the ones the accepted take was made with" in e6.stdout and spoken in e6.stdout \
                and "lines are not the ones" not in e4.stdout
            # the accepted take's prompt and seed with other settings (a 20-step re-shoot) is another take, not a second pass
            twin = seg_takes / f"{s2['id']}_full_1001"
            twin.mkdir(parents=True, exist_ok=True)
            run(["ffmpeg", "-v", "error", "-y", "-i", str(draft / "clip.mp4"), "-c", "copy", "-metadata", "comment=twin", str(twin / "clip.mp4")], work)
            drec = json.loads((draft / "run.json").read_text(encoding="utf-8"))
            drec["first_pass"] = "BasicScheduler [124]: 8 steps, scheduler simple; MiniMaxH3ReferenceToVideo [136]: 1344x768, 148 frames"
            (draft / "run.json").write_text(json.dumps(drec), encoding="utf-8")
            (twin / "run.json").write_text(json.dumps(dict(drec, first_pass=drec["first_pass"].replace("8 steps", "20 steps"))), encoding="utf-8")
            e7 = run(edl + ["--out", "edit/guard_t.edl.json", "--pick", f"{s2['id']}={twin / 'clip.mp4'}"], work)
            (twin / "run.json").write_text(json.dumps(drec), encoding="utf-8")          # made again with the same settings: the same take
            e8 = run(edl + ["--out", "edit/guard_t2.edl.json", "--pick", f"{s2['id']}={twin / 'clip.mp4'}"], work)
            shutil.rmtree(twin)
            told = told and "but was made with other settings" in e7.stdout and "20 steps" in e7.stdout and f"WARN {s2['id']}" not in e8.stdout
            # a second pass is the take refined only when the model that ran it is the one that made the take (the take sampled
            # with --lora, the second pass continued from its latent without), and - run again from the seed - when its first
            # pass was set up as the take's was
            kept_rec = (refine / "run.json").read_text(encoding="utf-8")
            with_lora = drec["first_pass"] + "; LoraLoaderModelOnly [--lora 1]: linlan_v3.safetensors @ 0.6"
            (draft / "run.json").write_text(json.dumps(dict(drec, first_pass=with_lora)), encoding="utf-8")
            second = {"status": "success", "seed": 1001, "segment": s2["id"], "inputs_sha": sha0, "second_pass": True}
            (refine / "run.json").write_text(json.dumps(dict(second, from_latent=str(draft), first_pass=drec["first_pass"])), encoding="utf-8")
            e9 = run(edl + ["--out", "edit/guard_m.edl.json", "--pick", f"{s2['id']}={refine / 'clip.mp4'}"], work)
            (refine / "run.json").write_text(json.dumps(dict(second, from_latent=str(draft), first_pass=with_lora)), encoding="utf-8")
            e10 = run(edl + ["--out", "edit/guard_m2.edl.json", "--pick", f"{s2['id']}={refine / 'clip.mp4'}"], work)
            (refine / "run.json").write_text(json.dumps(dict(second, first_pass=with_lora.replace("8 steps", "20 steps"))), encoding="utf-8")
            e11 = run(edl + ["--out", "edit/guard_m3.edl.json", "--pick", f"{s2['id']}={refine / 'clip.mp4'}"], work)
            (draft / "run.json").write_text(json.dumps(drec), encoding="utf-8")
            (refine / "run.json").write_text(kept_rec, encoding="utf-8")
            told = told and "not with the model that made it" in e9.stdout and "--lora linlan_v3.safetensors @ 0.6" in e9.stdout \
                and f"WARN {s2['id']}" not in e10.stdout \
                and "its first pass was run again from the seed with other settings" in e11.stdout and "20 steps" in e11.stdout
            # a clip of another shape than the film (a portrait source in a 16:9 film): the edit list and the mix say what each
            # way of fitting does to it - it is not taken for a draft that was left unrefined
            tall = work / "picked/tall.mp4"
            run(["ffmpeg", "-v", "error", "-y", "-i", str(draft / "clip.mp4"), "-vf", "scale=432:768", "-c:a", "copy", "-preset", "ultrafast",
                 str(tall)], work)
            e12 = run(edl + ["--out", "edit/guard_tall.edl.json", "--pick", f"{s2['id']}={tall}"], work)
            mix_dry = [sys.executable, str(HERE / "mix_episode.py"), "edit/guard_tall.edl.json", "--out", "final/tall.mp4", "--dry-run"]
            m_cover, m_contain = run(mix_dry, work), run(mix_dry + ["--fit", "contain"], work)
            m_thin = run([sys.executable, str(HERE / "mix_episode.py"), "edit/guard_b.edl.json", "--out", "final/g.mp4", "--dry-run",
                          "--fit", "contain"], work)
            told = told and f"WARN {s2['id']}: the clip is 432x768" in e12.stdout and "432x768:" not in e12.stdout \
                and all("shows only 32 % of its height (the middle; another part with \"focus_y\"" in x.stdout for x in (e12, m_cover)) \
                and "leaves 68 % of the frame black (left and right)" in m_contain.stdout and "--fit cover shows only" not in m_contain.stdout \
                and "15 px left and right" in m_thin.stdout and "the clip is" not in m_thin.stdout
            # a rough cut made before the takes were chosen carries no warning of its own: the mix looks at the storyboard again
            rough = json.loads((work / "edit/guard_b.edl.json").read_text(encoding="utf-8"))
            undecided = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))
            undecided["segments"][1]["status"] = "planned"
            undecided["segments"][1].pop("accepted_take", None)
            (work / "ep_guard_undecided.json").write_text(json.dumps(undecided, ensure_ascii=False), encoding="utf-8")
            (work / "edit/guard_rough.edl.json").write_text(json.dumps(dict(rough, episode="ep_guard_undecided.json"), ensure_ascii=False), encoding="utf-8")
            m_ok = run([sys.executable, str(HERE / "mix_episode.py"), "edit/guard_b.edl.json", "--out", "final/g.mp4", "--dry-run"], work)
            m_rough = run([sys.executable, str(HERE / "mix_episode.py"), "edit/guard_rough.edl.json", "--out", "final/g.mp4", "--dry-run"], work)
            told = told and rough.get("episode") == "ep_guard.json" and f"WARN  {s2['id']}:" not in m_ok.stdout \
                and f"WARN  {s2['id']}: the storyboard records no accepted take" in m_rough.stdout \
                and "checked against the storyboard as it is now" in m_rough.stdout
            # ... and a film made of a clip that was not chosen ends with its own exit code, unless a rough cut was asked for
            m_made = run([sys.executable, str(HERE / "mix_episode.py"), "edit/guard_rough.edl.json", "--out", "final/g_rough.mp4",
                          "--preset", "ultrafast"], work)
            m_meant = run([sys.executable, str(HERE / "mix_episode.py"), "edit/guard_rough.edl.json", "--out", "final/g_rough.mp4",
                           "--preset", "ultrafast", "--rough-cut"], work)
            try:
                rough_rep = json.loads((work / "final/g_rough.mix.report.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                rough_rep = {}
            told = told and m_made.returncode == 4 and "is not the film that was chosen" in m_made.stdout and m_meant.returncode == 0 \
                and rough_rep.get("clips_not_accepted", 0) >= 1 and rough_rep.get("rough_cut") is True
            record("make_edl.py compares each clip with the accepted take (another seed warned; a refine, and a copy of it, pass)",
                   "PASS" if told else "FAIL", "" if told else f"{e1.stdout.strip()[-200:]} | {e3.stdout.strip()[-200:]} | {e5.stdout.strip()[-160:]} | "
                                                             f"model: {e9.stdout.strip()[-160:]} / {e11.stdout.strip()[-160:]} | shape: "
                                                             f"{e12.stdout.strip()[-200:]} / {m_cover.stdout.strip()[-160:]} / {m_thin.stdout.strip()[-160:]} | "
                                                             f"twin: {e7.stdout.strip()[-200:]} / {e8.stdout.strip()[-120:]} | mix: "
                                                             f"{(m_ok.stderr.strip() or m_ok.stdout.strip())[-160:]} / {(m_rough.stderr.strip() or m_rough.stdout.strip())[-200:]} | "
                                                             f"made rc {m_made.returncode}: {(m_made.stderr.strip() or m_made.stdout.strip())[-200:]} / meant rc {m_meant.returncode}")
            # the overview of a project reads all of this back: what is accepted, which second pass belongs to it, what the
            # edit uses, and - for a storyboard nothing has been made from yet - the first step
            st_a = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard",
                        "--selects", "selects", "--edl", "edit/guard_b.edl.json", "--json", "qc/status.json"], work)
            st_b = run([sys.executable, str(HERE / "project_status.py"), "ep.json", "--prompts", "prompts_none", "--takes", "takes/none",
                        "--edl", "edit/none.edl.json"], work)
            status = json.loads((work / "qc/status.json").read_text(encoding="utf-8")) if (work / "qc/status.json").exists() else {}
            seen = st_a.returncode == 0 and f"second pass {s2['id']}_refine_1001" in st_a.stdout and "of the accepted take" in st_a.stdout \
                and "the accepted take or a second pass of it" in st_a.stdout and len(status.get("segments", [])) == len(flow["segments"]) \
                and st_b.returncode == 0 and "not built yet" in st_b.stdout and "build_prompts.py" in st_b.stdout and "no edit list yet" in st_b.stdout
            # an edit list that holds another clip than the accepted take, and no second pass yet: the command that swaps it in
            shutil.copytree(work / "takes/guard", work / "takes/guard_nr")
            shutil.rmtree(work / "takes/guard_nr" / s2["id"] / f"{s2['id']}_refine_1001")
            st_c = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard_nr",
                        "--selects", "selects", "--edl", "edit/guard_a.edl.json"], work)
            seen = seen and st_c.returncode == 0 and "the edit list holds another clip for this segment" in st_c.stdout \
                and f"--pick {s2['id']}=" in st_c.stdout and "a cut that is not the final one" not in st_a.stdout
            # someone who speaks in a later ref2va segment and has no voice sample: said at the top, before any segment
            novoice = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))
            spoken_seg = next(g for g in novoice["segments"] if any(sh.get("dialogue") for sh in g["shots"]))
            said = next(d for sh in spoken_seg["shots"] for d in sh.get("dialogue") or [])
            later_seg = novoice["segments"][novoice["segments"].index(spoken_seg) + 1]      # the same person speaks again, not accepted yet
            later_seg["shots"][0]["dialogue"] = [dict(said)]
            (work / "ep_guard_novoice.json").write_text(json.dumps(novoice, ensure_ascii=False, indent=1), encoding="utf-8")
            st_d = run([sys.executable, str(HERE / "project_status.py"), "ep_guard_novoice.json", "--prompts", "prompts/guard", "--takes", "takes/guard",
                        "--selects", "selects", "--edl", "edit/guard_b.edl.json"], work)
            top = st_d.stdout.split("\n" + s1["id"] + "  ")[0]
            wanted = said["speaker"]
            seen = seen and st_d.returncode == 0 and "first (a voice sample" not in st_a.stdout and "first (a voice sample" in top \
                and wanted in top and "is accepted - cut the sample from its take now" in top and f"build the prompt of {later_seg['id']}" in top \
                and "voice sample" in st_d.stdout.split("\n" + later_seg["id"] + "  ")[-1].split("after the segments")[0]
            # the commands it prints repeat how the project is run: the workflow file and the canvas of the drafts it already has
            # (not a one-off switch), and the takes log
            earlier = work / "takes/guard_nr" / s1["id"] / "made_before"
            earlier.mkdir(parents=True, exist_ok=True)
            (earlier / "run.json").write_text(json.dumps({"status": "success", "seed": 7, "workflow": "x/h3_ref2va_sage.api.json",
                                                          "overrides": ["136.width=864", "136.height=480", "146.value=false"]}), encoding="utf-8")
            st_f = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard_nr",
                        "--selects", "selects", "--edl", "edit/guard_a.edl.json"], work)
            drafts_line = next((ln for ln in st_f.stdout.splitlines() if "make drafts:" in ln), "")
            seen = seen and "h3_ref2va_sage.api.json" in drafts_line and "--set 136.width=864 --set 136.height=480" in drafts_line \
                and "146.value" not in drafts_line.split(" (workflow")[0] and "--log logs/takes.csv" in drafts_line and "--lora" not in drafts_line \
                and "made_before was also made with --set 146.value=false, not repeated here" in drafts_line
            # ... and the LoRA the episode's drafts were made with. The second pass of an accepted take repeats that take's own
            # --lora (and --anchor, when its first pass is sampled again from the seed) and the file quality of the project's second passes
            (earlier / "run.json").write_text(json.dumps({"status": "success", "seed": 7, "workflow": "x/h3_ref2va_sage.api.json",
                                                          "overrides": ["136.width=864", "136.height=480", "--lora my style.safetensors:0.6", "--crf 16"]}),
                                              encoding="utf-8")
            polished = work / "takes/guard_nr" / s1["id"] / "polished_before"
            polished.mkdir(parents=True, exist_ok=True)
            (polished / "run.json").write_text(json.dumps({"status": "success", "seed": 7, "workflow": "x/h3_ref2va_sage_refine.api.json",
                                                           "overrides": ["--crf 14"]}), encoding="utf-8")
            acc_rec = json.loads((draft / "run.json").read_text(encoding="utf-8"))
            (draft / "run.json").write_text(json.dumps(dict(
                acc_rec, overrides=["--lora linlan_v3:0.8"],
                first_pass=str(acc_rec.get("first_pass") or "") + "; MiniMaxH3AddGuide [1207]: pins a picture at frame 0")), encoding="utf-8")
            st_l = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard_nr",
                        "--selects", "selects", "--edl", "edit/guard_a.edl.json"], work)
            (draft / "run.json").write_text(json.dumps(acc_rec), encoding="utf-8")
            shutil.rmtree(polished)
            lora_line = next((ln for ln in st_l.stdout.splitlines() if "make drafts:" in ln), "")
            refine_line = next((ln for ln in st_l.stdout.split("\n" + s2["id"] + "  ")[-1].splitlines()
                                if "refine the accepted take:" in ln or "To refine it after all:" in ln), "")
            seen = seen and '--set 136.height=480 --lora "my style.safetensors:0.6" --crf 16 --log' in lora_line \
                and "size and --crf / --lora as in the drafts" in lora_line \
                and "--lora linlan_v3:0.8 --crf 14" in refine_line and "my style" not in refine_line and "--seed None" not in st_l.stdout \
                and ("--from-latent" in refine_line or f"--seed {acc_rec.get('seed')} --anchor --lora" in refine_line)
            # ... and that take's own --set (the Turbo switch, a sampler, the reference size - not the canvas of another draft):
            # a 20-step take is refined without the speed-up LoRA and with steps_override 0
            (draft / "run.json").write_text(json.dumps(dict(acc_rec, overrides=[
                "146.value=false", "123.sampler_name=res_multistep", "136.ref_image_size=max", "--lora linlan_v3:0.8"])), encoding="utf-8")
            st_s = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard_nr",
                        "--selects", "selects", "--edl", "edit/guard_a.edl.json"], work)
            slow_line = next((ln for ln in st_s.stdout.split("\n" + s2["id"] + "  ")[-1].splitlines()
                              if "refine the accepted take:" in ln or "To refine it after all:" in ln), "")
            # (no second pass in the project yet: the command saves at --crf 16, the quality SKILL.md step 6 gives)
            seen = seen and ("--set 146.value=false --set 123.sampler_name=res_multistep --set 136.ref_image_size=max "
                             "--set 300.steps_override=0 --lora linlan_v3:0.8 --crf 16") in slow_line and "136.width=864" not in slow_line
            # a second pass that did not run the model the take was made with (here: the take has --lora, the second pass that
            # continued its latent has none) is named on the takes line, and the next step is to run it again - beside it
            fp = "UNETLoader [127]: base.safetensors; MiniMaxH3ReferenceToVideo [136]: 1344x768, 148 frames, ref_image_size match"
            with_lora = fp + "; LoraLoaderModelOnly [--lora 1]: linlan_v3.safetensors @ 0.8"
            (draft / "run.json").write_text(json.dumps(dict(acc_rec, overrides=["--lora linlan_v3:0.8"], first_pass=with_lora)), encoding="utf-8")
            bare = work / "takes/guard_nr" / s2["id"] / f"{s2['id']}_refine_{acc_rec.get('seed')}"
            bare.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(draft / "clip.mp4", bare / "clip.mp4")
            (bare / "run.json").write_text(json.dumps({"status": "success", "seed": acc_rec.get("seed"), "segment": s2["id"],
                                                       "inputs_sha": acc_rec.get("inputs_sha"), "second_pass": True,
                                                       "from_latent": str(draft), "first_pass": fp, "overrides": [],
                                                       "workflow": "x/h3_ref2va_sage_refine.api.json", "files": [str(bare / "clip.mp4")]}),
                                         encoding="utf-8")
            st_m = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard_nr",
                        "--selects", "selects", "--edl", "edit/guard_a.edl.json"], work)
            (bare / "run.json").write_text(json.dumps(dict(json.loads((bare / "run.json").read_text(encoding="utf-8")), first_pass=with_lora)),
                                         encoding="utf-8")
            st_m2 = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard_nr",
                         "--selects", "selects", "--edl", "edit/guard_a.edl.json"], work)
            (draft / "run.json").write_text(json.dumps(acc_rec), encoding="utf-8")
            shutil.rmtree(bare)
            mine_m, mine_m2 = (x.stdout.split("\n" + s2["id"] + "  ")[-1] for x in (st_m, st_m2))
            seen = seen and "!! not run the way the take was made: the take was sampled with --lora linlan_v3.safetensors @ 0.8" in mine_m \
                and "run it again with the take's own settings:" in mine_m and f"--tag {s2['id']}_refine_b --dry-run" in mine_m \
                and "--lora linlan_v3:0.8" in mine_m.split("run it again with the take's own settings:")[-1] \
                and "not run the way the take was made" not in mine_m2 and "run it again with" not in mine_m2 \
                and "saved without --crf" in mine_m2 and "saved with" not in st_a.stdout.split("\n" + s2["id"] + "  ")[-1].split("\n\n")[0]
            # the draft commands follow the ACCEPTED takes - the files of their model chain included (another speed-up LoRA) -
            # and a later draft made another way, one arm of a comparison, changes nothing but is named at the top
            shutil.copytree(work / "takes/guard_nr", work / "takes/guard_way")
            way_ep = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))
            way_seg = next(g for g in way_ep["segments"] if g["id"] == s2["id"])
            way_seg["accepted_take"]["path"] = str(way_seg["accepted_take"]["path"]).replace("takes/guard/", "takes/guard_way/")
            (work / "ep_guard_way.json").write_text(json.dumps(way_ep, ensure_ascii=False, indent=1), encoding="utf-8")
            way_take = work / "takes/guard_way" / s2["id"] / f"{s2['id']}_1001"
            way_rec = dict(acc_rec, workflow="x/h3_ref2va_sage.api.json", first_pass=fp,
                           overrides=["145.lora_name=fusion_lite.safetensors", "136.width=864", "136.height=480", "123.sampler_name=res_multistep"])
            (way_take / "run.json").write_text(json.dumps(way_rec), encoding="utf-8")
            trial = work / "takes/guard_way" / s1["id"] / "made_before"
            trial.mkdir(parents=True, exist_ok=True)
            (trial / "run.json").write_text(json.dumps({"status": "success", "seed": 7, "workflow": "x/h3_ref2va_sage.api.json",
                                                        "overrides": ["--lora trial.safetensors:0.4"]}), encoding="utf-8")
            later = (trial / "run.json").stat().st_mtime + 50
            os.utime(trial / "run.json", (later, later))
            way_edl = json.loads((work / "edit/guard_a.edl.json").read_text(encoding="utf-8"))
            way_entry = next(e for e in way_edl["segments"] if e["id"] == s2["id"])
            way_entry["video"] = way_seg["accepted_take"]["path"]
            (work / "edit/guard_way.edl.json").write_text(json.dumps(way_edl, ensure_ascii=False), encoding="utf-8")
            way_cmd = [sys.executable, str(HERE / "project_status.py"), "ep_guard_way.json", "--prompts", "prompts/guard", "--takes", "takes/guard_way",
                       "--selects", "selects"]
            st_w = run(way_cmd + ["--edl", "edit/guard_way.edl.json"], work)
            way_line = next((ln for ln in st_w.stdout.splitlines() if "make drafts:" in ln), "")
            way_note = next((ln for ln in st_w.stdout.splitlines() if ln.startswith("note: the latest draft")), "")
            way_block = st_w.stdout.split("\n" + s2["id"] + "  ")[-1].split("\n\n")[0]
            seen = seen and "--set 136.width=864 --set 136.height=480 --set 145.lora_name=fusion_lite.safetensors" in way_line \
                and "trial" not in way_line and f"as in the accepted take {s2['id']}_1001; " in way_line \
                and "123.sampler_name" not in way_line.split(" (workflow")[0] \
                and f"{s2['id']}_1001 was also made with --set 123.sampler_name=res_multistep, not repeated here" in way_line \
                and "(made_before) was made another way than the accepted takes (--lora trial.safetensors:0.4 instead of" in way_note \
                and f"follow the accepted take {s2['id']}_1001" in way_note \
                and "the draft is in the edit as it is (it was saved without --crf" in way_block \
                and "--set 145.lora_name=fusion_lite.safetensors" in way_block.split("To refine it after all:")[-1] \
                and "--crf 16 --log" in way_block.split("To refine it after all:")[-1]
            # ... a draft saved with --crf is not called plain; and of two second passes of the take the later one is offered
            # when the edit holds the earlier (the clip made again with --crf 16 has to be picked - nothing else says so)
            (way_take / "run.json").write_text(json.dumps(dict(way_rec, overrides=way_rec["overrides"] + ["--crf 16"])), encoding="utf-8")
            st_w2 = run(way_cmd + ["--edl", "edit/guard_way.edl.json"], work)
            (way_take / "run.json").write_text(json.dumps(way_rec), encoding="utf-8")
            resaved = work / "takes/guard_way" / s2["id"] / f"{s2['id']}_crf16_{acc_rec.get('seed')}"
            resaved.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(way_take / "clip.mp4", resaved / "clip.mp4")
            (resaved / "run.json").write_text(json.dumps(dict(way_rec, overrides=way_rec["overrides"] + ["--crf 16"],
                                                              files=[str(resaved / "clip.mp4")])), encoding="utf-8")
            way_entry["video"] = os.path.relpath(resaved / "clip.mp4", work).replace(os.sep, "/")
            (work / "edit/guard_way1.edl.json").write_text(json.dumps(way_edl, ensure_ascii=False), encoding="utf-8")
            st_w1 = run(way_cmd + ["--edl", "edit/guard_way1.edl.json"], work)
            shutil.rmtree(resaved)
            block1 = st_w1.stdout.split("\n" + s2["id"] + "  ")[-1].split("\n\n")[0]
            seen = seen and "the accepted take or a second pass of it" in block1 and "the draft is in the edit as it is. To refine" in block1 \
                and "saved without --crf" not in block1
            passes = []
            for i, (tag, more) in enumerate((("refine", []), ("crf16", ["--crf 16"]))):
                d = work / "takes/guard_way" / s2["id"] / f"{s2['id']}_{tag}_{acc_rec.get('seed')}"
                d.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(way_take / "clip.mp4", d / "clip.mp4")
                (d / "run.json").write_text(json.dumps({"status": "success", "seed": acc_rec.get("seed"), "segment": s2["id"],
                                                        "inputs_sha": acc_rec.get("inputs_sha"), "second_pass": True, "from_latent": str(way_take),
                                                        "first_pass": fp, "overrides": more, "workflow": "x/h3_ref2va_sage_refine.api.json",
                                                        "files": [str(d / "clip.mp4")]}), encoding="utf-8")
                os.utime(d / "run.json", (later + 100 * (i + 1), later + 100 * (i + 1)))
                passes.append(d)
            way_entry["video"] = os.path.relpath(passes[0] / "clip.mp4", work).replace(os.sep, "/")
            (work / "edit/guard_way2.edl.json").write_text(json.dumps(way_edl, ensure_ascii=False), encoding="utf-8")
            st_w3 = run(way_cmd + ["--edl", "edit/guard_way2.edl.json"], work)
            way_entry["video"] = os.path.relpath(passes[1] / "clip.mp4", work).replace(os.sep, "/")
            (work / "edit/guard_way3.edl.json").write_text(json.dumps(way_edl, ensure_ascii=False), encoding="utf-8")
            st_w4 = run(way_cmd + ["--edl", "edit/guard_way3.edl.json"], work)
            block3, block4 = (x.stdout.split("\n" + s2["id"] + "  ")[-1].split("\n\n")[0] for x in (st_w3, st_w4))
            seen = seen and "saved without --crf" not in st_w2.stdout.split("\n" + s2["id"] + "  ")[-1].split("\n\n")[0] \
                and (f"optional   the edit list uses {passes[0].name}, saved without --crf; {passes[1].name} is a later second pass of the "
                     f"same take, saved with --crf 16. To put that one into the edit:") in block3 \
                and f"--pick {s2['id']}=" in block3.split("To put that one into the edit:")[-1] and passes[1].name in block3.split("--pick")[-1] \
                and "is a later second pass" not in block4
            if not seen:
                print("    overview, the way of the accepted takes:", way_line[-300:], "|", way_note[:300], "|", way_block[-500:], "|", block3[-500:])
            # accepted takes that were not all made one way (a LoRA for one character, a trial on one segment): named at the
            # top, so that what belonged to one segment is taken out of the commands that repeat the most recent one
            plain = work / "takes/guard_way" / s1["id"] / f"{s1['id']}_plain"
            plain.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(way_take / "clip.mp4", plain / "clip.mp4")
            (plain / "run.json").write_text(json.dumps({"status": "success", "seed": 3, "segment": s1["id"], "workflow": "x/h3_ref2va_sage.api.json",
                                                        "overrides": ["136.width=864", "136.height=480"],
                                                        "files": [str(plain / "clip.mp4")]}), encoding="utf-8")
            os.utime(plain / "run.json", (later - 5000, later - 5000))
            mixed_ep = json.loads((work / "ep_guard_way.json").read_text(encoding="utf-8"))
            mixed_s1 = next(g for g in mixed_ep["segments"] if g["id"] == s1["id"])
            mixed_s1["status"] = "accepted"
            mixed_s1["accepted_take"] = {"path": os.path.relpath(plain / "clip.mp4", work).replace(os.sep, "/")}
            (work / "ep_guard_mixed.json").write_text(json.dumps(mixed_ep, ensure_ascii=False, indent=1), encoding="utf-8")
            st_x = run([way_cmd[0], way_cmd[1], "ep_guard_mixed.json"] + way_cmd[3:] + ["--edl", "edit/guard_way.edl.json"], work)
            mixed_note = next((ln for ln in st_x.stdout.splitlines() if ln.startswith("note: the accepted takes were not all made one way")), "")
            # ... and a clip without a take record (made by hand in the ComfyUI window, another model) is not offered a
            # second pass from "its seed": the refine workflow would make another clip from the segment's prompt
            hand = work / "handmade" / "swap.mp4"
            hand.parent.mkdir(exist_ok=True)
            shutil.copyfile(way_take / "clip.mp4", hand)
            hand_ep = json.loads((work / "ep_guard_way.json").read_text(encoding="utf-8"))
            hand_seg = next(g for g in hand_ep["segments"] if g["id"] == s2["id"])
            hand_seg["accepted_take"] = {"path": "handmade/swap.mp4"}
            (work / "ep_guard_hand.json").write_text(json.dumps(hand_ep, ensure_ascii=False, indent=1), encoding="utf-8")
            hand_edl = json.loads((work / "edit/guard_way.edl.json").read_text(encoding="utf-8"))
            next(e for e in hand_edl["segments"] if e["id"] == s2["id"])["video"] = "handmade/swap.mp4"
            (work / "edit/guard_hand.edl.json").write_text(json.dumps(hand_edl, ensure_ascii=False), encoding="utf-8")
            st_h = run([way_cmd[0], way_cmd[1], "ep_guard_hand.json"] + way_cmd[3:] + ["--edl", "edit/guard_hand.edl.json"], work)
            st_h2 = run([way_cmd[0], way_cmd[1], "ep_guard_hand.json"] + way_cmd[3:] + ["--edl", "edit/none.edl.json"], work)
            hand_block, hand_block2 = (x.stdout.split("\n" + s2["id"] + "  ")[-1].split("\n\n")[0] for x in (st_h, st_h2))
            seen = seen and f"{s1['id']}_plain - none of these; {s2['id']}_1001 - 145.lora_name=fusion_lite.safetensors" in mixed_note \
                and f"repeat the most recent one, {s2['id']}_1001" in mixed_note \
                and "the accepted takes were not all made one way" not in st_w.stdout \
                and "optional   no second pass: this clip has no take record" in hand_block and "--seed" not in hand_block \
                and "nothing on disk records it" not in hand_block \
                and f"next       put it into the edit:" in hand_block2 and f"--pick {s2['id']}=handmade/swap.mp4. No second pass first" in hand_block2
            if not seen:
                print("    overview, mixed ways / a clip without a record:", mixed_note[:400], "|", hand_block[-600:], "|", hand_block2[-600:])
            # a first frame made before the segment it follows was accepted with another ending than planned: said until it
            # is made again or confirmed
            import takes as _tk
            ff = json.loads((work / "ep_guard.json").read_text(encoding="utf-8"))
            ff["segments"][0]["status"] = "accepted_with_deviation"
            ff["segments"][0]["accepted_deviations"] = ["he stops short of the window"]
            ff["segments"][0].setdefault("observed_end_state", "Hero stands short of the window.")
            follower = ff["segments"][1]
            follower.update(status="planned", continuity="@observed", first_frame="bible/first_s03.png")
            follower.pop("accepted_take", None)
            with in_dir(work):
                os.utime("bible/first_s03.png", (1, 1))
                old_pic = _tk.stale_first_frames(ff, Path("ep_guard.json"), Path("no_record.json"))
                Path("fits.json").write_text(json.dumps({"fits": {"bible/first_s03.png": _tk.text_sha(ff["segments"][0]["observed_end_state"].strip())}}),
                                             encoding="utf-8")
                confirmed = _tk.stale_first_frames(ff, Path("ep_guard.json"), Path("fits.json"))
                os.utime("bible/first_s03.png", None)
                remade = _tk.stale_first_frames(ff, Path("ep_guard.json"), Path("no_record.json"))
            seen = seen and list(old_pic) == [follower["id"]] and "older than the accepted take" in old_pic[follower["id"]]["why"] \
                and "he stops short of the window" in old_pic[follower["id"]]["why"] and not confirmed and not remade
            # the accepted take's file is gone, or has other content than when it was accepted: the overview says so too. Gone
            # with nothing in its place is a take to put back or accept again; gone while the edit list holds that very take
            # (the same content under another name) leaves the film whole, and the segment asks for nothing
            st_g = run([sys.executable, str(HERE / "project_status.py"), "ep_guard_moved.json", "--prompts", "prompts/guard", "--takes", "takes/guard",
                        "--selects", "selects", "--edl", "edit/guard_b.edl.json"], work)
            st_g0 = run([sys.executable, str(HERE / "project_status.py"), "ep_guard_moved.json", "--prompts", "prompts/guard", "--takes", "takes/guard",
                         "--selects", "selects", "--edl", "edit/none.edl.json"], work)
            first_g, first_g0 = st_g.stdout.split("\ns02 ")[0], st_g0.stdout.split("\ns02 ")[0]
            seen = seen and "(the file is no longer on disk)" in first_g and "is that take - the same content" in first_g \
                and "NOT ON DISK" not in first_g and "\n     next " not in first_g \
                and "!! NOT ON DISK" in first_g0 and "put the file back, or accept the take that is there now" in first_g0 \
                and "THE FILE WAS REPLACED since" in st_g.stdout and "accept it again" in st_g.stdout
            # a reference path written as an absolute path of another root (the project was moved): found by its tail
            with in_dir(work):
                moved_ref = _tk.find_media("/a/root/that/is/gone/bible/first_s03.png")
                alone = _tk.find_media("/a/root/that/is/gone/first_s03.png")
            seen = seen and moved_ref.as_posix() == "bible/first_s03.png" and alone.is_absolute()
            # the first shot of the segment after a deviation is still the text written for the plan: said until it is edited
            ff["segments"][0]["handover_note"] = {"segment": follower["id"], "first_shot_sha": _tk.first_shot_sha(follower)}
            unread_then = _tk.unread_first_shots(ff)
            follower["shots"][0]["action"] = str(follower["shots"][0].get("action", "")) + " He stops one step short of the window."
            unread_now = _tk.unread_first_shots(ff)
            # the hand-kept project record, read as plain lines
            (work / "project.yaml").write_text("# notes\ncanvas: 1536x864   # true 16:9\ncommercial: true\nstyle: \"Live-action\"\n", encoding="utf-8")
            kept_record = _tk.project_record(work)
            seen = seen and list(unread_then) == [follower["id"]] and "still the text written for the planned ending" in unread_then[follower["id"]] \
                and not unread_now and kept_record.get("canvas") == "1536x864" and kept_record.get("commercial") == "true" \
                and kept_record.get("style") == "Live-action"
            (work / "project.yaml").unlink()
            # a job that was queued for a segment and never fetched: named, and fetching it is the next step
            lost = work / "takes/guard" / s2["id"] / f"{s2['id']}_3001"
            lost.mkdir(parents=True, exist_ok=True)
            (lost / "handle.json").write_text(json.dumps({"prompt_id": "p-9", "fingerprint": "f", "seed": 3001, "queued_at": 1.0}), encoding="utf-8")
            st_e = run([sys.executable, str(HERE / "project_status.py"), "ep_guard.json", "--prompts", "prompts/guard", "--takes", "takes/guard",
                        "--selects", "selects", "--edl", "edit/guard_b.edl.json"], work)
            shutil.rmtree(lost)
            seen = seen and "queued and never collected" in st_e.stdout and f"--collect {Path('takes/guard') / s2['id'] / (s2['id'] + '_3001')}" in st_e.stdout \
                and "never collected" not in st_a.stdout
            record("project_status.py (what is accepted, refined and in the edit; the next step for a new storyboard)", "PASS" if seen else "FAIL",
                   "" if seen else f"{(st_a.stderr.strip() or st_a.stdout.strip())[-260:]} | {(st_b.stderr.strip() or st_b.stdout.strip())[-200:]} | "
                                   f"{(st_c.stderr.strip() or st_c.stdout.strip())[-300:]} | voices {wanted}: {(st_d.stderr.strip() or st_d.stdout.strip())[:300]} | "
                                   f"drafts: {drafts_line[-300:] or st_f.stdout.strip()[-300:]} | first frame: {old_pic} {confirmed} {remade}")
        except Exception as e:  # noqa: BLE001
            record("takes are checked against what they were made from", "FAIL", f"{type(e).__name__}: {e}")

        # QC over a folder looks at each take once: superseded takes and trimmed copies are left out, a file named alone is not
        both, n_skipped = signals.live_takes([Path("t/s01_1/a.mp4"), Path("t/s01_1/a_trimmed.mp4"), Path("t/s01_1/_prev_ab/a.mp4")])
        alone, _n = signals.live_takes([Path("t/s01_1/a_trimmed.mp4")])
        once = [x.name for x in both] == ["a.mp4"] and n_skipped == 2 and [x.name for x in alone] == ["a_trimmed.mp4"]
        record("QC counts each take once (superseded takes and trimmed copies left out)", "PASS" if once else "FAIL",
               "" if once else f"{both}, {alone}")

        r = run([sys.executable, str(HERE / "qc_probe.py"), "selects/*.mp4", "--episode", "ep.json", "--freeze-tail", "1.0",
                 "--expect-size", "1344x768", "--out", "qc/probe"], work)
        try:
            rows = {Path(x["file"]).stem: x for x in json.loads((work / "qc/probe/probe_report.json").read_text(encoding="utf-8"))}
            cuts_ok = rows["s01"]["cuts"] == [] and len(rows["s02"]["cuts"]) == 1 and abs(rows["s02"]["cuts"][0] - 3.0) < 0.2 \
                and rows["s02"]["cut_check"]["ok"]
            record("qc_probe.py (cut found at 3.0 s, matches the storyboard)", "PASS" if cuts_ok else "FAIL",
                   f"cuts: s01 {rows['s01']['cuts']}, s02 {rows['s02']['cuts']}, s03 {rows['s03']['cuts']}")
        except Exception as e:  # noqa: BLE001
            record("qc_probe.py", "FAIL", f"{type(e).__name__}: {e}; {r.stderr.strip()[-200:]}")

        # Dark pictures. Every measurement here is a difference between pixel values, so the same cut, the same
        # movement and the same calm shot give smaller numbers in a dark picture; the thresholds have to follow
        # the picture's level, or a good night scene is reported as one shot short, frozen, or a slideshow.
        # The clips are lossless so that the numbers do not depend on the encoder.
        try:
            dark = work / "dark"
            dark.mkdir(exist_ok=True)

            def lossless(name: str, graph: str) -> bool:
                made_ = run(["ffmpeg", "-v", "error", "-y", "-filter_complex", graph, "-map", "[v]", "-r", "24", "-c:v", "libx264",
                             "-preset", "ultrafast", "-qp", "0", "-pix_fmt", "yuv420p", str(dark / name)], work)
                return made_.returncode == 0

            # the same place seen a little closer: a mild cut, like two shots of one room
            punch_in = ("smptehdbars=s=640x360:r=24:d=6,split[a][b];[a]trim=0:3,setpts=PTS-STARTPTS[a1];"
                        "[b]trim=3:6,setpts=PTS-STARTPTS,crop=560:316:40:22,scale=640:360,setsar=1[b1];[a1][b1]concat=n=2:v=1")
            # a bar creeping over a plain ground: a calm shot, not a still one (the hold is the same shot, stopped)
            creep = ("color=c=0x121212:s=640x360:r=24:d={d}[bg];color=c=0x474747:s=16x115:r=24:d={d}[bar];"
                     "[bg][bar]overlay=x='10+floor(t*6.6)':y=100")
            built = (lossless("cut_bright.mp4", punch_in + "[v]")
                     # two controls of ordinary brightness, where nothing may change: a reframing too slight to be a cut,
                     # and a pale picture that moves too little
                     and lossless("slight_bright.mp4", punch_in.replace("crop=560:316:40:22", "crop=620:349:10:5") + "[v]")
                     and lossless("pale_bright.mp4", "testsrc2=s=640x360:r=24:d=4,lutrgb=r=val*0.25+96:g=val*0.25+96:b=val*0.25+96[v]")
                     and lossless("cut_dark.mp4", punch_in + ",lutrgb=r=val*0.3:g=val*0.3:b=val*0.3[v]")
                     and lossless("moving_dark.mp4", "testsrc2=s=640x360:r=24:d=4,lutrgb=r=val*0.25:g=val*0.25:b=val*0.25[v]")
                     and lossless("near_black.mp4", "color=c=0x010101:s=640x360:r=24:d=6[bg];color=c=0xd0d0d0:s=4x200:r=24:d=6[ln];"
                                                    "color=c=0xcccccc:s=64x36:r=24:d=6[box];[bg][ln]overlay=x='100+t*30':y=80[m];"
                                                    "[m][box]overlay=x=400:y=200:enable='gte(t,3)'[v]")
                     and lossless("calm_dark.mp4", creep.format(d=5) + "[v]")
                     # two frames of the next shot left on the end of a clip: the flash at a join
                     and lossless("stray_dark.mp4", "smptehdbars=s=640x360:r=24:d=4,split[a][b];[a]trim=0:3,setpts=PTS-STARTPTS[a1];"
                                                    "[b]trim=3:3.08,setpts=PTS-STARTPTS,crop=560:316:40:22,scale=640:360,setsar=1[b1];"
                                                    "[a1][b1]concat=n=2:v=1,lutrgb=r=val*0.3:g=val*0.3:b=val*0.3[v]")
                     and lossless("held_dark.mp4", creep.format(d=3) + ",tpad=stop_mode=clone:stop_duration=1.5[v]"))
            run([sys.executable, str(HERE / "qc_probe.py"), "dark/*.mp4", "--shots", "0,3", "--no-text", "--out", "qc/dark"], work)
            rows = {Path(x["file"]).stem: x for x in json.loads((work / "qc/dark/probe_report.json").read_text(encoding="utf-8"))} if built else {}
            said = {k: " | ".join(v["problems"] + v["warnings"]) for k, v in rows.items()}
            one_cut = all(len(rows[k]["cuts"]) == 1 and abs(rows[k]["cuts"][0] - 3.0) < 0.1 and rows[k]["cut_check"]["ok"]
                          for k in ("cut_bright", "cut_dark")) if rows else False
            moving = bool(rows) and rows["moving_dark"]["cuts"] == [] and rows["moving_dark"]["edge_jumps"] == [] \
                and "close to a still" not in said["moving_dark"] and "very dark" not in said["moving_dark"]
            # something that appears in a nearly black picture is not a cut, and the missing cut is reported with the caveat
            murky = bool(rows) and rows["near_black"]["cuts"] == [] and "very dark around 3s" in said["near_black"]
            calm = bool(rows) and rows["calm_dark"]["freeze"] == [] and "frozen" not in said["calm_dark"] \
                and "close to a still" in said["calm_dark"] and rows["calm_dark"]["level"] < 0.09
            held = bool(rows) and len(rows["held_dark"]["freeze"]) == 1 and 2.0 < rows["held_dark"]["freeze"][0][0] < 3.0 \
                and rows["held_dark"]["freeze"][0][1] > 4.2
            stray = bool(rows) and rows["stray_dark"]["cuts"] == [] and len(rows["stray_dark"]["edge_jumps"]) == 1 \
                and abs(rows["stray_dark"]["edge_jumps"][0] - 3.0) < 0.1 and "will flash at the join" in said["stray_dark"]
            bright = bool(rows) and rows["slight_bright"]["cuts"] == [] and rows["pale_bright"]["level"] >= 0.3 \
                and "close to a still" in said["pale_bright"] and "lowered for a dark picture" not in said["pale_bright"]
            fine = built and one_cut and moving and murky and calm and held and stray and bright
            record("dark pictures (a mild cut and stray end frames are found, a calm shot is not called frozen or a slideshow, "
                   "a real hold still is; a bright picture is judged as before)",
                   "PASS" if fine else "FAIL",
                   "" if fine else f"built {built}; cut {one_cut}: {[rows[k]['cuts'] for k in ('cut_bright', 'cut_dark')] if rows else '-'}; "
                                   f"moving {moving}: {said.get('moving_dark', '-')[:160]}; near black {murky}: {said.get('near_black', '-')[:200]}; "
                                   f"calm {calm}: {said.get('calm_dark', '-')[:200]}; held {held}: {rows['held_dark']['freeze'] if rows else '-'}; "
                                   f"stray frames {stray}: {rows['stray_dark']['edge_jumps'] if rows else '-'}; "
                                   f"bright controls {bright}: {rows['slight_bright']['cuts'] if rows else '-'}, {said.get('pale_bright', '-')[:160]}")
        except Exception as e:  # noqa: BLE001
            record("dark pictures", "FAIL", f"{type(e).__name__}: {e}")

        ok, note = script("contact_sheet.py", ["selects/s02.mp4", "--out-dir", "qc/sheets"], work)
        record("contact_sheet.py", "PASS" if ok and (work / "qc/sheets/s02_sheet.png").exists() else "FAIL", note)
        ok, note = script("extract_tail_frame.py", ["selects/s02.mp4", "--out", "qc/after_cut.png", "--after-cut", "1"], work)
        record("extract_tail_frame.py --after-cut", "PASS" if ok and "after cut 1" in note else "FAIL", note)

        ok, note = script("make_edl.py", ["ep.json", "--selects", "selects", "--out", "edit/ep.edl.json"], work)
        record("make_edl.py", "PASS" if ok else "FAIL", note)
        if ok:
            edl = json.loads((work / "edit/ep.edl.json").read_text(encoding="utf-8"))
            tail_cut = edl["segments"][2]["out_frame"] == edl["segments"][2]["frames_total"] - 24
            record("make_edl.py cut the declared 1 s freeze tail", "PASS" if tail_cut else "FAIL",
                   f"s03 uses frames [{edl['segments'][2]['in_frame']}, {edl['segments'][2]['out_frame']}) of {edl['segments'][2]['frames_total']}")
            edl["music"] = {"file": "music.wav", "gain_db": -10, "loop": True}
            (work / "edit/ep.edl.json").write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
            # word timings a recogniser would give for the one line, so the subtitle / dialogue-QC plumbing runs without a model
            (work / "units").mkdir(exist_ok=True)
            units = [{"text": "开", "start": 3.5, "end": 3.8}, {"text": "始", "start": 3.8, "end": 4.1}, {"text": "吧", "start": 4.1, "end": 4.5}]
            (work / "units/s02.units.json").write_text(json.dumps(units, ensure_ascii=False), encoding="utf-8")
            ok, note = script("retime_subtitles.py", ["edit/ep.edl.json", "--out", "subs/ep", "--aligner", "units", "--units-dir", "units"], work)
            edl = json.loads((work / "edit/ep.edl.json").read_text(encoding="utf-8"))
            ln = edl["segments"][1]["lines"][0]
            timed = ok and ln.get("start") is not None and abs(ln["start"] - 3.42) < 0.1 and (work / "subs/ep.ass").exists()
            record("retime_subtitles.py (text from the script, times from word timings, written back)", "PASS" if timed else "FAIL",
                   f"line at {ln.get('start')}-{ln.get('end')} s of its segment" if ok else note)
            ok, note = script("qc_dialogue.py", ["--episode", "ep.json", "--targets", "selects/s02.mp4", "--out", "qc/dialogue",
                                                 "--aligner", "units", "--units-dir", "units"], work)
            record("qc_dialogue.py (plumbing only - recognition itself is not tested here)", "PASS" if ok and "pass" in note or "warn" in note else "FAIL", note)
            if importlib.util.find_spec("faster_whisper"):
                try:
                    import faster_whisper  # noqa: F401
                    record("faster-whisper imports", "PASS", "the first real run downloads the model (small: about 500 MB)")
                except Exception as e:  # noqa: BLE001
                    record("faster-whisper imports", "FAIL", f"{type(e).__name__}: {e}")
            if importlib.util.find_spec("numpy"):
                r = run([sys.executable, str(HERE / "voice_check.py"), "edit/ep.edl.json", "--out", "qc/voice"], work)
                try:
                    f0 = json.loads((work / "qc/voice/voice_report.json").read_text(encoding="utf-8"))["lines"][0]["f0_hz"]
                    record("voice_check.py (reads the 150 Hz test voice)", "PASS" if f0 and abs(f0 - 150) < 8 else "FAIL", f"measured {f0} Hz")
                except Exception as e:  # noqa: BLE001
                    record("voice_check.py", "FAIL", f"{type(e).__name__}: {e}; {r.stderr.strip()[-200:]}")
            else:
                record("voice_check.py", "SKIP", "numpy not installed")
            r = run([sys.executable, str(HERE / "mix_episode.py"), "edit/ep.edl.json", "--out", "final/ep.mp4", "--ass", "subs/ep.ass",
                     "--preset", "ultrafast"], work)
            last = (r.stdout.strip().splitlines() or [""])[-1]
            record("mix_episode.py (cut, mix, duck, master, burn, verify)", "PASS" if r.returncode == 0 else "FAIL",
                   last[:260] if r.returncode == 0 else (r.stderr.strip() or r.stdout.strip())[-300:])
            if r.returncode == 0:
                rep = json.loads((work / "final/ep.mix.report.json").read_text(encoding="utf-8"))
                record("mixed programme: frames, length, loudness", "PASS" if all(rep["checks"].values()) else "FAIL",
                       f"{rep['total_frames']} frames, {rep['loudness']['measured_lufs']} LUFS, music ducked {rep['music_duck_db']} dB")
            # what a mix is made from besides the cut: the music bed (settings and the file itself), the time of a line, the
            # subtitle file that was burned in - each changed after the mix, each has to be noticed
            if r.returncode == 0:
                import edl as _edl_s
                with in_dir(work):
                    edl_file, rep_file = Path("edit/ep.edl.json"), Path("final/ep.mix.report.json")
                    base = json.loads(edl_file.read_text(encoding="utf-8"))
                    clean = _edl_s.mix_is_stale(base, report_path=rep_file, edl_path=edl_file)
                    quieter, moved = json.loads(json.dumps(base)), json.loads(json.dumps(base))
                    quieter["music"]["gain_db"] = -13
                    moved["segments"][1]["lines"][0]["start"] += 0.3
                    said = [_edl_s.mix_is_stale(x, report_path=rep_file, edl_path=edl_file) for x in (quieter, moved)]
                    music_file = _edl_s.resolve(edl_file, base["music"]["file"])
                    was = music_file.read_bytes()
                    music_file.write_bytes(was + bytes(64))                  # another piece of music under the same name
                    said.append(_edl_s.mix_is_stale(base, report_path=rep_file, edl_path=edl_file))
                    music_file.write_bytes(was)
                    ass_text = Path("subs/ep.ass").read_text(encoding="utf-8")
                    Path("subs/ep.ass").write_text(ass_text + "\n; timed again\n", encoding="utf-8")
                    burned = _edl_s.mix_is_stale(base, report_path=rep_file, edl_path=edl_file)
                    Path("subs/ep.ass").write_text(ass_text, encoding="utf-8")
                    back = _edl_s.mix_is_stale(base, report_path=rep_file, edl_path=edl_file)
                    film = Path("final/ep.mp4")
                    film_was = film.read_bytes()
                    film.write_bytes(film_was + bytes(32))                   # another file under the film's name
                    swapped = _edl_s.mix_is_stale(base, report_path=rep_file, edl_path=edl_file)
                    film.write_bytes(film_was)
                good = clean is None and back is None and all(x and "sound in the edit list changed" in x for x in said) \
                    and bool(burned) and "burned into the picture" in burned and bool(swapped) and "is not the file this mix made" in swapped
                # a score that ends before the film: said before anything is rendered; a bed that loops is not complained about
                run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", "sine=frequency=330:duration=1", "short_music.wav"], work)
                brief = json.loads(json.dumps(base))
                brief["music"] = {"file": "short_music.wav", "gain_db": -10, "loop": False}
                (work / "edit/ep_short_music.edl.json").write_text(json.dumps(brief, ensure_ascii=False), encoding="utf-8")
                short = run([sys.executable, str(HERE / "mix_episode.py"), "edit/ep_short_music.edl.json", "--out", "final/x.mp4", "--dry-run"], work)
                looped = run([sys.executable, str(HERE / "mix_episode.py"), "edit/ep.edl.json", "--out", "final/x.mp4", "--dry-run"], work)
                good = good and "before the film ends" in short.stdout and "120.value=" in short.stdout and "before the film ends" not in looped.stdout
                record("a mix is checked against its music, levels, line times and burned subtitles, not only against the cut",
                       "PASS" if good else "FAIL", "" if good else f"clean {clean} | {said} | {burned} | back {back} | {short.stdout.strip()[-200:]}")
            if importlib.util.find_spec("opentimelineio"):
                ok, note = script("export_otio.py", ["edit/ep.edl.json", "--out", "edit/ep", "--mix", "final/ep.mix.wav"], work)
                record("export_otio.py", "PASS" if ok else "FAIL", note)
            else:
                record("export_otio.py", "SKIP", "opentimelineio not installed")
            if importlib.util.find_spec("pyJianYingDraft"):
                (work / "drafts").mkdir(exist_ok=True)
                ok, note = script("export_capcut_draft.py", ["edit/ep.edl.json", "--drafts", "drafts", "--overwrite",
                                                             "--report", "final/ep.mix.report.json", "--mix", "final/ep.mix.wav"], work)
                record("export_capcut_draft.py (with the mix report and the master mix track)",
                       "PASS" if ok and (work / "drafts/ep/draft_content.json").exists() else "FAIL", note)
            else:
                record("export_capcut_draft.py", "SKIP", "pyJianYingDraft not installed")
            # a new take copied over a selected clip under the same name: names and frame numbers stay, the content does not -
            # the line times, the mix and the edit-list entry all belong to the old clip and each tool has to say so
            if r.returncode == 0:
                fresh = run([sys.executable, str(HERE / "mix_episode.py"), "edit/ep.edl.json", "--out", "final/ep_b.mp4", "--dry-run"], work)
                shutil.copyfile(work / "selects/s02.mp4", work / "selects/s02_first_version.mp4")
                run(["ffmpeg", "-v", "error", "-y", "-i", "selects/s02_first_version.mp4", "-c", "copy", "-metadata", "comment=another take",
                     "-f", "mp4", "selects/s02_new.tmp"], work)
                shutil.move(str(work / "selects/s02_new.tmp"), str(work / "selects/s02.mp4"))
                after = run([sys.executable, str(HERE / "mix_episode.py"), "edit/ep.edl.json", "--out", "final/ep_b.mp4", "--dry-run"], work)
                again = run([sys.executable, str(HERE / "make_edl.py"), "ep.json", "--selects", "selects", "--out", "edit/ep.edl.json"], work)
                import edl as _edl
                edl_now = json.loads((work / "edit/ep.edl.json").read_text(encoding="utf-8"))
                with in_dir(work):
                    old_mix = _edl.mix_is_stale(edl_now, report_path=Path("final/ep.mix.report.json"), edl_path=Path("edit/ep.edl.json"))
                (work / "selects/s02_first_version.mp4").unlink()
                seen = "clips changed" not in fresh.stdout and "clips changed after the subtitles were timed" in after.stdout \
                    and "has other content than when this entry was made" in again.stdout and bool(old_mix) and "other clips" in old_mix
                record("a clip replaced under the same name is noticed (line times, mix report, edit-list entry)", "PASS" if seen else "FAIL",
                       "" if seen else f"{after.stdout.strip()[-200:]} | {again.stdout.strip()[-200:]} | {old_mix}")
                # a second clip for one segment in the selects folder: said on a plain re-run, refused (not guessed at) on --overwrite,
                # and --overwrite keeps the edit list's own settings (the music set above)
                shutil.copyfile(work / "selects/s03.mp4", work / "selects/s03_refine.mp4")
                edl_cmd = [sys.executable, str(HERE / "make_edl.py"), "ep.json", "--selects", "selects", "--out", "edit/ep.edl.json"]
                plain, forced = run(edl_cmd, work), run(edl_cmd + ["--overwrite"], work)
                kept_edl = json.loads((work / "edit/ep.edl.json").read_text(encoding="utf-8"))
                picked = run(edl_cmd + ["--pick", "s03=selects/s03_refine.mp4"], work)
                (work / "selects/s03_refine.mp4").unlink()
                decided = "also holds s03_refine.mp4" in plain.stdout and plain.returncode == 0 \
                    and "AMBIGUOUS s03" in forced.stdout and forced.returncode == 2 \
                    and len(kept_edl["segments"]) == 3 and (kept_edl.get("music") or {}).get("file") == "music.wav" \
                    and picked.returncode == 0 and "s03_refine.mp4" in picked.stdout
                record("make_edl.py does not guess between two clips of one segment (and --overwrite keeps the edit list's settings)",
                       "PASS" if decided else "FAIL",
                       "" if decided else f"{plain.stdout.strip()[-160:]} | {forced.stdout.strip()[-200:]} | {picked.stdout.strip()[-120:]}")
                # an entry rebuilt with --pick or --overwrite: a sound file set by hand must not turn back into the clip's own
                # sound in silence (the original music of a dance, a re-recorded line), and a cut nudged by hand survives a clip
                # replaced by one of the same length (--pick); --overwrite applies the rule again and says what it replaced
                hand_cmd = [sys.executable, str(HERE / "make_edl.py"), "ep.json", "--selects", "selects", "--out", "edit/ep_hand.edl.json"]
                shutil.copyfile(work / "edit/ep.edl.json", work / "edit/ep_hand.edl.json")
                run(hand_cmd + ["--pick", "s03=selects/s03.mp4"], work)
                hand = json.loads((work / "edit/ep_hand.edl.json").read_text(encoding="utf-8"))
                h3 = next(x for x in hand["segments"] if x["id"] == "s03")
                rule_cut = (h3["in_frame"], h3["out_frame"])
                h3.update({"audio": "music.wav", "in_frame": rule_cut[0] + 3, "out_frame": rule_cut[1] - 4, "j_cut": 0.2})
                (work / "edit/ep_hand.edl.json").write_text(json.dumps(hand, ensure_ascii=False, indent=1), encoding="utf-8")
                repick = run(hand_cmd + ["--pick", "s03=selects/s03.mp4"], work)
                e_pick = next(x for x in json.loads((work / "edit/ep_hand.edl.json").read_text(encoding="utf-8"))["segments"] if x["id"] == "s03")
                redo = run(hand_cmd + ["--overwrite"], work)
                e_over = next(x for x in json.loads((work / "edit/ep_hand.edl.json").read_text(encoding="utf-8"))["segments"] if x["id"] == "s03")
                stays = "the sound of this segment stays music.wav" in repick.stdout and "the J-cut of the earlier entry stays" in repick.stdout \
                    and "the cut of the earlier entry stays" in repick.stdout and e_pick["audio"] == "music.wav" and e_pick["j_cut"] == 0.2 \
                    and (e_pick["in_frame"], e_pick["out_frame"]) == (rule_cut[0] + 3, rule_cut[1] - 4) \
                    and e_over["audio"] == "music.wav" and (e_over["in_frame"], e_over["out_frame"]) == rule_cut \
                    and "which is not what the rule gives" in redo.stdout and "the sound of this segment stays music.wav" in redo.stdout
                record("make_edl.py keeps what was set by hand when an entry is rebuilt (sound file, J-cut; the cut with --pick on a clip "
                       "of the same length)", "PASS" if stays else "FAIL",
                       "" if stays else f"{repick.stdout.strip()[-400:]} | {redo.stdout.strip()[-300:]} | {e_pick} | {e_over}")
        # ---- neighbouring segments of one scene: measured, shown side by side, evened out on request -----------------
        try:
            sys.path.insert(0, str(HERE / "h3lib"))
            import look
            lk = work / "look"
            lk.mkdir(exist_ok=True)
            base = ["ffmpeg", "-v", "error", "-y"]
            enc = ["-c:v", "libx264", "-preset", "ultrafast", "-crf", "14", "-pix_fmt", "yuv420p"]
            made = run(base + ["-f", "lavfi", "-i", "testsrc2=s=1344x768:r=24:d=3", "-f", "lavfi", "-i", "sine=frequency=330:sample_rate=48000:duration=3",
                               "-vf", "eq=saturation=0.35:contrast=0.6,format=yuv420p", *enc, "-c:a", "aac", "-shortest", "look/k1.mp4"], work).returncode == 0
            # k2: the same picture a little darker and cooler (a drift between two takes); k3: far darker (another light)
            for name, lut in (("k2", "y='clip(round((val-16)*0.93+16-8),0,255)':u='clip(val+3,0,255)':v='clip(val-4,0,255)'"),
                              ("k3", "y='clip(round((val-16)*0.55+16-20),0,255)'")):
                made = made and run(base + ["-i", "look/k1.mp4", "-vf", f"format=yuv420p,lutyuv={lut}", *enc, "-c:a", "copy",
                                            f"look/{name}.mp4"], work).returncode == 0
            (work / "look_ep.json").write_text(json.dumps({"title": "look", "characters": [], "segments": [
                {"id": k, "scene_id": "room", "shots": [{"index": 1, "dialogue": []}]} for k in ("k1", "k2", "k3")]}), encoding="utf-8")
            edl_cmd = [sys.executable, str(HERE / "make_edl.py"), "look_ep.json", "--selects", "look", "--out", "edit/look.edl.json"]
            built = run(edl_cmd, work)
            told = ("look: neighbouring segments of one scene that differ" in built.stdout and "k1 -> k2 (scene room): k2 is darker by" in built.stdout
                    and "cooler" in built.stdout and "k3: evening it out would take brightness" in built.stdout
                    and "contact_sheet.py --edl" in built.stdout)
            sheet = run([sys.executable, str(HERE / "contact_sheet.py"), "--edl", "edit/look.edl.json"], work)
            shown = (work / "edit/look_cuts.png").is_file() and "row 1: k1 -> k2  same scene (room): k2 is darker by" in sheet.stdout \
                and "2 cut(s), one row each" in sheet.stdout
            mix_cmd = [sys.executable, str(HERE / "mix_episode.py"), "edit/look.edl.json", "--rough-cut", "--preset", "ultrafast"]
            plain = run(mix_cmd + ["--out", "final/look_plain.mp4"], work)
            even = run(mix_cmd + ["--out", "final/look_even.mp4", "--match-scenes"], work)
            rep = json.loads((work / "final/look_even.mix.report.json").read_text(encoding="utf-8")) if even.returncode == 0 else {}
            edl_now = json.loads((work / "edit/look.edl.json").read_text(encoding="utf-8"))
            spans, at = {}, 0.0
            for e in edl_now["segments"]:
                n = (e["out_frame"] - e["in_frame"]) / 24
                spans[e["id"]] = (at + 0.1, n - 0.2)
                at += n
            was = {k: look.measure(work / "final/look_plain.mp4", *spans[k]) for k in spans} if plain.returncode == 0 else {}
            now = {k: look.measure(work / "final/look_even.mp4", *spans[k]) for k in spans} if even.returncode == 0 else {}
            gap_was = abs(was["k1"]["y"] - was["k2"]["y"]) if was else 0
            gap_now = abs(now["k1"]["y"] - now["k2"]["y"]) if now else 1
            evened = (made and gap_was > 0.05 and 0.15 * gap_was < gap_now < 0.45 * gap_was           # 0.7 of the way: 30 % left
                      and abs(now["k3"]["y"] - was["k3"]["y"]) < 0.004 and abs(now["k3"]["v"] - was["k3"]["v"]) < 0.004
                      and set((rep.get("match_scenes") or {}).get("fixes") or {}) == {"k1", "k2"}
                      and "k3" in ((rep.get("match_scenes") or {}).get("left_alone") or {})
                      and "2 clip(s) moved towards the middle of their scene group" in even.stdout and "k3" in even.stdout
                      and "left as it is" in even.stdout and "--match-scenes" not in plain.stdout
                      # an exported timeline plays the clips themselves: the exporters say what is not in it
                      and "k1 darker by" in look.not_in_export(rep, "the draft") and "The draft plays the clips themselves" in look.not_in_export(rep, "the draft")
                      and look.not_in_export(json.loads((work / "final/look_plain.mix.report.json").read_text(encoding="utf-8")), "the draft") == "")
            # the next mix of that film without the option would put the clips back as they were: said, with what to add; and
            # two clips too far apart for the option are not reported as "nothing to even out"
            dropped = run(mix_cmd + ["--out", "final/look_even.mp4", "--dry-run"], work)
            carried = run(mix_cmd + ["--out", "final/look_even.mp4", "--match-scenes", "--dry-run"], work)
            far = dict(edl_now, segments=[e for e in edl_now["segments"] if e["id"] in ("k1", "k3")])
            (work / "edit/look_far.edl.json").write_text(json.dumps(far, ensure_ascii=False, indent=1), encoding="utf-8")
            too_far = run([sys.executable, str(HERE / "mix_episode.py"), "edit/look_far.edl.json", "--rough-cut", "--preset", "ultrafast",
                           "--out", "final/look_far.mp4", "--match-scenes", "--dry-run"], work)
            evened = evened and "was evened out with --match-scenes (strength 0.7: k1, k2)" in dropped.stdout \
                and "add: --match-scenes --match-strength 0.7" in dropped.stdout and "was evened out with" not in carried.stdout \
                and "nothing changed - 2 clip(s) differ from their scene by more than this option corrects" in too_far.stdout \
                and "nothing to even out" not in too_far.stdout
            # "match": false set by hand: the segment is left out, the mark survives a rebuilt entry
            next(e for e in edl_now["segments"] if e["id"] == "k2")["match"] = False
            (work / "edit/look.edl.json").write_text(json.dumps(edl_now, ensure_ascii=False, indent=1), encoding="utf-8")
            off = run(mix_cmd + ["--out", "final/look_off.mp4", "--match-scenes", "--dry-run"], work)
            again = run(edl_cmd + ["--pick", "k2=look/k2.mp4"], work)
            kept_mark = next(e for e in json.loads((work / "edit/look.edl.json").read_text(encoding="utf-8"))["segments"] if e["id"] == "k2").get("match") is False
            by_hand = "nothing to even out" in off.stdout and 'kept apart by "match": false on k2' in off.stdout \
                and '"match": false of the earlier entry stays' in again.stdout and kept_mark and "k1 -> k2" not in again.stdout
            # a rough cut from the accepted takes themselves, before any second pass - and never over an edit that holds other clips
            acc = json.loads((work / "look_ep.json").read_text(encoding="utf-8"))
            for seg in acc["segments"]:
                seg["accepted_take"] = {"path": f"look/{seg['id']}.mp4"}
            (work / "look_acc.json").write_text(json.dumps(acc), encoding="utf-8")
            (work / "look2").mkdir(exist_ok=True)
            for k in ("k1", "k2", "k3"):
                shutil.copyfile(work / "look/k1.mp4", work / "look2" / f"{k}.mp4")
            rough_cmd = [sys.executable, str(HERE / "make_edl.py"), "look_acc.json", "--accepted", "--out"]
            rough = run(rough_cmd + ["edit/look_rough.edl.json"], work)
            run([sys.executable, str(HERE / "make_edl.py"), "look_acc.json", "--selects", "look2", "--out", "edit/look2.edl.json"], work)
            refused = run(rough_cmd + ["edit/look2.edl.json"], work)
            neither = run([sys.executable, str(HERE / "make_edl.py"), "look_acc.json", "--out", "edit/look3.edl.json"], work)
            rough_clips = [e["video"] for e in json.loads((work / "edit/look_rough.edl.json").read_text(encoding="utf-8"))["segments"]] \
                if (work / "edit/look_rough.edl.json").is_file() else []
            kept2 = [e["video"] for e in json.loads((work / "edit/look2.edl.json").read_text(encoding="utf-8"))["segments"]]
            from_accepted = rough.returncode == 0 and [Path(c).as_posix() for c in rough_clips] == ["look/k1.mp4", "look/k2.mp4", "look/k3.mp4"] \
                and refused.returncode != 0 and "already holds other clips than the accepted takes" in (refused.stderr + refused.stdout) \
                and all("look2" in c for c in kept2) and neither.returncode != 0 and "--accepted" in (neither.stderr + neither.stdout)
            good = told and shown and evened and by_hand and from_accepted
            record("neighbouring segments of one scene (difference told by make_edl.py, both sides of each cut on one sheet, "
                   "evened out by mix_episode.py --match-scenes, left alone when too far apart or marked by hand; "
                   "a rough cut from the accepted takes with --accepted)", "PASS" if good else "FAIL",
                   "" if good else f"told={told} shown={shown} evened={evened} by_hand={by_hand} from_accepted={from_accepted} gaps={gap_was:.4f}->{gap_now:.4f} | "
                                   f"{rough.stdout.strip()[-200:]} {rough.stderr.strip()[-200:]} | {refused.stderr.strip()[-200:]} | "
                                   f"{built.stdout.strip()[-300:]} | {sheet.stdout.strip()[-200:]} {sheet.stderr.strip()[-200:]} | "
                                   f"{even.stdout.strip()[-300:]} {even.stderr.strip()[-200:]} | {off.stdout.strip()[-160:]} | {again.stdout.strip()[-200:]} | "
                                   f"without the option next time: {dropped.stdout.strip()[-200:]} | too far apart: {too_far.stdout.strip()[:200]}")
        except Exception as e:  # noqa: BLE001
            record("neighbouring segments of one scene", "FAIL", f"{type(e).__name__}: {e}")
        # a night of drafts: the waiting takes of an episode, queued one after another with nobody watching. Against the
        # stand-in server: the preview and its saved plan, two failures in a row end the run, the same command goes on,
        # a folder that holds another run is not pushed aside, a changed storyboard or other options need a new preview,
        # the stop time, and a ComfyUI that is closed in the middle of a take
        server = None
        try:
            import contextlib
            import io
            import time
            shutil.copyfile(work / "ep.json", work / "ep_q.json")
            run([sys.executable, str(HERE / "build_prompts.py"), "ep_q.json", "--out", "prompts_q", "--allow-planned"], work)
            server, state = stand_in_comfyui((work / "selects" / "s01.mp4").read_bytes())
            url = f"http://127.0.0.1:{server.server_address[1]}"
            base = [sys.executable, str(HERE / "queue_episode.py"), "ep_q.json", "--prompts", "prompts_q", "--takes", "takes/q", "--drafts", "2",
                    "--server", url, "--retry-wait", "0.2"]
            tail = ["--", "--poll", "0.2", "--no-preflight"]
            notes = []

            def queue_id(r) -> str:
                return next((ln.split()[1] for ln in r.stdout.splitlines() if ln.startswith("queue ")), "")
            # segments that open from the ending of the one before, with their prompts not built yet: the preview queues what it
            # can, says how many it left out and why, and gives the one command that gets them in
            chained = json.loads((work / "ep.json").read_text(encoding="utf-8"))
            for later in chained["segments"][1:]:
                later["continuity"] = "@observed"
            (work / "ep_q3.json").write_text(json.dumps(chained, ensure_ascii=False, indent=1), encoding="utf-8")
            run([sys.executable, str(HERE / "build_prompts.py"), "ep_q3.json", "--out", "prompts_q3"], work)
            part = run([sys.executable, str(HERE / "queue_episode.py"), "ep_q3.json", "--prompts", "prompts_q3", "--takes", "takes/q3", "--drafts", "2",
                        "--server", url, "--dry-run"] + tail, work)
            if part.returncode != 0 or "1 segment(s), 2 take(s)" not in part.stdout \
                    or "not queued (2 of the 3 segment(s) looked at - the headline above counts only what is queued):" not in part.stdout \
                    or part.stdout.count("first: build the prompts with --allow-planned") != 2 \
                    or part.stdout.count("the command for that:") != 1 or "ep_q3.json --out prompts_q3 --allow-planned" not in part.stdout:
                notes.append(f"a preview with segments it cannot queue yet: exit {part.returncode}: {(part.stderr.strip() or part.stdout.strip())[:600]}")
            # another run already sits where the first seed of s01 would go: that take is named and left out
            other = work / "takes/q/s01/s01_1001"
            other.mkdir(parents=True)
            (other / "clip.mp4").write_bytes(b"another run")
            (other / "run.json").write_text(json.dumps({"status": "success", "fingerprint": "of another job", "files": [str(other / "clip.mp4")]}),
                                            encoding="utf-8")

            def untouched() -> bool:                 # the other run's file is where it was, with what it held
                return (other / "clip.mp4").is_file() and (other / "clip.mp4").read_bytes() == b"another run"
            pre = run(base + ["--dry-run"] + tail, work)
            qid = queue_id(pre)
            plan_file = work / f"logs/queue/ep_q_{qid}.json"
            plan = json.loads(plan_file.read_text(encoding="utf-8")) if qid and plan_file.is_file() else {}
            segs = [j["segment"] for j in plan.get("jobs", [])]
            if pre.returncode != 0 or segs != ["s01", "s02", "s03"] or "6 take(s) -> 5 to run" not in pre.stdout \
                    or "seed 1001 is NOT queued" not in pre.stdout or "holds another run" not in pre.stdout \
                    or f"--confirm {qid}" not in pre.stdout or state["jobs"]:
                notes.append(f"preview: exit {pre.returncode}, segments {segs}: {(pre.stderr.strip() or pre.stdout.strip())[-300:]}")
            # the takes go where the overview was told to look (--takes), not beside it
            if any(not t["folder"].startswith("takes/q/") for j in plan.get("jobs", []) for t in j["takes"]):
                notes.append("takes planned outside the --takes folder")
            state["fail"] = {2, 3}
            night = run(base + ["--confirm", qid] + tail, work)
            if night.returncode != 1 or "2 take(s) in a row failed" not in night.stdout or len(state["jobs"]) != 3 \
                    or "1 made, 2 failed" not in night.stdout or not untouched():
                notes.append(f"two failures in a row: exit {night.returncode}, {len(state['jobs'])} job(s): {night.stdout.strip()[-300:]}")
            state["fail"] = set()
            rest = run(base + ["--confirm", qid] + tail, work)
            made = sorted(str(p.relative_to(work / "takes/q")) for p in (work / "takes/q").glob("*/*/run.json")
                          if json.loads(p.read_text(encoding="utf-8")).get("status") == "success" and p.parent != other)
            if rest.returncode != 0 or len(state["jobs"]) != 7 or len(made) != 5 or "4 made, 0 failed" not in rest.stdout \
                    or not untouched() or any(p.name.startswith("_prev_") for p in other.iterdir()):
                notes.append(f"the same command again: exit {rest.returncode}, {len(state['jobs'])} job(s), made {made}: {rest.stdout.strip()[-300:]}")
            again = run(base + ["--confirm", qid] + tail, work)
            told = run([sys.executable, str(HERE / "queue_episode.py"), "--report", str(plan_file)], work)
            if again.returncode != 0 or "nothing to run" not in again.stdout or len(state["jobs"]) != 7 \
                    or told.returncode != 0 or "s02   draft       2 there" not in told.stdout:
                notes.append(f"a finished queue: exit {again.returncode} / {told.returncode}: {again.stdout.strip()[-160:]} | {told.stdout.strip()[-200:]}")
            # the records are the ones a take made by hand has: comfy_submit.py's own preview finds them finished
            plan = json.loads(plan_file.read_text(encoding="utf-8")) if plan_file.is_file() else {}
            job2 = next((j for j in plan.get("jobs", []) if j["segment"] == "s02"), None)
            if job2:
                by_hand = run([sys.executable, str(HERE / "comfy_submit.py")] + job2["args"] + ["--batch", "2", "--dry-run", "--server", url,
                                                                                               "--no-preflight"], work)
                if by_hand.stdout.count("already finished with identical inputs") != 2:
                    notes.append(f"comfy_submit.py does not find the queue's takes finished: {by_hand.stdout.strip()[-200:]}")
            # another selection, or a storyboard that changed after the preview, is not what was approved
            wider = run(base[:8] + ["3"] + base[9:] + ["--confirm", qid] + tail, work)
            fresh = run(base + ["--seed", "3001", "--dry-run"] + tail, work)
            qid2 = queue_id(fresh)
            board = work / "ep_q.json"
            kept = board.read_text(encoding="utf-8")
            board.write_text(kept + "\n", encoding="utf-8")
            moved = run(base + ["--seed", "3001", "--confirm", qid2] + tail, work)
            board.write_text(kept, encoding="utf-8")
            unknown = run(base + ["--confirm", "0" * 12] + tail, work)
            if wider.returncode != 2 or "other options (drafts differ)" not in wider.stderr or moved.returncode != 2 \
                    or "has changed since this queue was previewed" not in moved.stderr or unknown.returncode != 2 \
                    or "no preview with the id" not in unknown.stderr or len(state["jobs"]) != 7:
                notes.append(f"what was not approved ran, or was refused for another reason: exits {wider.returncode} {moved.returncode} "
                             f"{unknown.returncode}: {wider.stderr.strip()[-120:]} | {moved.stderr.strip()[-120:]}")
            # the stop time: no take starts after it (the clock is not waited for here - the run is given a time that has passed)
            sys.path.insert(0, str(HERE))
            import queue_episode
            plan2 = json.loads((work / f"logs/queue/ep_q_{qid2}.json").read_text(encoding="utf-8"))
            opts = argparse.Namespace(server=url, order="segment", min_free_gb=0.0, retry_wait=0.2, free_every=0, max_failures=2)
            said = io.StringIO()
            with in_dir(work), contextlib.redirect_stdout(said):
                rc_late = queue_episode.run_plan(plan2, work / f"logs/queue/ep_q_{qid2}.json", opts, tail[1:], time.time() - 1)
            if rc_late != 1 or "has passed" not in said.getvalue() or len(state["jobs"]) != 7:
                notes.append(f"--until: {rc_late}, {len(state['jobs'])} job(s): {said.getvalue().strip()[-200:]}")
            # ComfyUI closed in the middle of a take: the wait ends after a few refused connections, and the queue stops there
            state["hang"] = True
            proc = subprocess.Popen(base + ["--seed", "3001", "--confirm", qid2] + tail, cwd=work, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace")
            for _ in range(100):
                if len(state["jobs"]) > 7:
                    break
                time.sleep(0.1)
            server.shutdown()
            server.server_close()
            server = None
            try:
                out_gone = proc.communicate(timeout=60)[0]
            except subprocess.TimeoutExpired:
                proc.kill()
                out_gone = "still waiting after 60 s: " + proc.communicate()[0][-200:]
            if proc.returncode != 1 or "is not running any more" not in out_gone or "does not answer" not in out_gone \
                    or "0 made, 0 failed" not in out_gone:
                notes.append(f"a server that went away: exit {proc.returncode}: {out_gone.strip()[-400:]}")
            record("queue_episode.py (a night of drafts: preview and saved plan, stop after failures in a row, the same command goes on, "
                   "another run's folder left alone, what was not approved refused, stop time, a ComfyUI that is closed)",
                   "PASS" if not notes else "FAIL", "; ".join(notes)[:700])
        except Exception as e:  # noqa: BLE001
            record("queue_episode.py", "FAIL", f"{type(e).__name__}: {e}")
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()

        # ---- a finished episode, and what is asked for once it is finished: each case on its own copy of the project ---
        server = None
        try:
            server, state = stand_in_comfyui((work / "selects" / "s01.mp4").read_bytes())
            url = f"http://127.0.0.1:{server.server_address[1]}"
            small = work / "small"
            trouble = small_project(small / "base", work, url)
            record("a small episode from storyboard to film, in a project folder of its own (the drafts through the stand-in server)",
                   "PASS" if not trouble else "FAIL", "; ".join(trouble)[:700])
            cases = (("disk", "a full disk (disk_report.py: what the film rests on, what nothing reads, what was not chosen; a deleted "
                              "latent leaves its take made, a deleted clip is a take to make again under a new batch id; a run into "
                              "the accepted take's folder is warned about)", lambda root: case_full_disk(root, url, state)),
                     ("vertical", "a 9:16 version of a finished 16:9 film (a second edit list with its own name and its cuts kept, the "
                                  "size kept on the next run, subtitles laid out for the tall frame, the first film's subtitles refused, "
                                  "the overview names this list's own film; a portrait second pass is not pressed into a landscape frame)",
                      lambda root: case_vertical(root, url)),
                     ("recording", "one line spoken again by the user (the recording laid on the line, the clip's sound muted for that "
                                   "long only, kept when the lines are timed again or the entry rebuilt; a line recording where a whole "
                                   "segment's sound belongs is warned about)", case_own_recording),
                     ("look", "a character in other clothes for some segments (the prompt of those segments names and shows the other "
                              "look, the others stay as they were; its picture is planned as an edit of the frozen one, the first frame "
                              "takes face and outfit from two pictures; entries that cannot work are errors)", case_other_look),
                     ("changed", "changes after acceptance (another clip for one segment: the next one is to be looked at until it is "
                                 "confirmed; a changed line: drafts from the rebuilt prompt under their own tag, or the old take kept on "
                                 "purpose)", lambda root: case_changed_after_acceptance(root, url)),
                     ("picks", "from the second passes to the edit list (the overview gives one command with every --pick; one "
                               "pick run alone says that exit code 2 stays until every segment has a clip; a film mixed while the "
                               "subtitles were timed on another cut is called that until it is mixed again)", case_picks_into_the_edit),
                     ("words", "the words on screen against the words the clip speaks (a line changed in the storyboard alone is "
                               "told by every step and is not in the film; an entry rebuilt with it shows words nobody says and the "
                               "mix ends with exit code 4; --lines-ok settles it for the accepted clip only; another spelling is a "
                               "note; a mix without the --ass of the film it replaces is told so)", case_words_on_screen),
                     ("handedit", "a prompt file edited by hand (the next build leaves it and lists what it says differently, the "
                                  "overview and the draft made from it say so, a storyboard changed as well is not a finished build, "
                                  "--discard-edits writes the storyboard's text; a file only saved again or built by an earlier "
                                  "version is not held back)", lambda root: case_prompt_edited_by_hand(root, url)),
                     ("titles", "words drawn over the film (add_titles.py: a title over the opening, a line over one segment, a "
                                "card after the last; the mix draws them, the exports carry them, a film mixed before they were "
                                "set is called out of date)", case_titles),
                     ("freecut", "a cut of one's own from the same takes (a trailer: some segments, another order, one twice; "
                                 "made by --free-cut-from, never rebuilt from the storyboard, its own subtitles and film)",
                      case_free_cut),
                     ("english", "English subtitles for a finished film (the text goes into the storyboard, the subtitles follow "
                                 "it, an English-only file of its own, the second film mixed with it is followed by the overview)",
                      case_english),
                     ("cover", "cover pictures (make_cover.py: one frame of a take in the shapes the platforms ask for, the "
                               "title on it or left off)", case_cover),
                     ("slips", "a storyboard with a slip in it (a field left out, a number written as text, an id that is in no "
                               "list, no segments: the validator says it in words, no script ends in a traceback)",
                      case_broken_storyboard),
                     ("next", "the next episode of a series (new_episode.py: what a series shares and nothing else, where the "
                              "story stood, a first segment that opens from it, assets that no longer read the same)",
                      case_next_episode),
                     ("handoff", "a segment that goes on from a frame of the one before it (extract_tail_frame.py --sharpest "
                                 "and a frame the clip has; make_edl.py says how far the earlier clip runs past that frame, and "
                                 "--cut-at-handoff ends it there unless a line would be cut)",
                      case_handoff),
                     ("names", "a second edit list keeps to files of its own (the overview proposes subtitles and a film "
                               "named after the list, in quotes when the name holds a space; the mix does not write over the "
                               "film of another list unless it is told to)", case_second_list),
                     ("subsets", "two sets of subtitle files for one film (each .ass says which cut it was timed for: the set "
                                 "that was not written again after a card is named by the mix and by the overview, with the "
                                 "command that writes it; --bilingual is kept in that command and missed when it is left out; "
                                 "a card made again with another background moves no line)", case_subtitle_sets),
                     ("meet", "texts that meet (a title and a caption at the same time stand on two tracks of the editor "
                              "draft, each for its whole time; a title in Latin letters is broken between words, its second "
                              "line too; a caption ends with its entry and is marked once on a cut; a stale card's command "
                              "keeps its length, darkness and place; an entry cut backwards ends every tool in one line)",
                      case_texts_that_meet),
                     ("freezecard", "a card that holds the last frame (the frame is the clip's own, also for a clip tagged "
                                    "BT.709; under --match-scenes the card moves with the segment it holds)", case_freeze_card),
                     ("ambience", "a room tone made from noise (make_ambience.py: the same file for the same seed, at the level "
                                  "it states, its end running on into its beginning; the mix lays it under the scene and loops "
                                  "it; what cannot be done is refused before anything is written)", case_ambience),
                     ("card", "the storyboard held against the picture (contact_sheet.py --episode: where each shot is in the "
                              "clip, the frames that show it and what the storyboard asks of it; --card: a row of frames per "
                              "shot with that text under it, also when the cuts are not the planned ones or the clip is short)",
                      case_review_card))
            for folder, title, case in cases:
                if trouble:
                    record(title.split(" (")[0], "FAIL", "the small episode it starts from was not made")
                    continue
                try:
                    shutil.copytree(small / "base", small / folder)
                    found = case(small / folder)
                except Exception as e:  # noqa: BLE001
                    found = [f"{type(e).__name__}: {e}"]
                record(title, "PASS" if not found else "FAIL", "; ".join(found)[:900])
        except Exception as e:  # noqa: BLE001
            record("a small episode from storyboard to film", "FAIL", f"{type(e).__name__}: {e}")
        finally:
            if server is not None:
                server.shutdown()
                server.server_close()
        if a.keep:
            print(f"files kept in {work}")

    fails = [n for n, s, _ in RESULTS if s == "FAIL"]
    skips = [n for n, s, _ in RESULTS if s == "SKIP"]
    print(f"\n{len(RESULTS) - len(fails) - len(skips)} passed, {len(skips)} skipped, {len(fails)} failed")
    if fails:
        print("failed: " + "; ".join(fails))
        sys.exit(1)
    print("the QC and post-production tool chain works on this machine"
          + (" (optional parts skipped - see above)" if skips else ""))


if __name__ == "__main__":
    main()
