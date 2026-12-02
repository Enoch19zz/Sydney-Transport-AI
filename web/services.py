"""Data for the map, journey planner, and departure board."""

import csv
import json
import math
import os
import sqlite3
from collections import defaultdict
from contextlib import closing
from datetime import datetime
from functools import lru_cache
from http.client import HTTPException
from io import TextIOWrapper
from tempfile import TemporaryDirectory
from threading import Lock
from time import monotonic
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile

from etl.download import TIMETABLE_PATH
from etl.realtime import NETWORKS, ROOT, SYDNEY, WEEKDAYS, departure_seconds, service_start_timestamp


VEHICLE_URL = "https://api.transport.nsw.gov.au/v2/gtfs/vehiclepos/sydneytrains"
TRIP_PLANNER_URL = "https://api.transport.nsw.gov.au/v1/tp/trip"
DEPARTURE_MONITOR_URL = "https://api.transport.nsw.gov.au/v1/tp/departure_mon"
VEHICLE_CACHE = ROOT / "raw" / "sydneytrains" / "vehicle-positions.pb"
OPERATIONAL_ROUTES = {"RTTA_DEF", "RTTA_REV"}
MAP_REFRESH_SECONDS = 30
_vehicle_lock = Lock()
_next_vehicle_request = 0


def csv_rows(archive, filename):
    with TextIOWrapper(archive.open(filename), encoding="utf-8-sig", newline="") as source:
        yield from csv.DictReader(source)


@lru_cache(maxsize=2)
def map_geometry(path, _modified_time):
    with ZipFile(path) as archive:
        routes = {row["route_id"]: row for row in csv_rows(archive, "routes.txt")}
        shapes_by_id = {}
        for trip in csv_rows(archive, "trips.txt"):
            route = trip["route_id"]
            if route in OPERATIONAL_ROUTES or not trip.get("shape_id"):
                continue
            shapes_by_id.setdefault(trip["shape_id"], routes.get(route, {}))

        points = defaultdict(list)
        for row in csv_rows(archive, "shapes.txt"):
            if row["shape_id"] in shapes_by_id:
                points[row["shape_id"]].append((
                    int(row["shape_pt_sequence"]), round(float(row["shape_pt_lon"]), 5),
                    round(float(row["shape_pt_lat"]), 5),
                ))

        shapes = []
        for shape_id, route_points in points.items():
            ordered = sorted(route_points)
            coordinates = [[lon, lat] for _, lon, lat in ordered]
            if len(coordinates) > 1:
                colour = shapes_by_id[shape_id].get("route_color", "")
                if len(colour) != 6 or any(char not in "0123456789abcdefABCDEF" for char in colour):
                    colour = "6b8475"
                shapes.append({"colour": "#" + colour, "points": coordinates})

        stations = [
            {
                "id": row["stop_id"], "name": row["stop_name"],
                "point": [float(row["stop_lon"]), float(row["stop_lat"])],
            }
            for row in csv_rows(archive, "stops.txt")
            if row["location_type"] == "1" and row["stop_lat"] and row["stop_lon"]
        ]
        route_names = {key: row.get("route_short_name", "") for key, row in routes.items()}
    return {"shapes": shapes, "stations": stations}, route_names


def geometry():
    return map_geometry(TIMETABLE_PATH, TIMETABLE_PATH.stat().st_mtime_ns)


def decode_positions(payload, route_names):
    from google.protobuf.message import DecodeError
    from google.transit.gtfs_realtime_pb2 import FeedMessage

    try:
        feed = FeedMessage.FromString(payload)
    except DecodeError as error:
        raise ValueError("Invalid vehicle position snapshot.") from error
    if not feed.IsInitialized() or not feed.header.HasField("timestamp"):
        raise ValueError("Vehicle positions are missing a feed timestamp.")
    trains = []
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("vehicle"):
            continue
        vehicle = entity.vehicle
        route = vehicle.trip.route_id
        if route in OPERATIONAL_ROUTES or not vehicle.trip.trip_id or not vehicle.HasField("position"):
            continue
        lon, lat = vehicle.position.longitude, vehicle.position.latitude
        if not (140 < lon < 155 and -38 < lat < -26):
            continue
        trains.append({
            "id": vehicle.trip.trip_id,
            "line": route_names.get(route) or "Train",
            "label": vehicle.vehicle.label,
            "point": [lon, lat],
            "timestamp": vehicle.timestamp if vehicle.HasField("timestamp") else None,
        })
    return {"timestamp": feed.header.timestamp, "trains": trains}


