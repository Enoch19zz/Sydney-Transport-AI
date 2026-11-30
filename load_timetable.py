import argparse
import csv
import sqlite3
from contextlib import closing
from io import TextIOWrapper
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import BadZipFile, ZipFile


TIMETABLE_PATH = Path("/tmp/sydneytrains-gtfs.zip")
DATABASE_PATH = Path("transport.sqlite3")
TABLES = ("stops", "routes", "trips", "stop_times")


def load_timetable(timetable_path, database_path):
    with (
        ZipFile(timetable_path) as archive,
        closing(sqlite3.connect(database_path)) as connection,
    ):
        connection.execute("PRAGMA foreign_keys = ON")
        with connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""
                CREATE TABLE IF NOT EXISTS stops (
                    stop_id TEXT PRIMARY KEY NOT NULL,
                    stop_name TEXT,
                    location_type INTEGER,
                    parent_station TEXT REFERENCES stops(stop_id)
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS routes (
                    route_id TEXT PRIMARY KEY NOT NULL,
                    route_short_name TEXT,
                    route_long_name TEXT,
                    route_type INTEGER NOT NULL
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS trips (
                    trip_id TEXT PRIMARY KEY NOT NULL,
                    route_id TEXT NOT NULL REFERENCES routes(route_id),
                    service_id TEXT NOT NULL,
                    trip_headsign TEXT
                )
            """)
            connection.execute("""
                CREATE TABLE IF NOT EXISTS stop_times (
                    trip_id TEXT NOT NULL REFERENCES trips(trip_id),
                    stop_sequence INTEGER NOT NULL,
                    stop_id TEXT NOT NULL REFERENCES stops(stop_id),
                    arrival_time TEXT,
                    departure_time TEXT,
                    PRIMARY KEY (trip_id, stop_sequence)
                )
            """)
            if not connection.execute("SELECT 1 FROM stops LIMIT 1").fetchone():
                with TextIOWrapper(
                    archive.open("stops.txt"), encoding="utf-8-sig", newline=""
                ) as source:
                    stop_rows = [
                        (
                            row["stop_id"],
                            row["stop_name"],
                            int(row["location_type"].strip() or "0"),
                            row["parent_station"].strip() or None,
                        )
                        for row in csv.DictReader(source)
                    ]

                # Insert stations before the platforms that reference them.
                stop_rows.sort(key=lambda stop: stop[3] is not None)
                connection.executemany(
                    """
                    INSERT INTO stops (stop_id, stop_name, location_type, parent_station)
                    VALUES (?, ?, ?, ?)
                    """,
                    stop_rows,
                )

            for table, insert, columns in (
                (
                    "routes",
                    "INSERT INTO routes VALUES (?, ?, ?, ?)",
                    ("route_id", "route_short_name", "route_long_name", "route_type"),
                ),
                (
                    "trips",
                    "INSERT INTO trips VALUES (?, ?, ?, ?)",
                    ("trip_id", "route_id", "service_id", "trip_headsign"),
                ),
                (
                    "stop_times",
                    "INSERT INTO stop_times VALUES (?, ?, ?, ?, ?)",
                    ("trip_id", "stop_sequence", "stop_id", "arrival_time", "departure_time"),
                ),
            ):
                if connection.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
                    continue
                with TextIOWrapper(
                    archive.open(f"{table}.txt"), encoding="utf-8-sig", newline=""
                ) as source:
                    connection.executemany(
                        insert,
                        (
                            tuple(row[column] or None for column in columns)
                            for row in csv.DictReader(source)
                        ),
                    )

            connection.execute(
                "CREATE INDEX IF NOT EXISTS stop_times_by_stop ON stop_times(stop_id)"
            )

        return {
            table: connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in TABLES
        }


def refresh_timetable(timetable_path, database_path):
    with TemporaryDirectory(dir=database_path.parent) as temporary_directory:
        candidate = Path(temporary_directory) / database_path.name
        counts = load_timetable(timetable_path, candidate)
        for table, count in counts.items():
            if count == 0:
                raise ValueError(f"The new {table} table is empty.")

        with closing(sqlite3.connect(candidate)) as connection:
            violation = connection.execute("PRAGMA foreign_key_check").fetchone()
            if violation is not None:
                raise ValueError(f"Foreign key violation in the new {violation[0]} table.")

        for suffix in ("-journal", "-wal", "-shm"):
            if database_path.with_name(database_path.name + suffix).exists():
                raise ValueError("SQLite journal files are present. Close database writers and retry.")

        candidate.replace(database_path)
    return counts


def main():
    parser = argparse.ArgumentParser(description="Load the Sydney Trains timetable into SQLite.")
    parser.add_argument("--refresh", action="store_true", help="Rebuild and replace the database.")
    arguments = parser.parse_args()

    if arguments.refresh:
        try:
            counts = refresh_timetable(TIMETABLE_PATH, DATABASE_PATH)
        except (BadZipFile, KeyError, OSError, ValueError, sqlite3.Error) as error:
            raise SystemExit(f"Timetable refresh failed: {error}") from None
        print(f"Refreshed {DATABASE_PATH}")
    else:
        counts = load_timetable(TIMETABLE_PATH, DATABASE_PATH)

    for table, count in counts.items():
        print(f"{table}: {count:,} rows")


if __name__ == "__main__":
    main()
