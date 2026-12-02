"""Store candidate NSW TrainLink passenger departure labels."""

import sqlite3
from contextlib import closing


def save_nsw_observations(history_path, timetable, snapshot):
    stamp = snapshot["timestamp"]
    candidates = []
    for row in snapshot["departures"]:
        raw_delay = row.get("feed_delay_seconds")
        delay = row["delay_seconds"]
        if raw_delay is None or max(row["scheduled"], row["estimated"]) >= stamp:
            continue
        if raw_delay != delay and not (raw_delay == 0 and delay < 0):
            continue

        route = timetable.execute("""
            SELECT t.route_id
            FROM stop_times AS st
            JOIN trips AS t ON t.trip_id = st.trip_id
            JOIN routes AS r ON r.route_id = t.route_id
            WHERE st.trip_id = ? AND st.stop_sequence = ? AND st.stop_id = ?
              AND (r.route_type = 2 OR r.route_type BETWEEN 100 AND 199)
              AND st.pickup_type <> 1
              AND COALESCE(LOWER(TRIM(t.trip_headsign)), '') <> 'empty train'
              AND EXISTS (
                  SELECT 1 FROM stop_times AS onward
                  WHERE onward.trip_id = st.trip_id AND onward.stop_sequence > st.stop_sequence
              )
        """, (row["trip_id"], row["stop_sequence"], row["stop_id"])).fetchone()
        if route:
            candidates.append((
                row["service_date"], row["trip_id"], row["stop_sequence"], row["stop_id"],
                row["station"], route[0], row["scheduled"], row["estimated"], raw_delay, stamp,
            ))

    with closing(sqlite3.connect(history_path)) as history, history:
        history.execute("""
            CREATE TABLE IF NOT EXISTS nsw_departure_observations (
                service_date TEXT NOT NULL,
                trip_id TEXT NOT NULL,
                stop_sequence INTEGER NOT NULL,
                stop_id TEXT NOT NULL,
                station_id TEXT NOT NULL,
                route_id TEXT NOT NULL,
                scheduled_departure INTEGER NOT NULL,
                reported_departure INTEGER NOT NULL,
                feed_delay_seconds INTEGER NOT NULL,
                feed_timestamp INTEGER NOT NULL,
                PRIMARY KEY (
                    service_date, trip_id, stop_sequence, stop_id,
                    scheduled_departure, reported_departure, feed_delay_seconds
                )
            )
        """)
        history.execute("""
            CREATE VIEW IF NOT EXISTS nsw_departure_labels AS
            SELECT *,
                   reported_departure - scheduled_departure AS delay_seconds,
                   reported_departure - scheduled_departure >= 60 AS late_at_least_one_minute
            FROM nsw_departure_observations
            GROUP BY service_date, trip_id, stop_sequence
            HAVING COUNT(*) = 1
        """)
        result = history.executemany("""
            INSERT INTO nsw_departure_observations VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT DO NOTHING
        """, candidates)
        return result.rowcount
