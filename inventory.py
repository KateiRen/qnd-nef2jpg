#!/usr/bin/env python3
"""Inventory the photos below one or more folders and find duplicates and edits."""

import argparse
import csv
import hashlib
import html
import io
import os
import re
import sys
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path

import numpy as np
import rawpy
from PIL import Image, ImageOps
from pillow_heif import register_heif_opener

from travellog import PLACE_DIAMETER_KM, travel_log

register_heif_opener()

RAW_EXTENSIONS = {
    ".3fr", ".arw", ".cr2", ".cr3", ".dng", ".erf", ".kdc", ".mrw", ".nef", ".nrw",
    ".orf", ".pef", ".raf", ".raw", ".rw2", ".sr2", ".srf", ".srw", ".x3f",
}
FILE_TYPES = {
    ".jpg": "JPEG", ".jpeg": "JPEG", ".png": "PNG", ".tif": "TIFF", ".tiff": "TIFF",
    ".heic": "HEIC", ".heif": "HEIC", ".avif": "AVIF", ".webp": "WEBP", ".gif": "GIF",
    ".bmp": "BMP", ".psd": "PSD",
    **{extension: f"RAW ({extension[1:].upper()})" for extension in RAW_EXTENSIONS},
}
EXIF_IFD, GPS_IFD = 0x8769, 0x8825

# (upper limit in pixels, name); messengers usually shrink pictures to 1600 pixels on the long edge
RESOLUTION_CLASSES = (
    (500_000, "thumbnail (below 0.5 MP)"),
    (2_600_000, "messenger (0.5 to 2.6 MP)"),
    (6_000_000, "medium (2.6 to 6 MP)"),
    (float("inf"), "full size (6 MP and more)"),
)

SIGNATURE_SIZE = 32
SAME_PICTURE = 0.97  # correlation needed to match pictures by their content alone
RELATED_NAME = 0.85  # enough if the file names also belong together
SAME_SECOND = 0.90  # enough if camera and capture second match but sub-seconds are unknown
UNCHANGED = 0.999  # a copy that was only re-saved

ORIGINAL, DUPLICATE, RESAVED = "original", "exact duplicate", "re-saved copy"
FORMAT, RESIZED, EDIT = "other format", "resized copy", "edit"


@dataclass
class Photo:
    path: str
    folder: str
    filename: str
    filetype: str
    size_bytes: int = 0
    width: int | None = None
    height: int | None = None
    megapixels: float | None = None
    resolution_class: str = ""
    taken: str = ""
    utc_offset: str = ""
    modified: str = ""
    camera_make: str = ""
    camera_model: str = ""
    lens: str = ""
    exposure_time: str = ""
    f_number: float | None = None
    iso: int | None = None
    focal_length_mm: float | None = None
    focal_length_35mm: int | None = None
    gps_latitude: float | None = None
    gps_longitude: float | None = None
    software: str = ""
    sha256: str = ""
    group: int | None = None
    relation: str = ""
    related_to: str = ""
    error: str = ""


def find_photos(roots):
    """Yield every photo below the roots once, even if the roots overlap."""

    def report(error):
        print(f"Cannot read folder: {error}", file=sys.stderr)

    seen = set()
    for root in roots:
        for folder, subfolders, files in os.walk(root.resolve(), onerror=report):
            subfolders.sort()
            for name in sorted(files):
                path = Path(folder, name)
                # "._" files are macOS metadata, not photos
                if path.suffix.lower() not in FILE_TYPES or name.startswith("._"):
                    continue
                key = os.path.normcase(path)
                if key not in seen:
                    seen.add(key)
                    yield path


def text(value):
    return str(value).replace("\x00", "").strip() if value is not None else ""


def number(value, digits=1):
    try:
        result = float(value[0] if isinstance(value, tuple) else value)
    except (TypeError, ValueError, ZeroDivisionError, IndexError):
        return None
    return round(result, digits) if np.isfinite(result) else None


