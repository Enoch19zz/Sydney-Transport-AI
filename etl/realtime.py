"""Import real-time trip updates and match them to the local timetables."""

import argparse
import json
import os
import sqlite3
import sys
from collections import Counter
from contextlib import closing
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from etl.labels import save_nsw_observations
from etl.load import DATABASE_PATH, METRO_DATABASE_PATH, NSW_DATABASE_PATH


ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "realtime.json"
RAW_SNAPSHOTS = ROOT / "raw" / "sydneytrains"
NSW_SNAPSHOT = ROOT / "nsw_realtime.json"
METRO_SNAPSHOT = ROOT / "metro_realtime.json"
HISTORY = ROOT / "realtime_history.sqlite3"
SYDNEY = ZoneInfo("Australia/Sydney")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
TRIP_UPDATES_URL = "https://api.transport.nsw.gov.au/v2/gtfs/realtime/sydneytrains"
NSW_TRIP_UPDATES_URL = "https://api.transport.nsw.gov.au/v1/gtfs/realtime/nswtrains"
METRO_TRIP_UPDATES_URL = "https://api.transport.nsw.gov.au/v2/gtfs/realtime/metro"


class Network(NamedTuple):
    name: str
    database: Path
    snapshot: Path
    trip_updates_url: str


NETWORKS = {
    "sydney": Network("Sydney Trains", ROOT / DATABASE_PATH, SNAPSHOT, TRIP_UPDATES_URL),
    "nsw": Network("NSW TrainLink", ROOT / NSW_DATABASE_PATH, NSW_SNAPSHOT, NSW_TRIP_UPDATES_URL),
    "metro": Network("Sydney Metro", ROOT / METRO_DATABASE_PATH, METRO_SNAPSHOT, METRO_TRIP_UPDATES_URL),
}


def service_start_timestamp(service_date):
    # GTFS service time starts 12 elapsed hours before local noon.
    return int(datetime.combine(service_date, time(12), SYDNEY).timestamp()) - 43200


def departure_seconds(gtfs_time):
    hour, minute, second = map(int, gtfs_time.split(":"))
    return hour * 3600 + minute * 60 + second


def scheduled_stops_for_date(connection, trip_id, service_date, calendar_exceptions=False):
    weekday = WEEKDAYS[service_date.weekday()]
    exception_join = (
        "LEFT JOIN calendar_dates AS e ON e.service_id = t.service_id AND e.date = :day"
        if calendar_exceptions else ""
    )
    active = f":day BETWEEN c.start_date AND c.end_date AND c.{weekday} = 1"
    if calendar_exceptions:
        active = f"COALESCE(e.exception_type = 1, {active})"

    return connection.execute(
        f"""
        SELECT st.stop_sequence, st.stop_id, s.parent_station, s.stop_name,
               st.departure_time, r.route_short_name, t.trip_headsign
        FROM stop_times AS st
        JOIN stops AS s ON s.stop_id = st.stop_id
        JOIN trips AS t ON t.trip_id = st.trip_id
        JOIN routes AS r ON r.route_id = t.route_id
        JOIN calendar AS c ON c.service_id = t.service_id
        {exception_join}
        WHERE st.trip_id = :trip AND ({active})
          AND r.route_id NOT IN ('RTTA_DEF', 'RTTA_REV')
        """,
        {"trip": trip_id, "day": service_date.strftime("%Y%m%d")},
    ).fetchall()


def departure_record(stop, trip_id, service_date, service_start):
    sequence, stop_id, parent_id, platform, departure, route, headsign = stop
    return {
        "service_date": service_date.isoformat(),
        "trip_id": trip_id,
        "stop_sequence": sequence,
        "stop_id": stop_id,
        "station": parent_id or stop_id,
        "platform": platform,
        "route": route or "",
        "headsign": headsign or "",
        "scheduled": service_start + departure_seconds(departure),
    }


