#!/usr/bin/env python3
"""Plan the still pictures of an episode: write every image prompt and list, picture by picture, the command that makes it.

    python plan_stills.py episodes/ep01.json                 # writes bible/prompts/*.txt and bible/stills_plan.md
    python plan_stills.py episodes/ep01.json --back dr_zhou  # also a back view of that character (over-the-shoulder shots)

Reads the storyboard and nothing else. For every picture the storyboard names it works out
  * the prompt, from the templates in assets/image-prompts.md:
      bust / full body / face (and side / back on request)  <- the character's sheet_phrase
      scene master, nine-grid                                <- the scene's description
      prop                                                   <- the prop's description
      first frame, shot keyframe                             <- the segment's first_frame_prompt, the shot's keyframe_prompt
                                                                (written at the storyboard stage; a list = two editing steps)
  * the workflow file, the pictures that go into image1..image3 (read from the "Picture N" sentences of the prompt),
    the size, how many candidates, the folder and the tag
  * the file the chosen candidate is copied to - the path the storyboard already uses.
Pictures that are on disk already are listed as done and left out of the count. A prompt file follows the storyboard: when the text the
storyboard gives changes (a first_frame_prompt rewritten after a take ended differently), the file is written again and
the picture made from the earlier text is listed as MAKE AGAIN. A prompt file you edited by hand is kept as it is;
--rewrite replaces it. (What was written, and which prompt each picture belongs to, is remembered in
<prompts>/.stills_plan.json.)

The commands are printed for comfy_submit.py: run each one with --dry-run first, look at the preview, then run it
again with --confirm <batch id>. Nothing is submitted by this script and no GPU is used.

Order: everything the text-to-picture model makes (busts, scene masters, props) first, then - after you chose the
busts - everything Qwen-Image-Edit-2511 makes (views, first frames, keyframes): each model is loaded once.

The text-to-picture model is Qwen-Image 2.1 by default. Its licence is for research: a project that earns money
uses --t2i zimage instead (Z-Image-Turbo, Apache-2.0; workflow zimage_turbo_t2i.api.json, files: fetch_models.py
--sets zimage). The edit model, Qwen-Image-Edit-2511, is Apache-2.0 either way.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE / "h3lib"))
W = HERE.parent / "assets" / "workflows"
NEGATIVE = "text, watermark, caption, collage, split panels, extra person, extra fingers, waxy skin"

VIEWS = {
    "full": ("bust", "Full-body front view standing upright, from the top of the head to the soles of the shoes with a little white "
                     "margin above and below, arms relaxed at the sides, hands empty, calm neutral expression, lips closed."),
    "face": ("bust", "Front-facing head-and-shoulders close-up at eye level with the face filling the frame, calm neutral expression, "
                     "lips closed, looking into the camera."),
    "side": ("full", "Full-body strict 90-degree side view standing upright, from the top of the head to the soles of the shoes with a "
                     "little white margin above and below, same scale and camera distance as Picture 1, arms relaxed at the sides, hands empty."),
    "back": ("full", "Full-body back view standing upright, from the top of the head to the soles of the shoes with a little white "
                     "margin above and below, same scale and camera distance as Picture 1, arms relaxed at the sides, hands empty."),
}


def _utf8_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


def sentence(text: str) -> str:
    text = " ".join(str(text).split()).rstrip(". ")
    return (text[0].upper() + text[1:] + ".") if text else ""


def is_anime(style: str) -> bool:
    return bool(re.search(r"anime|cel[- ]shad|2d animation|animated|donghua|manga|cartoon|3d animation|漫|动画", style or "", re.I))


def body(look: str) -> str:
    """'About 165 cm tall with a slim build, ' when the look says so in the usual words, else ''."""
    m = re.search(r"about (\d{2,3}) ?cm(?: tall)?(?:,? and| with an?) ([a-z-]+)", look, re.I)
    return f"About {m.group(1)} cm tall with a {m.group(2)} build, " if m else ""


def bust_prompt(look: str, style: str) -> str:
    if is_anime(style):
        return (f"Anime character bust portrait, a single character in one image, facing the viewer at eye level, plain white background, "
                f"even flat lighting, {style.rstrip('. ')}. {sentence(look)} Calm expression, mouth closed. "
                f"Clean frame containing only the depicted subject.")
    return (f"Studio character reference photo, a single person in one image, medium close-up bust portrait facing the camera at eye level, "
            f"plain light grey seamless background, soft even studio light with a matte skin finish, sharp focus, realistic photograph. "
            f"{sentence(look)} Gentle natural expression, lips closed. Clean frame containing only the depicted subject.")


def view_prompt(look: str, style: str, view: str) -> str:
    if is_anime(style):
        return (f"Keep exactly the same character as Picture 1: same face, hairstyle, outfit, line weight and colors ({look.rstrip('. ')}). "
                f"New frame: an anime character model view of this one character alone on a seamless pure white background, even flat "
                f"lighting, {style.rstrip('. ')}. {VIEWS[view][1]} {body(look)}consistent proportions of 6 heads tall. "
                f"One single character, the only subject in the image. Clean frame containing only the depicted subject.")
    return (f"Keep exactly the same person as Picture 1: same face, hairstyle, outfit, accessories and marks ({look.rstrip('. ')}). "
            f"New photo: a character reference view of this one person alone on a seamless pure white background, soft even studio "
            f"lighting with a matte skin finish. {VIEWS[view][1]} {body(look)}true body proportions of 7 heads tall. "
            f"One single person, the only subject in the image. Live-action photograph, 85mm lens look, natural skin texture, "
            f"true-to-life colors. Clean frame containing only the depicted subject.")


def variant_prompt(look: dict, kind: str) -> str:
    """Another look of the same person (assets/image-prompts.md section 7): an edit of the frozen picture, so the face
    is the one already chosen. `outfit` fills the template's "Change only the clothing to ..."; `edit` is a sentence
    of one's own in its place (an age, a hairstyle)."""
    change = str(look.get("edit") or "").strip()
    if not change:
        change = f"Change only the clothing to {str(look.get('outfit') or '').strip().rstrip('. ')}."
    elif change[-1] not in ".!?":
        change += "."
    keep = "same face, skin, hairstyle, body proportions and height" if not look.get("edit") else "same face, skin and body proportions"
    return (f"Keep exactly the same person as Picture 1: {keep}. {change} Same view, same pose, same pure white background, "
            f"same lighting." + (" Head and shoulders only, the face filling the frame." if kind == "face" else ""))


