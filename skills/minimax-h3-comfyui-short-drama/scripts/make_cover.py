#!/usr/bin/env python3
"""A cover picture with the title on it, in the shapes the platforms ask for - from a frame of a clip or from a still.

    python make_cover.py --from takes/ep01/s03/s03_refine_1001/h3_ref2va_refine_00001_.mp4 --at 2.5 --title "霜刃" --sub "第 1 集" --out covers/ep01
    python make_cover.py --image bible/key_art.png --title "霜刃" --out covers/series --shapes 16x9,9x16,3x4

(The clip is the one the film uses for that segment: its name is the "video" of the segment's entry in the edit list.)

Writes <out>_16x9.jpg (1920x1080) and <out>_9x16.jpg (1080x1920) unless --shapes names others (also 3x4 = 1080x1440,
4x3 = 1440x1080, 1x1 = 1080x1080); --short-side 2160 writes them twice as large (3840x2160, 2160x3840 ...), which is
worth it for a still of that size and adds nothing to a frame of a 1080p clip. Each is cut from the middle of the
picture so that it fills the shape; --focus-x / --focus-y keep another part (0 = the left / top edge, 1 = the right /
bottom edge). The title uses the type of add_titles.py, larger (a cover is read at the size of a thumbnail), and sits
at the top unless --pos says otherwise; in an upright shape it keeps clear of what a phone platform draws over the
picture. A cover that is already there is written over (the script says so).

Take the frame from a CLIP (a take, or its second pass) - the finished film has subtitles and titles burned in, and
they would be part of the cover. A cover cut from a picture of another shape shows only part of it, enlarged: the
script says how much. A still made for the cover in its own shape (references/publishing.md section 4) is sharper.

Needs ffmpeg and ffprobe on PATH. Standard library only.
"""
from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True      # keep the skill folder free of __pycache__
sys.path.insert(0, str(Path(__file__).parent / "h3lib"))
import titles as title_lib  # noqa: E402
from guard import run as _guarded  # noqa: E402   a wrong path ends in one line, not in a traceback

SHAPES = {"16x9": (16, 9), "9x16": (9, 16), "3x4": (3, 4), "4x3": (4, 3), "1x1": (1, 1)}


def size_of(shape: str, short: int) -> tuple[int, int]:
    """(width, height) of a shape whose short side is `short` pixels: 16x9 at 1080 = 1920x1080."""
    a, b = SHAPES[shape]
    long = int(round(short * max(a, b) / min(a, b) / 2)) * 2
    return (long, short) if a >= b else (short, long)
TYPE_SCALE = 1.45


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


