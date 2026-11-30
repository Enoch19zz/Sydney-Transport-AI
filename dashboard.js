const filters = document.querySelector("#filters");
const status = document.querySelector("#filter-status");
const chart = document.querySelector("#chart");
const stationInput = filters.elements.station_name;
const stationNames = new Set(
    Array.from(document.querySelector("#station-options").options, (option) =>
        option.value.toLowerCase()
    )
);
const numberFormat = new Intl.NumberFormat("en-AU");
let activeRequest;

function renderChart(counts) {
    const hours = Object.keys(counts).map(Number);
    if (hours.length === 0) {
        const message = document.createElement("p");
        message.textContent = "No scheduled departure records for this station and service date.";
        chart.replaceChildren(message);
        return;
    }

    const table = document.createElement("table");
    table.setAttribute("aria-label", "Scheduled departure records by service hour");
    table.innerHTML = `
        <thead><tr><th scope="col">Service hour</th><td aria-hidden="true"></td>
        <th scope="col">Records</th></tr></thead>
    `;
    const body = table.createTBody();
    const peak = Math.max(...Object.values(counts));
    const lastHour = Math.max(23, ...hours);
    for (let hour = 0; hour <= lastHour; hour += 1) {
        const count = counts[hour] ?? 0;
        const row = body.insertRow();
        const label = document.createElement("th");
        label.scope = "row";
        label.textContent = `${String(hour).padStart(2, "0")}:00`;
        row.append(label);

        const track = row.insertCell();
        track.className = "track";
        track.setAttribute("aria-hidden", "true");
        const bar = document.createElement("span");
        bar.className = "bar";
        bar.style.setProperty("--share", `${100 * count / peak}%`);
        track.append(bar);
        row.insertCell().textContent = numberFormat.format(count);
    }
    chart.replaceChildren(table);
}

async function updateDashboard(showInvalidStation = false) {
    activeRequest?.abort();
    if (!stationNames.has(stationInput.value.trim().toLowerCase())) {
        status.textContent = showInvalidStation ? "Choose a station from the suggestions." : "";
        return;
    }
    if (!filters.reportValidity()) {
        status.textContent = "Choose a valid service date.";
        return;
    }

    const request = new AbortController();
    activeRequest = request;
    status.textContent = "Loading timetable…";
    const parameters = new URLSearchParams(new FormData(filters));

    try {
        const response = await fetch(`/api/departures?${parameters}`, {
            signal: request.signal,
        });
        if (!response.ok) {
            throw new Error(`Timetable request failed (${response.status}).`);
        }
        const data = await response.json();
        if (request.signal.aborted) return;

        document.querySelector("#station-name").textContent = data.station_name;
        document.querySelector("#service-date").textContent = data.date_label;
        document.querySelector("#departure-total").textContent = numberFormat.format(data.total);
        document.querySelector("#peak-hour").textContent = data.peak_label;
        renderChart(data.counts);
        status.textContent = "";
    } catch (error) {
        if (!request.signal.aborted) {
            status.textContent = "Could not update the timetable. Try again.";
        }
    }
}

stationInput.addEventListener("input", () => updateDashboard());
filters.elements.date.addEventListener("change", () => updateDashboard(true));
filters.addEventListener("submit", (event) => {
    event.preventDefault();
    updateDashboard(true);
});
