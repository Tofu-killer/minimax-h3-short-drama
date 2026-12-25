"""Storyboard data model + validation.

One Segment == one H3 generation (4–15 s) == one API call.
Field design merges huobao-drama's storyboard-breaker skill, Hailuo-AI-Short-Drama-Studio's
director agent, and MiniMax's official six-column shot table
(Shot ID & Duration | Continuity Handoff | Reference Anchors | Hook Type | Per-Second Directives | Audio & Dialogue Track).
"""
from __future__ import annotations

import json
import re
from dataclasses import MISSING, dataclass, field, asdict, fields, replace
from pathlib import Path
from typing import Optional

from takes import text_sha as _state_sha      # one definition of the fingerprint of a hand-over state

CHARS_PER_SECOND = 4.5      # huobao rule: dialogue chars / 4.5 + 2 s acting margin
ACTING_MARGIN = 2.0


class StoryboardError(ValueError):
    """The file cannot be read as a storyboard, or names something it does not hold: a required field is missing, a
    list holds something that is not an object, a segment refers to an id that is in none of the lists. Scripts print
    it as one line (h3lib/guard.py); validate_episode.py lists it as a problem."""


def _named(items, wanted: str, kind: str):
    found = next((x for x in items if x.id == wanted), None)
    if found is None:
        have = ", ".join(str(x.id) for x in items) or "none"
        raise StoryboardError(f"the storyboard refers to the {kind} \"{wanted}\", which is not in its \"{kind}s\" list (it holds: "
                              f"{have}) - a mistyped id, or an entry that was never added")
    return found


@dataclass
class Character:
    id: str
    name: str
    identity_phrase: str            # what tells this person apart at a glance, as "a <who> with <features>": hair, main
                                    # garment and colour, one marker (about 12-25 words). Goes into every prompt.
    voice_phrase: str = ""          # e.g. "a woman in her late twenties with a low, slightly husky voice"
    reference_images: list[str] = field(default_factory=list)   # face / outfit / full-body
    voice_reference: Optional[str] = None                        # 2–15 s clean speech
    name_en: str = ""               # English name for people reading the files (prompts never use a person's name)
    sheet_phrase: str = ""          # the long look used only to GENERATE the reference pictures (face structure, build,
                                    # height ...). Never written into a video prompt.
    pronoun: str = ""               # "he" | "she" | "they": for the builder's own sentences ("closes his lips"); default: read
                                    # from the head of identity_phrase (man / woman ...), else "they"
    short_phrase: str = ""          # how prompts call this person after the first mention, e.g. "the grey-haired doctor in the
                                    # white coat"; default: "the" + the head of identity_phrase ("the man in his fifties")
    variants: dict = field(default_factory=dict)   # other looks of the SAME person (a costume, an age): {name: {"identity_phrase",
                                    # "short_phrase", "reference_images" [the frozen face first, then this look's full body],
                                    # "outfit" (what is worn instead - the picture is an edit of the frozen full body) or "edit"
                                    # (a sentence of one's own for that edit), "sheet_phrase" (the long look, for frame prompts)}}.
                                    # A segment puts one on with "wardrobe": {"<character id>": "<name>"}


@dataclass
class Scene:
    id: str
    name: str
    description: str                # written once, pasted unchanged
    reference_images: list[str] = field(default_factory=list)
    name_en: str = ""               # English label used inside prompts; default: `name` if ASCII, else derived from the id


@dataclass
class Prop:
    id: str
    name: str
    description: str
    reference_images: list[str] = field(default_factory=list)
    rarity: Optional[str] = None     # 三角洲 loot tier: red/gold/purple/blue/green/white; overlaid in post, not rendered
    name_en: str = ""               # English label used inside prompts; default: `name` if ASCII, else derived from the id


@dataclass
class Dialogue:
    speaker: str                    # character id, or "narrator"
    language: str                   # "Chinese" / "English" ...
    text: str
    delivery: str = ""              # "softly", "calm and quiet", ...
    offscreen: bool = False         # voice-over -> lips closed
    en: str = ""                    # optional English subtitle for this line (--bilingual); never spoken, never in the prompt
    after_line: str = ""            # optional sentence: what the speaker does right after the words end
                                    # ("He closes his lips and looks down at {prop_folder}."); default: closes the lips


@dataclass
class Shot:
    index: int
    start: float                    # seconds; shot 1 must be 0 (no timecode is written for it)
    framing: str                    # "medium shot", "over-the-shoulder close-up" ...
    camera: str                     # one dominant move, official vocabulary
    action: str                     # starting state -> movement -> ending state
    dialogue: list[Dialogue] = field(default_factory=list)
    on_screen_characters: list[str] = field(default_factory=list)
    lens: str = ""                  # optional: "35mm, shallow depth of field" / "wide 24mm, deep focus"
    lighting: str = ""              # optional: key/fill direction, practicals, colour temperature for THIS shot
    performance: str = ""           # optional: trigger -> reception -> one response -> settled state (observable cues)
    sound_cue: str = ""             # optional: one diegetic sound tied to an action in this shot
    end_hold: bool = False          # optional: last shot settles 0.5 s then holds 1 s (trimmed at assembly)
    keyframe: Optional[str] = None  # optional (ref2va, shots 2..): a picture of the frame this shot starts on
    keyframe_note: str = ""         # optional: what that picture shows, for the definition line


@dataclass
class Segment:
    id: str
    duration: int                   # 4..15
    scene_id: str
    character_ids: list[str]
    shots: list[Shot]
    soundscape: str                 # 1–4 concrete sentences
    music: str = "N/A"              # "N/A" when scoring in post
    prop_ids: list[str] = field(default_factory=list)
    mode: str = "ref2va"            # ref2va | i2va | fl2va | t2va
    first_frame: Optional[str] = None
    last_frame: Optional[str] = None
    style: str = "Live-action, cinematic"
    continuity: str = ""            # inherited state from previous segment
    end_state: str = ""             # named end state for the next segment
    hook_type: str = ""             # hook / setup / turn / cliffhanger (planning label, never written into the prompt)
    summary: str = ""               # optional: one English sentence saying what happens, {asset_id} placeholders allowed
    use_scene_reference: bool = True   # False: do not attach the scene picture (it halves camera movement); the description carries the place
    character_refs: dict = field(default_factory=dict)   # {character_id: how many of its reference pictures to attach HERE};
                                    # default all (at most 3). 1 = the face only, 0 = none (the person is written in words)
    wardrobe: dict = field(default_factory=dict)   # {character_id: name of one of that character's `variants`}: the look
                                    # worn in THIS segment (phrases and reference pictures come from the variant). One look
                                    # per person per segment; absent = the character's own entry
    negatives: str = ""             # one positive lock ("The corridor behind them stays empty."), never a bare "no X"
    # -- written back after generation (observe_take.py); optional ------------------------------------
    status: str = "planned"         # planned | generated | accepted | accepted_with_deviation | rejected
    observed_end_state: str = ""    # where the ACCEPTED take really ends, read from its frames - never copied from the plan
    observation_confidence: str = ""   # low | medium | high
    accepted_take: Optional[dict] = None   # {"path", "sha256"} + what the take was made from: "inputs_sha" (prompt and
                                    # references), "opens_from" {"segment", "source", "sha"} (the state of the previous segment
                                    # it opens from), "cut_checked" (sha of that state when the join was confirmed by eye)
    accepted_deviations: list[str] = field(default_factory=list)   # what differs from the plan and was accepted anyway


@dataclass
class Episode:
    title: str
    ratio: str                      # "9:16"
    style: str
    characters: list[Character]
    scenes: list[Scene]
    segments: list[Segment]
    props: list[Prop] = field(default_factory=list)
    synopsis: str = ""
    stagings: list[dict] = field(default_factory=list)   # opening positions per scene visit, see blocking_sentence()
    previous_episode: dict = field(default_factory=dict)  # written by new_episode.py: where the episode before this one ended

    # -- helpers ------------------------------------------------------------
    def char(self, cid: str, seg: "Segment | None" = None) -> Character:
        """The character - as dressed in `seg` when the segment's `wardrobe` puts one of the character's variants on:
        the variant's phrases and pictures in place of the entry's own, everything else (name, voice) unchanged."""
        c = _named(self.characters, cid, "character")
        worn = getattr(seg, "wardrobe", None) if seg is not None else None
        # a `wardrobe` or `variants` that is not an object is the validator's to report (wardrobe_problems), not a crash here
        look = c.variants.get(worn.get(cid) or "") if isinstance(worn, dict) and isinstance(worn.get(cid), str) \
            and isinstance(c.variants, dict) else None
        if not isinstance(look, dict):
            return c
        return replace(c, **{k: look[k] for k in ("identity_phrase", "short_phrase", "reference_images") if look.get(k)})

    def scene(self, sid: str) -> Scene:
        return _named(self.scenes, sid, "scene")

    def prop(self, pid: str) -> Prop:
        return _named(self.props, pid, "prop")

    def total_duration(self) -> int:
        return sum(s.duration for s in self.segments)


# ---------------------------------------------------------------- (de)serialisation

def _from_dict(cls, d, where: str = ""):
    what = cls.__name__.lower()
    where = where or what
    if not isinstance(d, dict):
        raise StoryboardError(f"{where}: a {what} is an object ({{ ... }}), found {type(d).__name__} ({str(d)[:40]!r})")
    names = {f.name for f in fields(cls)}
    need = [f.name for f in fields(cls) if f.default is MISSING and f.default_factory is MISSING]
    lacking = [n for n in need if n not in d]
    if lacking:
        raise StoryboardError(f"{where}: required field(s) missing: {', '.join(lacking)} (a {what} needs "
                              f"{', '.join(need)}; assets/episode.schema.json describes each)")
    for f in fields(cls):                   # a number written as text, one id where a list of ids belongs: said in words
        if f.name not in d:
            continue
        v, kind = d[f.name], str(f.type).replace("Optional[", "").rstrip("]") if str(f.type).startswith("Optional[") else str(f.type)
        if v is None and str(f.type).startswith("Optional["):
            continue
        ok, want = True, ""
        if kind == "str":
            ok, want = isinstance(v, str), "text"
        elif kind == "int":
            ok, want = (isinstance(v, int) and not isinstance(v, bool)) or (isinstance(v, float) and v == int(v)), "a whole number"
        elif kind == "float":
            ok, want = isinstance(v, (int, float)) and not isinstance(v, bool), "a number"
        elif kind == "bool":
            ok, want = isinstance(v, bool), "true or false"
        elif kind == "list[str]":
            ok, want = isinstance(v, list) and all(isinstance(x, str) for x in v), "a list of texts ([\"...\", ...])"
        if not ok:
            raise StoryboardError(f"{where}: \"{f.name}\" is {want}, found {type(v).__name__} ({json.dumps(v, ensure_ascii=False)[:40]})")
    return cls(**{k: v for k, v in d.items() if k in names})


def _list(raw: dict, key: str, where: str, required: bool = True) -> list:
    """raw[key] as a list - missing (when required) or of another type is said in words."""
    if key not in raw or raw[key] is None:
        if required:
            raise StoryboardError(f"{where}: required field missing: {key}")
        return []
    if not isinstance(raw[key], list):
        raise StoryboardError(f"{where}: \"{key}\" is a list ([ ... ]), found {type(raw[key]).__name__}")
    return raw[key]


def _resolve(base: Path, src: Optional[str]) -> Optional[str]:
    """Local asset paths are relative to the episode JSON's folder. A path that only exists relative to the
    folder the script is run from (the project root, e.g. "bible/chars/a.png" with the JSON in episodes/) is
    accepted as well. URLs / mm_file:// / data: pass through."""
    if not src or src.startswith(("http://", "https://", "mm_file://", "data:")) or Path(src).is_absolute():
        return src
    if not (base / src).exists() and Path(src).exists():
        return str(Path(src).resolve())
    return str((base / src).resolve())


def _one_path(owner: dict, key: str, where: str) -> Optional[str]:
    """A field that names ONE file. A list there (["bible/a.png"]) used to end in a traceback further down."""
    value = owner.get(key)
    if value is not None and not isinstance(value, str):
        raise StoryboardError(f"{where}: \"{key}\" is one file path (a text in quotes), found {type(value).__name__} "
                              f"({str(value)[:40]!r})")
    return value