def match_departures(connection, feed, *, nsw_trains=False):
    if not feed.IsInitialized() or not feed.header.HasField("timestamp"):
        raise ValueError("The trip update feed is missing a valid header timestamp.")
    if feed.header.incrementality != feed.header.FULL_DATASET:
        raise ValueError("Expected a full trip update snapshot.")

    feed_date = datetime.fromtimestamp(feed.header.timestamp, SYDNEY).date()
    calendar_exceptions = connection.execute("""
        SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'calendar_dates'
    """).fetchone() is not None
    departures = {}
    cancellations = {}
    cancelled_trips = set()
    counts = Counter()
    for entity in feed.entity:
        if entity.is_deleted or not entity.HasField("trip_update"):
            continue
        update = entity.trip_update
        trip = update.trip
        counts["trip_updates"] += 1
        if trip.schedule_relationship not in (trip.SCHEDULED, trip.CANCELED) or not trip.trip_id:
            counts["unsupported_trips"] += 1
            continue
        if trip.start_date:
            service_date = datetime.strptime(trip.start_date, "%Y%m%d").date()
            scheduled_stops = scheduled_stops_for_date(
                connection, trip.trip_id, service_date, calendar_exceptions
            )
        else:
            service_date = feed_date
            scheduled_stops = scheduled_stops_for_date(
                connection, trip.trip_id, service_date, calendar_exceptions
            )
            previous_date = feed_date - timedelta(days=1)
            previous_stops = scheduled_stops_for_date(
                connection, trip.trip_id, previous_date, calendar_exceptions
            )
            previous_start = service_start_timestamp(previous_date)
            # Yesterday is plausible while this trip still has a scheduled overnight departure.
            overnight_match = any(
                row[4]
                and departure_seconds(row[4]) >= 86400
                and previous_start + departure_seconds(row[4]) >= feed.header.timestamp
                for row in previous_stops
            )
            if overnight_match:
                if scheduled_stops:
                    counts["ambiguous_service_dates"] += 1
                    continue
                service_date = previous_date
                scheduled_stops = previous_stops
            if scheduled_stops:
                counts["inferred_service_dates"] += 1
        if not scheduled_stops:
            counts["trips_without_eligible_schedule"] += 1
            continue

        service_start = service_start_timestamp(service_date)
        if trip.schedule_relationship == trip.CANCELED:
            cancelled_trips.add((service_date, trip.trip_id))
            for scheduled_stop in scheduled_stops:
                if scheduled_stop[4]:
                    record = departure_record(scheduled_stop, trip.trip_id, service_date, service_start)
                    cancellations[(service_date, trip.trip_id, record["stop_sequence"])] = record
            continue

        for stop in update.stop_time_update:
            if stop.schedule_relationship != stop.SCHEDULED or not stop.HasField("departure"):
                continue
            event = stop.departure
            if not (event.HasField("time") or event.HasField("delay")):
                continue
            candidates = [
                row for row in scheduled_stops
                if (not stop.HasField("stop_sequence") or row[0] == stop.stop_sequence)
                and (not stop.stop_id or row[1] == stop.stop_id)
            ]
            has_stop_key = stop.HasField("stop_sequence") or bool(stop.stop_id)
            if not has_stop_key or len(candidates) != 1 or not candidates[0][4]:
                counts["unmatched_departures"] += 1
                continue
            record = departure_record(candidates[0], trip.trip_id, service_date, service_start)
            scheduled = record["scheduled"]
            estimated = event.time if event.HasField("time") else scheduled + event.delay
            if nsw_trains and not event.HasField("time"):
                # An overdue delay-only record cannot establish an upcoming or past departure.
                if min(scheduled, estimated) < feed.header.timestamp:
                    continue
            record.update(estimated=estimated, delay_seconds=estimated - scheduled)
            if nsw_trains and event.HasField("time") and event.HasField("delay"):
                record["feed_delay_seconds"] = event.delay
            departures[(service_date, trip.trip_id, record["stop_sequence"])] = record

    records = sorted(
        (row for key, row in departures.items() if key[:2] not in cancelled_trips),
        key=lambda row: row["estimated"],
    )
    counts["matched_cancelled_trips"] = len(cancelled_trips)
    return {
        "timestamp": feed.header.timestamp,
        "departures": records,
        "cancellations": list(cancellations.values()),
    }, counts


