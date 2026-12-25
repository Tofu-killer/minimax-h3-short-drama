#!/usr/bin/env python3
"""Extract a hand-off frame from a clip: the last moving frame, or the first frame after a hard cut.

    python3 extract_tail_frame.py clips/seg_01.mp4 --out bible/handoff/seg_01_tail.png [--back 0.2] [--trim-freeze 1.0]
    python3 extract_tail_frame.py drafts/two_shot_probe.mp4 --out bible/firstframes/s04_reverse.png --after-cut 1

Default: the frame at (end - --back) seconds; --back is 0.2 s, which steps off the very last frames (they are the ones
most often smeared by motion). The end is the end of the PICTURE: the frames are counted, and the frame is taken by
its number (the way the mix cuts), so a sound track that runs on after the last frame changes nothing.
observe_take.py shows the frames around the same point on its sheet. With --trim-freeze N the last N seconds (the declared freeze
tail) are ignored, so the frame comes from the last MOVING second; <clip>_trimmed.mp4 is also written next to
the clip without that tail (--no-trimmed-clip skips it; make_edl.py trims the tail by itself, so the file is
only a convenience). Use --size with the generation canvas when the frame will be a first frame: take it from
the refined take and scale it down, and look at it first - a frame with burned-in text or UI makes a bad anchor.

--sharpest [N]: instead of the frame at a fixed distance from the end, measure the last N frames (6 without a
number) and take the sharpest - of frames that are about as sharp as each other (within 10 %), the last. The
measure is the fine detail in the frame, which motion blur removes; the line it prints shows every frame's
number, so you see whether the choice mattered. The picture is then up to N-1 frames before the end of the clip,
and the film has to leave the clip there: every frame shown after it is followed by a step back to this picture
when the next clip opens on it. The script prints the frame number; make_edl.py finds it again from the picture
itself and names the cut (--cut-at-handoff makes it).

--after-cut N: the first clean frame of the shot that starts at the N-th hard cut (1 = first cut). This is
how a reverse shot or a close-up gets a first frame that belongs to the SAME space: generate a short draft
whose prompt asks for two shots with a hard cut from the master frame, then harvest the frame after the cut
and use it as the first frame of the real segment. Falls back to the tail frame (and says so) when the clip
has fewer cuts than asked for.
"""
import argparse
import json
import math
import subprocess
import sys
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import handoff  # noqa: E402
import signals  # noqa: E402


