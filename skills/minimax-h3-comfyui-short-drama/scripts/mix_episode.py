#!/usr/bin/env python3
"""Assemble and master an episode from the EDL: frame-accurate cuts, timeline mix, loudness, optional burned subtitles.

    python3 mix_episode.py edit/ep01.edl.json --out final/ep01.mp4
    python3 mix_episode.py edit/ep01.edl.json --out final/ep01.mp4 --ass subs/ep01.ass --stems-out audio/ep01/stems

--stems-out writes the pre-master buses that carry sound: <name>.takes.wav when every segment plays its own
sound (dialogue and the takes' own effects are one track then), or <name>.dialogue.wav when separate dialogue
stems are used, plus <name>.effects.wav / <name>.music.wav when those exist.

Stages (each writes a file; --keep-temp DIR keeps them, so a failure is easy to locate):
  1. picture   every segment is cut on exact clip frames [in_frame, out_frame), conformed to the timeline fps and
               delivery size (lanczos; --fit cover crops, contain pads), subtitles burned in the same pass when
               --ass is given, encoded ONCE, then concatenated without re-encoding. Positions come from summed
               frame counts (h3lib/edl.py), never from summed seconds.
               --match-scenes: neighbouring segments of one scene are brought closer in brightness and tint in
               that same encode (h3lib/look.py: each clip is moved 70 % of the way to the middle of its group;
               a clip that differs by more than a drift between two takes is left alone, and so is every segment
               whose entry has "match": false). Off unless asked for; --dry-run prints what it would do.
  2. dialogue  each segment's sound (the take's own audio = "native", or a dialogue stem named in the EDL) is
               trimmed, level-matched, given 10 ms / 120 ms fades and placed at its timecode; an L-cut lets it
               outlast its picture. Level matching uses the loudness of the SPOKEN parts (line times written by
               retime_subtitles.py) - a take with one short line and a lot of room tone is not turned up just
               because it is quiet on average. Gain is capped so loud non-dialogue peaks are limited by <= 4 dB.
  3. effects   optional non-dialogue stems and one looping ambience bed per scene (band-limited, low level).
  4. music     optional score, faded, and lowered under every spoken line (default 9 dB) with a gain envelope
               drawn from the line times - exact, and not fooled by sound effects. Without line times it falls
               back to a sidechain compressor keyed on the takes' own sound (weaker: about 6 dB on speech).
  5. master    sum -> gain to the programme target (default -14 LUFS); a limiter is added only when the gain
               would push the true peak above the ceiling (default -1.5 dBTP). No dynamic loudnorm, no pumping.
  6. mux + verify  picture and sound must have the same length (+-2 frames), measured loudness within +-1 LU of
               target, true peak <= -1.0 dBTP. A JSON report is written next to the output.

EDL fields used: fps, width, height, segments[{id, video, src_fps, in_frame, out_frame, audio ("native" | path |
null), nondialogue, l_cut, j_cut, scene, match, focus_x, focus_y, lines[{start, end, gain_db, audio, audio_shift}]}],
ambience{scene: {file, gain_db}},
music{file, gain_db, fade_in, fade_out, loop, duck{depth_db, pre, post, attack, release, mode ("lines" |
"sidechain"), threshold, ratio}},
loudness{dialogue_lufs, program_lufs, true_peak}.
Build the EDL with make_edl.py, run retime_subtitles.py (fills line times), then mix.

Before mixing, the clips are compared with the takes the storyboard records as accepted at that moment (the edit
list names its storyboard): a clip that is not the accepted take nor a clean second pass of it, or a segment of the
storyboard that is not in the edit, is a WARN - and the run ends with exit code 4, so that a film made of something
else than what was chosen is not mistaken for the finished one. A cut made on purpose before the takes are settled:
--rough-cut (same warnings, exit code 0).

The words are compared too. A subtitle shows the edit list's own copy of a line (`lines[].text`, taken from the
storyboard when the entry is built). When that copy is not what the clip was made to speak - the line was edited in
the storyboard after the take was made, and the entry rebuilt since - the film would show words nobody says: a WARN,
and exit code 4 as well. A line with its own recording (`lines[].audio`) is left out; a take that was listened to and
does speak the new words is recorded with observe_take.py --lines-ok.

A run that replaces a film made with --match-scenes or with burned-in subtitles, and is not asked for the same
again, says so (a WARN, with the option to add): the report beside the film is what remembers how it was made.

Exit codes: 0 ok, 1 acceptance failed, 2 bad or missing input, 3 ffmpeg/ffprobe missing, 4 technically sound but not
the film that was chosen, or with subtitles nobody speaks (see above). Standard library + ffmpeg.
"""
from __future__ import annotations

import argparse
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import edl as edl_lib  # noqa: E402
import look  # noqa: E402
import titles as title_lib  # noqa: E402
from guard import quoted as _quoted  # noqa: E402   a name with a space in a command the mix prints


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()

AR = 48000
STEREO = f"aresample={AR},aformat=sample_fmts=fltp:channel_layouts=stereo"


def run(cmd: list[str], what: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if r.returncode != 0:
        tail = "\n".join(r.stderr.strip().splitlines()[-12:])
        sys.exit(f"ffmpeg failed while {what}:\n{tail}\n(command: {' '.join(cmd[:14])} ...)")
    return r


def has_audio(path: Path) -> bool:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_name",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    return bool(r.stdout.strip())


def stream_duration(path: Path, kind: str) -> float:
    r = subprocess.run(["ffprobe", "-v", "error", "-select_streams", f"{kind}:0", "-show_entries", "stream=duration",
                        "-of", "csv=p=0", str(path)], capture_output=True, text=True, encoding="utf-8", errors="replace")
    try:
        return float(r.stdout.strip().splitlines()[0])
    except (ValueError, IndexError):
        r = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(path)],
                           capture_output=True, text=True, encoding="utf-8", errors="replace")
        try:
            return float(r.stdout.strip())
        except ValueError:
            return 0.0


def measure(path: Path, pre: str = "") -> tuple[float, float] | None:
    """(integrated LUFS, true peak dBTP) of path after the optional `pre` filter chain; None when (near) silent."""
    af = (pre + "," if pre else "") + "loudnorm=print_format=json"
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", af, "-f", "null", "-"], "measuring loudness")
    m = re.findall(r"\{[^{}]*\"input_i\"[^{}]*\}", r.stderr, re.S)
    if not m:
        return None
    try:
        d = json.loads(m[-1])
        i, tp = float(d["input_i"]), float(d["input_tp"])
    except (ValueError, KeyError):
        return None
    if math.isinf(i) or math.isnan(i) or i < -60:
        return None
    return i, (tp if not (math.isinf(tp) or math.isnan(tp)) else -99.0)


def recording_level(path: Path, length: float | None) -> tuple[float, float] | None:
    """measure() for the recording of one line. A word shorter than the meter's 0.4 s block (one syllable, cut tight)
    reads "-inf" there however loud it is, so a short file is looped before it is measured - repeating the same
    material does not change its loudness. None: there really is no sound in it."""
    got = measure(path)
    if got is not None or not length or length >= 3.0:
        return got
    return measure(path, f"aresample={AR},aloop=loop=-1:size={max(1, int(length * AR))},atrim=end=6")


def window_lufs(path: Path, t0: float, t1: float) -> float | None:
    """Integrated loudness of [t0, t1). Windows under 3 s are looped to 6 s first: the meter needs a few
    seconds of signal, and repeating the same material does not change its loudness."""
    d = t1 - t0
    af = f"atrim=start={t0:.6f}:end={t1:.6f},asetpts=PTS-STARTPTS,aresample={AR}"
    if d < 3.0:
        af += f",aloop=loop=-1:size={max(1, int(d * AR))},atrim=end=6"
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", af + ",ebur128", "-f", "null", "-"],
            "measuring a line's loudness")
    m = re.search(r"I:\s*(-?[\d.]+) LUFS", r.stderr[r.stderr.rfind("Summary:"):])
    if not m or float(m.group(1)) < -60:
        return None
    return float(m.group(1))


