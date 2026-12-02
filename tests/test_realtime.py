import io
import sqlite3
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import call, patch
from urllib.error import HTTPError

from google.transit.gtfs_realtime_pb2 import FeedMessage

from dashboard import departure_table
from etl import realtime
from etl.labels import save_nsw_observations
from etl.realtime import SYDNEY, match_departures, save_history


class RealtimeServiceDateTest(unittest.TestCase):
    def setUp(self):
        self.database = sqlite3.connect(":memory:")
        self.addCleanup(self.database.close)
        self.database.executescript("""
            CREATE TABLE stops (stop_id, parent_station, stop_name);
            CREATE TABLE routes (route_id, route_short_name);
            CREATE TABLE trips (trip_id, route_id, service_id, trip_headsign);
            CREATE TABLE stop_times (trip_id, stop_sequence, stop_id, departure_time);
            CREATE TABLE calendar (
                service_id, start_date, end_date,
                monday, tuesday, wednesday, thursday, friday, saturday, sunday
            );
            INSERT INTO stops VALUES ('platform', 'station', 'Platform 1');
            INSERT INTO routes VALUES ('route', 'T8');
            INSERT INTO trips VALUES ('trip', 'route', 'service', 'City');
            INSERT INTO stop_times VALUES ('trip', 1, 'platform', '08:15:00');
            INSERT INTO calendar VALUES ('service', '20261130', '20261201', 1, 1, 0, 0, 0, 0, 0);
        """)
        self.feed = FeedMessage()
        self.feed.header.gtfs_realtime_version = "2.0"
        self.update = self.feed.entity.add(id="example").trip_update
        self.update.trip.trip_id = "trip"
        self.update.stop_time_update.add(stop_sequence=1, stop_id="platform").departure.delay = 120

    def import_at(self, hour, minute=0):
        self.feed.header.timestamp = int(datetime(2026, 12, 1, hour, minute, tzinfo=SYDNEY).timestamp())
        return match_departures(self.database, self.feed)

    def test_missing_date_uses_sydney_feed_date_and_calendar(self):
        snapshot, counts = self.import_at(8)
        self.assertEqual(counts["inferred_service_dates"], 1)
        self.assertEqual(snapshot["departures"][0]["service_date"], "2026-12-01")
        self.assertEqual(snapshot["departures"][0]["delay_seconds"], 120)

    def test_previous_service_date_can_have_departures_after_midnight(self):
        self.database.execute("UPDATE calendar SET tuesday = 0")
        self.database.execute("UPDATE stop_times SET departure_time = '24:45:00'")
        snapshot, counts = self.import_at(0, 30)

        self.assertEqual(counts["inferred_service_dates"], 1)
        record = snapshot["departures"][0]
        self.assertEqual(record["service_date"], "2026-11-30")
        scheduled = datetime.fromtimestamp(record["scheduled"], SYDNEY)
        self.assertEqual(scheduled.isoformat(), "2026-12-01T00:45:00+11:00")

    def test_overlapping_service_dates_are_skipped_without_an_explicit_date(self):
        self.database.execute("UPDATE stop_times SET departure_time = '24:45:00'")
        snapshot, counts = self.import_at(0, 30)
        self.assertEqual(counts["ambiguous_service_dates"], 1)
        self.assertEqual(snapshot["departures"], [])

        self.update.trip.start_date = "20261130"
        snapshot, counts = self.import_at(0, 30)
        self.assertEqual(counts["ambiguous_service_dates"], 0)
        self.assertEqual(snapshot["departures"][0]["service_date"], "2026-11-30")

    def test_history_keeps_changed_estimates_and_skips_repeat_imports(self):
        first, _ = self.import_at(8)
        self.update.stop_time_update[0].departure.delay = 300
        second, _ = self.import_at(8, 5)

        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            self.assertEqual(save_history(path, first), 1)
            self.assertEqual(save_history(path, second), 1)
            self.assertEqual(save_history(path, first), 0)
            with sqlite3.connect(path) as history:
                rows = history.execute("""
                    SELECT feed_timestamp, trip_id, stop_sequence, delay_seconds
                    FROM departure_estimates ORDER BY feed_timestamp
                """).fetchall()
            history.close()

        self.assertEqual(rows, [
            (first["timestamp"], "trip", 1, 120),
            (second["timestamp"], "trip", 1, 300),
        ])

    def test_nsw_past_departure_requires_reported_timestamp(self):
        future, _ = self.import_at(8)
        self.import_at(9)
        snapshot, _ = match_departures(self.database, self.feed, nsw_trains=True)
        self.assertEqual(snapshot["departures"], [])

        reported = future["departures"][0]["estimated"]
        self.update.stop_time_update[0].departure.time = reported
        snapshot, _ = match_departures(self.database, self.feed, nsw_trains=True)

        self.assertEqual(snapshot["departures"][0]["estimated"], reported)

    def test_cancellation_without_stop_updates_overrides_estimate(self):
        cancelled = self.feed.entity.add(id="cancelled").trip_update.trip
        cancelled.trip_id = self.update.trip.trip_id
        cancelled.schedule_relationship = cancelled.CANCELED

        snapshot, counts = self.import_at(8)

        self.assertEqual(counts["matched_cancelled_trips"], 1)
        self.assertEqual(snapshot["departures"], [])
        self.assertEqual(len(snapshot["cancellations"]), 1)
        self.assertEqual(snapshot["cancellations"][0]["service_date"], "2026-12-01")
        html = departure_table(snapshot["cancellations"], "Estimated departure")
        self.assertIn("<td></td><td></td><td><strong>Cancelled</strong></td>", html)

    def test_nsw_labels_use_one_minute_threshold_and_exclude_conflicts(self):
        self.database.executescript("""
            ALTER TABLE routes ADD COLUMN route_type INTEGER DEFAULT 100;
            ALTER TABLE stop_times ADD COLUMN pickup_type INTEGER DEFAULT 0;
            INSERT INTO stop_times VALUES ('trip', 2, 'platform', '08:30:00', 0);
        """)
        proposed, _ = self.import_at(9)
        record = proposed["departures"][0]
        record.update(estimated=record["scheduled"] + 60, delay_seconds=60, feed_delay_seconds=60)
        with TemporaryDirectory() as directory:
            path = Path(directory) / "history.sqlite3"
            self.assertEqual(save_nsw_observations(path, self.database, proposed), 1)
            self.assertEqual(save_nsw_observations(path, self.database, proposed), 0)
            with sqlite3.connect(path) as history:
                self.assertEqual(history.execute(
                    "SELECT late_at_least_one_minute FROM nsw_departure_labels"
                ).fetchall(), [(1,)])
                record.update(estimated=record["scheduled"] + 59, delay_seconds=59, feed_delay_seconds=59)
                self.assertEqual(save_nsw_observations(path, self.database, proposed), 1)
                self.assertEqual(history.execute("SELECT * FROM nsw_departure_labels").fetchall(), [])
            history.close()


class RealtimeCommandTest(unittest.TestCase):
    def test_both_attempts_nsw_after_sydney_fails(self):
        error = HTTPError(realtime.TRIP_UPDATES_URL, 503, "Unavailable", {}, None)
        output = io.StringIO()
        errors = io.StringIO()
        with (
            patch("sys.argv", ["etl.realtime", "--both"]),
            patch.dict("os.environ", TFNSW_API_KEY="test-token"),
            patch.object(realtime, "import_network", side_effect=[error, None]) as importer,
            redirect_stdout(output),
            redirect_stderr(errors),
            self.assertRaises(SystemExit) as result,
        ):
            realtime.main()

        self.assertEqual(result.exception.code, 1)
        self.assertEqual(importer.call_args_list, [
            call(network="sydney", snapshot_file=None, token="test-token"),
            call(network="nsw", snapshot_file=None, token="test-token"),
        ])
        self.assertIn("Sydney Trains import failed: HTTP 503", errors.getvalue())
        self.assertIn("NSW TrainLink import succeeded", output.getvalue())
