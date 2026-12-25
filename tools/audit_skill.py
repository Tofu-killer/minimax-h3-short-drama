#!/usr/bin/env python3
"""Regression audit of the skill in skills/minimax-h3-comfyui-short-drama. Needs python3 and ffmpeg only.

    python3 tools/audit_skill.py            # everything
    python3 tools/audit_skill.py --fast     # without the skill's own selfcheck and the package round trip

What it checks - each is something that went wrong at least once while the skill was written:
  1. every script parses; every script answers --help with exit code 0
  2. the files SKILL.md and the references name exist in the skill
  3. every --option the documents write after a script's name is an option of that script
     (options of other programs - ComfyUI, ffmpeg, pip ... - are listed in EXTERNAL below)
  4. every `--set <node>.<input>=` a document shows names a node and an input of a shipped workflow
  5. `§N` references between documents point at a heading that exists
  6. models.json: every model file a shipped workflow loads is in the list, and the other way round
  7. no __pycache__, no absolute path of the author's machine, no placeholder left in the documents
  8. scripts/selfcheck.py passes
  9. the packaged .skill unpacks into a folder with spaces and Chinese characters in its name, and its
     selfcheck passes there (needs the skill-creator's package_skill.py; skipped when it is not installed)

Lives in the repository on purpose: an earlier copy was kept in a scratch folder and was lost with it.
"""
from __future__ import annotations

import argparse
import ast
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parent.parent
SKILL = REPO / "skills" / "minimax-h3-comfyui-short-drama"
SCRIPTS = SKILL / "scripts"
FLOWS = SKILL / "assets" / "workflows"
ENV = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTHONUTF8="1")

# options that belong to other programs and are written in the documents next to (or instead of) one of our scripts
EXTERNAL = {
    # ComfyUI start-up flags
    "--use-ck-attention", "--disable-dynamic-vram", "--highvram", "--gpu-only", "--lowvram", "--novram", "--cpu", "--listen", "--port",
    "--disable-auto-launch", "--base-directory", "--fast", "--preview-method", "--windows-standalone-build", "--use-sage-attention",
    "--reserve-vram", "--cache-none", "--disable-pinned-memory", "--async-offload", "--disable-smart-memory", "--normalvram",
    "--use-flash-attention", "--use-pytorch-cross-attention", "--use-split-cross-attention", "--force-fp16", "--fp8_e4m3fn-unet",
    "--cache-lru", "--cache-classic", "--cache-ram", "--disable-async-offload", "--front-end-version", "--enable-manager",
    "--output-directory", "--input-directory", "--user-directory", "--extra-model-paths-config", "--verbose", "--dont-print-server",
    "--disable-xformers", "--use-quad-cross-attention", "--mmap-torch-files", "--disable-mmap", "--supports-fp8-compute",
    "--vram-headroom",
    # nvidia-smi
    "--query-gpu",
    # pip / uv / git / npx / huggingface / other tools
    "--skill", "--index-url", "--extra-index-url", "--local-dir", "--depth", "--filter", "--upgrade", "--no-deps", "--pre", "--target",
    "--model_filename", "--output_dir", "--output_format", "--include", "--exclude", "--resume-download", "--no-cache-dir",
    "--break-system-packages", "--user", "--version", "--help", "--recursive", "--branch", "--single-branch", "--force-reinstall",
    "--length-adjust", "--diffusion-steps", "--inference-cfg-rate", "--f0-condition", "--auto-f0-adjust", "--semi-tone-shift",
    "--source", "--target-audio", "--output", "--checkpoint", "--config", "--device", "--fp16", "--reference", "--compile",
    "--no-audio", "--still", "--tts", "--format",
    # LatentSync, HunyuanVideo-Foley, FlashVSR, reshot, whisper, a third-party patcher: named in the documents as what NOT our scripts take
    "--guidance_scale", "--inference_steps", "--enable_offload", "--disable-fast-disk", "--revert", "--word-timestamps",
    "--frame_chunk_size", "--keep_models_on_cpu", "--tile_overlap", "--tile_size", "--control",
}
# documents that are read by people and agents (prompts for agents included)
def documents() -> list[Path]:
    out = [SKILL / "SKILL.md"] + sorted((SKILL / "references").glob("*.md")) + sorted((SKILL / "assets").glob("*.md"))
    out += sorted((SKILL / "assets" / "agent-prompts").glob("*.md")) + [FLOWS / "README.md"]
    return [p for p in out if p.exists()]