def vehicle_positions():
    global _next_vehicle_request

    try:
        _, route_names = geometry()
    except (OSError, ValueError, KeyError, BadZipFile):
        route_names = {}
    key = os.environ.get("TFNSW_API_KEY", "").strip()
    with _vehicle_lock:
        if key and monotonic() >= _next_vehicle_request:
            _next_vehicle_request = monotonic() + MAP_REFRESH_SECONDS
            try:
                request = Request(VEHICLE_URL, headers={"Authorization": f"apikey {key}"})
                with urlopen(request, timeout=8) as response:
                    payload = response.read()
                snapshot = decode_positions(payload, route_names)
                VEHICLE_CACHE.parent.mkdir(parents=True, exist_ok=True)
                with TemporaryDirectory(dir=VEHICLE_CACHE.parent) as directory:
                    candidate = Path(directory) / VEHICLE_CACHE.name
                    candidate.write_bytes(payload)
                    candidate.replace(VEHICLE_CACHE)
                return snapshot
            except (OSError, ImportError, ValueError):
                pass
        try:
            return decode_positions(VEHICLE_CACHE.read_bytes(), route_names)
        except (OSError, ImportError, ValueError):
            return {"timestamp": None, "trains": []}


@lru_cache(maxsize=128)
def trip_planner_departures(station_id, minute_timestamp):
    """Fetch a station's upcoming departures and reuse the response for that minute."""
    key = os.environ.get("TFNSW_API_KEY", "").strip()
    if not key:
        return ()
    start = datetime.fromtimestamp(minute_timestamp, SYDNEY)
    query = urlencode({
        "outputFormat": "rapidJSON", "coordOutputFormat": "EPSG:4326", "mode": "direct",
        "type_dm": "stop", "name_dm": station_id, "depArrMacro": "dep",
        "itdDate": start.strftime("%Y%m%d"), "itdTime": start.strftime("%H%M"), "TfNSWDM": "true",
    })
    try:
        request = Request(f"{DEPARTURE_MONITOR_URL}?{query}", headers={"Authorization": f"apikey {key}"})
        with urlopen(request, timeout=3) as response:
            payload = json.load(response)
    except (OSError, HTTPException, ValueError):
        return ()
    events = payload.get("stopEvents") if isinstance(payload, dict) else None
    return tuple(events) if isinstance(events, list) else ()


def planner_stop(raw, *, departing=False):
    event = "departure" if departing else "arrival"
    if not raw.get(f"{event}TimePlanned") and not raw.get(f"{event}TimeEstimated"):
        event = "arrival" if departing else "departure"
    planned = raw.get(f"{event}TimePlanned")
    estimated = raw.get(f"{event}TimeEstimated")
    cancelled = raw.get("isCancelled") is True or raw.get("isCanceled") is True
    status = "Scheduled"
    if cancelled:
        status = "Cancelled"
    elif planned and estimated:
        delay = (datetime.fromisoformat(estimated) - datetime.fromisoformat(planned)).total_seconds()
        status = "On time" if abs(delay) < 60 else f"{int(abs(delay)) // 60} min {'late' if delay > 0 else 'early'}"
    elif estimated:
        status = "Estimated"
    return {
        "name": raw.get("disassembledName") or raw.get("name") or "Stop",
        "platform": raw.get("properties", {}).get("platform"),
        "scheduled": planned,
        "estimated": estimated,
        "status": status,
    }