def unknown_fields(raw: dict) -> list[str]:
    """Field names the loader does not know. They are dropped when the file is read, so a typo ("endhold",
    "use_scene_referense") silently turns a setting off - say so. Names starting with _ or $ are comments."""
    import difflib
    out: list[str] = []

    def check(where: str, d, known: set[str]) -> None:
        if not isinstance(d, dict):
            return
        for k in d:
            if k in known or str(k).startswith(("_", "$")):
                continue
            near = difflib.get_close_matches(str(k), sorted(known), n=2, cutoff=0.6)
            out.append(f"{where}: WARN unknown field {k!r} is ignored"
                       + (" - did you mean " + " or ".join(repr(x) for x in near) + "?" if near else ""))

    names = lambda cls: {f.name for f in fields(cls)}          # noqa: E731
    check("episode", raw, {"title", "ratio", "style", "synopsis", "characters", "scenes", "props", "segments", "stagings",
                           "previous_episode"})
    for c in raw.get("characters", []) or []:
        check(f"character {c.get('id', '?')}", c, names(Character))
        for vname, look in (c.get("variants") or {}).items() if isinstance(c.get("variants"), dict) else []:
            if isinstance(look, dict):
                check(f"character {c.get('id', '?')} variant {vname}", look, VARIANT_FIELDS)
    for sc in raw.get("scenes", []) or []:
        check(f"scene {sc.get('id', '?')}", sc, names(Scene))
    for pr in raw.get("props", []) or []:
        check(f"prop {pr.get('id', '?')}", pr, names(Prop))
    for seg in raw.get("segments", []) or []:
        check(f"segment {seg.get('id', '?')}", seg, names(Segment) | {"first_frame_prompt"})
        for sh in seg.get("shots", []) or []:
            check(f"segment {seg.get('id', '?')} shot {sh.get('index', '?')}", sh, names(Shot) | {"keyframe_prompt"})
            for d in sh.get("dialogue", []) or []:
                check(f"segment {seg.get('id', '?')} shot {sh.get('index', '?')} dialogue", d, names(Dialogue))
    return out


def _not_a_take(where: str, value) -> str:
    return (f"{where}: \"accepted_take\" is an object ({{\"path\": ..., \"sha256\": ...}} - observe_take.py writes it; take the "
            f"field out for a segment without an accepted take), found {type(value).__name__} ({str(value)[:40]!r})")


def _staging_shape(st: dict, k: int) -> str:
    """'' - or what one entry of "stagings" holds in another shape than the prompt builder reads."""
    where = f"staging {k} ({st.get('scene_id')}/{st.get('segment')})"
    places, later = st.get("places"), st.get("enters_later")
    if places is not None and not (isinstance(places, list) and all(isinstance(x, dict) for x in places)):
        return (f"{where}: \"places\" is a list of objects ([{{\"character\": ..., \"at\": ...}}, ...]), found "
                f"{type(places).__name__} ({str(places)[:40]!r})")
    if later is not None and not (isinstance(later, list) and all(isinstance(x, str) for x in later)):
        return (f"{where}: \"enters_later\" is a list of character ids ([\"...\", ...]), found {type(later).__name__} "
                f"({str(later)[:40]!r})")
    return ""


def raw_problem(raw) -> str:
    """'' - or the first place where the plain JSON of a storyboard has another shape than the tools that read it as
    plain JSON count on (the stills plan, the edit list, the subtitle checks): a text where a list of objects belongs,
    a list where one file path belongs. They ended in a traceback there. Fields that are MISSING are not this function's
    business - an outline has no segments yet, and plan_stills.py works from it; load_episode() and validate_episode.py
    say everything else."""
    if not isinstance(raw, dict):
        return f"the file holds a {type(raw).__name__}, not an object with title / ratio / characters / scenes / segments"

    def objects(owner: dict, key: str, where: str, one: str) -> str:
        value = owner.get(key)
        if value is None:
            return ""
        if not isinstance(value, list):
            return f"{where}: \"{key}\" is a list ([ ... ]), found {type(value).__name__}"
        odd = next((x for x in value if not isinstance(x, dict)), None)
        return "" if odd is None else f"{where}: a {one} is an object ({{ ... }}), found {type(odd).__name__} ({str(odd)[:40]!r})"

    def texts(owner: dict, key: str, where: str) -> str:
        value = owner.get(key)
        if value is None or (isinstance(value, list) and all(isinstance(x, str) for x in value)):
            return ""
        return f"{where}: \"{key}\" is a list of texts ([\"...\", ...]), found {type(value).__name__} ({str(value)[:40]!r})"

    def one_path(owner: dict, key: str, where: str) -> str:
        value = owner.get(key)
        return "" if value is None or isinstance(value, str) else (
            f"{where}: \"{key}\" is one file path (a text in quotes), found {type(value).__name__} ({str(value)[:40]!r})")

    for key, one in (("characters", "character"), ("scenes", "scene"), ("props", "prop"), ("segments", "segment"),
                     ("stagings", "staging")):
        said = objects(raw, key, "episode", one)
        if said:
            return said
        for x in raw.get(key) or []:
            where = f"{one} {x.get('id', '?')}"
            if key != "stagings" and "id" in x and not isinstance(x["id"], str):
                return f"{where}: \"id\" is text, found {type(x['id']).__name__} ({str(x['id'])[:40]!r})"
            if key in ("characters", "scenes", "props"):
                said = texts(x, "reference_images", where)
                if said:
                    return said
        for k, st in enumerate(raw.get(key) or [] if key == "stagings" else [], 1):
            said = _staging_shape(st, k)
            if said:
                return said
    for seg in raw.get("segments") or []:
        where = f"segment {seg.get('id', '?')}"
        said = objects(seg, "shots", where, "shot") or texts(seg, "character_ids", where) or texts(seg, "prop_ids", where) \
            or one_path(seg, "first_frame", where) or one_path(seg, "last_frame", where)
        if said:
            return said
        if seg.get("accepted_take") is not None and not isinstance(seg["accepted_take"], dict):
            return _not_a_take(where, seg["accepted_take"])
        for n, shot in enumerate(seg.get("shots") or [], 1):
            at = f"{where} shot {shot.get('index', n)}"
            said = objects(shot, "dialogue", f"{at} dialogue", "dialogue") or one_path(shot, "keyframe", at)
            if said:
                return said
    return ""


def read_checked(path: str | Path) -> dict:
    """The storyboard as plain JSON, for a tool that reads it that way. A shape it cannot work with (raw_problem) is a
    StoryboardError: the guard every script runs through says it in one line and names validate_episode.py."""
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    said = raw_problem(raw)
    if said:
        raise StoryboardError(f"{Path(path).as_posix()}: {said}")
    return raw


def load_episode(path: str | Path) -> Episode:
    path = Path(path)
    base = path.parent
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise StoryboardError(f"{path} is not a storyboard: the file holds a {type(raw).__name__}, not an object with "
                              f"title / ratio / characters / scenes / segments")
    lacking = [k for k in ("title", "ratio") if k not in raw]
    if lacking:
        raise StoryboardError(f"episode: required field(s) missing: {', '.join(lacking)} - is {path} a storyboard? (an edit list "
                              f"and a ComfyUI workflow are other files)")
    label = lambda kind, x: f"{kind} {x.get('id', '?') if isinstance(x, dict) else '?'}"          # noqa: E731
    characters = [_from_dict(Character, c, label("character", c)) for c in _list(raw, "characters", "episode")]
    scenes = [_from_dict(Scene, s, label("scene", s)) for s in _list(raw, "scenes", "episode")]
    props = [_from_dict(Prop, p, label("prop", p)) for p in _list(raw, "props", "episode", required=False)]
    for obj in (*characters, *scenes, *props):
        obj.reference_images = [_resolve(base, i) for i in obj.reference_images]
    for c in characters:                               # the pictures of a character's other looks
        for look in (c.variants or {}).values() if isinstance(c.variants, dict) else []:
            if isinstance(look, dict) and isinstance(look.get("reference_images"), list):
                look["reference_images"] = [_resolve(base, i) for i in look["reference_images"]]
    for c in characters:                               # (a voice_reference that is no text was refused by _from_dict above)
        c.voice_reference = _resolve(base, c.voice_reference)
    segments = []
    for s in _list(raw, "segments", "episode"):
        seg_at = label("segment", s)
        if not isinstance(s, dict):
            raise StoryboardError(f"{seg_at}: a segment is an object ({{ ... }}), found {type(s).__name__} ({str(s)[:40]!r})")
        s = {**s, "first_frame": _resolve(base, _one_path(s, "first_frame", seg_at)),
             "last_frame": _resolve(base, _one_path(s, "last_frame", seg_at))}
        if s.get("accepted_take") is not None and not isinstance(s["accepted_take"], dict):
            raise StoryboardError(_not_a_take(seg_at, s["accepted_take"]))
        s.pop("first_frame_prompt", None)   # LLM-stage field, not needed at generation time
        s.setdefault("style", raw.get("style", "Live-action, cinematic"))   # episode style is the default for every segment
        shots = []
        for n, sh in enumerate(_list(s, "shots", seg_at), 1):
            shot_at = f"{seg_at} shot {sh.get('index', n) if isinstance(sh, dict) else n}"
            if not isinstance(sh, dict):
                raise StoryboardError(f"{shot_at}: a shot is an object ({{ ... }}), found {type(sh).__name__} ({str(sh)[:40]!r})")
            dl = [_from_dict(Dialogue, d, f"{shot_at} dialogue") for d in _list(sh, "dialogue", shot_at, required=False)]
            shots.append(_from_dict(Shot, {**sh, "dialogue": dl, "keyframe": _resolve(base, _one_path(sh, "keyframe", shot_at))}, shot_at))
        segments.append(_from_dict(Segment, {**s, "shots": shots}, seg_at))
    stagings = raw.get("stagings", []) or []
    if not isinstance(stagings, list) or not all(isinstance(x, dict) for x in stagings):
        odd = stagings if not isinstance(stagings, list) else next(x for x in stagings if not isinstance(x, dict))
        raise StoryboardError(f"episode: \"stagings\" is a list of objects ([{{\"scene_id\": ..., \"segment\": ..., ...}}, ...]), "
                              f"found {type(odd).__name__} ({str(odd)[:40]!r})")
    for k, st in enumerate(stagings, 1):
        said = _staging_shape(st, k)
        if said:
            raise StoryboardError(said)
    ep = Episode(title=raw["title"], ratio=raw["ratio"], style=raw.get("style", "Live-action, cinematic"),
                 characters=characters, scenes=scenes, props=props, segments=segments,
                 synopsis=raw.get("synopsis", ""), stagings=stagings,
                 previous_episode=raw["previous_episode"] if isinstance(raw.get("previous_episode"), dict) else {})
    ep.unknown = unknown_fields(raw)            # reported by validate_episode(); not part of the stored episode
    return ep


def dump_episode(ep: Episode) -> str:
    return json.dumps(asdict(ep), ensure_ascii=False, indent=2)


# ---------------------------------------------------------------- hand-off between segments

OBSERVED = "@observed"
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z0-9_\u4e00-\u9fff-]+)\}")


def _across_episodes(ep: "Episode") -> str:
    """What to write instead of "@observed" in the first segment of an episode that follows another one."""
    before = ep.previous_episode or {}
    if not before.get("ended_with"):
        return ""
    return (f" - it reaches back inside one episode only. To go on where {before.get('storyboard') or 'the earlier episode'} "
            f"ended, write that state as text: \"continuity\": \"{str(before['ended_with'])[:300]}\"")


