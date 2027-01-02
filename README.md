# qnd-nef2jpg
Quick and Dirty NEF to JPEG

Scans a folder and all its subfolders for Nikon NEF files without a JPEG and converts them.

## Usage

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.11 or newer.
Python 3.11 is required for the security-fixed Pillow version.
Run these commands from the repository directory. `uv run` creates the environment
and installs the locked dependencies automatically.

```sh
uv run python nef2jpg.py                        # asks for the input folder
uv run python nef2jpg.py /path/to/photos --dry-run  # only show the proposed settings
```

## What it does

- A NEF counts as converted if its folder holds a `.jpg`/`.jpeg` with the same name (case-insensitive).
  JPEGs that were renamed or exported to another folder are not detected.
- Each photo's brightness is analyzed (with the camera's white balance) to pick exposure and black point.
- Normal photos produce `NAME_autoconvert.jpg`.
- Low key / night and high key photos produce `NAME_autoconvert_dark.jpg`, `..._bright.jpg` and `..._natural.jpg`.
- JPEGs are saved next to the NEF and keep the main EXIF data (capture date, camera, exposure, GPS).
  NEF files are never modified and existing JPEGs are never overwritten.

## Photo inventory

`inventory.py` crawls one or more folders, including subfolders, and reports every photo
(JPEG, PNG, TIFF, HEIC, RAW and more). Photos are only read, never modified.

```sh
uv run python inventory.py /path/to/photos /path/to/backup -o /path/to/report
```

It writes two files to the `-o` folder (default: current folder), replacing earlier ones:

- `photo_inventory.csv`: one row per file with name, folder, type, size, resolution, capture time,
  camera, lens, exposure settings, GPS position, software, duplicate group and read errors.
- `photo_inventory.html`: summary by file type, camera, year and resolution, plus all groups of related files.

In each group, one file is picked as the `original` (RAW first, then the largest). The others are:

- `exact duplicate`: identical content (SHA-256, only computed if two files have the same size).
- `re-saved copy`, `resized copy`, `other format` or `edit`: matched by capture time and camera,
  or by picture similarity if the capture time is missing.

Apart from exact duplicates, matches are heuristic, so check them before deleting anything.
Heavily cropped or rotated edits without capture time are not detected. Videos are not listed.
