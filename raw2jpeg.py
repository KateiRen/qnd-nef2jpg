#!/usr/bin/env python3
"""Convert Nikon NEF and Canon CR2 files without a JPEG copy, choosing brightness automatically."""

import argparse
import os
import sys
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image

SUFFIX = "_autoconvert"
RAW_EXTENSIONS = {".nef", ".cr2"}
JPEG_EXTENSIONS = {".jpg", ".jpeg"}
JPEG_QUALITY = 92
MIDDLE_GREY = 0.18  # linear brightness that looks "medium" to the eye
EXIF_TAGS = (271, 272, 306, 315, 33432)  # make, model, date, artist, copyright
# exposure time, f-number, ISO, capture/digitized date, focal length, sub-seconds, 35mm focal length
EXIF_DETAIL_TAGS = (33434, 33437, 34855, 36867, 36868, 37386, 37520, 37521, 37522, 41989)
EXIF_IFD, GPS_IFD = 0x8769, 0x8825


def find_raws_without_jpeg(root):
    """Yield RAW files below root that have no JPEG of the same name in their folder."""

    def report(error):
        print(f"Cannot read folder: {error}", file=sys.stderr)

    for folder, subfolders, files in os.walk(root, onerror=report):
        subfolders.sort()
        jpegs = {Path(f).stem.lower() for f in files if Path(f).suffix.lower() in JPEG_EXTENSIONS}
        for name in sorted(files):
            path = Path(folder, name)
            # "._" files are macOS metadata, not photos
            if path.suffix.lower() not in RAW_EXTENSIONS or name.startswith("._"):
                continue
            stem = path.stem.lower()
            # "natural" is written last, so an interrupted set of variants is completed later
            if jpegs.isdisjoint({stem, stem + SUFFIX, f"{stem}{SUFFIX}_natural"}):
                jpegs.add(stem)  # a NEF and a CR2 of the same name would share the JPEG name
                yield path


def srgb(linear):
    """Apply the sRGB transfer curve to linear values in 0..1."""
    return np.where(linear <= 0.0031308, linear * 12.92, 1.055 * np.power(linear, 1 / 2.4) - 0.055)


def tone_curve(ev, black=0.0):
    """Return a lookup table mapping 16-bit linear values to 8-bit display values."""
    gain = 2.0 ** ev
    x = np.linspace(0, 1, 65536) * gain
    knee = 0.8
    if gain > 1:  # roll off highlights instead of clipping them
        t = np.maximum(x - knee, 0) / (1 - knee)
        t_max = (gain - knee) / (1 - knee)
        shoulder = knee + (1 - knee) * (t + (t / t_max) ** 2) / (1 + t)
        x = np.where(x > knee, shoulder, x)
    y = srgb(np.clip(x, 0, 1))
    y += 0.2 * (y * y * (3 - 2 * y) - y)  # mild S-curve for contrast
    y = np.clip((y - black) / (1 - black), 0, 1)
    return np.round(y * 255).astype(np.uint8)


def analyze(linear):
    """Classify the scene and propose exposure corrections (in EV) per output variant."""
    sample = linear[::8, ::8]
    luminance = sample @ np.array([0.2126, 0.7152, 0.0722]) / 65535
    median = float(np.median(luminance))
    brightness = float(srgb(median))  # perceived brightness, 0 = black, 1 = white
    shadows = float(np.mean(srgb(luminance) < 0.1))
    highlights = float(np.mean(srgb(luminance) > 0.8))
    needed_ev = float(np.log2(MIDDLE_GREY / max(median, 1e-4)))

    if brightness < 0.2 or shadows > 0.4:
        scene = "low key / night"
    elif brightness > 0.7 or highlights > 0.4:
        scene = "high key"
    else:
        scene = "normal"

    if scene == "normal":
        # do not brighten so far that the highlights are lost
        headroom = float(np.log2(1 / max(np.percentile(luminance, 99), 1e-4))) + 1
        variants = {"": float(np.clip(min(needed_ev, headroom), -2, 3))}
    else:
        # correct only half way to keep the mood of the scene
        natural = float(np.clip(needed_ev / 2, -1.5, 2.5))
        variants = {"_dark": natural - 1, "_bright": natural + 1, "_natural": natural}
    return scene, brightness, variants


def read_exif(path):
    """Copy the relevant EXIF data of the RAW file (orientation is already applied to the pixels)."""
    exif = Image.Exif()
    try:
        with Image.open(path) as image:
            source = image.getexif()
            details = source.get_ifd(EXIF_IFD)
            gps = source.get_ifd(GPS_IFD)
            exif.update({tag: source[tag] for tag in EXIF_TAGS if tag in source})
            if details:
                exif[EXIF_IFD] = {tag: details[tag] for tag in EXIF_DETAIL_TAGS if tag in details}
            if gps:
                exif[GPS_IFD] = dict(gps)
    except Exception as error:  # metadata is optional, the conversion is not
        print(f"  warning: could not read EXIF data: {error}", file=sys.stderr)
    return exif


def save_jpeg(pixels, target, exif):
    """Write the JPEG via a temporary file so no half-written JPEG is left behind."""
    temporary = target.with_name(target.name + ".part")
    try:
        Image.fromarray(pixels).save(temporary, "JPEG", quality=JPEG_QUALITY, exif=exif)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def convert(path, dry_run=False):
    """Analyze one RAW file and write its JPEG variant(s)."""
    with rawpy.imread(str(path)) as raw:
        linear = raw.postprocess(
            use_camera_wb=True,
            no_auto_bright=True,
            output_bps=16,
            gamma=(1, 1),
            half_size=dry_run,
        )
    scene, brightness, variants = analyze(linear)
    print(f"  scene: {scene} (median brightness {brightness:.0%})")
    exif = None if dry_run else read_exif(path)

    for variant, ev in variants.items():
        target = path.with_name(f"{path.stem}{SUFFIX}{variant}.jpg")
        if target.exists():
            continue
        sample = linear[::8, ::8]
        black = min(float(np.percentile(tone_curve(ev)[sample], 0.5)) / 255, 0.04)
        print(f"  {target.name}: exposure {ev:+.2f} EV, black point {black:.1%}")
        if not dry_run:
            save_jpeg(tone_curve(ev, black)[linear], target, exif)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", nargs="?", help="folder to scan (asked for if omitted)")
    parser.add_argument("--dry-run", action="store_true", help="only show the proposed settings")
    args = parser.parse_args(argv)

    folder = args.folder
    if folder is None:
        # dragging a folder into a terminal may add quotes around the path
        folder = input("Input folder: ").strip().strip("\"'")
    root = Path(folder).expanduser()
    if not folder or not root.is_dir():
        parser.error(f"not a folder: {folder!r}")

    print(f"Scanning {root} ...")
    raws = list(find_raws_without_jpeg(root))
    print(f"Found {len(raws)} RAW file(s) without a JPEG.")

    failed = []
    for number, path in enumerate(raws, 1):
        print(f"[{number}/{len(raws)}] {path}")
        try:
            convert(path, args.dry_run)
        except Exception as error:  # one broken file must not stop the whole run
            print(f"  failed: {error}", file=sys.stderr)
            failed.append(path)

    if failed:
        print(f"{len(failed)} file(s) could not be converted:", file=sys.stderr)
        for path in failed:
            print(f"  {path}", file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