def frames_of_earlier_episodes(episode_path, raw: dict) -> dict:
    """{picture path as written: (segment id, the earlier storyboard, that frame's prompt)} for every first_frame,
    last_frame and keyframe of the episodes this one follows (`previous_episode.storyboard`, and the one before that
    ...). The episodes of a series share bible/ and each counts its segments from s01: a frame picture named the
    same in two of them is ONE file. An earlier storyboard that cannot be read contributes nothing."""
    import json as _json
    out: dict = {}
    here, seen = Path(episode_path), set()
    before = raw.get("previous_episode") if isinstance(raw, dict) else None
    for _ in range(60):
        name = before.get("storyboard") if isinstance(before, dict) else None
        if not name:
            break
        found = next((c for c in (Path(str(name)), here.parent / Path(str(name)).name) if c.is_file()), None)
        if found is None or found.resolve() in seen or found.resolve() == here.resolve():
            break
        seen.add(found.resolve())
        try:
            earlier = _json.loads(found.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            break
        if not isinstance(earlier, dict):
            break
        for seg in earlier.get("segments") or []:
            if not isinstance(seg, dict):
                continue
            frames = [(seg.get("first_frame"), seg.get("first_frame_prompt")), (seg.get("last_frame"), None)]
            frames += [(sh.get("keyframe"), sh.get("keyframe_prompt")) for sh in seg.get("shots") or [] if isinstance(sh, dict)]
            for pic, prompt in frames:
                if isinstance(pic, str) and pic:
                    out.setdefault(Path(pic).as_posix(), (str(seg.get("id", "?")), str(name), prompt))
        here, before = found, earlier.get("previous_episode")
    return out


def frame_name_problems(episode_path, raw: dict) -> list[str]:
    """A frame picture of this episode that an earlier episode of the series names for a frame of its own, with another
    prompt (or one of the two made without a prompt): made for this episode it replaces the earlier one's picture, and
    each run of plan_stills.py for one of the two then calls the other's frame out of date."""
    taken = frames_of_earlier_episodes(episode_path, raw)
    if not taken:
        return []
    stem = Path(episode_path).stem
    flat = lambda x: " ".join(str(x).split()) if not isinstance(x, list) else " ".join(" ".join(str(i).split()) for i in x)  # noqa: E731
    out = []
    for seg in raw.get("segments") or []:
        if not isinstance(seg, dict):
            continue
        mine = [("first_frame", seg.get("first_frame"), seg.get("first_frame_prompt")), ("last_frame", seg.get("last_frame"), None)]
        mine += [(f"shot {sh.get('index', '?')} keyframe", sh.get("keyframe"), sh.get("keyframe_prompt"))
                 for sh in seg.get("shots") or [] if isinstance(sh, dict)]
        for what, pic, prompt in mine:
            if not isinstance(pic, str) or Path(pic).as_posix() not in taken:
                continue
            sid, where, theirs = taken[Path(pic).as_posix()]
            if prompt and theirs and flat(prompt) == flat(theirs):
                continue                                     # the same picture, wanted again: one file is right
            own = Path(pic).with_name(f"{stem}_{Path(pic).name}").as_posix()
            out.append(f"segment {seg.get('id', '?')}: {what} {pic} is a frame picture of {sid} in {where} - the episodes of a "
                       f"series share bible/, and this one's picture made under that name replaces the earlier episode's. "
                       f"Give it a name of its own, e.g. {own}")
    return out


class NotObservedYet(ValueError):
    """The segment opens from the observed end of the previous one, and that take has not been accepted and
    observed yet. A normal state of the project, not a mistake in the storyboard."""


def effective_continuity(ep: "Episode", seg: "Segment", allow_planned: bool = False) -> tuple[str, str]:
    """The text that opens a segment, and where it came from.

    A `continuity` that starts with "@observed" means: open from where the previous segment's ACCEPTED take
    really ended (its observed_end_state), not from where the plan said it would end. Anything after
    "@observed" is appended (wardrobe / light notes). Returns (text, "authored" | "observed:<id>" | "planned:<id>").
    Raises ValueError when the previous take has not been observed yet (unless allow_planned, for drafts).
    """
    raw = (seg.continuity or "").strip()
    if not raw.startswith(OBSERVED):
        return raw, "authored"
    extra = raw[len(OBSERVED):].strip()
    i = next(k for k, x in enumerate(ep.segments) if x is seg)
    if i == 0:
        raise ValueError(f"segment {seg.id}: '{OBSERVED}' needs a previous segment" + _across_episodes(ep))
    prev = ep.segments[i - 1]
    if prev.observed_end_state.strip() and prev.status.startswith("accepted"):
        base, src = prev.observed_end_state.strip(), f"observed:{prev.id}"
    elif allow_planned and prev.end_state.strip():
        base, src = prev.end_state.strip(), f"planned:{prev.id}"
    else:
        raise NotObservedYet(f"segment {seg.id} opens from the observed end of {prev.id}, which has no accepted take with an "
                             f"observed_end_state yet - accept a take of {prev.id} and run observe_take.py "
                             f"(or build with --allow-planned for drafts)")
    text = f"As the video opens, {base.rstrip('. ')}."
    if extra:
        extra = extra[0].upper() + extra[1:]
        extra = extra if extra[-1] in ".!?" else extra + "."
    return (text + " " + extra).strip(), src


def handover_state(ep: "Episode", seg: "Segment", allow_planned: bool = True) -> str:
    """The state of the previous segment that a segment with an "@observed" continuity opens from right now: the
    observed end of its accepted take, else (drafts) its planned end_state. '' for an authored continuity."""
    if not (seg.continuity or "").strip().startswith(OBSERVED):
        return ""
    i = next(k for k, x in enumerate(ep.segments) if x is seg)
    if i == 0:
        return ""
    prev = ep.segments[i - 1]
    if prev.observed_end_state.strip() and prev.status.startswith("accepted"):
        return prev.observed_end_state.strip()
    return prev.end_state.strip() if allow_planned else ""


def stale_join_problems(ep: "Episode") -> list[str]:
    """An accepted take that opens from a state the previous segment no longer has: the previous segment's accepted
    take was changed (or first observed) after this one was made. Warned about until the take is re-made, or the
    cut is looked at and confirmed (observe_take.py --stale-ok records that)."""
    out = []
    for i, seg in enumerate(ep.segments):
        take = seg.accepted_take or {}
        known = {(take.get("opens_from") or {}).get("sha"), take.get("cut_checked")} - {None, ""}
        if i == 0 or not seg.status.startswith("accepted"):
            continue
        prev = ep.segments[i - 1]
        now = handover_state(ep, seg)
        if not now:
            continue
        sha = _state_sha(now)
        if known and sha not in known:
            out.append(f"segment {seg.id}: WARN its accepted take was made to open from another state than {prev.id} ends in now "
                       f"(now: \"{now[:110]}{'...' if len(now) > 110 else ''}\"). Look at the cut {prev.id} -> {seg.id}: if it "
                       f"joins, confirm it (observe_take.py <the {seg.id} take> --segment {seg.id} --as-planned or --write ... "
                       f"--stale-ok); if not, rebuild {seg.id} (build_prompts.py --only {seg.id}) and make its take again")
        elif take.get("follows_clip") and prev.status.startswith("accepted") \
                and (prev.accepted_take or {}).get("sha256") not in (None, "", take["follows_clip"]):
            # the same sentence, another clip: the take was accepted beside a clip of the segment before that is no
            # longer the accepted one
            out.append(f"segment {seg.id}: WARN it was accepted beside another clip of {prev.id} than the one accepted now ({prev.id}'s "
                       f"end state reads the same, so the prompt still fits - where exactly a hand or a shoulder is, the words do "
                       f"not say). Look at the cut {prev.id} -> {seg.id}: if it joins, confirm it (observe_take.py <the {seg.id} "
                       f"take> --segment {seg.id} --as-planned or --write ...); if not, make {seg.id}'s take again")
    return out


VARIANT_FIELDS = {"identity_phrase", "short_phrase", "reference_images", "outfit", "edit", "sheet_phrase"}


def wardrobe_problems(ep: "Episode") -> list[str]:
    """Other looks of one person (`variants` on the character) and the segments that wear them (`wardrobe`)."""
    out = []
    by_id = {c.id: c for c in ep.characters}
    for c in ep.characters:
        if c.variants and not isinstance(c.variants, dict):
            out.append(f"character {c.id}: variants must be an object {{\"<name>\": {{...}}}}")
            continue
        for name, look in (c.variants or {}).items():
            where = f"character {c.id} variant {name}"
            if not isinstance(look, dict):
                out.append(f"{where}: must be an object with identity_phrase / short_phrase / reference_images / outfit")
                continue
            if not str(look.get("short_phrase") or "").strip():
                # the short_phrase is what every mention after the first uses: an identity_phrase alone changes one sentence
                out.append(f"{where}: give it a short_phrase" + ("" if str(look.get("identity_phrase") or "").strip() else " (and an identity_phrase)")
                           + f" that names this look - without it the prompt goes on calling the person \"{designation_of(c)}\", "
                             f"the look this variant is meant to replace")
            elif not str(look.get("identity_phrase") or "").strip():
                out.append(f"{where}: WARN no identity_phrase - where the person first appears the prompt then describes the "
                           f"entry's own look (\"{c.identity_phrase[:50]}...\") and calls it \"{look.get('short_phrase')}\" afterwards. "
                           f"Write the variant's own: the same person, this garment")
            pics = look.get("reference_images")
            if pics is not None and not isinstance(pics, list):
                out.append(f"{where}: reference_images must be a list")
            elif pics and c.reference_images and not set(pics) & set(c.reference_images) \
                    and not any("face" in Path(str(x)).stem.lower() for x in pics):
                out.append(f"{where}: WARN none of its pictures is one of {c.id}'s own. Another look is the same face: list the "
                           f"frozen face picture first ({Path(c.reference_images[0]).name}) and this look's full-body picture after "
                           f"it - and make that picture by EDITING the frozen full-body (references/image-stage.md, 换装), not "
                           f"from text, or the face drifts")
            elif pics and c.reference_images and set(pics) <= set(c.reference_images) \
                    and any("face" not in Path(str(x)).stem.lower() for x in pics):
                # every picture is one of the character's own, and not only the face: the old outfit is what they show
                out.append(f"{where}: WARN its reference_images are only {c.id}'s own pictures - they show the other outfit, and "
                           f"the picture wins over the words. Keep the face picture first and put this look's full-body picture "
                           f"(an edit of the frozen one, references/image-stage.md 换装) in place of "
                           f"{', '.join(Path(str(x)).name for x in pics if 'face' not in Path(str(x)).stem.lower())}")
            elif pics and all("face" in Path(str(x)).stem.lower() for x in pics):
                out.append(f"{where}: WARN its reference_images hold a face and no full-body picture of this look - the garment is "
                           f"then drawn from the words in every segment and differs between them. Make this look's full-body "
                           f"picture (an edit of the frozen one, references/image-stage.md 换装) and list it after the face")
            elif not pics and c.reference_images:
                out.append(f"{where}: WARN no reference_images - the segments that wear it attach {c.id}'s own pictures, which show "
                           f"the other outfit, and the picture wins over the words. Make this look's full-body picture (an edit of "
                           f"the frozen one) and list it after the face")
    last: dict[str, tuple[str, str]] = {}                # character -> (look in the segment before, that segment's id)
    for i, seg in enumerate(ep.segments):
        worn = seg.wardrobe or {}
        if not isinstance(worn, dict):
            out.append(f"segment {seg.id}: wardrobe must be an object {{\"<character id>\": \"<variant name>\"}}")
            continue
        for cid, name in worn.items():
            if not isinstance(name, str):                # a list or an object where one name belongs
                out.append(f"segment {seg.id}: wardrobe gives {cid} {json.dumps(name, ensure_ascii=False)[:60]} - the value is the "
                           f"name of ONE of that character's variants, as text: {{\"{cid}\": \"<variant name>\"}}")
                continue
            if cid not in by_id:
                out.append(f"segment {seg.id}: wardrobe names {cid!r}, which is not a character")
            elif cid not in seg.character_ids:
                out.append(f"segment {seg.id}: wardrobe names {cid}, who is not in this segment's character_ids")
            elif name not in (by_id[cid].variants or {}):
                have = ", ".join(sorted(by_id[cid].variants or {})) or "none - add it under the character's `variants`"
                out.append(f"segment {seg.id}: wardrobe puts {cid} in {name!r}, which is not one of that character's variants ({have})")
        for cid in seg.character_ids:
            now = worn.get(cid) if isinstance(worn.get(cid), str) else ""
            before = last.get(cid)
            if before is not None and before[0] != now and i > 0 and ep.segments[i - 1].id == before[1] \
                    and not seg.status.startswith("accepted"):
                prev = ep.segments[i - 1]
                was = by_id[cid] if cid in by_id else None
                old_look = designation_of(ep.char(cid, prev)) if was else ""
                if seg.mode in ("fl2va", "i2va") and seg.first_frame and prev.last_frame and seg.first_frame == prev.last_frame:
                    out.append(f"segment {seg.id}: WARN {cid} changes look here ({before[0] or 'the entry itself'} -> {now or 'the entry itself'}) "
                               f"but the segment opens on the frame {prev.id} ends on, where the other outfit is still worn - a "
                               f"change of clothes needs a cut: give this segment its own first frame")
                if (seg.continuity or "").strip().startswith(OBSERVED):
                    state = (prev.observed_end_state or prev.end_state or "").lower()
                    if old_look and old_look.lower().replace("the ", "", 1) in state:
                        out.append(f"segment {seg.id}: WARN {cid} changes look here, and the state it opens from ({prev.id}) names "
                                   f"\"{old_look}\" in words - the opening of this prompt would describe the old outfit beside "
                                   f"the new reference picture. Write that state with the placeholder {{{cid}}} (it is filled "
                                   f"with each segment's own look), or give this segment its own continuity text")
                    elif seg.scene_id == prev.scene_id:
                        out.append(f"segment {seg.id}: WARN {cid} changes look here ({before[0] or 'the entry itself'} -> "
                                   f"{now or 'the entry itself'}) while the segment continues {prev.id} in the same place "
                                   f"(continuity \"@observed\"): on screen the clothes change from one frame to the next. A change "
                                   f"of clothes wants a change of place or time - if that is what this cut is, write the opening "
                                   f"state by hand instead of \"@observed\"")
            last[cid] = (now, seg.id)
    return out


def missing_media(ep: "Episode", seg: "Segment", base: Path) -> list[str]:
    """Pictures and sound files this segment needs that are not on disk, named as the storyboard writes them
    (`base` = the storyboard's folder: the loader turned relative names into absolute paths)."""
    need = [seg.first_frame, seg.last_frame] + [sh.keyframe for sh in seg.shots]
    for cid in seg.character_ids:
        c = ep.char(cid, seg)
        need += list(c.reference_images) + [c.voice_reference]
    need += list(ep.scene(seg.scene_id).reference_images)
    for pid in seg.prop_ids:
        need += list(ep.prop(pid).reference_images)
    out = []
    for f in need:
        if not f or str(f).startswith(("http://", "https://", "mm_file://", "data:")) or Path(f).exists():
            continue
        try:
            shown = Path(f).resolve().relative_to(Path(base).resolve()).as_posix()
        except ValueError:
            shown = str(f)
        if shown not in out:
            out.append(shown)
    return out


def voice_plan(ep: "Episode") -> list[dict]:
    """Characters who speak but have no voice sample yet: the segment a sample can be cut from (their first spoken
    one) and the later ref2va segments whose prompt changes once the sample is attached."""
    out = []
    for c in ep.characters:
        if c.voice_reference:
            continue
        spoken = [seg for seg in ep.segments if any(d.speaker == c.id for sh in seg.shots for d in sh.dialogue)]
        if not spoken:
            continue
        later = [seg.id for seg in spoken[1:] if seg.mode == "ref2va" and not seg.status.startswith("accepted")]
        out.append({"character": c.id, "first": spoken[0].id, "later": later})
    return out


SIDES = {"left": "on the left side of the frame", "centre": "at the centre of the frame", "center": "at the centre of the frame",
         "right": "on the right side of the frame"}
NUMBER_WORDS = ["zero", "one", "two", "three", "four", "five", "six"]


def staging_for(ep: "Episode", seg: "Segment") -> Optional[dict]:
    return next((st for st in ep.stagings if st.get("segment") == seg.id), None)


def blocking_sentence(ep: "Episode", seg: "Segment") -> str:
    """One passage, generated from data, that pins who is where when a scene opens. Written by code so that the
    same positions are stated the same way every time:
        "At the start {a} sits at the left end of the sofa on the left side of the frame, facing frame right;
         {b} stands by the door on the right side of the frame, facing {a}. Exactly two people are in the scene
         at the start; {c} enters later; the other seats stay empty."
    `places` lists only who is present when the scene opens; `enters_later` names who walks in during the
    segment. Returns "" when the segment has no staging entry."""
    st = staging_for(ep, seg)
    if not st:
        return ""
    places = st.get("places") or []
    later = st.get("enters_later") or []
    if not places and not later:
        return ""
    parts = []
    for pl in places:
        bits = [f"{{{pl['character']}}} {pl.get('posture', 'stands')} {pl['at'].strip()}"]
        if pl.get("side"):
            bits.append(SIDES.get(pl["side"].lower(), pl["side"]))
        text = " ".join(bits)
        if pl.get("facing"):
            text += f", facing {pl['facing'].strip()}"
        parts.append(text)
    n = len(places)
    count = NUMBER_WORDS[n] if n < len(NUMBER_WORDS) else str(n)
    if n:
        out = "At the start " + "; ".join(parts) + "." + \
              f" Exactly {count} {'person is' if n == 1 else 'people are'} in the scene" + (" at the start" if later else "")
    else:
        out = "At the start nobody is in the scene"
    if later:
        names = [f"{{{c}}}" for c in later]
        who = names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]
        out += f"; {who} {'enters' if len(names) == 1 else 'enter'} later"
    out += f"; {st['others'].strip().rstrip('.')}." if st.get("others") else "."
    return out


