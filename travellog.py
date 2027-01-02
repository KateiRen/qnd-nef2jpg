"""Group the GPS positions of photos into places and list them by date."""

from dataclasses import dataclass

import geonamescache
import numpy as np

PLACE_DIAMETER_KM = 10
PLACE_RADIUS_KM = PLACE_DIAMETER_KM / 2
NEARBY_KM = 50  # farther away than this a town name would be misleading
EARTH_RADIUS_KM = 6371.0


@dataclass
class Place:
    number: int
    latitude: float
    longitude: float
    name: str = ""
    country: str = ""


@dataclass
class Visit:
    date: str
    place: Place
    first_time: str
    last_time: str
    photos: int
    new_place: bool


def distances_km(latitude, longitude, latitudes, longitudes):
    """Great circle distances from one position to many."""
    lat1, lon1 = np.radians(latitude), np.radians(longitude)
    lat2, lon2 = np.radians(latitudes), np.radians(longitudes)
    a = np.sin((lat2 - lat1) / 2) ** 2 + np.cos(lat1) * np.cos(lat2) * np.sin((lon2 - lon1) / 2) ** 2
    return 2 * EARTH_RADIUS_KM * np.arcsin(np.sqrt(np.minimum(a, 1)))


def located(photo):
    latitude, longitude = photo.gps_latitude, photo.gps_longitude
    if not photo.taken or latitude is None or longitude is None:
        return False
    # cameras without a satellite fix may write 0, 0
    return abs(latitude) <= 90 and abs(longitude) <= 180 and (latitude, longitude) != (0, 0)


def pictures(photos):
    """Return one dated and located file per picture, so that copies are not counted."""
    result, groups = [], set()
    # the original of a group is preferred, but a copy can stand in if it lacks the data
    for photo in sorted(photos, key=lambda p: p.relation != "original"):
        if located(photo) and photo.group not in groups:
            result.append(photo)
            if photo.group:
                groups.add(photo.group)
    return sorted(result, key=lambda p: (p.taken, p.path))


def name_places(places):
    """Name each place after the largest town inside it, else after the nearest one."""
    if not places:
        return
    cache = geonamescache.GeonamesCache(min_city_population=500)
    towns = list(cache.get_cities().values())
    countries = cache.get_countries()
    latitudes = np.array([town["latitude"] for town in towns])
    longitudes = np.array([town["longitude"] for town in towns])
    for place in places:
        distances = distances_km(place.latitude, place.longitude, latitudes, longitudes)
        inside = np.flatnonzero(distances <= PLACE_RADIUS_KM)
        if inside.size:
            town = towns[max(inside, key=lambda i: towns[i]["population"])]
            place.name = town["name"]
        else:
            nearest = int(distances.argmin())
            if distances[nearest] > NEARBY_KM:
                place.name = "unnamed place"
                continue
            town = towns[nearest]
            place.name = f"near {town['name']}"
        place.country = countries.get(town["countrycode"], {}).get("name", town["countrycode"])


def travel_log(photos):
    """Return the places and the visits (one per date and place) in chronological order.

    A photo belongs to the closest known place within 5 km of its center, which is the
    first position recorded there. Otherwise it starts a new place.
    """
    places, visits = [], {}
    for photo in pictures(photos):
        place = None
        if places:
            distances = distances_km(
                photo.gps_latitude, photo.gps_longitude,
                [p.latitude for p in places], [p.longitude for p in places],
            )
            nearest = int(distances.argmin())
            if distances[nearest] <= PLACE_RADIUS_KM:
                place = places[nearest]
        new_place = place is None
        if new_place:
            place = Place(len(places) + 1, photo.gps_latitude, photo.gps_longitude)
            places.append(place)

        date, time = photo.taken[:10], photo.taken[11:19]
        visit = visits.get((date, place.number))
        if visit is None:
            visits[date, place.number] = Visit(date, place, time, time, 1, new_place)
        else:
            visit.last_time = time
            visit.photos += 1
    name_places(places)
    return places, list(visits.values())
