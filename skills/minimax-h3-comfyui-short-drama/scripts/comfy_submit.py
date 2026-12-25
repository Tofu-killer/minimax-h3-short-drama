#!/usr/bin/env python3
"""Submit an API-format ComfyUI workflow, wait for it, download the outputs - safely re-runnable.

Works against a stock ComfyUI server (default http://127.0.0.1:8188). Standard library only, so it runs
inside any agent sandbox or on Windows with the ComfyUI-embedded python.

    # 1) take a workflow shipped in ../assets/workflows/ (see its README), or export your own from ComfyUI
    #    with "Export (API)" -> yz_ref2va.api.json (an official template exported as it is works too)
    # 2) override inputs by node id or by node title, upload media, run:
    python3 comfy_submit.py yz_ref2va.api.json \
        --set 12.text=@prompts/ep01/s03.txt \
        --set-title "Reference Image 1".image=@bible/fengyi_face.png \
        --set 7.seed=12345 --set 7.steps=8 \
        --batch 3 --out takes/ep01/s03 --tag s03 --log logs/takes.csv

    # or let the segment file from build_prompts.py do the wiring (prompt, frame count, every reference in order):
    python3 comfy_submit.py yz_ref2va.api.json --media prompts/ep01/s03.media.json \
        --batch 3 --out takes/ep01/s03 --tag s03 --log logs/takes.csv

    python3 comfy_submit.py wf.api.json ... --dry-run          # show the batch, spend nothing
    python3 comfy_submit.py wf.api.json ... --confirm 3f9a1c2b7d10   # run only if the batch is still that one

--media replaces whatever references the exported workflow carried: it adds one LoadImage / LoadAudio node per
reference and links them as "ref_images.ref_image_0", "ref_audios.ref_audio_0", ... on the single
MiniMaxH3ReferenceToVideo node (I2VA / FL2VA: first_frame / last_frame on MiniMaxH3ImageToVideo). A Ref2VA
segment that has a first frame gets it as <Picture 1> - a reference the prompt names as the first frame, which is
how ComfyUI's multiframe reference template treats its first picture. With --anchor the script also pins that
picture at frame 0 by adding one MiniMaxH3AddGuide node behind the reference node (the template uses that node
for the keyframes of later shots). Everything else in the workflow - models, LoRA, sampler, resolution - stays as
you exported it; --set still works on top, and --lora FILE[:STRENGTH] puts one more LoRA on the model (a style or
character LoRA beside the speed-up LoRA) without editing the workflow. --crf N writes the take's mp4 at that H.264
quality: ComfyUI 0.37.2 writes at CRF 23 unless told, which is softer than what was sampled - use 16 for the takes
that go into the cut.

Overrides
  --set <node_id>.<input>=<value> / --set-title "<title>".<input>=<value>
    value `@path` reads a text file (prompts) or, for media (image / audio / video inputs or media file
    extensions), uploads the file to ComfyUI's input folder and substitutes the returned name.
    Other values are parsed as JSON when possible (numbers / booleans).
    An input under a choice is named with dots, as in the API format: --set 92.format.codec.encoding.crf=16.
  --batch N queues N runs with seed+i on every node that has a literal `seed` or `noise_seed` input (KSampler-style
  nodes, or RandomNoise / SamplerCustom as in the official H3 templates; a seed wired from a Primitive node is set
  on that node), each saved under
    <out>/<tag>_<seed>/.

Before anything is queued (skip with --no-preflight; --preflight-only stops after it)
  every node class must exist on the server; then, for the output nodes and everything that feeds them (the
  part ComfyUI itself validates): every model / LoRA / sampler name must be one the server offers (with the
  closest match when it is not), required inputs must be present, MiniMax H3 frame counts
  must sit on the 17k+5 grid, widths / heights must be multiples of 32, and the H3 reference inputs must be
  the flat keys ComfyUI reads ("ref_images.ref_image_0", ...). Free VRAM is printed. With no server in reach,
  --dry-run still runs the checks that need none and says which ones it could not make.
  The preview reads settings through the official templates' If/Else switches and ResolutionSelector and lists
  only the branch that will run.

Re-running the same command is safe
  * every take gets a fingerprint (the final workflow + the content of every uploaded file). A take that
    already finished with the same fingerprint is skipped.
  * the prompt id is written to <take>/handle.json the moment the server accepts the job. If this script
    is interrupted, run the same command again: it looks the job up (/api/history, then /api/queue) and collects
    or waits for it instead of submitting a second time. Only a job the server no longer knows is resubmitted.
  * results of an earlier, different run in the same take folder are moved to <take>/_prev_<id>/, not overwritten.

Exit codes: 0 ok; 1 a take failed, produced nothing or timed out; 2 nothing was queued (preflight failed, workflow
rejected, server unreachable, bad input, batch changed since --confirm); 130 interrupted (jobs keep running).
"""
from __future__ import annotations

import argparse
import csv
import difflib
import hashlib
import json
import math
import mimetypes
import re
import socket
import statistics
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
import takes as take_records  # noqa: E402  (the fingerprint of a take's inputs, shared with build_prompts.py and observe_take.py)


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()

MEDIA_INPUTS = {"image", "audio", "video", "image_path", "audio_path", "video_path"}
MEDIA_EXT = {".png", ".jpg", ".jpeg", ".webp", ".wav", ".mp3", ".flac", ".mp4", ".mov", ".webm",
             ".latent"}        # a latent saved by SaveLatent: uploaded to input/, where LoadLatent looks


_DIRECT = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _is_local(server: str) -> bool:
    host = (urllib.parse.urlparse(server).hostname or "").lower()
    return host in ("localhost", "::1") or host.startswith(("127.", "10.", "192.168.")) or \
        (host.startswith("172.") and host.split(".")[1].isdigit() and 16 <= int(host.split(".")[1]) <= 31)


API = "/api"


def api_url(server: str, path: str) -> str:
    """Every ComfyUI that can run H3 serves each route under /api as well (its own web page calls them that way);
    from 0.50.0 the spelling without the prefix logs a deprecation warning before it is removed. --server may be
    given with a trailing slash, or with /api already on it."""
    base = server.rstrip("/")
    if base.endswith(API):
        base = base[:-len(API)]
    return base + API + path


def _opener(server: str):
    """A ComfyUI on this machine or the LAN is reached directly: a system proxy (common on machines that
    need one for HuggingFace / GitHub) would otherwise swallow requests to 127.0.0.1."""
    return _DIRECT.open if _is_local(server) else urllib.request.urlopen


def http(server, path, data=None, headers=None, method=None, timeout=120):
    req = urllib.request.Request(api_url(server, path), data=data, headers=headers or {}, method=method)
    with _opener(server)(req, timeout=timeout) as r:
        return r.read()


def die(msg: str, code: int = 2):
    print(msg, file=sys.stderr)
    sys.exit(code)


def get_json(server, path, default=None):
    try:
        return json.loads(http(server, path))
    except (urllib.error.URLError, json.JSONDecodeError, TimeoutError, ConnectionError):
        return default


sha256_file = take_records.sha256_file
upload_name = take_records.upload_name      # <ascii stem>_<8 hex of the content hash><suffix>


def on_server(server: str, name: str) -> bool | None:
    """Is this file in ComfyUI's input folder? None when the server does not answer."""
    sub, _, base = name.rpartition("/")
    query = urllib.parse.urlencode({"filename": base, "type": "input", **({"subfolder": sub} if sub else {})})
    try:
        with _opener(server)(urllib.request.Request(api_url(server, f"/view?{query}"), method="GET"), timeout=20) as r:
            r.read(1)
            return r.status == 200
    except urllib.error.HTTPError:
        return False
    except Exception:  # noqa: BLE001
        return None


def upload(server, path: Path) -> str:
    boundary = uuid.uuid4().hex
    ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"image\"; filename=\"{upload_name(path)}\"\r\n"
            f"Content-Type: {ctype}\r\n\r\n").encode() + path.read_bytes() + \
           f"\r\n--{boundary}\r\nContent-Disposition: form-data; name=\"overwrite\"\r\n\r\ntrue\r\n--{boundary}--\r\n".encode()
    res = json.loads(http(server, "/upload/image", body, {"Content-Type": f"multipart/form-data; boundary={boundary}"}))
    name = res["name"]
    return f"{res['subfolder']}/{name}" if res.get("subfolder") else name


def parse_value(raw: str, input_name: str, server: str, media: dict, do_upload: bool):
    """media collects {substituted name: sha256} for every file that goes to the server."""
    if raw.startswith("@"):
        p = Path(raw[1:])
        if not p.exists():
            die(f"file not found: {p}")
        if input_name in MEDIA_INPUTS or p.suffix.lower() in MEDIA_EXT:
            name = upload(server, p) if do_upload else upload_name(p)
            media[name] = sha256_file(p)
            return name
        return p.read_text(encoding="utf-8")
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return raw


def find_by_title(wf: dict, title: str) -> str:
    hits = [k for k, v in wf.items() if v.get("_meta", {}).get("title") == title]
    if len(hits) != 1:
        die(f"title {title!r} matched {len(hits)} nodes: {hits}")
    return hits[0]


SET_TARGETS: list[tuple[str, str, bool]] = []     # (node id, input name, was the input already in the workflow file)


def split_target(wf: dict, target: str, by_title: bool) -> tuple[str, str]:
    """`node.input` -> (node, input). The input may itself hold dots - the inputs under a choice are written that way
    (`format.codec.encoding.crf` on SaveVideo, `ref_images.ref_image_0`). A node id never holds one; a title may."""
    if not by_title:
        node, _, inp = target.partition(".")
        return node.strip('"'), inp
    titles = {v.get("_meta", {}).get("title") for v in wf.values()}
    for i in sorted((i for i, ch in enumerate(target) if ch == "."), reverse=True):      # the longest title that exists
        if target[:i].strip('"') in titles:
            return target[:i].strip('"'), target[i + 1:]
    node, _, inp = target.rpartition(".")
    return node.strip('"'), inp


def apply_sets(wf, sets, server, media, do_upload, by_title=False):
    for s in sets:
        target, _, raw = s.partition("=")
        node, inp = split_target(wf, target, by_title)
        nid = find_by_title(wf, node) if by_title else node
        if nid not in wf:
            die(f"node {nid} not in workflow")
        if inp.startswith(REF_GROUPS) and wf[nid].get("class_type") == H3_REF:
            die(f"--set {nid}.{inp}: a reference slot takes a connection from a loader node, not a value. Pictures and voice "
                f"samples are wired by --media (prompts/<episode>/<segment>.media.json); a reference video is connected in the "
                f"ComfyUI window and the workflow exported with it (references/beyond-h3.md, section 0b)")
        SET_TARGETS.append((nid, inp, inp in wf[nid]["inputs"]))
        old, new = wf[nid]["inputs"].get(inp), parse_value(raw, inp, server, media, do_upload)
        if isinstance(old, bool) and not isinstance(new, bool):
            die(f"--set {nid}.{inp}={raw}: this input is a switch (the workflow file has {str(old).lower()}) - write true or false")
        if isinstance(old, (int, float)) and not isinstance(old, bool) and isinstance(new, str):
            pair = re.fullmatch(r"\s*(\d+)\s*[xX\u00d7*]\s*(\d+)\s*", new)
            hint = (f" - give the two numbers separately: --set {nid}.width={pair[1]} --set {nid}.height={pair[2]}"
                    if pair and inp in ("width", "height") else "")
            die(f"--set {nid}.{inp}={raw}: this input takes a number (the workflow file has {old}){hint}")
        wf[nid]["inputs"][inp] = new


def free_tag(out: Path, tag: str, seed, second_pass: bool) -> str:
    """A tag for a run that is to stand beside the take already in <tag>_<seed>: `<tag>_refine` for a second pass,
    `<tag>_b`, `_c` ... otherwise - the first whose folder does not exist yet (a draft is never sent into the folder
    of its own second pass)."""
    names = ([f"{tag}_refine"] if second_pass and not tag.endswith("_refine") else []) + [f"{tag}_{c}" for c in "bcdefgh"]
    return next((n for n in names if not (out / f"{n}_{seed}").exists()), names[-1])


def audio_seconds(path: Path) -> float | None:
    """Length of a voice sample: the wave module for .wav, ffprobe for the rest; None when neither can tell."""
    try:
        if path.suffix.lower() == ".wav":
            import wave
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / float(w.getframerate() or 1)
    except Exception:  # noqa: BLE001 - a float or extensible wav the module cannot read
        pass
    try:
        import subprocess
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip())
    except Exception:  # noqa: BLE001
        return None


H3_REF, H3_I2V, H3_EMPTY = "MiniMaxH3ReferenceToVideo", "MiniMaxH3ImageToVideo", "EmptyMiniMaxH3LatentAV"
H3_SHIFT = "MiniMaxH3SigmaShift"
MUSIC_ENCODERS = ("TextEncodeAceStepAudio1.5", "MiniMaxMusic3TextEncode")    # text to music: tags / caption, lyrics, length
H3_GUIDE = "MiniMaxH3AddGuide"
H3_HIRES = "H3HiresFix"                     # tazmannner/ComfyUI-H3-ResCascade: latent upscale + second pass in one node
REF_GROUPS = ("ref_images.", "ref_videos.", "ref_video_audios.", "ref_audios.")