def planner_journeys(response):
    journeys = []
    for journey in response.get("journeys", [])[:6]:
        if journey.get("isCancelled") is True or journey.get("isCanceled") is True:
            continue
        legs = []
        public_legs = 0
        for leg in journey.get("legs", []):
            if leg.get("isCancelled") is True or leg.get("isCanceled") is True:
                break
            origin, destination = leg.get("origin", {}), leg.get("destination", {})
            transport = leg.get("transportation") or {}
            line = (transport.get("number") or "").split()
            public_legs += bool(transport.get("product") or line)
            stops = leg.get("stopSequence") or [origin, destination]
            first = planner_stop(origin, departing=True)
            last = planner_stop(destination)
            legs.append({
                "line": line[0] if line else "",
                "name": transport.get("name") or "Walk",
                "origin": first,
                "destination": last,
                "stops": [planner_stop(stop, departing=index == 0) for index, stop in enumerate(stops)],
            })
        else:
            if not legs or not public_legs or any(
                stop["status"] == "Cancelled" for leg in legs for stop in (leg["origin"], leg["destination"])
            ):
                continue
            first, last = legs[0]["origin"], legs[-1]["destination"]
            departure = first["estimated"] or first["scheduled"]
            arrival = last["estimated"] or last["scheduled"]
            if departure and arrival and datetime.fromisoformat(arrival) >= datetime.fromisoformat(departure):
                journeys.append({
                    "departure": departure, "arrival": arrival,
                    "transfers": max(public_legs - 1, 0), "legs": legs, "source": "TfNSW Trip Planner",
                })
    return journeys


def direct_journeys(origin, destination, start):
    """Match direct trips in the local timetables when the routing API is unavailable."""
    journeys = []
    day = start.date()
    weekday = WEEKDAYS[day.weekday()]
    service_start = service_start_timestamp(day)
    earliest = int(start.timestamp()) - service_start
    hour, remainder = divmod(max(earliest, 0), 3600)
    minute, second = divmod(remainder, 60)
    threshold = f"{hour:02d}:{minute:02d}:{second:02d}"
    for network, source in NETWORKS.items():
        path = source.database
        if not path.is_file():
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            columns = {row[1] for row in db.execute("PRAGMA table_info(stop_times)")}
            if "drop_off_type" not in columns:
                continue
            matches = db.execute(f"""
                SELECT t.trip_id, first.stop_sequence, last.stop_sequence,
                       first.departure_time, last.arrival_time, r.route_short_name
                FROM stop_times AS first
                JOIN stop_times AS last ON last.trip_id = first.trip_id
                                       AND last.stop_sequence > first.stop_sequence
                JOIN trips AS t ON t.trip_id = first.trip_id
                JOIN routes AS r ON r.route_id = t.route_id
                JOIN calendar AS c ON c.service_id = t.service_id
                LEFT JOIN calendar_dates AS e ON e.service_id = t.service_id AND e.date = :day
                WHERE first.stop_id IN (SELECT stop_id FROM stops WHERE stop_id = :origin OR parent_station = :origin)
                  AND last.stop_id IN (SELECT stop_id FROM stops WHERE stop_id = :destination OR parent_station = :destination)
                  AND first.pickup_type <> 1 AND last.drop_off_type <> 1
                  AND first.departure_time >= :threshold AND last.arrival_time IS NOT NULL
                  AND COALESCE(e.exception_type = 1, :day BETWEEN c.start_date AND c.end_date
                      AND c.{weekday} = 1)
                  AND (r.route_type = 2 OR r.route_type BETWEEN 100 AND 199
                    OR (:network = 'metro' AND r.route_type IN (1, 401, 402)))
                  AND r.route_id NOT IN ('RTTA_DEF', 'RTTA_REV')
                  AND LOWER(COALESCE(NULLIF(TRIM(first.stop_headsign), ''), t.trip_headsign, '')) <> 'empty train'
                ORDER BY last.arrival_time, first.departure_time
                LIMIT 6
            """, {"origin": origin, "destination": destination, "day": day.strftime("%Y%m%d"),
                  "threshold": threshold, "network": network})
            for trip, first, last, depart, arrive, line in matches:
                departure = datetime.fromtimestamp(service_start + departure_seconds(depart), SYDNEY)
                arrival = datetime.fromtimestamp(service_start + departure_seconds(arrive), SYDNEY)
                if arrival < departure:
                    continue
                stops = []
                for sequence, name, raw_arrival, raw_departure in db.execute("""
                    SELECT st.stop_sequence, s.stop_name, st.arrival_time, st.departure_time
                    FROM stop_times AS st JOIN stops AS s USING (stop_id)
                    WHERE st.trip_id = ? AND st.stop_sequence BETWEEN ? AND ?
                      AND (st.pickup_type <> 1 OR st.drop_off_type <> 1)
                    ORDER BY st.stop_sequence
                """, (trip, first, last)):
                    value = raw_departure if sequence == first else raw_arrival or raw_departure
                    stops.append({
                        "name": name,
                        "scheduled": datetime.fromtimestamp(service_start + departure_seconds(value), SYDNEY).isoformat() if value else None,
                        "estimated": None, "status": "Scheduled",
                    })
                if stops:
                    journeys.append({
                        "departure": departure.isoformat(), "arrival": arrival.isoformat(),
                        "transfers": 0, "source": "Local timetable",
                        "legs": [{"line": line, "name": "Train", "origin": stops[0],
                                  "destination": stops[-1], "stops": stops}],
                    })
    return journeys


