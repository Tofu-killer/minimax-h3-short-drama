"""How neighbouring segments of one scene differ in brightness and tint, and what evening them out would do.

A film is cut from clips that were sampled one by one. Two clips of the same room rarely come out with the same
exposure and white balance, and at the cut between them the jump reads as a mistake. This module measures each clip
of an edit list, compares neighbours that play in the same scene, and works out a bounded correction towards the
middle of the group: a gain and a shift on luma, a shift on each chroma plane.

The method follows egguy886/h3-drama-kit (assemble_episode.py / cinema_stitch.py, MIT licence): 9 frames per clip,
the median of the group as the target, a strength below 1 (0.7 there, 0.65 in its later stitcher), and limits beyond
which a difference counts as a change of light in the story and is left alone. Two things are done differently here:

  * Numbers are taken and the correction is applied in the clip's own Y'CbCr, not in RGB. A plain RGB lookup filter
    in ffmpeg converts through two colour matrices, and a clip that is tagged BT.709 does not come back with the
    colours it had (measured on a test pattern: 26 dB PSNR against the untouched picture, with a lookup that changes
    nothing). A per-plane lookup in Y'CbCr converts nothing.
  * Saturation is left alone: how colourful a picture is depends on what is in it far more than on how it was lit.

The numbers describe the WHOLE picture. A close-up of a face and a wide view of the same room differ in them with
the light unchanged, so they point at cuts worth looking at - they do not prove a mistake. The limits and thresholds
are starting values taken from that kit's settings; they were not calibrated on films made with this skill.

A correction is a lookup on 8-bit planes: every value moves by a whole step. What is left after evening out can be
half a step per clip (0.2 % of the range) away from the plan - measured: two clips planned to meet at one tint ended
one step apart. Stretching 8-bit luma can also show as bands in a smooth dark wall; the limits keep the stretch
small, and the place to look is the darkest smooth surface of a corrected clip.

Standard library + ffmpeg.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from statistics import median

W, H, FRAMES = 96, 54, 9
STRENGTH = 0.7                        # how far each clip is moved towards the middle of its group
GAIN = (0.85, 1.15)                   # contrast is evened out only inside these limits, otherwise left as it is
SHIFT = 0.06                          # limits of a correction: mean brightness, as a share of black-to-white ...
TINT = 0.03                           # ... and each chroma plane, as a share of its range. Beyond them: not touched
SEE_Y, SEE_C, SEE_CONTRAST = 0.025, 0.010, 0.15      # neighbours that differ by more than this are named
FLAT = 0.012                          # ... contrast only when the spreads also differ by this much: between two nearly
                                      # even pictures (a dark wall, fog) the ratio of two tiny spreads says nothing
MIN_GAIN, MIN_Y, MIN_C = 0.012, 0.005, 0.003         # a correction smaller than this is not made


def measure(path: Path, start: float = 0.0, seconds: float | None = None, n: int = FRAMES) -> dict | None:
    """Brightness, contrast and tint of a stretch of a clip: n frames spread over [start, start + seconds) (to the end
    of the clip without `seconds`), each reduced to 96x54 in Y'CbCr. Per frame the mean and the spread of luma and the
    mean of both chroma planes are taken; the result is the median over the frames, so that one flash, one insert or
    a cut to black does not move it.
    -> {"y": 0 black .. 1 white, "contrast": spread of luma, "u" / "v": chroma offsets (0 = neutral, u up = bluer,
        v up = redder), "frames": frames read}, or None when ffmpeg gives no frame."""
    cmd = ["ffmpeg", "-v", "error"]
    if start > 0:
        cmd += ["-ss", f"{start:.3f}"]
    cmd += ["-i", str(path)]
    if seconds and seconds > 0:
        cmd += ["-t", f"{seconds:.3f}"]
    rate = n / max(0.5, seconds) if seconds and seconds > 0 else 1.0
    cmd += ["-an", "-vf", f"fps={rate:.4f},scale={W}:{H}:flags=area,format=yuv444p", "-f", "rawvideo", "-"]
    raw = subprocess.run(cmd, capture_output=True).stdout
    plane = W * H
    size = plane * 3
    rows = []
    for i in range(0, len(raw) - size + 1, size):
        y, u, v = raw[i:i + plane], raw[i + plane:i + 2 * plane], raw[i + 2 * plane:i + size]
        my = sum(y) / plane
        spread = max(0.0, sum(x * x for x in y) / plane - my * my) ** 0.5
        rows.append(((my - 16) / 219, spread / 219, (sum(u) / plane - 128) / 224, (sum(v) / plane - 128) / 224))
    if not rows:
        return None
    out = {k: round(median(r[j] for r in rows), 4) for j, k in enumerate(("y", "contrast", "u", "v"))}
    out["frames"] = len(rows)
    return out


def groups(segments: list) -> list[list[dict]]:
    """Runs of neighbouring entries that play in the same scene, two or more each. Only the cuts inside such a run
    are compared: between two scenes another light is expected. An entry with "match": false (set by hand: the light
    changes there on purpose - a lamp goes out, the scene returns at night) ends the run and stands alone."""
    out, run = [], []
    for seg in segments:
        scene = seg.get("scene") if seg.get("match", True) is not False else None
        if run and scene and scene == run[-1].get("scene"):
            run.append(seg)
            continue
        if len(run) > 1:
            out.append(run)
        run = [seg] if scene else []
    if len(run) > 1:
        out.append(run)
    return out


def said(dy: float, du: float, dv: float, contrast: float, spread: float = 1.0) -> str:
    """The second clip against the first, in words: 'darker by 5 % of the range, warmer, flatter'.
    `contrast` is the ratio of the two luma spreads, `spread` their difference."""
    out = []
    if abs(dy) >= SEE_Y:
        out.append(f"{'brighter' if dy > 0 else 'darker'} by {abs(dy) * 100:.0f} % of the range")
    if max(abs(du), abs(dv)) >= SEE_C:
        warm, magenta = dv - du, dv + du
        out.append(("warmer" if warm > 0 else "cooler") if abs(warm) >= abs(magenta) else
                   ("more magenta" if magenta > 0 else "greener"))
    if (contrast > 1 + SEE_CONTRAST or contrast < 1 / (1 + SEE_CONTRAST)) and abs(spread) >= FLAT:
        out.append("harder in contrast" if contrast > 1 else "flatter")
    return ", ".join(out)


def plan(edl: dict, resolve, strength: float = STRENGTH) -> dict:
    """Measure the clips that share a scene with a neighbour and say what was found.
    `resolve(path)` turns a clip path of the edit list into a file path.
    -> {"looks":  {segment id: measure()},
        "seams":  [{"a", "b", "scene", "dy", "du", "dv", "contrast", "said"}]   every cut inside a scene; "said" is
                  empty when the two sides agree,
        "fixes":  {segment id: {"gain", "lift", "shift", "du", "dv", "group": [ids]}}   luma' = gain * luma + lift
                  (which moves the mean brightness by "shift"), chroma planes shifted; only clips that need it,
        "apart":  {segment id: why it is too far from its group to be evened out},
        "unread": [segment ids whose clip could not be measured]}"""
    looks, seams, fixes, apart, unread = {}, [], {}, {}, []
    for run in groups(edl.get("segments") or []):
        got = []
        for seg in run:
            fps = float(seg.get("src_fps") or edl.get("fps") or 24)
            first, last = int(seg.get("in_frame") or 0), int(seg.get("out_frame") or 0)
            m = measure(resolve(seg["video"]), first / fps, max(0.0, (last - first) / fps) or None) if seg.get("video") else None
            if m is None:
                unread.append(seg["id"])
                continue
            looks[seg["id"]] = m
            got.append(seg)
        for a, b in zip(run, run[1:]):
            if a["id"] in looks and b["id"] in looks:
                la, lb = looks[a["id"]], looks[b["id"]]
                dy, du, dv = lb["y"] - la["y"], lb["u"] - la["u"], lb["v"] - la["v"]
                ratio = lb["contrast"] / max(la["contrast"], 1e-3)
                seams.append({"a": a["id"], "b": b["id"], "scene": a.get("scene"), "dy": round(dy, 4), "du": round(du, 4),
                              "dv": round(dv, 4), "contrast": round(ratio, 3),
                              "said": said(dy, du, dv, ratio, lb["contrast"] - la["contrast"])})
        if len(got) < 2:
            continue

        def moves(members: list) -> dict:
            """Per member: (gain, shift, du, dv) towards the middle of `members`."""
            mid = {k: median(looks[s["id"]][k] for s in members) for k in ("y", "contrast", "u", "v")}
            out = {}
            for seg in members:
                m = looks[seg["id"]]
                out[seg["id"]] = ((m["contrast"] + strength * (mid["contrast"] - m["contrast"])) / max(m["contrast"], 1e-3),
                                  strength * (mid["y"] - m["y"]), strength * (mid["u"] - m["u"]), strength * (mid["v"] - m["v"]))
            return out

        def too_far(move: tuple) -> list[str]:
            _gain, shift, du, dv = move
            return ([f"brightness {shift * 100:+.0f} % of the range"] if abs(shift) > SHIFT else []) \
                + ([f"a tint shift of {max(abs(du), abs(dv)) * 100:.1f} %"] if max(abs(du), abs(dv)) > TINT else [])

        # a clip that stands apart is taken out before the middle of the others is found, so that it does not pull
        # them towards itself; then the same test once more among those that stay
        members = got
        for _round in (1, 2):
            if len(members) < 2:
                break
            found = moves(members)
            far = {sid: too_far(mv) for sid, mv in found.items() if too_far(mv)}
            for sid, what in far.items():
                apart[sid] = (f"evening it out would take {', '.join(what)} - more than a drift between two takes: "
                              f"taken as a change of light that belongs to the story (or as a clip made another way)")
            if not far:
                break
            members = [seg for seg in members if seg["id"] not in far]
        if len(members) < 2:
            continue
        ids = [seg["id"] for seg in members]
        for seg in members:
            gain, shift, du, dv = moves(members)[seg["id"]]
            if too_far((gain, shift, du, dv)):               # still apart after the second look: left alone
                continue
            if not GAIN[0] <= gain <= GAIN[1] or abs(gain - 1) * looks[seg["id"]]["contrast"] < FLAT * strength / 3:
                # contrast depends on what is in the frame (a window, a close-up) more than brightness and tint do: a
                # big difference is not evened out, and it does not stop the other two from being evened out
                gain = 1.0
            m = looks[seg["id"]]
            if abs(gain - 1) > MIN_GAIN or abs(shift) > MIN_Y or max(abs(du), abs(dv)) > MIN_C:
                # luma' = gain * (luma - m) + m + shift: the contrast turns around the clip's own mean brightness
                fixes[seg["id"]] = {"gain": round(gain, 4), "lift": round(m["y"] + shift - gain * m["y"], 4),
                                    "shift": round(shift, 4), "du": round(du, 4), "dv": round(dv, 4), "group": ids}
    return {"looks": looks, "seams": seams, "fixes": fixes, "apart": apart, "unread": unread}


def lut(fix: dict) -> str:
    """The ffmpeg filter that applies one clip's correction to 8-bit limited-range Y'CbCr (put `format=yuv420p`
    before it). Luma and chroma are separate planes there: nothing is converted and nothing is resampled."""
    # round(): the filter cuts the result of its expression down to a whole code value, which would darken every
    # corrected clip by half a step and turn a chroma shift of 1.99 into 1
    return (f"lutyuv=y='clip(round((val-16)*{fix['gain']:.4f}+16+{fix['lift'] * 219:.2f}),0,255)'"
            f":u='clip(round(val+{fix['du'] * 224:.2f}),0,255)':v='clip(round(val+{fix['dv'] * 224:.2f}),0,255)'")


def fix_said(fix: dict) -> str:
    """One clip's correction in words a person can repeat by hand in an editor: 'darker by 2 % of the range, warmer'."""
    out = []
    shift = float(fix.get("shift") or 0)
    if abs(shift) > MIN_Y:
        out.append(f"{'brighter' if shift > 0 else 'darker'} by {abs(shift) * 100:.1f} % of the range")
    if abs(fix["gain"] - 1) > MIN_GAIN:
        out.append(f"contrast x{fix['gain']:.2f}")
    if max(abs(fix["du"]), abs(fix["dv"])) > MIN_C:
        warm, magenta = fix["dv"] - fix["du"], fix["dv"] + fix["du"]
        out.append(("warmer" if warm > 0 else "cooler") if abs(warm) >= abs(magenta) else
                   ("more magenta" if magenta > 0 else "greener"))
    return ", ".join(out) or "a change too small to name"


def not_in_export(report: dict | None, where: str) -> str:
    """For the exporters: the mix report says clips were evened out, and an exported timeline plays the clips
    themselves. One sentence naming what to repeat by hand, or '' when there is nothing to say."""
    fixes = ((report or {}).get("match_scenes") or {}).get("fixes") or {}
    if not fixes:
        return ""
    return (f"the mix evened out {len(fixes)} clip(s) in brightness / tint (--match-scenes). {where[:1].upper() + where[1:]} plays the clips "
            f"themselves, so that correction is not in it - repeat it by hand there, or deliver the mixed film: "
            + "; ".join(f"{sid} {fix_said(f)}" for sid, f in fixes.items()))


def lines(found: dict, fixing: bool = False) -> list[str]:
    """What plan() found, one line per cut that differs (and per clip that stands apart), for a person to read."""
    out = []
    for s in found["seams"]:
        if not s["said"]:
            continue
        out.append(f"{s['a']} -> {s['b']} (scene {s['scene']}): {s['b']} is {s['said']}")
    for sid, why in found["apart"].items():
        out.append(f"{sid}: {why}" + (" - left as it is" if fixing else ""))
    return out