RESULTS: list[tuple[str, bool, list[str]]] = []


def record(name: str, problems: list[str], note: str = "") -> None:
    RESULTS.append((name, not problems, problems))
    print(("ok   " if not problems else "FAIL ") + name + (f" - {note}" if note and not problems else ""), flush=True)
    for p in problems[:40]:
        print("       " + p)
    if len(problems) > 40:
        print(f"       ... and {len(problems) - 40} more")


def script_options() -> dict[str, set[str]]:
    """{script file name: the --options its argparse declares}"""
    out: dict[str, set[str]] = {}
    for f in sorted(SCRIPTS.glob("*.py")) + sorted((SCRIPTS / "h3lib").glob("*.py")):      # h3lib/catalog.py has a command line too
        text = f.read_text(encoding="utf-8")
        opts = set(re.findall(r"""add_argument\(\s*(?:["']-\w["']\s*,\s*)?["'](--[A-Za-z0-9][A-Za-z0-9_-]*)["']""", text))
        opts |= set(re.findall(r"""["'](--[A-Za-z0-9][A-Za-z0-9_-]*)["']\s*,\s*(?:action|help|type|default|nargs|metavar|choices|required)=""", text))
        out[f.name] = opts
    return out


def check_scripts() -> None:
    bad = []
    files = sorted(SCRIPTS.rglob("*.py"))
    for f in files:
        try:
            ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        except SyntaxError as e:
            bad.append(f"{f.relative_to(SKILL)}:{e.lineno}: {e.msg}")
    record(f"syntax of {len(files)} python files", bad)
    bad = []
    tops = sorted(SCRIPTS.glob("*.py"))
    for f in tops:
        r = subprocess.run([sys.executable, str(f), "--help"], capture_output=True, text=True, env=ENV, timeout=120)
        if r.returncode != 0 or "usage" not in (r.stdout + r.stderr).lower():
            bad.append(f"{f.name} --help: rc {r.returncode}: {(r.stderr.strip() or r.stdout.strip())[-160:]}")
    record(f"--help of {len(tops)} scripts", bad)
    # The self-check is one long main(): a block that reuses the name of the parsed options ("for seg, (a, b) in ...")
    # passes every check and then ends in a traceback at "if a.keep:". Found by the whole run; named here so the fast
    # audit says it too.
    bad = []
    main_fn = next((n for n in ast.parse((SCRIPTS / "selfcheck.py").read_text(encoding="utf-8")).body
                    if isinstance(n, ast.FunctionDef) and n.name == "main"), None)
    if main_fn is None:
        bad.append("selfcheck.py has no main()")
    else:
        parsed = [tg.id for st in main_fn.body if isinstance(st, ast.Assign) and isinstance(st.value, ast.Call)
                  and isinstance(st.value.func, ast.Attribute) and st.value.func.attr == "parse_args"
                  for tg in st.targets if isinstance(tg, ast.Name)]
        stores: dict[str, list[int]] = {}

        class Own(ast.NodeVisitor):                 # names bound in main() itself, not in what it defines
            def visit_FunctionDef(self, n): pass
            def visit_Lambda(self, n): pass
            def visit_ListComp(self, n): pass
            visit_AsyncFunctionDef = visit_FunctionDef
            visit_SetComp = visit_DictComp = visit_GeneratorExp = visit_ListComp

            def visit_Name(self, n):
                if isinstance(n.ctx, ast.Store):
                    stores.setdefault(n.id, []).append(n.lineno)

        for st in main_fn.body:
            Own().visit(st)
        if not parsed:
            bad.append("selfcheck.py: main() does not parse its options into a name")
        for name in parsed:
            again = stores.get(name, [])[1:]
            if again:
                bad.append(f"selfcheck.py: main() binds the name of its parsed options ({name}) again at line "
                           f"{', '.join(map(str, again[:5]))} - the run would end in a traceback after its last check")
    record("the self-check's main body leaves its parsed options alone", bad)


def check_named_files() -> None:
    bad = []
    for doc in documents():
        text = doc.read_text(encoding="utf-8")
        for m in re.finditer(r"`((?:\.\./)?(?:scripts|references|assets)/[A-Za-z0-9_./-]+\.(?:py|md|json|txt|yaml))`", text):
            name = m.group(1)
            if any(ch in name for ch in "*<>{}") or "xxx" in name:      # a pattern, not a file
                continue
            base = SKILL if not name.startswith("../") else doc.parent
            target = (base / name).resolve()
            alt = (SKILL / name.replace("../", "")).resolve()
            if not target.exists() and not alt.exists():
                line = text.count("\n", 0, m.start()) + 1
                bad.append(f"{doc.relative_to(SKILL)}:{line}: `{name}` does not exist")
    record("files named in the documents exist", sorted(set(bad)))