def ebur128(path: Path) -> tuple[float | None, float | None]:
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-vn", "-af", "ebur128=peak=true", "-f", "null", "-"],
            "verifying loudness")
    summ = r.stderr[r.stderr.rfind("Summary:"):]
    i = re.search(r"I:\s*(-?[\d.]+) LUFS", summ)
    p = re.search(r"Peak:\s*(-?[\d.]+) dBFS", summ)
    return (float(i.group(1)) if i else None, float(p.group(1)) if p else None)


_LATENCY_OPT: bool | None = None


def limiter(limit_db: float) -> str:
    """Brick-wall limiter without the 5 ms look-ahead delay (it would otherwise shift the sound against the picture)."""
    global _LATENCY_OPT
    if _LATENCY_OPT is None:
        r = subprocess.run(["ffmpeg", "-hide_banner", "-h", "filter=alimiter"], capture_output=True, text=True, encoding="utf-8", errors="replace")
        _LATENCY_OPT = "latency" in r.stdout
    lim = 10 ** (limit_db / 20.0)
    if _LATENCY_OPT:
        return f"alimiter=limit={lim:.4f}:attack=5:release=50:level=false:latency=1"
    return f"alimiter=limit={lim:.4f}:attack=5:release=50:level=false,atrim=start=0.005,asetpts=PTS-STARTPTS"


def fit(n: int) -> str:
    """Force a stream to exactly n samples (timestamps rebuilt from the sample count, then pad / cut)."""
    return f"asetpts=N/SR/TB,apad=whole_len={n},atrim=end_sample={n}"


def wav_out(dest: Path) -> list[str]:
    return ["-c:a", "pcm_s24le", "-ar", str(AR), str(dest)]


def silence(dest: Path, n: int) -> None:
    run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"anullsrc=r={AR}:cl=stereo", "-af", f"atrim=end_sample={n}",
         *wav_out(dest)], "writing silence")


def voice_span(path: Path, tmp: Path) -> tuple[float, float] | None:
    """Where the voice starts and ends in a recording of one line, in seconds into the file: a recording made at a desk
    has a breath of room before the first word, and laid from its first sample the words would come late by that much.
    None when it cannot be told (no numpy, no clear voice): the file is then laid from its first sample."""
    try:
        import numpy as np
        import speech
        wav = tmp / f"span_{abs(hash(str(path))) % 10 ** 8}.wav"
        if not speech.extract_wav(path, wav):
            return None
        env, hop = speech.envelope(wav)
    except Exception:  # noqa: BLE001
        return None
    if len(env) < 10:
        return None
    floor, peak = float(np.percentile(env, 10)), float(env.max())
    thr = max(peak - 30.0, min(floor + 8.0, peak - 22.0))
    loud = env >= thr
    run_, on = 0, None
    for i, v in enumerate(loud):                         # the first stretch of 50 ms above the threshold
        run_ = run_ + 1 if v else 0
        if run_ >= 5:
            on = i - 4
            break
    if on is None:
        return None
    off = int(np.where(loud)[0][-1]) + 1
    return round(on * hop, 3), round(off * hop, 3)


def free_cut_skips(edl: dict, ln: dict) -> bool:
    """A line of a cut made by hand that is not spoken in the part of the clip its entry shows (see edl.cut_away)."""
    return edl_lib.cut_away(edl, ln)


def line_recordings(plan: list, resolve, tmp: Path, loud: dict, amb_cfg: dict, warnings: list, edl_name: str = "") -> dict:
    """Lines spoken again by the user (`lines[].audio`): where each recording goes, how loud, and how long the clip's
    own sound gives way. Prints one line for each and adds to `warnings`. -> {segment id: [(line, placement)]}"""
    dubs: dict[str, list] = {}
    for p in plan:
        s = p["seg"]
        for ln in s.get("lines") or []:
            if not ln.get("audio") or ln.get("start") is None or ln.get("end") is None:   # no time: a line a free cut leaves out
                continue
            rec = resolve(ln["audio"])
            length = stream_duration(rec, "a")
            span = voice_span(rec, tmp)
            on, off = span if span else (0.0, length)
            shift = float(ln.get("audio_shift") or 0.0)
            start, end = float(ln["start"]), float(ln["end"])
            spoken = max(end - start, off - on)                  # the recording may run longer than the line it replaces
            level = recording_level(rec, length)
            g = 0.0 if level is None else max(-20.0, min(20.0, loud["dialogue_lufs"] - level[0], -1.0 - level[1]))
            dubs.setdefault(p["id"], []).append((ln, {"path": rec, "at": start + shift - on, "gain": g, "length": length,
                                                      "mute": (start + min(0.0, shift), start + shift + spoken)}))
            print(f"  {p['id']:>6}  the line '{str(ln.get('text'))[:12]}' is spoken by {ln['audio']}: its voice "
                  + (f"({on:.2f}-{off:.2f} s of the file)" if span else "(start not found: laid from the file's first sample)")
                  + f" goes on {start + shift:.2f} s of the segment, {g:+.1f} dB; the clip's sound is muted "
                    f"{start + min(0.0, shift):.2f}-{start + shift + spoken:.2f} s")
            over = start + shift + spoken - p["dur_s"]
            if over > 0.15:
                warnings.append(f"{p['id']}: the recording {ln['audio']} runs {over:.1f} s past the end of the segment (its voice is "
                                f"{off - on:.1f} s long, the line starts {start:.1f} s into a {p['dur_s']:.1f} s segment): it is heard "
                                f"over the next one. Record it shorter, or move the cut")
            if off - on > (end - start) * 1.35 + 0.2 or off - on < (end - start) * 0.6 - 0.2:
                warnings.append(f"{p['id']}: the recording {ln['audio']} speaks for {off - on:.1f} s, the mouth in the clip moves "
                                f"for {end - start:.1f} s (the line as it was timed): voice and lips will not match. Speak it at "
                                f"the clip's pace, or make the take again with the new line (the lip-sync routes in "
                                f"references/audio-and-post.md were not run here)")
            if not s.get("scene") in amb_cfg and not s.get("nondialogue"):
                hole = f"{p['id']}: under the recorded line the clip's own room is muted too"
                if not any(w.startswith(hole) for w in warnings):
                    sc = s.get("scene")
                    bed = (f"make_ambience.py room --out {_quoted(f'audio/{edl_lib.list_name(edl_name)}/amb_{sc}.wav')} --edl "
                           f"{_quoted(edl_name)} --scene {_quoted(sc)} (--list: the other recipes)"
                           if sc and edl_name else "make_ambience.py makes one")
                    warnings.append(f"{hole} - a recording made in another room sounds cut in. A scene ambience in the edit list "
                                    f"(\"ambience\": {{\"{sc or '<scene id>'}\": {{\"file\": ...}}}}) runs under both and hides the seam: "
                                    f"a recording of a room, or a bed made from noise - {bed}")
    return dubs


def focus(seg: dict, key: str) -> float | None:
    """`focus_x` / `focus_y` of an edit entry: which part of the clip stays when --fit cover crops it (0 = the left or
    top edge, 0.5 = the middle, 1 = the right or bottom edge). None = not set."""
    v = seg.get(key)
    if v is None:
        return None
    try:
        v = float(v)
    except (TypeError, ValueError):
        v = -1.0
    if not 0.0 <= v <= 1.0:
        sys.exit(f"{seg.get('id', '?')}: \"{key}\" in the edit list takes a number from 0 to 1 (0.5 = the middle) - got {seg.get(key)!r}")
    return v


def energy_mean(pairs: list[tuple[float, float]]) -> float:
    """Duration-weighted mean of loudness values (in the power domain)."""
    w = sum(d for _l, d in pairs)
    return 10 * math.log10(sum(d * 10 ** (l / 10) for l, d in pairs) / w)


