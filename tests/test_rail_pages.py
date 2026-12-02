import json
import sqlite3
import unittest
from contextlib import closing, redirect_stdout
from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit
from zipfile import ZipFile

from google.transit.gtfs_realtime_pb2 import FeedMessage

from dashboard import dashboard_data, grouped_departures, realtime_panel, render_dashboard, render_periods, station_reports
from etl.download import METRO_TIMETABLE_URL, download_timetable
from etl.load import refresh_timetable
from etl.realtime import NETWORKS, import_network
from web.services import planner_journeys, trip_planner_departures


class RailPagesTest(unittest.TestCase):
    def test_each_platform_is_limited_to_five_departures(self):
        rows = [
            {"scheduled": 1796158800 + index, "headsign": f"Trip {index:02d}",
             "platform": f"Central Station Platform {platform}", "route": "T1",
             "status": "No live estimate"}
            for platform in (12, 3)
            for index in range(platform * 10, platform * 10 + 7)
        ]
        result = grouped_departures(rows, "Estimated departure")
        self.assertLess(result.index("Platform 3"), result.index("Platform 12"))
        self.assertEqual(result.count("No live estimate"), 10)
        self.assertNotIn("Trip 35", result)
        self.assertNotIn("Trip 125", result)

    def test_quietest_hour_uses_only_hours_with_service(self):
        result = render_periods({4: 0, 7: 14, 13: 2})
        self.assertIn("07:00–08:00", result)
        self.assertIn("13:00–14:00", result)
        self.assertNotIn("04:00–05:00", result)

    def test_trip_planner_keeps_station_timing_and_skips_cancelled_option(self):
        origin = {"name": "Central", "departureTimePlanned": "2026-12-01T23:00:00Z"}
        destination = {"name": "Strathfield", "arrivalTimePlanned": "2026-12-01T23:15:00Z",
                       "arrivalTimeEstimated": "2026-12-01T23:16:00Z"}
        leg = {"origin": origin, "destination": destination,
               "transportation": {"number": "T9 Northern Line", "name": "Northern Line"},
               "stopSequence": [origin, destination]}
        result = planner_journeys({
            "journeys": [{"legs": [{**leg, "isCancelled": True}]}, {"legs": [leg]}]
        })
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["arrival"], "2026-12-01T23:16:00Z")
        self.assertEqual([stop["status"] for stop in result[0]["legs"][0]["stops"]],
                         ["Scheduled", "1 min late"])

    def test_departure_board_fills_only_unambiguous_gaps_in_gtfs(self):
        now = datetime.fromisoformat("2026-12-02T09:36:10+11:00")
        planned = datetime.fromisoformat("2026-12-01T22:39:01Z")
        schedule = [
            {"scheduled": int(planned.timestamp()), "service_date": "2026-12-02", "trip_id": trip_id,
             "stop_id": "2000338", "stop_sequence": 1, "platform": "Central Station Platform 18",
             "headsign": trip_id, "route": "T9"}
            for trip_id in ("GTFS estimate", "GTFS cancellation", "Fallback", "Other platform", "Conflicting estimates")
        ]
        snapshot = {
            "timestamp": int(now.timestamp()) - 300,
            "departures": [{**schedule[0], "estimated": int(planned.timestamp()) + 120, "delay_seconds": 120}],
            "cancellations": [schedule[1]],
        }
        events = [
            {"location": {"id": "2000339" if row["trip_id"] == "Other platform" else row["stop_id"]},
             "properties": {"RealtimeTripId": row["trip_id"]},
             "departureTimePlanned": "2026-12-01T22:39:00Z",
             "departureTimeEstimated": "2026-12-01T22:40:00Z"}
            for row in schedule
        ]
        events.append({**events[-1], "departureTimeEstimated": "2026-12-01T22:41:00Z"})

        with (patch("dashboard.datetime", wraps=datetime) as clock,
              patch("dashboard.read_snapshot", return_value=snapshot),
              patch("dashboard.trip_planner_departures", return_value=events) as monitor):
            clock.now.return_value = now
            html = realtime_panel(schedule, station_id="200060")

        monitor.assert_called_once_with("200060", int(now.timestamp()) // 60 * 60)
        self.assertEqual(html.count('<small class="estimate-source">Trip Planner</small>'), 1)
        self.assertIn("2 min late", html)
        self.assertIn("On time", html)
        self.assertIn("<td></td><td></td><td><strong>Cancelled</strong></td>", html)
        self.assertEqual(html.count("No live estimate"), 2)

    def test_departure_monitor_uses_sydney_time_and_handles_timeout(self):
        when = int(datetime.fromisoformat("2026-12-01T22:36:00Z").timestamp())
        events = [{"departureTimeEstimated": "2026-12-01T22:40:24Z"}]
        trip_planner_departures.cache_clear()
        self.addCleanup(trip_planner_departures.cache_clear)
        with (patch.dict("os.environ", {"TFNSW_API_KEY": "test-key"}),
              patch("web.services.urlopen") as urlopen):
            urlopen.side_effect = [BytesIO(json.dumps({"stopEvents": events}).encode()), TimeoutError()]
            self.assertEqual(trip_planner_departures("200060", when), tuple(events))
            self.assertEqual(trip_planner_departures("200060", when), tuple(events))
            request = urlopen.call_args.args[0]
            endpoint = urlsplit(request.full_url)
            parameters = parse_qs(endpoint.query)
            self.assertEqual(endpoint.path, "/v1/tp/departure_mon")
            self.assertEqual(parameters["name_dm"], ["200060"])
            self.assertEqual(parameters["itdDate"], ["20261202"])
            self.assertEqual(parameters["itdTime"], ["0936"])
            self.assertEqual(request.get_header("Authorization"), "apikey test-key")
            self.assertEqual(trip_planner_departures("200060", when + 60), ())
            self.assertEqual(urlopen.call_count, 2)

    def test_metro_timetable_and_realtime_feed_drive_the_departure_board(self):
        now = datetime.fromisoformat("2026-12-02T08:00:00+11:00")
        archive = BytesIO()
        with ZipFile(archive, "w") as timetable:
            timetable.writestr("stops.txt", "stop_id,stop_name,location_type,parent_station\n"
                               "central,Central Station,1,\ncentral-1,Central Station Platform 1,0,central\n"
                               "castle-hill,Castle Hill Station,0,\n")
            timetable.writestr("routes.txt", "route_id,route_short_name,route_long_name,route_type\n"
                               "metro,M1,Metro North West and Bankstown Line,401\n")
            timetable.writestr("calendar.txt", "service_id,monday,tuesday,wednesday,thursday,friday,"
                               "saturday,sunday,start_date,end_date\nweekday,1,1,1,1,1,0,0,20261201,20261231\n")
            timetable.writestr("trips.txt", "trip_id,route_id,service_id,trip_headsign\n"
                               "estimated,metro,weekday,Tallawong\ncancelled,metro,weekday,Tallawong\n")
            timetable.writestr("stop_times.txt", "trip_id,stop_sequence,stop_id,arrival_time,departure_time\n"
                               "estimated,1,central-1,08:05:00,08:05:00\n"
                               "estimated,2,castle-hill,08:37:00,08:37:00\n"
                               "cancelled,1,central-1,08:10:00,08:10:00\n"
                               "cancelled,2,castle-hill,08:42:00,08:42:00\n")

        feed = FeedMessage()
        feed.header.gtfs_realtime_version = "2.0"
        feed.header.timestamp = int(now.timestamp())
        live = feed.entity.add(id="estimated").trip_update
        live.trip.trip_id = "estimated"
        live.trip.start_date = "20261202"
        live.stop_time_update.add(stop_sequence=1, stop_id="central-1").departure.delay = 75
        cancelled = feed.entity.add(id="cancelled").trip_update.trip
        cancelled.trip_id = "cancelled"
        cancelled.start_date = "20261202"
        cancelled.schedule_relationship = cancelled.CANCELED

        with TemporaryDirectory() as temp:
            path = Path(temp)
            metro = NETWORKS["metro"]._replace(database=path / "metro.sqlite3", snapshot=path / "metro_realtime.json")
            timetable_path = path / "metro.zip"
            with patch("etl.download.urlopen", return_value=BytesIO(archive.getvalue())) as download:
                download_timetable("test-token", timetable_path, url=METRO_TIMETABLE_URL)
            self.assertEqual(urlsplit(download.call_args.args[0].full_url).path, "/v2/gtfs/schedule/metro")
            self.assertEqual(refresh_timetable(timetable_path, metro.database)["trips"], 2)

            with (patch.dict(NETWORKS, metro=metro),
                  patch("etl.realtime.urlopen", return_value=BytesIO(feed.SerializeToString())) as fetch,
                  patch("etl.realtime.HISTORY", path / "history.sqlite3"),
                  patch("dashboard.datetime", wraps=datetime) as clock,
                  redirect_stdout(StringIO())):
                clock.now.return_value = now
                import_network(network="metro", snapshot_file=None, token="test-token")
                self.assertEqual(urlsplit(fetch.call_args.args[0].full_url).path, "/v2/gtfs/realtime/metro")
                with closing(sqlite3.connect(metro.database)) as connection:
                    data = dashboard_data(connection, {}, "metro")
                    reports = station_reports(connection, "metro")

                page = render_dashboard(data)
                self.assertIn('value="metro" aria-pressed="true">Sydney Metro', page)
                self.assertIn("GTFS feed timestamp", page)
                self.assertIn("1 min late", page)
                self.assertIn("<strong>Cancelled</strong>", page)
                central = next(station for station in reports["stations"] if station["id"] == "central")
                self.assertEqual((central["estimates"], central["cancelled"]), (1, 1))
                self.assertFalse((path / "history.sqlite3").exists())
