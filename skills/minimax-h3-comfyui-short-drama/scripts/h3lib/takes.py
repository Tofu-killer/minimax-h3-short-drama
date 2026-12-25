"""What a take was made from.

comfy_submit.py writes a run.json beside every take; build_prompts.py and observe_take.py read it back to tell
whether a take still belongs to the prompt and the references a segment has NOW. One definition of the
fingerprint lives here so the three scripts cannot drift apart.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Optional


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def upload_name(path: Path) -> str:
    """The name a file gets in ComfyUI's input folder: its stem in plain ASCII plus the first 8 hex digits of its
    content hash. Two different files that share a base name (face.png of two characters) can then not overwrite
    each other, the same file always lands on the same name, and a Chinese file name never has to travel in an
    HTTP header."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", path.stem).strip("._") or "file"
    return f"{stem}_{sha256_file(path)[:8]}{path.suffix.lower()}"


def text_sha(text: str) -> str:
    return hashlib.sha256(" ".join(text.split()).encode("utf-8")).hexdigest()[:16]


def inputs_sha(prompts: list, media: dict) -> str:
    """Hash of what the model is asked to render: the prompt text and the content of every file sent along.
    `media` maps upload name -> sha256. A workflow that carries the same prompt on two H3 nodes (a second pass with
    its own conditioning node) gives the same value as one that carries it once."""
    texts = sorted({str(p) for p in prompts if p})
    return hashlib.sha256(("\x1f".join(texts) + "\x1e" + "\x1f".join(sorted(media.values()))).encode()).hexdigest()[:16]


def find_media(path) -> Path:
    """A reference path from a .media.json as it can be opened now. Builds of today write paths relative to the project
    root; earlier ones wrote absolute paths, which stop being true when the project folder is moved or opened on another
    machine. Such a path is looked for by its tail below the working directory (…/first/s03.png -> first/s03.png)."""
    p = Path(str(path))
    if p.exists() or not p.is_absolute():
        return p
    parts = p.parts
    for i in range(1, len(parts) - 1):                      # keep at least folder/file: a bare file name could be anybody's
        cand = Path(*parts[i:])
        if not cand.is_absolute() and cand.exists():
            return cand
    return p


def read_prompt(path) -> str:
    """A prompt file as it is sent to the model. An editor on Windows may put a byte-order mark in front of a file
    it saves; that is not part of the prompt."""
    return Path(path).read_text(encoding="utf-8-sig")


FINGERPRINTS = ("built_sha", "built_spec_sha")       # what build_prompts.py records about the two files it writes


def spec_fingerprint(spec: dict) -> str:
    """Hash of what a media.json says, without the fingerprints the builder adds about itself. Layout and key order
    do not count: a file that was only re-indented reads the same."""
    body = {k: v for k, v in json.loads(json.dumps(spec)).items() if k not in FINGERPRINTS}
    return text_sha(json.dumps(body, ensure_ascii=False, sort_keys=True))


def hand_edited(media_json) -> list:
    """Which of a built segment's two files (the prompt text, the media.json) were changed after build_prompts.py
    wrote them: their names. [] when neither was, and for files built before the fingerprints existed - there is
    nothing to compare those with. Spaces and line ends do not count as a change of the text."""
    try:
        spec = json.loads(Path(media_json).read_text(encoding="utf-8-sig"))
    except (OSError, json.JSONDecodeError):
        return []
    if not isinstance(spec, dict):
        return []
    out = []
    recorded, recorded_spec = spec.get("built_sha"), spec.get("built_spec_sha")
    txt = Path(media_json).parent / spec.get("prompt_file", f"{spec.get('segment')}.txt")
    try:
        if recorded and text_sha(read_prompt(txt)) != recorded:
            out.append(txt.name)
    except OSError:
        pass
    if recorded_spec and spec_fingerprint(spec) != recorded_spec:
        out.append(Path(media_json).name)
    return out


def portable(path: str) -> str:
    """A path below the working directory written relative to it (forward slashes); anything else as it is. This is
    how build_prompts.py writes reference paths into a media.json."""
    try:
        return Path(path).resolve().relative_to(Path.cwd().resolve()).as_posix()
    except (ValueError, OSError):
        return path


def media_inputs_sha(media_json: Path) -> Optional[str]:
    """The inputs_sha a take gets when it is submitted with `--media <this file>` as it is on disk now.
    None when the file, its prompt or one of its references cannot be read."""
    try:
        spec = json.loads(Path(media_json).read_text(encoding="utf-8-sig"))
        prompt = read_prompt(Path(media_json).parent / spec.get("prompt_file", f"{spec['segment']}.txt"))
        media = {}
        for item in spec.get("media", []):
            p = find_media(item["path"])
            media[upload_name(p)] = sha256_file(p)
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None
    return inputs_sha([prompt], media)


def by_words(prompt_text: str, media_shas) -> str:
    """inputs_sha() with the prompt read by its WORDS - every run of spaces and line ends counts as one space - so
    that a prompt file an editor saved again (a final newline, other line ends) is the same prompt. inputs_sha is
    taken over the text exactly as it is sent and changes with such a save; the takes made before and after it were
    asked for the same thing."""
    return inputs_sha([" ".join(str(prompt_text).split())], dict(enumerate(sorted(str(s) for s in media_shas))))


def take_words(rec: Optional[dict], folder) -> Optional[str]:
    """by_words() of a finished take, from what it kept: the prompt beside the clip (prompt.txt) and the file list of
    its record. None when either is gone - such a take is compared by its recorded inputs_sha alone."""
    if not rec or folder is None or not isinstance(rec.get("media_sha256"), dict):
        return None
    if (Path(folder) / "prompt_2.txt").exists():           # a workflow with two different prompts: told apart exactly only
        return None
    try:
        text = read_prompt(Path(folder) / "prompt.txt")
    except (OSError, UnicodeDecodeError):
        return None
    return by_words(text, [v for k, v in rec["media_sha256"].items() if not str(k).lower().endswith(".latent")])


def media_words(media_json) -> Optional[str]:
    """by_words() of what `--media <this file>` sends as it is on disk now. None when it cannot be read."""
    try:
        spec = json.loads(Path(media_json).read_text(encoding="utf-8-sig"))
        prompt = read_prompt(Path(media_json).parent / spec.get("prompt_file", f"{spec['segment']}.txt"))
        shas = [sha256_file(find_media(item["path"])) for item in spec.get("media", [])]
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return None
    return by_words(prompt, shas)