def master_prompt(desc: str, style: str, ratio: str) -> str:
    place = desc.rstrip(". ")
    if is_anime(style):
        return (f"An anime background painting of {place}, unoccupied. Wide establishing view at eye level along the main axis, "
                f"{ratio}, painted style matching the character sheets, {style.rstrip('. ')}. "
                f"The space holds only its architecture and furniture, deserted and still.")
    return (f"A cinematic film still of {place}, unoccupied. Wide establishing view at eye level along the main axis, {ratio}. "
            f"Soft falloff with detail kept in the shadows. Shot on a 35mm lens at f/4, deep focus, true-to-life colors, uncluttered. "
            f"The space holds only its architecture and furniture, deserted and still.")


def grid_prompt(desc: str, style: str, ratio: str) -> str:
    # the episode's style line describes people and acting; a board of empty rooms only takes the medium from it
    look = style.rstrip(". ") if is_anime(style) else "Live-action photograph, true-to-life colors"
    return (f"One {ratio} location board divided into exactly nine equal panels in a 3x3 grid with thin white gutters. All nine panels show "
            f"the same place, unoccupied, with identical architecture, furniture positions, materials, colors, time of day and light "
            f"direction; only the camera position changes. 1 view from the doorway into the room; 2 wide view of the main activity area; "
            f"3 the window side with the light falling in; 4 reverse view from inside toward the door; 5 high overhead view of the floor "
            f"layout; 6 long-lens diagonal view from one corner to the opposite corner; 7 close view of the most distinctive piece of "
            f"furniture; 8 close view of a wall detail; 9 the view out of the window. A small numeral 1-9 in each panel's top-left corner. "
            f"Uniform 50mm lens, bright even exposure, one white balance. The place: {desc.rstrip('. ')}. {look}. "
            f"Every panel is a deserted space.")


def prop_prompt(desc: str, style: str) -> str:
    if is_anime(style):
        return (f"Anime prop illustration of {desc.rstrip('. ')}, one object centered on a pure white background, 1:1, three-quarter front "
                f"view, {style.rstrip('. ')}. The frame contains only this one object.")
    return (f"Product reference photo of {desc.rstrip('. ')}, one object centered on a seamless pure white background, 1:1, three-quarter "
            f"front view at eye level, soft even studio light with a soft contact shadow beneath it. Sharp focus across the whole object, "
            f"true-to-life colors. The frame contains only this one object.")


def quoted(path) -> str:
    """A path as it has to stand on a command line: in double quotes when it holds a space (cmd, PowerShell and sh agree on that)."""
    text = Path(path).as_posix() if not isinstance(path, str) else path
    return f'"{text}"' if re.search(r"\s", text) else text


def sha(text: str) -> str:
    import hashlib
    return hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:16]


def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text).lower()).strip()


def pick(refs: list, word: str):
    return next((r for r in refs if word in Path(r).stem.lower()), None)


# The text-to-picture model (busts, scene masters, props). qwen21 = Qwen-Image 2.1, the default: research licence, not
# for projects that earn money. zimage = Z-Image-Turbo, Apache-2.0: its official template runs at 1024x1024, so its
# masters are planned at about 2.4 megapixels and its props at 1024 - larger sizes have not been tried with it here.
T2I = {"qwen21": {"file": "qwen21_t2i.api.json", "prompt": "459:452.prompt", "size": "459:456", "label": "Qwen-Image 2.1",
                  "master": {"16:9": (2688, 1536), "9:16": (1536, 2688)}, "prop": (2048, 2048)},
       "zimage": {"file": "zimage_turbo_t2i.api.json", "prompt": "57:27.text", "size": "57:13", "label": "Z-Image-Turbo",
                  "master": {"16:9": (2048, 1152), "9:16": (1152, 2048)}, "prop": (1024, 1024)}}


