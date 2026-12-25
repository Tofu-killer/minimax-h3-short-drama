"""Hand-off frames: which of a clip's last frames is the sharpest, and where a hand-off picture sits in its clip.

A segment that continues the one before it starts from a picture taken out of that segment's clip
(extract_tail_frame.py -> the next segment's `first_frame`). Two things follow, and both are measured here:

- the picture should be a sharp frame: the very last frames of a moving shot are the ones most often smeared,
  and a smeared first frame is what the next clip then starts from (`sharpest`);
- the film should leave the earlier clip AT that frame: every frame shown after it is followed by a step back
  to the picture the next clip opens on (`find_in_clip` tells which frame it is, make_edl.py does the cut).

Pure Python and ffmpeg, no numpy: frames are compared as small gray pictures. The frame the picture was TAKEN
from is found by comparing the picture file with the clip's own frames, so nothing here depends on how the model
treats a first frame - only on the two files.

What the numbers below rest on: one real H3 sample clip from another project's repository (a 20 s walking shot,
768x1152) and synthetic clips. No pair of clips where the second really was generated from the first one's frame
was at hand.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

SHARP_W = 640                 # sharpness is measured at this width: small enough for pure Python, large enough that a
#                               blur of a few pixels on a 1344 px wide frame still costs fine detail
FIND_H = 54                   # a picture is looked for in a clip at this height (the width follows the picture's shape)
SAME = 0.03                   # mean difference (0-1) up to which a frame of the clip IS the picture. Measured on the
#                               walking shot: a picture against the frame it was taken from 0.003-0.005; against the same
#                               frame after an upscale, sharpening, a grade and a re-encode (a stand-in for a second pass)
#                               0.010; against the frame next to it 0.013-0.019; against a frame of the same shot 13 s
#                               earlier 0.27
LOOK_BACK = 48                # frames before the cut that are searched: two seconds at 24 fps
STEP = 0.008                  # a last frame closer to the picture than this is no step back worth a cut: in the walking
#                               shot one frame of motion changes 0.019 (median; 0.004 at its calmest)
AS_SHARP = 0.90               # a frame with this share of the best frame's measure counts as just as sharp: the last 12
#                               frames of the walking shot (nothing smeared) lie within 12 % of each other, while the same
#                               frame blurred by one pixel each way keeps 0.30 of the measure and a sideways smear of three
#                               pixels 0.04


def _run(cmd: list) -> bytes:
    return subprocess.run(cmd, capture_output=True).stdout


def picture_size(picture) -> tuple[int, int] | None:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "json", str(picture)], capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    try:
        s = json.loads(out)["streams"][0]
        return int(s["width"]), int(s["height"])
    except (KeyError, IndexError, ValueError, TypeError):
        return None


def frame_count(clip) -> int:
    """How many frames of picture the clip has, counted by reading it through - the way frames are addressed here and
    cut in the mix. The number a file states, or its length times its rate, is the SOUND's length when the sound is
    the longer (and an .mkv states no number at all), and it is more than can be read when the head of a file was cut
    off without re-encoding. 0 when no frame can be read."""
    raw = _run(["ffmpeg", "-v", "error", "-i", str(clip), "-an", "-vf",
                "setpts=N/24/TB,scale=16:8:flags=fast_bilinear,format=gray", "-f", "rawvideo", "-"])
    return len(raw) // 128


def by_number(first: int, last: int | None = None, fps: float = 24.0) -> str:
    """The head of an ffmpeg filter chain that lets through the frames numbered first..last (one frame without `last`).
    Frames are COUNTED from the clip's first one - as mix_episode.py cuts (trim=start_frame) and add_titles.py reads a
    frame - and not looked up by their time stamps: a file whose first frame does not sit at time zero, or whose frames
    are not evenly spaced, would be read one frame off. setpts numbers the frames that are let through from zero
    again; left at their own times, the gap before the first one is filled by writing that frame more than once."""
    rate = fps if fps and fps > 0 else 24.0
    which = f"eq(n\\,{first})" if last is None else f"between(n\\,{first}\\,{last})"
    return f"select={which},setpts=N/{rate:.6f}/TB"


def gray_frames(clip, first: int, count: int, fps: float, w: int, h: int, like: tuple[int, int] | None = None) -> list[bytes]:
    """`count` frames of `clip` starting with frame number `first` (by_number), each as w*h gray bytes. With
    like=(W, H) every frame is first brought to the shape of a W x H picture the way extract_tail_frame.py --size
    does it (scaled to cover, cropped at the centre), so that it can be laid over such a picture point for point."""
    if count <= 0 or first < 0:
        return []
    scale = f"scale={w}:{h}:flags=area"
    if like:
        scale = f"scale={like[0]}:{like[1]}:force_original_aspect_ratio=increase,crop={like[0]}:{like[1]},{scale}"
    raw = _run(["ffmpeg", "-v", "error", "-i", str(clip), "-an", "-vf",
                f"{by_number(first, first + count - 1, fps)},{scale},format=gray", "-frames:v", str(count), "-f", "rawvideo", "-"])
    n = w * h
    return [raw[i:i + n] for i in range(0, len(raw) - n + 1, n)]


def gray_picture(picture, w: int, h: int) -> bytes | None:
    raw = _run(["ffmpeg", "-v", "error", "-i", str(picture), "-frames:v", "1", "-vf", f"scale={w}:{h}:flags=area,format=gray",
                "-f", "rawvideo", "-"])
    return raw[:w * h] if len(raw) >= w * h else None


def difference(a: bytes, b: bytes) -> float:
    """Mean absolute difference of two gray pictures of one size, 0 (the same) to 1."""
    n = min(len(a), len(b))
    return sum(abs(x - y) for x, y in zip(a, b)) / (n * 255.0) if n else 1.0


def sharpness(g: bytes, w: int, h: int) -> float:
    """Variance of a four-neighbour Laplacian over the picture: fine detail raises it, motion blur and a soft focus
    lower it. Only good for comparing frames of ONE shot with each other - the number depends on what is in the picture."""
    total = total2 = n = 0
    for y in range(1, h - 1):
        up, row, down = g[(y - 1) * w:y * w], g[y * w:(y + 1) * w], g[(y + 1) * w:(y + 2) * w]
        for x in range(1, w - 1):
            v = 4 * row[x] - row[x - 1] - row[x + 1] - up[x] - down[x]
            total += v
            total2 += v * v
        n += w - 2
    if not n:
        return 0.0
    mean = total / n
    return total2 / n - mean * mean


def sharpest(clip, last_frame: int, count: int, fps: float, width: int, height: int) -> list[tuple[int, float]]:
    """[(frame number, sharpness)] for the `count` frames that end with `last_frame`, in the clip's order."""
    first = max(0, last_frame - count + 1)
    w = min(SHARP_W, width or SHARP_W)
    h = max(8, int(round(w * (height or 9) / (width or 16) / 2)) * 2)
    frames = gray_frames(clip, first, last_frame - first + 1, fps, w, h)
    return [(first + i, sharpness(g, w, h)) for i, g in enumerate(frames)]