def save_history(path, snapshot):
    with closing(sqlite3.connect(path)) as connection, connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS departure_estimates (
                feed_timestamp INTEGER NOT NULL,
                service_date TEXT NOT NULL,
                trip_id TEXT NOT NULL,
                stop_sequence INTEGER NOT NULL,
                stop_id TEXT NOT NULL,
                station_id TEXT NOT NULL,
                scheduled_departure INTEGER NOT NULL,
                estimated_departure INTEGER NOT NULL,
                delay_seconds INTEGER NOT NULL,
                PRIMARY KEY (feed_timestamp, service_date, trip_id, stop_sequence)
            )
        """)
        result = connection.executemany(
            """
            INSERT INTO departure_estimates (
                feed_timestamp, service_date, trip_id, stop_sequence, stop_id,
                station_id, scheduled_departure, estimated_departure, delay_seconds
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (feed_timestamp, service_date, trip_id, stop_sequence) DO NOTHING
            """,
            (
                (
                    snapshot["timestamp"], row["service_date"], row["trip_id"],
                    row["stop_sequence"], row["stop_id"], row["station"],
                    row["scheduled"], row["estimated"], row["delay_seconds"],
                )
                for row in snapshot["departures"]
            ),
        )
        return result.rowcount


def archive_raw_snapshot(directory, timestamp, payload):
    stamp = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    fingerprint = sha256(payload).hexdigest()[:16]
    destination = directory / f"{stamp}-{fingerprint}.pb"
    directory.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        with TemporaryDirectory(dir=directory) as temporary_directory:
            candidate = Path(temporary_directory) / destination.name
            candidate.write_bytes(payload)
            candidate.replace(destination)
    return destination


def import_network(*, network, snapshot_file, token):
    source = NETWORKS[network]
    destination = source.snapshot
    nsw_trains = network == "nsw"
    try:
        from google.protobuf.message import DecodeError
        from google.transit.gtfs_realtime_pb2 import FeedMessage
    except ImportError:
        raise ValueError("Install the real-time decoder with python -m pip install -r requirements.txt.") from None

    if snapshot_file is not None:
        payload = snapshot_file.read_bytes()
    else:
        request = Request(source.trip_updates_url, headers={"Authorization": f"apikey {token}"})
        with urlopen(request, timeout=30) as response:
            payload = response.read()

    try:
        feed = FeedMessage.FromString(payload)
    except DecodeError:
        raise ValueError("The response is not a valid GTFS-Realtime snapshot.") from None
    if network == "sydney" and feed.IsInitialized() and feed.header.HasField("timestamp"):
        raw_path = archive_raw_snapshot(RAW_SNAPSHOTS, feed.header.timestamp, payload)
        raw_reference = str(raw_path.relative_to(ROOT))
        print(f"Archived raw Sydney Trains snapshot at {raw_reference}.")
    else:
        raw_reference = None
    with closing(sqlite3.connect(f"{source.database.as_uri()}?mode=ro", uri=True)) as connection:
        with connection:
            connection.execute("BEGIN")
            snapshot, counts = match_departures(connection, feed, nsw_trains=nsw_trains)
            if nsw_trains:
                added_to_history = save_nsw_observations(HISTORY, connection, snapshot)

    if raw_reference is not None:
        snapshot["raw_file"] = raw_reference

    with TemporaryDirectory(dir=destination.parent) as directory:
        candidate = Path(directory) / destination.name
        candidate.write_text(json.dumps(snapshot), encoding="utf-8")
        if network == "sydney":
            added_to_history = save_history(HISTORY, snapshot)
        candidate.replace(destination)

    timestamp = datetime.fromtimestamp(snapshot["timestamp"], timezone.utc).isoformat()
    print(f"Feed timestamp {timestamp}")
    print(f"Trip updates: {counts['trip_updates']:,}")
    print(f"Unsupported or incomplete trips: {counts['unsupported_trips']:,}")
    print(f"Trips without an eligible timetable match: {counts['trips_without_eligible_schedule']:,}")
    print(f"Trips with inferred service dates: {counts['inferred_service_dates']:,}")
    print(f"Trips skipped due to ambiguous service dates: {counts['ambiguous_service_dates']:,}")
    print(f"Unmatched departure estimates: {counts['unmatched_departures']:,}")
    print(f"Matched cancelled trips: {counts['matched_cancelled_trips']:,}")
    if nsw_trains:
        print(f"Saved {len(snapshot['departures']):,} matched NSW TrainLink departure records.")
        print(f"Added {added_to_history:,} NSW TrainLink departure observations to {HISTORY.name}.")
    elif network == "sydney":
        print(f"Saved {len(snapshot['departures']):,} matched departure estimates.")
        print(f"Added {added_to_history:,} new estimates to {HISTORY.name}.")
    else:
        print(f"Saved {len(snapshot['departures']):,} matched Sydney Metro departure estimates.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--file", type=Path, help="Decode an existing .pb snapshot.")
    networks = parser.add_mutually_exclusive_group()
    networks.add_argument("--nsw-trains", action="store_true", help="Import the NSW TrainLink feed.")
    networks.add_argument("--metro", action="store_true", help="Import the Sydney Metro feed.")
    networks.add_argument("--both", action="store_true", help="Fetch Sydney Trains and NSW TrainLink.")
    networks.add_argument("--all", action="store_true", help="Fetch all three networks.")
    args = parser.parse_args()
    if (args.both or args.all) and args.file:
        parser.error("--file requires selecting a single network.")

    token = os.environ.get("TFNSW_API_KEY", "").strip()
    if not args.file and not token:
        raise SystemExit("Set TFNSW_API_KEY or pass a downloaded snapshot with --file.")

    if args.all:
        selected = tuple(NETWORKS)
    elif args.both:
        selected = ("sydney", "nsw")
    elif args.metro:
        selected = ("metro",)
    elif args.nsw_trains:
        selected = ("nsw",)
    else:
        selected = ("sydney",)
    failed = False
    for network in selected:
        name = NETWORKS[network].name
        print(f"Importing {name}…", flush=True)
        try:
            import_network(network=network, snapshot_file=args.file, token=token)
        except HTTPError as error:
            print(f"{name} import failed: HTTP {error.code}.", file=sys.stderr)
            failed = True
        except (URLError, OSError, sqlite3.Error, ValueError) as error:
            print(f"{name} import failed: {error}", file=sys.stderr)
            failed = True
        else:
            print(f"{name} import succeeded.")

    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
