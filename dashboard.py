"""Local dashboard for the Sydney Trains GTFS schedule."""

import json
import sqlite3
from contextlib import closing
from datetime import date, datetime
from html import escape
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit


DATABASE = Path(__file__).with_name("transport.sqlite3")
JAVASCRIPT = Path(__file__).with_name("dashboard.js")
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")

STYLES = """
:root { color-scheme: light; font-family: system-ui, sans-serif; color: #10253c; background: #f1f5f9 }
* { box-sizing: border-box }
body { margin: 0 }
header { background: #102d48; color: #fff; padding: 2rem max(1.25rem, calc((100% - 68rem) / 2)) }
header p { color: #cde0f1; margin: .5rem 0 0 }
h1, h2, p { margin-top: 0 }
h1 { margin-bottom: 0; font-size: clamp(2rem, 5vw, 3.25rem); letter-spacing: -.045em }
h2 { font-size: 1.35rem }
main { max-width: 70.5rem; padding: 1.25rem; margin: auto }
section, form { background: white; padding: 1.25rem; border: 1px solid #dce5ee; border-radius: .8rem; margin-bottom: 1rem }
form, .metrics { display: flex; gap: 1rem; flex-wrap: wrap }
form { align-items: end }
label { display: grid; gap: .35rem; font-weight: 600 }
input, button { font: inherit; min-height: 2.75rem; border-radius: .4rem; padding: .45rem .7rem }
input { background: white; color: inherit; border: 1px solid #8294a7; max-width: 100% }
button { background: #005b78; color: white; font-weight: 700; border: 0; cursor: pointer }
:focus-visible { outline: 3px solid #287bb5; outline-offset: 3px }
.metrics > div { flex: 1 1 12rem; background: #eaf3f8; padding: .8rem 1rem; border-radius: .5rem }
.metrics strong { display: block; font-size: 1.6rem }
table { width: 100%; border-collapse: collapse; font-variant-numeric: tabular-nums }
th, td { padding: .28rem .4rem; text-align: left }
tbody th { font-weight: 500; white-space: nowrap }
tbody tr:nth-child(2n) { background: #f4f7fa }
td:last-child, thead th:last-child { text-align: right }
.track { width: 70% }
.bar { display: block; height: .85rem; width: var(--share); background: #007b9a; border-radius: .2rem }
.note { color: #425974; margin: 0 0 1rem }
@media (max-width: 38rem) { form { align-items: stretch; flex-direction: column } .track { width: 55% } }
"""


def hourly_departures(connection, station_id, service_date):
    weekday = WEEKDAYS[service_date.weekday()]
    return dict(connection.execute(
        f"""
        SELECT CAST(substr(st.departure_time, 1, instr(st.departure_time, ':') - 1)
                    AS INTEGER) AS service_hour,
               COUNT(*) AS departure_records
        FROM stops AS platform
        JOIN stop_times AS st ON st.stop_id = platform.stop_id
        JOIN trips AS t ON t.trip_id = st.trip_id
        JOIN calendar AS c ON c.service_id = t.service_id
        WHERE platform.parent_station = ?
          AND ? BETWEEN c.start_date AND c.end_date
          AND c.{weekday} = 1
          AND st.departure_time IS NOT NULL
        GROUP BY service_hour
        ORDER BY service_hour
        """,
        (station_id, service_date.strftime("%Y%m%d")),
    ))