def run(args: list[str], what: str, cwd=None) -> subprocess.CompletedProcess:
    r = subprocess.run(args, capture_output=True, text=True, encoding="utf-8", errors="replace", cwd=cwd)
    if r.returncode != 0:
        die(f"{args[0]} failed while {what}: {r.stderr.strip()[-400:]}", 3)
    return r


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0], formatter_class=argparse.RawDescriptionHelpFormatter,
                                 epilog=__doc__[__doc__.index("Writes <out>"):])
    ap.add_argument("--from", dest="clip", metavar="CLIP", help="a video to take the frame from (a take, a second pass)")
    ap.add_argument("--at", type=float, default=0.0, help="with --from: the time of the frame, in seconds (default 0)")
    ap.add_argument("--image", help="a still picture to use instead of a frame")
    ap.add_argument("--out", required=True, help="output path prefix, e.g. covers/ep01")
    ap.add_argument("--title", metavar="TEXT", help="the title on the cover (without it the pictures are cut and nothing is drawn)")
    ap.add_argument("--sub", metavar="TEXT", help="a smaller second line under --title")
    ap.add_argument("--shapes", default="16x9,9x16", help=f"which shapes to write, of {', '.join(SHAPES)} (default %(default)s)")
    ap.add_argument("--short-side", type=int, default=1080, metavar="PIXELS",
                    help="the short side of every cover (default %(default)s: 1920x1080, 1080x1920 ...); 2160 writes 3840x2160 / "
                         "2160x3840 - for a still of that size; a frame of a 1080p clip only gets enlarged")
    ap.add_argument("--pos", choices=title_lib.POSITIONS, default="top", help="where the title sits (default %(default)s)")
    ap.add_argument("--focus-x", type=float, default=0.5, help="which part stays when the sides are cut: 0 left .. 1 right (default 0.5)")
    ap.add_argument("--focus-y", type=float, default=0.5, help="which part stays when top and bottom are cut: 0 top .. 1 bottom (default 0.5)")
    ap.add_argument("--dim", type=float, default=0.0, help="darken the picture under the title, 0..1 (default 0 = as it is)")
    ap.add_argument("--font", help="the font of the title (default: the one the subtitles use on this system)")
    ap.add_argument("--png", action="store_true", help="write PNG instead of JPEG")
    a = ap.parse_args()

    if bool(a.clip) == bool(a.image):
        die("give one source: --from <clip> [--at seconds], or --image <still>")
    if a.sub and not a.title:
        die("--sub is the second line of --title: give both")
    for name, v in (("--focus-x", a.focus_x), ("--focus-y", a.focus_y)):
        if not 0 <= v <= 1:
            die(f"{name} {v:g}: a number from 0 to 1")
    if not 0 <= a.dim < 1:
        die(f"--dim {a.dim:g}: a number from 0 (the picture as it is) to below 1")
    if not 360 <= a.short_side <= 4320 or a.short_side % 2:
        die(f"--short-side {a.short_side}: an even number of pixels from 360 to 4320 (1080 = 1920x1080 and 1080x1920; 2160 = "
            f"3840x2160 and 2160x3840)")
    shapes = [s.strip().lower() for s in a.shapes.split(",") if s.strip()]
    bad = [s for s in shapes if s not in SHAPES]
    if bad or not shapes:
        die(f"--shapes takes names of {', '.join(SHAPES)}, separated by commas - got {a.shapes}")
    for tool in ("ffmpeg", "ffprobe"):
        if not shutil.which(tool):
            die(f"{tool} not found on PATH", 3)
    src = Path(a.clip or a.image)
    if not src.is_file():
        die(f"not found: {src}", 2)

    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        still = tmp / "still.png"
        if a.clip:
            dur = run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(src)], "reading the clip").stdout.strip()
            try:
                length = float(dur)
            except ValueError:
                die(f"{src} is not a video ffprobe can read", 2)
            if not 0 <= a.at < length:
                die(f"--at {a.at:g}: {src} is {length:.2f} s long", 2)
            run(["ffmpeg", "-v", "error", "-y", "-ss", f"{a.at:.3f}", "-i", str(src), "-frames:v", "1", str(still)], "reading the frame")
        else:
            run(["ffmpeg", "-v", "error", "-y", "-i", str(src), "-frames:v", "1", str(still)], "reading the picture")
        if not still.is_file():
            die(f"no picture could be read from {src}", 2)
        size = run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height", "-of", "csv=p=0:s=x",
                    str(still)], "measuring the picture").stdout.strip()
        sw, sh = (int(x) for x in size.split("x")[:2])
        broken: list[str] = []
        out = Path(a.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        font = a.font or title_lib.default_font()
        if a.font and a.title:                   # a cover set in some other font than the one asked for: say so
            import signals
            note = signals.subtitle_font_note(a.font, signals.has_cjk(a.title + (a.sub or "")), "title")
            if note:
                print(f"WARN  {note}")
        print(f"source: {src}" + (f" at {a.at:g} s" if a.clip else "") + f", {sw}x{sh}")
        for shape in shapes:
            w, h = size_of(shape, a.short_side)
            grow = max(w / sw, h / sh)
            kept = min(1.0, (w / h) / (sw / sh)) if sw / sh > w / h else min(1.0, (sw / sh) / (w / h))
            vf = (f"scale={w}:{h}:force_original_aspect_ratio=increase:flags=lanczos,"
                  f"crop={w}:{h}:(iw-{w})*{a.focus_x:g}:(ih-{h})*{a.focus_y:g}")
            if a.dim > 0:
                keep = 1.0 - a.dim
                vf += f",format=yuv444p,lutyuv=y=16+(val-16)*{keep:g}:u=128+(val-128)*{keep:g}:v=128+(val-128)*{keep:g}"
            if a.title:
                item = {"kind": "title", "text": " ".join(a.title.split()), "sub": " ".join((a.sub or "").split()), "pos": a.pos,
                        "start": 0.0, "end": 10.0, "at": "start"}
                title_lib.write_ass(tmp / f"{shape}.ass", [item], w, h, font, fade=False, scale=TYPE_SCALE)
                vf += f",subtitles={shape}.ass"
                main, sub = title_lib.rows(item, w, h, TYPE_SCALE)
                if main > 1 or sub > 1:              # a cover is read at the size of a thumbnail: say what was broken
                    broken.append(f"{shape}: " + " and ".join(
                        ([f"the title is drawn on {main} lines (broken {'between words' if ' ' in item['text'] else 'between characters'})"]
                         if main > 1 else []) + ([f"the second line on {sub} lines"] if sub > 1 else [])))
            dest = Path(f"{out}_{shape}.{'png' if a.png else 'jpg'}")
            was_there = dest.is_file()
            run(["ffmpeg", "-v", "error", "-y", "-i", "still.png", "-vf", vf, "-frames:v", "1", *([] if a.png else ["-q:v", "2"]),
                 str(dest.resolve())], f"writing {dest}", cwd=tmp)
            said = f"wrote {dest}  {w}x{h}" + (" (it was there: written over)" if was_there else "")
            if kept < 0.98:
                side = "width" if sw / sh > w / h else "height"
                said += f" - shows {kept * 100:.0f} % of the picture's {side}"
            if grow > 1.15:                      # what would be sharper: a picture of this shape, or simply a larger one
                said += f"{',' if kept < 0.98 else ' -'} enlarged {grow:.2f}x " + (
                    "(a still made in this shape is sharper)" if kept < 0.98 else
                    "(the picture has this shape and is smaller than the cover: a larger one"
                    + (" - the second pass of this take, when it has one -" if a.clip else "") + " is sharper"
                    + (", or --short-side 1080" if a.short_side > 1080 and max(size_of(shape, 1080)[0] / sw, size_of(shape, 1080)[1] / sh) <= 1.15 else "") + ")")
            print(said)
    for line in broken:
        print(f"note  {line} - look at the picture: a cover is read small, and a shorter text (or the title alone) reads better")
    if a.clip and "final" in {p.lower() for p in src.parts[:-1]}:
        print("note: the frame comes from a file under final/ - a finished film carries its subtitles and titles in the picture, and "
              "they are part of this cover now. A take's own clip is clean.")
    print("upload sizes change: check the platform's page. Read on 2026-12-25 - YouTube: 16:9 for videos, 9:16 for Shorts, JPG or PNG, "
          "a custom picture at least 640 px wide (videos) or 640 px high (Shorts), 3840x2160 / 2160x3840 recommended (--short-side 2160 "
          "writes that size; it is sharper only when the source is that large), a verified account needed; cover sizes of 抖音 / B 站 "
          "were not found in an official text - their upload pages crop what they are given.")


if __name__ == "__main__":
    _guarded(main)