def staging_problems(ep: "Episode") -> list[str]:
    out = []
    seg_by_id = {s.id: s for s in ep.segments}
    for k, st in enumerate(ep.stagings):
        tag = f"staging {k + 1} ({st.get('scene_id')}/{st.get('segment')})"
        seg = seg_by_id.get(st.get("segment"))
        if seg is None:
            out.append(f"{tag}: unknown segment {st.get('segment')!r}")
            continue
        if st.get("scene_id") != seg.scene_id:
            out.append(f"{tag}: segment {seg.id} plays in {seg.scene_id}, not {st.get('scene_id')}")
        places = st.get("places") or []
        later = st.get("enters_later") or []
        if not places and not later:
            out.append(f"{tag}: neither places nor enters_later")
        placed = {pl.get("character") for pl in places}
        for c in later:
            if c not in seg.character_ids:
                out.append(f"{tag}: enters_later names {c}, who is not in segment {seg.id}'s character_ids")
            if c in placed:
                out.append(f"{tag}: {c} is both placed at the start and listed in enters_later")
        seen = set()
        for pl in places:
            cid = pl.get("character")
            if cid not in seg.character_ids:
                out.append(f"{tag}: {cid} is placed but is not in segment {seg.id}'s character_ids")
            at = (pl.get("at") or "").strip()
            if not at:
                out.append(f"{tag}: {cid} has no 'at' (what they stand / sit next to)")
            if pl.get("side") and pl["side"].lower() not in SIDES:
                out.append(f"{tag}: side {pl['side']!r} for {cid} - use left / centre / right")
            key = (at.lower(), (pl.get("side") or "").lower())
            if key in seen:
                out.append(f"{tag}: two characters share {pl.get('at')!r} on the {pl.get('side')} - give each their own spot")
            seen.add(key)
            refs = set(PLACEHOLDER_RE.findall(at + " " + (pl.get("facing") or "")))
            for r in refs:
                if r not in placed and r not in seg.prop_ids and r != seg.scene_id:
                    out.append(f"{tag}: {cid}'s position refers to {{{r}}}, who has no place at the start")
            if not refs & placed:                           # "two steps behind {a}" is anchored to a person, not to the set
                try:
                    desc = ep.scene(seg.scene_id).description.lower()
                    words = [w for w in re.findall(r"[a-z]{4,}", at.lower()) if w not in
                             ("the", "left", "right", "side", "near", "next", "from", "with", "behind", "front", "centre",
                              "center", "edge", "end", "middle", "steps", "step", "past")]
                    if words and not any(w in desc for w in words):
                        out.append(f"{tag}: WARN {pl.get('at')!r} is not mentioned in the scene description - anchor positions "
                                   f"to things the scene master actually shows")
                except (StopIteration, StoryboardError):
                    pass
        missing = [c for c in seg.character_ids if c not in placed and c not in later]
        if missing:
            out.append(f"{tag}: WARN {', '.join(missing)} {'is' if len(missing) == 1 else 'are'} in segment {seg.id} but "
                       f"{'has' if len(missing) == 1 else 'have'} neither an opening position nor an enters_later entry")
        # positions for a segment that goes on from the one before it in the same scene: two statements about one moment
        # (the staging's "At the start ..." and where the earlier segment left everyone) - e.g. a staging left bound to
        # the segment number of another episode
        at = ep.segments.index(seg)
        if at > 0 and ep.segments[at - 1].scene_id == seg.scene_id and seg.continuity.strip():
            out.append(f"{tag}: WARN {seg.id} goes on from {ep.segments[at - 1].id} in the same scene (it has a continuity), and "
                       f"this staging puts \"At the start ...\" positions into its prompt as well - two statements about the "
                       f"same moment. Opening positions belong to the segment that opens the scene: bind the staging to that "
                       f"one, or remove it")
    # a scene with two or more people that opens without positions is where left / right mix-ups start
    current = None
    for seg in ep.segments:
        first_visit = seg.scene_id != current
        current = seg.scene_id
        if first_visit and len(seg.character_ids) >= 2 and not staging_for(ep, seg):
            out.append(f"segment {seg.id}: WARN opens scene {seg.scene_id} with {len(seg.character_ids)} people but has no "
                       f"`stagings` entry - add one so the opening positions are stated the same way every time")
    return out


PUNCT_RE = re.compile(r"[\s，。！？、；：“”‘’…—·,.!?;:\"'()（）《》〈〉<>\[\]【】~～\-]+")


def spoken_chars(text: str) -> int:
    """Characters that are actually spoken (punctuation and spaces do not take time)."""
    return len(PUNCT_RE.sub("", text or ""))


def placeholder_problems(ep: "Episode") -> list[str]:
    """Every {asset_id} in a shot, a summary, a soundscape or a staging must be an asset bound to that segment -
    it is replaced by that asset's label. A STATE (continuity, end_state, observed_end_state) describes the whole
    room, so it may name any asset of the episode: one that is not bound to the segment is written in words
    ("the ticket clerk") instead of a label."""
    out = []
    everything = {c.id for c in ep.characters} | {p.id for p in ep.props} | {s.id for s in ep.scenes}
    for seg in ep.segments:
        bound = set(seg.character_ids) | set(seg.prop_ids) | {seg.scene_id}
        texts = [("negatives", seg.negatives), ("soundscape", seg.soundscape)]
        for sh in seg.shots:
            for name in ("framing", "camera", "action", "lighting", "performance", "sound_cue"):
                texts.append((f"shot {sh.index} {name}", getattr(sh, name, "")))
            for d in sh.dialogue:
                texts.append((f"shot {sh.index} after_line", d.after_line))
        st = staging_for(ep, seg)
        if st:
            for pl in st.get("places") or []:
                texts.append(("staging", f"{pl.get('at', '')} {pl.get('facing', '')}"))
        for where, text in texts:
            for key in PLACEHOLDER_RE.findall(text or ""):
                if key not in bound:
                    out.append(f"segment {seg.id} {where}: {{{key}}} is not an asset bound to this segment "
                               f"(bound: {', '.join(sorted(bound))})")
        for where, text in (("continuity", seg.continuity), ("end_state", seg.end_state), ("observed_end_state", seg.observed_end_state),
                            ("summary", seg.summary)):          # a summary may name someone who is only heard
            for key in PLACEHOLDER_RE.findall(text or ""):
                if key not in everything:
                    out.append(f"segment {seg.id} {where}: {{{key}}} is not an asset of this episode")
    return out


def shot_spans(seg: "Segment") -> list[tuple["Shot", float, float]]:
    """[(shot, start, end)] with ends taken from the next shot's start; the last shot ends where the generated clip
    ends (the 17k+5 frame grid makes that a little later than the seconds asked for) - the same length the
    storyboard table shows."""
    out = []
    for i, sh in enumerate(seg.shots):
        end = seg.shots[i + 1].start if i + 1 < len(seg.shots) else frames_for_seconds(seg.duration) / 24.0
        out.append((sh, float(sh.start), float(end)))
    return out


def _framing_class(framing: str) -> str:
    """Shot size from the first matching phrase; hyphens and spaces are interchangeable ("medium-wide" = "medium wide")."""
    f = framing.lower().replace("-", " ")
    for key, cls in (("extreme close", "extreme close-up"), ("medium close", "medium close-up"), ("insert", "insert"),
                     ("close up", "close-up"), ("closeup", "close-up"),
                     ("medium wide", "medium wide"), ("medium long", "medium wide"), ("cowboy", "medium wide"),
                     ("medium", "medium"), ("mid shot", "medium"), ("two shot", "medium"),
                     ("full shot", "wide"), ("wide", "wide"), ("long shot", "wide"), ("establishing", "wide"), ("aerial", "wide")):
        if key in f:
            return cls
    return "other"