def dashboard_data(connection, parameters):
    stations = dict(connection.execute("""
        SELECT station.stop_id, station.stop_name
        FROM stops AS station
        WHERE station.location_type = 1
          AND EXISTS (SELECT 1 FROM stops WHERE parent_station = station.stop_id)
        ORDER BY station.stop_name, station.stop_id
    """))
    start, end = connection.execute("SELECT MIN(start_date), MAX(end_date) FROM calendar").fetchone()
    if not stations or start is None or end is None:
        raise sqlite3.OperationalError("Timetable database is empty.")
    first_date = datetime.strptime(start, "%Y%m%d").date()
    last_date = datetime.strptime(end, "%Y%m%d").date()
    default_station = next(
        (stop_id for stop_id, name in stations.items() if name == "Central Station"),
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
    service_date = date.fromisoformat(parameters.get("date", [first_date.isoformat()])[0])
    if not first_date <= service_date <= last_date:
        raise ValueError(f"Choose a date from {first_date} to {last_date}.")

    counts = hourly_departures(connection, station_id, service_date)
    total = sum(counts.values())
    peak_hour = max(counts, key=counts.get) if counts else None
    peak_label = f"{peak_hour:02d}:00 ({counts[peak_hour]:,})" if counts else "—"
    return {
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
    }


def render_dashboard(data):
    stations = data["stations"]
    counts = data["counts"]
    peak_count = max(counts.values(), default=1)
    options = "\n".join(
        f'<option value="{escape(name)}"></option>' for name in stations.values()
    )
    rows = []
    for hour in range(max(23, max(counts, default=0)) + 1):
        count = counts.get(hour, 0)
        share = 100 * count / peak_count
        rows.append(
            f'<tr><th scope="row">{hour:02d}:00</th><td class="track" aria-hidden="true">'
            f'<span class="bar" style="--share:{share:.2f}%"></span></td><td>{count:,}</td></tr>'
        )
    chart = (
        '<table aria-label="Scheduled departure records by service hour">'
        '<thead><tr><th scope="col">Service hour</th><td aria-hidden="true"></td>'
        '<th scope="col">Records</th></tr></thead>'
        f'<tbody>{"".join(rows)}</tbody></table>'
        if counts else '<p>No scheduled departure records for this station and service date.</p>'
    )
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Sydney Trains Timetable</title>
<style>{STYLES}</style>
<script src="/dashboard.js" defer></script>
</head>
<body>
<header><h1>Sydney Trains Timetable</h1><p>Explore scheduled service by station and hour.</p></header>
<main>
<form id="filters" method="get" action="/">
<label>Station
  <input type="text" name="station_name" list="station-options"
    value="{escape(data["station_name"])}" autocomplete="off" placeholder="Type a station name" required>
</label>
<datalist id="station-options">{options}</datalist>
<label>Service date <input type="date" name="date" required
  min="{data["first_date"]}" max="{data["last_date"]}" value="{data["date"]}"></label>
<button type="submit">Show timetable</button>
</form>
<p id="filter-status" role="status"></p>
<section>
<h2 id="station-name">{escape(data["station_name"])}</h2>
<p class="note" id="service-date">{data["date_label"]}</p>
<div class="metrics">
<div><strong id="departure-total">{data["total"]:,}</strong> Scheduled departure records</div>
<div><strong id="peak-hour">{data["peak_label"]}</strong> Busiest service hour</div>
</div>
</section>
<section>
<h2>Departure records by hour</h2>
<p class="note">Hours from 24:00 onward fall after midnight within the selected service day.
Counts include any records where passenger boarding may be unavailable.</p>
<div id="chart">{chart}</div>
</section>
</main>
</body>
</html>"""


class DashboardHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        request = urlsplit(self.path)
        if request.path == "/dashboard.js":
            self.send_content(JAVASCRIPT.read_bytes(), "text/javascript; charset=utf-8")
            return
        if request.path not in ("/", "/api/departures"):
            self.send_error(404)
            return
        try:
            with closing(sqlite3.connect(f"{DATABASE.as_uri()}?mode=ro", uri=True)) as connection:
                data = dashboard_data(connection, parse_qs(request.query, keep_blank_values=True))
        except ValueError as error:
            self.send_error(400, str(error))
            return
        except sqlite3.Error:
            self.send_error(503, "Timetable database unavailable. Run the timetable refresh first.")
            return
        if request.path == "/api/departures":
            self.send_content(json.dumps(data).encode("utf-8"), "application/json")
        else:
            self.send_content(render_dashboard(data).encode("utf-8"), "text/html; charset=utf-8")

    def send_content(self, body, content_type):
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    with HTTPServer(("127.0.0.1", 8000), DashboardHandler) as server:
        print("Dashboard available at http://127.0.0.1:8000", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
