#!/usr/bin/env python3
"""A room tone made from filtered noise: the bed that runs under every segment of one scene - without any download.

    python make_ambience.py --list
    python make_ambience.py room --out audio/ep01/amb_office.wav --edl edit/ep01.edl.json --scene office
    python make_ambience.py rain --out audio/ep01/amb_street.wav --seconds 60 --seed 3

A scene's segments are generated one by one, and each brings a slightly different room with it; where a line is spoken
by a recording, the clip's own room is muted altogether. One steady bed under all of them hides both
(references/audio-and-post.md section 2). mix_episode.py takes it from the edit list:
"ambience": {"<scene id>": {"file": ..., "gain_db": ...}} - it loops the file over the scene, keeps 150-6500 Hz of it
and fades it at both ends. --edl with --scene writes that entry; without them the entry is printed.

What is written: a WAV file, 48 kHz, stereo, 16 bit, --seconds long (45 unless said). Its end runs on into its
beginning - the mix loops a bed that is shorter than its scene, and this one has no join to hear. It is set to
-20 LUFS in the band the mix keeps; "gain_db" then puts it where a bed of that kind sits under lines at -16 LUFS.
The same recipe, length and seed give the same file, byte for byte, with the same ffmpeg build.

What it is NOT: a recording of a place. The recipes are filtered noise; their layers follow the ambience recipes of
egguy886/h3-drama-kit (MIT License, the notice is beside the table below), which that author laid under a series of
their own. Here they were measured - level, band, the join of the loop - and NOT listened to. Listen before you
publish, and move "gain_db" by ear: up when the clips bring little room of their own, down when the bed is heard as
a hiss. A recording of a real room, when you have one, is the better bed: the entry in the edit list is the same.

Needs ffmpeg on PATH. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
from guard import run as _guarded  # noqa: E402   a wrong path ends in one line, not in a traceback

SR = 48000
BAND = "highpass=f=150,lowpass=f=6500"      # what mix_episode.py keeps of a bed: nothing a recipe puts outside it is heard
FILE_LUFS = -20.0                           # every file, measured in that band
SPEECH_LUFS = -16.0                         # where mix_episode.py puts the lines
FOLD = 2.0                                  # seconds of the end that are folded onto the beginning

# The layers of the recipes below follow library/ambience.json of egguy886/h3-drama-kit (room_tone, tiled_room,
# server_room, club_hall, night_yard, campus_outdoor, car_cabin, ocean_night, rain_window): the colour of the noise, the
# upper bands, the levels of the layers against each other and the slow rise and fall. Changed here: what lay under
# 150 Hz or over 6500 Hz is moved inside those limits or left out (the mix removes it), the steady tones are left out,
# and the level is one number per recipe instead of one per layer. That file is under the MIT License:
#
#   Copyright (c) 2026 egguy886
#
#   Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
#   documentation files (the "Software"), to deal in the Software without restriction, including without limitation the
#   rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and to
#   permit persons to whom the Software is furnished to do so, subject to the following conditions:
#
#   The above copyright notice and this permission notice shall be included in all copies or substantial portions of
#   the Software.
#
#   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
#   WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
#   COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
#   OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
#
# name -> (what it is, the level of the bed in the mix in LUFS, layers). A layer: the colour of the noise, its band in
# Hz, its level in dB against the other layers and, for some, "move": (times per second, depth 0-1) - a slow rise and fall.
RECIPES = {
    "room": ("a quiet room: the air of an interior with nothing running", -48.0,
             [{"noise": "brown", "hp": 150, "lp": 400, "db": 0}, {"noise": "pink", "hp": 600, "lp": 3000, "db": -10}]),
    "aircon": ("a small hard room with ventilation: bathroom, lift, stairwell", -46.0,
               [{"noise": "brown", "hp": 150, "lp": 350, "db": 0}, {"noise": "pink", "hp": 800, "lp": 5000, "db": -5}]),
    "machine": ("fans and machines: a server room, a garage, a plant room", -44.0,
                [{"noise": "brown", "hp": 150, "lp": 320, "db": 0}, {"noise": "white", "hp": 3000, "lp": 6500, "db": -16}]),
    "hall": ("a large interior with people far off: lobby, hall, restaurant (no voice that can be made out)", -42.0,
             [{"noise": "pink", "hp": 250, "lp": 2400, "db": 0, "move": (0.17, 0.35)}]),
    "night": ("outdoors at night: far traffic, a little wind", -42.0,
              [{"noise": "pink", "hp": 200, "lp": 3200, "db": 0, "move": (0.13, 0.35)}]),
    "wind": ("outdoors by day: wind in the open, traffic far off", -42.0,
             [{"noise": "pink", "hp": 300, "lp": 4000, "db": 0, "move": (0.13, 0.4)},
              {"noise": "white", "hp": 4000, "lp": 6500, "db": -15, "move": (0.09, 0.5)}]),
    "car": ("inside a moving car: road noise", -40.0,
            [{"noise": "brown", "hp": 150, "lp": 500, "db": 0}, {"noise": "pink", "hp": 900, "lp": 4500, "db": -9, "move": (0.3, 0.2)}]),
    "waves": ("by the water: waves that come and go", -40.0,
              [{"noise": "brown", "hp": 150, "lp": 400, "db": 0, "move": (0.08, 0.6)},
               {"noise": "pink", "hp": 500, "lp": 6000, "db": -10, "move": (0.08, 0.5)}]),
    "rain": ("steady rain on a window or a roof", -38.0,
             [{"noise": "pink", "hp": 400, "lp": 6500, "db": 0, "move": (0.21, 0.25)}]),
}


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()


def die(msg: str, code: int = 1) -> None:
    print(msg, file=sys.stderr)
    sys.exit(code)


def graph(layers: list[dict], seconds: float, seed: int) -> str:
    """The filter graph of one bed. Per layer three sources that have nothing in common - centre, left, right - so
    that the bed is wide and loses nothing when the two channels are added up; a slow rise and fall makes a whole
    number of turns in the file (the level at the end is the level at the beginning); the layers are summed; then
    the FOLD seconds after the end are laid over the first FOLD seconds, with gains whose squares add up to one
    (the two are unrelated noise: their powers add). At its last sample the file goes on as it begins."""
    total = seconds + FOLD
    parts, outs, k = [], [], 0
    for n, layer in enumerate(layers):
        chans = []
        for c in range(3):
            parts.append(f"anoisesrc=color={layer['noise']}:sample_rate={SR}:amplitude=0.5:duration={total:.3f}"
                         f":seed={seed * 1000 + n * 3 + c},highpass=f={layer['hp']},lowpass=f={layer['lp']}[s{k}]")
            chans.append(f"[s{k}]")
            k += 1
        move = ""
        if layer.get("move"):
            per_second, depth = layer["move"]
            turns = max(1, round(per_second * seconds))
            move = f",volume=volume='{1 - depth / 2:g}+{depth / 2:g}*sin(2*PI*{turns / seconds:.9f}*t)':eval=frame"
        parts.append(f"{''.join(chans)}amerge=inputs=3,pan=stereo|c0=0.8*c0+0.6*c1|c1=0.8*c0+0.6*c2,volume={layer['db']}dB{move}[l{n}]")
        outs.append(f"[l{n}]")
    parts.append(f"{''.join(outs)}amix=inputs={len(outs)}:normalize=0:duration=longest[sum]" if len(outs) > 1 else f"{outs[0]}anull[sum]")
    parts.append(f"[sum]asplit=3[a][b][c];[a]atrim=0:{FOLD},asetpts=PTS-STARTPTS,afade=t=in:st=0:d={FOLD}:curve=qsin[head];"
                 f"[b]atrim={FOLD}:{seconds:.3f},asetpts=PTS-STARTPTS[body];"
                 f"[c]atrim={seconds:.3f}:{total:.3f},asetpts=PTS-STARTPTS,afade=t=out:st=0:d={FOLD}:curve=qsin[tail];"
                 f"[tail][head]amix=inputs=2:normalize=0:duration=longest[fold];[fold][body]concat=n=2:v=0:a=1,"
                 f"atrim=0:{seconds:.3f},asetpts=PTS-STARTPTS[out]")
    return ";".join(parts)


def ffmpeg(args: list[str], what: str) -> subprocess.CompletedProcess:
    r = subprocess.run(["ffmpeg", "-hide_banner", "-nostdin", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        die(f"ffmpeg failed while {what}: {r.stderr.strip()[-400:]}", 3)
    return r


def measured(path: Path) -> tuple[float, float]:
    """(loudness in LUFS in the band the mix keeps, highest sample peak in dBFS of the file as it is)."""
    r = ffmpeg(["-nostats", "-i", str(path), "-filter_complex", f"[0:a]asplit[x][y];[x]{BAND},ebur128[o];[y]volumedetect[p]",
                "-map", "[o]", "-f", "null", "-", "-map", "[p]", "-f", "null", "-"], "measuring the bed")
    tail = r.stderr[r.stderr.rfind("Summary:"):]
    i = re.search(r"I:\s+(-?[\d.]+) LUFS", tail)
    p = re.search(r"max_volume: (-?[\d.]+) dB", r.stderr)
    if not i or not p:
        die(f"could not read the level of {path} from ffmpeg's report", 3)
    return float(i.group(1)), float(p.group(1))


def wav_args(out: Path) -> list[str]:
    # -bitexact and no metadata: the file names no encoder version, so the same sound is the same bytes
    return ["-c:a", "pcm_s16le", "-ar", str(SR), "-ac", "2", "-bitexact", "-map_metadata", "-1", "-f", "wav", str(out)]


def scenes_of(edl: dict) -> list[str]:
    seen: list[str] = []
    for s in edl.get("segments") or []:
        sc = s.get("scene") if isinstance(s, dict) else None
        if isinstance(sc, str) and sc and sc not in seen:
            seen.append(sc)
    return seen


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("A scene's segments"):])
    ap.add_argument("recipe", nargs="?", help="one of: " + ", ".join(RECIPES) + " (--list says what each is)")
    ap.add_argument("--list", action="store_true", help="the recipes, what each is meant for and where it sits in the mix")
    ap.add_argument("--out", metavar="FILE.wav", help="the file to write (a folder that is not there yet is made)")
    ap.add_argument("--seconds", type=float, default=45.0, help="length of the file, 6-600 (default 45); the mix loops a bed that is shorter than its scene")
    ap.add_argument("--seed", type=int, default=1, help="another seed, another stretch of the same kind of noise (default 1)")
    ap.add_argument("--edl", metavar="EDIT_LIST", help="write the bed into this edit list, for the scene named by --scene")
    ap.add_argument("--scene", metavar="ID", help="the scene the bed runs under (the \"scene\" of the edit list's entries)")
    ap.add_argument("--gain-db", type=float, help="\"gain_db\" of the entry instead of the recipe's own")
    ap.add_argument("--replace", action="store_true", help="with --edl: put this bed in the place of the one the scene has")
    a = ap.parse_args()
    if a.list:
        print(f"{'recipe':<9}{'in the mix':<13}{'gain_db':<9}what it is")
        for name, (what, level, layers) in RECIPES.items():
            print(f"{name:<9}{level:>6.0f} LUFS  {level - FILE_LUFS:>+5.0f}    {what}")
        print(f"(in the mix: where the bed sits when the entry carries the gain_db of the list; the lines sit at {SPEECH_LUFS:g} LUFS. "
              f"All of it is filtered noise - measured, not listened to: set gain_db by ear)")
        return
    if not a.recipe:
        die("name a recipe (--list shows them), or --list", 2)
    if a.recipe not in RECIPES:
        die(f"no recipe \"{a.recipe}\" - there are: {', '.join(RECIPES)} (--list says what each is)", 2)
    if not a.out:
        die("--out <file.wav> is missing", 2)
    out = Path(a.out)
    if out.suffix.lower() != ".wav":
        die(f"--out {a.out}: the bed is written as a WAV file - give a name that ends in .wav", 2)
    if not 6.0 <= a.seconds <= 600.0:
        die(f"--seconds {a.seconds:g}: between 6 and 600 (the mix loops a bed that is shorter than its scene; at 30-60 s the rise and "
            f"fall of a recipe does not come round often enough to be heard as a pattern)", 2)
    if not 0 <= a.seed <= 4_000_000:
        die(f"--seed {a.seed}: a whole number from 0 to 4000000", 2)
    if bool(a.edl) != bool(a.scene):
        die("--edl and --scene go together: the edit list, and the scene of it the bed runs under", 2)
    if not shutil.which("ffmpeg"):
        die("ffmpeg is not on PATH", 3)
    edl = edl_path = None
    if a.edl:                                   # everything that can be refused is refused before the file is written
        edl_path = Path(a.edl)
        edl = json.loads(edl_path.read_text(encoding="utf-8-sig"))
        if not isinstance(edl, dict) or not isinstance(edl.get("segments"), list) or isinstance(edl.get("characters"), list):
            die(f"{a.edl} is not an edit list (an edit list has \"segments\" with a \"video\" each; a storyboard is what make_edl.py reads)", 2)
        known = scenes_of(edl)
        if a.scene not in known:
            die(f"--scene {a.scene}: no entry of {a.edl} is in that scene - its scenes are: {', '.join(known) or '(none: its entries name no scene)'}", 2)
        beds = edl.get("ambience")
        if beds is not None and not isinstance(beds, dict):
            die(f"{a.edl}: \"ambience\" is an object (scene id: {{\"file\": ..., \"gain_db\": ...}}), found {type(beds).__name__}", 2)
        has = (beds or {}).get(a.scene)
        if has and not a.replace and not (isinstance(has, dict) and Path(str(has.get("file") or "")).as_posix() == out.as_posix()):
            die(f"scene {a.scene} already has a bed in {a.edl}: {has.get('file') if isinstance(has, dict) else has} - "
                f"--replace puts this one in its place (the film is then to be mixed again)", 2)
    what, level, layers = RECIPES[a.recipe]
    gain = a.gain_db if a.gain_db is not None else level - FILE_LUFS
    was_there = out.is_file()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="h3amb_") as tmp:
        raw = Path(tmp) / "raw.wav"
        ffmpeg(["-v", "error", "-y", "-filter_complex", graph(layers, a.seconds, a.seed), "-map", "[out]",
                "-c:a", "pcm_f32le", "-ar", str(SR), str(raw)], "making the noise")
        lufs, peak = measured(raw)
        lift = FILE_LUFS - lufs
        if peak + lift > -1.0:                  # no recipe of the list comes near this; a level that would clip is not written
            die(f"the bed would reach {peak + lift:+.1f} dBFS at {FILE_LUFS:g} LUFS - not written", 3)
        final = Path(tmp) / "bed.wav"
        ffmpeg(["-v", "error", "-y", "-i", str(raw), "-af", f"volume={lift:.3f}dB", *wav_args(final)], "setting the level")
        lufs, peak = measured(final)
        shutil.copyfile(final, out)
    print(f"wrote {out.as_posix()}{' (it was there: written over)' if was_there else ''}: {a.recipe} - {what}; {a.seconds:g} s, "
          f"48 kHz stereo, seed {a.seed}")
    print(f"  level: {lufs:.1f} LUFS in the band the mix keeps (150-6500 Hz), highest peak {peak:.1f} dBFS; the end runs on into the "
          f"beginning ({FOLD:g} s folded over)")
    under = SPEECH_LUFS - (FILE_LUFS + gain)
    print(f"  with \"gain_db\": {gain:g} it sits at about {FILE_LUFS + gain:.0f} LUFS in the mix - {under:.0f} LU under the lines. Filtered "
          f"noise, measured and not listened to: listen, and move gain_db by ear")
    entry = {"file": out.as_posix(), "gain_db": gain}
    if edl is not None:
        beds = edl.get("ambience") if isinstance(edl.get("ambience"), dict) else {}
        had = beds.get(a.scene)
        beds[a.scene] = entry
        edl["ambience"] = beds
        edl_path.write_text(json.dumps(edl, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{edl_path.as_posix()}: scene {a.scene} has this bed now" + (f" (in the place of {had.get('file') if isinstance(had, dict) else had})"
                                                                            if had and had != entry else "")
              + " - mix again: mix_episode.py lays it under every entry of that scene, looped, and fades it at both ends")
    else:
        print(f"  into the edit list, for the scene it runs under:  \"ambience\": {{\"<scene id>\": {json.dumps(entry, ensure_ascii=False)}}}"
              f"   (or run this again with --edl <edit list> --scene <scene id>)")


if __name__ == "__main__":
    _guarded(main)
