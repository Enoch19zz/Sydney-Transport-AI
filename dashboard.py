"""Local dashboard for Sydney Trains, NSW TrainLink, and Sydney Metro."""

import json
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zipfile import BadZipFile

from etl.realtime import (
    NETWORKS, SYDNEY, WEEKDAYS, departure_record, service_start_timestamp,
)

from web.pages import render_directions, render_home, render_map, render_stations, shell
from web.services import geometry, plan_journey, trip_planner_departures, vehicle_positions


ROOT = Path(__file__).resolve().parent
STATIC_ROOT = ROOT / "web" / "static"
STATIC_ASSETS = {
    "/dashboard.js": ("js/dashboard.js", "text/javascript; charset=utf-8"),
    "/rail_tools.js": ("js/rail_tools.js", "text/javascript; charset=utf-8"),
    "/rail_map.js": ("js/rail_map.js", "text/javascript; charset=utf-8"),
    "/dashboard.css": ("css/dashboard.css", "text/css; charset=utf-8"),
    "/rail-hero.jpg": ("images/rail-hero.jpg", "image/jpeg"),
}
PASSENGER_HEADSIGN = "COALESCE(NULLIF(TRIM(st.stop_headsign), ''), t.trip_headsign, '')"
BOARDABLE_DEPARTURE = f"""
    st.pickup_type <> 1
    AND LOWER({PASSENGER_HEADSIGN}) <> 'empty train'
    AND r.route_id NOT IN ('RTTA_DEF', 'RTTA_REV')
    AND EXISTS (
        SELECT 1 FROM stop_times AS onward
        WHERE onward.trip_id = st.trip_id AND onward.stop_sequence > st.stop_sequence
    )
"""

def scheduled_departures(connection, station_id, service_date, has_exceptions):
    weekday = WEEKDAYS[service_date.weekday()]
    exceptions = (
        "SELECT service_id, exception_type FROM calendar_dates WHERE date = :service_day"
        if has_exceptions else "SELECT NULL AS service_id, NULL AS exception_type WHERE 0"
    )
    rows = connection.execute(
        f"""
        WITH exceptions AS ({exceptions})
        SELECT st.trip_id, st.stop_sequence, st.stop_id, platform.parent_station,
               platform.stop_name, st.departure_time, r.route_short_name, {PASSENGER_HEADSIGN}
        FROM stops AS platform
        JOIN stop_times AS st ON st.stop_id = platform.stop_id
        JOIN trips AS t ON t.trip_id = st.trip_id
        JOIN routes AS r ON r.route_id = t.route_id
        JOIN calendar AS c ON c.service_id = t.service_id
        LEFT JOIN exceptions AS e ON e.service_id = t.service_id
        WHERE (platform.parent_station = :station OR platform.stop_id = :station)
          AND COALESCE(e.exception_type = 1,
              :service_day BETWEEN c.start_date AND c.end_date AND c.{weekday} = 1)
          AND st.departure_time IS NOT NULL
          AND {BOARDABLE_DEPARTURE}
        """,
        {"station": station_id, "service_day": service_date.strftime("%Y%m%d")},
    )
    service_start = service_start_timestamp(service_date)
    return [departure_record(stop, trip_id, service_date, service_start) for trip_id, *stop in rows]


