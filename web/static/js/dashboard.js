const filters = document.querySelector("#filters");
const status = document.querySelector("#filter-status");
const chart = document.querySelector("#chart");
const board = document.querySelector("#realtime-panel");
const stationInput = filters.elements.station_name;
const stationNames = new Set(
    Array.from(document.querySelector("#station-options").options, (option) =>
        option.value.toLowerCase()
    )
);
const numberFormat = new Intl.NumberFormat("en-AU");
let activeRequest;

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
    if (chart) parameters.set("view", "periods");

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
        document.querySelector("#peak-hour").textContent = data.peak_label.split(" ")[0];
        const peakCount = document.querySelector("#peak-count");
        peakCount.hidden = data.peak_count === 0;
        peakCount.textContent = `${numberFormat.format(data.peak_count)} departures`;
        document.title = `${data.station_name} · NSW Rail Explorer`;
        if (chart) chart.innerHTML = data.periods_html;
        if (board) board.innerHTML = data.realtime_html;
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