class Sent:
    """What `--media <media.json>` sends at this moment, for telling which takes were made from it. `sha` is the
    inputs_sha a take submitted now would record (None when the files cannot be read), `words` the same by words.

    Two questions are kept apart. "Does this take show what the prompt asks for now?" (is a draft out of date, was the
    accepted take made from this prompt) is answered here, by the words: a prompt file that an editor saved again
    asks for the same film. "Is this run a repetition of that take?" (a second pass from the same seed) is answered
    by the recorded inputs_sha alone, wherever it is asked: the model is given the text as it is, line ends and all,
    and only the same text is sure to give the same first pass."""

    def __init__(self, media_json=None, sha: Optional[str] = None, words: Optional[str] = None):
        self.sha = media_inputs_sha(Path(media_json)) if media_json is not None else sha
        self.words = (media_words(Path(media_json)) if self.sha else None) if media_json is not None else words

    def __bool__(self) -> bool:
        return bool(self.sha)

    def made(self, rec: Optional[dict], folder=None) -> bool:
        """True when the take was made from this: the same fingerprint, or the same words and the same files."""
        if not self.sha or not rec or not rec.get("inputs_sha"):
            return False
        if rec["inputs_sha"] == self.sha:
            return True
        mine = take_words(rec, folder) if self.words else None
        return bool(mine) and mine == self.words

    def other(self, rec: Optional[dict], folder=None) -> bool:
        """True when the take has a fingerprint, this can be read, and the take was NOT made from it."""
        return bool(self.sha and rec and rec.get("inputs_sha")) and not self.made(rec, folder)


AUDIO_EXT = (".wav", ".mp3", ".flac", ".m4a", ".ogg", ".aac")


def what_changed(rec: dict, media_json: Path, take_folder: Optional[Path] = None) -> list:
    """What differs between the inputs a take was made from (its run.json: upload name -> sha256 of every file sent,
    and the prompt.txt kept beside it) and what `--media media_json` would send now. Sentences for a message;
    [] when nothing can be told apart (a record without the file list)."""
    then = {k: v for k, v in (rec.get("media_sha256") or {}).items() if not k.lower().endswith(".latent")}
    try:
        spec = json.loads(Path(media_json).read_text(encoding="utf-8-sig"))
        now_prompt = read_prompt(Path(media_json).parent / spec.get("prompt_file", f"{spec['segment']}.txt"))
        now = {}
        for item in spec.get("media", []):
            now[upload_name(find_media(item["path"]))] = find_media(item["path"])
    except (OSError, KeyError, TypeError, json.JSONDecodeError):
        return []
    if not then and now:                                   # an old record without the file list
        return []

    def stem(name: str) -> str:                            # upload name = <stem>_<8 hex of the content><suffix>
        return re.sub(r"_[0-9a-f]{8}(\.[A-Za-z0-9]+)$", r"\1", name)

    old_stems = {stem(n) for n in then}
    out = []
    for name, path in now.items():
        if name in then:
            continue
        kind = "voice sample" if path.suffix.lower() in AUDIO_EXT else "picture"
        out.append(f"the {kind} {path.name} " + ("has other content now" if stem(name) in old_stems else "was added since"))
    gone = [n for n in then if n not in now and stem(n) not in {stem(m) for m in now}]
    if gone:
        out.append(f"{len(gone)} file(s) it was given are no longer in the list ({', '.join(stem(n) for n in gone[:3])})")
    kept = (Path(take_folder) / "prompt.txt") if take_folder else None
    if kept is not None and kept.is_file():
        was = read_prompt(kept)
        if was != now_prompt and text_sha(was) == text_sha(now_prompt):
            out.append("the prompt says the same, word for word, but its spaces or line ends differ (the file was saved again by an "
                       "editor, or built again after one had saved it)")
        elif was != now_prompt:
            out.append("the prompt text is another one")
    elif not out:
        out.append("the prompt text is another one")       # same files, another fingerprint: only the text is left
    return out


def comparable_settings(rec: dict) -> list:
    """A take's first-pass lines (`first_pass` of its run.json) as they are compared with another take's. The nodes
    --anchor and --lora add are named by the option, `[--anchor]` and `[--lora N]`: their ids are other numbers in a
    draft workflow than in its refine workflow. Records made before the lines did that (before 2026-12-25) list them
    by id: a pinned frame's guide node, and each LoRA the record holds among its overrides as typed, are renamed here.
    A LoRA node the workflow itself carries keeps its id."""
    typed = ["%s @ %s" % lora_spec(str(o).split(" ", 1)[1]) for o in rec.get("overrides") or [] if str(o).startswith("--lora ")]
    out, n = [], 0
    for line in str(rec.get("first_pass") or "").split("; "):
        line = re.sub(r"^MiniMaxH3AddGuide \[\d{4,}\]", "MiniMaxH3AddGuide [--anchor]", line)
        m = re.match(r"(\S+) \[\d{4,}\]: (.+)", line)
        if m and n < len(typed) and m.group(2) == typed[n]:
            n += 1
            line = f"{m.group(1)} [--lora {n}]: {m.group(2)}"
        out.append(line)
    return out


MODEL_FILES = (".safetensors", ".sft", ".pt", ".pth", ".ckpt", ".bin", ".gguf")


def lora_spec(spec: str) -> tuple:
    """`FILE[:STRENGTH]` as --lora takes it -> (file name as ComfyUI lists it, strength). The strength is 1.0 unless
    given; a name without a model file's extension gets `.safetensors`; a colon that is no strength belongs to the name."""
    name, sep, strength = str(spec).rpartition(":")
    try:
        strength = float(strength) if sep and strength.strip() else 1.0
    except ValueError:
        name, strength = str(spec), 1.0
    name = (name if sep else str(spec)).strip()
    if name and not name.lower().endswith(MODEL_FILES):          # `..._v1.5` has a dot and still no extension
        name += ".safetensors"
    return name, strength


def extra_loras(rec: dict) -> list:
    """The LoRAs --lora put on the model for this take, as ['file @ strength', ...] in the order given. Read from the
    take's first-pass lines, which name them `[--lora N]`; a take made on the one day before the lines did (2026-12-24)
    has them only among its overrides, as typed. A LoRA node of the workflow itself is never counted."""
    return [m.group(1) for m in (re.match(r"\S+ \[--lora \d+\]: (.+)", line) for line in comparable_settings(rec)) if m]