def coordinate(values, reference):
    try:
        degrees, minutes, seconds = (float(v) for v in values)
        result = degrees + minutes / 60 + seconds / 3600
    except (TypeError, ValueError, ZeroDivisionError):
        return None
    if not np.isfinite(result):
        return None
    return round(-result if text(reference) in ("S", "W") else result, 6)


def add_exif(photo, exif):
    # some DNG files keep the capture data in the main directory
    details = {**exif, **exif.get_ifd(EXIF_IFD)}
    gps = exif.get_ifd(GPS_IFD)

    photo.camera_make = text(exif.get(271))
    photo.camera_model = text(exif.get(272))
    photo.software = text(exif.get(305))
    photo.lens = text(details.get(42036))

    # only the capture time counts; tag 306 changes when a file is edited
    try:
        taken = datetime.strptime(
            text(details.get(36867) or details.get(36868))[:19], "%Y:%m:%d %H:%M:%S"
        )
    except ValueError:
        pass
    else:
        subseconds = text(details.get(37521))
        photo.taken = taken.isoformat(sep=" ") + (f".{subseconds}" if subseconds.isdigit() else "")
        photo.utc_offset = text(details.get(36881))

    seconds = number(details.get(33434), 6)
    if seconds and seconds > 0:
        photo.exposure_time = f"1/{round(1 / seconds)} s" if seconds < 0.5 else f"{seconds:g} s"
    photo.f_number = number(details.get(33437))
    iso = number(details.get(34855), 0)
    photo.iso = int(iso) if iso else None
    photo.focal_length_mm = number(details.get(37386))
    focal_35mm = number(details.get(41989), 0)
    photo.focal_length_35mm = int(focal_35mm) if focal_35mm else None
    photo.gps_latitude = coordinate(gps.get(2), gps.get(1))
    photo.gps_longitude = coordinate(gps.get(4), gps.get(3))


def signature(image):
    """Return a small greyscale fingerprint that ignores size, brightness and contrast."""
    image.draft("L", (256, 256))  # decodes large JPEGs much faster
    upright = ImageOps.exif_transpose(image)
    if upright.mode.startswith(("I", "F")):  # 16/32 bit greyscale would be clipped by convert
        pixels = np.asarray(upright, dtype=np.float32)
        upright = Image.fromarray((pixels * (255 / max(float(pixels.max()), 1))).astype(np.uint8))
    small = upright.convert("L").resize((SIGNATURE_SIZE, SIGNATURE_SIZE), Image.Resampling.BOX)
    values = np.asarray(small, dtype=np.float32).ravel()
    values = values - values.mean()
    length = float(np.linalg.norm(values))
    # nearly uniform pictures (black frames, blank pages) all look alike
    return values / length if length > 2 * SIGNATURE_SIZE else None


def read_raw(photo, path, compare=True):
    """Read resolution, EXIF data and optionally the fingerprint of a RAW file."""
    with rawpy.imread(str(path)) as raw:
        flip = raw.sizes.flip
        width, height = raw.sizes.width, raw.sizes.height
        photo.width, photo.height = (height, width) if flip in (5, 6) else (width, height)
        try:
            thumbnail = raw.extract_thumb()
        except rawpy.LibRawError:
            thumbnail = None
        # without an embedded preview the picture has to be developed to compare it
        developed = None
        if compare and thumbnail is None:
            developed = raw.postprocess(half_size=True, use_camera_wb=True)

    preview = None if developed is None else Image.fromarray(developed)
    if thumbnail is not None:
        if thumbnail.format == rawpy.ThumbFormat.JPEG:
            preview = Image.open(io.BytesIO(thumbnail.data))
        else:
            preview = Image.fromarray(thumbnail.data)

    # most RAW formats are TIFF files; for the others use the EXIF data of the preview
    try:
        # read the tags directly, Pillow cannot open the image data of every RAW file
        with open(path, "rb") as file:
            exif = Image.Exif()
            exif.load_from_fp(file)
            add_exif(photo, exif)
    except (OSError, SyntaxError, ValueError):
        if preview is not None:
            add_exif(photo, preview.getexif())

    if developed is not None:  # already upright
        return signature(preview)
    if preview is None or not compare:
        return None
    rotation = {3: Image.Transpose.ROTATE_180, 5: Image.Transpose.ROTATE_90,
                6: Image.Transpose.ROTATE_270}.get(flip)
    if rotation is not None and preview.getexif().get(274, 1) == 1:
        preview = preview.transpose(rotation)
    return signature(preview)