def departure_table(departures, time_heading, *, show_platform=True):
    rows = []
    has_status = any("estimated" not in row for row in departures)
    status_heading = '<th scope="col">Status</th>' if has_status else ""
    platform_heading = '<th scope="col">Platform</th>' if show_platform else ""
    for row in departures:
        scheduled = datetime.fromtimestamp(row["scheduled"], SYDNEY)
        estimate_cell = ""
        difference = ""
        status = ""
        if "estimated" in row:
            estimated = datetime.fromtimestamp(row["estimated"], SYDNEY)
            estimate_cell = f'<time datetime="{estimated.isoformat()}">{estimated:%H:%M}</time>'
            if source := row.get("estimate_source"):
                estimate_cell += f'<small class="estimate-source">{escape(source)}</small>'
            delay = row["delay_seconds"]
            minutes = abs(delay) // 60
            direction = "late" if delay > 0 else "early"
            label = f"{minutes} min {direction}" if minutes else "On time"
            tone = direction if minutes else "on-time"
            difference = f'<span class="punctuality punctuality--{tone}">{label}</span>'
        else:
            status = escape(row.get("status", "Cancelled"))
            if status == "Cancelled":
                status = "<strong>Cancelled</strong>"
            else:
                status = f'<span class="departure-state">{status}</span>'
        status_cell = f"<td>{status}</td>" if has_status else ""
        route = escape(row["route"] or "—")
        platform = escape(row["platform"])
        platform_label = escape(row["platform"].rsplit(" Platform ", 1)[-1])
        platform_cell = f'<td class="platform" title="{platform}">{platform_label}</td>' if show_platform else ""
        rows.append(
            f'<tr><th scope="row"><span class="service"><span class="service-line" data-line="{route}">'
            f'{route}</span><span>{escape(row["headsign"])}</span></span></th>'
            f'{platform_cell}'
            f'<td><time datetime="{scheduled.isoformat()}">{scheduled:%H:%M}</time></td>'
            f'<td>{estimate_cell}</td><td>{difference}</td>{status_cell}</tr>'
        )
    return (
        '<div class="table-scroll" tabindex="0" role="region" aria-label="Departures table">'
        '<table class="departure-table"><thead><tr>'
        f'<th scope="col">Service</th>{platform_heading}'
        f'<th scope="col">Scheduled</th><th scope="col">{time_heading}</th>'
        f'<th scope="col">Difference</th>{status_heading}</tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table></div>'
    )


def planner_estimates(schedule, events):
    scheduled_trips = defaultdict(list)
    for row in schedule:
        scheduled_trips[row["trip_id"], row["stop_id"]].append(row)
    estimates = defaultdict(set)
    for event in events:
        match event:
            case {
                "location": {"id": str(stop_id)}, "properties": {"RealtimeTripId": str(trip_id)},
                "departureTimePlanned": str(planned), "departureTimeEstimated": str(estimated),
            }:
                pass
            case _:
                continue
        status = event.get("realtimeStatus", [])
        if (
            event.get("isCancelled") is True or event.get("isCanceled") is True
            or (isinstance(status, list) and ("TRIP_CANCELLED" in status or "STOP_CANCELLED" in status))
        ):
            continue
        try:
            planned = datetime.fromisoformat(event.get("departureTimeBaseTimetable") or planned)
            estimated = datetime.fromisoformat(estimated)
        except (TypeError, ValueError):
            continue
        if planned.tzinfo is None or estimated.tzinfo is None:
            continue
        planned_timestamp = planned.timestamp()
        matches = [
            departure_key(row) for row in scheduled_trips.get((trip_id, stop_id), ())
            if abs(row["scheduled"] - planned_timestamp) < 60
        ]
        if len(matches) == 1:
            estimates[matches[0]].add(int(estimated.timestamp()))
    return {key: next(iter(times)) for key, times in estimates.items() if len(times) == 1}