def image_size(path: Path) -> tuple[int, int] | None:
    """(width, height) of a PNG / JPEG / WebP read from the file header - no imaging library needed. None if unknown."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n" and head[12:16] == b"IHDR":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
                kind = head[12:16]
                if kind == b"VP8X":
                    return int.from_bytes(head[24:27], "little") + 1, int.from_bytes(head[27:30], "little") + 1
                if kind == b"VP8 ":
                    return int.from_bytes(head[26:28], "little") & 0x3FFF, int.from_bytes(head[28:30], "little") & 0x3FFF
                if kind == b"VP8L":
                    bits = int.from_bytes(head[21:25], "little")
                    return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
                return None
            if head[:2] == b"\xff\xd8":                                   # JPEG: walk the segments to the frame header
                fh.seek(2)
                while True:
                    byte = fh.read(1)
                    if not byte:
                        return None
                    if byte != b"\xff":
                        continue
                    marker = fh.read(1)
                    while marker == b"\xff":
                        marker = fh.read(1)
                    if not marker:
                        return None
                    m = marker[0]
                    if m in (0x00, 0x01, 0xD8) or 0xD0 <= m <= 0xD7:      # stuffing / standalone markers carry no length
                        continue
                    size = fh.read(2)
                    if len(size) < 2:
                        return None
                    if 0xC0 <= m <= 0xCF and m not in (0xC4, 0xC8, 0xCC):  # a start-of-frame segment
                        data = fh.read(5)
                        return (int.from_bytes(data[3:5], "big"), int.from_bytes(data[1:3], "big")) if len(data) == 5 else None
                    fh.seek(int.from_bytes(size, "big") - 2, 1)
    except OSError:
        return None
    return None


PENDING_FITS: list[tuple[int, str, Path, str, str]] = []   # (line to insert at, role, picture, H3 node id, what the prompt calls it)


def frame_fit(role: str, path: Path, canvas: dict, what: str = "") -> str | None:
    """A first frame is stretched to the canvas (the node does not crop it); a last frame is cover-cropped.
    Say so when the picture's shape differs from the canvas enough to be seen. Asked for while the segment is wired
    in, answered after every --set has been applied: the canvas may still change in between."""
    size, w, h = image_size(path), canvas.get("width"), canvas.get("height")
    if not size or not isinstance(w, int) or not isinstance(h, int) or not size[1] or not h:
        return None
    img, can = size[0] / size[1], w / h
    if role == "named":                     # a reference the prompt calls a frame of the video, not pinned
        if abs(img / can - 1) <= 0.03:
            return None
        return (f"advice: {path.name} is {size[0]}x{size[1]} ({img:.3f}:1) but the prompt names it as {what} of a {w}x{h} "
                f"({can:.3f}:1) video - a frame picture is made at the canvas size (references/image-stage.md), otherwise the "
                f"model has to re-frame it and the opening drifts")
    if abs(img / can - 1) <= 0.01:
        return None
    shapes = f"advice: {path.name} is {size[0]}x{size[1]} ({img:.3f}:1) and the canvas is {w}x{h} ({can:.3f}:1): "
    if role == "first_frame":
        factor = can / img
        change = f"{(factor - 1) * 100:.1f}% wider" if factor > 1 else f"{(1 - factor) * 100:.1f}% narrower"
        return (shapes + f"the node stretches a first frame to the canvas without cropping, so everything in it becomes {change} "
                         f"- make the first frame at the canvas ratio")
    what = "a last frame" if role == "last_frame" else "a pinned frame"
    return shapes + f"the node crops {what} to the canvas from the centre, {(1 - min(img, can) / max(img, can)) * 100:.1f}% of it is cut away"


def apply_media(wf: dict, media_json: Path, server: str, media: dict, do_upload: bool, node_id: str | None,
                anchor: bool = False) -> list[str]:
    """Put a segment into the workflow exactly as build_prompts.py numbered it: prompt text, frame count, and one
    Load node per reference wired to ref_images.ref_image_0.. / ref_audios.ref_audio_0.. (Ref2VA) or to
    first_frame / last_frame (I2VA / FL2VA). Whatever references the workflow carried before are replaced.
    A Ref2VA segment's frame pictures (its first frame, the keyframes of later shots) are references the prompt
    names as those frames; with `anchor` each is also pinned on the timeline by a MiniMaxH3AddGuide node, chained
    between the reference node and whatever read its conditioning. Returns the lines of the wiring table."""
    spec = json.loads(media_json.read_text(encoding="utf-8-sig"))
    mode = spec.get("mode", "ref2va")
    want = H3_REF if mode == "ref2va" else H3_I2V
    hits = [k for k, v in wf.items() if v.get("class_type") == want]
    if node_id:
        if node_id not in wf:
            die(f"--h3-node {node_id} is not in the workflow")
        hits = [node_id]
    if len(hits) != 1:
        family = "h3_ref2va*.api.json" if want == H3_REF else "h3_fl2va*.api.json"
        die(f"--media: the segment is {mode}, which needs exactly one {want} node in the workflow; found {len(hits)}"
            + (f" ({', '.join(hits)}) - pick one with --h3-node" if hits else
               f" - this workflow is for the other family of segments. Use the one shipped for {mode}: {family} in the skill's "
               f"assets/workflows (ref2va segments take h3_ref2va*, i2va / fl2va / t2va segments take h3_fl2va*), or export one built on that node"))
    nid = hits[0]
    inputs = wf[nid]["inputs"]
    prompt_file = media_json.parent / spec.get("prompt_file", f"{spec['segment']}.txt")
    if not prompt_file.exists():
        die(f"--media: prompt file not found: {prompt_file}")
    inputs["prompt"] = take_records.read_prompt(prompt_file)
    frames = spec.get("frames")
    lines = [f"segment {spec['segment']} ({mode}) -> node {nid} ({want}); prompt {prompt_file.name}, {len(inputs['prompt'].split())} words"]
    touched = take_records.hand_edited(media_json)
    if touched:                             # the take is made from these files as they are - say that they are not what the storyboard gives
        lines.append(f"note: {' and '.join(touched)} {'was' if len(touched) == 1 else 'were'} edited by hand after build_prompts.py "
                     f"wrote {'it' if len(touched) == 1 else 'them'}: this take is made from the edited "
                     f"file{'s' if len(touched) > 1 else ''}, which the storyboard does not contain (build_prompts.py shows the difference)")
    if frames:
        inputs["length"] = int(frames)
        for k, v in wf.items():
            if v.get("class_type") == H3_EMPTY and not isinstance(v["inputs"].get("length"), list):
                v["inputs"]["length"] = int(frames)
        lines.append(f"length = {frames} frames ({frames / 24:.3f} s)")
    for key in [k for k in inputs if k.startswith(REF_GROUPS) or k in ("ref_images", "ref_videos", "ref_video_audios", "ref_audios")]:
        del inputs[key]
    if want == H3_I2V:                                  # frames the exported workflow carried: this segment brings its own or none
        for key in ("first_frame", "last_frame"):
            inputs.pop(key, None)
    next_id = max([int(k) for k in wf if str(k).isdigit()] + [0]) + 1000        # ids well clear of the exported ones

    # --media is a take's own copy (<take folder>/media.json): a reference file that was made again under its name since -
    # a first frame overwritten after the take, as the stills stage tells you to - is not what this take saw. The copy it
    # was sent still lies in ComfyUI's input folder under its content-hash name: use that one.
    sent_then: dict = {}
    if (media_json.parent / "run.json").is_file():
        try:
            sent_then = json.loads((media_json.parent / "run.json").read_text(encoding="utf-8")).get("media_sha256") or {}
        except (OSError, json.JSONDecodeError):
            sent_then = {}

    def plain(name: str) -> str:                         # upload name without its content hash
        return re.sub(r"_[0-9a-f]{8}(\.[A-Za-z0-9]+)$", r"\1", name)

    reused: list[str] = []

    def load_node(kind: str, path: Path, title: str) -> str:
        nonlocal next_id
        if not path.exists():
            die(f"--media: reference file not found: {path}")
        now = upload_name(path)
        then = next((n for n in sent_then if plain(n) == plain(now)), None) if sent_then and now not in sent_then else None
        there = on_server(server, then) if then else None
        if then and there is not False:
            name = then
            media[name] = sent_then[then]
            reused.append(f"{path} has other content now than when this take was made: the copy it was sent ({then}) "
                          + ("is still in ComfyUI's input folder and is used" if there else
                             "is used - whether it is still in ComfyUI's input folder could not be checked (the server does not answer)"))
        else:
            if then:
                reused.append(f"{path} has other content now than when this take was made, and the copy it was sent ({then}) is no "
                              f"longer in ComfyUI's input folder: the second pass gets the picture of now")
            name = upload(server, path) if do_upload else now
            media[name] = sha256_file(path)
        new = str(next_id)
        next_id += 1
        wf[new] = {"class_type": "LoadImage" if kind == "image" else "LoadAudio",
                   "inputs": {"image" if kind == "image" else "audio": name}, "_meta": {"title": title}}
        return new

    n_img = n_aud = 0
    guides = [k for k, v in wf.items() if v.get("class_type") == H3_GUIDE]        # guide nodes the export already carried
    anchors: list[dict] = []                                                      # frame pictures of this segment
    for item in spec.get("media", []):
        path = take_records.find_media(item["path"])      # also finds a file under a root the project was moved from
        if item["type"] == "image" and item.get("role") in ("first_frame", "last_frame"):
            new = load_node("image", path, item["role"])
            inputs[item["role"]] = [new, 0]
            lines.append(f"{item['role']:12s} <- {path.name}")
            if want == H3_I2V:
                PENDING_FITS.append((len(lines), item["role"], path, nid, ""))
        elif item["type"] == "image":
            if mode != "ref2va":
                die(f"--media: a reference image in a {mode} segment has nowhere to go ({path.name})")
            new = load_node("image", path, f"Picture {n_img + 1}")
            inputs[f"ref_images.ref_image_{n_img}"] = [new, 0]
            n_img += 1
            mark = item.get("anchor")                    # "first_frame", or {"shot": n, "frame": f} for a later shot's keyframe
            if not mark:
                lines.append(f"<Picture {n_img}>  <- {path.name}")
                continue
            frame = 0 if mark == "first_frame" else int(mark.get("frame", 0))
            what = "the first frame" if mark == "first_frame" else f"keyframe of shot {mark.get('shot', '?')}"
            anchors.append({"picture": n_img, "load": new, "frame": frame, "what": what, "path": path, "line": len(lines)})
            lines.append(f"<Picture {n_img}>  <- {path.name}   ({what}: a reference the prompt names as that frame)")
        elif item["type"] == "audio":
            new = load_node("audio", path, f"Audio {n_aud + 1}")
            inputs[f"ref_audios.ref_audio_{n_aud}"] = [new, 0]
            n_aud += 1
            secs = audio_seconds(path)
            lines.append(f"<Audio {n_aud}>    <- {path.name}" + ("" if secs is None else f"   ({secs:.1f} s"
                         + ("" if 2.0 <= secs <= 15.0 else " - outside the 2-15 s the model takes as a voice reference") + ")"))
        else:                                # a reference video, or a type this script does not know: never dropped in silence
            die(f"--media: {path.name} is listed as `{item['type']}`, and --media wires pictures and voice samples only. A "
                f"reference video is connected in the ComfyUI window (LoadVideo -> GetVideoComponents -> the H3 node's ref_videos "
                f"slot; the frames must already be 24 fps) and the workflow exported with it - take the item out of this file "
                f"(references/beyond-h3.md, section 0b)")
    # --anchor: pin every frame picture where it belongs on the timeline - one MiniMaxH3AddGuide per picture, chained
    # behind the reference node as ComfyUI's multiframe reference template chains them for its keyframes
    if anchors and anchor and not guides:
        total = inputs.get("length") if isinstance(inputs.get("length"), int) else None
        if not isinstance(inputs.get("vae"), list):
            lines.append("advice: --anchor cannot pin the frame pictures: the H3 reference node has no `vae` input - connect the video VAE")
        else:
            prev = [nid, 0]
            guide_ids = []
            for a in anchors:
                if total is not None and a["frame"] >= total:
                    lines.append(f"advice: {a['what']} would be pinned at frame {a['frame']}, past the end of the {total}-frame take - left as a reference only")
                    continue
                guide = str(next_id)
                next_id += 1
                wf[guide] = {"class_type": H3_GUIDE, "_meta": {"title": f"{a['what']} anchor"},
                             "inputs": {"positive": prev, "vae": inputs["vae"], "latent": [nid, 1], "image": [a["load"], 0], "frame_idx": a["frame"]}}
                if isinstance(inputs.get("audio_vae"), list):       # optional for a picture; the official multiframe template wires it
                    wf[guide]["inputs"]["audio_vae"] = inputs["audio_vae"]
                prev = [guide, 0]
                guide_ids.append(guide)
                lines[a["line"]] = (f"<Picture {a['picture']}>  <- {a['path'].name}   ({a['what']}: also pinned at frame {a['frame']} - "
                                    f"{H3_GUIDE} [{guide}] added)")
                PENDING_FITS.append((len(lines), "anchor", a["path"], nid, ""))
            if guide_ids:
                for k, other in wf.items():              # whatever read the reference node's conditioning now reads the last guide's
                    if k in guide_ids:
                        continue
                    for name, val in other.get("inputs", {}).items():
                        if isinstance(val, list) and len(val) == 2 and str(val[0]) == nid and val[1] == 0:
                            other["inputs"][name] = prev
    elif anchors and not anchor:
        lines.append("--anchor would also pin " + ("these pictures" if len(anchors) > 1 else "this picture")
                     + " on the timeline (" + ", ".join(f"<Picture {a['picture']}> at frame {a['frame']}" for a in anchors) + ")")
        for a in anchors:                    # the prompt calls it a frame of the video: it should have the video's shape
            PENDING_FITS.append((len(lines), "named", a["path"], nid, a["what"]))
    if guides and want == H3_REF:
        ids = ", ".join(guides)
        lines.append(f"advice: the exported workflow already has {H3_GUIDE} node(s) [{ids}]; they are left as exported, so whatever "
                     "picture they load is pinned into this take"
                     + (" and --anchor adds nothing for this segment" if anchors and anchor else "")
                     + " - export the draft workflow without guide nodes")
    return lines + reused


def first_pass_latent(wf: dict):
    """(holder id, input name, link) of the first pass's latent: what a refine node works on, else what is decoded."""
    for want, name in ((H3_HIRES, "latent"), ("H3LatentUpscaleLBH", "samples"), ("MinimaxH3LatentUpscaler3D", "latent"),
                       ("MinimaxH3LatentUpscalerNode2D", "latent"), ("VAEDecode", "samples")):
        for k, v in wf.items():
            link = v.get("inputs", {}).get(name)
            if v.get("class_type") == want and isinstance(link, list) and len(link) == 2:
                return k, name, link
    return None


EXTRA_LORA = "extra LoRA: "                                   # title of a node --lora adds
ANCHOR_TITLE = re.compile(r"(the first frame|keyframe of shot .+) anchor")     # title of a node --anchor adds


def new_ids(wf: dict, n: int) -> list[str]:
    start = max([int(k) for k in wf if str(k).isdigit()] + [0]) + 2000          # clear of exported ids and of --media's
    return [str(start + i) for i in range(n)]


def keep_latent(wf: dict) -> str:
    """--keep-latent: also write the first pass's latent to disk. SaveLatent cannot store the joint audio-video
    latent of H3 (it is two tensors), so it is split first and saved as two files."""
    found = first_pass_latent(wf)
    if not found:
        die("--keep-latent: no VAEDecode / H3 Hires Fix node takes a latent in this workflow, so there is no first pass to keep")
    sep, sv, sa = new_ids(wf, 3)
    wf[sep] = {"class_type": "LTXVSeparateAVLatent", "_meta": {"title": "split the first-pass latent"}, "inputs": {"av_latent": found[2]}}
    wf[sv] = {"class_type": "SaveLatent", "_meta": {"title": "keep: video latent"}, "inputs": {"samples": [sep, 0], "filename_prefix": "latents/h3_video"}}
    wf[sa] = {"class_type": "SaveLatent", "_meta": {"title": "keep: audio latent"}, "inputs": {"samples": [sep, 1], "filename_prefix": "latents/h3_audio"}}
    return f"first-pass latent of node {found[2][0]} is kept: two .latent files per take (video, audio), fetched into the take folder"


def from_latent(wf: dict, folder: Path, server: str, media: dict, do_upload: bool) -> str:
    """--from-latent <take folder>: start from the latent files kept by an earlier take instead of sampling the
    first pass again - the refine then works on exactly that take."""
    found = first_pass_latent(wf)
    if not found:
        die("--from-latent: no VAEDecode / H3 Hires Fix node takes a latent in this workflow")
    files = {}
    for kind in ("video", "audio"):
        hits = sorted(folder.glob(f"*{kind}*.latent"))
        if len(hits) != 1:
            die(f"--from-latent: expected one *{kind}*.latent file in {folder}, found {len(hits)} - "
                f"it must be the folder of a take made with --keep-latent")
        files[kind] = hits[0]
    lv, la, cat = new_ids(wf, 3)
    for nid, kind in ((lv, "video"), (la, "audio")):
        name = upload(server, files[kind]) if do_upload else upload_name(files[kind])
        media[name] = sha256_file(files[kind])
        wf[nid] = {"class_type": "LoadLatent", "_meta": {"title": f"kept {kind} latent"}, "inputs": {"latent": name}}
    wf[cat] = {"class_type": "LTXVConcatAVLatent", "_meta": {"title": "kept first-pass latent"}, "inputs": {"video_latent": [lv, 0], "audio_latent": [la, 0]}}
    old = found[2]
    for v in wf.values():                                    # everything that read the first pass now reads the kept latent
        for name, link in list(v.get("inputs", {}).items()):
            if link == old and v.get("class_type") != "LTXVSeparateAVLatent":
                v["inputs"][name] = [cat, 0]
    return f"first pass is not sampled again: the latent comes from {folder} ({files['video'].name}, {files['audio'].name})"


def add_loras(wf: dict, specs: list[str]) -> list[str]:
    """--lora FILE[:STRENGTH]: one more LoRA on the model, next to whatever the workflow loads already (a style or
    character LoRA beside the speed-up LoRA). Each is wired straight after the diffusion model loader, so every
    branch reads it: with the speed-up LoRA switched on or off, in the first pass and in the refine. LoRA patches
    add up on the weights, so the place in the chain does not change the result."""
    if not specs:
        return []
    loaders = [k for k, v in wf.items() if isinstance(v.get("inputs", {}).get("unet_name"), str)]
    if len(loaders) != 1:
        die("--lora needs exactly one diffusion model loader (a node with `unet_name`) to attach to; this workflow has "
            + (f"{len(loaders)}: nodes {', '.join(loaders)}" if loaders else "none")
            + " - add the LoRA in the ComfyUI window (a LoraLoaderModelOnly on the model) and export the workflow again")
    src, lines = [loaders[0], 0], []
    readers = [(v, name) for v in wf.values() for name, link in v.get("inputs", {}).items() if link == src]
    last = src
    for nid, spec in zip(new_ids(wf, len(specs)), specs):
        name, strength = take_records.lora_spec(spec)
        if not name:
            die(f"--lora {spec!r}: give the file name as ComfyUI lists it, optionally with a strength - NAME.safetensors:0.6")
        if not math.isfinite(strength) or abs(strength) > 4:
            die(f"--lora {spec!r}: strength {strength:g} is out of range (the usual range is 0.3 to 1.0)")
        wf[nid] = {"class_type": "LoraLoaderModelOnly", "_meta": {"title": EXTRA_LORA + name},
                   "inputs": {"lora_name": name, "strength_model": strength, "model": last}}
        last = [nid, 0]
        lines.append(f"one more LoRA on the model: {name} @ {strength:g} (node {nid}, right after "
                     f"{wf[loaders[0]].get('class_type')} [{loaders[0]}])")
    for v, name in readers:
        v["inputs"][name] = last
    return lines


def save_quality(wf: dict, crf: float | None) -> list[str]:
    """--crf N: the mp4 of each take is written with H.264 at this quality. When nothing is asked for, ComfyUI 0.37.2
    writes at the encoder's own default, CRF 23 (from 0.39.0 its default is 18): grain, dark gradients and fine texture
    come out softer than what was sampled, and every later step starts from that file. The inputs are the ones
    SaveVideo's choices lead to (format.codec -> encoding -> crf); the preflight compares them with the node's
    definition on the server that will run the job."""
    if crf is None:
        return []
    if not 0 <= crf <= 51:
        die(f"--crf {crf:g}: the H.264 range is 0 to 51 - lower is better and larger; 16 to 18 for takes that go into the cut")
    savers = [k for k, v in wf.items() if v.get("class_type") == "SaveVideo"]
    if not savers:
        die("--crf sets the quality of the mp4 a video workflow writes, and this workflow has no SaveVideo node")
    lines = []
    for nid in savers:
        inputs = wf[nid]["inputs"]
        by_hand = sorted(inp for n, inp, _e in SET_TARGETS if n == nid and inp.startswith("format"))
        if by_hand:
            die(f"--crf and --set {nid}.{by_hand[0]} both set how node {nid} writes the file - give one of the two")
        if inputs.get("format") == "webm":
            die(f"--crf: node {nid} writes WebM, which has no H.264 - set its `format` to mp4 or auto first")
        inputs.update({"format.codec": "h264", "format.codec.encoding": "re-encode",
                       "format.codec.encoding.crf": int(crf) if float(crf).is_integer() else crf})
        SET_TARGETS.append((nid, "format.codec.encoding.crf", False))        # so that the preflight checks them like a --set
        lines.append(f"takes written as H.264 at CRF {crf:g} (node {nid}; without it ComfyUI 0.37.2 writes at 23, 0.39.0 and later at 18)")
    return lines


def literal(wf: dict, value, depth: int = 0):
    """A value as the server will see it, where that can be told without running the graph: a literal stays as it
    is; a link is followed through the nodes the official templates use to feed settings - Primitive* (its `value`),
    the If/Else switch (the branch its condition selects) and ResolutionSelector (same arithmetic as the node).
    Anything else computed inside the graph (math expressions, custom nodes) -> None."""
    if not isinstance(value, (list, dict)):
        return value
    if isinstance(value, list) and len(value) == 2 and depth < 8:
        node = wf.get(str(value[0])) or {}
        cls, inp = str(node.get("class_type", "")), node.get("inputs", {})
        if cls.startswith("Primitive"):
            return literal(wf, inp.get("value"), depth + 1)
        if cls == SWITCH:
            cond = literal(wf, inp.get("switch"), depth + 1)
            if isinstance(cond, bool):
                return literal(wf, inp.get("on_true" if cond else "on_false"), depth + 1)
        if cls == "ResolutionSelector" and value[1] in (0, 1):
            ratio, mp, mult = (literal(wf, inp.get(k), depth + 1) for k in ("aspect_ratio", "megapixels", "multiple"))
            m = re.match(r"\s*(\d+)\s*:\s*(\d+)", str(ratio or ""))
            if m and isinstance(mp, (int, float)) and not isinstance(mp, bool) and isinstance(mult, int) and mult > 0:
                wr, hr = int(m.group(1)), int(m.group(2))
                scale = math.sqrt(mp * 1024 * 1024 / (wr * hr))
                return (round(wr * scale / mult) * mult, round(hr * scale / mult) * mult)[value[1]]
    return None