def line_capacity(shot_seconds: float, end_hold: bool) -> int:
    """Spoken characters that fit in one shot: 3 per second of the time the shot can be spoken in (the settle and
    hold at the end of an end_hold shot is not speaking time), plus one. The rhythm audit and the storyboard table
    both use this figure. It is a room estimate, not a speech rate."""
    talk = shot_seconds - (1.5 if end_hold else 0.0)
    return max(0, int(3 * talk + 1))


def rhythm_warnings(ep: "Episode") -> list[str]:
    """Pure arithmetic on the storyboard - no model involved. Every item is advice, not an error."""
    out: list[str] = []
    all_shots, events_by_t = [], []
    offset = 0.0
    for seg in ep.segments:
        spans = shot_spans(seg)
        durs = [e - s for _sh, s, e in spans]
        n_lines = sum(len(sh.dialogue) for sh in seg.shots)
        # the same figures as the table in references/storyboard-and-assets.md, so the audit never objects to what the table allows
        room_shots = 2 if seg.duration <= 6 else 3 if seg.duration <= 10 else 4
        room_spoken = 2 if seg.duration <= 11 else 3
        spoken = sum(1 for sh in seg.shots if sh.dialogue)
        if len(seg.shots) > room_shots:
            out.append(f"segment {seg.id}: {len(seg.shots)} shots in {seg.duration}s - at this length up to {room_shots} "
                       f"(6 s or less: 1-2, 7-10 s: 2-3, 11-13 s: 3-4); split the segment or drop a shot")
        elif spoken > room_spoken:
            out.append(f"segment {seg.id}: {spoken} shots with lines in {seg.duration}s - at this length up to {room_spoken} "
                       f"(a silent reaction shot may sit between them); move a line or split the segment")
        events = len(seg.shots) + n_lines
        load = seg.duration / events if events else seg.duration
        if load < 1.5:                               # the densest plan the table allows (10 s: 3 shots + 3 lines) is 1.7 s a beat
            out.append(f"segment {seg.id}: {len(seg.shots)} shot(s) + {n_lines} line(s) in {seg.duration}s ({load:.1f}s a beat) - "
                       f"overloaded: lines get rushed or dropped; split the segment or drop a beat")
        if len(durs) >= 3 and max(durs) - min(durs) <= 0.5:
            out.append(f"segment {seg.id}: all {len(durs)} shots last about {sum(durs) / len(durs):.1f}s - even pacing reads "
                       f"as mechanical; give the key shot more time and shorten a reaction")
        for sh, s0, e0 in spans:
            chars = sum(spoken_chars(d.text) for d in sh.dialogue)
            if chars and chars > line_capacity(e0 - s0, sh.end_hold):
                out.append(f"segment {seg.id} shot {sh.index}: {chars} characters in a {e0 - s0:.1f}s shot "
                           f"(about {line_capacity(e0 - s0, sh.end_hold)} fit"
                           + (", its last 1.5 s being the settle and hold" if sh.end_hold else "")
                           + ") - the line will be rushed or cut off")
            all_shots.append((seg.id, sh.index, _framing_class(sh.framing), seg.scene_id))
            events_by_t.append(offset + s0)
            events_by_t += [offset + s0] * len(sh.dialogue)
        offset += seg.duration
    run = 1
    for (a, b) in zip(all_shots, all_shots[1:]):
        run = run + 1 if (a[2] == b[2] and a[2] != "other" and a[3] == b[3]) else 1       # a new scene starts a new run
        if run == 3:
            out.append(f"segment {b[0]} shot {b[1]}: third {b[2]} shot in a row - change the shot size")
    total = offset
    if total >= 24 and events_by_t:
        first = sum(1 for t in events_by_t if t < total / 3) / (total / 3)
        rest = sum(1 for t in events_by_t if t >= total / 3) / (total * 2 / 3)
        if rest > 0 and first < 0.8 * rest:
            out.append(f"the first third has {first * 10:.1f} shots + lines per 10s, the rest {rest * 10:.1f} - the opening is "
                       f"slower than what follows; tighten the first {total / 3:.0f}s")
    segd = [seg.duration for seg in ep.segments]
    if len(segd) >= 4 and len(set(segd)) == 1:
        out.append(f"all {len(segd)} segments are {segd[0]}s long - vary segment length with the content")
    return out


# ---------------------------------------------------------------- camera writing (advice)

_MOVES = (       # (what it is called here, how a camera sentence writes it): the official vocabulary and its verbs
    ("push in", r"\bpush(?:es|ing)?[- ]in\b|\bdoll(?:y|ies|ying) (?:in|forward)\b"),
    ("pull out", r"\bpull(?:s|ing)?[- ](?:out|back)\b|\bdoll(?:y|ies|ying) (?:out|back)\b"),
    ("zoom in", r"\bzoom(?:s|ing)?[- ]in\b"),
    ("zoom out", r"\bzoom(?:s|ing)?[- ]out\b"),
    ("pan", r"\bpan(?:s|ning)?\b"),
    ("tilt", r"(?<!dutch )\btilt(?:s|ing)?\b(?! angle)"),
    ("truck", r"\btruck(?:s|ing)?\b"),
    ("pedestal", r"\bpedestal(?:s|ing)?\b|\b(?:crane|boom)s? (?:up|down)\b|\bthe camera (?:\w+ly )?(?:rises|descends)\b"),
    ("arc", r"\barc(?:s|ing)?\b|\borbit(?:s|ing)?\b"),
    ("tracking", r"\btrack(?:s|ing)?\b"),          # "follows" is left out: "pans left, following her" is one move
    ("roll", r"\broll(?:s|ing)? (?:counter)?clockwise\b"),
)
_STATIC_CAMERA = re.compile(r"\bstatic\b|\blocked[- ]off\b", re.I)
_SLOW_MOTION = re.compile(r"\bslow[- ]motion\b|\bslo[- ]?mo\b", re.I)
_SLOW_MOMENT = re.compile(r"\bthe moment\b[^.]*\bslow[- ]motion\b|\bslow[- ]motion beat\b", re.I)      # one moment of the shot, not all of it
_INFERENCE = re.compile(r"\b(seems? to|appears? to|as if|as though|reali[sz](?:es?|ed|ing)|suddenly understands?)\b", re.I)
MOVE_SECONDS, ARC_SECONDS, SLOW_SECONDS = 2.0, 3.0, 2.6      # figures of another H3 pipeline's linter (h3-drama-kit), not measured here


def camera_moves(camera: str) -> list[str]:
    """The camera moves a shot's camera sentence names, in the order of the vocabulary above."""
    return [name for name, pattern in _MOVES if re.search(pattern, camera or "", re.I)]


def _shot_subject(ep: "Episode", seg: "Segment", sh: "Shot") -> frozenset:
    """Whom a shot is of: the person its framing names first ("a close-up of A over the shoulder of B" is a shot of A -
    the reverse shot names B first), else the people the shot lists, else everybody of the segment."""
    text, first = sh.framing or "", None
    for cid in seg.character_ids:
        c = ep.char(cid)
        for w in [f"{{{cid}}}"] + [n for n in (c.name, c.name_en) if n]:
            m = re.search(r"(?<![A-Za-z0-9_])" + re.escape(w) + r"(?![A-Za-z0-9_])", text)
            if m and (first is None or m.start() < first[0]):
                first = (m.start(), cid)
    if first:
        return frozenset([first[1]])
    return frozenset(sh.on_screen_characters or seg.character_ids)


def camera_advice(ep: "Episode") -> list[str]:
    """How the camera is written, read from the storyboard's text alone. Every item is advice, not an error: the
    rules are what this skill's references already say in prose, plus three figures taken from the linter of another
    H3 pipeline (egguy886/h3-drama-kit, shot_lint.py) - those are named as such where they are printed."""
    out: list[str] = []
    for seg in ep.segments:
        for sh, s0, e0 in shot_spans(seg):
            where, seconds = f"segment {seg.id} shot {sh.index}", e0 - s0
            moves = camera_moves(sh.camera)
            if len(moves) >= 2:
                out.append(f"{where}: the camera line names two moves ({' + '.join(moves[:3])}) - a shot carries one; give the "
                           f"second move a shot of its own")
            elif moves and _STATIC_CAMERA.search(sh.camera or ""):
                out.append(f"{where}: the camera line says static and names a move ({moves[0]}) - these are two shots; write "
                           f"the one this shot is, and give the other its own shot")
            need = ARC_SECONDS if "arc" in moves else MOVE_SECONDS if set(moves) - {"tracking", "roll"} else 0.0
            if need and seconds < need - 1e-6:
                first = next(m for m in moves if m not in ("tracking", "roll"))
                out.append(f"{where}: {'an' if first[0] in 'aeiou' else 'a'} {first} in a {seconds:.1f}s shot - a camera move needs "
                           f"about {MOVE_SECONDS:g} s to be seen, an arc {ARC_SECONDS:g} s (figures of another H3 pipeline's linter, "
                           f"not measured here); lengthen the shot or hold the camera still")
            if _framing_class(sh.framing) == "extreme close-up" and {"push in", "zoom in"} & set(moves):
                out.append(f"{where}: a {'push in' if 'push in' in moves else 'zoom in'} that starts on an extreme close-up has "
                           f"nowhere to go - start the move from a wider size, or hold the camera still")
            written = " ".join(x or "" for x in (sh.framing, sh.camera, sh.action, sh.performance))
            if _SLOW_MOTION.search(written):
                if sh.dialogue:
                    out.append(f"{where}: slow motion in a shot with a spoken line - picture and speech cannot both keep their "
                               f"speed; put the line in a shot at normal speed")
                elif seconds > SLOW_SECONDS + 1e-6 and not _SLOW_MOMENT.search(written):
                    out.append(f"{where}: {seconds:.1f}s of slow motion - past about {SLOW_SECONDS:g} s the model often plays it "
                               f"at normal speed (a figure of another H3 pipeline, not measured here); let one moment be slow "
                               f"(\"the moment the glass breaks plays in slow motion\") or shorten the shot")
            for name in ("action", "performance"):
                m = _INFERENCE.search(getattr(sh, name, "") or "")
                if m:
                    out.append(f"{where} {name}: \"{m.group(0)}\" - a camera films what is there, not what it means; write the "
                               f"movement or the expression that shows it")
    for a, b in zip(ep.segments, ep.segments[1:]):
        if a.scene_id != b.scene_id or b.first_frame or not a.shots or not b.shots:
            continue                                   # a segment that opens on its own picture: the picture decides, not this text
        last, first = a.shots[-1], b.shots[0]
        size = _framing_class(first.framing)
        if size in ("other", "insert") or size != _framing_class(last.framing):
            continue
        if size in ("wide", "medium wide"):
            what = f"both are {size} shots of the same place"
        elif _shot_subject(ep, a, last) == _shot_subject(ep, b, first):
            what = f"both are {size} shots of the same {'person' if len(_shot_subject(ep, b, first)) == 1 else 'people'}"
        else:
            continue
        out.append(f"segment {b.id} opens at the shot size segment {a.id} ends at ({what}) - two takes cut together at one size "
                   f"read as a jump, because position and light never match exactly; open {b.id} one size closer or wider, or "
                   f"on someone else")
    return out


# ---------------------------------------------------------------- words that come out as something else

_SKIN = r"(?:cheeks?|face|neck|ears?|earlobes?|throat|forehead|skin)"
_SKIN_COLOUR = re.compile(
    rf"\b{_SKIN}\b[^.;,]{{0,24}}?\b(?:flush(?:es|ed|ing)?|blush(?:es|ed|ing)?|redden(?:s|ed|ing)?|burn(?:s|ing)?|"
    rf"(?:turn|go|grow|drain)(?:s|es|ing)? (?:bright |deep |dark |a deep |a bright )?(?:red|crimson|scarlet|pink|white|pale|gr[ae]y|ashen))\b"
    rf"|\b(?:flushed|blushing|reddened|rosy|crimson|scarlet|pale|pallid|ashen|bloodless)\s+{_SKIN}\b"
    rf"|\bblush(?:es|ed|ing)?\b"
    rf"|\bcolou?r (?:drains?|draining|leaves|leaving) (?:from |out of )?(?:his|her|their|the) (?:face|cheeks)\b|\bdrained of colou?r\b", re.I)