def recommendation(journeys):
    best = journeys[0]
    arrival = datetime.fromisoformat(best["arrival"]).astimezone(SYDNEY).strftime("%H:%M")
    transfers = best["transfers"]
    changes = "no transfers" if not transfers else f"{transfers} transfer{'s' if transfers != 1 else ''}"
    fallback = {
        "text": f"I recommend Option 1. It has the earliest listed arrival at {arrival}, with {changes}.",
        "kind": "Route recommendation",
    }
    api_key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not api_key:
        return fallback

    facts = {
        "option": 1, "arrival_sydney": arrival, "transfers": transfers,
        "source": best["source"], "ranking": "earliest listed arrival, then fewest transfers",
    }
    request = Request("https://api.openai.com/v1/responses", method="POST", data=json.dumps({
        "model": os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
        "store": False,
        "reasoning": {"effort": "minimal"},
        "max_output_tokens": 160,
        "instructions": "Explain the selected public transport option in one short sentence using only the supplied facts. Say Option 1 and avoid guarantees. Do not add advice or new times.",
        "input": json.dumps(facts),
    }).encode(), headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json",
    })
    try:
        with urlopen(request, timeout=8) as response:
            answer = json.load(response)
        for message in answer.get("output", []):
            for item in message.get("content", []):
                if item.get("type") == "output_text" and item.get("text"):
                    return {"kind": "AI recommendation", "text": item["text"]}
    except (OSError, ValueError):
        pass
    return fallback


def plan_journey(origin, destination, start):
    if origin == destination:
        raise ValueError("Choose different departure and destination stations.")
    key = os.environ.get("TFNSW_API_KEY", "").strip()
    journeys = []
    if key:
        query = urlencode({
            "outputFormat": "rapidJSON", "coordOutputFormat": "EPSG:4326", "depArrMacro": "dep",
            "itdDate": start.strftime("%Y%m%d"), "itdTime": start.strftime("%H%M"),
            "type_origin": "stop", "name_origin": origin,
            "type_destination": "stop", "name_destination": destination,
            "TfNSWTR": "true", "calcNumberOfTrips": 5,
        })
        try:
            request = Request(f"{TRIP_PLANNER_URL}?{query}", headers={"Authorization": f"apikey {key}"})
            with urlopen(request, timeout=12) as response:
                journeys = planner_journeys(json.load(response))
        except (OSError, ValueError, TypeError):
            pass
    if not journeys:
        journeys = direct_journeys(origin, destination, start)

    distinct = {}
    for journey in journeys:
        identity = (
            datetime.fromisoformat(journey["departure"]), datetime.fromisoformat(journey["arrival"]),
            tuple((leg["line"], leg["origin"]["name"], leg["destination"]["name"]) for leg in journey["legs"]),
        )
        distinct.setdefault(identity, journey)
    ranked = sorted(distinct.values(), key=lambda trip: (
        datetime.fromisoformat(trip["arrival"]), trip["transfers"], datetime.fromisoformat(trip["departure"]),
    ))[:4]
    return {"journeys": ranked, "recommendation": recommendation(ranked) if ranked else None}
