#!/usr/bin/env python3
"""Draw the places of a travel log on a map, one map per year, with arrows for the moves."""

import argparse
import colorsys
import csv
import html
import json
import math
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from travellog import distances_km

DEFAULT_RADIUS_KM = 25
COLUMNS = {"date", "place_number", "place", "country", "first_photo", "latitude", "longitude"}
CURVE = 0.12  # sideways bend, so that the way there and back do not hide each other
LISTED_DATES = 12


@dataclass
class Stop:
    latitude: float
    longitude: float
    names: Counter = field(default_factory=Counter)
    dates: set = field(default_factory=set)

    @property
    def name(self):
        return self.names.most_common(1)[0][0]


def read_log(path):
    with open(path, encoding="utf-8-sig", newline="") as file:
        reader = csv.DictReader(file)
        if not COLUMNS <= set(reader.fieldnames or ()):
            raise ValueError("not a travel log written by inventory.py")
        visits = list(reader)
    for visit in visits:
        visit["latitude"], visit["longitude"] = float(visit["latitude"]), float(visit["longitude"])
    return sorted(visits, key=lambda v: (v["date"], v["first_photo"]))


def aggregate(visits, radius_km):
    """Merge places closer than the radius into stops and return them with the route.

    The most visited places are taken first, so that they become the centers.
    """
    days = Counter(v["place_number"] for v in visits)
    stops, stop_of = [], {}
    for visit in sorted(visits, key=lambda v: -days[v["place_number"]]):
        number = visit["place_number"]
        if number not in stop_of:
            nearest = None
            if stops:
                distances = distances_km(
                    visit["latitude"], visit["longitude"],
                    [s.latitude for s in stops], [s.longitude for s in stops],
                )
                if distances.min() <= radius_km:
                    nearest = int(distances.argmin())
            if nearest is None:
                nearest = len(stops)
                stops.append(Stop(visit["latitude"], visit["longitude"]))
            stop_of[number] = nearest
        stop = stops[stop_of[number]]
        name = f"{visit['place']}, {visit['country']}" if visit["country"] else visit["place"]
        stop.names[name] += 1
        stop.dates.add(visit["date"])
    return stops, [(stop_of[v["place_number"]], v["date"]) for v in visits]


def moves(route):
    """Return {(from, to): dates} for every change of the stop, dated by the arrival."""
    result = defaultdict(list)
    for (start, _), (end, date) in zip(route, route[1:]):
        if start != end:
            result[start, end].append(date)
    return dict(result)


def to_mercator(latitude, longitude):
    latitude = max(-85, min(85, latitude))
    return math.radians(longitude), math.asinh(math.tan(math.radians(latitude)))


def from_mercator(x, y):
    return [round(math.degrees(math.atan(math.sinh(y))), 5), round(math.degrees(x), 5)]


def arrow(start, end):
    """Return the points of a curved line and the position and heading of its arrowhead."""
    x1, y1 = to_mercator(start.latitude, start.longitude)
    x2, y2 = to_mercator(end.latitude, end.longitude)
    dx, dy = x2 - x1, y2 - y1
    # control point to the right of the travel direction
    cx, cy = (x1 + x2) / 2 + CURVE * dy, (y1 + y2) / 2 - CURVE * dx

    def point(t):
        a, b, c = (1 - t) ** 2, 2 * (1 - t) * t, t ** 2
        return from_mercator(a * x1 + b * cx + c * x2, a * y1 + b * cy + c * y2)

    # clockwise from north; the tangent in the middle is parallel to the straight line
    heading = math.degrees(math.atan2(dx, dy))
    return [point(i / 24) for i in range(25)], point(0.55), round(heading, 1)


def color(date):
    """Blue in January through to red in December."""
    position = (int(date[5:7]) - 1 + (int(date[8:10]) - 1) / 31) / 12
    red, green, blue = colorsys.hls_to_rgb(0.66 * (1 - position), 0.42, 0.85)
    return f"#{round(red * 255):02x}{round(green * 255):02x}{round(blue * 255):02x}"


def listing(dates):
    more = f" and {len(dates) - LISTED_DATES} more" if len(dates) > LISTED_DATES else ""
    return ", ".join(dates[:LISTED_DATES]) + more


def map_data(visits, radius_km):
    stops, route = aggregate(visits, radius_km)
    markers = []
    for stop in stops:
        dates = sorted(stop.dates)
        others = [name for name, _ in stop.names.most_common()[1:]]
        popup = f"<b>{html.escape(stop.name)}</b><br>{len(dates)} day(s): {listing(dates)}"
        if others:
            popup += f"<br>Includes: {html.escape('; '.join(others))}"
        markers.append({
            "position": [stop.latitude, stop.longitude], "name": html.escape(stop.name),
            "radius": round(4 + 2 * math.log2(len(dates)), 1), "popup": popup,
        })
    arrows = []
    for (start, end), dates in sorted(moves(route).items(), key=lambda item: item[1][0]):
        line, head, heading = arrow(stops[start], stops[end])
        popup = (
            f"<b>{html.escape(stops[start].name)} → {html.escape(stops[end].name)}</b>"
            f"<br>{len(dates)} time(s): {listing(dates)}"
        )
        arrows.append({
            "line": line, "head": head, "heading": heading, "color": color(dates[0]),
            "width": round(min(7, 1.5 + math.log2(len(dates))), 1), "popup": popup,
        })
    return {"stops": markers, "arrows": arrows}