SWITCH = "ComfySwitchNode"       # "If/Else Switch": the official templates choose steps and the LoRA branch with it


def follow(wf: dict, link):
    """A link, taken through every If/Else switch whose condition can be read -> the link (or literal) really used."""
    for _ in range(16):
        if not (isinstance(link, list) and len(link) == 2):
            break
        node = wf.get(str(link[0])) or {}
        if node.get("class_type") != SWITCH:
            break
        cond = literal(wf, node.get("inputs", {}).get("switch"))
        if not isinstance(cond, bool) or ("on_true" if cond else "on_false") not in node.get("inputs", {}):
            break
        link = node["inputs"]["on_true" if cond else "on_false"]
    return link


def effective(wf: dict) -> dict:
    """The workflow as it will run, for the preview and the advice (the server still validates all of it): links
    are taken through the switches that can be read, and whatever then feeds no sampler is left out - the LoRA of
    a switched-off branch, a template's example pictures that --media replaced."""
    eff = {k: {**v, "inputs": {n: follow(wf, x) for n, x in v.get("inputs", {}).items()}} for k, v in wf.items()}
    users: dict[str, set[str]] = {}
    for k, v in eff.items():
        for x in v["inputs"].values():
            if isinstance(x, list) and len(x) == 2 and str(x[0]) in eff:
                users.setdefault(str(x[0]), set()).add(k)
    sinks = [k for k, v in eff.items() if k not in users and v["inputs"]
             and any(w in str(v.get("class_type", "")) for w in ("Save", "Preview", "Combine", "Export"))]
    if sinks:                                    # the nodes that write results, and whatever feeds them
        down = set(sinks)
    else:                                        # no recognisable output node: everything from the samplers on
        start = [k for k, v in eff.items()
                 if {"sigmas", "guider"} <= set(v["inputs"])
                 or ("Sampler" in str(v.get("class_type", "")) and ({"latent_image", "latent"} & set(v["inputs"])))]
        if not start:
            return eff
        down = set()
        while start:
            k = start.pop()
            if k not in down:
                down.add(k)
                start.extend(users.get(k, ()))
    live: set[str] = set()
    for k in down:
        live |= upstream(eff, [k, 0])
    return {k: v for k, v in eff.items() if k in live}


def switch_notes(wf: dict) -> list[str]:
    """One line per readable condition: which switches it drives and which way - so it is clear what to --set."""
    by_cond: dict[str, list[str]] = {}
    for k, v in wf.items():
        if v.get("class_type") != SWITCH:
            continue
        src = v.get("inputs", {}).get("switch")
        cond = literal(wf, src)
        if isinstance(cond, bool):
            who = str(src[0]) if isinstance(src, list) else k
            by_cond.setdefault(f"{who}|{cond}", []).append(k)
    out = []
    for key, ids in by_cond.items():
        who, cond = key.split("|")
        node = wf.get(who, {})
        name = node.get("_meta", {}).get("title") or node.get("class_type", "switch")
        own = node.get("class_type") == SWITCH
        out.append(f"{name} [{who}] = {cond.lower()}: " + ("it takes" if own else f"switch(es) {', '.join(ids)} take")
                   + f" the {'on_true' if cond == 'True' else 'on_false'} input"
                   + ("" if own else f" (to flip it: --set {who}.value={'false' if cond == 'True' else 'true'})"))
    return out


def upstream(wf: dict, link) -> set[str]:
    """Ids of every node a link depends on (the node it comes from, and everything wired into that node)."""
    seen: set[str] = set()
    todo = [link]
    while todo:
        cur = todo.pop()
        if not (isinstance(cur, list) and len(cur) == 2 and str(cur[0]) in wf) or str(cur[0]) in seen:
            continue
        seen.add(str(cur[0]))
        todo.extend(v for v in wf[str(cur[0])].get("inputs", {}).values() if isinstance(v, list))
    return seen


def literals(wf: dict, inputs: dict) -> dict:
    out = {}
    for name, value in inputs.items():
        got = literal(wf, value)
        if got is not None:
            out[name] = got
    return out


def settings_summary(wf: dict) -> list[str]:
    """What this workflow will actually run with - for the batch preview."""
    out = []
    h3_graph = any(v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY) for v in wf.values())
    extra_loras = 0
    for k, v in wf.items():
        cls, inp = v.get("class_type", ""), v.get("inputs", {})
        lit = literals(wf, inp)
        title = str(v.get("_meta", {}).get("title", ""))
        if cls in (H3_REF, H3_I2V, H3_EMPTY) and not {"width", "height"} <= set(lit):
            refs = sum(1 for n in inp if n.startswith("ref_images.")), sum(1 for n in inp if n.startswith("ref_audios."))
            out.append(f"{cls} [{k}]: canvas is computed inside the workflow (not readable here), {lit.get('length', '?')} frames"
                       + (f", {refs[0]} reference image(s), {refs[1]} audio" if cls == H3_REF else ""))
        elif cls in (H3_REF, H3_I2V, H3_EMPTY) and "width" in lit:
            secs = f" = {lit['length'] / 24:.2f}s" if isinstance(lit.get("length"), int) else ""
            refs = sum(1 for n in inp if n.startswith("ref_images.")), sum(1 for n in inp if n.startswith("ref_audios."))
            vids = sum(1 for n in inp if n.startswith("ref_videos."))
            extra = (f", {refs[0]} reference image(s), {refs[1]} audio" + (f", {vids} reference video(s)" if vids else "")) if cls == H3_REF else ""
            out.append(f"{cls} [{k}]: {lit.get('width')}x{lit.get('height')}, {lit.get('length')} frames{secs}"
                       + (f", ref_image_size {lit['ref_image_size']}" if "ref_image_size" in lit else "") + extra)
        elif cls in MUSIC_ENCODERS:
            said = " ".join(str(lit.get("tags", lit.get("caption", ""))).split())
            sung = " ".join(str(lit.get("lyrics", "")).split())
            secs = lit.get("duration", lit.get("max_duration"))
            out.append(f"{cls} [{k}]: {secs if secs is not None else '?'} s" + (f", {lit['bpm']} BPM" if "bpm" in lit else "")
                       + (f", {lit['keyscale']}" if "keyscale" in lit else "")
                       + (f", {lit['timesignature']} beats to the bar" if "timesignature" in lit else "")
                       + f"; lyrics: {(sung if len(sung) <= 50 else sung[:47] + '...') or '(none)'}"
                       + f"; description ({len(said.split())} words): " + (said if len(said) <= 110 else said[:107] + "..."))
        elif "steps" in lit and ("cfg" in lit or "sampler_name" in lit):
            out.append(f"{cls} [{k}]: {lit.get('steps')} steps, cfg {lit.get('cfg')}, {lit.get('sampler_name', '?')} / {lit.get('scheduler', '?')}")
        elif cls == "BasicScheduler" and "steps" not in lit:
            out.append(f"{cls} [{k}]: steps are computed inside the workflow (a switch or a formula) - check them in the ComfyUI window")
        elif "steps" in lit and "scheduler" in lit:                       # BasicScheduler of the SamplerCustomAdvanced chain
            out.append(f"{cls} [{k}]: {lit['steps']} steps, scheduler {lit['scheduler']}"
                       + (f", denoise {lit['denoise']}" if lit.get("denoise") not in (None, 1, 1.0) else ""))
        elif cls == "KSamplerSelect" and "sampler_name" in lit:
            out.append(f"{cls} [{k}]: sampler {lit['sampler_name']}")
        elif cls in ("CFGGuider", "DualCFGGuider") and "cfg" in lit:
            out.append(f"{cls} [{k}]: cfg {lit['cfg']}")
        elif "lora_name" in lit:                 # one that --lora added is named by its place on the command line: its
            extra_loras += title.startswith(EXTRA_LORA)          # node id depends on the workflow it was added to
            out.append(f"{cls} [{f'--lora {extra_loras}' if title.startswith(EXTRA_LORA) else k}]: {lit['lora_name']} @ "
                       f"{lit.get('strength_model', lit.get('strength', '?'))}")
        elif "unet_name" in lit:
            out.append(f"{cls} [{k}]: {lit['unet_name']}")
        elif "shift_video" in lit:
            out.append(f"{cls} [{k}]: shift video {lit['shift_video']} / audio {lit.get('shift_audio')}")
        elif cls.startswith("Empty") and "Latent" in cls and cls != H3_EMPTY and "width" in lit and "height" in lit:
            out.append(f"{cls} [{k}]: {lit['width']}x{lit['height']}" + (f", batch {lit['batch_size']}" if lit.get("batch_size", 1) != 1 else ""))
        elif cls == "LoadImage" and not h3_graph and isinstance(lit.get("image"), str):
            out.append(f"LoadImage [{k}]" + (f" {v['_meta']['title']}" if v.get("_meta", {}).get("title") else "") + f": {lit['image']}")
        elif not h3_graph and isinstance(lit.get("prompt", lit.get("text")), str) and lit.get("prompt", lit.get("text")).strip():
            text = " ".join(lit.get("prompt", lit.get("text")).split())
            out.append(f"{cls} [{k}] prompt ({len(text.split())} words): " + (text if len(text) <= 110 else text[:107] + "..."))
        elif "SageAttention" in cls or cls in ("MiniMaxLowVRAMAttention", "MiniMaxChunkFeedForward"):
            detail = ", ".join(f"{n} {x}" for n, x in lit.items() if n in ("sage_attention", "head_chunks", "chunks", "seq_threshold"))
            out.append(f"{cls} [{k}]" + (f": {detail}" if detail else ""))
        elif cls == H3_GUIDE:
            out.append(f"{cls} [{'--anchor' if ANCHOR_TITLE.fullmatch(title) else k}]: pins "
                       + ("a picture" if isinstance(inp.get("image"), list) else "audio only")
                       + f" at frame {lit.get('frame_idx', '?')}")
        elif cls == "MMH3SplitUpscale":
            sig = literal(wf, wf.get(str(inp.get("sigmas", ["", 0])[0]), {}).get("inputs", {}).get("sigmas")) if isinstance(inp.get("sigmas"), list) else None
            tp = wf.get(str(inp["temporal_split_param"][0]), {}).get("inputs", {}) if isinstance(inp.get("temporal_split_param"), list) else None
            sp = wf.get(str(inp["spatial_split_param"][0]), {}).get("inputs", {}) if isinstance(inp.get("spatial_split_param"), list) else None
            out.append(f"{cls} [{k}]: second pass in chunks" + (f", sigmas {sig}" if sig else "")
                       + (f", time chunks of {tp.get('chunk_frames')} frames overlapping {tp.get('temporal_overlap_frames')}" if tp else ", whole clip at once")
                       + (f", tiles {sp.get('tile_width')}x{sp.get('tile_height')}" if sp else ", whole frame"))
        elif cls == "H3LatentUpscaleLBH" and "width" in lit:
            out.append(f"{cls} [{k}]: latent upscaled to {lit['width']}x{lit.get('height')}")
        elif cls == H3_HIRES:
            src = inp.get("latent")
            kept = isinstance(src, list) and wf.get(str(src[0]), {}).get("class_type") in ("LTXVConcatAVLatent", "LoadLatent")
            out.append(f"{cls} [{k}]: second pass to {lit.get('width', '?')}x{lit.get('height', '?')}, sigma_start {lit.get('sigma_start', '?')}"
                       + (f", steps_override {lit['steps_override']}" if "steps_override" in lit else "")
                       + (" - works on the kept first-pass latent" if kept else
                          " - the first pass above runs again with this seed, then this node refines it"))
    return out


SECOND_PASS = (H3_HIRES, "MMH3SplitUpscale", "H3LatentUpscaleLBH", "MinimaxH3LatentUpscaler", "ManualSigmas")


def first_pass_signature(wf: dict) -> str:
    """The settings of the first pass in one line (model, LoRA, steps, sampler, canvas, attention patches, pinned
    frames) - what has to be the same for a --seed re-run to repeat a draft. Second-pass nodes are left out."""
    return "; ".join(line for line in settings_summary(wf) if not line.startswith(SECOND_PASS))


def job_size(wf: dict) -> tuple[int, int]:
    """(frames, pixels per frame) of the H3 job in this workflow, (0, 0) when it cannot be read."""
    for v in wf.values():
        inp = literals(wf, v.get("inputs", {}))
        if v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY) and all(isinstance(inp.get(k), int) for k in ("width", "height", "length")):
            return inp["length"], inp["width"] * inp["height"]
    return 0, 0


RATIOS = {"21:9": 21 / 9, "16:9": 16 / 9, "4:3": 4 / 3, "1:1": 1.0, "3:4": 3 / 4, "9:16": 9 / 16}


# Video flow shift each lightx2v Turbo file is run at by its authors: the spec table of ModelTC/Minimax-H3-Turbo and the
# configs of ModelTC/LightX2V (read 2026-11-22). Files that are not listed there have no published value -> no advice.
TURBO_SHIFT = {("fl2v", 4, "1.0", True): 6.0, ("fl2v", 8, "1.0", True): 6.0, ("fl2v", 8, "1.2", True): 12.0,
               ("fl2v", 4, "0.1", False): 12.0, ("fl2v", 8, "1.0", False): 12.0, ("ref2v", 4, "0.1", False): 12.0}


FUSION = "turbo_fusion"      # lightx2v/Minimax-H3-Turbo-Fusion: one adapter merged from three; run at the default shift 12 / 3


def turbo_shift(lora_name: str) -> float | None:
    m = re.search(r"minimax_h3_(fl2v|ref2v)_turbo_(\d+)step_v(\d+\.\d+)(_768p)?", lora_name.lower())
    return TURBO_SHIFT.get((m.group(1), int(m.group(2)), m.group(3), bool(m.group(4)))) if m else None


MODEL_USERS = ("BasicGuider", "CFGGuider", "DualCFGGuider", "KSampler", "KSamplerAdvanced", "SamplerCustom")   # run the model


def is_distilled(lora_name: str) -> bool:
    """A speed-up (distillation) LoRA, by its file name: turbo / lightx2v / pdd / distill, or a step count such as
    `8step`, `4-steps`. The `step2000` of a training checkpoint (linlan_step2000.safetensors) is not one."""
    low = lora_name.lower()
    return any(t in low for t in ("turbo", "pdd", "lightx2v", "distill")) \
        or bool(re.search(r"(?<![a-z0-9])\d{1,2}[-_ ]?steps?(?![a-z0-9])", low))


