"""Words the film shows that nobody speaks: the title over the opening, a caption over a segment ("三年后"), the
text of a card. They are part of the edit list (top level "titles") and are drawn by mix_episode.py into every film
made from it - they are not subtitles: retime_subtitles.py does not write them, and the .srt does not carry them.

    "titles": [
      {"kind": "title",   "text": "霜刃", "sub": "第 1 集", "at": "start", "start": 0.6, "end": 3.0},
      {"kind": "caption", "text": "三年后", "at": "s04",   "start": 0.0, "end": 2.0},
      {"kind": "card",    "text": "未完待续", "at": "card_end", "start": 0.3, "end": 2.0}
    ]

    at      "start" = the first frame of the film; a segment id = the first frame of that entry in the film (the
            text follows the entry when the cut changes); "end" = the last frame of the film (start / end are then
            negative: -2.0 .. 0 is the last two seconds)
    start, end   seconds from that point
    kind    title (large, with an optional second line "sub"), caption (medium), card (the text of a card entry)
    pos     top | center | bottom - default: title top, caption center, card center

A card is an ordinary entry of "segments" marked with "card": {...}: its "video" is a clip made by add_titles.py
(black, or the last frame of the entry before it, held) and its text is a title anchored on it. Everything that reads
the edit list takes the film's length from its entries, so a card needs no notion of its own there.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

KINDS = ("title", "caption", "card")
POSITIONS = ("top", "center", "bottom")
DEFAULT_POS = {"title": "top", "caption": "center", "card": "center"}


def default_font() -> str:
    """Microsoft YaHei on Windows, PingFang SC on macOS, otherwise the first installed family that can draw Chinese
    (Noto Sans CJK SC when nothing can be detected)."""
    if sys.platform.startswith("win"):
        return "Microsoft YaHei"
    if sys.platform == "darwin":
        return "PingFang SC"
    import signals
    have = signals.cjk_fonts()
    return have[0] if have else "Noto Sans CJK SC"


def is_card(entry: dict) -> bool:
    return isinstance(entry.get("card"), dict)


def listed(edl: dict) -> list[dict]:
    """The titles of an edit list as a list of objects - anything else in that place counts as none."""
    raw = edl.get("titles")
    return [t for t in raw if isinstance(t, dict)] if isinstance(raw, list) else []


def signature(edl: dict) -> str:
    """Changes whenever a title, its place, its time or the font changes. '' when the edit list has no titles - a mix
    report written before titles existed, and one of a film without any, say the same."""
    items = listed(edl)
    if not items:
        return ""
    key = {"titles": items, "style": edl.get("title_style") or {}}
    return hashlib.sha1(json.dumps(key, sort_keys=True, ensure_ascii=False, default=str).encode("utf-8")).hexdigest()[:12]


def resolve(edl: dict, plan: list[dict], fps: float, total_frames: int) -> tuple[list[dict], list[str]]:
    """-> ([{kind, text, sub, pos, start, end, at}], problems): every title with its times in seconds of the film,
    held inside the film; `problems` names each title that cannot be shown (and why) or was shortened."""
    total = total_frames / fps
    first: dict[str, dict] = {}
    for p in plan:
        first.setdefault(str(p["id"]), p)
    out, problems = [], []
    for n, t in enumerate(listed(edl), 1):
        text = " ".join(str(t.get("text") or "").split())
        tag = f"title {n} (\"{text[:12]}\")"
        kind = t.get("kind") if t.get("kind") in KINDS else "caption"
        if not text:
            problems.append(f"title {n} has no text - it is left out")
            continue
        at = str(t.get("at") or "start")
        try:
            a, b = float(t.get("start", 0.0)), float(t.get("end", 0.0))
        except (TypeError, ValueError):
            problems.append(f"{tag}: \"start\" / \"end\" are not numbers - it is left out")
            continue
        if at == "start":
            base = 0.0
        elif at == "end":
            base = total
        elif at in first:
            base = first[at]["start_s"]
        else:
            problems.append(f"{tag} is anchored on \"{at}\", which is not an entry of this edit list (\"at\" takes "
                            f"\"start\", \"end\" or one of: {', '.join(first)}) - it is left out")
            continue
        s, e = base + a, base + b
        if at in first and is_card(first[at]["seg"]):          # the text of a card never leaves its card
            lo, hi = first[at]["start_s"], first[at]["start_s"] + first[at]["dur_s"]
        else:
            lo, hi = 0.0, total
        s2, e2 = max(lo, s), min(hi, e)
        if e2 - s2 < 2.0 / fps:
            problems.append(f"{tag} would show from {s:.2f} to {e:.2f} s of a {total:.2f} s film - nothing of that is inside "
                            f"{'its card' if (lo, hi) != (0.0, total) else 'the film'}: it is left out")
            continue
        if (s2, e2) != (s, e):
            problems.append(f"{tag} was set from {s:.2f} to {e:.2f} s and is shown from {s2:.2f} to {e2:.2f} s (the part inside "
                            f"{'its card' if (lo, hi) != (0.0, total) else 'the film'})")
        pos = t.get("pos") if t.get("pos") in POSITIONS else DEFAULT_POS[kind]
        out.append({"kind": kind, "text": text, "sub": " ".join(str(t.get("sub") or "").split()), "pos": pos,
                    "start": s2, "end": e2, "at": at})
    return out, problems


def card_notes(edl: dict, edl_path=None) -> list[str]:
    """What is wrong with the cards of an edit list, one sentence each: a card that holds a frame which is no longer
    the last frame of the segment before it (that segment's clip or out point changed since the card was made), a
    card that no longer stands behind its segment, a card whose text was removed."""
    out = []
    segments = edl.get("segments") or []
    anchored = {str(t.get("at")) for t in listed(edl)}
    for i, s in enumerate(segments):
        if not is_card(s):
            continue
        card, cid = s["card"], str(s.get("id"))
        after = str(card.get("after") or "")
        again = (f"--end-card \"{card.get('text')}\"" if cid == "card_end" else f"--card-after {after} \"{card.get('text')}\"") \
            + (" --background freeze" if card.get("background") == "freeze" else "")
        where = f"add_titles.py {edl_path or '<edit list>'} {again}"
        before = next((e for e in reversed(segments[:i]) if not is_card(e)), None)
        if before is None or str(before.get("id")) != after:
            out.append(f"{cid}: this card was made to stand after {after} and stands "
                       + (f"after {before.get('id')}" if before is not None else "before the first segment")
                       + f" now - put it where it belongs (move the entry in the edit list), or make it again: {where}")
            continue
        held = card.get("frame_of") or {}
        if held and (held.get("clip_sha") != before.get("clip_sha") or held.get("frame") != int(before.get("out_frame") or 0) - 1):
            out.append(f"{cid}: this card holds the last frame of {after} as that segment was - its clip or its out point changed "
                       f"since, so the picture jumps where the card begins. Make the card again: {where}")
        elif held and any(before.get(k) != s.get(k) for k in ("focus_x", "focus_y")):
            out.append(f"{cid}: {after} keeps another part of its picture (focus_x / focus_y "
                       f"{before.get('focus_x', 'middle')} / {before.get('focus_y', 'middle')}) than this card, which holds its last "
                       f"frame ({s.get('focus_x', 'middle')} / {s.get('focus_y', 'middle')}): the picture jumps sideways where the card "
                       f"begins. Give the card's entry the same values, or make the card again: {where}")
        if cid not in anchored:
            out.append(f"{cid}: this card has no text any more (no title is anchored on it) - it is {card.get('seconds')} s of plain "
                       f"picture. Give it its text again ({where}), or take the entry out of the edit list")
    return out


def overlapping(items: list[dict], start_s: float, dur_s: float) -> list[dict]:
    return [t for t in items if t["start"] < start_s + dur_s and t["end"] > start_s]


def layout(w: int, h: int, scale: float = 1.0) -> dict:
    """Type sizes and margins for a frame of this shape. The short side sets the type size, as for the subtitles
    (retime_subtitles.py). A portrait frame keeps clear of what a phone platform draws over the picture: the bar at the
    top, the caption and the account name over the bottom quarter, the row of buttons at the right. `scale` enlarges
    the type (a cover is read at the size of a thumbnail)."""
    portrait = h > w
    k = min(w, h) / 1080.0 * scale
    return {"k": k, "portrait": portrait,
            "title": int(round(120 * k)), "sub": int(round(46 * k)), "caption": int(round(64 * k)), "card": int(round(76 * k)),
            "top": int(round(h * (0.16 if portrait else 0.12))),
            "bottom": int(round(h * (0.30 if portrait else 0.20))),
            "left": int(round(w * (0.08 if portrait else 0.083))),
            "right": int(round(w * (0.13 if portrait else 0.083)))}


def ass_time(t: float) -> str:
    cs = max(0, int(round(t * 100)))
    return f"{cs // 360000}:{cs // 6000 % 60:02d}:{cs // 100 % 60:02d}.{cs % 100:02d}"


def _clean(text: str) -> str:
    """Text as an ASS event shows it: braces would start an override block, a backslash an escape."""
    return text.replace("\\", "/").replace("{", "(").replace("}", ")")


def wrap(text: str, cap: int) -> str:
    """A title longer than one line of the frame is broken into lines of equal length."""
    if cap <= 0 or len(text) <= cap:
        return text
    rows = -(-len(text) // cap)
    size = -(-len(text) // rows)
    return r"\N".join(text[i:i + size] for i in range(0, len(text), size))


def write_ass(path: Path, items: list[dict], w: int, h: int, font: str | None = None, shift: float = 0.0,
              fade: bool = True, scale: float = 1.0) -> dict:
    """Write the titles as an ASS file for a frame of w x h. `shift` is taken off every time (a file for one clip of
    the film, or for a single picture); fade=False shows each text at full strength for its whole time (a still).
    Returns the layout that was used."""
    font = font or default_font()
    lay = layout(w, h, scale)
    k = lay["k"]
    line = max(1, round(2 * k))
    room = w - lay["left"] - lay["right"]
    align = {"top": 8, "center": 5, "bottom": 2}
    margin = {"top": lay["top"], "center": 0, "bottom": lay["bottom"]}
    spacing = {"title": round(14 * k), "caption": round(10 * k), "card": round(16 * k)}
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {w}
PlayResY: {h}
WrapStyle: 2
ScaledBorderAndShadow: yes
YCbCr Matrix: TV.709

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
"""
    styles, rows = [], []
    for kind in KINDS:
        for pos in POSITIONS:
            styles.append(f"Style: {kind}_{pos},{font},{lay[kind]},&H00FFFFFF,&H000000FF,&H00101010,&H80000000,0,0,0,0,100,100,"
                          f"{spacing[kind]},0,1,{0 if kind == 'card' else line},0,{align[pos]},{lay['left']},{lay['right']},{margin[pos]},1")
    for t in items:
        s, e = t["start"] - shift, t["end"] - shift
        ms = int(round(min(0.4, max(0.0, e - s) / 3) * 1000)) if fade else 0
        cap = max(2, int(room / (lay[t["kind"]] + spacing[t["kind"]])))
        text = wrap(_clean(t["text"]), cap)
        if t.get("sub"):
            text += rf"\N{{\fs{lay['sub']}\fsp{round(8 * k)}}}" + _clean(t["sub"])
        rows.append(f"Dialogue: 1,{ass_time(s)},{ass_time(e)},{t['kind']}_{t['pos']},,0,0,0,,"
                    f"{{\\fad({ms},{ms})\\blur{max(1, round(k))}}}{text}")
    path.write_text(head + "\n".join(styles) + "\n\n[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, "
                    "MarginV, Effect, Text\n" + "\n".join(rows) + "\n", encoding="utf-8-sig")
    return lay


def describe(items: list[dict]) -> list[str]:
    """One line per title for a plan: when it shows and what it says."""
    return [f"{t['kind']:<7} {t['start']:7.3f}s - {t['end']:7.3f}s  {t['pos']:<6}  \"{t['text']}\""
            + (f" / \"{t['sub']}\"" if t.get("sub") else "") + ("" if t["at"] in ("start", "end") else f"  (on {t['at']})")
            for t in items]