def check_options() -> None:
    opts = script_options()
    every = set().union(*opts.values())
    bad = []
    for doc in documents():
        text = doc.read_text(encoding="utf-8")
        for ln, line in enumerate(text.split("\n"), 1):
            # code spans and code-block lines that run one of our scripts
            spans = re.findall(r"`([^`]+)`", line) + ([line] if line.startswith(("python", "    python")) else [])
            current = None                                      # the script the options on this line belong to
            for span in spans:
                names = re.findall(r"\b([a-z_]+\.py)\b", span)
                if names:
                    current = names[-1] if names[-1] in opts else current
                for opt in re.findall(r"(?<![\w-])(--[A-Za-z][A-Za-z0-9_-]*)", span):
                    opt = opt.rstrip("-")
                    if opt in EXTERNAL or opt in every:
                        if current and opt in every and opt not in opts.get(current, set()) and names:
                            # written right after one of our scripts, but declared by another one: wrong script?
                            same_span_script = names[-1]
                            if same_span_script in opts and opt not in opts[same_span_script] and opt not in EXTERNAL:
                                owners = sorted(k for k, v in opts.items() if opt in v)
                                # one span may chain two commands (a | b; a && b): accept when any script named in it has the option
                                if not any(opt in opts.get(n, set()) for n in names):
                                    bad.append(f"{doc.relative_to(SKILL)}:{ln}: {opt} is written with {same_span_script}, "
                                               f"which has no such option (it belongs to {', '.join(owners)})")
                        continue
                    bad.append(f"{doc.relative_to(SKILL)}:{ln}: {opt} is no option of any script (and not listed as another program's)")
    record("options named in the documents exist in a script (or are a known external tool's)", sorted(set(bad)))


def workflows() -> dict[str, dict]:
    out = {}
    for f in sorted(FLOWS.glob("*.api.json")):
        out[f.name] = json.loads(f.read_text(encoding="utf-8"))
    return out


# inputs that exist on the node class but are not written in every exported file (optional inputs, or set by the script)
OPTIONAL_INPUTS = {"ref_image_size", "steps_override", "sigma_start", "schedule_steps", "face_margin", "length", "width", "height",
                   "batch_size", "seed", "noise_seed", "value", "prompt", "text", "image", "audio", "strength_model", "lora_name",
                   "sampler_name", "steps", "cfg", "scheduler", "denoise", "unet_name", "shift_video", "shift_audio", "sage_attention",
                   "chunk_frames", "temporal_overlap_frames", "tile_width", "tile_height", "sigmas", "amount", "frame_idx", "tags",
                   "lyrics", "bpm", "keyscale", "language", "timesignature", "duration", "filename_prefix", "weight_dtype"}


def check_sets() -> None:
    flows = workflows()
    ids = {}
    for name, wf in flows.items():
        for nid, node in wf.items():
            ids.setdefault(nid, {}).setdefault(name, set()).update(node.get("inputs", {}).keys())
    bad = []
    for doc in documents():
        text = doc.read_text(encoding="utf-8")
        for m in re.finditer(r"--set\s+\"?'?([0-9]+(?::[0-9]+)*)\.([A-Za-z_][A-Za-z0-9_.]*)=", text):
            nid, inp = m.group(1), m.group(2)
            line = text.count("\n", 0, m.start()) + 1
            if nid not in ids:
                bad.append(f"{doc.relative_to(SKILL)}:{line}: --set {nid}.{inp}: no shipped workflow has a node {nid}")
            elif "." in inp and any(inp.split(".")[0] in have for have in ids[nid].values()):
                continue          # an input under a choice (92.format.codec.encoding.crf): the choice itself is in the file;
                                  # which names it leads to is the server's definition - selfcheck.py holds SaveVideo's
            elif not any(inp in have for have in ids[nid].values()) and inp.split(".")[0] not in OPTIONAL_INPUTS:
                have = sorted(set().union(*ids[nid].values()))
                bad.append(f"{doc.relative_to(SKILL)}:{line}: --set {nid}.{inp}: node {nid} has no input `{inp}` in any shipped workflow "
                           f"(it has: {', '.join(have)[:160]})")
    record("node ids and inputs in documented --set commands exist in the shipped workflows", sorted(set(bad)))