def png_size(path) -> tuple | None:
    """(width, height) of a PNG or JPEG file, None when it is not there or not one of the two."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")
            if head[:2] == b"\xff\xd8":                       # JPEG: walk the segments to the frame header
                fh.seek(2)
                while True:
                    marker = fh.read(4)
                    if len(marker) < 4 or marker[0] != 0xFF:
                        return None
                    size = int.from_bytes(marker[2:4], "big")
                    if 0xC0 <= marker[1] <= 0xCF and marker[1] not in (0xC4, 0xC8, 0xCC):
                        body = fh.read(5)
                        return int.from_bytes(body[3:5], "big"), int.from_bytes(body[1:3], "big")
                    fh.seek(size - 2, 1)
    except OSError:
        return None
    return None


class Plan:
    def __init__(self, raw: dict, prompts: Path, rewrite: bool, script: str, t2i: str | None = None,
                 canvas: tuple | None = None, forget: bool = False, episode: str = ""):
        self.raw, self.prompts, self.rewrite, self.script = raw, prompts, rewrite, script
        # an episode that follows another one (new_episode.py wrote `previous_episode`) shares bible/ with it and counts
        # its segments from s01 again. What this script names after a segment - the prompt file of a frame, its candidates
        # folder, the crop of a scene for one segment - carries the episode's name there, so that the two episodes'
        # files are different files. (The pictures themselves are named by the storyboard: validate_episode.py checks those.)
        self.own = f"{episode}_" if episode and isinstance(raw.get("previous_episode"), dict) else ""
        self.record_file = prompts / ".stills_plan.json"      # what this script wrote, and which prompt each picture was made from
        try:
            self.record = json.loads(self.record_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            self.record = {}
        # choices made once hold for the project: the model for text-to-picture (a licence decision), the canvas the frame
        # pictures are made for, the extra views. A later run without the option - e.g. the bare command another tool
        # prints - must not quietly fall back to the defaults.
        before = {} if forget else (self.record.get("options") or {})
        self.remembered: list[str] = []
        if t2i is None and before.get("t2i") in T2I:
            t2i = before["t2i"]
            if t2i != "qwen21":
                self.remembered.append(f"--t2i {t2i}")
        self.t2i_name = t2i or "qwen21"
        self.t2i = T2I[self.t2i_name]
        self.style = raw.get("style", "Live-action, cinematic")
        self.ratio = raw.get("ratio", "16:9")
        if canvas is None and before.get("canvas"):
            canvas = tuple(before["canvas"])
            self.remembered.append(f"--canvas {canvas[0]}x{canvas[1]}")
        self.canvas_given = tuple(canvas) if canvas else None
        self.canvas = self.canvas_given or {"16:9": (1344, 768), "9:16": (768, 1344)}.get(self.ratio)
        self.views_before = {k: list(v) for k, v in (before.get("views") or {}).items()}
        self.master = self.t2i["master"].get(self.ratio, self.t2i["master"]["16:9"])
        self.items: list[dict] = []           # one per picture
        self.notes: list[str] = []
        self.written: list[str] = []
        self.updated: list[str] = []
        self.kept: list[str] = []
        self.why: dict[str, str] = {}             # picture -> why it has to be made again
        self.old_crops: list[str] = []            # scene crops cut from a master that has been made again since
        self.template_only: list[str] = []        # prompt files kept although this version of the script words them differently
        self.frame_inputs_of: dict[tuple, set] = {}   # (segment, shot index) -> the pictures its frame picture is made from
        self.record.setdefault("prompts", {})
        self.record.setdefault("pictures", {})

    # -- prompt files ------------------------------------------------------------------------------------
    def prompt_file(self, name: str, text: str, source: str | None = None) -> Path:
        """Write <name>.txt. A file this script wrote follows the storyboard: it is written again when what the
        storyboard gives for it (`source`: the look, the description, the frame prompt ...) has changed. When only the
        wording of this script's template changed - a newer version of the skill - the file stays as it is: the picture
        made from it is still the picture of that storyboard. A file edited by hand is kept unless --rewrite."""
        path = self.prompts / f"{name}.txt"
        text = text.strip() + "\n"
        src = sha(source if source is not None else text)
        sources = self.record.setdefault("sources", {})
        new, was, was_src = sha(text), self.record["prompts"].get(path.name), sources.get(path.name)
        now = sha(path.read_text(encoding="utf-8")) if path.exists() else None
        if now is None:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            self.written.append(path.name)
        elif now == new:
            self.kept.append(path.name)
        elif not self.rewrite and was is not None and now == was and was_src is not None and was_src == src:
            self.kept.append(path.name)             # same storyboard text, other template wording: nothing to redo
            self.template_only.append(path.name)
            return path
        elif self.rewrite or (was is not None and now == was):
            path.write_text(text, encoding="utf-8")
            self.updated.append(path.name)
        else:                                   # edited by hand (or written by an earlier version): the user's text stands
            self.kept.append(path.name)
            if was is None or was != new:
                self.notes.append(f"{path} differs from what the storyboard gives now and was kept as it is (edited by hand?) - "
                                  f"--rewrite replaces it with the storyboard's text")
            self.record["prompts"][path.name] = was if was is not None else new
            sources.setdefault(path.name, src)
            return path
        self.record["prompts"][path.name] = new
        sources[path.name] = src
        return path

    def picture_state(self, dest: str, prompt: Path | None, inputs: list | None = None) -> str:
        """'missing' | 'have' | 'stale' - on disk, but made before its prompt last changed, or from an input picture
        (a face, a room crop, the first step of a two-step frame) that has been made again since. Why it is stale is
        kept in self.why[dest]."""
        if not dest or not Path(dest).exists():
            self.record["pictures"].pop(dest, None)
            return "missing"
        if prompt is None or not prompt.exists():
            return "have"
        now, mtime = sha(prompt.read_text(encoding="utf-8")), round(Path(dest).stat().st_mtime, 2)
        made_from = {}
        for i in inputs or []:
            try:
                made_from[i] = hashlib.sha256(Path(i).read_bytes()).hexdigest()[:16]
            except OSError:
                pass                                          # an input that is not there yet says nothing
        rec = self.record["pictures"].get(dest)
        if rec is None or rec.get("mtime") != mtime:          # first seen, or made again since: it belongs to what is there now
            self.record["pictures"][dest] = {"prompt": now, "mtime": mtime, "inputs": made_from}
            return "have"
        if rec.get("prompt") != now:
            self.why[dest] = "the file on disk was made from an earlier version of this prompt"
            return "stale"
        if "inputs" not in rec:                               # recorded by an earlier version of this script
            rec["inputs"] = made_from
            return "have"
        changed = [i for i, h in made_from.items() if rec["inputs"].get(i) not in (None, h)]
        for i, h in made_from.items():
            rec["inputs"].setdefault(i, h)                    # an input that did not exist when this picture was first seen
        if changed:
            self.why[dest] = f"it was made from an earlier version of {', '.join(changed)}"
            return "stale"
        return "have"

    # -- one picture -------------------------------------------------------------------------------------
    def add(self, phase: str, what: str, dest: str, workflow: str, prompt: Path | None, n: int, out: str, tag: str,
            images: list | None = None, size: tuple | None = None, negative: bool = False, problems: list | None = None,
            needs: list | None = None):
        sets = []
        for k, img in enumerate(images or []):
            sets.append("--set " + quoted(f"{41 + k}.image=@{img}"))
        text_model = workflow == self.t2i["file"]
        key = self.t2i["prompt"] if text_model else "170:151.prompt"
        if prompt is not None:
            sets.append("--set " + quoted(f"{key}=@{prompt.as_posix()}"))
        if negative:
            sets.append("--set " + quoted(f"170:149.prompt={NEGATIVE}"))
        if size:
            holder = self.t2i["size"] if text_model else "170:300"
            default = (1024, 1024) if text_model else (1344, 768)
            if tuple(size) != default:
                sets.append(f"--set {holder}.width={size[0]} --set {holder}.height={size[1]}")
        cmd = f"{self.script} {quoted(W / workflow)} {' '.join(sets)} --batch {n} --seed 1 --out {quoted(out)} --tag {quoted(tag)}"
        state = self.picture_state(dest, prompt, [i for i in images or [] if not str(i).startswith("<")])
        self.items.append({"phase": phase, "what": what, "dest": dest, "have": state == "have", "stale": state == "stale", "n": n,
                           "cmd": cmd, "size": size, "problems": problems or [], "needs": needs or [], "out": out, "tag": tag})

    # -- characters, scenes, props -----------------------------------------------------------------------
    def characters(self, extra_views: dict):
        for c in self.raw.get("characters", []):
            refs = c.get("reference_images") or []
            look = (c.get("sheet_phrase") or "").strip()
            base = Path(refs[0]).parent if refs else Path("bible/chars")
            cid = c["id"]
            paths = {"bust": (base / f"{cid}_bust.png").as_posix(),
                     "face": pick(refs, "face") or (base / f"{cid}_face.png").as_posix(),
                     "full": pick(refs, "full") or (base / f"{cid}_full.png").as_posix()}
            c["_face"] = paths["face"]
            c["_front"] = {paths["bust"], paths["face"], paths["full"]}
            cand = f"bible/candidates/{cid}"
            if not look:
                self.notes.append(f"character {cid} has no sheet_phrase: its bust and views cannot be written - add the full look "
                                  f"(assets/agent-prompts/01-outline.md) and run this again")
                continue
            self.add("A", f"{cid}: bust (the anchor - choose one and freeze it)", paths["bust"], self.t2i["file"],
                     self.prompt_file(f"{cid}_bust", bust_prompt(look, self.style), f"{look}|{self.style}"), 6, cand, "bust", size=(1024, 1024))
            # a side / back view asked for once stays planned: named in the storyboard, asked for now, or already on disk
            views = ["full", "face"] + [v for v in ("side", "back") if v in extra_views.get(cid, set()) or pick(refs, v)
                                        or (base / f"{cid}_{v}.png").exists()]
            for v in views:
                src = VIEWS[v][0]
                dest = paths.get(v) or pick(refs, v) or (base / f"{cid}_{v}.png").as_posix()
                paths[v] = dest
                self.add("B1" if src == "bust" else "B2", f"{cid}: {v} view (from the {src})", dest, "qwen_edit2511_1ref.api.json",
                         self.prompt_file(f"{cid}_{v}", view_prompt(look, self.style, v), f"{look}|{self.style}|{v}"), 3, cand, v, images=[paths[src]],
                         size=(1024, 1024) if v == "face" else (1024, 1536), needs=[paths[src]])
            c["_back"] = paths.get("back")
            # other looks of the same person (a costume, an age): each picture is an EDIT of the frozen one of its kind -
            # never a new bust from text, which would be a new face. Pictures a look shares with the entry (the frozen
            # face) are the entry's own and are not planned a second time
            c["_looks"] = {}
            for vname, look_v in (c.get("variants") or {}).items() if isinstance(c.get("variants"), dict) else []:
                if not isinstance(look_v, dict):
                    continue
                own = [r for r in look_v.get("reference_images") or [] if r not in refs]
                import takes as take_records                  # one rule for "the picture of this look's clothes", here and in its check
                c["_looks"][vname] = {"_face": pick(own, "face") or paths["face"], "sheet_phrase": (look_v.get("sheet_phrase") or "").strip(),
                                      "_full": take_records.look_picture(look_v, refs)}
                c["_front"] |= set(own)
                if not own:
                    self.notes.append(f"character {cid}, look {vname}: reference_images names no picture of its own - list the frozen "
                                      f"face first and this look's full-body picture after it (e.g. {(base / f'{cid}_{vname}_full.png').as_posix()})")
                    continue
                if not (str(look_v.get("outfit") or "").strip() or str(look_v.get("edit") or "").strip()):
                    self.notes.append(f"character {cid}, look {vname}: no `outfit` (what she wears instead, as it goes after \"Change only "
                                      f"the clothing to\") and no `edit` sentence - its picture(s) {', '.join(own)} cannot be planned")
                    continue
                for dest in own:
                    kind = "face" if "face" in Path(dest).stem.lower() else "full"
                    src = paths[kind]
                    self.add("B3", f"{cid}, look {vname}: {kind} (an edit of the frozen {kind} picture - the same person)", dest,
                             "qwen_edit2511_1ref.api.json",
                             self.prompt_file(f"{cid}_{vname}_{kind}", variant_prompt(look_v, kind),
                                              f"{look_v.get('outfit')}|{look_v.get('edit')}|{kind}"),
                             3, cand, f"{vname}_{kind}", images=[src], size=(1024, 1024) if kind == "face" else (1024, 1536), needs=[src])

    def scenes(self):
        for s in self.raw.get("scenes", []):
            refs = s.get("reference_images") or []
            sid = s["id"]
            base = Path(refs[0]).parent if refs else Path("bible/scenes")
            master = refs[0] if refs else (base / f"{sid}_master.png").as_posix()
            s["_master"], s["_dir"] = master, base
            self.add("A", f"scene {sid}: master, no people", master, self.t2i["file"],
                     self.prompt_file(f"{sid}_master", master_prompt(s.get("description", ""), self.style, self.ratio), f"{s.get('description', '')}|{self.style}|{self.ratio}"), 3,
                     f"bible/candidates/{sid}", "master", size=self.master)
            grid = pick(refs[1:], "grid")
            if grid:
                self.add("A", f"scene {sid}: nine-grid (for people to look at and to cut single views from - never a reference)", grid,
                         self.t2i["file"], self.prompt_file(f"{sid}_grid9", grid_prompt(s.get("description", ""), self.style, self.ratio), f"{s.get('description', '')}|{self.style}|{self.ratio}"),
                         2, f"bible/candidates/{sid}", "grid", size=self.master)

    def props(self):
        for p in self.raw.get("props", []):
            refs = p.get("reference_images") or []
            pid = p["id"]
            dest = refs[0] if refs else f"bible/props/{pid}.png"
            p["_pic"] = dest
            self.add("A", f"prop {pid}: one object on white", dest, self.t2i["file"],
                     self.prompt_file(pid, prop_prompt(p.get("description", p.get("name", pid)), self.style), f"{p.get('description', p.get('name', pid))}|{self.style}"), 3,
                     f"bible/candidates/{pid}", "prop", size=self.t2i["prop"])

    # -- first frames and keyframes ----------------------------------------------------------------------
    def frame_inputs(self, text: str, seg: dict, shot: dict, carried: str | None) -> tuple[list, list]:
        """Which file each "Picture N" of a frame prompt is, read from its own sentences."""
        chars = {c["id"]: c for c in self.raw.get("characters", [])}
        got: dict[int, str] = {}
        problems: list[str] = []
        outfits: dict[str, tuple[str, str]] = {}                  # who wears another look here -> (its name, its full-body picture)
        for cid, vname in (seg.get("wardrobe") or {}).items() if isinstance(seg.get("wardrobe"), dict) else []:
            if not isinstance(vname, str):                                   # not a look's name: the validator says so
                continue
            worn = (chars.get(cid) or {}).get("_looks", {}).get(vname)       # the person as dressed in this segment
            if worn is None:
                continue
            if worn.get("_full"):
                outfits[cid] = (vname, worn["_full"])
            if worn["sheet_phrase"]:
                chars[cid] = {**chars[cid], "sheet_phrase": worn["sheet_phrase"], "_face": worn["_face"]}
            else:
                chars[cid] = {**chars[cid], "_face": worn["_face"]}
                if norm(chars[cid].get("sheet_phrase", "")) and norm(chars[cid]["sheet_phrase"]) in norm(text):
                    problems.append(f"{cid} wears the look `{vname}` in this segment, and the frame prompt quotes the character's own "
                                    f"sheet_phrase - the other outfit. Give the variant a sheet_phrase (the same person in this "
                                    f"garment) and quote that in the frame prompt")
        props = {p["id"]: p for p in self.raw.get("props", [])}
        scene = next((s for s in self.raw.get("scenes", []) if s["id"] == seg.get("scene_id")), None)
        m = re.search(r"Keep everything in Picture (\d)", text)
        if m:
            got[int(m.group(1))] = carried or "<the picture chosen in the step before>"
        on_screen = [c for c in (shot.get("on_screen_characters") or seg.get("character_ids") or []) if c in chars]
        used: set[str] = set()
        said: list[tuple[int, str]] = []                          # (where in the text, who) - an outfit sentence belongs to the person before it
        for m in re.finditer(r"same (?:person|character) as Picture (\d)(?:[^().]*\(([^)]*)\))?", text):
            n, look = int(m.group(1)), norm(m.group(2) or "")
            hit = next((cid for cid, c in chars.items() if look and norm(c.get("sheet_phrase", "")) and
                        (look == norm(c["sheet_phrase"]) or look in norm(c["sheet_phrase"]) or norm(c["sheet_phrase"]) in look)), None)
            if hit is not None and look != norm(chars[hit]["sheet_phrase"]):
                problems.append(f"Picture {n}: the look quoted in brackets is not {hit}'s sheet_phrase as it is now (the look was "
                                f"changed after this prompt was written?) - copy the current sheet_phrase into the prompt")
            if hit is None:
                hit = next((cid for cid in on_screen if cid not in used), None)
                if hit:
                    problems.append(f"Picture {n}: the look in brackets is not a character's sheet_phrase word for word - taken as "
                                    f"{hit} from the order of on_screen_characters; check it")
            if hit is None:
                problems.append(f"Picture {n}: cannot tell which character it is - set image{n} by hand")
                continue
            used.add(hit)
            said.append((m.start(), hit))
            # the person the shot looks past: a face picture gets painted onto the back of the head, so the back view goes in
            # when there is one (in the storyboard's reference_images, or planned with --back)
            turned = set(re.findall(r"shoulder of \{([A-Za-z0-9_-]+)\}", shot.get("framing", "") or ""))
            if hit in turned and chars[hit].get("_back"):
                got[n] = chars[hit]["_back"]
            else:
                got[n] = chars[hit].get("_face") or f"<{hit} face>"
        # another look of a person (a costume): its full-body picture is what shows the garment - the frozen face shows the
        # other collar, and a garment drawn from the words alone comes out differently in every frame
        dressed: set[str] = set()
        for m in re.finditer(r"(?:outfit|clothes|clothing|costume|garment|dress) (?:that is |as )?(?:shown|worn|seen) in Picture (\d)", text):
            n = int(m.group(1))
            who = next((cid for pos, cid in reversed(said) if pos < m.start() and cid in outfits), None) \
                or next((cid for cid in on_screen if cid in outfits and cid not in dressed), None)
            if who is None:
                problems.append(f"Picture {n}: the prompt points at an outfit picture, but nobody in this frame wears another look "
                                f"with a full-body picture of its own in this segment (the segment's `wardrobe`, the character's "
                                f"`variants`) - set image{n} by hand")
                continue
            dressed.add(who)
            got.setdefault(n, outfits[who][1])
        for cid in on_screen:
            if cid in outfits and cid in used and cid not in dressed:
                problems.append(f"{cid} wears the look `{outfits[cid][0]}` in this segment and the prompt gives the edit model no "
                                f"picture of that outfit: the garment is then drawn from the words and differs from frame to "
                                f"frame. Add it - \"..., wearing the outfit shown in Picture N: same cut, color and fabric\" "
                                f"(assets/image-prompts.md section 6); it takes {Path(outfits[cid][1]).name}")
        for m in re.finditer(r"(?:exact item|exact object|same object|item) shown in Picture (\d)", text):
            n = int(m.group(1))
            if n in got:
                continue
            ids = [p for p in seg.get("prop_ids", []) if p in props]
            near = text[max(0, m.start() - 160): m.end() + 40].lower()
            best = next((p for p in ids if any(w in near for w in norm(props[p].get("name_en", "") or p).split() if len(w) > 3)), None)
            if best is None and ids:
                best = ids[0]
                if len(ids) > 1:
                    problems.append(f"Picture {n}: this segment has {len(ids)} props - taken as {best}; check it")
            if best is None:
                problems.append(f"Picture {n}: the prompt points at an item but the segment binds no prop - set image{n} by hand")
            else:
                got[n] = props[best].get("_pic") or f"<{best}>"
        m = re.search(r"(?:room|place|space|location|setting|street|scene|interior|exterior) is the one in Picture (\d)", text)
        if m and scene is not None:
            got[int(m.group(1))] = (Path(scene["_dir"]) / f"{scene['id']}_{self.own}{seg['id']}_crop.png").as_posix()
        nums = sorted({int(x) for x in re.findall(r"Picture (\d)", text)})
        for n in nums:
            if n not in got:
                problems.append(f"Picture {n} is named in the prompt but none of its sentences says what it is "
                                f"(same person as / exact item shown in / the room is the one in Picture {n}) - set image{n} by hand")
        if nums and nums != list(range(1, len(nums) + 1)):
            problems.append(f"the prompt numbers its pictures {nums}: they have to run 1, 2, 3 without a gap")
        if len(nums) > 3:
            problems.append("more than 3 pictures: the edit model takes three - split it into two steps (assets/image-prompts.md, "
                            "section 6: two people + room first, then the prop into the result); write the two prompts as a list")
        return [got.get(n, f"<image{n}>") for n in nums[:3]], problems

    def frame(self, seg: dict, shot: dict, dest: str, prompt, name: str, what: str):
        if not self.canvas:
            self.notes.append(f"ratio {self.ratio}: this script knows the canvas of 16:9 and 9:16 only - set the size of {dest} by hand")
        if not prompt:
            field = "first_frame_prompt" if name.startswith("first_") else "keyframe_prompt"
            if Path(dest).is_file():
                # a picture that is there and was not made from a prompt of this plan: the last frame of the episode before
                # (new_episode.py --last-frame), a frame cut from a take, a picture from another tool. Nothing to make
                self.notes.append(f"{seg['id']}: {dest} is on disk and the storyboard gives no {field} for it - it is used as it "
                                  f"is (nothing to generate; a picture this plan should be able to make again needs that prompt)")
            else:
                self.notes.append(f"{seg['id']}: {dest} is named in the storyboard but there is no {field} to make it from - write it "
                                  f"(assets/agent-prompts/02-storyboard.md; template: assets/image-prompts.md section 6) and run this again")
            return
        steps = prompt if isinstance(prompt, list) else [prompt]
        carried = None
        for k, text in enumerate(steps, 1):
            last = k == len(steps)
            images, problems = self.frame_inputs(text, seg, shot, carried)
            self.frame_inputs_of.setdefault((seg["id"], shot.get("index", 1)), set()).update(images)
            if not images:
                problems.append("the prompt names no Picture: a frame is made by the edit model from the character / prop / room "
                                "pictures - start it with the Keep ... as Picture N sentences of the template")
            out = f"first/candidates/{self.own}{seg['id']}"
            tag = name if last else f"{name}_step{k}"
            target = dest if last else str(Path(dest).with_name(Path(dest).stem + f"_step{k}" + Path(dest).suffix).as_posix())
            pf = self.prompt_file(name if len(steps) == 1 else f"{name}_step{k}", text)
            if last and self.canvas:
                have = png_size(target)
                if have and abs(have[0] / have[1] - self.canvas[0] / self.canvas[1]) / (self.canvas[0] / self.canvas[1]) > 0.01:
                    self.notes.append(f"{target} is {have[0]}x{have[1]}, the canvas {self.canvas[0]}x{self.canvas[1]}: the two shapes differ by "
                                      f"{abs(have[0] / have[1] / (self.canvas[0] / self.canvas[1]) - 1) * 100:.1f} % - a frame picture "
                                      f"is stretched to the canvas. If the takes are made at another size than {self.canvas[0]}x{self.canvas[1]}, "
                                      f"say so once with --canvas WxH; else make this picture again")
            self.add("C", what + ("" if len(steps) == 1 else f" - step {k} of {len(steps)}"), target,
                     f"qwen_edit2511_{max(1, min(3, len(images)))}ref.api.json", pf, 3, out, tag, images=images, size=self.canvas,
                     negative=True, problems=problems, needs=[i for i in images if not i.startswith("<")])
            carried = target

    def frames(self):
        ots = []
        for seg in self.raw.get("segments", []):
            shots = seg.get("shots") or [{}]
            if seg.get("first_frame"):
                self.frame(seg, shots[0], seg["first_frame"], seg.get("first_frame_prompt"), f"first_{self.own}{seg['id']}",
                           f"{seg['id']}: first frame")
            for sh in shots[1:]:
                if sh.get("keyframe"):
                    self.frame(seg, sh, sh["keyframe"], sh.get("keyframe_prompt"), f"key_{self.own}{seg['id']}_{sh.get('index', '?')}",
                               f"{seg['id']}: keyframe of shot {sh.get('index', '?')}")
            for sh in shots:
                framed = sh is shots[0] and seg.get("first_frame") or sh.get("keyframe")
                for who in re.findall(r"shoulder of \{([A-Za-z0-9_-]+)\}", sh.get("framing", "")):
                    if framed:
                        ots.append((seg["id"], sh.get("index", "?"), who))
        chars = {c["id"]: c for c in self.raw.get("characters", [])}
        for sid, idx, who in ots:
            given = self.frame_inputs_of.get((sid, idx if idx != "?" else 1), set())
            if who in chars and not (given & chars[who].get("_front", set())):
                continue                                      # the frame is given no front picture of that person: nothing to warn about
            if who in chars and not (chars[who].get("_back") and Path(chars[who]["_back"]).exists()):
                self.notes.append(f"{sid} shot {idx} is framed over the shoulder of {who}, and it gets a frame picture: a face picture of "
                                  f"the person whose back is to the camera tends to be painted onto the back of the head. Give that "
                                  f"frame {who}'s back view instead (run this again with --back {who}), or no picture of {who} at all")

    def crops(self) -> list[str]:
        """Scene crops the frame pictures need and that are still to cut: not on disk yet, or cut from a scene master
        that has been made again since (self.old_crops names those)."""
        out, rec = [], self.record.setdefault("crops", {})
        masters = {s["id"]: s.get("_master") for s in self.raw.get("scenes", [])}
        for it in self.items:
            for need in it["needs"]:
                if not need.endswith("_crop.png") or need in out:
                    continue
                if not Path(need).exists():
                    rec.pop(need, None)
                    out.append(need)
                    continue
                master = next((m for sid, m in masters.items() if m and Path(need).name.startswith(sid + "_")), None)
                try:
                    now = hashlib.sha256(Path(master).read_bytes()).hexdigest()[:16] if master else None
                except OSError:
                    now = None
                mtime = round(Path(need).stat().st_mtime, 2)
                seen = rec.get(need)
                if seen is None or seen.get("mtime") != mtime or not seen.get("master"):     # first seen, or cut again since
                    rec[need] = {"master": now, "mtime": mtime}
                elif now and seen["master"] != now:
                    self.old_crops.append(need)
                    out.append(need)
        return out


def render(plan: Plan, episode: str) -> tuple[str, int, int]:
    titles = {"A": f"A. {plan.t2i['label']} (text to picture): busts, scene masters, props",
              "B1": "B. Qwen-Image-Edit-2511: views made from the chosen bust",
              "B2": "B. Qwen-Image-Edit-2511: views made from the chosen full-body picture",
              "B3": "B. Qwen-Image-Edit-2511: other looks of a character (a costume, an age) - edits of the frozen pictures, "
                    "after those are chosen",
              "C": "C. Qwen-Image-Edit-2511: first frames and keyframes (after the faces, props and scene crops exist)"}
    todo = sum(i["n"] for i in plan.items if not i["have"])
    done = sum(1 for i in plan.items if i["have"])
    lines = [f"# Still pictures for {plan.raw.get('title', episode)}", "",
             f"Made by plan_stills.py from {episode}. {len(plan.items)} picture(s) in the storyboard: {done} on disk, "
             f"{len(plan.items) - done} to make = **{todo} candidates** to generate.", "",
             "Each command: run it with `--dry-run` added, read the preview, then run it again with `--confirm <batch id>`. "
             "Look at the candidates, copy the one you choose to the file named after `->`, and go on. A bust that is chosen is "
             "frozen: everything else of that person is made from it.", ""]
    for sid, c in getattr(plan, "checks", {}).items():
        lines += [f"**CHECK {sid}** - {c['why']}. Look at the picture against that ending. If the pose or the positions differ: change "
                  f"{sid}'s `first_frame_prompt` (and its first shot) to the observed ending and run plan_stills.py again - the picture "
                  f"is then listed to make again. If it still fits: `plan_stills.py {episode} --fits {c['picture']}`.", ""]
    crops = plan.crops()
    for phase in ("A", "B1", "B2", "B3", "C"):
        part = [i for i in plan.items if i["phase"] == phase]
        if not part:
            continue
        lines += [f"## {titles[phase]}", ""]
        if phase == "C" and crops:
            w, h = plan.canvas or (1344, 768)
            lines += ["Scene crops first (ffmpeg, no GPU): one single-camera view per segment (its first frame and keyframes share it), cut from the scene master at the "
                      f"canvas ratio and scaled to {w}x{h}. Choose the window by looking at the master - `crop=width:height:x:y`, "
                      f"width:height = {w * 3 // 2}:{h * 3 // 2} or {w * 5 // 4}:{h * 5 // 4}:", ""]
            for c in crops:
                scene = next((s for s in plan.raw.get("scenes", []) if Path(c).name.startswith(s["id"] + "_")), None)
                master = scene["_master"] if scene else "<scene master>"
                if c in plan.old_crops:                      # on a line of its own: a trailing comment would be passed to ffmpeg by cmd
                    lines += ["", f"CUT AGAIN - the scene master was made again after `{c}` was cut:", ""]
                lines.append(f'    ffmpeg -y -i {master} -vf "crop={w * 3 // 2}:{h * 3 // 2}:X:Y,scale={w}:{h}:flags=lanczos" {c}')
            lines.append("")
        for i in part:
            state = "have it" if i["have"] else f"{i['n']} candidates"
            lines.append(f"- **{i['what']}** -> `{i['dest']}`  ({state})")
            if i["have"]:
                due = next((c for c in getattr(plan, "checks", {}).values() if c.get("kind") == "outfit" and c["picture"] == i["dest"]), None)
                if due:                                       # on disk, and made without a picture of the look worn there
                    lines.append(f"  - CHECK: {due['why']}. {due['fix']}")
                lines += ["  - on disk. For other candidates of the same prompt, run it with another --seed:", "", f"      {i['cmd']}", ""]
                continue
            if i.get("stale"):
                lines.append(f"  - MAKE AGAIN: {plan.why.get(i['dest'], 'the file on disk no longer belongs to what it is made from')}")
            for p in i["problems"]:
                lines.append(f"  - CHECK: {p}")
            missing = [n for n in i["needs"] if not Path(n).exists()]
            if missing:
                lines.append(f"  - needs first: {', '.join(missing)}")
            lines += ["", f"      {i['cmd']}", ""]
    if plan.notes:
        lines += ["## Open points", ""] + [f"- {n}" for n in plan.notes] + [""]
    return "\n".join(lines), todo, done


def main():
    _utf8_console()
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("Reads the storyboard"):])
    ap.add_argument("episode")
    ap.add_argument("--prompts", default="bible/prompts", help="folder for the prompt files (default bible/prompts)")
    ap.add_argument("--out", default="bible/stills_plan.md", help="the plan (default bible/stills_plan.md)")
    ap.add_argument("--back", nargs="*", default=[], metavar="CHARACTER", help="also plan a back view of these characters")
    ap.add_argument("--side", nargs="*", default=[], metavar="CHARACTER", help="also plan a 90-degree side view of these characters")
    ap.add_argument("--rewrite", action="store_true", help="write prompt files again even when they exist (hand edits are lost)")
    ap.add_argument("--t2i", choices=sorted(T2I),
                    help="the text-to-picture model for busts, masters and props: qwen21 (default; research licence, not for projects "
                         "that earn money) or zimage (Z-Image-Turbo, Apache-2.0). Remembered: later runs without the option keep it")
    ap.add_argument("--canvas", metavar="WxH",
                    help="the size the takes are made at, when it is not 1344x768 (768x1344 for 9:16): first frames and keyframes "
                         "are planned at this size, e.g. 1536x864. Remembered like --t2i")
    ap.add_argument("--forget", action="store_true", help="drop the options remembered from earlier runs (--t2i, --canvas, --back, --side)")
    ap.add_argument("--fits", nargs="+", default=[], metavar="PICTURE",
                    help="a first frame listed under CHECK still fits the ending the segment before it was accepted with: you "
                         "looked at it, it stays as it is")
    a = ap.parse_args()
    canvas = None
    if a.canvas:
        m = re.fullmatch(r"(\d+)\s*[xX*]\s*(\d+)", a.canvas.strip())
        if not m or int(m.group(1)) % 32 or int(m.group(2)) % 32:
            sys.exit(f"--canvas {a.canvas}: write it as WIDTHxHEIGHT, both multiples of 32 (e.g. 1536x864)")
        canvas = (int(m.group(1)), int(m.group(2)))
    from storyboard import read_checked                  # a text where a list of objects belongs: one line, no traceback
    raw = read_checked(a.episode)
    ids = {c["id"] for c in raw.get("characters", [])}
    for who in a.back + a.side:
        if who not in ids:
            sys.exit(f"{who} is not a character of {a.episode} (characters: {', '.join(sorted(ids))})")
    # --fits names a segment's first frame as the storyboard writes it. A name that is none is refused here, before the
    # plan is made: nothing of such a command is written or remembered (its --t2i, --canvas, --back ... neither)
    first_frames = [str(seg.get("first_frame")) for seg in raw.get("segments", []) if isinstance(seg, dict) and seg.get("first_frame")]
    for pic in a.fits:
        if pic not in first_frames and Path(pic).as_posix() not in first_frames:
            sys.exit(f"--fits {pic}: no segment's first_frame is written like this (first frames of {a.episode}: "
                     f"{', '.join(first_frames) or 'none'}). Nothing was written")
    extra: dict[str, set] = {}
    for who in a.back:
        extra.setdefault(who, set()).add("back")
    for who in a.side:
        extra.setdefault(who, set()).add("side")
    script = f"python {quoted(HERE / 'comfy_submit.py')}"
    plan = Plan(raw, Path(a.prompts), a.rewrite, script, a.t2i, canvas, a.forget, episode=Path(a.episode).stem)
    for who, views in plan.views_before.items():              # a back / side view planned before stays planned
        fresh = [v for v in views if who in ids and v not in extra.get(who, set())]
        if fresh:
            extra.setdefault(who, set()).update(fresh)
            plan.remembered += [f"--{v} {who}" for v in fresh]
    plan.record["options"] = {"t2i": plan.t2i_name, "canvas": list(plan.canvas_given) if plan.canvas_given else None,
                              "views": {who: sorted(v) for who, v in sorted(extra.items())}}
    plan.characters(extra)
    plan.scenes()
    plan.props()
    plan.frames()
    # first frames made before the segment they follow got its accepted ending
    import takes as take_records
    by_picture = {str(seg.get("first_frame")): prev for prev, seg in zip(raw.get("segments", []), raw.get("segments", [])[1:])
                  if seg.get("first_frame")}
    fits = plan.record.setdefault("fits", {})
    looks = plan.record.setdefault("fits_look", {})           # first frames confirmed to show the look worn in their segment
    plan.record_file.parent.mkdir(parents=True, exist_ok=True)
    plan.record_file.write_text(json.dumps(plan.record, ensure_ascii=False, indent=1), encoding="utf-8")
    # what is asked about each first frame right now - one thing at a time, the ending before the outfit. A --fits
    # answers the question that was shown, not one that has not been put yet
    asked = {c["picture"]: c for c in take_records.stale_first_frames(raw, Path(a.episode), plan.record_file).values()}
    firsts = {str(seg.get("first_frame")) for seg in raw.get("segments", []) if seg.get("first_frame")}
    for pic in a.fits:
        key = pic if pic in firsts else Path(pic).as_posix()
        prev = by_picture.get(key)
        said = False
        if (asked.get(key) or {}).get("kind") == "outfit":    # looked at: it does show the people in those looks
            looks[key] = asked[key]["token"]
            said = True
        elif prev is not None and str(prev.get("observed_end_state") or "").strip():
            fits[key] = take_records.text_sha(prev["observed_end_state"].strip())
            said = True
        if not said:                                          # a first frame, and no question about it is open
            sys.exit(f"--fits {pic}: there is nothing to confirm about this first frame - the segment before it has no accepted "
                     f"take yet, and nobody in its segment wears another look it was made without (first frames that follow "
                     f"another segment: {', '.join(by_picture) or 'none'}). The prompt files and the options of this run were "
                     f"written as usual; no confirmation was recorded")
    plan.record_file.parent.mkdir(parents=True, exist_ok=True)
    plan.record_file.write_text(json.dumps(plan.record, ensure_ascii=False, indent=1), encoding="utf-8")
    plan.checks = take_records.stale_first_frames(raw, Path(a.episode), plan.record_file)
    text, todo, done = render(plan, a.episode)
    out = Path(a.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text, encoding="utf-8")
    print(f"{len(plan.items)} picture(s) in the storyboard: {done} on disk, {len(plan.items) - done} to make = {todo} candidates to generate")
    said = take_records.project_record()
    if str(said.get("commercial", "")).lower() in ("true", "yes", "1") and plan.t2i_name == "qwen21":
        print("WARNING: project.yaml says commercial: true, and the busts, scene masters and props are planned with Qwen-Image 2.1 "
              "(research licence, not for a project that earns money). Run this once with --t2i zimage (Z-Image-Turbo, "
              "Apache-2.0): the choice is remembered")
    m_cv = re.fullmatch(r"(\d+)\s*[xX]\s*(\d+)", str(said.get("canvas", "")).split()[0]) if said.get("canvas") else None
    if m_cv and plan.canvas and (int(m_cv.group(1)), int(m_cv.group(2))) != tuple(plan.canvas):
        print(f"NOTE project.yaml records canvas {m_cv.group(1)}x{m_cv.group(2)}; first frames and keyframes are planned at "
              f"{plan.canvas[0]}x{plan.canvas[1]}. If the takes are made at {m_cv.group(1)}x{m_cv.group(2)}, say so once: "
              f"--canvas {m_cv.group(1)}x{m_cv.group(2)}")
    for sid, c in plan.checks.items():
        if c.get("fix"):                                      # made without a picture of the look worn in its segment
            print(f"CHECK {sid}: {c['why']}. {c['fix']}")
            continue
        print(f"CHECK {sid}: {c['why']}. Look at the picture against that ending. If the pose or the positions differ: change {sid}'s "
              f"first_frame_prompt (and its first shot) to the observed ending and run this again - it is then listed to make again. "
              f"If it still fits: add --fits {c['picture']}")
    if plan.remembered:
        print(f"  as chosen in an earlier run (kept in {plan.record_file}): {', '.join(plan.remembered)} - give the option again to change "
              f"it, --forget to drop them all")
    for phase, label in (("A", plan.t2i["label"]), ("B1", "Edit-2511, from the bust"), ("B2", "Edit-2511, from the full body"),
                         ("B3", "Edit-2511, other looks of a character"), ("C", "Edit-2511, frames")):
        part = [i for i in plan.items if i["phase"] == phase and not i["have"]]
        if part:
            print(f"  {label}: {len(part)} picture(s), {sum(i['n'] for i in part)} candidates")
    plan.record_file.parent.mkdir(parents=True, exist_ok=True)
    plan.record_file.write_text(json.dumps(plan.record, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"prompt files in {a.prompts}: {len(plan.written)} written"
          + (f", {len(plan.updated)} updated from the storyboard ({', '.join(plan.updated)})" if plan.updated else "")
          + (f", {len(plan.kept)} kept as they were" if plan.kept else ""))
    again = [i["dest"] for i in plan.items if i.get("stale")]
    if again:
        print(f"MAKE AGAIN ({len(again)}): {', '.join(again)} - on disk, but made before its prompt or one of its input pictures changed; "
              f"counted above as still to make")
    if plan.template_only:
        print(f"note: {len(plan.template_only)} prompt file(s) were written by another version of this script from the same storyboard "
              f"text and are kept as they are ({', '.join(plan.template_only[:4])}{' ...' if len(plan.template_only) > 4 else ''}): the "
              f"pictures made from them stay valid; --rewrite brings the files to the current wording (and lists those pictures to make again)")
    if plan.old_crops:
        print(f"CUT AGAIN ({len(plan.old_crops)}): {', '.join(plan.old_crops)} - cut from a scene master that has been made again since "
              f"(the ffmpeg lines are in the plan); the frame pictures made from them follow once the crops are new")
    # a picture that exists needs no command - but one whose prompt quotes an outdated look was made from that look
    checks = [(i["what"], p) for i in plan.items for p in i["problems"] if not i["have"] or "sheet_phrase as it is now" in p]
    for what, p in checks:
        print(f"CHECK {what}: {p}")
    for n in plan.notes:
        print(f"NOTE {n}")
    print(f"plan with every command: {out}")


if __name__ == "__main__":
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
