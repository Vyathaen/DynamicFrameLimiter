"""Cut the app icons out of the original artwork, and record where it came from.

    python build/make_icon.py                  rebuild assets/dfl.ico + dfl.png
    python build/make_icon.py --source art.webp  from another copy of the art

The plate as an icon: crop inside its frame, then a rounded footprint. The
checkerboard in the file is drawn, not transparent, and its two tones overlap
the plate's own dark metal, so a colour key eats the frame. The plate's
silhouette is a rounded square, so the icon is that square: crop until no corner
is still on a checkerboard tile, then round the footprint slightly inside it.
That trims a couple of percent of the outer frame and leaves no painted
background anywhere.

Where the art came from is written to ``assets/dfl-source.json`` beside the
icons: the file that was read, its sha256, the attachment it was copied from and
the crop that was taken. A regenerated icon that does not match the recorded
hash is then a fact somebody can see rather than a memory.

The source is the artwork attached in the chat on 2026-12-07, which the app
saved as ``.cloud-attachments/c8a3cbe8...webp``; that folder is ignored by git,
so the file itself is kept at ``assets/dfl-source.webp`` for regeneration.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
BUILD = ROOT / "build"
DEFAULT_SOURCE = ASSETS / "dfl-source.webp"
RECORD = ASSETS / "dfl-source.json"

# Where the shipped copy came from, so the record still says it if the ignored
# attachment folder is ever cleaned out.
ORIGIN = (".cloud-attachments/c8a3cbe8addffb64e16932ecef4550545df879cbc27c082a"
          "411bcdc460b45d17.webp - the artwork attached in the chat on "
          "2026-12-07, copied here as assets/dfl-source.webp")

# The plate occupies 716 px of the 896 px wide artwork, centred a little below
# the middle; both were measured off the file, not guessed.
PLATE_SIDE = 716
PLATE_CENTRE_Y = 0.515
MIN_SIDE = 600
CANVAS = 1024
CORNER_RADIUS = 0.19
SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (40, 40), (32, 32),
         (24, 24), (20, 20), (16, 16)]


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def checker_tile(p) -> bool:
    """A pixel that is one of the two checkerboard tones (or a blend of them)."""
    hi, lo = max(p), min(p)
    lum = (hi + lo) / 2.0
    return (hi - lo) <= 18 and (lum <= 16 or 45 <= lum <= 150)


def corners_clear(px, box) -> bool:
    left, top, right, bottom = box
    picks = [(left + 3, top + 3), (right - 4, top + 3),
             (left + 3, bottom - 4), (right - 4, bottom - 4),
             ((left + right) // 2, top + 2), ((left + right) // 2, bottom - 3),
             (left + 2, (top + bottom) // 2), (right - 3, (top + bottom) // 2)]
    return not any(checker_tile(px[x, y]) for x, y in picks)


def cut(source: Path, out: Path) -> dict:
    """Write dfl.png and dfl.ico from ``source``; return what was done."""
    im = Image.open(source).convert("RGB")
    w, h = im.size
    px = im.load()

    # A square in the middle of the artwork, then pulled in until no edge pixel
    # is still a checkerboard tile.
    side = PLATE_SIDE
    cx, cy = w // 2, int(h * PLATE_CENTRE_Y)
    box = [cx - side // 2, cy - side // 2, cx + side // 2, cy + side // 2]
    while not corners_clear(px, box) and box[2] - box[0] > MIN_SIDE:
        box = [box[0] + 6, box[1] + 6, box[2] - 6, box[3] - 6]
    crop = im.crop(tuple(box))
    art = crop.size[0]

    big = crop.resize((CANVAS, CANVAS), Image.LANCZOS)
    # The footprint: the plate's own rounded corners, a shade tighter so the icon
    # reads as one object rather than a picture with an edge.
    mask = Image.new("L", (CANVAS, CANVAS), 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [2, 2, CANVAS - 3, CANVAS - 3], radius=int(CORNER_RADIUS * CANVAS),
        fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(1.1))
    big.putalpha(mask)

    out.mkdir(parents=True, exist_ok=True)
    icon = big.resize((256, 256), Image.LANCZOS)
    png = out / "dfl.png"
    ico = out / "dfl.ico"
    icon.save(png)
    icon.save(ico, format="ICO", sizes=SIZES)

    # Every size the exe and the tray use, on a grey bright enough to show any
    # leftover checkerboard, so the small ones can be judged rather than assumed.
    preview = Image.new("RGBA", (700, 300), (150, 150, 150, 255))
    x = 12
    for px_size in (16, 24, 32, 48, 256):
        preview.alpha_composite(big.resize((px_size, px_size), Image.LANCZOS),
                                (x, 22))
        x += px_size + 20
    preview_path = BUILD / "dfl-icon-preview.png"
    preview.save(preview_path)

    return {"box": box, "art": art, "png": png, "ico": ico,
            "preview": preview_path, "source_size": (w, h),
            "source_format": Image.open(source).format}


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE,
                        help="the original artwork (default: assets/dfl-source.webp)")
    parser.add_argument("--out", type=Path, default=ASSETS,
                        help="where dfl.ico and dfl.png are written")
    args = parser.parse_args(argv)

    source = args.source.resolve()
    if not source.exists():
        print(f"error: no artwork at {source}\n"
              "The original was the attachment in .cloud-attachments, which git "
              "ignores; assets/dfl-source.webp is its kept copy.", file=sys.stderr)
        return 1

    done = cut(source, args.out.resolve())
    icon_sha = sha256(done["ico"])
    png_sha = sha256(done["png"])
    record = {
        "source": {
            "file": (source.relative_to(ROOT).as_posix()
                     if source.is_relative_to(ROOT) else str(source)),
            "origin": ORIGIN,
            "sha256": sha256(source),
            "format": done["source_format"],
            "pixels": list(done["source_size"]),
        },
        "crop": done["box"],
        "crop_side": done["art"],
        "canvas": CANVAS,
        "corner_radius": CORNER_RADIUS,
        "sizes": [list(size) for size in SIZES],
        "outputs": {
            "assets/dfl.png": png_sha,
            "assets/dfl.ico": icon_sha,
        },
        "generator": "build/make_icon.py",
    }
    RECORD.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")

    print(f"source:  {record['source']['file']} "
          f"({done['source_format']} {done['source_size'][0]}x"
          f"{done['source_size'][1]}, sha256 {record['source']['sha256'][:16]}...)")
    print(f"crop:    {done['box']} ({done['art']} px of plate)")
    print(f"wrote:   {done['ico'].relative_to(ROOT)} "
          f"({done['ico'].stat().st_size:,} bytes, sha256 {icon_sha})")
    print(f"         {done['png'].relative_to(ROOT)} (sha256 {png_sha})")
    print(f"record:  {RECORD.relative_to(ROOT)}")
    print(f"preview: {done['preview'].relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