def advice(wf: dict, ratio: str | None) -> list[str]:
    """Things the server cannot object to but that usually mean a mistake. Printed with the preview; never blocks.
    These are rules of the MiniMax H3 video model: a graph without an H3 node (a still-image workflow) gets none."""
    if not any(v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY) for v in wf.values()):
        return []
    out, steps, cfg, loras = [], None, None, []
    for v in wf.values():
        cls, raw = v.get("class_type", ""), v.get("inputs", {})
        inp = {**raw, **literals(wf, raw)}                      # links to Primitive* nodes read as their values
        if isinstance(inp.get("steps"), int) and ("cfg" in inp or "sampler_name" in inp):
            steps, cfg = inp["steps"], inp.get("cfg")
        elif isinstance(inp.get("steps"), int) and "scheduler" in inp and steps is None:      # BasicScheduler
            steps = inp["steps"]
        if cls in ("CFGGuider", "DualCFGGuider") and isinstance(inp.get("cfg"), (int, float)):
            cfg = inp["cfg"]
        if isinstance(inp.get("lora_name"), str):
            loras.append(inp["lora_name"])
        if cls == H3_REF:
            n_img = sum(1 for n in inp if n.startswith("ref_images."))
            n_aud = sum(1 for n in inp if n.startswith("ref_audios."))
            if n_img and not isinstance(inp.get("vae"), list):
                out.append("the H3 reference node has no `vae` input: reference pictures are then read by the text encoder only "
                           "and identity holds less well - connect the video VAE")
            if n_aud and not isinstance(inp.get("audio_vae"), list):
                out.append("voice references are wired but the H3 reference node has no `audio_vae` input: the samples are then "
                           "not heard by the model at all (only their labels reach the text encoder) - connect the audio VAE")
        if cls in (H3_REF, H3_I2V, H3_EMPTY) and ratio in RATIOS and isinstance(inp.get("width"), int) and isinstance(inp.get("height"), int) \
                and not any(x.get("class_type") in (H3_HIRES, "MMH3SplitUpscale") for x in wf.values()):
            w, h = inp["width"], inp["height"]
            got = w / h
            if abs(got / RATIOS[ratio] - 1) > 0.03 and abs((h / w) / RATIOS[ratio] - 1) <= 0.03:
                # the same canvas turned on its side is the episode's shape (1344x768 for a 9:16 episode)
                nid = next((k for k, x in wf.items() if x is v), "<the H3 node>")
                kept = round(100 * min(got, RATIOS[ratio]) / max(got, RATIOS[ratio]))
                out.append(f"the canvas {w}x{h} lies the other way than the episode ({ratio}): make the take in the episode's shape - "
                           f"--set {nid}.width={h} --set {nid}.height={w} (the same number of pixels, turned). Brought to {ratio} in "
                           f"the edit instead, a {w}x{h} take keeps {kept} % of its {'width' if got > RATIOS[ratio] else 'height'}")
            elif abs(got / RATIOS[ratio] - 1) > 0.03:            # the grid sizes (1344x768, 960x544 ...) are within 2%: the mix crops them
                if got < RATIOS[ratio]:                          # taller than the episode: rows come off
                    keep = int(round(w / RATIOS[ratio] / 2)) * 2
                    how = f"crop {(h - keep) // 2} px top and bottom to {w}x{keep}, then scale"
                else:                                            # wider: columns come off
                    keep = int(round(h * RATIOS[ratio] / 2)) * 2
                    how = f"crop {(w - keep) // 2} px left and right to {keep}x{h}, then scale"
                out.append(f"the canvas {w}x{h} is {got:.3f}:1, the episode is {ratio} ({RATIOS[ratio]:.3f}:1): "
                           f"bring it to {ratio} in the edit ({how}); mix_episode.py does this for the delivery size")
    distilled = [x for x in loras if is_distilled(x)]
    # flow shift: the model's own default is video 12 / audio 3; MiniMaxH3SigmaShift changes it for whatever is wired after it
    shift_nodes = {k: literals(wf, v.get("inputs", {})) for k, v in wf.items() if v.get("class_type") == H3_SHIFT}
    shift = next((x.get("shift_video") for x in shift_nodes.values() if isinstance(x.get("shift_video"), (int, float))),
                 None if shift_nodes else 12.0)                                   # None: set by something the preview cannot read
    if shift is not None and abs(shift - 12.0) > 1e-6:
        for k, v in wf.items():
            cls = v.get("class_type")
            if cls not in ("BasicScheduler",) + MODEL_USERS or not isinstance(v.get("inputs", {}).get("model"), list):
                continue
            if set(shift_nodes) & upstream(wf, v["inputs"]["model"]):
                continue
            if cls == "BasicScheduler":
                out.append(f"BasicScheduler [{k}] takes its model from before {H3_SHIFT}: the step schedule is then built with the "
                           f"default video shift 12 while the model is told {shift:g} - feed the scheduler from the shift node's output too")
            else:
                out.append(f"{cls} [{k}] takes its model from before {H3_SHIFT}: the sampler then runs the model at the default "
                           f"video shift 12 while the schedule follows {shift:g} - feed it from the shift node's output too")
    unets = [literals(wf, v.get("inputs", {})).get("unet_name") for v in wf.values() if "unet_name" in v.get("inputs", {})]
    unet = next((u for u in unets if isinstance(u, str)), "")
    family = "ref2v" if "ref2va" in unet.lower() else "fl2v" if "fl2va" in unet.lower() else ""
    told = set()

    def made_for(name: str) -> str:
        return "ref2v" if "ref2v" in name.lower() else "fl2v" if "fl2v" in name.lower() else ""

    for name in distilled:
        want = turbo_shift(name)
        if made_for(name) and family and made_for(name) != family:      # the value its authors publish is for their own weights
            continue
        if want is not None and shift is not None and abs(shift - want) > 1e-6:
            fix = (f"set {H3_SHIFT} to 6 / 3 and wire the guider and the scheduler after it" if want == 6.0
                   else f"leave the shift at the model default (no {H3_SHIFT} node, or 12 / 3)")
            out.append(f"{name}: its authors run this file at video shift {want:g} / audio 3; this workflow runs video shift {shift:g}"
                       + ("" if shift_nodes else " (the model default - there is no shift node)") + f" - {fix}")
            told.add(name)
    if shift is not None and abs(shift - 12.0) > 1e-6 and not told \
            and (family == "ref2v" or any("ref2v" in x.lower() for x in distilled)):
        out.append(f"Ref2VA at video shift {shift:g}: the only value published for Ref2V files is 12 / 3 (the model default), and a "
                   f"community test of Ref2VA at shift 6 came out black - remove {H3_SHIFT} or set it to 12 / 3")
    swap = next((x for x in loras if "character_swap" in x.lower()), "")
    for name in distilled:                                       # a LoRA made for the other set of weights
        fam = made_for(name)
        if fam and family and fam != family:
            if swap and fam == "fl2v" and family == "ref2v":     # akatz-ai's character swap: his recipe, read from the model card
                out.append(f"{name} is a FL2V LoRA on the Ref2VA weights ({unet}): that is the pairing the author of {swap} runs "
                           f"it with (video shift 12 / 3, the model default; er_sde / normal) - nothing else is known to work "
                           f"this way, and this pipeline has not run it")
            else:
                out.append(f"{name} is a {fam.upper()} LoRA but the diffusion model loaded is {unet} - use the LoRA made for those weights")
    for name in distilled:                                       # read from the files' headers, 2026-11-23: see comfyui-nodes.md
        low = name.lower()
        if "fl2v" in low and "8step" in low and "v1.2" in low and "pruned" in unet.lower():
            out.append(f"{name} patches 259 layers, 51 of them AdaLN layers that the pruned weights ({unet}) store in another "
                       f"form: ComfyUI skips those 51 with an error line each and applies the other 208. Either load the unpruned "
                       f"minimax_h3_fl2va_int8_convrot (34 GB) with this LoRA, or stay on the pruned weights with "
                       f"minimax_h3_fl2v_turbo_8step_v1.0_768p (all 208 layers fit; shift 6 / 3)")
        if FUSION in low and unet:           # lightx2v Turbo Fusion comes converted twice, once per kind of weights (file headers, 2026-12-25)
            for_pruned, on_pruned = "pruned" in low, "pruned" in unet.lower()
            if on_pruned and not for_pruned:
                out.append(f"{name} is the Turbo Fusion file for the unpruned weights: 51 of its 259 modules are AdaLN layers that "
                           f"the pruned weights ({unet}) store in another form - ComfyUI skips those 51 with an error line each. "
                           f"Use the file of the same name ending in `_pruned_comfyui` (the `pruned/` folder of the repository)")
            elif for_pruned and not on_pruned:
                out.append(f"{name} is the Turbo Fusion file converted for the pruned weights and {unet} is not pruned: its AdaLN "
                           f"layers do not fit these weights - use the file without `_pruned` in its name")
    lora_nodes = {k: literals(wf, v.get("inputs", {})).get("lora_name") for k, v in wf.items() if "lora_name" in v.get("inputs", {})}
    for k, name in lora_nodes.items():                           # two distillation LoRAs in one chain
        if name not in distilled:
            continue
        above = [lora_nodes[u] for u in upstream(wf, wf[k]["inputs"].get("model")) if lora_nodes.get(u) in distilled]
        if above:
            out.append(f"{name} is loaded on top of {above[0]}: two distillation LoRAs in one chain over-distil - keep one per chain")
    beside = [(name, literals(wf, wf[k].get("inputs", {})).get("strength_model")) for k, name in lora_nodes.items()
              if isinstance(name, str) and name not in distilled]
    total = sum(abs(x) for _, x in beside if isinstance(x, (int, float)) and not isinstance(x, bool))
    if distilled and beside and total > 1.3 + 1e-9:
        out.append((f"the LoRAs beside the speed-up LoRA add up to strength {total:g} ({', '.join(n for n, _ in beside)})"
                    if len(beside) > 1 else f"{beside[0][0]} is loaded at strength {total:g} beside the speed-up LoRA")
                   + ": above about 1.3 in total, small objects have come out transparent or doubled in others' tests - lower "
                   + ("them" if len(beside) > 1 else "it"))
    classes = {v.get("class_type") for v in wf.values()}
    if "MiniMaxLowVRAMAttention" in classes and classes & {"PathchSageAttentionKJ", "MiniMaxH3MemoryEfficientSageAttentionPatch"}:
        out.append("MiniMaxLowVRAMAttention and a Sage attention patch are both in the model chain: this pairing has been measured at "
                   "over ten minutes for the first step - time one take with it and one without before keeping both")
    if "bf16" in unet.lower() and "minimax_h3" in unet.lower():
        out.append(f"{unet} is the bf16 file: unless the card has well over 24 GB, load the pruned int8_convrot weights instead")
    for k, v in wf.items():
        fps = literals(wf, v.get("inputs", {})).get("fps")
        if v.get("class_type") == "CreateVideo" and isinstance(fps, (int, float)) and abs(fps - 24) > 1e-6:
            out.append(f"CreateVideo [{k}] writes {fps:g} fps: H3 generates 24 fps - any other rate changes the speed and breaks lip sync")
    canvas = next((literals(wf, v.get("inputs", {})) for v in wf.values() if v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY)), {})
    px = canvas.get("width", 0) * canvas.get("height", 0) if isinstance(canvas.get("width"), int) and isinstance(canvas.get("height"), int) else 0
    for name in distilled:
        low = name.lower()
        if "minimax_h3" in low and "turbo" in low:
            if px >= 1344 * 768 * 0.9 and "768p" not in low and FUSION not in low:      # Fusion names carry no resolution tier
                out.append(f"{name} is the 544p-tier Turbo LoRA and the canvas is {canvas['width']}x{canvas['height']}: at 768p use the "
                           f"file with `_768p_` in its name (slower and softer otherwise)")
            want = 4 if "4step" in low else 8 if "8step" in low else None
            if want and steps is not None and steps != want:
                out.append(f"{name} is a {want}-step LoRA but the workflow runs {steps} steps")
    for k, v in wf.items():                                      # the chunked refine: its sigmas against the model chain
        link = v.get("inputs", {}).get("sigmas")
        if v.get("class_type") != "MMH3SplitUpscale" or not isinstance(link, list):
            continue
        text = wf.get(str(link[0]), {}).get("inputs", {}).get("sigmas")
        n = len([x for x in str(text).split(",") if x.strip()]) - 1 if isinstance(text, str) else 0
        if n and n <= 2 and not distilled:
            out.append(f"MMH3SplitUpscale [{k}] gets {n} second-pass step(s) ({text}) but no Turbo LoRA is in the model chain: "
                       f"two steps are for the Turbo model - without it use the tail H3 Hires Fix takes from the 20-step schedule: "
                       f"--set {link[0]}.sigmas=\"0.45, 0.3095, 0.1719, 0.0569, 0.0\"")
    out += enlargement_advice(wf)
    for k, v in wf.items():
        if v.get("class_type") != H3_HIRES:
            continue
        over = literal(wf, v.get("inputs", {}).get("steps_override", 0))
        if distilled and over == 0:
            out.append(f"{H3_HIRES} [{k}] has steps_override 0 with {distilled[0]} in the model chain: its native 4-step tail is "
                       f"the base model's schedule - the node asks for steps_override with a Turbo model (its own example: 2)")
        elif not distilled and isinstance(over, int) and over > 0:
            out.append(f"{H3_HIRES} [{k}] has steps_override {over} but no Turbo LoRA is in the model chain: without one the "
                       f"node is meant to run its native tail (steps_override 0)")
    if steps is not None and steps <= 10 and not distilled:
        out.append(f"{steps} steps and no distillation LoRA in the workflow: the base model wants about 20 steps - "
                   f"is the Turbo LoRA missing?")
    if steps is not None and steps >= 16 and distilled:
        out.append(f"{steps} steps with {distilled[0]} loaded: a refinement pass runs without the Turbo LoRA")
    if isinstance(cfg, (int, float)) and abs(cfg - 1.0) > 1e-6:
        out.append(f"cfg {cfg}: the open weights are CFG-distilled, keep cfg at 1.0")
    return out


def enlargement_advice(wf: dict, first_pass: tuple | None = None) -> list[str]:
    """The second pass enlarges the first pass far more than this pipeline's own step. `first_pass` = (width, height)
    of the take a kept latent belongs to; without it the canvas on the H3 node counts."""
    canvas = next((literals(wf, v.get("inputs", {})) for v in wf.values() if v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY)), {})
    cw, ch = first_pass or (canvas.get("width"), canvas.get("height"))
    out = []
    for k, v in wf.items():
        if v.get("class_type") != H3_HIRES:
            continue
        lit = literals(wf, v.get("inputs", {}))
        if all(isinstance(x, int) and x > 0 for x in (lit.get("width"), lit.get("height"), cw, ch)):
            grow = max(lit["width"] / cw, lit["height"] / ch)
            if grow > 1.75:                                      # the pipeline's own step is 1344x768 -> 1920x1088 = 1.43
                out.append(f"{H3_HIRES} [{k}] enlarges the first pass {grow:.2f}x ({cw}x{ch} -> "
                           f"{lit['width']}x{lit['height']}); this pipeline's step is 1.43x (1344x768 -> 1920x1088) and a larger one "
                           f"is untested here - a second pass at sigma {lit.get('sigma_start', '?')} keeps the first pass's structure, "
                           f"so expect a softer picture from a preview-size first pass. Make the draft at the draft canvas and "
                           f"refine that, or lower the second-pass size")
    return out


def turned_second_pass(wf: dict, first_pass: tuple | None = None) -> str:
    """A second pass whose target size lies the other way than its first pass - a portrait take into the workflows' own
    landscape 1920x1088. `first_pass` = (width, height) of the take a kept latent belongs to; without it the canvas on
    the H3 node counts. '' when there is nothing to say."""
    canvas = next((literals(wf, v.get("inputs", {})) for v in wf.values() if v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY)), {})
    cw, ch = first_pass or (canvas.get("width"), canvas.get("height"))
    for k, v in wf.items():
        if v.get("class_type") not in (H3_HIRES, "H3LatentUpscaleLBH"):
            continue
        lit = literals(wf, v.get("inputs", {}))
        w, h = lit.get("width"), lit.get("height")
        if all(isinstance(x, int) and x > 0 for x in (w, h, cw, ch)) and (cw - ch) * (w - h) < 0:
            return (f"{v['class_type']} [{k}] is set to {w}x{h} ({'landscape' if w > h else 'portrait'}), the first pass is {cw}x{ch} "
                    f"({'landscape' if cw > ch else 'portrait'}): the second pass would press the picture into a frame of the other "
                    f"shape. Turn the target - add --set {k}.width={h} --set {k}.height={w} - and run the preview again")
    return ""


STILL_SIZES = {(1024, 1024): "bust / face", (1024, 1536): "full body", (2688, 1536): "scene master / nine-grid", (2048, 2048): "prop",
               (1344, 768): "first frame / keyframe on the default canvas", (1536, 864): "first frame on the true 16:9 canvas",
               (864, 480): "first frame of a preview",
               (2048, 1152): "scene master / nine-grid made with Z-Image-Turbo", (1152, 2048): "the same for a 9:16 project",
               (768, 1344): "first frame / keyframe of a 9:16 project", (1536, 2688): "scene master of a 9:16 project"}


def stills_advice(wf: dict) -> list[str]:
    """A still-image workflow (no H3 node) asked for a size this pipeline has no use for: usually a typo, or a first
    frame that is not the video canvas. Never blocks."""
    if any(v.get("class_type") in (H3_REF, H3_I2V, H3_EMPTY) for v in wf.values()):
        return []
    out = []
    for k, v in wf.items():
        cls, lit = str(v.get("class_type", "")), literals(wf, v.get("inputs", {}))
        if not (cls.startswith("Empty") and "Latent" in cls and isinstance(lit.get("width"), int) and isinstance(lit.get("height"), int)):
            continue
        w, h = lit["width"], lit["height"]
        if (w, h) in STILL_SIZES:
            continue
        known = "; ".join(f"{a}x{b} {what}" for (a, b), what in STILL_SIZES.items())
        swapped = f" {h}x{w} is one of them - are width and height swapped?" if (h, w) in STILL_SIZES else ""
        out.append(f"{cls} [{k}] makes a {w}x{h} picture, which is not a size this pipeline uses ({known}).{swapped} "
                   f"A first frame or keyframe has to be exactly the video canvas - the video nodes stretch or crop anything else. "
                   f"Ignore this if the size is what you want")
    return out


LOG_HEADER = ["time", "tag", "seed", "status", "seconds", "workflow", "fingerprint", "output", "overrides", "score", "frames", "pixels", "settings"]


