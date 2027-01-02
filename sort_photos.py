#!/usr/bin/env python3
"""Copy or move photos of a given resolution class and file type into yyyy/mm folders."""

import argparse
import filecmp
import os
import shutil
import sys
from pathlib import Path

from inventory import FILE_TYPES, RESOLUTION_CLASSES, find_photos, read_photo

# "full size (6 MP and more)" is selected with "full"
CLASSES = {name.split()[0]: name for _, name in RESOLUTION_CLASSES}
ALIASES = ({".jpg", ".jpeg"}, {".tif", ".tiff"}, {".heic", ".heif"})


def extensions(values):
    """Turn "jpg", ".CR2" and the like into a set of suffixes including their aliases."""
    result = set()
    for value in values:
        suffix = "." + value.lower().lstrip("*.")
        if suffix not in FILE_TYPES:
            raise ValueError(f"unsupported extension: {value!r}")
        result.update(next((group for group in ALIASES if suffix in group), {suffix}))
    return result


def month_folder(photo):
    """Return yyyy/mm of the capture time, or "unknown" without one."""
    return Path(photo.taken[:4], photo.taken[5:7]) if photo.taken else Path("unknown")


def free_name(source, folder, planned):
    """Return a target that overwrites nothing, or None if the same file is already there."""
    number = 0
    while True:
        name = f"{source.stem}_{number}{source.suffix}" if number else source.name
        target = folder / name
        key = os.path.normcase(target)
        # "planned" stands in for files that a dry run does not create
        existing = target if os.path.lexists(target) else planned.get(key)
        if existing is None:
            planned[key] = source
            return target
        if os.path.isfile(existing) and filecmp.cmp(source, existing, shallow=False):
            return None
        number += 1


def copy_file(source, target):
    """Copy via a temporary file so that no incomplete photo is left behind."""
    temporary = target.with_name(target.name + ".part")
    try:
        shutil.copy2(source, temporary)
        os.replace(temporary, target)
    finally:
        temporary.unlink(missing_ok=True)


def transfer(source, target, move):
    target.parent.mkdir(parents=True, exist_ok=True)
    if move:
        try:
            os.rename(source, target)
            return
        except OSError:  # e.g. the destination is on another drive
            pass
    copy_file(source, target)
    if move:
        source.unlink()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="folder to scan, including all subfolders")
    parser.add_argument("destination", type=Path, help="folder that receives the yyyy/mm folders")
    parser.add_argument(
        "-c", "--class", dest="classes", nargs="+", required=True, choices=CLASSES,
        help="resolution class(es) to select",
    )
    parser.add_argument(
        "-e", "--ext", nargs="+", required=True, help="extension(s) to select, e.g. jpg cr2 dng"
    )
    parser.add_argument("--move", action="store_true", help="move the photos instead of copying them")
    parser.add_argument("--dry-run", action="store_true", help="only show what would happen")
    args = parser.parse_args(argv)

    source = args.source.expanduser().resolve()
    destination = args.destination.expanduser().resolve()
    if not source.is_dir():
        parser.error(f"not a folder: {str(args.source)!r}")
    if source.is_relative_to(destination):
        parser.error("the source must not be the destination or lie inside it")
    try:
        wanted = extensions(args.ext)
    except ValueError as error:
        parser.error(str(error))
    classes = {CLASSES[name] for name in args.classes}

    print(f"Scanning {source} ...")
    # collected before any file is transferred; photos already in the destination stay there
    paths = [
        path for path in find_photos([source])
        if path.suffix.lower() in wanted and not path.is_relative_to(destination)
    ]
    print(f"Found {len(paths)} file(s) with a matching extension.")

    action = "move" if args.move else "copy"
    planned = {}
    done = present = failed = 0
    for path in paths:
        photo, _ = read_photo(path, compare=False)
        if photo.error:
            print(f"Cannot read {path}: {photo.error}", file=sys.stderr)
            failed += 1
            continue
        if photo.resolution_class not in classes:
            continue
        try:
            target = free_name(path, destination / month_folder(photo), planned)
            if target is None:
                present += 1
                continue
            print(f"{action} {path} -> {target}")
            if not args.dry_run:
                transfer(path, target, args.move)
            done += 1
        except OSError as error:  # one failing file must not stop the whole run
            print(f"Cannot {action} {path}: {error}", file=sys.stderr)
            failed += 1

    verb = f"would be {'moved' if args.move else 'copied'}" if args.dry_run else (
        "moved" if args.move else "copied"
    )
    print(f"{done} file(s) {verb}, {present} already in the destination, {failed} failed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
