const journeyForm = document.querySelector("#journey-form");
const stationNetwork = document.querySelector("#station-network");
const stationSearch = document.querySelector("#station-search");
const stationRows = document.querySelector("#station-rows");
const localTime = new Intl.DateTimeFormat("en-AU", {
    timeZone: "Australia/Sydney", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
});
const htmlEscapes = {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"};

function clean(value) {
    return String(value ?? "").replace(/[&<>"']/g, (character) => htmlEscapes[character]);
}

function formatTime(value) {
    return value ? localTime.format(new Date(value)) : "—";
}

function statusChip(status) {
    let tone = "neutral";
    if (status === "On time") tone = "on-time";
    if (status.endsWith("late")) tone = "late";
    if (status.endsWith("early")) tone = "early";
    if (status === "Cancelled") tone = "cancelled";
    return `<span class="punctuality punctuality--${tone}">${clean(status)}</span>`;
}

function renderLeg(leg) {
    const label = leg.line
        ? `<span class="service-line" data-line="${clean(leg.line)}">${clean(leg.line)}</span>`
        : "";
    const stops = leg.stops.map((stop) => `
        <tr>
          <th scope="row">${clean(stop.name)}</th>
          <td>${clean(stop.platform) || "—"}</td>
          <td>${formatTime(stop.scheduled)}</td>
          <td>${formatTime(stop.estimated)}</td>
          <td>${statusChip(stop.status)}</td>
        </tr>`
    ).join("");
    return `<section class="journey-leg">
        <div class="leg-heading">${label}<strong>${clean(leg.name)}</strong></div>
        <p class="note">${clean(leg.origin.name)} to ${clean(leg.destination.name)}</p>
        <div class="table-scroll" tabindex="0" role="region" aria-label="Station timing updates">
          <table><thead><tr><th scope="col">Station</th><th scope="col">Platform</th>
          <th scope="col">Scheduled</th><th scope="col">Estimated</th><th scope="col">Status</th></tr></thead>
          <tbody>${stops}</tbody></table>
        </div>
      </section>`;
}

function renderOptions(journeys, recommendation) {
    const options = journeys.map((route, index) => {
        const duration = Math.max(1, Math.round((Date.parse(route.arrival) - Date.parse(route.departure)) / 60000));
        const transfers = route.transfers
            ? `${route.transfers} transfer${route.transfers === 1 ? "" : "s"}`
            : "Direct";
        return `<details class="panel journey-option"${index === 0 ? " open" : ""}>
          <summary><span>Option ${index + 1}</span>
            <strong>${formatTime(route.departure)}–${formatTime(route.arrival)}</strong>
            <span>${duration} min · ${transfers}</span>
            <span class="note">${clean(route.source)}</span>
          </summary>
          <div class="journey-legs">${route.legs.map(renderLeg).join("")}</div>
        </details>`;
    }).join("");
    return `<section class="journey-recommendation"><h2>${clean(recommendation.kind)}</h2>
        <p>${clean(recommendation.text)}</p></section>${options}`;
}

async function searchJourney(event) {
    event.preventDefault();
    const button = journeyForm.querySelector("button");
    const feedback = document.querySelector("#journey-status");
    const results = document.querySelector("#journey-results");
    button.disabled = true;
    feedback.textContent = "Finding routes…";
    results.replaceChildren();
    try {
        const request = await fetch("/api/journeys", {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(Object.fromEntries(new FormData(journeyForm))),
        });
        const data = await request.json();
        if (!request.ok) throw new Error(data.error || "Could not look up routes.");
        if (!data.journeys.length) {
            feedback.textContent = "No route found for that time. Check the stations or try another time.";
            return;
        }
        results.innerHTML = renderOptions(data.journeys, data.recommendation);
        feedback.textContent = data.journeys[0].source === "Local timetable"
            ? "Showing direct trains from the saved timetable. Live route options require a connection to TfNSW."
            : "Route times use Sydney local time.";
    } catch (error) {
        feedback.textContent = error.message || "Could not look up routes.";
    } finally {
        button.disabled = false;
    }
}

let reports = [];
let stationRequest;
function filterReports() {
    const search = stationSearch.value.trim().toLocaleLowerCase();
    const matching = reports.filter((row) => row.name.toLocaleLowerCase().includes(search));
    stationRows.innerHTML = matching.map((row) => {
        const label = row.cancelled ? "Cancellation reported" : row.estimates ? "Estimates available" : "No live update";
        const network = encodeURIComponent(stationNetwork.value);
        const station = encodeURIComponent(row.id);
        return `<tr>
          <th scope="row"><a href="/departures?network=${network}&amp;station=${station}">${clean(row.name)}</a></th>
          <td>${statusChip(label)}</td><td>${row.estimates}</td><td>${row.cancelled}</td>
        </tr>`;
    }).join("") || '<tr><td colspan="4">No matching stations.</td></tr>';
}

async function loadReports() {
    stationRequest?.abort();
    const request = new AbortController();
    stationRequest = request;
    const note = document.querySelector("#station-feed");
    reports = [];
    stationRows.replaceChildren();
    note.textContent = "Loading the latest saved station updates…";
    try {
        const response = await fetch(`/api/stations?network=${stationNetwork.value}`, {signal: request.signal});
        if (!response.ok) throw new Error("The timetable for this network is unavailable.");
        const data = await response.json();
        if (request.signal.aborted) return;
        const stamp = data.timestamp ? new Date(data.timestamp * 1000) : null;
        note.textContent = stamp
            ? `Snapshot ${stamp.toLocaleString("en-AU", {timeZone: "Australia/Sydney"})} · Sydney time`
            : "No real-time snapshot has been imported for this network.";
        reports = data.stations;
        filterReports();
    } catch (error) {
        if (!request.signal.aborted) note.textContent = error.message;
    }
}

if (journeyForm) journeyForm.addEventListener("submit", searchJourney);
if (stationNetwork) {
    stationNetwork.addEventListener("change", loadReports);
    stationSearch.addEventListener("input", filterReports);
    loadReports();
}