def _utf8_console() -> None:
    """Agents read this output through a pipe; on Windows a pipe defaults to the system code page, where
    Chinese text raises UnicodeEncodeError. Always write UTF-8."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except (AttributeError, ValueError):
            pass


_utf8_console()


def duration(p):
    if not Path(p).is_file():
        raise FileNotFoundError(2, "No such file", str(p))
    out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", str(p)],
                         capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    try:
        return float(json.loads(out)["format"]["duration"])
    except (KeyError, ValueError, json.JSONDecodeError):
        print(f"{p} is not a video ffprobe can read", file=sys.stderr)
        sys.exit(2)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("clip")
    ap.add_argument("--out", required=True)
    ap.add_argument("--back", type=float, default=None,
                    help="seconds before the (trimmed) end (default 0.2; with --sharpest: where the measured frames end, default 0)")
    ap.add_argument("--sharpest", type=int, nargs="?", const=6, default=0, metavar="N",
                    help="take the sharpest of the last N frames (6 without a number) instead of the frame at --back")
    ap.add_argument("--trim-freeze", type=float, default=0.0, help="seconds of declared freeze tail to cut")
    ap.add_argument("--after-cut", type=int, default=0, help="take the first frame after the N-th hard cut instead of the tail")
    ap.add_argument("--size", help="WxH: scale and centre-crop the frame to the generation canvas (e.g. 1344x768) - a first frame "
                                   "must have the size of the clip it starts")
    ap.add_argument("--no-trimmed-clip", action="store_true", help="with --trim-freeze: do not write <clip>_trimmed.mp4")
    a = ap.parse_args()
    clip = Path(a.clip)
    dur = duration(clip)
    if a.sharpest < 0 or a.sharpest == 1 or a.sharpest > 240:
        sys.exit("--sharpest N: N is the number of frames to choose from, 2 to 240 (6 without a number)")
    if a.sharpest and a.after_cut > 0:
        sys.exit("--sharpest chooses among the last frames of the clip; with --after-cut the frame is the first one of a shot - "
                 "give one of the two")
    info = signals.probe(clip)
    fps = info["fps"] or 24.0
    # Frames are counted, and the frame is taken by its number - as the mix cuts. The file's stated length is the
    # sound's when the sound is the longer: a time measured back from it can lie after the last frame, where ffmpeg
    # writes nothing and reports no error.
    total = handoff.frame_count(clip)
    if total <= 0:
        print(f"{clip}: no frame of picture could be read from it - nothing was written", file=sys.stderr)
        sys.exit(2)
    end = dur - a.trim_freeze
    kept = max(1, total - int(round(a.trim_freeze * fps)))       # the frames that count: all, less the declared freeze
    back = a.back if a.back is not None else (0.0 if a.sharpest else 0.2)
    what, measured, frame_no = "tail frame", [], None
    if a.after_cut > 0:
        cuts = signals.detect_cuts(clip, info["fps"], end if a.trim_freeze else None)["cuts"]
        if len(cuts) >= a.after_cut:
            cut = cuts[a.after_cut - 1]
            frame_no = min(kept - 1, int(cut["frame"]) + 2)              # two frames in: past any blended frame
            what = f"first frame after cut {a.after_cut} (cut at {cut['t']:.3f}s)"
        else:
            print(f"only {len(cuts)} hard cut(s) found (asked for cut {a.after_cut}): the clip did not cut as prompted - "
                  f"falling back to the tail frame; check the draft before using it")
            what = "tail frame (FALLBACK - no such cut)"
    elif a.sharpest:
        measured = handoff.sharpest(clip, max(0, kept - int(round(back * fps)) - 1), a.sharpest, fps, info["width"], info["height"])
        frame_no = handoff.pick_sharpest(measured)
        if frame_no is None:
            print(f"--sharpest: no frame of {clip} could be read for measuring - the frame {back:g}s before the end is taken instead")
        else:
            what = f"tail frame (the sharpest of the last {len(measured)})"
    tail = frame_no is None or bool(measured)
    if frame_no is None:
        # the frame --back seconds before the end of the picture: the first one at or after that point
        frame_no = max(0, min(kept - 1, int(math.ceil(kept - back * fps - 1e-6))))
        shown = max(0.0, kept / fps - back)
    else:
        shown = frame_no / fps
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    vf = handoff.by_number(frame_no, fps=fps)
    if a.size:
        w, h = (int(x) for x in a.size.lower().split("x"))
        vf += f",scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,crop={w}:{h}"
    try:
        had = Path(a.out).stat().st_mtime_ns
    except OSError:
        had = None
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-vf", vf, "-frames:v", "1", a.out], check=True)
    try:
        now = Path(a.out).stat().st_mtime_ns
    except OSError:
        now = None
    if now is None or now == had:
        # ffmpeg ends without an error when it has no frame to write
        print(f"frame {frame_no} of {clip} could not be read - nothing was written"
              + (f" ({a.out} is the file that was there before)" if had is not None else ""), file=sys.stderr)
        sys.exit(2)
    print(f"{what} @ {shown:.3f}s -> {a.out}" + (f" ({a.size})" if a.size else ""))
    if measured:
        print("  sharpness of each frame (more = sharper; only the frames of one shot compare): "
              + " | ".join(f"{i}: {s:.0f}" + (" <-" if i == frame_no else "") for i, s in measured))
    if tail:
        after = kept - 1 - frame_no                      # what make_edl.py shows of this clip after the frame, by its rule
        if after >= 2:
            print(f"  it is frame {frame_no} of {total}: {after} frame(s) of the clip come after it"
                  + (f" before the {a.trim_freeze:g}s freeze" if a.trim_freeze else "")
                  + f". When the next segment starts from this picture, the film leaves this clip here - otherwise it shows those "
                    f"{after} frame(s) and then steps back to this picture. make_edl.py names the cut when both clips are in "
                    f"the edit list, and --cut-at-handoff makes it (\"out_frame\": {frame_no + 1})")
        else:
            print(f"  it is frame {frame_no} of {total}" + (f" (the last {a.trim_freeze:g}s are the freeze)" if a.trim_freeze else ""))
    if a.trim_freeze > 0 and not a.no_trimmed_clip:
        trimmed = clip.with_name(clip.stem + "_trimmed.mp4")
        subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(clip), "-t", f"{end:.3f}", "-c", "copy", str(trimmed)], check=True)
        print(f"trimmed clip ({a.trim_freeze}s freeze removed) -> {trimmed}")


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "h3lib"))
    from guard import run as _guarded   # a wrong path or a broken JSON file ends in one line, not in a traceback
    _guarded(main)