def log_take(path: Path, row: dict) -> None:
    """Append one row; a log written by an older version of this script gets the new columns added."""
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = []
    if path.exists():
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = list(csv.DictReader(fh))
    rows.append(row)
    with open(path, "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.DictWriter(fh, fieldnames=LOG_HEADER, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LOG_HEADER})


def job_steps(wf: dict) -> int:
    """Sampling steps of the first pass as they will run (0 when they cannot be read)."""
    for v in wf.values():
        lit = literals(wf, v.get("inputs", {}))
        if isinstance(lit.get("steps"), int) and ("scheduler" in lit or "sampler_name" in lit or "cfg" in lit):
            return lit["steps"]
    return 0


ESTIMATED: dict = {}                 # the last estimate as numbers, for --plan-json


def estimate(history: list[tuple[float, int, int, int]], frames: int, pixels: int, steps: int, n: int, where: str) -> str:
    """history: (seconds, frames, pixels, steps) of finished takes. Scaled to this job's size when the sizes are
    known; takes made with another step count (the same file with the Turbo switch off) are scaled by the steps."""
    same = [h for h in history if not steps or not h[3] or h[3] == steps]
    by_steps = ""
    if not same:
        others = "/".join(sorted({str(h[3]) for h in history}))
        history = [(sec * steps / st, f, px, steps) for sec, f, px, st in history]
        by_steps = f"; they were {others}-step takes, scaled to {steps} steps - a rough figure"
    else:
        history = same
    scaled = [sec / (f * px) * frames * pixels for sec, f, px, _st in history if f and px and frames and pixels]
    if scaled:
        per = statistics.median(scaled)
        note = f"median of {len(scaled)} finished take(s) {where}, scaled to this job's frame count and canvas{by_steps}"
    else:
        per = statistics.median(h[0] for h in history)
        note = (f"median of {len(history)} finished take(s) {where}; frame count or canvas is not known for both, "
                f"so this is not scaled{by_steps}")
    ESTIMATED.update(seconds_per_take=round(per, 1), basis=note)
    return f"about {per * n / 60:.1f} min at {per:.0f}s per take ({note})"


def exec_seconds(status: dict) -> float | None:
    """Seconds the server spent executing the job, from the time stamps in its history entry (None when absent).
    Unlike the wall clock of this script it does not count time in the queue, the polling interval or a resume."""
    t = {m[0]: m[1].get("timestamp") for m in status.get("messages", [])
         if isinstance(m, list) and len(m) > 1 and isinstance(m[1], dict) and m[1].get("timestamp")}
    end = t.get("execution_success") or t.get("execution_error") or t.get("execution_interrupted")
    if t.get("execution_start") and end and end >= t["execution_start"]:
        return round((end - t["execution_start"]) / 1000.0, 1)
    return None


SEED_KEYS = ("seed", "noise_seed")      # KSampler-style nodes / RandomNoise and SamplerCustom (the official H3 templates use the latter)


def seed_nodes(wf) -> list[tuple[str, str]]:
    """(node id, input name) of every seed the script can set: a literal `seed` / `noise_seed`, or - when that input
    is wired to a Primitive node, as templates often wire it - the primitive's `value`."""
    found = []
    for k, v in wf.items():
        for key in SEED_KEYS:
            val = v.get("inputs", {}).get(key)
            if val is None or isinstance(val, dict):
                continue
            if not isinstance(val, list):
                found.append((k, key))
            elif len(val) == 2:
                src = wf.get(str(val[0]), {})
                if str(src.get("class_type", "")).startswith("Primitive") \
                        and not isinstance(src.get("inputs", {}).get("value", []), (list, dict)):
                    found.append((str(val[0]), "value"))
    return list(dict.fromkeys(found))


def segment_inputs(wf: dict, media: dict) -> str:
    """Hash of what the model is asked to render - the prompt text on the H3 node(s) and the content of every file
    sent along. Two runs with the same seed and the same value here start from the same first pass, whatever else
    the workflow does afterwards (a refine workflow repeats the draft's first pass only if this matches)."""
    prompts = [str(v.get("inputs", {}).get("prompt", "")) for v in wf.values() if v.get("class_type") in (H3_REF, H3_I2V)]
    return take_records.inputs_sha(prompts, media)


def other_version(rec: dict, server_version: str | None, from_latent: bool = False) -> str:
    """A take made on another ComfyUI than the one that answers now (an upgrade in the middle of an episode): the model
    code differs between versions, so a first pass run again from the seed is not certain to be that take; a kept
    latent still is the take, and what follows is done by the new code. '' when either version is unknown."""
    made_on = str(rec.get("comfyui_version") or "")
    if not made_on or not server_version or made_on == str(server_version):
        return ""
    if from_latent:
        return (f". Note: that take was made on ComfyUI {made_on}, this server is {server_version} - the latent is the take; the "
                f"second pass and the decoding are done by the new version's code (look at the result beside the draft)")
    return (f". Note: that take was made on ComfyUI {made_on}, this server is {server_version} - the model code differs between "
            f"versions, so the same seed and settings are not certain to give the same first pass: continue from its kept "
            f"latent (--from-latent) if it has one, else compare this run's picture with that take before building on it")


def same_seed_note(out: Path, dest: Path, seed, inputs_sha: str, first_pass: str = "", refine: bool = True,
                   server_version: str | None = None) -> str:
    """Other finished takes of this seed in the segment's folder (the accepted draft, when this is its refine run):
    say whether this job starts from the same prompt and references, and with the same first-pass settings.
    `refine` = the workflow has a second pass, so the run is meant to repeat a take: a difference is a WARNING.
    A draft workflow run again with the same seed and other settings (20 steps for a camera move, another sampler)
    is meant to give another take: there the difference is only stated.
    A segment can hold several takes of one seed - the same seed with and without a LoRA, with another Turbo file -
    so the run is compared with all of them: one made the same way is the take it repeats, whatever else is there."""
    mine = take_records.comparable_settings({"first_pass": first_pass})
    same, other_settings, other_inputs, old = [], [], [], []          # (folder name, record[, difference])
    for rj in sorted(out.glob(f"*_{seed}/run.json")):
        if rj.parent == dest:
            continue
        try:
            r = json.loads(rj.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if r.get("status") != "success" or r.get("from_latent"):     # a take continued from a kept latent sampled no first pass
            continue
        if not r.get("inputs_sha"):
            old.append((rj.parent, r))
        elif r["inputs_sha"] != inputs_sha:
            other_inputs.append((rj.parent, r))
        else:
            theirs = take_records.comparable_settings(r)
            if r.get("first_pass") and first_pass and mine != theirs:
                gone = [x for x in theirs if x not in mine]
                added = [x for x in mine if x not in theirs]
                other_settings.append((rj.parent, r, f"that take: {'; '.join(gone) or 'nothing more'} | this run: "
                                                     f"{'; '.join(added) or 'nothing more'}"))
            else:
                same.append((rj.parent, r))
    if same:
        folder, r = same[0]
        also = [f.name for f, *_ in other_settings]
        return (f"; same prompt and references as {folder.name}"
                + (" and the same first-pass settings: this repeats that take" if r.get("first_pass") and first_pass
                   else ": with the same first-pass settings this repeats that take")
                + (f" (not {', '.join(also)}, made with other settings from the same seed)" if also else "")
                + other_version(r, server_version))
    if other_settings:
        folder, r, diff = other_settings[0]
        more = "".join(f"; {f.name}: {d}" for f, _, d in other_settings[1:])
        if not refine:
            return (f"; same prompt, references and seed as {folder.name} with other settings ({diff}{more}): this is another "
                    f"take, not a repeat of that one - choose and observe it like a new draft")
        return (f"; WARNING: same prompt and references as {folder.name}, but the first pass is set up differently - "
                f"this run will NOT repeat that take ({diff}{more}). Use the workflow of the same family (h3_..._sage_refine for a "
                f"h3_..._sage draft, the same Turbo switch, the same --anchor and --lora), or continue from its kept latent with --from-latent")
    if old:
        return f"; {old[0][0].name} has the same seed (made by an earlier version of this script: prompt and references cannot be compared)"
    if other_inputs:
        folder = other_inputs[0][0]
        if not refine:                  # a draft made again after its prompt changed: nothing is meant to be repeated
            return f"; {folder.name} has this seed but another prompt or reference set: this is another take"
        return (f"; WARNING: {folder.name} has this seed but was made from a different prompt or reference set - this run will "
                f"NOT repeat that take. If {folder.name} is the accepted draft, submit with the prompt files it was made from "
                f"(build_prompts.py leaves accepted segments alone unless --only names them)" + made_from_hint(folder))
    return ""


def adopt_kept_canvas(wf: dict, folder: Path, h3_node: str | None) -> str:
    """--from-latent: the first pass IS the kept take, so the H3 node is given that take's canvas and length (read
    from its run.json) unless the command sets them itself. References and pinned frames are prepared for the size on
    that node; left at the workflow's default they would reach the second pass at another size than the first pass
    saw - a job that runs to the end and gives a different picture. Returns the line for the preview, '' if nothing
    was changed."""
    try:
        r = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    hits = [k for k, v in wf.items() if v.get("class_type") in (H3_REF, H3_I2V)]
    nid = h3_node or (hits[0] if len(hits) == 1 else None)
    if not nid or nid not in wf:
        return ""
    inputs, explicit, changed = wf[nid]["inputs"], {inp for n, inp, _e in SET_TARGETS if n == nid}, []
    kept = canvas_of(str(r.get("first_pass") or ""))
    if kept and not ({"width", "height"} & explicit) and all(isinstance(inputs.get(k), int) for k in ("width", "height")):
        w, h = (int(x) for x in kept.split("x"))
        if (inputs["width"], inputs["height"]) != (w, h):
            changed.append(f"canvas {inputs['width']}x{inputs['height']} -> {w}x{h}")
            inputs["width"], inputs["height"] = w, h
    frames = r.get("frames")
    if frames and "length" not in explicit and isinstance(inputs.get("length"), int) and inputs["length"] != int(frames):
        changed.append(f"length {inputs['length']} -> {int(frames)} frames")
        inputs["length"] = int(frames)
    ref = re.search(r"ref_image_size (\w+)", str(r.get("first_pass") or ""))       # the size its reference pictures were prepared at
    if ref and "ref_image_size" not in explicit and isinstance(inputs.get("ref_image_size"), str) and inputs["ref_image_size"] != ref.group(1):
        changed.append(f"ref_image_size {inputs['ref_image_size']} -> {ref.group(1)}")
        inputs["ref_image_size"] = ref.group(1)
    if not changed:
        return ""
    return (f"node {nid} set from the kept take's record ({folder.name}): {', '.join(changed)} - the first pass is that take, so the "
            f"node gets the size it was made with (an explicit --set {nid}.width / .height / .length / .ref_image_size is left alone)")


def made_from_hint(folder: Path) -> str:
    """Where the prompt and reference list of a finished take are kept (takes made before they were kept: '')."""
    if (folder / "media.json").is_file() and (folder / "prompt.txt").is_file():
        return f" (what it was made from is kept beside it: --media {folder / 'media.json'} submits with that text and those references)"
    if (folder / "prompt.txt").is_file():
        return f" (the text it was made from is kept in {folder / 'prompt.txt'})"
    return ""


def canvas_of(first_pass: str) -> str:
    """'WxH' of the H3 node in a first-pass signature line ("MiniMaxH3ReferenceToVideo [136]: 1344x768, 124 frames ..."), '' if unreadable."""
    m = re.search(r"(?:^|; )(?:%s) \[[^\]]+\]: (\d+x\d+)," % "|".join(map(re.escape, (H3_REF, H3_I2V, H3_EMPTY))), first_pass or "")
    return m.group(1) if m else ""


def kept_latent_note(folder: Path, inputs_sha: str, frames: int = 0, first_pass: str = "", h3_node: str = "",
                     media_json: str | None = None, server_version: str | None = None) -> str:
    """--from-latent: the latent already is that take. Say so - and say when the job around it is not the one the
    take was made with: other prompt or references (the second pass is steered by them), another canvas on the H3
    node (references and pinned frames are prepared for that size), another length (the latent has the old one)."""
    try:
        r = json.loads((folder / "run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return f"; continues the take in {folder.name}"
    wrong = []
    if r.get("inputs_sha") and r["inputs_sha"] != inputs_sha:
        what = take_records.what_changed(r, Path(media_json), folder) if media_json else []
        own = bool(media_json) and Path(media_json).resolve() == (folder / "media.json").resolve()
        wrong.append("the prompt or references given now differ from the ones it was made with"
                     + (f" ({'; '.join(what)})" if what else "") + " - the second pass would be steered by other text or pictures "
                     "than the first" + ("" if own else made_from_hint(folder)))
    then, now = canvas_of(str(r.get("first_pass") or "")), canvas_of(first_pass)
    if then and now and then != now:
        w, h = then.split("x")
        wrong.append(f"it was sampled on a {then} canvas and the H3 node is now set to {now} - the references (and a pinned frame) "
                     f"are prepared for the size on that node, so the second pass gets them at another size than the first"
                     + (f" (--set {h3_node}.width={w} --set {h3_node}.height={h})" if h3_node else ""))
    if frames and r.get("frames") and int(r["frames"]) != int(frames):
        wrong.append(f"it is {r['frames']} frames long and the H3 node is now set to {frames} - the latent keeps its own length, "
                     f"the conditioning would be built for the other")
    had, has = take_records.extra_loras(r), take_records.extra_loras({"first_pass": first_pass})
    if r.get("first_pass") and first_pass and sorted(had) != sorted(has):
        wrong.append(f"it was sampled with {('--lora ' + ', '.join(had)) if had else 'no --lora'} and this run has "
                     f"{('--lora ' + ', '.join(has)) if has else 'none'} - the second pass would rework it with another model than "
                     f"the one that made it (" + (" ".join(f"--lora {x.replace(' @ ', ':')}" for x in had) if had else "leave --lora out") + ")")
    said = ""                                # stated, not warned about: a second pass with another speed-up setup is a choice
    if r.get("first_pass") and first_pass:
        (u0, l0, r0), (u1, l1, r1) = take_records.model_chain(r), take_records.model_chain({"first_pass": first_pass})
        if u0 and u1 and u0 != u1:
            wrong.append(f"it was sampled on {u0[0]} and this run loads {u1[0]} - the second pass would rework it with other weights")
        if r0 and r1 and r0 != r1:
            wrong.append(f"its reference pictures were prepared with ref_image_size {r0[0]} and the H3 node now has {r1[0]} - the "
                         f"second pass would see them at another size than the first"
                         + (f" (--set {h3_node}.ref_image_size={r0[0]})" if h3_node else ""))
        if sorted(l0) != sorted(l1):
            said = (f". Note: it was sampled with {', '.join(l0) if l0 else 'no speed-up LoRA in the chain (the 20-step way)'} and this "
                    f"second pass runs the model with {', '.join(l1) if l1 else 'none'} - to give the second pass the model as the "
                    f"first pass ran it, set the same Turbo switch"
                    + (" (in the shipped workflows: --set 146.value=false - 105:126.value in h3_fl2va* - together with "
                       "--set 300.steps_override=0)" if not l0 else "")
                    + " or the same LoRA file")
    said += other_version(r, server_version, from_latent=True)
    if wrong:
        return f"; WARNING: continues the take in {folder.name}, but " + "; ".join(wrong) + said
    same = (["same prompt and references"] if r.get("inputs_sha") else []) + (["same canvas"] if then and now else []) \
        + (["same length"] if frames and r.get("frames") else [])           # only what the take's record lets us compare
    return f"; continues the take in {folder.name}" + (f" ({', '.join(same)})" if same else "") + said


def keep_inputs(dest: Path, wf: dict, spec: dict | None, media_json: str | None, h3_node: str = "") -> None:
    """Leave in the take's folder what the take is made from: the prompt exactly as it is sent (prompt.txt; when a
    second H3 node carries other text, prompt_2.txt ...) and a copy of the --media file (media.json, pointing at that
    prompt.txt). prompts/<episode>/<segment>.txt is written again whenever the storyboard changes; these copies stay
    what this take saw: `--media <take folder>/media.json` submits a job with exactly the text and the reference list
    of that take (the reference files themselves are not copied - run.json holds their hashes)."""
    nodes = [k for k, v in wf.items() if v.get("class_type") in (H3_REF, H3_I2V)]
    nodes.sort(key=lambda k: k != h3_node)                           # the node --media fills comes first
    texts = []
    for k in nodes:
        t = wf[k].get("inputs", {}).get("prompt")
        if isinstance(t, str) and t and t not in texts:
            texts.append(t)
    try:
        for i, t in enumerate(texts):
            with open(dest / ("prompt.txt" if i == 0 else f"prompt_{i + 1}.txt"), "w", encoding="utf-8", newline="") as fh:
                fh.write(t)                                          # byte for byte: no CRLF translation
        if spec and texts:
            kept = {k: v for k, v in spec.items() if k not in take_records.FINGERPRINTS}      # a record, not a build to be guarded
            kept.setdefault("copied_from", str(media_json))          # the file the stale checks keep comparing with
            kept["prompt_file"] = "prompt.txt"
            touched = take_records.hand_edited(media_json) if media_json else []
            if touched:
                kept["edited_by_hand"] = touched                     # this take was not made from what the storyboard gave
            (dest / "media.json").write_text(json.dumps(kept, ensure_ascii=False, indent=1), encoding="utf-8")
    except OSError as e:
        print(f"  note: could not keep a copy of the prompt in {dest}: {e}")


def fingerprint(wf: dict, media: dict) -> str:
    blob = json.dumps(wf, sort_keys=True, ensure_ascii=False) + "|" + json.dumps(sorted(media.items()))
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()


# ---- preflight -----------------------------------------------------------------------------------------
def combo_choices(spec):
    """Choices of a combo input in either object_info dialect; None when the input is not a combo."""
    if not isinstance(spec, (list, tuple)) or not spec:
        return None
    if isinstance(spec[0], list):
        return spec[0]
    if spec[0] == "COMBO" and len(spec) > 1 and isinstance(spec[1], dict):
        return spec[1].get("options")
    return None


DYNAMIC_COMBO = "COMFY_DYNAMICCOMBO_V3"


def nested_problems(where: str, name: str, spec, inputs: dict) -> list[str]:
    """A choice that brings further inputs with it (SaveVideo: format -> codec -> encoding -> crf). In the API format
    they are written flat - `format`, `format.codec`, `format.codec.encoding`, `format.codec.encoding.crf` - and the
    server reads only the ones the choices made lead to: anything else under that name is dropped without a word,
    and the job runs with the default (a CRF that was never applied). Asked only about inputs this command line set."""
    out: list[str] = []
    plain = isinstance(spec, (list, tuple)) and spec and (isinstance(spec[0], list) or spec[0] in ("COMBO", "INT", "FLOAT", "STRING", "BOOLEAN"))
    if plain:                                             # an older SaveVideo, or a dot typed into an ordinary input's name
        return [f"{where}: {key} is read by nothing - on this server `{name}` is an ordinary input that brings no further "
                f"inputs with it. ComfyUI drops such an input without a word" for key in inputs if key.startswith(name + ".")]
    seen: dict[str, tuple[object, list[str]]] = {}        # path of a choice -> (what is chosen, the inputs it brings)

    def walk(path: str, sp) -> None:
        if not (isinstance(sp, (list, tuple)) and len(sp) > 1 and sp[0] == DYNAMIC_COMBO and isinstance(sp[1], dict)):
            return
        options = [o for o in sp[1].get("options") or [] if isinstance(o, dict)]
        chosen = inputs.get(path)
        if chosen is None or isinstance(chosen, (list, dict)):
            return
        hit = next((o for o in options if o.get("key") == chosen), None)
        if hit is None:
            seen[path] = (chosen, [])
            out.append(f"{where}: {path} = {chosen!r} is not one of its choices {[o.get('key') for o in options]}")
            return
        below = hit.get("inputs") or {}
        seen[path] = (chosen, [f"{path}.{x}" for kind in ("required", "optional") for x in (below.get(kind) or {})])
        for kind in ("required", "optional"):
            for sub, sub_spec in (below.get(kind) or {}).items():
                if kind == "required" and f"{path}.{sub}" not in inputs:
                    out.append(f"{where}: {path} = {chosen!r} needs the input {path}.{sub} as well - add --set <node>.{path}.{sub}=...")
                walk(f"{path}.{sub}", sub_spec)

    walk(name, spec)
    valid = {name} | {x for _c, names in seen.values() for x in names}
    for key in inputs:
        if not key.startswith(name + ".") or key in valid or not seen:
            continue
        parent = max((x for x in seen if key.startswith(x + ".")), key=len, default=name)
        chosen, offers = seen.get(parent, (inputs.get(parent), []))
        out.append(f"{where}: {key} is read by nothing - {parent} = {chosen!r} brings "
                   + (f"only {', '.join(offers)}" if offers else "no further inputs")
                   + ". ComfyUI drops such an input without a word and runs with the default")
    return out


def h3_node_problems(where: str, cls: str, inputs: dict) -> list[str]:
    """What can be said about one MiniMax H3 node without asking a server: reference keys, labels, frame grid, sizes."""
    errors: list[str] = []
    if cls and "MiniMaxH3" in cls:
        for group, prefix in (("ref_images", "ref_image_"), ("ref_videos", "ref_video_"),
                              ("ref_video_audios", "ref_video_audio_"), ("ref_audios", "ref_audio_")):
            if group in inputs:                       # ComfyUI reads "ref_images.ref_image_0", never a list or an object
                errors.append(f"{where}: `{group}` is written as a {'list' if isinstance(inputs[group], list) else 'nested object'} - "
                              f"ComfyUI only reads flat keys \"{group}.{prefix}0\", \"{group}.{prefix}1\", ... (each a link "
                              f"[\"<node id>\", 0]); other shapes are silently dropped and the references never reach the model")
            keys = sorted((k for k in inputs if k.startswith(group + ".")), key=lambda k: k)
            idx = []
            for k in keys:
                tail = k[len(group) + 1:]
                if not (tail.startswith(prefix) and tail[len(prefix):].isdigit()):
                    errors.append(f"{where}: unexpected key {k!r} (expected {group}.{prefix}<number from 0>)")
                else:
                    idx.append(int(tail[len(prefix):]))
            if idx and sorted(idx) != list(range(len(idx))):
                errors.append(f"{where}: {group} keys must be numbered 0..{len(idx) - 1} without gaps (found {sorted(idx)}) - "
                              f"the order is the <Picture N> / <Audio N> numbering")
        text = inputs.get("prompt")
        if cls == H3_REF and isinstance(text, str):      # does the prompt talk about references that are not wired?
            import re as _re
            for label, group in (("Picture", "ref_images."), ("Audio", "ref_audios."), ("Video", "ref_videos.")):
                used = [int(x) for x in _re.findall(rf"<{label} (\d+)>", text)]
                wired = sum(1 for k in inputs if k.startswith(group))
                if used and max(used) > wired:
                    errors.append(f"{where}: the prompt refers to <{label} {max(used)}> but {wired} reference "
                                  f"{label.lower()}(s) are wired to this node - without them the model invents the look "
                                  f"(use --media <segment>.media.json to wire them in prompt order)")
                elif wired and not used:
                    errors.append(f"{where}: {wired} reference {label.lower()}(s) are wired but the prompt never mentions <{label} N>")
        n = inputs.get("length")
        if isinstance(n, int) and (n - 5) % 17 != 0:
            k = max(0, (n - 5) // 17)
            errors.append(f"{where}: length {n} is not on the 17k+5 frame grid (the values either side are {17 * k + 5} and {17 * (k + 1) + 5})")
        for dim in ("width", "height"):
            v = inputs.get(dim)
            if isinstance(v, int) and v % 32 != 0:
                errors.append(f"{where}: {dim} {v} is not a multiple of 32")
    return errors


NOT_SET = "(not set)"            # placeholder in the shipped workflows for a file that --set has to supply


def unfilled_problems(wf: dict) -> list[str]:
    """What a workflow still lacks before it means anything: a positive prompt that is empty, a picture slot that
    still holds the placeholder. Looked for in the part that will run (the server accepts both without a word)."""
    view = effective(wf)
    pos: set[str] = set()
    neg: set[str] = set()
    for v in view.values():
        cls, inp = str(v.get("class_type", "")), v["inputs"]
        for name, link in inp.items():
            if not (isinstance(link, list) and len(link) == 2):
                continue
            if name == "negative":
                neg |= upstream(view, link)
            elif name == "positive" or (name == "conditioning" and "Guider" in cls):
                pos |= upstream(view, link)
    out = []
    for k, v in view.items():
        cls, lit = str(v.get("class_type", "")), literals(view, v["inputs"])
        where = f"node {k} ({v.get('_meta', {}).get('title') or cls})"
        for name in ("prompt", "text", "tags", "caption"):            # tags / caption: what a music encoder calls its prompt
            if name in v["inputs"] and isinstance(lit.get(name), str) and not lit[name].strip() \
                    and (cls in (H3_REF, H3_I2V) or k in pos) and not (k in neg and k not in pos):
                what = "the prompt" if name in ("prompt", "text") else f"the description of the music (`{name}`)"
                out.append(f"{where}: {what} is empty - give it with "
                           + ("--media <segment>.media.json" if cls in (H3_REF, H3_I2V)
                              else f"--set {k}.{name}=@<text file>" + ("" if name in ("prompt", "text") else f" or --set \"{k}.{name}=<the words>\"")))
            text = lit.get(name) if name in v["inputs"] and isinstance(lit.get(name), str) else ""
            if text.strip() and not re.search(r"\s", text.strip()) and (cls in (H3_REF, H3_I2V) or k in pos) \
                    and (re.search(r"\.(txt|md|json|prompt)$", text.strip(), re.I) or Path(text.strip()).is_file()):
                out.append(f"{where}: the prompt is the text \"{text.strip()}\" - that is a file name, not a prompt. To send the "
                           f"file's content put @ in front: --set {k}.{name}=@{text.strip()}")
        for name in ("image", "audio", "latent"):
            if cls.startswith("Load") and lit.get(name) == NOT_SET:
                out.append(f"{where}: no file given yet - --set {k}.{name}=@<file>")
    return out


def static_problems(wf: dict) -> list[str]:
    """The part of the preflight that needs no server."""
    out = []
    for nid, node in wf.items():
        cls = node.get("class_type")
        out += h3_node_problems(f"node {nid} ({node.get('_meta', {}).get('title') or cls})", cls, node.get("inputs", {}))
    out += unfilled_problems(wf)
    for nid, inp, existed in SET_TARGETS:                       # without a server only the file itself can be asked
        if not existed and "." not in inp:
            has = ", ".join(sorted(k for k in wf[nid]["inputs"] if k != inp)) or "none"
            out.append(f"--set {nid}.{inp}: the node in the workflow file has no input `{inp}` (it has: {has}) - a misspelt name is "
                       f"ignored by ComfyUI in silence. If `{inp}` is a real optional input of this node, run with the server "
                       f"reachable: the check is then made against the node's definition")
    return out


def live_nodes(wf: dict, info: dict) -> set[str] | None:
    """Ids of the output nodes and of everything upstream of them - the part of a workflow ComfyUI validates and
    runs. None when no output node is found (then nothing can be said about what is live)."""
    stack = [k for k, v in wf.items() if (info.get(v.get("class_type")) or {}).get("output_node")]
    if not stack:
        return None
    seen: set[str] = set()
    while stack:
        k = stack.pop()
        if k in seen or k not in wf:
            continue
        seen.add(k)
        for val in wf[k].get("inputs", {}).values():
            if isinstance(val, list) and len(val) == 2 and str(val[0]) in wf:
                stack.append(str(val[0]))
    return seen


def preflight(server: str, wf: dict, media: dict) -> list[str]:
    info = get_json(server, "/object_info")
    if not isinstance(info, dict) or not info:
        return [f"could not read {api_url(server, '/object_info')} - is ComfyUI running?"]
    errors = []
    touched = {(n, inp.split(".")[0]) for n, inp, _existed in SET_TARGETS}
    # ComfyUI wants every node's class to exist, but looks at the inputs only of output nodes and what feeds them:
    # what --media disconnected (a template's own example pictures, the formula that computed the length) is ignored
    live = live_nodes(wf, info)
    if live is None and all(n.get("class_type") in info for n in wf.values()):
        errors.append("the workflow has no output node (SaveVideo, SaveImage, ...): ComfyUI answers \"Prompt has no outputs\"")
    for nid, node in wf.items():
        cls = node.get("class_type")
        title = node.get("_meta", {}).get("title") or cls
        where = f"node {nid} ({title})"
        if cls not in info:
            near = difflib.get_close_matches(cls or "", list(info), n=1)
            errors.append(f"{where}: node class {cls!r} is not installed on this ComfyUI"
                          + (f" (closest: {near[0]})" if near else "") + " - install the custom node pack or upgrade ComfyUI")
            continue
        if live is not None and nid not in live:
            continue
        spec = info[cls].get("input", {})
        req, opt = spec.get("required", {}) or {}, spec.get("optional", {}) or {}
        inputs = node.get("inputs", {})
        for name in req:
            grouped = any(k.startswith(name + ".") for k in inputs)            # "values.a", "format.codec": a group written flat
            growing = isinstance(req[name], (list, tuple)) and req[name] and req[name][0] == "COMFY_AUTOGROW_V3"
            if name not in inputs and not grouped and not growing:
                errors.append(f"{where}: required input {name!r} is missing")
        for name, val in inputs.items():
            if isinstance(val, (list, dict)):             # a link to another node, or a group of links
                continue
            choices = combo_choices(req.get(name) or opt.get(name))
            if choices and isinstance(val, str) and val not in choices and val not in media and val != NOT_SET:   # empty list = filled at run time
                pool = [str(c) for c in choices]
                for fam in ("ref2v", "fl2v"):               # never offer a FL2V file for a missing Ref2V one, or the reverse
                    if fam in val.lower():
                        pool = [c for c in pool if fam in c.lower()]
                near = difflib.get_close_matches(val, pool, n=1, cutoff=0.4)
                errors.append(f"{where}: {name} = {val!r} is not offered by the server"
                              + (f" (closest: {near[0]!r})" if near else f" ({len(choices)} choice(s) available)"))
            elif choices and isinstance(val, (int, float)) and not isinstance(val, bool) and val not in choices:
                same = [c for c in choices if str(c) == str(val)]        # e.g. 22 where the node lists "22"
                errors.append(f"{where}: {name} = {val!r} is not one of the node's choices {list(choices)[:8]}"
                              + (f" - it has to be written as the text {same[0]!r} (in JSON: \"{same[0]}\")" if same else ""))
        for name in list(req) + list(opt):          # only what this command line set: the file is taken as it was exported
            if (nid, name) in touched:
                errors += nested_problems(where, name, req.get(name) or opt.get(name), inputs)
        errors += h3_node_problems(where, cls, inputs)
    for nid, inp, _existed in SET_TARGETS:
        cls = wf.get(nid, {}).get("class_type")
        spec = (info.get(cls) or {}).get("input", {})
        names = set(spec.get("required", {}) or {}) | set(spec.get("optional", {}) or {})
        if names and inp.split(".")[0] not in names:
            near = difflib.get_close_matches(inp, sorted(names), n=1)
            errors.append(f"--set {nid}.{inp}: {cls} has no input `{inp}`" + (f" - did you mean `{near[0]}`?" if near else "")
                          + f" (inputs: {', '.join(sorted(names))}). ComfyUI ignores an unknown input in silence")
    errors += unfilled_problems(wf)
    return errors


def print_system(server: str) -> str | None:
    st = get_json(server, "/system_stats")
    if not isinstance(st, dict):
        return None
    ver = st.get("system", {}).get("comfyui_version")
    devs = ", ".join(f"{d.get('name', '?')}: {d.get('vram_free', 0) / 2**30:.1f} / {d.get('vram_total', 0) / 2**30:.1f} GB free"
                     for d in st.get("devices", []))
    print(f"ComfyUI {ver or '?'} @ {server}  {devs}")
    return ver


# ---- queue / wait / collect ------------------------------------------------------------------------------
def queue(server, wf, client_id):
    try:
        res = json.loads(http(server, "/prompt", json.dumps({"prompt": wf, "client_id": client_id}).encode(),
                              {"Content-Type": "application/json"}))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        try:
            d = json.loads(body)
            msg = d.get("error", {}).get("message") or body[:400]
            for nid, ne in (d.get("node_errors") or {}).items():
                for err in ne.get("errors", []):
                    msg += f"\n  node {nid} ({ne.get('class_type')}): {err.get('message')} {err.get('details', '')}"
        except json.JSONDecodeError:
            msg = body[:800]
        die(f"ComfyUI rejected the workflow (HTTP {e.code}): {msg}")
    if "error" in res:
        die(f"queue rejected: {json.dumps(res, ensure_ascii=False)[:2000]}")
    return res["prompt_id"]


def describe_error(status: dict, wf: dict) -> str:
    """One readable line from a failed job's history status (ComfyUI sends the whole Python traceback)."""
    for m in status.get("messages", []):
        if not (isinstance(m, list) and len(m) > 1 and isinstance(m[1], dict)):
            continue
        if m[0] == "execution_interrupted":
            return "interrupted on the server (Cancel was pressed in ComfyUI, or another client cleared the queue)"
        if m[0] != "execution_error":
            continue
        e = m[1]
        nid = str(e.get("node_id", "?"))
        node = wf.get(nid, {})
        name = node.get("_meta", {}).get("title") or e.get("node_type") or node.get("class_type") or "?"
        kind = str(e.get("exception_type", "")).rsplit(".", 1)[-1]
        text = " ".join(str(e.get("exception_message", "")).split())
        low = (kind + " " + text).lower()
        hint = ""
        if "defaultcpuallocator" in low or "cannot allocate memory" in low:
            hint = " - the machine ran out of system memory (RAM, not video memory): close other programs or make the job smaller"
        elif "out of memory" in low or "outofmemory" in low or "allocation on device" in low:
            hint = (" - the GPU ran out of memory: nothing else should hold video memory, then in this order: a shorter segment, "
                    "fewer or smaller references (ref_image_size match), the pruned int8 weights; see references/pitfalls.md")
        elif "header too small" in low or "deserializing header" in low or "invalid load key" in low or "unexpected eof" in low:
            hint = " - the model file is incomplete or damaged: compare its size with the download page and fetch it again"
        elif "no module named 'sageattention'" in low or "sageattention is not new enough" in low:
            hint = (" - the Sage nodes need the sageattention package (a recent build) in ComfyUI's own Python: "
                    "references/local-stack-and-acceleration.md §0b. Until it is there, use the same workflow without _sage in "
                    "its file name - the same picture, only slower")
        elif "no such file" in low or "not found" in low and "file" in low:
            hint = " - a file the workflow names is not where ComfyUI looks for it"
        return f"node {nid} ({name}): {kind + ': ' if kind else ''}{text[:500]}{hint}"
    return "the server reports an error without details - read the ComfyUI console"


def lookup(server, pid) -> tuple[str, dict | None]:
    """-> ("done", history entry) | ("queued", None) | ("lost", None) | ("unreachable", None)"""
    hist = get_json(server, f"/history/{pid}")
    if hist is None:
        return "unreachable", None
    if pid in hist:
        return "done", hist[pid]
    q = get_json(server, "/queue")
    if q is None:
        return "unreachable", None
    for item in (q.get("queue_running") or []) + (q.get("queue_pending") or []):
        if len(item) > 1 and item[1] == pid:
            return "queued", None
    return "lost", None


def lookup_stable(server, pid) -> tuple[str, dict | None]:
    """A job is 'lost' only when three look-ups in a row find it in neither /history nor /queue: there is a
    short gap between a job leaving the queue and its history entry appearing."""
    state, entry = lookup(server, pid)
    for _ in range(2):
        if state != "lost":
            break
        time.sleep(2)
        state, entry = lookup(server, pid)
    return state, entry


def listening(server: str) -> bool:
    """Is anything accepting connections at the server's address? A ComfyUI that is busy still is - its answer only
    comes late. A refused connection means the program is no longer running."""
    u = urllib.parse.urlparse(server if "//" in server else "http://" + server)
    try:
        with socket.create_connection((u.hostname or "127.0.0.1", u.port or (443 if u.scheme == "https" else 80)), timeout=5):
            return True
    except OSError:
        return False


def wait(server, pid, poll, timeout):
    t0 = time.time()
    misses = gone = 0
    while time.time() - t0 < timeout:
        state, entry = lookup(server, pid)
        if state == "done":
            return entry
        if state == "unreachable" and _is_local(server) and not listening(server):
            gone += 1                                     # not slow: closed. Its queue lived in memory and went with it
            if gone >= 5:
                die(f"ComfyUI at {server} is not running any more (nothing has been listening there for {gone} checks in a "
                    f"row): job {pid} went with it. Start ComfyUI and run the same command again - the take is queued anew", 1)
        else:
            gone = 0
        if state == "lost":
            misses += 1                                   # between "leaves the queue" and "enters history" there is a gap
            if misses >= 3:
                die(f"the server no longer knows job {pid} (restarted?) - run the same command again to resubmit", 1)
        else:
            misses = 0
        time.sleep(poll if state != "lost" else min(poll, 3))
    die(f"timed out after {timeout:.0f}s waiting for {pid}; the job may still be running - "
        f"run the same command again to collect it", 1)


def download(server, entry, out: Path):
    out.mkdir(parents=True, exist_ok=True)
    saved = []
    for node_out in entry.get("outputs", {}).values():
        for key in ("videos", "gifs", "images", "audio", "latents"):     # SaveVideo reports under "images"; SaveLatent under "latents"
            for f in node_out.get(key, []):
                if f.get("type") != "output":
                    continue
                q = urllib.parse.urlencode({"filename": f["filename"], "subfolder": f.get("subfolder", ""), "type": "output"})
                data = http(server, f"/view?{q}", timeout=600)
                dest = out / f["filename"]
                dest.write_bytes(data)
                saved.append(dest)
    return saved


def main_file(files: list[Path]) -> str:
    """Name for the log: the video when a take wrote one (a workflow may also save stills), else the first file."""
    videos = [f for f in files if f.suffix.lower() in (".mp4", ".webm", ".mkv", ".mov")]
    return (videos or files or [Path("")])[0].name


def result_files(run: dict) -> list[str]:
    """The files that make a take a take: what it saved, without the first-pass latent kept beside it (--keep-latent).
    The latent only serves a later second pass; deleted to free the disk, it leaves a take that is still made."""
    files = [str(f) for f in run.get("files") or []]
    return [f for f in files if not f.lower().endswith(".latent")] or files


def latent_gone(dest: Path) -> bool:
    """True when the take's record lists kept latent files that are no longer in the folder."""
    try:
        run = json.loads((dest / "run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    return any(str(f).lower().endswith(".latent") and not Path(f).exists() for f in run.get("files") or [])


def take_state(dest: Path, fp: str) -> str:
    """done | resume | pending | new   (pending: the folder holds the handle of ANOTHER job that was never collected)"""
    run_json, handle = dest / "run.json", dest / "handle.json"
    if run_json.exists():
        try:
            run = json.loads(run_json.read_text(encoding="utf-8"))
            if run.get("fingerprint") == fp and run.get("status") == "success" and run.get("files") \
                    and all(Path(f).exists() for f in result_files(run)):
                return "done"
        except json.JSONDecodeError:
            pass
        return "new"
    if handle.exists():
        try:
            h = json.loads(handle.read_text(encoding="utf-8"))
            if h.get("fingerprint") == fp:
                return "resume"
            if h.get("prompt_id"):       # another job was queued into this folder and its result never fetched
                return "pending"
        except json.JSONDecodeError:
            pass
    return "new"


def earlier_attempt(dest: Path, fp: str) -> str:
    """What happened to an earlier run of exactly this take (same workflow, same inputs), '' when there was none."""
    try:
        run = json.loads((dest / "run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ""
    if run.get("fingerprint") != fp:
        return ""
    if run.get("status") == "success":
        if all(Path(f).exists() for f in result_files(run)):
            return "this take finished before (--force makes it again)"
        return "this take finished before but its files are no longer in the folder"
    why = str(run.get("error") or run.get("status") or "it did not finish")
    return f"the earlier attempt of this take failed ({why[:140]})"


def accepted_in(dest: Path, found: list | None = None) -> str:
    """'<segment> in <storyboard file>' when a storyboard of this project records a file in this take folder as the
    accepted take, else ''. The storyboards are looked for where the project keeps them: episodes/*.json below the
    folder the command runs in. Acceptance is written into the storyboard only, so the take folder itself cannot say.
    `found`, when given, receives the recorded file itself (it may be gone from the disk)."""
    try:
        here = dest.resolve()
    except OSError:
        return ""
    for ep in sorted(Path("episodes").glob("*.json")):
        try:
            raw = json.loads(ep.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for seg in (raw.get("segments") or []) if isinstance(raw, dict) else []:
            if not isinstance(seg, dict) or not str(seg.get("status") or "").startswith("accepted"):
                continue
            rel = Path(str((seg.get("accepted_take") or {}).get("path") or ""))
            if not rel.name:
                continue
            for base in ([Path()] if rel.is_absolute() else [Path.cwd(), ep.resolve().parent.parent]):
                try:
                    if (base / rel).resolve().parent == here:
                        if found is not None:
                            found.append((base / rel).resolve())
                        return f"{seg.get('id', '?')} in {ep.as_posix()}"
                except OSError:
                    continue
    return ""


def used_in_edit(dest: Path) -> str:
    """'<segment> in <edit list>' when an edit list of this project (edit/*.edl.json below the folder the command runs
    in) uses a clip that lies in this take folder, else ''. A second pass is in the film without being the accepted
    take: the storyboard does not name it, the edit list does."""
    try:
        here = dest.resolve()
    except OSError:
        return ""
    for edl in sorted(Path("edit").glob("*.edl.json")):
        try:
            raw = json.loads(edl.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for seg in (raw.get("segments") or []) if isinstance(raw, dict) else []:
            rel = Path(str(seg.get("video") or "")) if isinstance(seg, dict) else Path("")
            if not rel.name:
                continue
            for base in ([Path()] if rel.is_absolute() else [Path.cwd(), edl.resolve().parent]):
                try:
                    if (base / rel).resolve().parent == here and (base / rel).is_file():
                        return f"{seg.get('id', '?')} in {edl.as_posix()}"
                except OSError:
                    continue
    return ""


def holds_earlier_run(dest: Path) -> bool:
    """True when the take folder already has files that a new, different run would push aside."""
    try:
        return dest.is_dir() and any(not p.name.startswith("_prev_") for p in dest.iterdir())
    except OSError:
        return False


def archive_previous(dest: Path) -> None:
    """Keep what an earlier, different run left in this take folder."""
    old = [p for p in dest.iterdir() if not p.name.startswith("_prev_")] if dest.exists() else []
    if not old:
        return
    tag = "unknown"
    for name in ("run.json", "handle.json"):
        try:
            tag = json.loads((dest / name).read_text(encoding="utf-8")).get("fingerprint", tag)[:8]
            break
        except (OSError, json.JSONDecodeError):
            continue
    keep = dest / f"_prev_{tag}"
    n = 1
    while keep.exists():
        n += 1
        keep = dest / f"_prev_{tag}_{n}"
    keep.mkdir(parents=True)
    for p in old:
        p.rename(keep / p.name)


def shell_quote(arg: str) -> str:
    """An argument as it can be typed again: quoted when it holds a space or a character a shell would read."""
    return arg if re.fullmatch(r"[A-Za-z0-9_@%+=:,./\\~-]+", arg) else '"' + arg.replace('"', '\\"') + '"'


def command_again(argv: list[str]) -> str:
    """The command as it can be given again: without the approval of one particular batch (--confirm <id> belongs to
    the preview it was read from; a later run shows its own)."""
    out, skip = [], False
    for x in argv:
        if skip:
            skip = False
        elif x == "--confirm":
            skip = True
        elif not x.startswith("--confirm="):
            out.append(shell_quote(x))
    return " ".join(out)


def finish_take(server: str, pid: str, t0: float, dest: Path, base: dict, entry: dict, wf: dict,
                log: Path | None, log_row: dict | None) -> tuple[dict, list, bool]:
    """Fetch what a finished job made, write the take's record (run.json) and its row in the takes log."""
    status = entry.get("status", {})
    ok = status.get("status_str") != "error"
    files = download(server, entry, dest) if ok else []
    wall = round(time.time() - t0, 1)
    ran_for = exec_seconds(status)
    meta = {"prompt_id": pid, **base, "seconds": ran_for if ran_for is not None else wall, "wall_seconds": wall,
            "status": "success" if ok and files else ("error" if not ok else "no_output"), "files": [str(f) for f in files]}
    if (dest / "prompt.txt").is_file():
        meta["prompt_file"] = "prompt.txt"                  # the text this take was made from, kept beside it
    if not ok:
        meta["error"] = describe_error(status, wf)
    (dest / "run.json").write_text(json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")
    if log and log_row is not None:
        log_take(log, {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "tag": log_row.get("tag", ""), "seed": meta.get("seed"),
                       "status": meta["status"], "seconds": meta["seconds"], "workflow": log_row.get("workflow", ""),
                       "fingerprint": str(meta.get("fingerprint", ""))[:12], "output": main_file(files),
                       "overrides": log_row.get("overrides", ""), "score": "", "frames": log_row.get("frames", ""),
                       "pixels": log_row.get("pixels", ""), "settings": log_row.get("settings", "")})
    return meta, files, ok


def collect(folders: list[str], a) -> int:
    """--collect: finish takes whose job was queued and never fetched, from what their folder holds."""
    rc = 0
    for name in folders:
        dest = Path(name)
        try:
            h = json.loads((dest / "handle.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            print(f"{dest}: no readable handle.json - this folder holds no job queued by this script", file=sys.stderr)
            rc = 1
            continue
        try:
            done = json.loads((dest / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            done = {}
        if done.get("prompt_id") == h.get("prompt_id") and done.get("status") == "success" \
                and all(Path(f).exists() for f in done.get("files") or []):
            print(f"{dest}: already collected ({', '.join(Path(f).name for f in done['files'])})")
            continue
        server, pid = h.get("server") or a.server, h.get("prompt_id")
        base = h.get("record")
        if not isinstance(base, dict):   # queued by an earlier version of this script: rebuild what the folder still tells
            base = {"seed": h.get("seed"), "fingerprint": h.get("fingerprint")}
            kept = dest / "media.json"
            if kept.is_file():
                try:
                    m = json.loads(kept.read_text(encoding="utf-8"))
                    base.update(segment=m.get("segment"), media_json=str(m.get("copied_from") or kept), frames=m.get("frames"),
                                inputs_sha=take_records.media_inputs_sha(kept))
                    if m.get("opens_from"):
                        base["opens_from"] = m["opens_from"]
                except (OSError, json.JSONDecodeError):
                    pass
            print(f"{dest}: queued by an earlier version of this script - the record is rebuilt from the files kept in the folder "
                  f"(workflow and settings are not in it)")
        state, entry = lookup_stable(server, pid)
        if state == "unreachable":
            print(f"{dest}: cannot reach ComfyUI at {server} (the server this job was queued on) - start it and run this again",
                  file=sys.stderr)
            rc = 2
            continue
        if state not in ("done", "queued"):
            (dest / "run.json").write_text(json.dumps({"prompt_id": pid, **base, "status": "lost", "files": [],
                                                       "error": "the server no longer knows this job"}, ensure_ascii=False, indent=1),
                                           encoding="utf-8")
            print(f"{dest}: the server no longer knows job {pid} (it was restarted, or its history was cleared) - nothing to fetch. "
                  f"The take has to be made again" + (f": python {Path(__file__).resolve()} {h['command']}" if h.get("command") else ""))
            rc = 1
            continue
        print(f"{dest}: job {pid} is {'finished' if state == 'done' else 'still on the server - waiting for it'}", flush=True)
        if entry is None:
            entry = wait(server, pid, a.poll, a.timeout)
        try:                             # the script that queued it may have been alive after all and finished the take meanwhile
            done = json.loads((dest / "run.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            done = {}
        if done.get("prompt_id") == pid and done.get("status") == "success" and all(Path(f).exists() for f in done.get("files") or []):
            print(f"  already collected meanwhile by the run that queued it ({', '.join(Path(f).name for f in done['files'])})")
            continue
        meta, files, ok = finish_take(server, pid, float(h.get("queued_at") or time.time()), dest, base, entry, {},
                                      Path(h["log"]) if h.get("log") else None, h.get("log_row"))
        if ok and files:
            print(f"  collected -> {', '.join(f.name for f in files)}" + (f"   (logged in {h['log']})" if h.get("log") else ""))
        else:
            rc = 1
            print("  ERROR: " + str(meta.get("error") or "the job finished but produced no output files"))
    return rc


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("    # 1) "):])
    ap.add_argument("workflow", nargs="?", help="API-format workflow JSON")
    ap.add_argument("--collect", nargs="+", metavar="TAKE_FOLDER",
                    help="fetch the result of a job that was queued earlier and never collected (the script was stopped, the "
                         "conversation was lost): needs only the take folder - the server, the job and what the take is made "
                         "from are in its handle.json. No workflow argument, nothing is queued")
    ap.add_argument("--media", help="<segment>.media.json from build_prompts.py: sets the prompt and the frame count on the H3 node and "
                                    "wires every reference in the order that numbered <Picture N> / <Audio N>")
    ap.add_argument("--h3-node", help="node id of the H3 conditioning node when the workflow has more than one")
    ap.add_argument("--write-workflow", metavar="PATH",
                    help="also write the workflow exactly as it will be queued (after --media / --set, before the seed is set) "
                         "to this file - to see the wiring the script made, or to open it in ComfyUI")
    ap.add_argument("--anchor", action="store_true",
                    help="Ref2VA segments with frame pictures (a first frame, keyframes of later shots): besides wiring them as "
                         "<Picture N>, pin each on the timeline with a MiniMaxH3AddGuide node - the first frame at frame 0 (an exact "
                         "opening, e.g. when continuing from the previous take's last frame), a keyframe at its shot's cut. "
                         "Default: references only")
    ap.add_argument("--keep-latent", action="store_true",
                    help="also save the first pass's latent (two .latent files per take, fetched into the take folder), so that a "
                         "refine run can start from it with --from-latent instead of sampling the first pass again")
    ap.add_argument("--from-latent", metavar="TAKE_FOLDER",
                    help="refine workflows: use the latent kept by that take (made with --keep-latent) as the first pass")
    ap.add_argument("--server", default="http://127.0.0.1:8188")
    ap.add_argument("--set", action="append", default=[], help="node_id.input=value (value may be @file)")
    ap.add_argument("--set-title", action="append", default=[], help='"Node title".input=value')
    ap.add_argument("--lora", action="append", default=[], metavar="FILE[:STRENGTH]",
                    help="one more LoRA on the model, beside whatever the workflow loads already (a style or character LoRA "
                         "next to the speed-up LoRA): the file name as ComfyUI lists it, strength 1.0 unless given - "
                         "--lora h3-realism-people-t2v-i2v-r2v.safetensors:0.5. Repeatable. To swap the speed-up LoRA itself, "
                         "--set its lora_name instead")
    ap.add_argument("--crf", type=float, metavar="N",
                    help="write each take's mp4 with H.264 at this quality (lower = better and larger; 16 for takes that go "
                         "into the cut). Without it ComfyUI 0.37.2 writes at CRF 23, and 0.39.0 and later at 18")
    ap.add_argument("--batch", type=int, default=1, help="number of seeds to queue (抽卡)")
    ap.add_argument("--seed", type=int, help="first seed; default keeps the workflow's seed")
    ap.add_argument("--out", help="folder for the takes; default with --media: takes/<name of the prompts folder>/<segment>")
    ap.add_argument("--tag", help="prefix of each take's folder; default with --media: the segment id (plus `_refine` when the "
                                  "workflow has a second pass, so a refine never lands in the draft's folder), else `take`")
    ap.add_argument("--poll", type=float, default=20.0,
                    help="seconds between status polls (polling mid-sample stalls the sampler 18-43 s, keep >= 20)")
    ap.add_argument("--timeout", type=float, default=7200.0, help="seconds to wait for one take")
    ap.add_argument("--free-every", type=int, default=0, help="POST /api/free (unload models, free memory) after every N runs; 0 = never")
    ap.add_argument("--no-preflight", action="store_true")
    ap.add_argument("--preflight-only", action="store_true")
    ap.add_argument("--dry-run", action="store_true", help="print the batch (what is new / resumable / already done) and stop")
    ap.add_argument("--plan-json", metavar="FILE",
                    help="also write the preview to this file, for a program to read (queue_episode.py does): the batch id, and "
                         "per take its seed, folder, state, the note printed for it, whether another run in its folder would "
                         "give way, and the id that confirms that take alone")
    ap.add_argument("--confirm", help="run only if the batch id printed by --dry-run is still this one")
    ap.add_argument("--force", action="store_true", help="run takes again even when an identical finished take exists")
    ap.add_argument("--log", help="append one row per take to this CSV (e.g. logs/takes.csv)")
    a = ap.parse_args()

    if a.collect:                        # needs no workflow; a folder typed before the option counts as one more to collect
        first = [a.workflow] if a.workflow and Path(a.workflow).is_dir() else []
        if a.workflow and not first:
            print(f"note: --collect needs no workflow file - {a.workflow} is not used")
        sys.exit(collect(first + a.collect, a))
    if not a.workflow:
        die("give the workflow file to run (or --collect <take folder> to fetch a job queued earlier)")
    wf = json.loads(Path(a.workflow).read_text(encoding="utf-8"))
    if "nodes" in wf and "links" in wf:
        die("this is a UI workflow; export with 'Export (API)' instead")
    offline = a.dry_run
    media: dict[str, str] = {}
    wiring: list[str] = []
    ratio = None
    if a.media:
        try:
            meta_in = json.loads(Path(a.media).read_text(encoding="utf-8-sig"))
        except (OSError, json.JSONDecodeError) as e:
            die(f"cannot read {a.media}: {e}")
        ratio = meta_in.get("ratio")
        beside = Path(a.media).parent
        if not a.out:
            if (beside / "run.json").exists() or (beside / "handle.json").exists():      # a take's own copy: file next to that take
                a.out = str(beside.parent)
            else:
                a.out = str(Path("takes") / Path(a.media).resolve().parent.name / str(meta_in.get("segment", "segment")))
        if not a.tag:                    # a second-pass workflow files its takes beside the drafts, never over them
            refine = any(str(v.get("class_type", "")).startswith(SECOND_PASS[:4]) for v in wf.values() if isinstance(v, dict))
            a.tag = str(meta_in.get("segment", "take")) + ("_refine" if refine else "")
            # ... and beside the take it works on: the second pass of s01_b_1003 is s01_b_refine_1003, not s01_refine_1003,
            # where the second pass of s01_1003 (the take made before the segment was drawn again) may already be
            took = Path(a.from_latent).name if a.from_latent else beside.name if (beside / "run.json").exists() else ""
            own = re.sub(r"_\d+$", "", took)
            if refine and own and own != str(meta_in.get("segment")) and own.startswith(str(meta_in.get("segment", "")) + "_") \
                    and not own.endswith("_refine"):
                a.tag = own + "_refine"
    if not a.out:
        die("--out is required when there is no --media to derive it from")
    a.tag = a.tag or "take"
    try:
        if a.media:
            wiring = apply_media(wf, Path(a.media), a.server, media, do_upload=not offline, node_id=a.h3_node, anchor=a.anchor)
        apply_sets(wf, a.set, a.server, media, do_upload=not offline)
        apply_sets(wf, a.set_title, a.server, media, do_upload=not offline, by_title=True)
        wiring += add_loras(wf, a.lora)
        wiring += save_quality(wf, a.crf)
        if a.from_latent:                            # before the frame pictures are compared with the canvas
            line = adopt_kept_canvas(wf, Path(a.from_latent), a.h3_node)
            if line:
                wiring.append(line)
        for at, role, path, nid, what in sorted(PENDING_FITS, key=lambda x: x[0], reverse=True):     # against the canvas as it will run
            line = frame_fit(role, path, literals(wf, wf[nid]["inputs"]), what)
            if line:
                wiring.insert(at, line)
        inputs_sha = segment_inputs(wf, media)       # prompt and references - before a kept latent joins the uploads
        if a.from_latent:
            wiring.append(from_latent(wf, Path(a.from_latent), a.server, media, do_upload=not offline))
        if a.keep_latent:
            wiring.append(keep_latent(wf))
    except urllib.error.URLError as e:
        die(f"cannot reach ComfyUI at {a.server}: {e.reason}")
    snodes = seed_nodes(wf)
    if (a.batch > 1 or a.seed is not None) and not snodes:
        die("--batch / --seed need a `seed` or `noise_seed` input the script can set (a number on KSampler, RandomNoise, "
            "SamplerCustom ..., or a Primitive node wired to it); in this workflow the seed is computed by another node - "
            "replace that with a plain number and export again")
    if a.seed is None and a.from_latent:             # continue under the seed of the take the latent belongs to
        try:
            kept_seed = json.loads((Path(a.from_latent) / "run.json").read_text(encoding="utf-8")).get("seed")
            a.seed = int(kept_seed) if kept_seed is not None and snodes else None
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    base_seed = a.seed if a.seed is not None else (wf[snodes[0][0]]["inputs"][snodes[0][1]] if snodes else 0)
    if a.write_workflow:                 # exactly what the first take submits: wiring, overrides and its seed
        first = json.loads(json.dumps(wf))
        for n, key in snodes:
            first[n]["inputs"][key] = base_seed
        Path(a.write_workflow).parent.mkdir(parents=True, exist_ok=True)
        Path(a.write_workflow).write_text(json.dumps(first, ensure_ascii=False, indent=1), encoding="utf-8")

    version = print_system(a.server)
    if version is None and not offline:
        die(f"cannot reach ComfyUI at {a.server}")
    if not a.no_preflight and version is None:           # a dry run without a server: only what needs no server
        problems = static_problems(wf)
        if problems:
            print("PREFLIGHT FAILED (the part that needs no server):\n  " + "\n  ".join(problems), file=sys.stderr)
            sys.exit(2)
        print(f"preflight: ComfyUI at {a.server} does not answer - only the checks that need no server were run (frame grid, "
              "sizes, reference keys, labels); node classes and model / LoRA file names are checked when it is reachable")
    if not a.no_preflight and version is not None:
        problems = preflight(a.server, wf, media)
        if problems:
            print("PREFLIGHT FAILED - nothing was queued:\n  " + "\n  ".join(problems)
                  + "\n(the check compares the workflow with what this server reports; if you are sure the workflow is "
                    "right, re-run with --no-preflight)", file=sys.stderr)
            sys.exit(2)
        print(f"preflight ok: {len(wf)} node(s)")
    if a.preflight_only:
        return

    out = Path(a.out)
    extra = [f"--lora {x}" for x in a.lora] + ([f"--crf {a.crf:g}"] if a.crf is not None else [])     # as typed, for the records
    plan = []
    for i in range(a.batch):
        seed = base_seed + i
        for n, key in snodes:
            wf[n]["inputs"][key] = seed
        fp = fingerprint(wf, media)
        dest = out / f"{a.tag}_{seed}"
        state = "new" if a.force else take_state(dest, fp)
        plan.append({"seed": seed, "fp": fp, "dest": dest, "state": state})
    # What a confirmation is given for: what each take is made from (its fingerprint), the folder it goes to, and whether
    # something gives way to it there - another run's files moved into _prev_, or a finished take made again by --force.
    # (Not the state as such: a confirmed batch that was interrupted is collected by the same command, same id.)
    for p in plan:
        tried = earlier_attempt(p["dest"], p["fp"]) if p["state"] == "new" else ""
        over = p["state"] == "new" and holds_earlier_run(p["dest"]) and not tried
        again = bool(a.force) and take_state(p["dest"], p["fp"]) == "done"
        gone = "no longer in the folder" in tried        # it was finished when a preview last showed it: now it would run
        p["lands"] = f"{p['fp']}>{p['dest'].resolve()}" + (">over" if over else "") + (">again" if again else "") \
            + (">gone" if gone else "")
        p["over"] = over
    batch_id = hashlib.sha256("|".join(p["lands"] for p in plan).encode()).hexdigest()[:12]
    view = effective(wf)                 # what will really run: switches followed, unused branches left out
    h3_id = a.h3_node or next((k for k, v in view.items() if v.get("class_type") in (H3_REF, H3_I2V)), "")
    frames, pixels = job_size(view)
    steps = job_steps(view)
    past = []
    for rj in out.glob("*/run.json"):
        try:
            r = json.loads(rj.read_text(encoding="utf-8"))
            if r.get("status") == "success" and r.get("seconds") and Path(str(r.get("workflow") or "")).name == Path(a.workflow).name:
                past.append((float(r["seconds"]), int(r.get("frames") or 0), int(r.get("pixels") or 0), int(r.get("steps") or 0)))
        except (OSError, json.JSONDecodeError, ValueError):
            pass
    todo = [p for p in plan if p["state"] not in ("done", "pending")]
    where = "of this workflow in this folder"
    if not past and todo and a.log and Path(a.log).exists():               # no history here: look in the takes log
        try:
            with open(a.log, newline="", encoding="utf-8-sig") as fh:
                past = [(float(r["seconds"]), int(r.get("frames") or 0), int(r.get("pixels") or 0),
                         int((re.search(r"(\d+) steps", r.get("settings") or "") or [0, 0])[1]))
                        for r in csv.DictReader(fh)
                        if r.get("workflow") == Path(a.workflow).name and r.get("status") == "success" and r.get("seconds")]
            where = f"of this workflow in {a.log}"
        except (OSError, ValueError, KeyError):
            past = []
    if not past and todo:                      # nothing here: the other segments of the episode, then the other folders under takes/
        import itertools
        for base, pattern in ((out.parent, "*/*/run.json"), (out.parent.parent, "*/*/run.json"), (out.parent.parent, "*/*/*/run.json")):
            for rj in itertools.islice(base.glob(pattern), 600):
                try:
                    r = json.loads(rj.read_text(encoding="utf-8"))
                    if r.get("status") == "success" and r.get("seconds") and Path(str(r.get("workflow") or "")).name == Path(a.workflow).name:
                        past.append((float(r["seconds"]), int(r.get("frames") or 0), int(r.get("pixels") or 0), int(r.get("steps") or 0)))
                except (OSError, json.JSONDecodeError, ValueError):
                    pass
            if past:
                where = f"of this workflow under {base}"
                break
    if not todo:
        est = "nothing to do"
    elif past:
        est = estimate(past, frames, pixels, steps, len(todo), where)
    else:
        est = "no finished take to estimate the time from yet"
    for line in wiring:
        print("  " + line)
    for line in switch_notes(wf) + settings_summary(view):
        print("  " + line)
    notes = advice(view, ratio) + stills_advice(view)
    if a.from_latent:                    # the first pass is the kept take, whatever the H3 node is set to now
        try:
            kept = canvas_of(str(json.loads((Path(a.from_latent) / "run.json").read_text(encoding="utf-8")).get("first_pass") or ""))
        except (OSError, json.JSONDecodeError):
            kept = ""
        if kept:
            notes = [n for n in notes if "enlarges the first pass" not in n] \
                + enlargement_advice(view, tuple(int(x) for x in kept.split("x")))
    turned = turned_second_pass(view, tuple(int(x) for x in kept.split("x")) if a.from_latent and kept else None)
    if turned:
        die(f"nothing queued: {turned}")
    for line in notes:
        print("  advice: " + line)
    print(f"  output folder: {out}")
    print(f"batch {batch_id}: {len(plan)} take(s) -> {len(todo)} to run; {est}")
    warned = 0
    two_pass = any(str(v.get("class_type", "")).startswith(SECOND_PASS[:4]) for v in view.values())
    for p in plan:
        note = {"done": "already finished with identical inputs - skipped"
                        + ("; its kept latent is no longer in the folder (deleted?): the clip stands, and a second pass of it now "
                           "starts from the seed (the refine workflow with --seed, references/quality-pipeline.md section 2) "
                           "instead of --from-latent" if p["state"] == "done" and latent_gone(p["dest"]) else ""),
                "resume": "was queued before - will be collected, not resubmitted",
                "new": "will be queued",
                "pending": "NOT queued: a job queued into this folder earlier (other settings or inputs than this command) was never "
                           "collected - it may still be running, or be finished on the server. Fetch it first: "
                           f"python {Path(__file__).resolve()} --collect {p['dest']}  - then look at this preview again"}[p["state"]]
        if p["state"] == "resume" and version is not None:      # the server answers: does it still have that job?
            try:
                known, _entry = lookup_stable(a.server, json.loads((p["dest"] / "handle.json").read_text(encoding="utf-8"))["prompt_id"])
            except (OSError, KeyError, json.JSONDecodeError):
                known = "?"
            if known not in ("done", "queued", "unreachable", "?"):
                note = ("was queued before, but the server no longer knows that job (ComfyUI was restarted, or its history was "
                        "cleared): it will be queued again - a full new run")
        if p["state"] == "new" and holds_earlier_run(p["dest"]):
            before = earlier_attempt(p["dest"], p["fp"])
            recorded: list = []
            chosen = accepted_in(p["dest"], recorded)
            clip_there = chosen and recorded and recorded[0].is_file()       # the accepted clip itself, not a copy beside it
            if before and chosen and clip_there:          # --force on the take the film is made of
                note += (f"; WARNING: this folder holds the ACCEPTED take of {chosen}, and {before.split(' (')[0]}: made again, its "
                         f"files move into _prev_... inside the folder and the storyboard records a clip that is no longer where it "
                         f"says (the new file is not the same file, even from the same seed). Give this run its own --tag "
                         f"(e.g. --tag {free_tag(out, a.tag, p['seed'], two_pass)})")
            elif before and chosen:                       # the accepted clip itself is gone: this is how it comes back
                note += (f"; {before} - it runs again, the old record moves into _prev_... inside the folder. This was the ACCEPTED "
                         f"take of {chosen}: the new clip comes from the same inputs but is another file - look at it and accept "
                         f"it again (observe_take.py)")
            elif before:                                  # the same take, tried before
                note += f"; {before} - it runs again, the old record moves into _prev_... inside the folder"
            else:
                in_film = "" if chosen else used_in_edit(p["dest"])
                if chosen:                                # the storyboard, the edit and the next segment rest on that file
                    note += (f"; WARNING: this folder holds the ACCEPTED take of {chosen} (another workflow or other inputs than "
                             f"this run) - its files would be moved into _prev_... inside the folder, and the storyboard would "
                             f"record a clip that is no longer where it says. Give this run its own --tag "
                             f"(e.g. --tag {free_tag(out, a.tag, p['seed'], two_pass)})")
                elif in_film:                             # a second pass the film is cut from: the edit list names this file
                    note += (f"; WARNING: this folder holds the clip the film uses for {in_film} (another workflow or other inputs "
                             f"than this run) - its files would be moved into _prev_... inside the folder, and the edit list "
                             f"would name a clip that is no longer there. Give this run its own --tag "
                             f"(e.g. --tag {free_tag(out, a.tag, p['seed'], two_pass)}), compare the two, then --pick the one "
                             f"you keep")
                else:
                    note += ("; this folder already holds an earlier run (another workflow or other inputs) - its files will be "
                             "moved into _prev_... inside it. To keep both side by side, give this run its own --tag "
                             f"(e.g. --tag {free_tag(out, a.tag, p['seed'], two_pass)})")
        if p["state"] == "new" and not holds_earlier_run(p["dest"]):
            was = accepted_in(p["dest"])                  # the folder itself is gone (deleted to free the disk?)
            if was:
                note += (f"; this folder was the ACCEPTED take of {was} and is no longer on disk: the run brings back a clip from "
                         f"the same seed, but another file than the one the storyboard records - look at it and accept it again "
                         f"(observe_take.py) before anything is built on it")
        if p["state"] == "pending":
            pass
        elif p["state"] != "done" and a.from_latent:
            note += kept_latent_note(Path(a.from_latent), inputs_sha, frames, first_pass_signature(view), h3_id, a.media, version)
        elif p["state"] != "done":
            note += same_seed_note(out, p["dest"], p["seed"], inputs_sha, first_pass_signature(view), refine=two_pass,
                                   server_version=version)
        print(f"  seed {p['seed']:<12} {p['dest']}  [{p['state']}] {note}")
        p["note"] = note
        warned += "WARNING:" in note and p["state"] != "done"
        if "WARNING:" in note:           # goes into the take's record: what is made in spite of it stays marked
            p["warning"] = note.split("WARNING:", 1)[1].strip()
    if not snodes:
        print("  note: this workflow has no `seed` / `noise_seed` the script can read (none at all, or one computed by another node): "
              "the take is filed as seed 0 - with a plain number on the seed input, takes are filed by seed")
    if a.plan_json:                      # a take run alone (--seed <its seed> --batch 1) has the id given as its `confirm`
        Path(a.plan_json).parent.mkdir(parents=True, exist_ok=True)
        Path(a.plan_json).write_text(json.dumps({
            "batch_id": batch_id, "workflow": str(a.workflow), "out": out.as_posix(), "tag": a.tag, "frames": frames,
            "pixels": pixels, "steps": steps, "second_pass": two_pass, "server_answers": version is not None,
            "seconds_per_take": ESTIMATED.get("seconds_per_take") if todo else None, "estimate_basis": ESTIMATED.get("basis", ""),
            "takes": [{"seed": p["seed"], "folder": p["dest"].as_posix(), "state": p["state"], "warning": p.get("warning", ""),
                       "fingerprint": p["fp"],
                       "replaces_another_run": bool(p.get("over")), "note": p.get("note", ""),
                       "confirm": hashlib.sha256(p["lands"].encode()).hexdigest()[:12]} for p in plan]},
            ensure_ascii=False, indent=1), encoding="utf-8")
    if warned:
        print(f"  !! {warned} take(s) above carry a WARNING: read that line and change the command as it says (the new preview "
              f"gets a new batch id) - confirm this one only if what the warning describes is what you want")
    waiting = [p for p in plan if p["state"] == "pending"]
    if waiting:
        print(f"  !! {len(waiting)} take folder(s) above hold a job that was never collected: nothing is queued over them. Collect "
              f"(--collect <take folder>), then run this preview again - the collected take may be the one you were about to make")
        if not a.dry_run:
            sys.exit(2)
    if a.dry_run:
        print("nothing queued (--dry-run). " + ("Collect the job(s) named above first, then preview again" if waiting else
              f"To run exactly this batch: add --confirm {batch_id}" + (" (see the WARNING above first)" if warned else "")))
        return
    if a.confirm and a.confirm != batch_id:
        print(f"the batch is now {batch_id}, not the confirmed {a.confirm}: what would be made, or where it would go, is no longer "
              f"what was approved (prompt, references, settings, seed, the take folder - --out / --tag -, or what that folder "
              f"already holds) - show the new --dry-run and confirm again", file=sys.stderr)
        sys.exit(2)

    client = uuid.uuid4().hex
    rc, ran = 0, 0
    try:
        for i, p in enumerate(plan):
            if p["state"] == "done":
                continue
            seed, fp, dest = p["seed"], p["fp"], p["dest"]
            for n, key in snodes:
                wf[n]["inputs"][key] = seed
            pid, t0, entry = None, time.time(), None
            if p["state"] == "resume":
                h = json.loads((dest / "handle.json").read_text(encoding="utf-8"))
                state, entry = lookup_stable(a.server, h["prompt_id"])
                if state in ("done", "queued"):
                    pid, t0 = h["prompt_id"], float(h.get("queued_at", t0))
                    print(f"[{i + 1}/{len(plan)}] seed={seed}: job {pid} is {'finished' if state == 'done' else 'still on the server'} - collecting",
                          flush=True)
                elif state == "unreachable":
                    die(f"cannot reach ComfyUI at {a.server}")
                else:
                    print(f"[{i + 1}/{len(plan)}] seed={seed}: the server no longer knows job {h['prompt_id']} - resubmitting", flush=True)
            # what the take is made from is known before it runs: it goes into the handle too, so that the result can be
            # collected later from the take folder alone (--collect) and still get its full record
            base = {"seed": seed, "fingerprint": fp, "steps": steps, "workflow": str(a.workflow), "comfyui_version": version,
                    "overrides": a.set + a.set_title + extra, "media_sha256": media, "inputs_sha": inputs_sha, "frames": frames, "pixels": pixels,
                    "first_pass": first_pass_signature(view)}
            if any(str(v.get("class_type", "")).startswith(SECOND_PASS[:4]) for v in view.values()):
                base["second_pass"] = True                  # a refine: enlarged and sampled again after the first pass
            if a.from_latent:
                base["from_latent"] = str(a.from_latent)    # no first pass of its own: it continues that take
            if p.get("warning"):
                base["warnings"] = [p["warning"]]           # the preview warned and the batch was confirmed anyway
            if a.media:                 # which segment and which prompt build this take belongs to (observe_take.py checks them)
                base["segment"] = meta_in.get("segment")
                base["media_json"] = str(meta_in.get("copied_from") or a.media)
                if meta_in.get("opens_from"):
                    base["opens_from"] = meta_in["opens_from"]
            log_row = {"tag": a.tag, "workflow": Path(a.workflow).name, "overrides": " ".join(a.set + a.set_title + extra),
                       "frames": frames, "pixels": pixels, "settings": "; ".join(settings_summary(view))} if a.log else None
            if pid is None:
                archive_previous(dest)
                dest.mkdir(parents=True, exist_ok=True)
                pid = queue(a.server, wf, client)
                (dest / "handle.json").write_text(json.dumps(
                    {"prompt_id": pid, "fingerprint": fp, "seed": seed, "queued_at": t0, "server": a.server,
                     "command": command_again(sys.argv[1:]), "log": a.log, "log_row": log_row, "record": base},
                    ensure_ascii=False, indent=1), encoding="utf-8")
                keep_inputs(dest, wf, meta_in if a.media else None, a.media, h3_id)
                print(f"[{i + 1}/{len(plan)}] queued {pid} seed={seed}", flush=True)
            if entry is None:
                entry = wait(a.server, pid, a.poll, a.timeout)
            meta, files, ok = finish_take(a.server, pid, t0, dest, base, entry, wf, Path(a.log) if a.log else None, log_row)
            ran += 1
            if a.free_every and ran % a.free_every == 0:
                try:
                    http(a.server, "/free", json.dumps({"unload_models": True, "free_memory": True}).encode(),
                         {"Content-Type": "application/json"})
                    print("  /free sent")
                except Exception as e:  # noqa: BLE001
                    print("  /free failed:", e)
            if not ok:
                rc = 1
                print("  ERROR:", meta["error"])
            elif not files:
                rc = 1
                print("  finished but produced no output files - does the workflow end in a Save node?")
            else:
                waited = meta["wall_seconds"] - meta["seconds"]
                print(f"  done in {meta['seconds']}s" + (f" (plus {waited:.0f}s queued or waiting for the next poll)" if waited >= 30 else "")
                      + f" -> {', '.join(f.name for f in files)}")
    except KeyboardInterrupt:
        print("\ninterrupted: jobs already queued keep running on the server; run the same command again to collect them "
              "(or, from the take folder alone: --collect <take folder>)", file=sys.stderr)
        sys.exit(130)
    sys.exit(rc)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