def pick_sharpest(measured: list[tuple[int, float]]) -> int | None:
    """The sharpest frame; of frames that are about as sharp as each other (AS_SHARP), the LAST one - it is the nearest
    to where the clip ends, so the least of the clip is given up."""
    if not measured:
        return None
    top = max(s for _, s in measured)
    return max(i for i, s in measured if s >= top * AS_SHARP)


def find_in_clip(picture, clip, fps: float, before_frame: int, look_back: int = LOOK_BACK) -> dict | None:
    """Which frame of `clip`, among the `look_back` frames before `before_frame` (exclusive), shows `picture`.
    {"frame", "difference", "at_cut"}: the frame, how far it is from the picture, and how far the LAST of those frames
    is (in a tail that stands still every frame is the picture and "at_cut" is as small as "difference": there is
    nothing to cut). None when no frame of that stretch is the picture - another picture, another clip, or nothing
    readable."""
    size = picture_size(picture)
    if not size or size[1] <= 0 or before_frame <= 0:
        return None
    h = FIND_H
    w = max(8, int(round(h * size[0] / size[1] / 2)) * 2)
    want = gray_picture(picture, w, h)
    if want is None:
        return None
    first = max(0, before_frame - look_back)
    frames = gray_frames(clip, first, before_frame - first, fps, w, h, like=size)
    if not frames:
        return None
    diffs = [difference(want, g) for g in frames]
    best = min(diffs)
    if best > SAME:
        return None
    frame = max(i for i, d in enumerate(diffs) if d == best)
    return {"frame": first + frame, "difference": round(diffs[frame], 4), "at_cut": round(diffs[-1], 4),
            "last": first + len(diffs) - 1}


def resolve_picture(name: str, episode: Path) -> Path | None:
    """A storyboard's first_frame as a file: as written (from the project folder the command runs in), next to the
    storyboard, or one folder above it (episodes/ep01.json -> the project folder)."""
    for c in (Path(name), Path(episode).parent / name, Path(episode).parent.parent / name):
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None