def read_snapshot(network):
    try:
        return json.loads(NETWORKS[network].snapshot.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def realtime_panel(schedule, network="sydney", *, station_id=None):
    snapshot = read_snapshot(network)
    now = datetime.now(SYDNEY)
    now_timestamp = int(now.timestamp())
    timestamp = snapshot.get("timestamp")
    snapshot_cutoff = timestamp if timestamp is not None else now_timestamp
    cutoff = snapshot_cutoff
    if timestamp is None:
        summary = '<p class="feed-time">No real-time snapshot has been imported.</p>'
    else:
        captured = datetime.fromtimestamp(timestamp, SYDNEY)
        summary = (
            '<p class="feed-time">GTFS feed timestamp '
            f'<time datetime="{captured.isoformat()}">{captured:%d %b %Y, %H:%M:%S %Z}</time></p>'
        )

    estimates = {departure_key(row): row for row in snapshot.get("departures", [])}
    cancellations = {departure_key(row) for row in snapshot.get("cancellations", [])}
    today = now.date().isoformat()
    live_service = any(
        row["service_date"] == today or (row["service_date"] < today and row["scheduled"] >= now_timestamp)
        for row in schedule
    )
    fallback = {}
    if live_service:
        cutoff = max(cutoff, now_timestamp)
        if station_id and any(
            key not in estimates and key not in cancellations for key in map(departure_key, schedule)
        ):
            events = trip_planner_departures(station_id, now_timestamp // 60 * 60)
            fallback = planner_estimates(schedule, events)

    upcoming = []
    recent = []
    for scheduled in schedule:
        row = scheduled.copy()
        key = departure_key(row)
        estimate = estimates.get(key)
        planner_time = fallback.get(key)
        if key in cancellations:
            row["status"] = "Cancelled"
        elif estimate:
            row.update(estimated=estimate["estimated"], delay_seconds=estimate["delay_seconds"])
        elif planner_time is not None and planner_time >= cutoff:
            row.update(estimated=planner_time, delay_seconds=planner_time - row["scheduled"],
                       estimate_source="Trip Planner")
        else:
            row["status"] = "No live estimate"

        if row.get("estimated", row["scheduled"]) >= cutoff:
            upcoming.append(row)
        elif estimate and key not in cancellations and estimate["estimated"] < snapshot_cutoff:
            recent.append(row)

    upcoming.sort(key=lambda row: row.get("estimated", row["scheduled"]))
    upcoming_html = grouped_departures(upcoming, "Estimated departure") if upcoming else (
        '<p class="empty-state">No upcoming departures for this station and service date.</p>'
    )
    if network != "nsw":
        return summary + upcoming_html

    recent.sort(key=lambda row: row["estimated"], reverse=True)
    recent_html = (
        grouped_departures(recent, "Reported departure")
        if recent else '<p class="empty-state">No past departure timestamps reported for this station and service date.</p>'
    )
    upcoming_heading = "Upcoming departures" if live_service else "Upcoming departures at snapshot time"
    return (
        summary + f"<h3>{upcoming_heading}</h3>" + upcoming_html
        + "<h3>Recent departures reported by the feed</h3>" + recent_html
    )


def departure_key(row):
    return row["service_date"], row.get("trip_id"), row.get("stop_sequence"), row.get("stop_id"), row["scheduled"]


def grouped_departures(departures, time_heading):
    platforms = {}
    for row in departures:
        name = row["platform"]
        if name not in platforms:
            platforms[name] = []
        if len(platforms[name]) < 5:
            platforms[name].append(row)

    def platform_order(name):
        number = name.rpartition(" Platform ")[2]
        return (not number.isdigit(), int(number) if number.isdigit() else 0, name)

    sections = []
    for name in sorted(platforms, key=platform_order):
        platform, separator, number = name.rpartition(" Platform ")
        heading = f"Platform {number}" if separator and platform else name
        table = departure_table(platforms[name], time_heading, show_platform=False)
        sections.append(f'<section class="platform-group"><h4>{escape(heading)}</h4>{table}</section>')
    return "".join(sections)


def render_periods(counts):
    active = [(hour, count) for hour, count in counts.items() if count > 0]
    if not active:
        return '<p class="empty-state">No scheduled departures for this station and service date.</p>'

    def period_card(label, hour, count, tone):
        total = f"{count:,} scheduled departure{'s' if count != 1 else ''}"
        return (
            f'<div class="period-card period-card--{tone}"><h3>{label}</h3>'
            f'<p class="period-time">{hour % 24:02d}:00–{(hour + 1) % 24:02d}:00</p>'
            f'<p class="note">{total}{" · after midnight" if hour >= 24 else ""}</p></div>'
        )

    busy_hour, busy_count = max(active, key=lambda item: item[1])
    quiet_hour, quiet_count = min(active, key=lambda item: item[1])
    cards = period_card("Busiest hour", busy_hour, busy_count, "busy")
    if quiet_count != busy_count:
        cards += period_card("Quietest hour with service", quiet_hour, quiet_count, "quiet")
    else:
        cards = period_card("Hourly service", busy_hour, busy_count, "quiet")
        if len(active) > 1:
            cards += '<p class="note">All hours with service have the same departure count.</p>'
    return cards


def station_names(connection, network):
    return dict(connection.execute("""
        SELECT station.stop_id, station.stop_name
        FROM stops AS station
        WHERE (station.location_type = 1
               AND EXISTS (SELECT 1 FROM stops WHERE parent_station = station.stop_id))
           OR (? IN ('nsw', 'metro') AND station.parent_station IS NULL
               AND EXISTS (SELECT 1 FROM stop_times WHERE stop_id = station.stop_id))
        ORDER BY station.stop_name, station.stop_id
    """, (network,)))


def all_station_ids():
    stations = {}
    for network, source in NETWORKS.items():
        database = source.database
        if not database.is_file():
            continue
        with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as connection:
            for station_id, name in station_names(connection, network).items():
                stations.setdefault(name, station_id)
    return stations


def station_reports(connection, network):
    snapshot = read_snapshot(network)
    timestamp = snapshot.get("timestamp")
    estimates = Counter(
        row["station"] for row in snapshot.get("departures", [])
        if row["estimated"] >= timestamp
    ) if timestamp is not None else Counter()
    cancellations = Counter(
        row["station"] for row in snapshot.get("cancellations", [])
        if row["scheduled"] >= timestamp
    ) if timestamp is not None else Counter()
    return {
        "timestamp": timestamp,
        "stations": [
            {"id": station_id, "name": name,
             "estimates": estimates[station_id], "cancelled": cancellations[station_id]}
            for station_id, name in station_names(connection, network).items()
        ],
    }


def dashboard_data(connection, parameters, network="sydney", *, include_board=True):
    columns = {column[1] for column in connection.execute("PRAGMA table_info(stop_times)")}
    if not {"pickup_type", "stop_headsign"} <= columns:
        raise sqlite3.OperationalError("Timetable is missing passenger departure data.")
    stations = station_names(connection, network)
    start, end = connection.execute("SELECT MIN(start_date), MAX(end_date) FROM calendar").fetchone()
    has_exceptions = connection.execute("""
        SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'calendar_dates'
    """).fetchone() is not None
    if has_exceptions:
        first_extra, last_extra = connection.execute("""
            SELECT MIN(date), MAX(date) FROM calendar_dates WHERE exception_type = 1
        """).fetchone()
        if first_extra is not None:
            start = min(start or first_extra, first_extra)
            end = max(end or last_extra, last_extra)
    if not stations or start is None or end is None:
        raise sqlite3.OperationalError("Timetable database is empty.")
    first_date = datetime.strptime(start, "%Y%m%d").date()
    last_date = datetime.strptime(end, "%Y%m%d").date()
    default_station = next(
        (
            stop_id for stop_id, name in stations.items()
            if name == ("Campbelltown Station" if network == "nsw" else "Central Station")
        ),
        next(iter(stations)),
    )
    station_id = parameters.get("station", [default_station])[0]
    if "station_name" in parameters:
        entered_name = parameters["station_name"][0].strip().casefold()
        station_id = next(
            (stop_id for stop_id, name in stations.items() if name.casefold() == entered_name),
            None,
        )
    if station_id not in stations:
        raise ValueError("Choose a station from the list.")
    today = datetime.now(SYDNEY).date()
    default_date = today if first_date <= today <= last_date else first_date
    service_date = date.fromisoformat(parameters.get("date", [default_date.isoformat()])[0])
    if not first_date <= service_date <= last_date:
        raise ValueError(f"Choose a date from {first_date} to {last_date}.")

    schedule = scheduled_departures(connection, station_id, service_date, has_exceptions)
    service_start = service_start_timestamp(service_date)
    hourly_counts = Counter((row["scheduled"] - service_start) // 3600 for row in schedule)
    counts = dict(sorted(hourly_counts.items()))
    total = sum(counts.values())
    peak_hour = max(counts, key=counts.get) if counts else None
    peak_label = f"{peak_hour:02d}:00 ({counts[peak_hour]:,})" if counts else "—"
    return {
        "network": network,
        "stations": stations,
        "station": station_id,
        "station_name": stations[station_id],
        "date": service_date.isoformat(),
        "date_label": service_date.strftime("%A, %d %B %Y"),
        "first_date": first_date.isoformat(),
        "last_date": last_date.isoformat(),
        "counts": counts,
        "total": total,
        "peak_label": peak_label,
        "peak_count": counts[peak_hour] if peak_hour is not None else 0,
        "periods_html": render_periods(counts),
        "realtime_html": realtime_panel(schedule, network, station_id=station_id) if include_board else "",
    }


def render_dashboard(data, page="/departures"):
    options = "\n".join(
        f'<option value="{escape(name)}"></option>' for name in data["stations"].values()
    )
    network_options = "\n".join(
        f'<button type="submit" name="network" value="{key}" '
        f'aria-pressed="{str(key == data["network"]).lower()}">{source.name}</button>'
        for key, source in NETWORKS.items()
    )
    network_name = NETWORKS[data["network"]].name
    peak_hour = data["peak_label"].split()[0]
    if page == "/periods":
        heading = "Busy & quiet periods"
        subtitle = "Compare the busiest and quietest hours with scheduled service. Departure counts describe service frequency."
        coach_note = " Counts include regional coaches." if data["network"] == "nsw" else ""
        results = (
            '<section class="period-results" id="chart">'
            f'{data["periods_html"]}</section>'
            '<p class="note period-note">Hours after midnight can belong to the same service day.'
            f'{coach_note}</p>'
        )
    else:
        heading = "Departures"
        subtitle = "The next five services per platform, with live estimates when available."
        results = f"""<section class="panel board-panel" aria-labelledby="departure-heading">
          <div class="panel-heading"><h2 id="departure-heading">Departure board</h2></div>
          <div id="realtime-panel">{data["realtime_html"]}</div>
        </section>"""

    content = f"""
<header class="page-heading">
  <h1>{heading}</h1>
  <p>{subtitle}</p>
</header>
<section class="station-banner" aria-labelledby="station-name">
  <div>
    <p class="network-name">{network_name}</p>
    <h2 id="station-name">{escape(data["station_name"])}</h2>
    <p class="service-date" id="service-date">{data["date_label"]}</p>
  </div>
  <dl class="metrics">
    <div><dt>Scheduled departures</dt><dd id="departure-total">{data["total"]:,}</dd></div>
    <div>
      <dt>Busiest service hour</dt>
      <dd><span id="peak-hour">{peak_hour}</span>
        <small id="peak-count"{" hidden" if not data["peak_count"] else ""}>
          {data["peak_count"]:,} departures
        </small>
      </dd>
    </div>
  </dl>
</section>
<div class="controls">
  <form method="get" action="{page}">
    <fieldset class="network-filter">
      <legend>Network</legend>
      <div class="network-options">{network_options}</div>
    </fieldset>
  </form>
  <form id="filters" method="get" action="{page}">
    <input type="hidden" name="network" value="{data["network"]}">
    <label class="station-field">
      <span class="control-label">Station</span>
      <input type="text" name="station_name" list="station-options"
        value="{escape(data["station_name"])}" autocomplete="off" placeholder="Type a station name" required>
    </label>
    <datalist id="station-options">{options}</datalist>
    <label>
      <span class="control-label">Service date</span>
      <input type="date" name="date" required
        min="{data["first_date"]}" max="{data["last_date"]}" value="{data["date"]}">
    </label>
    <button class="primary-button" type="submit">Update view</button>
  </form>
</div>
<p id="filter-status" role="status"></p>
{results}
"""
    return shell(page, heading, content, script="dashboard.js")


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        path = request.path
        parameters = parse_qs(request.query, keep_blank_values=True)
        if path == "/" and {"network", "station", "station_name", "date"} & parameters.keys():
            path = "/departures"
        if path in STATIC_ASSETS:
            filename, content_type = STATIC_ASSETS[path]
            try:
                self.send_content((STATIC_ROOT / filename).read_bytes(), content_type)
            except OSError:
                self.send_error(404)
            return
        if path in ("/", "/map", "/directions", "/stations"):
            pages = {
                "/": render_home, "/map": render_map, "/stations": render_stations,
                "/directions": lambda: render_directions(sorted(all_station_ids(), key=str.casefold)),
            }
            try:
                self.send_html(pages[path]())
            except sqlite3.Error:
                self.send_error(503, "The local timetable is unavailable. Refresh it and try again.")
            return
        if path == "/api/map-geometry":
            try:
                data, _ = geometry()
                self.send_json(data)
            except (OSError, ValueError, KeyError, BadZipFile):
                self.send_json({"error": "Refresh the Sydney Trains timetable to load the network map."}, 503)
            return
        if path == "/api/vehicles":
            self.send_json(vehicle_positions())
            return
        if path not in ("/departures", "/periods", "/api/departures", "/api/stations"):
            self.send_error(404)
            return

        network = parameters.get("network", ["sydney"])[0]
        if network not in NETWORKS:
            self.send_error(400, "Choose Sydney Trains, NSW TrainLink, or Sydney Metro.")
            return
        source = NETWORKS[network]
        try:
            with closing(sqlite3.connect(f"{source.database.as_uri()}?mode=ro", uri=True)) as connection:
                if path == "/api/stations":
                    self.send_json(station_reports(connection, network))
                    return
                include_board = path == "/departures" or (
                    path == "/api/departures" and parameters.get("view") != ["periods"]
                )
                data = dashboard_data(connection, parameters, network, include_board=include_board)
        except ValueError as error:
            self.send_error(400, str(error))
            return
        except sqlite3.Error:
            command = "python -m etl.load --refresh"
            if network == "nsw":
                command += " --nsw-trains"
            elif network == "metro":
                command = "python -m etl.refresh --metro"
            self.send_error(503, f"{source.name} timetable unavailable. Run {command}.")
            return
        if path == "/api/departures":
            self.send_json(data)
        else:
            self.send_html(render_dashboard(data, path))

    def do_POST(self):
        if urlsplit(self.path).path != "/api/journeys":
            self.send_error(404)
            return
        if self.headers.get_content_type() != "application/json":
            self.send_json({"error": "Send a JSON journey request."}, 415)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 4096:
                raise ValueError("Invalid journey request size.")
            query = json.loads(self.rfile.read(length))
            if not isinstance(query, dict):
                raise ValueError("Invalid journey request.")
            station_lookup = {name.casefold(): station_id for name, station_id in all_station_ids().items()}
            origin = station_lookup.get(str(query.get("origin", "")).strip().casefold())
            destination = station_lookup.get(str(query.get("destination", "")).strip().casefold())
            if not origin or not destination:
                raise ValueError("Choose station names from the suggestions.")
            when = datetime.fromisoformat(str(query.get("when", "")))
            when = when.astimezone(SYDNEY) if when.tzinfo else when.replace(tzinfo=SYDNEY)
            self.send_json(plan_journey(origin, destination, when))
        except (ValueError, OverflowError) as error:
            self.send_json({"error": str(error)}, 400)
        except sqlite3.Error:
            self.send_json({"error": "The local timetable is unavailable. Refresh it and try again."}, 503)

    def send_html(self, html):
        self.send_content(html.encode("utf-8"), "text/html; charset=utf-8")

    def send_json(self, data, status=200):
        self.send_content(json.dumps(data).encode("utf-8"), "application/json", status)

    def send_content(self, body, content_type, status=200):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with ThreadingHTTPServer(("127.0.0.1", 8000), DashboardHandler) as server:
        print("Dashboard available at http://127.0.0.1:8000", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