def read_photo(path, compare=True):
    """Collect the inventory data of one file; problems are recorded, not raised."""
    extension = path.suffix.lower()
    photo = Photo(str(path), str(path.parent), path.name, FILE_TYPES[extension])
    fingerprint = None
    try:
        status = path.stat()
        photo.size_bytes = status.st_size
        photo.modified = datetime.fromtimestamp(status.st_mtime).isoformat(" ", "seconds")
        if extension in RAW_EXTENSIONS:
            fingerprint = read_raw(photo, path, compare)
        else:
            with Image.open(path) as image:
                exif = image.getexif()
                width, height = image.size
                if exif.get(274) in (5, 6, 7, 8):
                    width, height = height, width
                photo.width, photo.height = width, height
                add_exif(photo, exif)
                fingerprint = signature(image) if compare else None
    except Exception as error:  # one broken file must not stop the whole run
        photo.error = f"{type(error).__name__}: {error}"
    if photo.width and photo.height:
        pixels = photo.width * photo.height
        photo.megapixels = round(pixels / 1e6, 1)
        photo.resolution_class = next(name for limit, name in RESOLUTION_CLASSES if pixels < limit)
    return photo, fingerprint


def file_hash(path):
    with open(path, "rb") as file:
        return hashlib.file_digest(file, "sha256").hexdigest()


def add_hashes(photos):
    """Hash the files that share their size with another one; only those can be identical."""
    sizes = Counter(p.size_bytes for p in photos)
    for photo in photos:
        if photo.size_bytes and sizes[photo.size_bytes] > 1:
            try:
                photo.sha256 = file_hash(photo.path)
            except OSError as error:
                photo.error = photo.error or f"{type(error).__name__}: {error}"


def related_names(a, b):
    """True for names like IMG_1 and IMG_1_edit, IMG_1 (2) or IMG_1-copy."""
    short, long = sorted((Path(a.filename).stem.lower(), Path(b.filename).stem.lower()), key=len)
    # a following digit would make it a different number, e.g. IMG_1 and IMG_12
    return re.search(rf"(?<![a-z0-9]){re.escape(short)}(?![a-z0-9])", long) is not None


def similarity(a, b):
    return float(a @ b) if a is not None and b is not None else None


def same_shot(a, b, score):
    """Decide whether two files with the same capture second show the same exposure."""
    models = {a.camera_model.lower(), b.camera_model.lower()} - {""}
    if len(models) > 1:
        return False
    subseconds_a, subseconds_b = a.taken.partition(".")[2], b.taken.partition(".")[2]
    if subseconds_a and subseconds_b:
        # editors may drop trailing digits
        return subseconds_a.startswith(subseconds_b) or subseconds_b.startswith(subseconds_a)
    if related_names(a, b):
        return True
    # frames of a burst have the same size and format, so similarity alone is not enough
    different_file = (a.filetype, a.width, a.height) != (b.filetype, b.width, b.height)
    return different_file and score is not None and score >= SAME_SECOND