def headings(doc: Path) -> set[str]:
    """Section numbers a document has: '3' for `## 3. ...`, '3.2' for `### 3.2 ...`, also `§3`."""
    out = set()
    for line in doc.read_text(encoding="utf-8").split("\n"):
        m = re.match(r"^#{1,5}\s*(?:§\s*)?(\d+(?:\.\d+)*)[.．、:：\s)]", line)
        if m:
            out.add(m.group(1))
            out.add(m.group(1).split(".")[0])
        m = re.match(r"^\s*(\d+)\.\s+\*\*", line)                 # numbered steps with a bold title count as sections of a page
        if m:
            out.add(m.group(1))
    return out


def check_sections() -> None:
    docs = {p.name: p for p in documents()}
    bad = []
    for doc in documents():
        text = doc.read_text(encoding="utf-8")
        for m in re.finditer(r"`?((?:\.\./)?(?:references/|assets/|workflows/)?([A-Za-z0-9_-]+\.md))`?\s*(?:的\s*)?§\s*(\d+(?:\.\d+)?)", text):
            target, sec = m.group(2), m.group(3)
            if target not in docs:
                continue                                         # a document outside the skill (the survey), or a pattern
            have = headings(docs[target])
            if sec not in have and sec.split(".")[0] not in have:
                line = text.count("\n", 0, m.start()) + 1
                bad.append(f"{doc.relative_to(SKILL)}:{line}: {target} §{sec} - that document has no section {sec} "
                           f"(sections: {', '.join(sorted(have, key=lambda x: [int(t) for t in x.split('.')])[:20])})")
    record("section references between documents resolve", sorted(set(bad)))


def check_counts() -> None:
    """Numbers the documents state about the skill itself: how many workflows and scripts it ships, how many steps
    the first-run checklist has. (A tester found "18 workflows" beside 19 files and "12 things" above 15 rows.)"""
    flows, scripts = len(list(FLOWS.glob("*.api.json"))), len(list(SCRIPTS.glob("*.py")))
    bad = []
    for doc in documents():
        text = doc.read_text(encoding="utf-8")
        for m in re.finditer(r"(\d+) 个(?:附带的)?(工作流|脚本)", text):
            want = flows if m.group(2) == "工作流" else scripts
            near = text[max(0, m.start() - 12):m.start()]
            if int(m.group(1)) != want and ("附带" in near or "附带" in m.group(0)):
                line = text.count("\n", 0, m.start()) + 1
                bad.append(f"{doc.relative_to(SKILL)}:{line}: says {m.group(0)} - the skill ships {want}")
    check = SKILL / "assets" / "first-run-checklist.md"
    text = check.read_text(encoding="utf-8")
    title = re.search(r"^# .*?(\d+) (?:件事|步|项)", text, re.M)
    rows = len(re.findall(r"^\| \d+[a-z]? \|", text, re.M))
    if title and int(title.group(1)) != rows:
        bad.append(f"assets/first-run-checklist.md:1: the title says {title.group(1)}, the table has {rows} rows")
    record("counts the documents state about the skill match what it ships", bad)


def check_models() -> None:
    manifest = json.loads((FLOWS / "models.json").read_text(encoding="utf-8"))
    listed = {Path(f["path"]).name for f in manifest["files"]}
    sets_used = {f["set"] for f in manifest["files"]}
    loaded: dict[str, set[str]] = {}
    for name, wf in workflows().items():
        for node in wf.values():
            for key, val in node.get("inputs", {}).items():
                if isinstance(val, str) and val.lower().endswith((".safetensors", ".pth", ".ckpt", ".gguf")):
                    loaded.setdefault(val, set()).add(name)
    bad = [f"{f} (loaded by {', '.join(sorted(w))[:120]}) is not in models.json" for f, w in sorted(loaded.items()) if Path(f).name not in listed]
    bad += [f"models.json lists {f}, which no shipped workflow loads" for f in sorted(listed - {Path(x).name for x in loaded})]
    bad += [f"models.json: set `{s}` has files but no description" for s in sorted(sets_used - set(manifest.get("sets", {})))]
    for f in manifest["files"]:
        if not re.fullmatch(r"[0-9a-f]{64}", str(f.get("sha256", ""))) or not isinstance(f.get("size"), int) or f["size"] <= 0:
            bad.append(f"models.json: {f.get('path')}: size or sha256 missing or malformed")
    record(f"models.json matches what the {len(workflows())} shipped workflows load", bad)


