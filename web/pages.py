"""Page layouts for the local rail explorer."""

from datetime import datetime
from html import escape

from etl.realtime import NETWORKS, SYDNEY


PAGES = (
    ("/", "Overview", "overview"),
    ("/map", "Live map", "map"),
    ("/directions", "Plan a trip", "directions"),
    ("/departures", "Departures", "departures"),
    ("/stations", "Station status", "stations"),
    ("/periods", "Busy & quiet", "periods"),
)


def shell(active, title, content, *, script=None):
    navigation = []
    for path, label, icon in PAGES:
        current = ' aria-current="page"' if path == active else ""
        navigation.append(
            f'<a href="{path}"{current}><span class="nav-icon nav-icon--{icon}" '
            f'aria-hidden="true"></span>{escape(label)}</a>'
        )
    script_tag = f'<script src="/{script}" defer></script>' if script else ""
    return f"""<!doctype html>
<html lang="en-AU">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} · NSW Rail Explorer</title>
<link rel="stylesheet" href="/dashboard.css">
{script_tag}
</head>
<body>
<a class="skip-link" href="#page-content">Skip to content</a>
<aside class="sidebar">
  <a class="brand" href="/"><span class="brand-symbol" aria-hidden="true"></span>
    <span>NSW Rail Explorer</span>
  </a>
  <nav aria-label="Main navigation">{"".join(navigation)}</nav>
</aside>
<main id="page-content">{content}</main>
</body>
</html>"""


def render_home():
    content = """
<section class="welcome">
  <div class="welcome-content">
    <p class="network-name">Sydney Trains, NSW TrainLink &amp; Sydney Metro</p>
    <h1>Know your next train.</h1>
    <p>Plan a journey, see where trains are, and check what’s leaving your platform.</p>
    <div class="actions">
      <a class="primary-button" href="/directions">Plan a trip</a>
      <a class="secondary-button" href="/map">Open live map</a>
    </div>
  </div>
</section>
<section class="welcome-guide" aria-labelledby="how-it-works">
  <div class="section-intro">
    <h2 id="how-it-works">How it works</h2>
    <p class="note">Timetables tell you what’s scheduled. Live updates add estimates and cancellations where TfNSW provides them.</p>
  </div>
  <div class="feature-grid">
    <a class="feature-card" href="/directions">
      <span class="feature-icon nav-icon nav-icon--directions" aria-hidden="true"></span>
      <h3>Plan your journey</h3>
      <p>Choose two stations and a departure time. Compare routes and see the timing update for each stop.</p>
    </a>
    <a class="feature-card" href="/map">
      <span class="feature-icon nav-icon nav-icon--map" aria-hidden="true"></span>
      <h3>Follow trains on the map</h3>
      <p>See Sydney Trains locations with their measurement times. Tap a train or search for a station.</p>
    </a>
    <a class="feature-card" href="/departures">
      <span class="feature-icon nav-icon nav-icon--departures" aria-hidden="true"></span>
      <h3>Find your platform</h3>
      <p>See the next five departures for each platform, including scheduled trains without a live estimate.</p>
    </a>
    <a class="feature-card" href="/periods">
      <span class="feature-icon nav-icon nav-icon--periods" aria-hidden="true"></span>
      <h3>Compare service periods</h3>
      <p>Find the busiest and quietest scheduled service hours for a station and date.</p>
    </a>
  </div>
</section>"""
    return shell("/", "Overview", content)


def render_map():
    return shell("/map", "Live map", """
<header class="page-heading">
  <h1>Live train map</h1>
  <p>Track Sydney Trains along their published routes.</p>
</header>
<section class="panel map-panel" aria-labelledby="map-heading">
  <div class="map-toolbar">
    <div><h2 id="map-heading">Sydney rail network</h2><p id="map-feed" class="note" role="status">Loading train positions…</p></div>
    <form id="map-search" class="map-search" autocomplete="off">
      <label class="visually-hidden" for="map-station">Find a station</label>
      <input id="map-station" list="map-stations" placeholder="Find a station" required>
      <datalist id="map-stations"></datalist>
      <button class="primary-button" type="submit">Find</button>
    </form>
  </div>
  <div class="map-grid">
    <div class="map-frame">
      <canvas id="rail-map" aria-label="Sydney rail map. Use the arrow keys to pan and the zoom buttons to change scale."
        tabindex="0">The train list shows the visible trains on the map.</canvas>
      <div class="map-buttons" aria-label="Map navigation">
        <button type="button" id="zoom-in" aria-label="Zoom in">+</button>
        <button type="button" id="zoom-out" aria-label="Zoom out">−</button>
        <button type="button" id="map-reset">Reset</button>
      </div>
      <span class="map-attribution">Transport for NSW GTFS</span>
    </div>
    <aside class="map-trains" aria-label="Trains in the map area">
      <div class="map-selection" id="map-selection" aria-live="polite">Select a train to see its last measurement.</div>
      <h3>Trains in view</h3>
      <div id="visible-trains"></div>
    </aside>
  </div>
</section>""", script="rail_map.js")


def render_directions(stations):
    options = "".join(f'<option value="{escape(name)}"></option>' for name in stations)
    current = datetime.now(SYDNEY)
    return shell("/directions", "Plan a trip", f"""
<header class="page-heading">
  <h1>Plan a trip</h1>
  <p>Choose where you’re leaving from, where you’re going, and when you want to depart.</p>
</header>
<form id="journey-form" class="panel journey-form">
  <label><span class="control-label">Departure station</span>
    <input name="origin" list="journey-stations" value="Central Station" required autocomplete="off">
  </label>
  <label><span class="control-label">Destination</span>
    <input name="destination" list="journey-stations" value="Chatswood Station" required autocomplete="off">
  </label>
  <datalist id="journey-stations">{options}</datalist>
  <label><span class="control-label">Leave at (Sydney time)</span>
    <input name="when" type="datetime-local" value="{current:%Y-%m-%dT%H:%M}" required>
  </label>
  <button class="primary-button" type="submit">Find routes</button>
</form>
<p class="form-feedback note" id="journey-status" role="status"></p>
<div id="journey-results"></div>
<noscript><p class="note">Enable JavaScript to search for routes.</p></noscript>""", script="rail_tools.js")


def render_stations():
    options = "".join(f'<option value="{key}">{source.name}</option>' for key, source in NETWORKS.items())
    return shell("/stations", "Station status", f"""
<header class="page-heading">
  <h1>Station status</h1>
  <p>See which stations have departure estimates or cancellation reports in the latest saved snapshot.</p>
</header>
<section class="panel station-panel" aria-label="Station reports">
  <div class="station-filters">
    <label><span class="control-label">Network</span>
      <select id="station-network">{options}</select>
    </label>
    <label><span class="control-label">Find a station</span>
      <input id="station-search" placeholder="Search stations" type="search">
    </label>
  </div>
  <p id="station-feed" class="note form-feedback" role="status"></p>
  <div class="table-scroll" tabindex="0" role="region" aria-label="Station status table">
    <table>
      <thead><tr><th scope="col">Station</th><th scope="col">Snapshot status</th><th scope="col">Departures with estimates</th><th scope="col">Cancelled</th></tr></thead>
      <tbody id="station-rows"></tbody>
    </table>
  </div>
</section>""", script="rail_tools.js")