def find_groups(photos, fingerprints):
    """Return lists of indices of files that are copies or edits of the same picture."""
    parent = list(range(len(photos)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    def join(i, j):
        parent[find(i)] = find(j)

    identical, seconds = defaultdict(list), defaultdict(list)
    for i, photo in enumerate(photos):
        if photo.sha256:
            identical[photo.sha256].append(i)
        if photo.taken:
            seconds[photo.taken[:19]].append(i)
    for members in identical.values():
        for i in members[1:]:
            join(members[0], i)
    for members in seconds.values():
        for position, i in enumerate(members):
            for j in members[position + 1:]:
                if same_shot(photos[i], photos[j], similarity(fingerprints[i], fingerprints[j])):
                    join(i, j)

    # Files without capture time can only be matched by content. Each is linked to its
    # best match only, so that it cannot merge different shots of a series.
    visible = [i for i, f in enumerate(fingerprints) if f is not None]
    untimed = [i for i in visible if not photos[i].taken]
    if untimed:
        matrix = np.stack([fingerprints[i] for i in visible])
        for start in range(0, len(untimed), 256):
            chunk = untimed[start:start + 256]
            scores = np.stack([fingerprints[i] for i in chunk]) @ matrix.T
            for i, row in zip(chunk, scores):
                best, best_score = None, 0.0
                for k in np.flatnonzero(row >= RELATED_NAME):
                    j, score = visible[k], float(row[k])
                    if i == j or (photos[i].sha256 and photos[i].sha256 == photos[j].sha256):
                        continue
                    if score > best_score and (
                        score >= SAME_PICTURE or related_names(photos[i], photos[j])
                    ):
                        best, best_score = j, score
                if best is not None:
                    join(i, best)

    groups = defaultdict(list)
    for i in range(len(photos)):
        groups[find(i)].append(i)
    return [members for members in groups.values() if len(members) > 1]


def originality(photo):
    """Sort key; the file that is most likely the original comes first."""
    return (
        photo.filetype.startswith("RAW") is False,
        not photo.taken,
        -(photo.width or 0) * (photo.height or 0),
        len(Path(photo.filename).stem),
        photo.modified,
        photo.path,
    )


def relation(photo, original, score):
    if photo.filetype != original.filetype:
        return FORMAT if "_autoconvert" not in photo.filename else EDIT
    if score is None or None in (photo.width, photo.height, original.width, original.height):
        return EDIT
    same_shape = abs(photo.width / photo.height - original.width / original.height) < 0.01
    if same_shape and photo.width < original.width and score >= SAME_PICTURE:
        return RESIZED
    if (photo.width, photo.height) == (original.width, original.height) and score >= UNCHANGED:
        return RESAVED
    return EDIT


def label_groups(photos, fingerprints):
    """Set group, relation and related_to of all files that have copies or edits."""
    groups = [sorted(g, key=lambda i: originality(photos[i])) for g in find_groups(photos, fingerprints)]
    groups.sort(key=lambda g: photos[g[0]].path)
    for group_number, members in enumerate(groups, 1):
        original = members[0]
        first_with_hash = {}
        for i in members:
            photo = photos[i]
            photo.group = group_number
            copy_of = first_with_hash.setdefault(photo.sha256, i) if photo.sha256 else i
            if copy_of != i:
                photo.relation, photo.related_to = DUPLICATE, photos[copy_of].path
            elif i == original:
                photo.relation = ORIGINAL
            else:
                score = similarity(fingerprints[i], fingerprints[original])
                photo.relation = relation(photo, photos[original], score)
                photo.related_to = photos[original].path
    return len(groups)


def write_csv(photos, target):
    names = [f.name for f in fields(Photo)]
    # the byte order mark lets Excel recognize UTF-8
    with open(target, "w", newline="", encoding="utf-8-sig", errors="replace") as file:
        writer = csv.writer(file)
        writer.writerow(names)
        for photo in photos:
            writer.writerow(getattr(photo, name) for name in names)


def readable_size(size):
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} TB"


def table(headers, rows):
    def line(cells, tag):
        return "<tr>" + "".join(f"<{tag}>{html.escape(str(c))}</{tag}>" for c in cells) + "</tr>"

    body = "\n".join(line(row, "td") for row in rows)
    return f"<table>\n<thead>{line(headers, 'th')}</thead>\n<tbody>\n{body}\n</tbody>\n</table>"


def breakdown(title, photos, key):
    totals = defaultdict(lambda: [0, 0])
    for photo in photos:
        entry = totals[key(photo) or "unknown"]
        entry[0] += 1
        entry[1] += photo.size_bytes
    rows = sorted(totals.items(), key=lambda item: (-item[1][0], item[0]))
    return f"<h2>{title}</h2>\n" + table(
        (title, "Files", "Size"), [(name, count, readable_size(size)) for name, (count, size) in rows]
    )


def camera_name(photo):
    if photo.camera_model.lower().startswith(photo.camera_make.split(" ")[0].lower()):
        return photo.camera_model
    return f"{photo.camera_make} {photo.camera_model}".strip()


def resolution_baskets(photos):
    rows = []
    for name in [name for _, name in RESOLUTION_CLASSES] + [""]:
        members = [p for p in photos if p.resolution_class == name]
        if members:
            with_camera = sum(bool(p.camera_make or p.camera_model) for p in members)
            rows.append((
                name or "unknown", len(members), with_camera, len(members) - with_camera,
                readable_size(sum(p.size_bytes for p in members)),
            ))
    return (
        "<h2>Resolution class</h2>\n<p>Small files without camera data are most likely "
        "received or downloaded pictures rather than your own photos.</p>\n"
        + table(("Resolution class", "Files", "With camera data", "Without camera data", "Size"), rows)
    )


def write_html(photos, roots, csv_name, target):
    groups = defaultdict(list)
    for photo in photos:
        if photo.group:
            groups[photo.group].append(photo)
    duplicates = [p for p in photos if p.relation == DUPLICATE]
    versions = [p for p in photos if p.relation not in ("", ORIGINAL, DUPLICATE)]
    taken = sorted(p.taken[:10] for p in photos if p.taken)
    errors = [p for p in photos if p.error]

    overview = [
        ("Folders scanned", ", ".join(str(r.resolve()) for r in roots)),
        ("Photo files", len(photos)),
        ("Total size", readable_size(sum(p.size_bytes for p in photos))),
        ("Taken between", f"{taken[0]} and {taken[-1]}" if taken else "unknown"),
        ("Without capture time", len(photos) - len(taken)),
        ("With GPS position", sum(p.gps_latitude is not None for p in photos)),
        ("Groups of related files", len(groups)),
        ("Exact duplicates (extra copies)", len(duplicates)),
        ("Space used by exact duplicates", readable_size(sum(p.size_bytes for p in duplicates))),
        ("Edits and other versions", len(versions)),
        ("Files with read errors", len(errors)),
    ]

    sections = [
        table(("Summary", ""), overview),
        resolution_baskets(photos),
        breakdown("File type", photos, lambda p: p.filetype),
        breakdown("Camera", photos, camera_name),
        breakdown("Year taken", photos, lambda p: p.taken[:4]),
        breakdown("Resolution", photos, lambda p: p.width and f"{p.width} x {p.height}"),
    ]
    if groups:
        sections.append(
            "<h2>Duplicates and edits</h2>\n<p>Edits are detected heuristically. "
            "Check them before deleting anything.</p>"
        )
        for group_number, members in sorted(groups.items()):
            members.sort(key=lambda p: (p.relation != ORIGINAL, p.path))
            sections.append(
                f"<details><summary>Group {group_number}: {html.escape(members[0].filename)} "
                f"({len(members)} files)</summary>\n"
                + table(
                    ("Relation", "File", "Resolution", "Size", "Taken"),
                    [
                        (p.relation, p.path, f"{p.width} x {p.height}" if p.width else "",
                         readable_size(p.size_bytes), p.taken)
                        for p in members
                    ],
                )
                + "\n</details>"
            )
    if errors:
        sections.append("<h2>Read errors</h2>\n" + table(("File", "Error"), [(p.path, p.error) for p in errors]))

    write_page("Photo inventory", f"Details of every file: {csv_name}", sections, target)


def write_page(title, intro, sections, target):
    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>{title}</title>
<style>
body {{ font-family: system-ui, sans-serif; margin: 2rem; color: #222; }}
table {{ border-collapse: collapse; margin: .5rem 0 1rem; }}
th, td {{ border: 1px solid #ccc; padding: .3rem .7rem; text-align: left; overflow-wrap: anywhere; }}
th {{ background: #f0f0f0; }}
summary {{ cursor: pointer; margin: .3rem 0; }}
</style>
</head>
<body>
<h1>{title}</h1>
<p>Created {datetime.now():%Y-%m-%d %H:%M}. {html.escape(intro)}</p>
{chr(10).join(sections)}
</body>
</html>
"""
    target.write_text(page, encoding="utf-8", errors="replace")


def write_travel_csv(visits, target):
    with open(target, "w", newline="", encoding="utf-8-sig") as file:
        writer = csv.writer(file)
        writer.writerow((
            "date", "place_number", "place", "country", "first_photo", "last_photo",
            "photos", "new_place", "latitude", "longitude",
        ))
        for v in visits:
            writer.writerow((
                v.date, v.place.number, v.place.name, v.place.country, v.first_time, v.last_time,
                v.photos, "yes" if v.new_place else "no", v.place.latitude, v.place.longitude,
            ))


def write_travel_html(places, visits, csv_name, target):
    def label(place):
        return f"{place.name}, {place.country}" if place.country else place.name

    days, stays = defaultdict(list), defaultdict(list)
    for visit in visits:
        days[visit.date].append(visit)
        stays[visit.place.number].append(visit)

    day_rows = [
        (
            date,
            # neighbouring places can carry the same name
            " → ".join(dict.fromkeys(label(v.place) for v in entries)),
            "; ".join(dict.fromkeys(label(v.place) for v in entries if v.new_place)),
            sum(v.photos for v in entries),
        )
        for date, entries in days.items()
    ]
    place_rows = [
        (
            p.number, label(p), f"{p.latitude}, {p.longitude}", stays[p.number][0].date,
            stays[p.number][-1].date, len(stays[p.number]), sum(v.photos for v in stays[p.number]),
        )
        for p in places
    ]
    sections = [
        "<h2>Days</h2>\n" + table(("Date", "Visited places", "New places", "Photos"), day_rows),
        "<h2>Places</h2>\n" + table(
            ("No.", "Place", "Position", "First visit", "Last visit", "Days", "Photos"), place_rows
        ),
    ]
    intro = (
        f"Based on photos with GPS position and capture time. Each place is at most "
        f"{PLACE_DIAMETER_KM} km across. Place names: GeoNames. Details: {csv_name}"
    )
    write_page("Travel log", intro, sections, target)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folders", nargs="+", type=Path, help="folder(s) to scan")
    parser.add_argument(
        "-o", "--output", type=Path, default=Path("."),
        help="folder for the inventory and travel log files (default: current folder)",
    )
    args = parser.parse_args(argv)

    roots = [folder.expanduser() for folder in args.folders]
    for root in roots:
        if not root.is_dir():
            parser.error(f"not a folder: {str(root)!r}")
    args.output.mkdir(parents=True, exist_ok=True)
    csv_path = args.output / "photo_inventory.csv"
    html_path = args.output / "photo_inventory.html"

    print("Scanning ...")
    paths = list(find_photos(roots))
    print(f"Found {len(paths)} photo file(s).")
    results = []
    with ThreadPoolExecutor(max_workers=min(8, os.cpu_count() or 1)) as pool:
        for count, result in enumerate(pool.map(read_photo, paths), 1):
            results.append(result)
            if count % 100 == 0 or count == len(paths):
                print(f"  read {count}/{len(paths)}")
    photos = [photo for photo, _ in results]

    print("Looking for duplicates and edits ...")
    add_hashes(photos)
    group_count = label_groups(photos, [fingerprint for _, fingerprint in results])

    write_csv(photos, csv_path)
    write_html(photos, roots, csv_path.name, html_path)

    print("Creating travel log ...")
    travel_csv = args.output / "travel_log.csv"
    travel_html = args.output / "travel_log.html"
    places, visits = travel_log(photos)
    write_travel_csv(visits, travel_csv)
    write_travel_html(places, visits, travel_csv.name, travel_html)
    print(f"{len(places)} place(s) visited on {len({v.date for v in visits})} day(s).")
    duplicates = sum(p.relation == DUPLICATE for p in photos)
    errors = sum(bool(p.error) for p in photos)
    print(f"{group_count} group(s) of related files, {duplicates} exact duplicate(s), {errors} read error(s).")
    written = (csv_path, html_path, travel_csv, travel_html)
    print("Written: " + "\n         ".join(str(path.resolve()) for path in written))
    return 0


if __name__ == "__main__":
    sys.exit(main())