def model_chain(rec: dict) -> tuple:
    """What a take's first pass ran the model with, read from its first-pass lines: the weights file, the LoRAs of
    the workflow that were in the chain (`file @ strength`; those --lora added are compared apart), and the size its
    reference pictures were prepared at."""
    lines = comparable_settings(rec)
    unet = [m.group(1) for m in (re.match(r"UNETLoader \[[^\]]+\]: (.+)", x) for x in lines) if m]
    loras = [m.group(1) for m in (re.match(r"LoraLoader\w* \[(?!--lora )[^\]]+\]: (.+)", x) for x in lines) if m]
    ref = [m.group(1) for m in (re.search(r"ref_image_size (\w+)", x) for x in lines) if m]
    return unet, loras, ref


def second_pass_mismatch(rec: dict, base: dict) -> list:
    """A second pass (`rec`) against the take it works on (`base`): what makes its result something else than that
    take refined. Continued from the kept latent, the first pass was not run again - what counts is the model the
    second pass ran: the LoRAs --lora added, the weights file, the size the references were prepared at (the Turbo
    switch is a choice there, see comfy_submit.py). Run again from the seed, every first-pass setting counts.
    [] when both records hold their first-pass lines and nothing differs, or when one of them holds none."""
    if not (rec.get("first_pass") and base.get("first_pass")):
        return []
    odd = []
    if rec.get("from_latent"):
        had, has = extra_loras(base), extra_loras(rec)
        if sorted(had) != sorted(has):
            odd.append(f"the take was sampled with {('--lora ' + ', '.join(had)) if had else 'no --lora'} and the second pass ran "
                       f"with {('--lora ' + ', '.join(has)) if has else 'none'}")
        (u0, _l0, r0), (u1, _l1, r1) = model_chain(base), model_chain(rec)
        if u0 and u1 and u0 != u1:
            odd.append(f"the take was sampled on {u0[0]} and the second pass loaded {u1[0]}")
        if r0 and r1 and r0 != r1:
            odd.append(f"the take's reference pictures were prepared with ref_image_size {r0[0]} and the second pass had {r1[0]}")
        return odd
    mine, theirs = comparable_settings(rec), comparable_settings(base)
    if mine != theirs:
        gone, added = [x for x in theirs if x not in mine], [x for x in mine if x not in theirs]
        odd.append(f"its first pass was run again from the seed with other settings (the take: {'; '.join(gone) or 'nothing more'} | "
                   f"this run: {'; '.join(added) or 'nothing more'})")
    return odd


