const canvas = document.querySelector("#rail-map");
const context = canvas.getContext("2d");
const note = document.querySelector("#map-feed");
const trainList = document.querySelector("#visible-trains");
const selection = document.querySelector("#map-selection");
const defaultCentre = [151.087, -33.875];
const longitudeScale = Math.cos(33.87 * Math.PI / 180);
const localTimestamp = new Intl.DateTimeFormat("en-AU", {
    timeZone: "Australia/Sydney", dateStyle: "medium", timeStyle: "medium",
});
const stationLabels = new Set([
    "Central Station", "Strathfield Station", "Chatswood Station", "Gordon Station",
    "Parramatta Station", "Hurstville Station", "Olympic Park Station", "Bankstown Station",
    "Wynyard Station", "Redfern Station", "Lidcombe Station", "Epping Station", "Eastwood Station",
    "Burwood Station", "Cabramatta Station", "Blacktown Station", "Hornsby Station", "Newtown Station",
]);

let centre = [...defaultCentre];
let zoom = 1;
let geometry = {shapes: [], stations: []};
let trains = [];
let selected;
let focusedStation;
let visiblePoints = [];
let drag;

function viewport() {
    const {width, height} = canvas.getBoundingClientRect();
    return {width, height, scale: zoom * width / 0.41};
}

function pointOnMap([lon, lat], {width, height, scale}) {
    return [
        width / 2 + (lon - centre[0]) * scale * longitudeScale,
        height / 2 - (lat - centre[1]) * scale,
    ];
}

function isVisible([x, y], {width, height}) {
    return x >= 0 && y >= 0 && x <= width && y <= height;
}

function circle(x, y, radius, fill, outline) {
    context.beginPath();
    context.arc(x, y, radius, 0, 2 * Math.PI);
    context.fillStyle = fill;
    context.fill();
    if (outline) {
        context.strokeStyle = outline;
        context.lineWidth = 2;
        context.stroke();
    }
}

function renderTrains() {
    const buttons = visiblePoints.slice(0, 50).map(({train}) => {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "map-train-button";
        button.setAttribute("aria-pressed", String(train.id === selected));
        const line = document.createElement("strong");
        line.textContent = train.line;
        const label = document.createElement("span");
        label.textContent = train.label || train.id;
        button.append(line, label);
        button.addEventListener("click", () => selectTrain(train.id));
        return button;
    });
    if (visiblePoints.length > buttons.length) {
        const remaining = document.createElement("p");
        remaining.className = "note";
        remaining.textContent = `${visiblePoints.length - buttons.length} more trains appear on the map.`;
        buttons.push(remaining);
    }
    trainList.replaceChildren(...buttons);
    if (!visiblePoints.length) trainList.textContent = "No train positions in this area.";
}

function draw(refreshList = true) {
    const view = viewport();
    const {width, height} = view;
    if (!width || !height) return;
    const ratio = window.devicePixelRatio || 1;
    const targetWidth = Math.round(width * ratio);
    const targetHeight = Math.round(height * ratio);
    if (canvas.width !== targetWidth || canvas.height !== targetHeight) {
        canvas.width = targetWidth;
        canvas.height = targetHeight;
    }
    context.setTransform(ratio, 0, 0, ratio, 0, 0);
    context.clearRect(0, 0, width, height);

    context.lineWidth = zoom > 2 ? 2.5 : 1.7;
    context.globalAlpha = 0.55;
    for (const shape of geometry.shapes) {
        context.beginPath();
        shape.points.forEach((point, index) => {
            const [x, y] = pointOnMap(point, view);
            if (index === 0) context.moveTo(x, y);
            else context.lineTo(x, y);
        });
        context.strokeStyle = shape.colour;
        context.stroke();
    }

    context.globalAlpha = 1;
    context.font = "600 12px system-ui";
    context.textBaseline = "middle";
    for (const station of geometry.stations) {
        const point = pointOnMap(station.point, view);
        if (!isVisible(point, view)) continue;
        const [x, y] = point;
        const focused = station.id === focusedStation;
        circle(x, y, focused ? 6 : 2.8, "#fcfffa", focused ? "#176249" : null);
        if (focused || stationLabels.has(station.name) || zoom >= 3) {
            const name = station.name.replace(/ Station$/, "");
            context.strokeStyle = "#f5faf1";
            context.lineWidth = 3;
            context.strokeText(name, x + 7, y - 9);
            context.fillStyle = "#2f5145";
            context.fillText(name, x + 7, y - 9);
        }
    }

    visiblePoints = [];
    for (const train of trains) {
        const point = pointOnMap(train.point, view);
        if (!isVisible(point, view)) continue;
        const [x, y] = point;
        visiblePoints.push({train, x, y});
        circle(x, y, train.id === selected ? 8 : 4.7, train.id === selected ? "#f0ad41" : "#195a48", "#fafff6");
    }
    if (refreshList) renderTrains();
}

