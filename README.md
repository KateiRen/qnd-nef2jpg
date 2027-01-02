# qnd-nef2jpg
Quick and Dirty RAW to JPEG

`raw2jpeg.py` scans a folder and all its subfolders for Nikon NEF and Canon CR2 files without a JPEG
and converts them.

## Usage

Requires [uv](https://docs.astral.sh/uv/getting-started/installation/) and Python 3.11 or newer.
Python 3.11 is required for the security-fixed Pillow version.
Run these commands from the repository directory. `uv run` creates the environment
and installs the locked dependencies automatically.

```sh
uv run python raw2jpeg.py                        # asks for the input folder
uv run python raw2jpeg.py /path/to/photos --dry-run  # only show the proposed settings
```

## What it does

- A RAW file counts as converted if its folder holds a `.jpg`/`.jpeg` with the same name (case-insensitive).
  JPEGs that were renamed or exported to another folder are not detected.
- Each photo's brightness is analyzed (with the camera's white balance) to pick exposure and black point.
- Normal photos produce `NAME_autoconvert.jpg`.
- Low key / night and high key photos produce `NAME_autoconvert_dark.jpg`, `..._bright.jpg` and `..._natural.jpg`.
- JPEGs are saved next to the RAW file and keep the main EXIF data (capture date, camera, exposure, GPS).
  RAW files are never modified and existing JPEGs are never overwritten.
- If a NEF and a CR2 in the same folder share a name, only the first one is converted.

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

The `resolution_class` column sorts files by pixel count, to separate own photos from pictures
received through WhatsApp and the like:

| Class | Pixels | Typically |
| --- | --- | --- |
| `thumbnail` | below 0.5 MP | stickers, previews, avatars |
| `messenger` | 0.5 to 2.6 MP | WhatsApp standard quality, memes, web images |
| `medium` | 2.6 to 6 MP | screenshots, HD messenger pictures, old cameras |
| `full size` | 6 MP and more | camera and phone originals |

This is only a hint. Messengers usually remove camera data, so a small file without `camera_make`
and `camera_model` is most likely not your own photo. The HTML summary counts these per class.

In each group, one file is picked as the `original` (RAW first, then the largest). The others are:

- `exact duplicate`: identical content (SHA-256, only computed if two files have the same size).
- `re-saved copy`, `resized copy`, `other format` or `edit`: matched by capture time and camera,
  or by picture similarity if the capture time is missing.

Apart from exact duplicates, matches are heuristic, so check them before deleting anything.
Heavily cropped or rotated edits without capture time are not detected. Videos are not listed.

## Sort photos into year/month folders

`sort_photos.py` searches a folder and all its subfolders for photos of the given resolution
class(es) and extension(s) and copies them to `DESTINATION/yyyy/mm`, based on the capture time.

```sh
uv run python sort_photos.py /path/to/photos /path/to/sorted -c full medium -e jpg cr2 dng --dry-run
uv run python sort_photos.py /path/to/photos /path/to/sorted -c full medium -e jpg cr2 dng
```

- `-c`: `thumbnail`, `messenger`, `medium` and/or `full` (see the table above).
- `-e`: extensions, case-insensitive. `jpg` includes `jpeg`, `tif` includes `tiff`, `heic` includes `heif`.
- `--move` moves the files instead of copying them.
- `--dry-run` only lists what would happen.
- Photos without capture time go to `DESTINATION/unknown`.
- Existing files are never overwritten. A different file with the same name gets a suffix such as `_1`.
  An identical one is skipped (and stays in the source even with `--move`), so you can run it again.
- Only the photos themselves are transferred, not sidecar files such as `.xmp`.