_GOES_PALE = r"(?:go|goes|going|turn|turns|turning) (?:white|pale|ashen|gr[ae]y|red|crimson|scarlet)\b"      # after a person, see below
_SKIN_FINE = re.compile(r"\ba shade pinker\b|\bfaint warm pink\b", re.I)
_EYES_LIGHT = re.compile(r"\beyes?\b[^.;]{0,30}?\b(?:brighten(?:s|ed|ing)?|lights? up|lit up|glow(?:s|ed|ing)?|gleam(?:s|ed|ing)?|shin(?:e|es|ing)|"
                         r"sparkl(?:e|es|ed|ing))\b|\b(?:light|spark|gleam|glint|fire)\s+in\s+(?:his|her|their)\s+eyes\b", re.I)
_EYES_ON = re.compile(r"\bon (?:the|a|an|his|her|their)\b", re.I)                 # "her eyes on the glowing screen": the screen glows
_UNLISTED_MANY = re.compile(r"\b(?:two|three|four|several|multiple)\s+(?:[\w-]+\s+){0,2}?"
                            r"(?:silhouettes?|figures?|strangers?|intruders?|guards?|men|women)\b(?!['\u2019])", re.I)
_UNLISTED_ONE = re.compile(r"\b(?:a|an|one|another)\s+(?:[\w-]+\s+){0,2}?(?:stranger|intruder)\b"
                           r"|\b(?:a|an|one|another)\s+(?:[\w-]+\s+)?(?:hooded|masked|black-clad|shadowy|unknown)\s+(?:[\w-]+\s+)?(?:silhouette|figure|man|woman)\b", re.I)
_FAST_ACTS = re.compile(r"\b(slip|slide|trip|fall|lunge|stumble|fl(?:y|ie)|scatter|catch|spin|throw|kick|fling)(?:s|es)?\b", re.I)
_GOES_THROUGH = re.compile(r"\b(?:walk|step|stride|run|rush|hurr(?:y|ie)|go|come|slip|duck|back|climb|disappear|vanish|exit|enter|"
                           r"burst|storm|stagger|stumble|carr(?:y|ie)|drag)(?:s|es|ed|ing)?\b[^.;]{0,30}?\b(?:into|out of|through)\b"
                           r"[^.;]{0,40}?\b(?:elevator|lift|door|doorway|car|room|corridor|hallway|hall|gate)\b", re.I)
_CAMERA_SIDE = re.compile(r"\btowards? the camera\b|\baway from the camera\b|\bfrom behind\b|\bback to the camera\b|\bfacing the camera\b"
                          r"|\bseen from\b|\bcamera (?:inside|behind|in front|outside)\b|\bover the shoulder\b", re.I)
# a word of speaking in a shot that has no line ("mouth" the noun, "speaker" the box and "calls a taxi" are none)
_UNWRITTEN_SPEECH = re.compile(
    r"\b(?:speak(?:s|ing)?|sa(?:y|ys)|(?<!the )(?<!a )(?<!old )saying|talk(?:s|ing)?|tell(?:s|ing)?|ask(?:s|ing)?|repl(?:y|ies|ying)|"
    r"answer(?:s|ing)|"
    r"whisper(?:s|ing)?|murmur(?:s|ing)?|mutter(?:s|ing)?|mouthing|mouths (?:the|a|an|his|her|their|something|silent)\b[^.;,]{0,12}|"
    r"recit(?:e|es|ing)|shout(?:s|ing)?|yell(?:s|ing)?|call(?:s|ing)? out|sing(?:s|ing)?|chat(?:s|ting)?|argu(?:e|es|ing))\b", re.I)


SPEECH_SOURCE = ("another H3 pipeline, minimax-h3-drama-studio, strips such words from the shots it renders without speech "
                 "and calls what they bring \"ghost speech\"; not measured here")
# an open or a moving mouth in a shot that has no line ("the corners of his mouth lift" and "her mouth closed" are none)
_OPEN_MOUTH = re.compile(
    r"\b(?:mouths?\s+(?:(?:half|wide|slightly|still)\s+)?(?:open(?:s|ed|ing)?|agape|moving)\b|mouth\s+(?:falls|drops|hangs)\s+open\b|"
    r"opens?\s+(?:his|her|their)\s+mouths?\b|open[- ]mouthed\b|jaw\s+(?:drops|falls|hangs)\b|lips\s+(?:part(?:s|ed|ing)?|(?:still\s+)?moving)\b)", re.I)
MOUTH_SOURCE = ("another H3 pipeline, local-h3-short-drama, keeps open mouths out of its shots without a line: a voice the model "
                "adds there is removed in the edit, and then a mouth moves and nothing is heard; not measured here")
# a sound of the voice asked for in the sound of a segment in which nobody has a line; the wind that sighs, the murmur
# of traffic and the fridge that hums are none
_NOT_A_VOICE = re.compile(
    r"\b(?:whisper|murmur|sigh|chatter|cough|breath|hiss|moan|groan)(?:s|ing)?\s+of\s+(?:the\s+|a\s+|an\s+)?(?:wind|breeze|water|stream|"
    r"brook|river|sea|waves?|leaves|rain|traffic|engines?|motors?|radiator|pipes?|city|keys|keyboard|typewriter)\b"
    r"|\b(?:wind|breeze|draught|draft|engine|motor|radiator|pipes?|kettle|fridge|refrigerator|compressor|fan|vent|air\s+conditioner|"
    r"machine|computer|generator|door|floorboards?|stairs?|bed|chair)\b[^,;.]{0,24}?\b(?:sigh|whisper|murmur|humm?|cough|breath|pant|chatter|groan|moan)\w*"
    r"|\bhumming\s+(?:of|from)\s+(?:the\s+|a\s+|an\s+)?\w+", re.I)
_VOICE_SOUND = re.compile(
    r"\b(?:(?:heavy|ragged|quick|sharp|shaky|laboured|labored)\s+)?(?:breathing|breaths?|panting|sigh(?:s|ing)?|mutter(?:s|ing|ed)?|"
    r"mumbl(?:e|es|ing)|laugh(?:s|ter|ing)?|giggl(?:e|es|ing)|chuckl(?:e|es|ing)|cough(?:s|ing)?|gasp(?:s|ing)?|sob(?:s|bing)?|"
    r"whisper(?:s|ing)?|murmur(?:s|ing)?|chatter(?:ing)?|humming|scream(?:s|ing)?|shout(?:s|ing)?|yell(?:s|ing)?|cheer(?:s|ing)?|"
    r"wail(?:s|ing)?|groan(?:s|ing)?|voices?)\b", re.I)
VOICE_SOURCE = ("another H3 pipeline, local-h3-short-drama, reports that such cues came out as speech without meaning in 3 of 4 "
                "shots, not as the sound that was asked for; not measured here")
# a thing that goes from one hand into another: "hands the letter to her", "passes him the cup", "hands it over" - and not
# "passes the table to her left", "lifts her hands to her face", "gives her a look"
_NOT_A_PLACE = r"(?!\w)(?!\s+(?:left|right|side|feet|own|face|ear|lips|mouth|eyes?|chest|shoulders?|hair|neck))"
HANDOVER_SOURCE = ("a check of another H3 pipeline, forest-laoli-h3 (H42), which expects hands that pass through each other or "
                   "through the thing; not measured here")


def _handover(people: list[str]) -> "re.Pattern":
    who = rf"(?:\{{\w+\}}|{'|'.join(people)})"
    word2 = r"(?:\s+(?!(?:from|to|on|in|at|with|and|across|over|under|into|onto|by|for|of|then|while|as)\b)[\w-]+)?"
    return re.compile(rf"\b(?:hands|passes)\s+{who}\s+(?:the|a|an|his|her|their)\s+[\w-]+{word2}"
                      rf"|\b(?:hands|passes|gives)\s+(?:the|a|an|his|her|their|it)\b[^.;,]{{0,40}}?\s(?:to|over to|into the hands? of)\s+{who}{_NOT_A_PLACE}"
                      rf"|\bhands\s+(?:it|them)\s+over\b", re.I)


def wording_advice(ep: "Episode") -> list[str]:
    """Words in a shot's action, performance or framing that another H3 pipeline (egguy886/h3-drama-kit: the rules it
    compiles its own storyboards against, plans/defect_rules.py and plans/pw.py) found to come out as something else.
    Every item is advice. None of it was measured in this repository - each line says so - and the pictures those
    rules come from are vertical cloud renders of two series; read a line, look at your own drafts, then decide."""
    out: list[str] = []
    source = "a rule of another H3 pipeline (h3-drama-kit), not measured here"
    # "the screen turns white" is no person: "goes pale" counts after he / she / they, a {placeholder} or a name of the cast
    people = sorted({re.escape(n) for c in ep.characters for n in (c.name, c.name_en) if n} | {"he", "she", "they"}, key=len, reverse=True)
    goes_pale = re.compile(rf"(?:\b(?:{'|'.join(people)})|\}}) {_GOES_PALE}", re.I)
    handover = _handover([n for n in people if n not in ("he", "she", "they")] + ["him", "her", "them"])
    for seg in ep.segments:
        bound = len(seg.character_ids)
        for sh in seg.shots:
            where = f"segment {seg.id} shot {sh.index}"
            seen = " ".join(x or "" for x in (sh.action, sh.performance))
            m = min((x for x in (_SKIN_COLOUR.search(seen), goes_pale.search(seen)) if x), key=lambda x: x.start(), default=None)
            if m and not _SKIN_FINE.search(seen):
                out.append(f"{where}: \"{m.group(0).strip().lstrip('} ')}\" - a colour named on skin: that pipeline saw reddening painted on "
                           f"as a rash-like patch ({source}); write what the face or the body does, or at most "
                           f"\"a faint warm pink\"")
            m = _EYES_LIGHT.search(seen)
            if m and not _EYES_ON.search(m.group(0)):
                out.append(f"{where}: \"{m.group(0).strip()}\" - eyes that light up or shine: a wording that pipeline replaces "
                           f"({source}); write what is seen on the face (\"the corners of his eyes crinkle\", \"her eyes widen\")")
            written = " ".join(x or "" for x in (sh.framing, sh.action, sh.performance))
            m = _UNLISTED_MANY.search(written) if bound <= 1 else None
            if not m and (bound == 0 or bound == 1):
                m = _UNLISTED_ONE.search(written)
            if m:
                out.append(f"{where}: \"{m.group(0).strip()}\" - people who are in no list of this segment (it binds "
                           f"{bound} character{'' if bound == 1 else 's'}) have no reference to be drawn from: that pipeline saw "
                           f"the model make such people up ({source}). Give them a character entry and a picture, or keep them out "
                           f"of the frame (a shadow across the wall, a voice from outside)")
            acts = sorted({a.lower().replace("flie", "fly") for a in _FAST_ACTS.findall(sh.action or "")})
            if len(acts) >= 3:
                out.append(f"{where}: {len(acts)} fast actions in one shot ({', '.join(acts)}) - one action to a shot "
                           f"({source}). Give each its own shot")
            m = _GOES_THROUGH.search(sh.action or "")
            if m and not _CAMERA_SIDE.search(" ".join(x or "" for x in (sh.framing, sh.camera, sh.action))):
                out.append(f"{where}: \"{m.group(0).strip()}\" - the shot does not say which way that is for the camera; write "
                           f"\"away from the camera\", \"toward the camera\" or \"seen from behind\" ({source})")
            m = handover.search(sh.action or "")
            if m:
                out.append(f"{where}: \"{m.group(0).strip()}\" - a thing that goes from one hand into another "
                           f"({HANDOVER_SOURCE}). Let it be put down and picked up: \"sets it on the table; she picks it up\"")
            m = None if sh.dialogue else _UNWRITTEN_SPEECH.search(seen)      # with a line: speech_problems() says it, always
            if m:
                out.append(f"{where}: \"{m.group(0).strip()}\" - a word of speaking in a shot that has no line: the sound is "
                           f"made together with the picture, and a mouth that is told to speak is given a voice with nothing "
                           f"written for it ({SPEECH_SOURCE}). Write the words as a line of this shot, or write only what the "
                           f"body does (\"leans to his ear\", \"presses her lips together\")")
            m = None if sh.dialogue else _OPEN_MOUTH.search(seen)
            if m:
                out.append(f"{where}: \"{m.group(0).strip()}\" - an open or moving mouth in a shot that has no line "
                           f"({MOUTH_SOURCE}). Write the mouth closed (\"his lips pressed together\"), or give the shot its line")
        if not any(sh.dialogue for sh in seg.shots):
            for where, text in [(f"segment {seg.id} soundscape", seg.soundscape)] + \
                               [(f"segment {seg.id} shot {sh.index} sound_cue", sh.sound_cue) for sh in seg.shots]:
                m = _VOICE_SOUND.search(_NOT_A_VOICE.sub(lambda x: " " * len(x.group(0)), text or ""))
                if m:
                    out.append(f"{where}: \"{m.group(0).strip()}\" - a sound of the voice in a segment in which nobody has a line "
                               f"({VOICE_SOURCE}). Leave it out and lay that sound in the edit, or keep it and listen to every "
                               f"take of this segment (qc_dialogue.py names speech in a segment without lines)")
    return out