function showSelection() {
    const train = trains.find((position) => position.id === selected);
    if (!train) {
        selection.textContent = selected ? "This train is absent from the latest snapshot." : "Select a train to see its last measurement.";
        return;
    }
    const name = document.createElement("strong");
    name.textContent = train.label ? `${train.line} · ${train.label}` : train.line;
    const detail = document.createElement("p");
    detail.className = "note";
    detail.textContent = train.timestamp
        ? `Measured ${localTimestamp.format(new Date(train.timestamp * 1000))} Sydney time`
        : "Measurement time unavailable.";
    selection.replaceChildren(name, detail);
}

function selectTrain(id) {
    selected = id;
    showSelection();
    draw();
}

function changeZoom(amount) {
    zoom = Math.max(0.4, Math.min(9, zoom * amount));
    draw();
}

async function refreshPositions() {
    try {
        const response = await fetch("/api/vehicles");
        if (!response.ok) throw new Error();
        const data = await response.json();
        trains = data.trains;
        if (data.timestamp) {
            const age = Date.now() / 1000 - data.timestamp;
            const label = age > 120 ? "Saved snapshot" : "Feed snapshot";
            note.textContent = `${label} ${localTimestamp.format(new Date(data.timestamp * 1000))} · Sydney time`;
        } else {
            note.textContent = "No positions saved. Start the dashboard with your TfNSW API key to fetch live trains.";
        }
        showSelection();
        draw();
    } catch {
        note.textContent = "Could not refresh train positions. The map shows the last positions loaded.";
    }
}

async function startMap() {
    try {
        const response = await fetch("/api/map-geometry");
        if (!response.ok) throw new Error();
        geometry = await response.json();
        const stations = geometry.stations.map((station) => {
            const option = document.createElement("option");
            option.value = station.name;
            return option;
        });
        document.querySelector("#map-stations").replaceChildren(...stations);
    } catch {
        document.querySelector("#map-heading").textContent = "Track geometry unavailable";
    }
    draw();
    refreshPositions();
    setInterval(refreshPositions, 30000);
}

new ResizeObserver(() => draw()).observe(canvas);
document.querySelector("#zoom-in").addEventListener("click", () => changeZoom(1.35));
document.querySelector("#zoom-out").addEventListener("click", () => changeZoom(1 / 1.35));
document.querySelector("#map-reset").addEventListener("click", () => {
    centre = [...defaultCentre];
    zoom = 1;
    focusedStation = undefined;
    draw();
});
document.querySelector("#map-search").addEventListener("submit", (event) => {
    event.preventDefault();
    const input = document.querySelector("#map-station");
    const station = geometry.stations.find((place) => place.name.toLowerCase() === input.value.trim().toLowerCase());
    if (!station) {
        input.setCustomValidity("Choose a station from the suggestions.");
        input.reportValidity();
        return;
    }
    focusedStation = station.id;
    centre = [...station.point];
    zoom = 2.5;
    draw();
});
document.querySelector("#map-station").addEventListener("input", (event) => event.target.setCustomValidity(""));

canvas.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    canvas.setPointerCapture(event.pointerId);
    drag = {x: event.clientX, y: event.clientY, centre: [...centre], moved: false};
});
canvas.addEventListener("pointermove", (event) => {
    if (!drag) return;
    const dx = event.clientX - drag.x;
    const dy = event.clientY - drag.y;
    if (Math.hypot(dx, dy) < 4 && !drag.moved) return;
    drag.moved = true;
    const {scale} = viewport();
    centre = [drag.centre[0] - dx / (scale * longitudeScale), drag.centre[1] + dy / scale];
    draw(false);
});
canvas.addEventListener("pointerup", (event) => {
    if (!drag) return;
    if (!drag.moved) {
        const rect = canvas.getBoundingClientRect();
        const nearby = visiblePoints.map((position) => ({
            id: position.train.id, distance: Math.hypot(position.x - event.clientX + rect.left, position.y - event.clientY + rect.top),
        })).sort((a, b) => a.distance - b.distance);
        if (nearby[0]?.distance <= 12) selectTrain(nearby[0].id);
    }
    drag = undefined;
    draw();
});
canvas.addEventListener("pointercancel", () => { drag = undefined; });
canvas.addEventListener("keydown", (event) => {
    const offsets = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, 1], ArrowDown: [0, -1]};
    const offset = offsets[event.key];
    if (!offset) return;
    event.preventDefault();
    const size = 35 / viewport().scale;
    centre = [centre[0] + offset[0] * size, centre[1] + offset[1] * size];
    draw();
});
startMap();