def heard(ln: dict) -> bool:
    """The line's times are where it is spoken: found by retime_subtitles.py, or set by hand ("locked")."""
    return bool(ln.get("locked")) or ln.get("needs_review") != "not_heard"


def untimed_reason(lines: list) -> str:
    """Why no speech window can be taken from these EDL lines - and what to do about it, which differs: lines that
    were never timed need retime_subtitles.py; lines it ran on and did not hear need ears, not another run."""
    timed = [ln for ln in lines if ln.get("start") is not None and ln.get("end") is not None]
    if not timed:
        return "no line times in the EDL: run retime_subtitles.py before mixing"
    if not any(heard(ln) for ln in timed):
        return ("retime_subtitles.py ran and did not hear the line(s) in the take (needs_review: not_heard; the times it "
                "wrote are placeholders), so running it again changes nothing. Listen: if the line is spoken, set its "
                "\"start\" / \"end\" in the EDL and add \"locked\": true; if it is not, the take needs a re-roll")
    return "the timed line(s) are too short or too quiet to measure"


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("edl")
    ap.add_argument("--out", required=True)
    ap.add_argument("--ass", help="burn this ASS/SRT subtitle file into the picture (same encode, no extra generation loss)")
    ap.add_argument("--fit", choices=["cover", "contain"], default="cover", help="how clips of another aspect meet the delivery size")
    ap.add_argument("--match-scenes", action="store_true",
                    help="bring neighbouring segments of one scene closer in brightness and tint (see stage 1 above)")
    ap.add_argument("--match-strength", type=float, default=look.STRENGTH,
                    help="with --match-scenes: how far each clip moves towards the middle of its group, 0..1 (default %(default)s)")
    ap.add_argument("--replace-film", action="store_true",
                    help="write over --out although the film there was mixed from ANOTHER edit list (without this the mix "
                         "stops: a recap or a trailer mixed over the episode's film is gone for good)")
    ap.add_argument("--no-titles", action="store_true",
                    help="leave out the titles of the edit list (a version without words on the picture; cards stay as "
                         "plain pictures)")
    ap.add_argument("--crf", type=int, default=16)
    ap.add_argument("--preset", default="medium")
    ap.add_argument("--no-music", action="store_true")
    ap.add_argument("--no-take-normalize", action="store_true", help="keep every take's own level")
    ap.add_argument("--stems-out", help="also write dialogue / effects / music stems (pre-master, time-aligned) to this folder")
    ap.add_argument("--keep-temp", help="keep intermediate files in this folder")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and stop")
    ap.add_argument("--rough-cut", action="store_true",
                    help="a cut made on purpose before every take is accepted: clips that are not accepted takes (and subtitles "
                         "the clip does not speak) are still reported, but the run ends with exit code 0 instead of 4")
    a = ap.parse_args()

    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            print(f"{tool} not found on PATH", file=sys.stderr)
            sys.exit(3)
    edl_path = Path(a.edl)
    edl = json.loads(edl_path.read_text(encoding="utf-8"))
    W, H = int(edl.get("width", 1920)), int(edl.get("height", 1080))
    loud = {"dialogue_lufs": -16, "program_lufs": -14, "true_peak": -1.5, **(edl.get("loudness") or {})}
    if not edl.get("segments"):
        sys.exit("EDL has no segments")
    try:
        fps, plan, total_frames = edl_lib.timeline(edl)
    except ValueError as e:
        print(e, file=sys.stderr)
        sys.exit(2)
    total = total_frames / fps
    N = int(round(total * AR))

    def resolve(p) -> Path:
        return edl_lib.resolve(edl_path, p)

    problems = []
    for p in plan:
        s = p["seg"]
        if not resolve(s["video"]).exists():
            problems.append(f"missing clip: {s['video']}")
        elif s.get("frames_total") and int(s["out_frame"]) > int(s["frames_total"]):
            problems.append(f"{s['id']}: out_frame {s['out_frame']} is beyond the clip's {s['frames_total']} frames")
        for key in ("audio", "nondialogue"):
            v = s.get(key)
            if v and v != "native" and not resolve(v).exists():
                problems.append(f"missing {key} file: {v}")
    music = None if a.no_music else edl.get("music")
    if music and not resolve(music["file"]).exists():
        problems.append(f"missing music file: {music['file']}")
    amb_cfg = edl.get("ambience") or {}
    for sc, cfg in amb_cfg.items():
        if not resolve(cfg["file"]).exists():
            problems.append(f"missing ambience file for scene {sc}: {cfg['file']}")
    if a.ass and not Path(a.ass).exists():
        problems.append(f"missing subtitle file: {a.ass}")
    elif a.ass and Path(a.ass).suffix.lower() == ".ass":     # laid out for another frame shape: the text would be stretched
        head = Path(a.ass).read_text(encoding="utf-8-sig", errors="replace")[:4000]
        res = {k: int(v) for k, v in re.findall(r"^(PlayResX|PlayResY):\s*(\d+)", head, re.M)}
        if res.get("PlayResX") and res.get("PlayResY") and abs(res["PlayResX"] / res["PlayResY"] / (W / H) - 1) > 0.02:
            problems.append(f"{a.ass} was laid out for a {res['PlayResX']}x{res['PlayResY']} frame, this edit list makes a {W}x{H} "
                            f"film: burned in, the text would be stretched and out of place. Run retime_subtitles.py on this "
                            f"edit list (it writes the .ass for the edit list's own size)")
    try:                                                     # the film this run would write over: whose is it?
        there = json.loads(Path(a.out).with_suffix(".mix.report.json").read_text(encoding="utf-8")) if Path(a.out).exists() else {}
    except (OSError, ValueError):
        there = {}
    other = str(there.get("edl") or "") if isinstance(there, dict) else ""
    if other and Path(other).is_file() and Path(other).resolve() != Path(edl_path).resolve() and not a.replace_film:
        problems.append(f"{a.out} is the film of another edit list ({other}, says {Path(a.out).with_suffix('.mix.report.json').name}): "
                        f"mixing {edl_path} over it would replace that film. Give this edit list its own file "
                        f"(--out {Path(a.out).with_name(edl_lib.list_name(edl_path) + Path(a.out).suffix)}), or add --replace-film "
                        f"to write over it on purpose")
    unspoken_here = []                                       # free cut: recorded lines that this part of the clip does not hold
    for p in plan:                                           # a recording that takes the place of one line
        for ln in p["seg"].get("lines") or []:
            if not ln.get("audio"):
                continue
            if not resolve(ln["audio"]).exists():
                problems.append(f"{p['id']}: missing recording for the line '{str(ln.get('text'))[:12]}': {ln['audio']}")
            elif free_cut_skips(edl, ln):
                unspoken_here.append(f"{p['id']}: the line '{str(ln.get('text'))[:12]}' is not spoken in the part of the clip this entry "
                                     f"shows (a free cut; retime_subtitles.py left it out), so its recording ({ln['audio']}) is not "
                                     f"laid here")
            elif ln.get("start") is None or ln.get("end") is None:
                problems.append(f"{p['id']}: the line '{str(ln.get('text'))[:12]}' has a recording ({ln['audio']}) but no time - "
                                f"run retime_subtitles.py first: the recording is laid where the line is spoken in the clip")
            elif recording_level(resolve(ln["audio"]), stream_duration(resolve(ln["audio"]), "a")) is None:
                # a dead microphone, the wrong file: the line would be silence
                problems.append(f"{p['id']}: the recording for the line '{str(ln.get('text'))[:12]}' ({ln['audio']}) holds no sound "
                                f"that can be measured (silence, or below -60 LUFS). The clip's own voice is muted under a recorded "
                                f"line, so the line would be silent in the film - record it again, or take \"audio\" off the line")
    if problems:
        print("cannot mix:\n  " + "\n  ".join(problems), file=sys.stderr)
        sys.exit(2)
    for w in unspoken_here:
        print(f"note  {w}")
    # the subtitle file itself says which cut it was timed for. The edit list's record is about the files of the last
    # retime run; a second set (another prefix: the two-language version) goes stale without it
    timed_elsewhere = []
    if a.ass and not edl_lib.subtitles_stale(edl, edl_path) and edl_lib.subtitle_file_stale(edl, edl_path, a.ass):
        prefix, option = edl_lib.retime_options(edl, a.ass)
        timed_elsewhere.append(f"{a.ass} was timed for another cut of this edit list - it was not written again after the cut "
                               f"changed (retime_subtitles.py writes the files of one --out prefix; a second set stays as it "
                               f"was): burned in, its lines show at the old times. Write it again - retime_subtitles.py "
                               f"{edl_path} --out {prefix}{option} - and mix once more")
    for p in plan:
        focus(p["seg"], "focus_x"), focus(p["seg"], "focus_y")
    # a sound file under "audio" stands for the segment's WHOLE sound, from the clip's first frame. One that ends long
    # before the segment does is a recording of a line: it would play at the start of the segment, the rest silent
    short_sound = []
    for p in plan:
        s = p["seg"]
        src = s.get("audio")
        if not src or src == "native":
            continue
        length = stream_duration(resolve(src), "a")
        if 0 < length < p["src_out"] - 0.5:
            at = [f"{p['src_in'] + float(ln['start']):.2f} s ('{str(ln.get('text'))[:8]}')" for ln in s.get("lines") or []
                  if ln.get("start") is not None]
            short_sound.append(
                f"{p['id']}: the sound file {Path(src).name} is {length:.1f} s long, the segment uses its clip up to {p['src_out']:.1f} s. "
                f"A file under \"audio\" replaces the segment's whole sound and is laid from the clip's first frame: as it is, the "
                f"recording plays at the START of the segment"
                + (f" (the line(s) are spoken at {', '.join(at)} of the clip)" if at else "")
                + f" and everything after it is silence. For a recording of ONE line, write \"audio\": \"native\" on the segment "
                  f"again and name the file on the line it replaces: {{\"speaker\": ..., \"text\": ..., \"audio\": \"{src}\"}} - "
                  f"the clip's sound is then muted for that line only and the recording is laid with its voice on the line's start "
                  f"(references/audio-and-post.md section 4b)")

    print(f"{len(plan)} segment(s), {total_frames} frames = {total:.3f}s @ {fps:g} fps -> {W}x{H}")
    for p in plan:
        s = p["seg"]
        conform = "" if abs(p["src_fps"] - fps) < 1e-3 else f"  ({p['src_fps']:g} fps clip conformed)"
        print(f"  {p['id']:>6}  t={p['start_s']:8.3f}s  {p['frames']:4d}f  clip[{s['in_frame']},{s['out_frame']})  "
              f"audio={s.get('audio') or '-'}  l_cut={s.get('l_cut', 0) or 0}  scene={s.get('scene') or '-'}{conform}"
              + ("  [card]" if title_lib.is_card(s) else ""))
    title_items, title_notes = title_lib.resolve(edl, plan, fps, total_frames)
    title_notes = title_notes + title_lib.card_notes(edl, edl_path)
    if a.no_titles and title_items:
        print(f"titles: {len(title_items)} in the edit list, left out (--no-titles)")
        title_items = []
    elif title_items:
        print(f"titles: {len(title_items)}, drawn into the picture -")
        for line in title_lib.describe(title_items):
            print(f"  {line}")
    # a clip of another shape than the film (a portrait source in a 16:9 film): the fit decides what is lost, and says so
    misshapen = edl_lib.shape_notes([p["seg"] for p in plan], W, H, a.fit)
    if a.fit == "contain" and not misshapen:
        thin = []
        for p in plan:
            try:
                w, h = (int(x) for x in str(p["seg"].get("src_size") or "").lower().split("x"))
            except ValueError:
                continue
            side, top = (W - round(H * w / h)) // 2, (H - round(W * h / w)) // 2
            if max(side, top) > 0:
                thin.append(f"{max(side, top)} px {'left and right' if side > top else 'above and below'}")
        if thin:
            print(f"note: --fit contain keeps every clip whole and fills the rest of the {W}x{H} frame with black - here "
                  f"{', '.join(sorted(set(thin)))} (a 1344x768 take is 1.75:1, the frame 1.78:1). The default, --fit cover, "
                  f"crops that sliver instead and leaves no bars")
    # a score that stops before the film does is heard by everyone: it is not looped unless the edit list says so
    music_short = ""
    if music and not music.get("loop"):
        m_len = stream_duration(resolve(music["file"]), "a")
        if 0 < m_len < total - 0.5:
            music_short = (f"the music ({music['file']}) is {m_len:.1f} s long, the cut {total:.1f} s: it stops {total - m_len:.1f} s before "
                           f"the film ends, and the fade-out set for the end never plays. Make one as long as the cut (the score "
                           f"workflow: --set 120.value={math.ceil(total) + 2}), or set \"loop\": true for a bed that may repeat")
    # the clips against the takes the storyboard records as accepted now - an edit list made before the takes were chosen
    # (a rough cut) has no warning of its own
    import takes as take_records
    not_chosen = [f"{w} (checked against the storyboard as it is now: accept a take with observe_take.py, or put the accepted one "
                  f"in with make_edl.py --pick <segment>=<clip>)"
                  for w in take_records.edit_against_storyboard(edl, edl_path)]
    # the words: a subtitle shows the edit list's own copy of a line - what the clip speaks, and what the storyboard says?
    unsaid, respelled = [], []
    for level, sid, why in take_records.subtitles_against_script(edl, edl_path):
        (respelled if level == "note" else unsaid).append(f"{sid}: {why}")
    copied = [edl_lib.borrowed_name(edl, edl_path)] if edl_lib.borrowed_name(edl, edl_path) else []
    # the film this run writes over: what was done to it on purpose and is not asked for again
    dropped = []
    try:
        before = json.loads(Path(a.out).with_suffix(".mix.report.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        before = {}
    was = before.get("match_scenes") if isinstance(before, dict) else None
    if isinstance(was, dict) and was.get("fixes") and not a.match_scenes:
        dropped.append(f"the film this run replaces ({a.out}) was evened out with --match-scenes (strength {was.get('strength', look.STRENGTH):g}: "
                       f"{', '.join(list(was['fixes'])[:8])}); this run is made without it, so those clips go back to their own "
                       f"brightness and tint. To keep it, add: --match-scenes --match-strength {was.get('strength', look.STRENGTH):g}")
    if isinstance(before, dict) and before.get("subtitles_burned") and not a.ass:
        dropped.append(f"the film this run replaces ({a.out}) had its subtitles burned in"
                       + (f" ({before['subtitles_file']})" if before.get("subtitles_file") else "")
                       + "; this run has no --ass, so the new film has none. To keep them, add: --ass "
                       + str(before.get("subtitles_file") or "<the .ass file>"))
    matched = None
    card_fixes: dict[str, str] = {}                          # freeze card -> the entry whose fix it gets
    if a.match_scenes:
        if not 0 < a.match_strength <= 1:
            sys.exit("--match-strength takes a value above 0 and up to 1")
        matched = look.plan(edl, resolve, a.match_strength)
        if matched["fixes"]:
            print(f"--match-scenes (strength {a.match_strength:g}): {len(matched['fixes'])} clip(s) moved towards the middle of their scene group")
            for sid, f in matched["fixes"].items():
                print(f"  {sid:>6}  {look.fix_said(f)}  (luma x{f['gain']:.3f} {f['lift'] * 219:+.1f}, chroma "
                      f"{f['du'] * 224:+.1f} / {f['dv'] * 224:+.1f} in 8-bit steps; group {', '.join(f['group'])})")
            # a freeze card is a frame of the entry before it: it moves with that entry, or the picture steps where the
            # card begins (measured: 2.6 % of the range for a card that is not darkened)
            for s in edl["segments"]:
                held = str(s["card"].get("after") or "") if title_lib.is_card(s) and s["card"].get("background") == "freeze" else ""
                if held in matched["fixes"]:
                    card_fixes[str(s["id"])] = held
                    print(f"  {s['id']:>6}  holds the last frame of {held} and moves with it")
        elif matched["apart"]:                               # a difference, and too large to be a drift between two takes
            print(f"--match-scenes: nothing changed - {len(matched['apart'])} clip(s) differ from their scene by more than this "
                  f"option corrects (the lines below say which, and what to do)")
        else:
            why = ""
            if not look.groups(edl["segments"]):
                marked = [str(s.get("id")) for s in edl["segments"] if s.get("match", True) is False]
                apart_by_mark = marked and look.groups([{**s, "match": True} for s in edl["segments"]])
                why = (f" (the neighbours of one scene are kept apart by \"match\": false on {', '.join(marked)} - set by hand in "
                       f"the edit list)" if apart_by_mark else " (no two neighbouring segments share a scene)")
            print("--match-scenes: nothing to even out - no two neighbouring segments of one scene differ enough" + why)
        for line in look.lines(matched, fixing=True):
            print(f"  {line}")
        if matched["unread"]:
            print(f"  not measured (ffmpeg gave no frame): {', '.join(matched['unread'])}")
    if a.dry_run:
        if edl_lib.subtitles_stale(edl, edl_path):
            print("WARN  the cuts or the clips changed after the subtitles were timed: run retime_subtitles.py before mixing with --ass")
        if music_short:
            print(f"WARN  {music_short}")
        for w in not_chosen + unsaid + copied + dropped + misshapen + short_sound + title_notes + timed_elsewhere:
            print(f"WARN  {w}")
        for w in respelled:
            print(f"note  {w}")
        if any(ln.get("audio") for p in plan for ln in p["seg"].get("lines") or []):
            said: list[str] = []
            with tempfile.TemporaryDirectory() as td:        # the recordings are read (where the voice starts, how loud)
                line_recordings(plan, resolve, Path(td), loud, amb_cfg, said, a.edl)
            for w in said:
                print(f"WARN  {w}")
        return

    keep = Path(a.keep_temp) if a.keep_temp else None
    if keep:
        keep.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as td:
        tmp = (keep or Path(td)).resolve()
        warnings: list[str] = []
        if music_short:
            warnings.append(music_short)
        warnings += not_chosen + unsaid + copied + dropped + misshapen + short_sound + title_notes + timed_elsewhere
        for w in respelled:
            print(f"note  {w}")
        seen_now = {w.split(":", 1)[0] for w in not_chosen}
        for p in plan:                                       # what make_edl.py found out about the clip travels to the master
            if p["seg"].get("take_check") and p["id"] not in seen_now:
                warnings.append(f"{p['id']}: {p['seg']['take_check']} (found by make_edl.py; run it again after choosing the clip)")

        # ---- 1. picture ---------------------------------------------------------------------------
        if a.fit == "cover":
            geo = f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,crop={W}:{H}"
        else:
            geo = f"scale={W}:{H}:force_original_aspect_ratio=decrease:flags=lanczos,pad={W}:{H}:(ow-iw)/2:(oh-ih)/2"
        subs_name = None
        if a.ass:                                # copied next to the work files so the filter needs no path escaping
            subs_name = "burn" + Path(a.ass).suffix.lower()
            shutil.copyfile(a.ass, tmp / subs_name)
        titles_name = None
        if title_items:                          # one file for the whole film, in the film's time
            titles_name = "titles.ass"
            title_lib.write_ass(tmp / titles_name, title_items, W, H, title_lib.style(edl).get("font"))
        gop = str(max(1, int(round(fps / 2))))
        names = []
        for i, p in enumerate(plan):
            s = p["seg"]
            name = f"v_{i:03d}.mp4"
            geo_s = geo
            fx, fy = focus(s, "focus_x"), focus(s, "focus_y")
            if a.fit == "cover" and (fx is not None or fy is not None):       # which part of a wider / taller clip stays
                geo_s = (f"scale={W}:{H}:force_original_aspect_ratio=increase:flags=lanczos,"
                         f"crop={W}:{H}:(iw-{W})*{0.5 if fx is None else fx:g}:(ih-{H})*{0.5 if fy is None else fy:g}")
            vf = (f"trim=start_frame={s['in_frame']}:end_frame={s['out_frame']},setpts=PTS-STARTPTS,fps={fps:g},"
                  f"tpad=stop_mode=clone:stop_duration=1,{geo_s},setsar=1")
            fix_of = card_fixes.get(p["id"], p["id"])
            if matched and fix_of in matched["fixes"]:       # before the subtitles: the text keeps its own white
                vf += ",format=yuv420p," + look.lut(matched["fixes"][fix_of])
            burn = ([titles_name] if titles_name and title_lib.overlapping(title_items, p["start_s"], p["dur_s"]) else []) \
                + ([subs_name] if subs_name else [])
            if burn:
                # after the fps filter one PTS tick is one frame: shift by whole frames, so a cue that starts on
                # frame k is drawn from frame k (a seconds-based offset lands a hair early and loses a frame)
                vf += f",setpts=PTS+{p['start_frame']}," + ",".join(f"subtitles={n}" for n in burn) + ",setpts=PTS-STARTPTS"
            vf += ",format=yuv420p"
            run(["ffmpeg", "-v", "error", "-y", "-i", str(resolve(s["video"]).resolve()), "-an", "-vf", vf,
                 "-frames:v", str(p["frames"]), "-c:v", "libx264", "-crf", str(a.crf), "-preset", a.preset,
                 "-g", gop, "-bf", "2", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
                 "-video_track_timescale", "24000", name], f"cutting picture of {p['id']}", cwd=tmp)
            names.append(name)
        if a.ass:                                # do the clips already carry burned text? burning again would double it
            import signals
            for p in plan:
                spans = signals.burned_text(resolve(p["seg"]["video"]), p["src_out"] - p["src_in"], p["src_in"])
                if spans:
                    warnings.append(f"{p['id']}: the clip already has text burned into its lower third at "
                                    + ", ".join(f"{x - p['src_in']:.1f}-{y - p['src_in']:.1f}s" for x, y in spans)
                                    + " - the subtitles you are burning will sit on top of it; regenerate the take or mix without --ass")
        (tmp / "concat.txt").write_text("".join(f"file '{n}'\n" for n in names), encoding="utf-8")
        video_only = tmp / "video_only.mp4"
        run(["ffmpeg", "-v", "error", "-y", "-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "video_only.mp4"],
            "concatenating picture", cwd=tmp)

        # ---- 2. dialogue bus ------------------------------------------------------------------------
        take_gain: dict[str, float] = {}
        inputs, chains, labels = [], [], []
        seg_report = []
        dubs = line_recordings(plan, resolve, tmp, loud, amb_cfg, warnings, a.edl)
        for idx, p in enumerate(plan):
            s = p["seg"]
            src = s.get("audio")
            entry = {"id": p["id"], "start_s": round(p["start_s"], 4), "frames": p["frames"], "audio": src or None}
            seg_report.append(entry)
            if not src:
                continue
            path = resolve(s["video"]) if src == "native" else resolve(src)
            if not has_audio(path):
                warnings.append(f"{p['id']}: no audio stream in {path.name}")
                entry["audio"] = None
                continue
            lead = min(float(s.get("j_cut", 0) or 0), p["src_in"], p["start_s"])       # sound may start before its picture
            a0 = p["src_in"] - lead
            l_cut = 0.0 if idx == len(plan) - 1 else float(s.get("l_cut", 0) or 0)   # nothing to overlap after the last cut
            a1 = p["src_out"] + l_cut
            adur = stream_duration(path, "a")
            if adur > 0:
                a1 = min(a1, adur)
            if a1 - a0 < 0.05:
                warnings.append(f"{p['id']}: the clip has no sound inside the used range")
                entry["audio"] = None
                continue
            gain = 0.0
            if not a.no_take_normalize:
                whole = measure(path, f"atrim=start={a0:.6f}:end={a1:.6f},asetpts=PTS-STARTPTS")
                if whole is None:
                    warnings.append(f"{p['id']}: take is silent or too quiet to measure, level left unchanged")
                else:
                    whole_i, tp = whole
                    lines = s.get("lines") or []
                    timed = [(ln, p["src_in"] + float(ln["start"]), p["src_in"] + float(ln["end"])) for ln in lines
                             if ln.get("start") is not None and ln.get("end") is not None
                             and float(ln["end"]) - float(ln["start"]) >= 0.3 and heard(ln)]
                    per = []
                    for ln, w0, w1 in timed:
                        w0, w1 = max(a0, w0), min(a1, w1)
                        l = window_lufs(path, w0, w1) if w1 - w0 >= 0.3 else None
                        if l is not None:
                            per.append((ln, l, w1 - w0))
                    if per:
                        top = max(l for _ln, l, _d in per)
                        kept = [(l, d) for _ln, l, d in per if l >= top - 6.0]
                        ref = energy_mean(kept)
                        basis = "speech"
                        for ln, l, _d in per:
                            if l < top - 6.0:
                                if not ln.get("gain_db"):
                                    warnings.append(f"{p['id']}: line '{ln['text'][:10]}' is {top - l:.0f} LU quieter than the rest of the "
                                                    f"take - hard to hear; re-roll the take, or add \"gain_db\": {min(12, round(top - l - 2))} to "
                                                    f"that line in the EDL (it lifts everything under the line too)")
                        raw = loud["dialogue_lufs"] - ref
                    elif lines and edl.get("free_cut") and not any(heard(ln) for ln in lines):
                        # a cut made by hand shows a part of the clip in which none of its lines is spoken
                        ref, basis = whole_i, "no dialogue"
                        raw = min(0.0, (loud["dialogue_lufs"] + 2.0) - whole_i)
                    elif lines:
                        ref, basis = whole_i, "whole take"
                        warnings.append(f"{p['id']}: level matched on the whole take (sound effects count as much as speech) - "
                                        f"{untimed_reason(lines)}")
                        raw = max(-6.0, min(6.0, loud["dialogue_lufs"] - ref))
                    else:                                               # no dialogue: leave it, unless it would bury the speech
                        ref, basis = whole_i, "no dialogue"
                        raw = min(0.0, (loud["dialogue_lufs"] + 2.0) - whole_i)
                    cap = max(0.0, (-1.0 - tp) + 4.0)                    # at most ~4 dB of peak limiting
                    gain = max(-12.0, min(raw, cap, 12.0))
                    entry.update({"basis": basis, "measured_lufs": round(ref, 1), "true_peak": round(tp, 1)})
                    if gain < raw - 0.5:
                        warnings.append(f"{p['id']}: speech wants {raw:+.1f} dB but loud non-dialogue peaks cap it at {gain:+.1f} dB "
                                        f"- dialogue will sit about {raw - gain:.0f} dB low here; use a separated dialogue stem "
                                        f"or a quieter take for this segment")
            take_gain[p["id"]] = gain
            entry["gain_db"] = round(gain, 2)
            if dubs.get(p["id"]):
                entry["line_audio"] = [{"text": str(ln.get("text"))[:12], "file": str(ln["audio"]), "at_s": round(spot["at"], 3),
                                        "gain_db": round(spot["gain"], 2), "muted_s": [round(x, 3) for x in spot["mute"]],
                                        "length_s": round(spot["length"], 3)}
                                       for ln, spot in dubs[p["id"]]]
            k = len(labels)
            inputs += ["-i", str(path)]
            dur = a1 - a0
            delay_ms = max(0.0, (p["start_s"] - lead) * 1000.0)
            lifts = ""                                             # optional per-line trims: lines[].gain_db
            for ln in s.get("lines") or []:
                g = float(ln.get("gain_db") or 0.0)
                if g and ln.get("start") is not None and ln.get("end") is not None:
                    g = max(-12.0, min(12.0, g))
                    w0, w1 = lead + float(ln["start"]), lead + float(ln["end"])
                    ramp = f"min(1,max(0,(t-{w0 - 0.08:.3f})/0.08))*min(1,max(0,({w1 + 0.15:.3f}-t)/0.15))"
                    lifts += f",volume=volume='pow(10,{g:.2f}/20*({ramp}))':eval=frame"
                    entry.setdefault("line_gains", []).append({"text": ln["text"][:12], "gain_db": g})
            for ln, spot in dubs.get(p["id"], []):                 # the clip's own voice makes room for the recording
                w0, w1 = lead + spot["mute"][0], lead + spot["mute"][1]
                ramp = f"min(1,max(0,(t-{w0 - 0.06:.3f})/0.06))*min(1,max(0,({w1 + 0.10:.3f}-t)/0.10))"
                lifts += f",volume=volume='pow(10,-3*({ramp}))':eval=frame"
            if lifts:
                lifts = ",asetnsamples=n=256" + lifts
            chains.append(f"[{k}:a]atrim=start={a0:.6f}:end={a1:.6f},asetpts=PTS-STARTPTS,{STEREO},volume={gain:.3f}dB{lifts},"
                          f"afade=t=in:d=0.01,afade=t=out:st={max(0.0, dur - 0.12):.6f}:d=0.12,"
                          f"adelay={delay_ms:.3f}:all=1[d{k}]")
            labels.append(f"[d{k}]")
        for p in plan:                                             # the recordings themselves, each on its line
            for ln, spot in dubs.get(p["id"], []):
                k = len(labels)
                inputs += ["-i", str(spot["path"])]
                at = p["start_s"] + spot["at"]                       # of the film, where the file's first sample goes
                head = f"atrim=start={-at:.6f},asetpts=PTS-STARTPTS," if at < 0 else ""
                chains.append(f"[{k}:a]{head}{STEREO},volume={spot['gain']:.3f}dB,afade=t=in:d=0.01,"
                              f"afade=t=out:st={max(0.0, spot['length'] - 0.06):.6f}:d=0.06,adelay={max(0.0, at) * 1000.0:.3f}:all=1[d{k}]")
                labels.append(f"[d{k}]")
        dlg_bus = tmp / "bus_dialogue.wav"
        if labels:
            graph = ";".join(chains) + ";" + "".join(labels) + \
                f"amix=inputs={len(labels)}:normalize=0:dropout_transition=0,{limiter(-1.0)},{fit(N)}[out]"
            run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", graph, "-map", "[out]", *wav_out(dlg_bus)],
                "building the dialogue bus")
        else:
            silence(dlg_bus, N)
            warnings.append("no segment carries sound: the dialogue bus is silent")

        # ---- 3. effects bus (non-dialogue stems + ambience beds) --------------------------------------
        inputs, chains, labels = [], [], []
        for p in plan:
            s = p["seg"]
            if not s.get("nondialogue"):
                continue
            k = len(labels)
            d = p["src_out"] - p["src_in"]
            inputs += ["-i", str(resolve(s["nondialogue"]))]
            chains.append(f"[{k}:a]atrim=start={p['src_in']:.6f}:end={p['src_out']:.6f},asetpts=PTS-STARTPTS,{STEREO},"
                          f"volume={take_gain.get(p['id'], 0.0):.3f}dB,afade=t=in:d=0.01,"
                          f"afade=t=out:st={max(0.0, d - 0.03):.6f}:d=0.03,adelay={p['start_s'] * 1000.0:.3f}:all=1[e{k}]")
            labels.append(f"[e{k}]")
        beds = []                                                  # consecutive segments of one scene share one bed
        for p in plan:
            sc = p["seg"].get("scene")
            if sc in amb_cfg:
                if beds and beds[-1]["scene"] == sc and abs(beds[-1]["end"] - p["start_s"]) < 1e-6:
                    beds[-1]["end"] = p["start_s"] + p["dur_s"]
                else:
                    beds.append({"scene": sc, "start": p["start_s"], "end": p["start_s"] + p["dur_s"]})
        for b in beds:
            cfg = amb_cfg[b["scene"]]
            k = len(labels)
            d = b["end"] - b["start"]
            fade = min(0.3, d / 4)
            inputs += ["-stream_loop", "-1", "-i", str(resolve(cfg["file"]))]
            chains.append(f"[{k}:a]atrim=end={d:.6f},asetpts=PTS-STARTPTS,{STEREO},highpass=f=150,lowpass=f=6500,"
                          f"volume={float(cfg.get('gain_db', -34)):.2f}dB,afade=t=in:d={fade:.3f},"
                          f"afade=t=out:st={d - fade:.6f}:d={fade:.3f},adelay={b['start'] * 1000.0:.3f}:all=1[e{k}]")
            labels.append(f"[e{k}]")
        fx_bus = tmp / "bus_effects.wav"
        if labels:
            graph = ";".join(chains) + ";" + "".join(labels) + \
                f"amix=inputs={len(labels)}:normalize=0:dropout_transition=0,{limiter(-1.0)},{fit(N)}[out]"
            run(["ffmpeg", "-v", "error", "-y", *inputs, "-filter_complex", graph, "-map", "[out]", *wav_out(fx_bus)],
                "building the effects bus")
        else:
            silence(fx_bus, N)

        # ---- 4. music bus (ducked under dialogue) -----------------------------------------------------
        music_bus = tmp / "bus_music.wav"
        duck_db, duck_how = None, None
        if music:
            dk = {"depth_db": 9.0, "pre": 0.15, "post": 0.30, "attack": 0.15, "release": 0.40,
                  "threshold": 0.02, "ratio": 8, **(music.get("duck") or {})}
            fi, fo = float(music.get("fade_in", 0.5)), float(music.get("fade_out", 1.0))
            spans = []                                               # where lines are known to be spoken (timeline seconds)
            for p in plan:
                for ln in p["seg"].get("lines") or []:
                    if ln.get("start") is not None and ln.get("end") is not None and heard(ln):
                        spans.append([p["start_s"] + float(ln["start"]), p["start_s"] + float(ln["end"])])
            spans.sort()
            windows: list[list[float]] = []                          # merged: music does not bob up between close lines
            for s0, s1 in spans:
                s0, s1 = max(0.0, s0 - float(dk["pre"])), min(total, s1 + float(dk["post"]))
                if windows and s0 - windows[-1][1] < 0.8:
                    windows[-1][1] = max(windows[-1][1], s1)
                else:
                    windows.append([s0, s1])
            mode = dk.get("mode") or ("lines" if windows else "sidechain")
            pre = (f"atrim=end={total:.6f},asetpts=PTS-STARTPTS,{STEREO},volume={float(music.get('gain_db', -6)):.2f}dB,"
                   f"afade=t=in:d={fi:.3f},afade=t=out:st={max(0.0, total - fo):.6f}:d={fo:.3f},{fit(N)}")
            loop = ["-stream_loop", "-1"] if music.get("loop") else []
            plain = tmp / "bus_music_unducked.wav"
            run(["ffmpeg", "-v", "error", "-y", *loop, "-i", str(resolve(music["file"])), "-vn", "-af", pre, *wav_out(plain)],
                "preparing the music")
            env = ""
            if mode == "lines" and windows:
                # A gain envelope drawn from the line times - what an editor does with keyframes. Unlike a sidechain
                # keyed on the take's own sound it ignores sound effects and gives exactly the depth asked for.
                att, rel = max(0.02, float(dk["attack"])), max(0.05, float(dk["release"]))
                ramps = [f"min(1,max(0,(t-{w0 - att:.3f})/{att:.3f}))*min(1,max(0,({w1 + rel:.3f}-t)/{rel:.3f}))" for w0, w1 in windows]
                env = ramps[0]
                for r_ in ramps[1:]:
                    env = f"max({env},{r_})"
                if len(env) > 20000:                                 # would not fit on a Windows command line
                    env = ""
                    warnings.append(f"{len(windows)} dialogue windows are too many for a gain envelope: using the sidechain instead")
            if env:
                run(["ffmpeg", "-v", "error", "-y", "-i", str(plain), "-af",
                     f"asetnsamples=n=256,volume=volume='pow(10,-{float(dk['depth_db']):.2f}/20*({env}))':eval=frame,{fit(N)}",
                     *wav_out(music_bus)], "ducking the music under the lines")
                duck_how = f"line times, {len(windows)} window(s), {float(dk['depth_db']):g} dB"
            else:
                run(["ffmpeg", "-v", "error", "-y", "-i", str(plain), "-i", str(dlg_bus), "-filter_complex",
                     f"[0:a][1:a]sidechaincompress=threshold={dk['threshold']}:ratio={dk['ratio']}:attack=10:release=600:"
                     f"knee=4:makeup=1,{fit(N)}[out]", "-map", "[out]", *wav_out(music_bus)], "ducking the music (sidechain)")
                duck_how = f"sidechain threshold {dk['threshold']} ratio {dk['ratio']}"
                if not windows:
                    every = [ln for p in plan for ln in p["seg"].get("lines") or []]
                    warnings.append(f"music is ducked by a sidechain keyed on the takes' own sound (about 6 dB on speech, and "
                                    f"sound effects duck it too) - {untimed_reason(every)}")

            def mean_db(path: Path, t0: float, t1: float) -> float | None:
                r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(path), "-af",
                         f"atrim=start={t0:.3f}:end={t1:.3f},volumedetect", "-f", "null", "-"], "measuring ducking")
                m = re.search(r"mean_volume: (-?[\d.]+) dB", r.stderr)
                return float(m.group(1)) if m else None
            diffs = []
            for t0, t1 in [sp for sp in spans if sp[1] - sp[0] >= 0.5][:6]:
                x, y = mean_db(plain, t0, t1), mean_db(music_bus, t0, t1)
                if x is not None and y is not None and x > -80:
                    diffs.append(x - y)
            if diffs:
                duck_db = round(sum(diffs) / len(diffs), 1)
                if not 4.0 <= duck_db <= 16.0:
                    warnings.append(f"music is only {duck_db} dB lower under dialogue (6-12 dB is the useful range): "
                                    f"adjust music.duck or music.gain_db")
        else:
            silence(music_bus, N)

        # ---- 5. master ----------------------------------------------------------------------------------
        mix_pre = tmp / "mix_pre.wav"
        run(["ffmpeg", "-v", "error", "-y", "-i", str(dlg_bus), "-i", str(fx_bus), "-i", str(music_bus), "-filter_complex",
             f"[0:a][1:a][2:a]amix=inputs=3:normalize=0:dropout_transition=0,{limiter(-1.0)},{fit(N)}[out]",
             "-map", "[out]", *wav_out(mix_pre)], "summing the buses")
        tgt_i, tgt_tp = float(loud["program_lufs"]), float(loud["true_peak"])
        mix = tmp / "mix.wav"
        pre_meas = measure(mix_pre)
        if pre_meas is None:
            shutil.copyfile(mix_pre, mix)
            norm = "none (programme is silent)"
            warnings.append("programme is silent or too quiet to measure: loudness normalisation skipped")
        else:
            in_i, in_tp = pre_meas
            gain = tgt_i - in_i
            if in_tp + gain <= tgt_tp:
                run(["ffmpeg", "-v", "error", "-y", "-i", str(mix_pre), "-af", f"volume={gain:.3f}dB,{fit(N)}", *wav_out(mix)],
                    "applying programme gain")
                norm = f"linear gain {gain:+.2f} dB"
            else:
                for _ in range(3):                                   # the limiter costs a little loudness: compensate
                    run(["ffmpeg", "-v", "error", "-y", "-i", str(mix_pre), "-af",
                         f"volume={gain:.3f}dB,{limiter(tgt_tp - 0.3)},{fit(N)}", *wav_out(mix)], "applying programme gain + limiter")
                    got, _pk = ebur128(mix)
                    if got is None or abs(got - tgt_i) <= 0.2:
                        break
                    gain += tgt_i - got
                shaved = in_tp + gain - (tgt_tp - 0.3)
                norm = f"gain {gain:+.2f} dB + limiter (loudest peaks reduced by about {shaved:.1f} dB)"
                if shaved > 4.0:
                    warnings.append(f"reaching {tgt_i:g} LUFS takes {shaved:.1f} dB of limiting on the loudest peaks - audible "
                                    f"pumping is likely; lower the effects / music, or set loudness.program_lufs to -16")

        # ---- 6. mux + verify ----------------------------------------------------------------------------
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        run(["ffmpeg", "-v", "error", "-y", "-i", str(video_only), "-i", str(mix), "-map", "0:v", "-map", "1:a",
             "-c:v", "copy", "-c:a", "aac", "-b:a", "320k", "-ar", str(AR), "-movflags", "+faststart", str(out)], "muxing")
        shutil.copyfile(mix, out.with_suffix(".mix.wav"))
        if a.stems_out:
            sd = Path(a.stems_out)
            sd.mkdir(parents=True, exist_ok=True)
            all_native = all(s_.get("audio") in (None, "native") for s_ in edl["segments"])
            stems = [("takes" if all_native else "dialogue", dlg_bus)]         # with native sound it is the takes' whole sound
            if any(s_.get("nondialogue") for s_ in edl["segments"]) or beds:
                stems.append(("effects", fx_bus))
            if music:
                stems.append(("music", music_bus))
            for name, f in stems:                                             # silent buses are not written
                shutil.copyfile(f, sd / f"{out.stem}.{name}.wav")
        vdur, adur = stream_duration(out, "v"), stream_duration(out, "a")
        integ, peak = ebur128(out)
        checks = {"picture_sound_same_length": abs(vdur - adur) <= 2.0 / fps + 0.03,
                  "frame_count_matches_plan": abs(vdur - total) <= 1.0 / fps}
        if pre_meas is not None and integ is not None:
            checks["loudness_within_1LU"] = abs(integ - tgt_i) <= 1.0
            checks["true_peak_at_most_-1dBTP"] = peak is not None and peak <= -1.0 + 0.05
        report = {"output": str(out), "edl": str(edl_path), "fps": fps, "size": [W, H], "fit": a.fit, "total_frames": total_frames, "duration_s": round(total, 4),
                  "video_s": round(vdur, 4), "audio_s": round(adur, 4), "segments": seg_report,
                  "loudness": {"dialogue_target_lufs": loud["dialogue_lufs"], "target_lufs": tgt_i, "measured_lufs": integ,
                               "true_peak_dbfs": peak, "pre_master_lufs": pre_meas[0] if pre_meas else None,
                               "normalization": norm},
                  "music_duck_db": duck_db, "music_duck_method": duck_how, "subtitles_burned": bool(a.ass),
                  "titles": len(title_items), "titles_signature": "" if a.no_titles else title_lib.signature(edl),
                  "titles_left_out": bool(a.no_titles and title_lib.listed(edl)),
                  "match_scenes": ({"strength": a.match_strength, "fixes": matched["fixes"], "left_alone": matched["apart"],
                                    **({"cards": card_fixes} if card_fixes else {})}
                                   if matched else None),
                  "cut_signature": edl_lib.cut_signature(edl), "clips_signature": edl_lib.clips_signature(edl, edl_path),
                  "sound_signature": edl_lib.sound_signature(edl, edl_path), "music_used": bool(music),
                  "output_sha": edl_lib.clip_sha(out),
                  "subtitles_file": str(a.ass) if a.ass else None, "subtitles_sha": edl_lib.subtitle_sha(a.ass) if a.ass else None,
                  "checks": checks, "warnings": warnings}
        for e in seg_report:
            if e.get("gain_db") is not None:
                print(f"  {e['id']:>6}  {e.get('basis', '-'):11s} {e.get('measured_lufs', '-')} LUFS -> {e['gain_db']:+.2f} dB")
        if edl_lib.subtitles_stale(edl, edl_path):
            report["subtitles_stale"] = True                 # project_status.py and the exporters say so until it is mixed again
            warnings.append("the cut changed after the lines were timed (an in / out frame moved, or a clip was replaced since "
                            "retime_subtitles.py ran): line times - and with them level matching, music ducking and burned "
                            "subtitles - belong to the old cut. Run retime_subtitles.py and mix again")
        if a.ass:                                   # will the renderer find the font the subtitles ask for?
            try:
                ass_text = Path(a.ass).read_text(encoding="utf-8", errors="replace")
                style = next((ln for ln in ass_text.splitlines() if ln.startswith("Style:")), "")
                asked = style.split(",")[1].strip() if style.count(",") > 1 else ""
                note = signals.subtitle_font_note(asked, any("\u4e00" <= ch <= "\u9fff" for ch in ass_text)) if asked else None
                if note:
                    warnings.append(note)
            except OSError:
                pass
        if title_items and title_lib.style(edl).get("font"):        # ... and the one the titles ask for (add_titles.py --font)?
            import signals                                           # (the import above runs with --ass only)
            note = signals.subtitle_font_note(str(title_lib.style(edl)["font"]), signals.has_cjk(
                "".join(str(t_.get("text") or "") + str(t_.get("sub") or "") for t_ in title_items)), "title")
            if note:
                warnings.append(note)
        # written last: the report carries every warning, also the ones found after the encode
        wrong_clips = [w_ for w_ in warnings if "checked against the storyboard as it is now" in w_ or "found by make_edl.py" in w_]
        not_spoken = [w_ for w_ in warnings if "the film would show words nobody says" in w_]
        report["clips_not_accepted"] = len(wrong_clips)
        report["lines_not_spoken"] = len(not_spoken)
        report["rough_cut"] = bool(a.rough_cut)
        out.with_suffix(".mix.report.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
        for w_ in warnings:
            print("WARN ", w_)
        print(f"picture {vdur:.3f}s / sound {adur:.3f}s / plan {total:.3f}s ; loudness {integ} LUFS (target {tgt_i:g}), "
              f"peak {peak} dBTP ; {norm}" + (f" ; music ducked {duck_db} dB ({duck_how})" if duck_db is not None else ""))
        ok = all(checks.values())
        print(("OK  " if ok else "FAIL ") + f"{out}  " + " ".join(f"{k}={'ok' if v else 'FAIL'}" for k, v in checks.items())
              + (f"  ({len(warnings)} warning(s) above - the checks cover length, frame count and loudness, not what the "
                 f"warnings are about)" if warnings else ""))
        if wrong_clips:
            print(f"!!  {len(wrong_clips)} segment(s) of this film hold a clip that is not an accepted take, or the film lacks a segment "
                  f"(the WARN lines that name the storyboard): the file is technically sound and is not the film that was chosen"
                  + ("" if a.rough_cut else " - exit code 4 (a rough cut on purpose: --rough-cut)"))
        if not_spoken:
            print(f"!!  {len(not_spoken)} subtitle(s) of this film show words the clip was not made to speak (the WARN lines that say "
                  f"`words nobody says`): the file is technically sound and is not a film to hand over"
                  + ("" if a.rough_cut else " - exit code 4 (a rough cut on purpose: --rough-cut)"))
        sys.exit(1 if not ok else 4 if (wrong_clips or not_spoken) and not a.rough_cut else 0)


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