def check_hygiene() -> None:
    bad = [f"{p.relative_to(SKILL)}" for p in SKILL.rglob("__pycache__")]
    for doc in documents() + sorted(SCRIPTS.rglob("*.py")):
        text = doc.read_text(encoding="utf-8")
        for needle, what in (("/tmp/claude-", "a path of the author's scratch folder"), ("/home/user/", "a path of the author's machine"),
                             ("__TODO__", "a placeholder"), ("__TINY__", "a placeholder"), ("__VERDICT", "a placeholder")):
            if needle in text:
                bad.append(f"{doc.relative_to(SKILL)}: contains {what} ({needle})")
    for f in sorted((SKILL / "evals" / "results").glob("*.md")):
        if re.search(r"__[A-Z_]{4,}__", f.read_text(encoding="utf-8")):
            bad.append(f"{f.relative_to(SKILL)}: a placeholder was left in")
    record("no caches, author paths or placeholders in the skill", bad)


def run_selfcheck(folder: Path) -> tuple[bool, str]:
    r = subprocess.run([sys.executable, str(folder / "scripts" / "selfcheck.py")], capture_output=True, text=True, env=ENV, timeout=1800,
                       cwd=tempfile.gettempdir())
    lines = [ln for ln in r.stdout.strip().splitlines() if ln.strip()]
    summary = next((ln for ln in reversed(lines) if "passed" in ln and "failed" in ln), lines[-1] if lines else "")
    fails = [ln for ln in lines if ln.startswith("FAIL")]
    return r.returncode == 0 and not fails, summary + ("" if not fails else " | " + " | ".join(f[:200] for f in fails[:3]))


def check_package() -> None:
    packager = next(iter(sorted(Path.home().glob(".claude/skills/synced/*/skill-creator/scripts/package_skill.py"))), None)
    if packager is None:
        print("skip the packaged skill unpacks and checks itself - skill-creator's package_skill.py is not installed here")
        return
    with tempfile.TemporaryDirectory(prefix="audit ") as td:
        out = Path(td)
        r = subprocess.run([sys.executable, "-m", "scripts.package_skill", str(SKILL), str(out)], capture_output=True, text=True, env=ENV,
                           cwd=packager.parent.parent, timeout=300)
        pkg = out / f"{SKILL.name}.skill"
        if r.returncode != 0 or not pkg.exists():
            record("the packaged skill unpacks and checks itself", [f"packaging failed: {(r.stderr.strip() or r.stdout.strip())[-300:]}"])
            return
        dest = out / "解包 测试 audit"
        dest.mkdir()
        with zipfile.ZipFile(pkg) as z:
            z.extractall(dest)
        root = dest / SKILL.name
        files = [p for p in root.rglob("*") if p.is_file()]
        problems = []
        if any("evals" in p.parts for p in files):
            problems.append("the package contains the evals folder")
        if any(p.name == "__pycache__" for p in root.rglob("*")):
            problems.append("the package contains __pycache__")
        ok, summary = run_selfcheck(root)
        if not ok:
            problems.append(f"selfcheck in the unpacked copy: {summary}")
        if any(p.name == "__pycache__" for p in root.rglob("*")):
            problems.append("running the unpacked copy's selfcheck left __pycache__ in it")
        record("the packaged skill unpacks and checks itself", problems,
               f"{len(files)} files, {len(list((root / 'scripts').glob('*.py')))} scripts, "
               f"{len(list((root / 'assets' / 'workflows').glob('*.api.json')))} workflows; {summary}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--fast", action="store_true", help="skip the skill's own selfcheck and the package round trip")
    a = ap.parse_args()
    check_scripts()
    check_named_files()
    check_options()
    check_sets()
    check_sections()
    check_counts()
    check_models()
    check_hygiene()
    if not a.fast:
        ok, summary = run_selfcheck(SKILL)
        record("scripts/selfcheck.py", [] if ok else [summary], summary)
        check_package()
        leftovers = [str(p.relative_to(SKILL)) for p in SKILL.rglob("__pycache__")]
        if leftovers:
            record("the checks left no cache folders behind", leftovers)
    failed = [name for name, ok, _ in RESULTS if not ok]
    print("\nALL OK" if not failed else f"\n{len(failed)} FAILED: " + "; ".join(failed))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