def take_record(take: Path) -> Optional[dict]:
    """run.json of the take a clip belongs to (the clip, or its _trimmed copy, lies in the take's folder)."""
    try:
        rec = json.loads((Path(take).parent / "run.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return rec if isinstance(rec, dict) else None


def finished_takes(folder: Path) -> list:
    """[(take folder name, run.json)] of the finished takes below a segment's folder (takes/<episode>/<segment>),
    superseded ones (_prev_*) left out."""
    out = []
    if not Path(folder).is_dir():
        return out
    for rj in sorted(Path(folder).glob("*/run.json")):
        if rj.parent.name.startswith("_prev_"):
            continue
        try:
            rec = json.loads(rj.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(rec, dict) and rec.get("status") == "success":
            out.append((rj.parent.name, rec))
    return out


def out_of_date(clip) -> bool:
    """True when the take this clip belongs to was made from another prompt or other references than the media file
    it was submitted with holds now. False when it is current - or when nothing can be compared (no record, a clip
    copied elsewhere, the media file gone)."""
    rec = take_record(Path(clip))
    if not rec or not rec.get("inputs_sha") or not rec.get("media_json"):
        return False
    return Sent(Path(str(rec["media_json"]))).other(rec, Path(clip).parent)


STILLS_RECORD = Path("bible/prompts/.stills_plan.json")       # plan_stills.py's manifest, at its default place


def stale_first_frames(raw: dict, episode: Path, stills_record: Path | None = None) -> dict:
    """{segment id: {"picture", "previous", "deviations", "why"}} for first frames that were made BEFORE the segment
    they follow got the ending it has now. A segment that continues the one before it ("@observed") opens from that
    segment's accepted take; when the take was accepted with a deviation from the plan, a first frame painted for the
    planned ending may show another pose or other positions. The picture is older than the accepted take (or than its
    acceptance), nobody has confirmed that it still fits, and the segment itself is not accepted yet: look at it."""
    out: dict = {}
    try:
        fits = json.loads((stills_record or STILLS_RECORD).read_text(encoding="utf-8")).get("fits") or {}
    except (OSError, json.JSONDecodeError, AttributeError):
        fits = {}
    segs = raw.get("segments") or []
    for prev, seg in zip(segs, segs[1:]):
        first = seg.get("first_frame")
        if not first or not str(seg.get("continuity") or "").strip().startswith("@observed") \
                or str(seg.get("status") or "").startswith("accepted") or prev.get("status") != "accepted_with_deviation":
            continue
        pic = Path(first) if Path(first).exists() else Path(episode).parent / first
        acc = prev.get("accepted_take") or {}
        take = Path(str(acc.get("path") or ""))
        try:
            made = pic.stat().st_mtime
        except OSError:
            continue                                         # not made yet: the stills plan lists it
        since = float(acc.get("accepted_at") or 0)
        try:
            since = max(since, take.stat().st_mtime)
        except OSError:
            pass
        observed = str(prev.get("observed_end_state") or "").strip()
        if made >= since or (observed and fits.get(str(first)) == text_sha(observed)):
            continue
        devs = [str(d) for d in prev.get("accepted_deviations") or []]
        out[seg["id"]] = {"picture": str(first), "previous": prev["id"], "deviations": devs, "kind": "ending",
                          "why": (f"{first} is older than the accepted take of {prev['id']}, which ends differently from the plan"
                                  + (f" ({'; '.join(devs)})" if devs else "") + " - it was made for the planned ending")}
    for sid, c in outfit_first_frames(raw, episode, stills_record).items():
        out.setdefault(sid, c)                               # one thing at a time: the ending first, the outfit after it
    return out


OUTFIT_IN_PROMPT = r"(?:outfit|clothes|clothing|costume|garment|dress) (?:that is |as )?(?:shown|worn|seen) in Picture \d"


def _plain(text) -> str:
    """Lower case, letters and digits only, single spaces: for finding one English phrase inside another text."""
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).split())


def look_picture(look: dict, own_refs) -> str | None:
    """The picture that shows a look's clothes: the one of its `reference_images` with "full" in its name, else the
    first that is neither the entry's own (the frozen face) nor a face. One rule for the stills plan, which names it
    in the frame prompt, and for the check below, which looks for it among what a frame was made from."""
    own = {str(x) for x in own_refs or []}
    mine = [str(x) for x in (look.get("reference_images") or []) if isinstance(x, str) and str(x) not in own]
    return next((x for x in mine if "full" in Path(x).stem.lower()), None) \
        or next((x for x in mine if "face" not in Path(x).stem.lower()), None)


def _made_from(key: str, seen: dict, depth: int = 0) -> list[str]:
    """Every picture a recorded picture was made from - through the step pictures too: a frame that needs more than
    three pictures is made in two steps, and the record of the finished frame names only the step picture."""
    was = seen.get(key) if isinstance(seen.get(key), dict) else None
    inputs = was.get("inputs") if was and isinstance(was.get("inputs"), dict) else {}
    out: list[str] = []
    for i in inputs:
        out.append(str(i))
        if depth < 8:
            out += _made_from(str(i), seen, depth + 1)
    return out


def outfit_first_frames(raw: dict, episode: Path, stills_record: Path | None = None) -> dict:
    """{segment id: {"picture", "kind": "outfit", "who", "look", "people", "token", "why", "fix"}} for first frames
    that are on disk and were made WITHOUT a picture of the look a person wears in that segment (`wardrobe` -> the
    character's `variants`): the frame then shows the other outfit, and every draft starts from it. Typical: the
    change of clothes was written into the storyboard after the first frames were made, and the frame prompt was left
    as it was - nothing is out of date by its own record. Told from what the picture was made from (the stills record
    keeps the input pictures of each frame, and of each step picture a frame was built on; when it has none for this
    file, from the frame prompt: no "outfit shown in Picture N" sentence). Not for accepted segments. Everyone in the
    frame this is true of is named in one entry: `plan_stills.py --fits <picture>` records that someone looked and
    the picture does show them in those looks (`token` is what it stores - one for the frame, not one per person)."""
    out: dict = {}
    try:
        rec = json.loads((stills_record or STILLS_RECORD).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        rec = {}
    if not isinstance(rec, dict):
        rec = {}
    seen, fits = rec.get("pictures") or {}, rec.get("fits_look") or {}
    chars = {c.get("id"): c for c in raw.get("characters") or [] if isinstance(c, dict)}
    for seg in raw.get("segments") or []:
        first, worn = seg.get("first_frame"), seg.get("wardrobe")
        if not first or not isinstance(worn, dict) or str(seg.get("status") or "").startswith("accepted"):
            continue
        pic = Path(first) if Path(first).exists() else Path(episode).parent / first
        try:
            made = round(pic.stat().st_mtime, 2)
        except OSError:
            continue                                         # not made yet: the stills plan lists it, with its own CHECK
        shots = seg.get("shots") or [{}]
        named = shots[0].get("on_screen_characters")                      # who the first shot says is in it, when it says so
        prompt = seg.get("first_frame_prompt")
        text = " ".join(str(x) for x in prompt) if isinstance(prompt, list) else str(prompt or "")
        flat = _plain(text)
        was = seen.get(str(first)) if isinstance(seen.get(str(first)), dict) else None
        recorded = bool(was and was.get("mtime") == made and isinstance(was.get("inputs"), dict) and was["inputs"])
        inputs = _made_from(str(first), seen) if recorded else []
        lacking: list[tuple[str, str, str]] = []             # (who, the look, its picture) the frame was made without
        for cid, vname in worn.items():
            if not isinstance(vname, str):                   # not a look's name: the validator says so
                continue
            look = ((chars.get(cid) or {}).get("variants") or {}).get(vname) if isinstance((chars.get(cid) or {}).get("variants"), dict) else None
            if not isinstance(look, dict):
                continue
            # is this person in the frame at all? A frame prompt quotes the look of everyone it keeps (their sheet_phrase)
            quoted = any(_plain(ph) and _plain(ph) in flat for ph in (look.get("sheet_phrase"), chars[cid].get("sheet_phrase")))
            if not quoted and not (named and list(named) == [cid]) and not (not text and cid in (named or seg.get("character_ids") or [])):
                continue
            full = look_picture(look, chars[cid].get("reference_images"))
            if not full:
                continue                                     # a look without a picture of its own: the validator's warning
            if recorded:
                if any(Path(i).as_posix() == Path(full).as_posix() for i in inputs):
                    continue                                 # the outfit picture was one of its inputs (or of a step it was built on)
            elif re.search(OUTFIT_IN_PROMPT, text):
                continue
            lacking.append((str(cid), vname, full))
        if not lacking:
            continue
        # one token for the frame: a second person's confirmation would replace the first's, and the check never settle
        token = text_sha("|".join(sorted(f"{cid}={vname}|{full}" for cid, vname, full in lacking)))
        if fits.get(str(first)) == token:
            continue
        who = " and ".join(f"{cid} wears the look `{vname}`" for cid, vname, _ in lacking)
        pics = ", ".join(Path(full).name for _, _, full in lacking)
        if recorded:
            how = (f"the pictures it was made from ({', '.join(dict.fromkeys(Path(i).name for i in inputs))}) do not include "
                   f"{'that look' + chr(39) + 's' if len(lacking) == 1 else 'those looks' + chr(39)} {pics}")
        else:
            how = f"its prompt gives the edit model no picture of {'that outfit' if len(lacking) == 1 else 'those outfits'} ({pics})"
        names = " and ".join(cid for cid, _, _ in lacking)
        out[seg["id"]] = {
            "picture": str(first), "previous": "", "deviations": [], "kind": "outfit", "who": lacking[0][0], "look": lacking[0][1],
            "people": [(cid, vname) for cid, vname, _ in lacking], "token": token,
            "why": f"{first} is on disk, and {who} in {seg['id']}: {how} - the frame shows the other outfit, "
                   f"and every draft of {seg['id']} starts from it",
            "fix": f"Name the outfit picture in {seg['id']}'s first_frame_prompt (\"..., wearing the outfit shown in Picture N: same "
                   f"cut, color and fabric\" - assets/image-prompts.md section 6) and run plan_stills.py again: the picture is then "
                   f"listed to make again. If the picture on disk does show {names} in "
                   f"{'that look' if len(lacking) == 1 else 'those looks'}: plan_stills.py {episode} --fits {first}"}
    return out


def project_record(folder: Path | None = None) -> dict:
    """What project.yaml in the project root says, read as plain `key: value` lines (no YAML library): the record of
    what is fixed for the project - canvas, whether it earns money, the draft settings. It is kept by hand; the tools
    show it and compare the two things that change what they print (commercial, canvas). {} when there is none."""
    f = (folder or Path()) / "project.yaml"
    out: dict = {}
    try:
        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^([A-Za-z_][A-Za-z0-9_]*)\s*:\s*(.*?)\s*(?:#.*)?$", line)
            if m and m.group(2):
                out[m.group(1)] = m.group(2).strip().strip("\"'")
    except OSError:
        return {}
    return out


def first_shot_sha(seg: dict) -> str:
    """Fingerprint of what a segment's first shot says (framing, action, performance, lines)."""
    shot = (seg.get("shots") or [{}])[0]
    said = [str(d.get("text", "")) for d in shot.get("dialogue") or []]
    return text_sha(json.dumps([shot.get("framing"), shot.get("action"), shot.get("performance"), said], ensure_ascii=False))


def unread_first_shots(raw: dict) -> dict:
    """{segment id: why} for segments whose first shot is still, word for word, what it was when the segment before
    them was accepted with an ending that deviates from the plan. That shot was written for the planned ending; the
    prompt now opens with the observed state and goes on with an action written for another one. Said until the shot
    is edited, the segment is accepted, or the note is taken out of the storyboard by hand (the text was read and is
    right as it is)."""
    out: dict = {}
    segs = raw.get("segments") or []
    for prev, seg in zip(segs, segs[1:]):
        note = prev.get("handover_note") or {}
        if prev.get("status") != "accepted_with_deviation" or str(seg.get("status") or "").startswith("accepted") \
                or note.get("segment") != seg.get("id") or note.get("first_shot_sha") != first_shot_sha(seg):
            continue
        devs = [str(d) for d in prev.get("accepted_deviations") or []]
        out[seg["id"]] = (f"the first shot of {seg['id']} is still the text written for the planned ending of {prev['id']}, which was "
                          f"accepted with another one" + (f" ({'; '.join(devs)})" if devs else "") + f" - the prompt opens from "
                          f"what was observed and then describes an action written for the plan. Re-read {seg['id']}'s first shot "
                          f"and edit what no longer follows (read it and it is right as it is: delete \"handover_note\" from "
                          f"{prev['id']} in the storyboard)")
    return out


def failed_takes(folder: Path) -> list:
    """[(take folder name, status, error text)] of the takes below a segment's folder whose job ended without a result:
    an error on the server, no output file, or a job the server had forgotten when it was collected."""
    out = []
    if not Path(folder).is_dir():
        return out
    for rj in sorted(Path(folder).glob("*/run.json")):
        if rj.parent.name.startswith("_prev_"):
            continue
        try:
            rec = json.loads(rj.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(rec, dict) and rec.get("status") not in (None, "success"):
            out.append((rj.parent.name, str(rec.get("status")), " ".join(str(rec.get("error") or "").split())[:140]))
    return out


def pending_takes(folder: Path) -> list:
    """[(take folder name, handle.json)] of the jobs that were queued for a segment and whose result was never fetched:
    a handle without a record beside it. The job may still be running, be finished on the server, or be gone."""
    out = []
    if not Path(folder).is_dir():
        return out
    for hj in sorted(Path(folder).glob("*/handle.json")):
        if hj.parent.name.startswith("_prev_") or (hj.parent / "run.json").exists():
            continue
        try:
            h = json.loads(hj.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(h, dict) and h.get("prompt_id"):
            out.append((hj.parent.name, h))
    return out


def stale_takes(folder: Path, sent) -> list:
    """Names of the finished takes in a segment's folder that were made from another prompt or other references
    than the segment has now (`sent`: a Sent, or the inputs_sha of now). Takes without a recorded fingerprint cannot
    be judged and are not listed."""
    if not isinstance(sent, Sent):
        sent = Sent(sha=sent)
    return [name for name, rec in finished_takes(folder) if sent.other(rec, Path(folder) / name)]


def accepted_as_take(acc: dict, episode: Path) -> tuple[dict, Optional[Path]]:
    """The accepted take of a segment in the shape the comparisons above take: (its fingerprint as the storyboard
    records it, with the file list of its run.json when that is still there; the folder it lies in, or None)."""
    rel = Path(str(acc.get("path") or ""))
    like: dict = {"inputs_sha": acc.get("inputs_sha"), "seed": acc.get("seed")}
    if not rel.name:
        return like, None
    for base in ([Path()] if rel.is_absolute() else [Path.cwd(), Path(episode).resolve().parent.parent]):
        rec = take_record(base / rel)
        if rec is not None:
            like["media_sha256"] = rec.get("media_sha256")
            return like, (base / rel).parent
    return like, None


# ---- which take a clip is, and what the accepted take was made with -----------------------------------------
# Used where clips enter the edit (make_edl.py) and in the overview of a project (project_status.py).

VIDEO_EXT = {".mp4", ".mov", ".mkv", ".webm"}


def source_take(clip: Path, acc: dict, episode: Path) -> Path | None:
    """The file below the segment's takes folder that `clip` is a copy of (same bytes) - a clip copied into
    selects/ has no run.json beside it, the take it was copied from has."""
    rel = Path(str(acc.get("path") or ""))
    if not rel.name:
        return None
    try:
        size, digest = clip.stat().st_size, None
        for base in ([Path()] if rel.is_absolute() else [Path.cwd(), episode.resolve().parent.parent]):
            folder = (base / rel).parent.parent              # takes/<episode>/<segment>
            if not folder.is_dir():
                continue
            for cand in sorted(folder.glob("*/*")):
                if cand.suffix.lower() in VIDEO_EXT and cand.is_file() and cand.stat().st_size == size:
                    digest = digest or sha256_file(clip)
                    if sha256_file(cand) == digest:
                        return cand
            break
    except OSError:
        pass
    return None


def lines_of_take(seg: dict, episode: Path, confirmed: bool = True) -> list[str] | None:
    """The dialogue lines the accepted take speaks, as far as the records say: the lines someone confirmed by ear
    (`accepted_take.lines`, written by observe_take.py --lines-ok; left aside with confirmed=False), else the lines it
    was made with - read from the prompt kept beside it (prompt.txt in the take's folder) or, for takes made before
    prompts were kept, from the prompt file its run.json names. None when nothing can be read."""
    acc = seg.get("accepted_take") or {}
    if confirmed and isinstance(acc.get("lines"), list):     # observe_take.py --lines-ok: someone listened to the clip
        return [" ".join(str(t).split()) for t in acc["lines"]]
    rel = Path(str(acc.get("path") or ""))
    if not rel.name:
        return None
    for base in ([Path()] if rel.is_absolute() else [Path.cwd(), episode.resolve().parent.parent]):
        take = base / rel
        places = [take.parent / "prompt.txt"]
        rec = take_record(take) or {}
        if rec.get("media_json"):
            media = Path(rec["media_json"]) if Path(rec["media_json"]).is_absolute() else base / rec["media_json"]
            try:
                spec = json.loads(media.read_text(encoding="utf-8-sig"))
                places.append(media.parent / spec.get("prompt_file", f"{spec.get('segment', seg['id'])}.txt"))
            except (OSError, json.JSONDecodeError):
                pass
        for f in places:
            try:
                return [" ".join(t.split()) for t in re.findall(r"<d>\[[^\]]*\]\s*(.*?)</d>", f.read_text(encoding="utf-8"), re.S)]
            except OSError:
                continue
    return None


def sounds(text) -> tuple:
    """A line as it is spoken: punctuation and spaces dropped, Chinese characters as pinyin with their tone when
    pypinyin is installed. A line written with another character of the same sound (在 / 再) or with other punctuation
    is the same spoken line - what a take says does not change with the spelling. Without pypinyin the characters
    themselves are compared, and a respelled line counts as another line."""
    import speech
    flat = speech.norm(str(text or ""))
    try:
        from pypinyin import Style, lazy_pinyin
    except ImportError:
        return tuple(flat)
    return tuple(lazy_pinyin(ch, style=Style.TONE3)[0] if "\u4e00" <= ch <= "\u9fff" else ch for ch in flat)


def storyboard_lines(seg: dict) -> list[str]:
    """The lines of a segment as the storyboard has them now, in order."""
    return [" ".join(str(d.get("text", "")).split()) for sh in seg.get("shots", []) for d in sh.get("dialogue", [])]


def _apart(a: list[str], b: list[str]) -> tuple[list[str], list[str]]:
    """(lines of a that no line of b sounds like, lines of b that no line of a sounds like) - one for one."""
    left = list(b)
    only_a = []
    for x in a:
        hit = next((y for y in left if sounds(y) == sounds(x)), None)
        if hit is None:
            only_a.append(x)
        else:
            left.remove(hit)
    return only_a, left


def script_drift(seg: dict, episode: Path, entry: dict | None = None) -> str:
    """The storyboard's lines against the lines the accepted take speaks (lines_of_take). A subtitle shows the edit
    list's copy of a line, and that copy is taken from the storyboard whenever the entry is built: when a line was
    edited after the take was made, the film ends up showing words nobody says. Compared by sound - another spelling
    or other punctuation is no drift. `entry`, the segment's entry in the edit list: a line that has its own recording
    there (`audio`) is spoken by the recording, so the take need not say it."""
    made = lines_of_take(seg, episode)
    if made is None:
        return ""
    now = storyboard_lines(seg)
    gone, new = _apart(made, now)
    dubbed = [str(ln.get("text") or "") for ln in (entry or {}).get("lines") or [] if ln.get("audio")]
    for text in dubbed:                                      # the storyboard's new words are what the recording says
        hit = next((y for y in new if sounds(y) == sounds(text)), None)
        if hit is not None:
            new.remove(hit)
            # the take's line it replaces is the one in the same place (the second line of the segment stands for the
            # second line of the take) - not simply the first one that is still open
            place = now.index(hit)
            old = made[place] if place < len(made) else None
            if old is not None and old in gone:
                gone.remove(old)
            elif gone:
                gone.pop(0)
    if not gone and not new:
        return ""
    return ("the storyboard's lines are not the ones the accepted take was made with"
            + (f" - in the take: {' / '.join(gone)[:120]}" if gone else "") + (f" - in the storyboard now: {' / '.join(new)[:120]}" if new else "")
            + ". A subtitle shows the storyboard's words once its edit-list entry is rebuilt: put the line back as it is spoken, "
              "or rebuild the segment (build_prompts.py --only) and make its take again; if the clip does speak the line as "
              "the storyboard has it now (you listened), record that: observe_take.py <the accepted clip> --episode <storyboard> "
              "--segment <id> --lines-ok")


def subtitle_text_notes(entry: dict, seg: dict, episode: Path, free_cut: bool = False) -> list[tuple[str, str]]:
    """What the subtitles of one edit-list entry will show, against what its clip speaks and what the storyboard says
    now. The text of a subtitle is the entry's own copy of the line (`lines[].text`), taken from the storyboard when
    the entry is built - so the three can come apart:
      ('STOP', ...)  the entry shows the storyboard's words and the take was made to speak others (the line was edited
                     after the take was made, the entry rebuilt since): the film would show words nobody says
      ('WARN', ...)  the storyboard's line reads otherwise now and the entry still has what the take speaks - the edit
                     has not reached the subtitles; or the entry's text is neither (changed in the edit list by hand)
      ('note', ...)  the same words by sound, spelled differently in the storyboard now
    A line with its own recording (`audio`) is left out: the recording speaks it. [] when the take's lines cannot be
    read (a clip made elsewhere).

    `free_cut`: the entry is one of a cut made by hand (a trailer, a recap). make_edl.py never rebuilds such a list, so
    the way on is a hand edit of the entry - and a line of the storyboard the entry shows no subtitle for is the
    maker's choice there (a note), not an entry that fell behind."""
    made = lines_of_take(seg, episode)
    if made is None:
        return []
    now = storyboard_lines(seg)
    heard = isinstance((seg.get("accepted_take") or {}).get("lines"), list)       # confirmed by ear (--lines-ok)
    prompted = (lines_of_take(seg, episode, confirmed=False) or []) if heard else []
    shown = [(" ".join(str(ln.get("text") or "").split()), bool(ln.get("audio"))) for ln in entry.get("lines") or []]
    again = f"make_edl.py ... --pick {entry.get('id')}={entry.get('video')}, then retime_subtitles.py"
    if free_cut:                                             # make_edl.py refuses to build a free cut again
        again = (f"edit the \"lines\" of entry {entry.get('id')} by hand in the edit list (a free cut is not rebuilt by "
                 f"make_edl.py), then retime_subtitles.py")
    out: list[tuple[str, str]] = []
    left_made, left_now = list(made), list(now)
    unheard, _ = _apart(made, [x for x, _d in shown])          # lines of the take that no subtitle of this entry shows
    kept = []                                                # shown, spoken by the take, and no longer in the storyboard
    for text, dubbed in shown:
        spoken = next((y for y in left_made if sounds(y) == sounds(text)), None)
        board = next((y for y in left_now if sounds(y) == sounds(text)), None)
        if board is not None:
            left_now.remove(board)
        if spoken is not None:
            left_made.remove(spoken)
        if dubbed:
            continue
        if spoken is not None:
            if board is None:
                kept.append(text)
            elif board != text:
                out.append(("note", f"the storyboard spells this line \"{board[:60]}\" now, the subtitle shows \"{text[:60]}\" (the same "
                                    f"words by sound). Rebuild the entry to take the new spelling: {again}"))
            continue
        if board is not None:
            out.append(("STOP", f"the subtitle shows \"{text[:60]}\" - the storyboard's line as it is now - and the clip was made to "
                                f"speak " + (" / ".join(f'"{m[:60]}"' for m in unheard) or "other words")
                        + ": the film would show words nobody says. Make the take again with the new line (build_prompts.py "
                          "--only, new drafts with their own --tag), or put the storyboard's line back and rebuild this entry "
                          "(make_edl.py ... --pick); if the clip does speak the new words, record it: observe_take.py <the "
                          "accepted clip> --episode <storyboard> --segment <id> --lines-ok"))
        elif any(sounds(y) == sounds(text) for y in prompted):
            # the words of the take's prompt, in an entry built before the clip was heard to say something else
            out.append(("WARN", f"the subtitle shows \"{text[:60]}\" - the words of the take's prompt - and the clip was confirmed "
                                f"to speak " + (" / ".join(f'"{m[:60]}"' for m in unheard) or "other words")
                        + f" (observe_take.py --lines-ok): this entry was built before that. Rebuild it: {again}"))
        else:
            out.append(("WARN", f"the subtitle text \"{text[:60]}\" is neither what the take was made to speak ("
                                + (" / ".join(f'"{m[:40]}"' for m in made) or "no line") + ") nor the storyboard's line: it was "
                                "changed in the edit list, or this entry was built for an earlier take. Subtitles are written "
                                f"from the edit list, so this is what the film shows - to take the storyboard's words: {again}; "
                                "if these words are meant to stay, write them into the storyboard"))
    if left_now and kept:                                    # edited in the storyboard, the entry still as the take speaks
        out.append(("WARN", "the storyboard's line reads " + " / ".join(f'"{b[:60]}"' for b in left_now) + " now; this entry was "
                            "built before that and its subtitle still shows " + " / ".join(f'"{x[:60]}"' for x in kept)
                            + ", which is what the clip speaks. The change is not in the film: project_status.py names the ways on "
                              "(make the take again, or put the line back)"))
    elif left_now and not any(level != "note" for level, _ in out):
        if free_cut:
            out.append(("note", "the storyboard has " + " / ".join(f'"{b[:60]}"' for b in left_now) + ", and this entry shows no "
                                "subtitle for it - in a cut made by hand that is the maker's choice (the line was taken out of "
                                "the entry, or written after the cut was made). To show it: add the line to the entry's "
                                "\"lines\" in the edit list, then retime_subtitles.py"))
        else:
            out.append(("WARN", "the storyboard has " + " / ".join(f'"{b[:60]}"' for b in left_now) + ", and no subtitle of this entry "
                                f"shows it (a line written after the entry was built). Rebuild the entry: {again}"))
    return out


def storyboard_of(edl: dict, edl_path: Path) -> tuple[dict | None, Path | None]:
    """The storyboard an edit list was made from (its `episode`), read; (None, None) when it cannot be found."""
    named = edl.get("episode")
    places = [Path(named)] if named else []
    places += [Path(edl_path).parent / Path(named).name] if named else []
    places += [Path("episodes") / f"{edl.get('name', '')}.json"]
    for cand in places:
        try:
            raw = json.loads(cand.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(raw, dict):
            import storyboard                                # a slip in the file ends in one line, not in a traceback
            said = storyboard.raw_problem(raw)               # in the tool that reads the lines from it
            if said:
                raise storyboard.StoryboardError(f"{cand.as_posix()}: {said}")
            return raw, cand
    return None, None


def english_from_storyboard(edl: dict, edl_path: Path, differing: list | None = None) -> tuple[int, list[str]]:
    """Bring the second-language text (`en`) of every line of an edit list up to the storyboard's: (lines changed,
    sentences to print). `en` is subtitle text only - it is in no prompt and no clip speaks it -, so the storyboard's
    wording can be taken whenever the Chinese line is still the same line. A line worded differently in the edit list
    than in the storyboard is left alone and named - and added to `differing` as (entry id, its text), for the caller
    that has to say WHERE its English text is to be written. Changes `edl` in place; nothing happens when the
    storyboard cannot be read."""
    raw, _ep_path = storyboard_of(edl, edl_path)
    if raw is None:
        return 0, []
    by_id = {s.get("id"): s for s in raw.get("segments", []) if isinstance(s, dict)}
    changed, notes = 0, []
    for entry in edl.get("segments", []):
        seg = by_id.get(entry.get("segment") or entry.get("id"))
        if seg is None:
            continue
        said = [d for sh in seg.get("shots") or [] if isinstance(sh, dict) for d in sh.get("dialogue") or [] if isinstance(d, dict)]
        left = list(said)
        for ln in entry.get("lines") or []:
            same = next((d for d in left if str(d.get("text") or "").strip() == str(ln.get("text") or "").strip()), None)
            if same is None:
                if differing is not None:
                    differing.append((str(entry.get("id")), str(ln.get("text") or "")))
                if any(d.get("en") for d in said) and not ln.get("en"):
                    notes.append(f"{entry.get('id')}: \"{str(ln.get('text'))[:16]}\" is worded differently in the storyboard, so its "
                                 f"English text was not taken from there - write \"en\" on this line in the edit list")
                continue
            left.remove(same)
            new = str(same.get("en") or "").strip()
            if new and new != str(ln.get("en") or "").strip():
                ln["en"] = new
                changed += 1
    return changed, notes


def subtitles_against_script(edl: dict, edl_path: Path) -> list[tuple[str, str, str]]:
    """subtitle_text_notes for every entry of an edit list: [(level, segment id, sentence)]. [] when the storyboard
    cannot be read."""
    raw, ep_path = storyboard_of(edl, edl_path)
    if raw is None:
        return []
    by_id = {s.get("id"): s for s in raw.get("segments", [])}
    out = []
    for entry in edl.get("segments", []):
        seg = by_id.get(entry.get("segment") or entry.get("id"))       # "segment": a second entry cut from one segment
        if seg is None or not str(seg.get("status") or "").startswith("accepted"):
            continue
        out += [(level, str(entry.get("id")), why)
                for level, why in subtitle_text_notes(entry, seg, ep_path, bool(edl.get("free_cut")))]
    return out


def accepted_clip(acc: dict, episode: Path) -> Path | None:
    """The file a segment records as its accepted take, None when the record names none or the file is gone."""
    rel = Path(str((acc or {}).get("path") or ""))
    if not rel.name:
        return None
    for base in ([Path()] if rel.is_absolute() else [Path.cwd(), Path(episode).resolve().parent.parent]):
        if (base / rel).is_file():
            return base / rel if rel.is_absolute() or base != Path.cwd() else rel
    return None


def accepted_record(acc: dict, episode: Path) -> dict | None:
    """run.json of the take a segment records as accepted, None when it cannot be found."""
    rel = Path(str(acc.get("path") or ""))
    if not rel.name:
        return None
    for base in ([Path()] if rel.is_absolute() else [Path.cwd(), Path(episode).resolve().parent.parent]):
        rec = take_record(base / rel)
        if rec is not None:
            return rec
    return None


def edit_against_storyboard(edl: dict, edl_path: Path) -> list[str]:
    """The clips of an edit list against the takes the storyboard records as accepted NOW - one sentence per segment
    whose clip is not the accepted take nor a clean second pass of it. An edit list made before the takes were
    accepted (a rough cut) carries no warning of its own; this looks again. [] when the storyboard cannot be read or
    no segment of it has an accepted take (an episode made without observe_take.py)."""
    raw, ep_path = storyboard_of(edl, edl_path)
    if not isinstance(raw, dict) or not any((s.get("accepted_take") or {}).get("path") for s in raw.get("segments", [])):
        return []
    by_id = {s.get("id"): s for s in raw.get("segments", [])}
    out = []
    for entry in edl.get("segments", []):
        if isinstance(entry.get("card"), dict):               # a card (add_titles.py): picture the storyboard does not plan
            continue
        seg = by_id.get(entry.get("segment") or entry.get("id"))       # "segment": a second entry cut from one segment
        if seg is None:
            out.append(f"{entry.get('id')}: the storyboard {ep_path} has no such segment any more")
            continue
        clip = Path(str(entry.get("video") or ""))
        if not clip.is_file():
            clip = Path(edl_path).parent / clip
        if not clip.is_file():
            continue                                         # the mix stops on a missing clip by itself
        level, why = provenance(seg, clip, ep_path)
        if level == "WARN":
            out.append(f"{entry['id']}: {why}")
    in_edit = {e.get("segment") or e.get("id") for e in edl.get("segments", [])}
    absent = [s["id"] for s in raw.get("segments", []) if s.get("id") not in in_edit]
    if absent and not edl.get("free_cut"):                   # a cut of its own (a trailer) leaves segments out on purpose
        out.append(f"the storyboard has {len(raw.get('segments', []))} segment(s), the edit list {len(in_edit)}: "
                   f"{', '.join(absent)} {'is' if len(absent) == 1 else 'are'} not in the film - run make_edl.py again once "
                   f"{'it has' if len(absent) == 1 else 'they have'} a clip")
    return out


def provenance(seg: dict, clip: Path, episode: Path) -> tuple[str, str]:
    """Is this clip the take the storyboard records as accepted, or a second pass of it (same prompt, references
    and seed)? ('', '') when it is; ('WARN', why) when its record says it is something else or the segment has no
    accepted take; ('note', why) when nothing says what the file was made from. The edit is built either way."""
    acc = seg.get("accepted_take") or {}
    if not str(seg.get("status") or "").startswith("accepted") or not acc:
        return "WARN", ("the storyboard records no accepted take for this segment (observe_take.py writes it) - "
                        "nothing says this clip is the one that was chosen")
    try:
        if sha256_file(clip) == acc.get("sha256"):
            return "", ""
    except OSError:
        pass
    rec, made_in = take_record(clip), clip.parent.name
    if rec is None:                                          # a copy in selects/: find the take it was copied from
        src = source_take(clip, acc, episode)
        if src is not None:
            rec, made_in = take_record(src), src.parent.name
    was = Path(str(acc.get("path") or "?")).parent.name
    if rec and rec.get("inputs_sha") and acc.get("inputs_sha"):
        if rec["inputs_sha"] == acc["inputs_sha"] and (acc.get("seed") is None or rec.get("seed") == acc.get("seed")):
            second = bool(rec.get("second_pass") or rec.get("from_latent")) or "refine" in Path(str(rec.get("workflow") or "")).name \
                or "_refine" in made_in
            if not second:                                   # same prompt and seed, no second pass: the same settings too?
                base = accepted_record(acc, episode) or {}
                mine, theirs = comparable_settings(rec), comparable_settings(base)
                if rec.get("first_pass") and base.get("first_pass") and mine != theirs:
                    other = [x for x in mine if x not in theirs]
                    return "WARN", (f"{made_in} has the prompt, the references and the seed of the accepted take ({was}) but was made "
                                    f"with other settings ({'; '.join(other)[:200] or 'see its run.json'}): with other steps, sampler or "
                                    f"canvas the same seed gives another take, not a second pass of the accepted one. If this is the "
                                    f"one you want in the film, accept it with observe_take.py")
            if second:                                       # ... of that take: by the same model, on the same first pass?
                odd = second_pass_mismatch(rec, accepted_record(acc, episode) or {})
                if odd and rec.get("from_latent"):
                    return "WARN", (f"{made_in} continues the accepted take ({was}) from its kept latent, but not with the model that "
                                    f"made it: {'; '.join(odd)[:400]}. What the second pass added was drawn by another model than the "
                                    f"take - compare it with the take before it goes into the film, or run the second pass again with "
                                    f"the take's own settings (project_status.py prints that command)")
                if odd:
                    return "WARN", (f"{made_in} has the prompt, the references and the seed of the accepted take ({was}), but "
                                    f"{'; '.join(odd)[:400]}: what it refined is another take than the accepted one. Run the second "
                                    f"pass on the accepted take itself (project_status.py prints that command), or accept this clip "
                                    f"with observe_take.py if it is the one you want")
            if rec.get("warnings"):                          # submitted although the preview warned (another canvas, length ...)
                return "WARN", (f"{made_in} is a second pass of the accepted take ({was}), but it was submitted in spite of a warning: "
                                f"{str(rec['warnings'][0])[:300]}")
            return "", ""                                    # a second pass of the accepted take
        why = ("another seed" if rec["inputs_sha"] == acc["inputs_sha"] else "another prompt or other references")
        return "WARN", (f"this is not the accepted take ({was}) nor a refine of it: {made_in} was made with {why} "
                        f"(seed {rec.get('seed', '?')}; accepted: seed {acc.get('seed', '?')})")
    return "note", (f"cannot tell what this file was made from: it is not the accepted take ({was}) byte for byte, has no "
                    f"run.json beside it and is not a copy of a take in that segment's folder. Expected for a clip finished in "
                    f"another tool (upscaled, interpolated); otherwise pick the file with --pick")