# OpenStreetMap's own tile server rejects pages opened from disk, therefore Esri
PAGE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="https://unpkg.com/leaflet@1.9.4/dist/leaflet.css"
  integrity="sha256-p4NxAoJBhIIN+hmNHrzRCf9tD/miZyoHS5obTRR9BMY=" crossorigin="">
<script src="https://unpkg.com/leaflet@1.9.4/dist/leaflet.js"
  integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo=" crossorigin=""></script>
<style>
html, body, #map { height: 100%; margin: 0; font-family: system-ui, sans-serif; }
.box { background: white; padding: .5rem .8rem; border-radius: 4px; box-shadow: 0 1px 4px #0006; }
.box h1 { font-size: 1.1rem; margin: 0 0 .2rem; }
.gradient { height: 6px; background: linear-gradient(to right, __GRADIENT__); }
.months { display: flex; justify-content: space-between; }
</style>
</head>
<body>
<div id="map"></div>
<script>
const data = __DATA__;
const map = L.map("map");
L.tileLayer("https://server.arcgisonline.com/ArcGIS/rest/services/World_Street_Map/MapServer/tile/{z}/{y}/{x}", {
  maxZoom: 19,
  attribution: "Map tiles &copy; Esri and its data providers"
}).addTo(map);
for (const a of data.arrows) {
  L.polyline(a.line, {color: "#fff", weight: a.width + 3, opacity: .8, interactive: false}).addTo(map);
  L.polyline(a.line, {color: a.color, weight: a.width}).bindPopup(a.popup).addTo(map);
  const size = 10 + 2 * a.width;
  const icon = L.divIcon({className: "", iconSize: [size, size], html:
    `<svg viewBox="0 0 10 10" width="${size}" height="${size}" style="transform: rotate(${a.heading}deg)">` +
    `<path d="M5 0 L9.5 10 L5 7.5 L0.5 10 Z" fill="${a.color}"/></svg>`});
  L.marker(a.head, {icon}).bindPopup(a.popup).addTo(map);
}
for (const s of data.stops) {
  L.circleMarker(s.position, {radius: s.radius, color: "#222", weight: 1.5, fillColor: "#fff", fillOpacity: .9})
    .bindTooltip(s.name).bindPopup(s.popup).addTo(map);
}
map.fitBounds(data.stops.map(s => s.position), {padding: [40, 40], maxZoom: 11});
const title = L.control({position: "topright"});
title.onAdd = () => {
  const box = L.DomUtil.create("div", "box");
  box.innerHTML = `<h1>__TITLE__</h1>__SUMMARY__<div class="gradient"></div>` +
    `<div class="months"><span>Jan</span><span>Dec</span></div>`;
  return box;
};
title.addTo(map);
</script>
</body>
</html>
"""


def write_map(visits, year, radius_km, target):
    data = map_data(visits, radius_km)
    summary = (
        f"{len(data['stops'])} stop(s), {len({v['date'] for v in visits})} day(s) with photos<br>"
        "Click a circle or arrow for dates"
    )
    page = (
        PAGE.replace("__TITLE__", f"Travels {year}")
        .replace("__SUMMARY__", summary)
        .replace("__GRADIENT__", ", ".join(color(f"2000-{month:02}-01") for month in range(1, 13)))
        # place names must not be able to end the script element
        .replace("__DATA__", json.dumps(data).replace("<", "\\u003c"))
    )
    target.write_text(page, encoding="utf-8", errors="replace")
    return len(data["stops"]), len(data["arrows"])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("travel_log", type=Path, help="travel_log.csv or the folder that contains it")
    parser.add_argument("-o", "--output", type=Path, help="folder for the maps (default: next to the log)")
    parser.add_argument(
        "-r", "--radius", type=float, default=DEFAULT_RADIUS_KM,
        help="merge places closer than this many km (default: %(default)s)",
    )
    args = parser.parse_args(argv)

    source = args.travel_log.expanduser()
    if source.is_dir():
        source /= "travel_log.csv"
    # the HTML version of the log sits next to the CSV file that holds the data
    if source.suffix.lower() == ".html":
        source = source.with_suffix(".csv")
    if args.radius < 0:
        parser.error("the radius must not be negative")
    try:
        visits = read_log(source)
    except (OSError, ValueError, TypeError) as error:
        parser.error(f"cannot read {str(source)!r}: {error}")
    if not visits:
        print("The travel log is empty, no map written.")
        return 0

    output = args.output or source.parent
    output.mkdir(parents=True, exist_ok=True)
    years = defaultdict(list)
    for visit in visits:
        years[visit["date"][:4]].append(visit)
    for year, members in sorted(years.items()):
        target = output / f"travel_map_{year}.html"
        stops, arrows = write_map(members, year, args.radius, target)
        print(f"{year}: {stops} stop(s), {arrows} arrow(s) -> {target.resolve()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