def frames_for_seconds(seconds: float) -> int:
    """Frame count on the model's 17k+5 grid at 24 fps (rounded up)."""
    n = int(round(seconds * 24))
    k = max(0, -(-(n - 5) // 17))
    return 17 * k + 5


# ---------------------------------------------------------------- hand-off states and spoken shots

_FRAME_WORDS = re.compile(r"\b(?:at |on |in )?(?:the )?frame[- ](?:left|right|centre|center)\b|\b(?:left|right|centre|center|middle) "
                          r"(?:side |edge |half |third )?of (?:the )?frame\b|\bat frame\b|\bin the (?:foreground|background)\b", re.I)
_SPEECH_VERBS = re.compile(r"\b(speaks?|says?|talks?|tells?|asks?|replies|reply|answers?|whispers?|shouts?|murmurs?)\b", re.I)


def state_problems(ep: "Episode") -> list[str]:
    """A state is handed to the NEXT segment, whose first shot has a different camera: "at frame left" would be
    read as a framing instruction there. Say where people are in the room instead."""
    out = []
    for seg in ep.segments:
        for where, text in (("continuity", seg.continuity), ("end_state", seg.end_state), ("observed_end_state", seg.observed_end_state)):
            m = _FRAME_WORDS.search(text or "")
            if m:
                out.append(f"segment {seg.id} {where}: WARN \"{m.group(0)}\" is a place in one camera's picture. A state is handed "
                           f"to the next segment, which opens on another camera: say where each person is in the room (next to "
                           f"what, to whose left or right, facing whom) and what they hold")
    return out


_OPEN_END = "，,、；;：:"        # a line that stops here is not finished ("——", a speaker who is cut off, is a choice)
OPEN_END_SOURCE = ("rule C10 / H39 of another H3 pipeline, forest-laoli-h3: \"a comma left hanging across the cut\" and a tail "
                   "that is swallowed; not measured here")


def speech_problems(ep: "Episode") -> list[str]:
    out = []
    for seg in ep.segments:
        for sh, s0, e0 in shot_spans(seg):
            if not sh.dialogue:
                continue
            if e0 - s0 < 3.0:
                out.append(f"segment {seg.id} shot {sh.index}: WARN a shot with a line lasts {e0 - s0:.1f}s - give a spoken shot at "
                           f"least 3 s")
            for name in ("action", "performance"):
                m = _SPEECH_VERBS.search(getattr(sh, name, "") or "")
                if m:
                    out.append(f"segment {seg.id} shot {sh.index} {name}: WARN \"{m.group(0)}\" - the line is written by the dialogue "
                               f"field; a second mention of speaking invites extra speech. Describe what the body does instead")
        last = [d for sh in seg.shots for d in sh.dialogue]
        tail = last[-1].text.rstrip().rstrip("\"'”’」』)） ") if last else ""
        if tail and tail[-1] in _OPEN_END:
            out.append(f"segment {seg.id}: WARN the last line of the segment ends on \"{tail[-1]}\" (\"…{tail[-8:]}\") - a sentence "
                       f"that goes on in the next segment: each segment is made on its own, so the voice there starts a new "
                       f"sentence and the end of this one is the first thing to be lost ({OPEN_END_SOURCE}). End the segment on "
                       f"a whole sentence, or move the cut to where the sentence ends")
    return out


_NEG = re.compile(r"\b(no|not|never|without|don't|doesn't|do not|does not|avoid|nothing)\b", re.I)
_NEG_OK = re.compile(r"with no camera movement whatsoever|no other (item|garment|person|people)|is not transferred|"
                     r"never transfer facial traits|no black letterbox bars", re.I)


def audio_seconds(path: str) -> Optional[float]:
    """Length of a sound file: the wave module for .wav, ffprobe for anything else; None when neither can tell."""
    try:
        if str(path).lower().endswith(".wav"):
            import wave
            with wave.open(str(path), "rb") as w:
                return w.getnframes() / float(w.getframerate() or 1)
    except Exception:  # noqa: BLE001 - e.g. a float wav the module does not read
        pass
    try:
        import subprocess
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, timeout=30)
        return float(r.stdout.strip())
    except Exception:  # noqa: BLE001
        return None


def voice_and_frame_advice(ep: "Episode") -> list[str]:
    """Advice that saves a wasted batch: voice samples of a usable length, a first line long enough to cut a
    sample from when there is none yet, and a first frame for live-action dialogue (it wins blind tests 4:0)."""
    out: list[str] = []
    speaks: dict[str, list[tuple["Segment", int]]] = {}
    for seg in ep.segments:
        for sh in seg.shots:
            for d in sh.dialogue:
                if d.speaker != "narrator":
                    speaks.setdefault(d.speaker, []).append((seg, spoken_chars(d.text)))
    for c in ep.characters:
        if c.voice_reference and Path(c.voice_reference).exists():
            secs = audio_seconds(c.voice_reference)
            if secs is not None and not 2.0 <= secs <= 15.0:
                out.append(f"character {c.id}: WARN the voice sample is {secs:.1f} s - the model takes 2-15 s (6-8 s is the "
                           f"steadiest); join two or three clean lines of this person or trim it")
        elif c.id in speaks and not c.voice_reference:
            done = [seg.id for seg, _n in speaks[c.id] if seg.status.startswith("accepted")]
            if done:
                out.append(f"character {c.id}: WARN speaks in the accepted segment {done[0]} but has no voice_reference - cut a "
                           f"sample from that take now (references/audio-and-post.md), so that later segments keep the voice")
            else:
                first = speaks[c.id][0][0]
                longest = max(n for seg, n in speaks[c.id] if seg is first)
                # the room the shots of that segment leave for one line of this person (the same figure the rhythm audit uses):
                # asking for 12 characters where 11 fit would contradict the audit
                room = max((line_capacity(e0 - s0, sh.end_hold) for sh, s0, e0 in shot_spans(first)
                            if any(d.speaker == c.id for d in sh.dialogue)), default=0)
                if longest < 12 and room >= 12:
                    out.append(f"character {c.id}: WARN has no voice sample yet, and the longest line in {first.id} (the take a "
                               f"sample will be cut from) is {longest} characters, about {longest / 3.6:.1f} s - give one line of "
                               f"12 or more characters there, or plan to join two lines into the sample")
                elif longest < 8:
                    out.append(f"character {c.id}: WARN has no voice sample yet, and the longest line in {first.id} (the take a "
                               f"sample will be cut from) is {longest} characters, about {longest / 3.6:.1f} s - the model takes "
                               f"samples of 2-15 s, and the shots of {first.id} hold about {room} characters at most. One line "
                               f"there cannot make the sample: plan to join it with this person's next clean line "
                               f"(references/audio-and-post.md), or give the line a longer shot")
                elif longest < 12:
                    out.append(f"character {c.id}: WARN has no voice sample yet; the longest line in {first.id} (the take a sample will "
                               f"be cut from) is {longest} characters, about {longest / 3.6:.1f} s, and its shot holds about {room} - "
                               f"usable (the model takes 2-15 s) but short: when a later take has another clean line of this "
                               f"person, join the two into a longer sample (6-8 s is the steadiest)")
    live = "live-action" in (ep.style or "").lower() or "真人" in (ep.style or "")
    for seg in ep.segments:
        if live and seg.mode == "ref2va" and not seg.first_frame and not seg.status.startswith("accepted") \
                and any(sh.dialogue for sh in seg.shots):
            out.append(f"segment {seg.id}: WARN live-action dialogue without a first_frame - in blind tests the same segment "
                       f"with a first frame won 4:0; make one (references/image-stage.md), or go without and expect more re-rolls")
    return out


def negation_problems(ep: "Episode") -> list[str]:
    """The open weights have no negative branch: what a sentence says is absent tends to be drawn. Point at the field."""
    out = []
    for seg in ep.segments:
        for sh in seg.shots:
            for name in ("framing", "action", "performance", "lighting", "camera", "sound_cue"):
                text = getattr(sh, name, "") or ""
                for m in _NEG.finditer(text):
                    ctx = text[max(0, m.start() - 30): m.end() + 30]
                    if not _NEG_OK.search(ctx):
                        out.append(f"segment {seg.id} shot {sh.index} {name}: WARN \"{ctx.strip()}\" - a negation tends to be drawn "
                                   f"(the model has no negative branch). Say what is there instead: \"lips closed\" rather than "
                                   f"\"does not speak\", \"hands at her sides\" rather than \"does not move her hands\"")
                        break
    return out


def reference_count(ep: "Episode", seg: "Segment") -> tuple[int, int]:
    """(pictures, audio clips) the builder will attach to this segment in ref2va mode."""
    if seg.mode != "ref2va":
        return (1 if seg.first_frame else 0) + (1 if seg.last_frame else 0), 0
    speakers = {d.speaker for sh in seg.shots for d in sh.dialogue}
    pics = (1 if seg.first_frame else 0) + sum(1 for sh in seg.shots if sh.keyframe and sh.index > 1)
    audio = 0
    for cid in seg.character_ids:
        try:
            c = ep.char(cid, seg)
        except (StopIteration, StoryboardError):
            continue
        n = min(3, len(c.reference_images), int((seg.character_refs or {}).get(cid, 3)))
        pics += n
        if c.voice_reference and n and cid in speakers:
            audio += 1
    try:
        if ep.scene(seg.scene_id).reference_images and seg.use_scene_reference:
            pics += 1
    except (StopIteration, StoryboardError):
        pass
    for pid in seg.prop_ids:
        try:
            pics += 1 if ep.prop(pid).reference_images else 0
        except (StopIteration, StoryboardError):
            pass
    return min(pics, 9), min(audio, 3)


def reference_problems(ep: "Episode") -> list[str]:
    out = []
    for seg in ep.segments:
        for cid, n in (seg.character_refs or {}).items():
            if cid not in seg.character_ids:
                out.append(f"segment {seg.id}: character_refs names {cid}, who is not in this segment's character_ids")
            elif not isinstance(n, int) or not 0 <= n <= 3:
                out.append(f"segment {seg.id}: character_refs[{cid}] must be 0, 1, 2 or 3 (how many of the reference pictures to attach)")
    bare = [seg.id for seg in ep.segments if seg.mode == "ref2va" and reference_count(ep, seg) == (0, 0)]
    if bare:
        which = "every segment" if len(bare) == len(ep.segments) else "segment " + ", ".join(bare)
        out.append(f"{which}: WARN mode is ref2va but nothing bound has a reference picture or a voice sample - the prompt is "
                   f"built as plain text-to-video (three-part layout; run it on the FL2VA weights) and nothing holds faces, "
                   f"set or voices the same from one segment to the next. Fine for a one-off shot; for a story, make the "
                   f"reference pictures first (references/image-stage.md)")
    for seg in ep.segments:
        pics, audio = reference_count(ep, seg)
        if seg.mode == "ref2va" and pics + audio > 6 and not seg.status.startswith("accepted"):
            out.append(f"segment {seg.id}: WARN {pics} picture(s) + {audio} voice reference(s) = {pics + audio} references; community "
                       f"tests found 6 or fewer the most stable. Options: fewer pictures for a secondary character in this "
                       f"segment (\"character_refs\": {{\"<id>\": 1}}), "
                       f"use_scene_reference false (a first frame or keyframes already show the room), fewer shot keyframes, "
                       f"or leave out a prop that is only glimpsed")
    return out


# ---------------------------------------------------------------- how people are written into prompts

_ARTICLE_RE = re.compile(r"^(?:an?|the)\s+", re.I)
IDENTITY_WORDS = 30       # the look is repeated where a person first appears; official examples use 10-20 words


def identity_head(phrase: str) -> str:
    """"a woman in her early thirties with short black hair, ..." -> "woman in her early thirties" (the part
    prompts use to call the person; prompt_builder.split_identity cuts at the same place)."""
    t = _ARTICLE_RE.sub("", (phrase or "").strip().rstrip(". "))
    cuts = [c for c in (t.find(" with "), t.find(",")) if c > 0]
    return t[:min(cuts)].strip() if cuts else t


def designation_of(c: "Character") -> str:
    s = (c.short_phrase or "").strip().rstrip(". ")
    return ("the " + _ARTICLE_RE.sub("", s if s else identity_head(c.identity_phrase))).lower()


def identity_problems(ep: "Episode") -> list[str]:
    out = []
    for c in ep.characters:
        p = (c.identity_phrase or "").strip()
        if not p:
            out.append(f"character {c.id}: identity_phrase is empty")
            continue
        if not _ARTICLE_RE.match(p):
            out.append(f"character {c.id}: WARN identity_phrase should read \"a <who> with <features>\" "
                       f"(\"a woman in her thirties with short black hair, ...\"); prompts call the person "
                       f"\"{designation_of(c)}\" - it starts with {p.split()[0]!r}")
        elif " with " not in p and "," not in p and c.reference_images:
            out.append(f"character {c.id}: WARN identity_phrase names nothing that can be seen (\"a <who> with <hair>, <main "
                       f"garment>, <one marker>\" - write what the reference picture shows; fewer items are fine)")
        n = len(p.split())
        if n > IDENTITY_WORDS:
            out.append(f"character {c.id}: WARN identity_phrase is {n} words and is repeated where the person first appears in "
                       f"every segment. With a reference picture the prompt only needs what tells this person apart at a "
                       f"glance - hair, main garment and colour, one marker (about 12-25 words). Move the fine detail to "
                       f"sheet_phrase, which only the image stage reads")
        if c.voice_phrase.strip() and " with " not in c.voice_phrase and "voice" not in c.voice_phrase.lower():
            out.append(f"character {c.id}: WARN voice_phrase should read \"a <who> with a <pitch / texture> voice and a <pace> "
                       f"pace\"")
    for seg in ep.segments:
        seen: dict[str, str] = {}
        for cid in seg.character_ids:
            try:
                d = designation_of(ep.char(cid, seg))
            except (StopIteration, StoryboardError):
                continue
            for other, od in seen.items():
                if d == od or d.startswith(od + " ") or od.startswith(d + " "):
                    out.append(f"segment {seg.id}: WARN {other} and {cid} are both called \"{od if len(od) <= len(d) else d}\" in "
                               f"prompts - give each a short_phrase that tells them apart (\"the grey-haired doctor in the "
                               f"white coat\")")
            seen[cid] = d
    return out


_LOOK_WORD = re.compile(r"[a-z]{4,}")
_LOOK_STOP = {"with", "over", "from", "into", "that", "this", "left", "right", "hand", "hands", "side", "back", "around",
              "about", "early", "late", "years", "woman", "girl", "person", "each", "both"}
_RESTATED = re.compile(r"\{([A-Za-z0-9_\u4e00-\u9fff-]+)\}\s*,\s*([^,.;{}]{3,90})[,.;]")


def restated_look_problems(ep: "Episode") -> list[str]:
    """"{a}, short black hair and beige trench coat, sits ..." - the builder already repeats the look where a
    person first appears and adds a short reminder at later cuts; a second copy in the action doubles it."""
    out = []
    for seg in ep.segments:
        hits = []
        for sh in seg.shots:
            for name in ("framing", "action", "performance"):
                for m in _RESTATED.finditer(getattr(sh, name, "") or ""):
                    cid = m.group(1)
                    if cid not in seg.character_ids:
                        continue
                    try:
                        c = ep.char(cid, seg)
                    except (StopIteration, StoryboardError):
                        continue
                    own = set(_LOOK_WORD.findall(f"{c.identity_phrase} {c.short_phrase}".lower())) - _LOOK_STOP
                    if len(set(_LOOK_WORD.findall(m.group(2).lower())) & own) >= 2:
                        hits.append((sh.index, f"{{{cid}}}, {m.group(2).strip()}"))
        if hits:
            shots = ", ".join(str(i) for i in sorted({i for i, _ in hits}))
            out.append(f"segment {seg.id}: WARN shot {shots} restate{'s' if len({i for i, _ in hits}) == 1 else ''} a person's look "
                       f"after the placeholder (\"{hits[0][1]}\"{f' and {len(hits) - 1} more' if len(hits) > 1 else ''}). "
                       f"build_prompts.py already repeats the look where the person first appears and adds a reminder at later "
                       f"cuts - write the placeholder and go straight on with the action")
    return out


# ---------------------------------------------------------------- validation

def validate_episode(ep: Episode) -> list[str]:
    """Return a list of human-readable problems. Empty list == OK."""
    problems: list[str] = []
    cids = {c.id for c in ep.characters}
    sids = {s.id for s in ep.scenes}
    pids = {p.id for p in ep.props}
    if ep.ratio not in ("21:9", "16:9", "4:3", "1:1", "3:4", "9:16"):
        problems.append(f"ratio {ep.ratio!r} not in official enum")

    for seg in ep.segments:
        tag = f"segment {seg.id}"
        if not 4 <= seg.duration <= 15:
            problems.append(f"{tag}: duration {seg.duration} outside 4..15")
        elif seg.duration < 5:
            problems.append(f"{tag}: WARN {seg.duration} s is {frames_for_seconds(seg.duration)} frames, below the ~124 frames the open "
                            f"weights were trained on (motion may not finish, sound may thin out) - generate 5 s and trim in the edit")
        if seg.scene_id not in sids:
            problems.append(f"{tag}: unknown scene_id {seg.scene_id}")
        for c in seg.character_ids:
            if c not in cids:
                problems.append(f"{tag}: unknown character_id {c}")
        for p in seg.prop_ids:
            if p not in pids:
                problems.append(f"{tag}: unknown prop_id {p}")
            elif not ep.prop(p).reference_images:
                problems.append(f"{tag}: WARN prop {p} has no reference picture: the prompt describes it in words and the model "
                                f"invents its look, differently in every segment - give it a white-background picture if it has "
                                f"to stay the same")
        if seg.mode not in ("ref2va", "i2va", "fl2va", "t2va"):
            problems.append(f"{tag}: unknown mode {seg.mode}")
        if seg.mode in ("i2va", "fl2va") and not seg.first_frame:
            problems.append(f"{tag}: mode {seg.mode} requires first_frame")
        if seg.mode == "fl2va" and not seg.last_frame:
            problems.append(f"{tag}: fl2va requires last_frame")
        for sh in seg.shots:
            if not sh.keyframe:
                continue
            if sh.index == 1:
                problems.append(f"{tag} shot 1: the picture the segment opens on is the segment's first_frame, not a shot keyframe")
            elif seg.mode != "ref2va":
                problems.append(f"{tag} shot {sh.index}: keyframe needs mode ref2va (it is wired as a reference picture; "
                                f"{seg.mode} takes only first_frame / last_frame)")
        if not seg.shots:
            problems.append(f"{tag}: no shots")
            continue
        if not 1 <= len(seg.shots) <= 4:
            problems.append(f"{tag}: {len(seg.shots)} shots (recommended 1–4 per segment)")
        if seg.shots[0].start != 0:
            problems.append(f"{tag}: first shot must start at 0")
        prev = -1.0
        total_chars = 0
        for sh in seg.shots:
            if sh.start <= prev and sh.index != seg.shots[0].index:
                problems.append(f"{tag} shot {sh.index}: start {sh.start} not strictly increasing")
            prev = sh.start
            if sh.start >= seg.duration:
                problems.append(f"{tag} shot {sh.index}: start {sh.start} >= duration {seg.duration}")
            speakers = [d.speaker for d in sh.dialogue if not d.offscreen and d.speaker != "narrator"]   # a narrator has no mouth on screen
            if len(set(speakers)) > 1:
                problems.append(f"{tag} shot {sh.index}: {len(set(speakers))} on-screen speakers in one shot "
                                f"(one speaker per shot keeps lip-sync stable)")
            if len(sh.on_screen_characters) > 3:
                problems.append(f"{tag} shot {sh.index}: >3 characters with action/lines")
            for d in sh.dialogue:
                if d.speaker != "narrator" and d.speaker not in cids:
                    problems.append(f"{tag} shot {sh.index}: unknown speaker {d.speaker}")
                elif d.speaker != "narrator" and d.speaker not in seg.character_ids and not d.offscreen:
                    problems.append(f"{tag} shot {sh.index}: speaker {d.speaker} is not in this segment's character_ids "
                                    f"(add the character to the segment; a voice from someone who is not seen takes "
                                    f"\"offscreen\": true and needs no binding)")
                total_chars += spoken_chars(d.text)
        need = total_chars / CHARS_PER_SECOND + ACTING_MARGIN if total_chars else 0
        if need > seg.duration:
            problems.append(f"{tag}: {total_chars} spoken characters need ~{need:.1f}s (characters / 4.5 + 2 s of acting) "
                            f"but the segment is {seg.duration}s")
        if any(w in seg.soundscape.lower() for w in ("tense", "sad", "紧张", "悲伤")) and len(seg.soundscape) < 40:
            problems.append(f"{tag}: soundscape is a mood word, write concrete sounds")

    # hand-off state: every segment except the first needs continuity, every segment needs an end_state
    for i, seg in enumerate(ep.segments):
        if not seg.end_state.strip():
            problems.append(f"segment {seg.id}: end_state is empty; the next segment cannot pick up positions")
        if i > 0 and not seg.continuity.strip() and not staging_for(ep, seg):
            problems.append(f"segment {seg.id}: continuity is empty; positions/wardrobe will drift from the previous segment "
                            f"(a segment that opens a new scene may give a `stagings` entry instead)")
        if seg.continuity.strip().startswith(OBSERVED):
            if i == 0:
                problems.append(f"segment {seg.id}: '{OBSERVED}' needs a previous segment" + _across_episodes(ep))
            elif ep.segments[i - 1].scene_id != seg.scene_id:
                problems.append(f"segment {seg.id}: WARN '{OBSERVED}' points at {ep.segments[i - 1].id}, which is a different scene")
        if seg.status not in ("planned", "generated", "accepted", "accepted_with_deviation", "rejected"):
            problems.append(f"segment {seg.id}: unknown status {seg.status!r}")
        if seg.status.startswith("accepted") and not seg.observed_end_state.strip() and i + 1 < len(ep.segments) \
                and ep.segments[i + 1].scene_id == seg.scene_id:
            problems.append(f"segment {seg.id}: WARN accepted but not observed - the next segment plays in the same scene; "
                            f"run observe_take.py so it opens from where this take really ends")
        if seg.status == "accepted_with_deviation" and not seg.accepted_deviations:
            problems.append(f"segment {seg.id}: status accepted_with_deviation but accepted_deviations is empty")
        if seg.observed_end_state.strip() and seg.observation_confidence == "low":
            problems.append(f"segment {seg.id}: WARN observed_end_state has low confidence - look at the frames again before "
                            f"the next segment relies on it")
        for sh in seg.shots:
            if len(sh.action.split()) < 8:
                problems.append(f"segment {seg.id} shot {sh.index}: action is too short to be a start→change→end description")
    problems += identity_problems(ep)
    problems += wardrobe_problems(ep)
    problems += state_problems(ep)
    problems += speech_problems(ep)
    problems += negation_problems(ep)
    problems += voice_and_frame_advice(ep)
    problems += stale_join_problems(ep)
    problems += list(getattr(ep, "unknown", []))
    problems += reference_problems(ep)
    problems += restated_look_problems(ep)
    problems += staging_problems(ep)
    problems += placeholder_problems(ep)
    # consecutive static dialogue segments (Short-Drama-Studio rule)
    static_run = 0
    for seg in ep.segments:
        is_static = all(("static" in sh.camera.lower() or "push" in sh.camera.lower()) and sh.dialogue
                        for sh in seg.shots)
        static_run = static_run + 1 if is_static else 0
        if static_run >= 3:
            problems.append(f"segment {seg.id}: third consecutive static-dialogue segment; add a wide move or action beat")
            static_run = 0
    return problems
