# qnd-nef2jpg
Quick and Dirty NEF to JPEG

Scans a folder and all its subfolders for Nikon NEF files without a JPEG and converts them.

## Usage

Requires Python 3.9 or newer.

```sh
pip install -r requirements.txt
python nef2jpg.py                        # asks for the input folder
python nef2jpg.py /path/to/photos --dry-run  # only show the proposed settings
```

## What it does

- A NEF counts as converted if its folder holds a `.jpg`/`.jpeg` with the same name (case-insensitive).
  JPEGs that were renamed or exported to another folder are not detected.
- Each photo's brightness is analyzed (with the camera's white balance) to pick exposure and black point.
- Normal photos produce `NAME_autoconvert.jpg`.
- Low key / night and high key photos produce `NAME_autoconvert_dark.jpg`, `..._bright.jpg` and `..._natural.jpg`.
- JPEGs are saved next to the NEF and keep the main EXIF data (capture date, camera, exposure, GPS).
  NEF files are never modified and existing JPEGs are never overwritten.
