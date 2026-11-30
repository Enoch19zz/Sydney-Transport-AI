import csv
import sqlite3
from contextlib import closing
from io import TextIOWrapper
from zipfile import ZipFile


def main():
    with (
        ZipFile("/tmp/sydneytrains-gtfs.zip") as archive,
        closing(sqlite3.connect("transport.sqlite3")) as connection,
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

        for table in ("stops", "routes", "trips", "stop_times"):
            (count,) = connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()
            print(f"{table}: {count:,} rows")


if __name__ == "__main__":
    main()
