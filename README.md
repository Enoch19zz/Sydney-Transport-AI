# Sydney-Transport-AI
An end-to-end data platform for collecting, processing, analysing and predicting Sydney public transport performance.

## Local setup

The project was set up with Python 3.11.5. From the repository root, check
that Python 3.11 is available:

```sh
python3.11 --version
```

Create and activate the virtual environment on macOS or Linux:

```sh
python3.11 -m venv .venv
source .venv/bin/activate
```

Verify that the terminal is using the project environment:

```sh
python --version
command -v python
```

The version should be Python 3.11.x, and the path should end in
`.venv/bin/python`.

## Refresh the timetable

Create an API token in the Transport for NSW Open Data Hub. In zsh, run the
following command, paste your token at the hidden prompt, and press Enter.

```zsh
read -rs 'TFNSW_API_KEY?Transport for NSW API key: '
```

Then export the token and run the refresh from the repository root with the
virtual environment active.

```sh
export TFNSW_API_KEY
python -m etl.refresh
```

The command downloads the Sydney Trains timetable to
`/tmp/sydneytrains-gtfs.zip` and builds a fresh `transport.sqlite3`. If the
download fails, the database rebuild is skipped. If the rebuild or validation
fails, the previous database stays in place.

## Load the NSW TrainLink timetable

With `TFNSW_API_KEY` exported, download and load the NSW TrainLink feed:

```sh
curl --fail --silent --show-error \
  --header "Authorization: apikey ${TFNSW_API_KEY}" \
  --output /tmp/nswtrains-gtfs.zip \
  'https://api.transport.nsw.gov.au/v1/gtfs/schedule/nswtrains'
python -m etl.load --nsw-trains --refresh
```

This creates `nsw_trains.sqlite3` alongside the Sydney Trains database. Both
retain their source feeds' trip and stop IDs. The NSW TrainLink feed includes
regional coaches as well as rail services.

## Load the Sydney Metro timetable

With `TFNSW_API_KEY` exported, refresh the timetable and import the latest
trip updates from the [TfNSW Sydney Metro v2 feeds](https://opendataforum.transport.nsw.gov.au/t/ptms-sydney-metro-v2-gtfs-feed/4075).

```sh
python -m etl.refresh --metro
python -m etl.realtime --metro
```

Select **Sydney Metro** on the Departures page. The timetable is stored in
`metro.sqlite3`, and the latest trip updates are stored in `metro_realtime.json`.

## Run the tests

Install the decoder first with `python -m pip install -r requirements.txt`.

```sh
python -m unittest discover -s tests -v
```

The tests run offline and require no API token.

## Explore the timetable

The dashboard starts from `dashboard.py`. Page layouts and the map and journey
services are in `web/`, with styles, scripts, and images grouped under
`web/static/`. The data pipeline is in `etl/`, and automated tests are in
`tests/`.

After refreshing the timetable, start the local dashboard from the repository
root with the virtual environment active.

```sh
python dashboard.py
```

Open [NSW Rail Explorer](http://127.0.0.1:8000). The overview explains how
timetables and live updates fit together. Use the sidebar to switch views:

- **Live map** shows Sydney Trains positions on the timetable’s track shapes.
  It refreshes every 30 seconds with a TfNSW token and can display the last
  saved position snapshot.
- **Plan a trip** uses the TfNSW Trip Planner when a token is available.
  With just SQLite it can find direct scheduled trains. Options are ordered
  by earliest arrival, then fewest transfers. Stops show scheduled times,
  estimates, and timing status where available.
- **Departures** shows up to five upcoming services per platform for Sydney
  Trains, NSW TrainLink, and Sydney Metro. The board uses GTFS estimates and
  cancellations first. With `TFNSW_API_KEY`, it fills
  gaps for upcoming services when Trip Planner returns an estimate for the same
  trip, platform, and scheduled time. These estimates are labelled **Trip
  Planner**. If neither source has a match, the board shows **No live estimate**.
- **Station status** summarises estimates and cancellations from the latest
  saved snapshot.
- **Busy & quiet** shows only the busiest and quietest hours with scheduled
  service for your chosen station and date. These counts measure service frequency.

Export `TFNSW_API_KEY` in the same terminal **before** starting the dashboard
to enable live positions and Trip Planner. Export `OPENAI_API_KEY` there as
well to have AI explain the recommended option. The recommendation uses a
short explanation based on the same ranking when the AI key is absent.
The server reads both keys. Keep them out of Git and browser code.

Rebuild older timetable databases with the refresh commands above to load
stop destinations and boarding and alighting restrictions.

## Import real-time trip updates

Install the Protocol Buffer decoder in the virtual environment.

```sh
python -m pip install -r requirements.txt
```

With `TFNSW_API_KEY` exported and a current timetable in SQLite, import a
snapshot and open or reload the dashboard.

```sh
python -m etl.realtime
python dashboard.py
```

To decode a saved snapshot, run `python -m etl.realtime --file /path/to/snapshot.pb`.
The importer matches scheduled trips on their service date and checks the
stop sequence and stop ID where supplied. If a trip has no service date, the
importer checks the calendar for the feed's Sydney date and considers the
previous service day while an overnight departure is still scheduled.
It skips trips when both dates qualify. It reports match counts and saves
the latest imported estimates locally. The dashboard shows the feed timestamp,
scheduled and estimated departures, and their difference in whole minutes.
Differences under 60 seconds display as on time. It
includes explicitly estimated departures on matched scheduled trips. The
feed can also contain replacement trips and changes to stopping patterns.
These need separate handling. Estimates are forecasts and should
be kept separate from observed departure times in future analysis. Rerun the
import command to pull a newer snapshot.

If the feed marks a trip as cancelled and it matches the timetable, upcoming
passenger departures for that trip show **Cancelled** with blank estimated
departure and delay. The scheduled departure chart still shows the timetable.

For NSW TrainLink, load its timetable first and use
`python -m etl.realtime --nsw-trains`. You can also add
`--file /path/to/nswtrains-trip-updates.pb` to import a saved snapshot.
The NSW TrainLink view shows upcoming estimates and past
departure timestamps reported by the feed. Import a fresh snapshot to update
the view.

To update both networks in one run after loading both timetables, use:

```sh
python -m etl.realtime --both
```

After loading the Metro timetable too, use `python -m etl.realtime --all` to
update all three networks. Each selected feed is attempted even if another
import fails. A failed import leaves that network's previous snapshot available.

Sydney Trains imports archive the original Protocol Buffer response under
`raw/sydneytrains/` before matching trips to the timetable. In
`realtime.json`, the `raw_file` field points to the exact saved response.
Names start with the feed timestamp in UTC. Reimporting the same response
reuses its file. These archives are ignored by Git.

### Schedule realtime imports on macOS

In Terminal, create a login Keychain entry. Paste your existing TfNSW token
at the password prompt.

```sh
security add-generic-password -a "$USER" -s Sydney-Transport-AI-TfNSW -w
```

From the project root with `.venv` active, install the LaunchAgent.

```sh
python -m etl.schedule install
```

It runs the importer at login and every two minutes while your Mac is awake
and you are logged in. It includes Metro once `metro.sqlite3` exists. If macOS
asks whether `security` can read this specific
Keychain entry, allow access for unattended runs. Refresh results go to
`realtime-refresh.log`. Reload the dashboard to read the latest snapshots.

To stop the schedule and prevent it starting at the next login, unload the
agent and move its plist out of `~/Library/LaunchAgents`.

Each Sydney Trains import also appends matched estimates to `realtime_history.sqlite3`, a
separate database that survives timetable refreshes. It stores the feed
timestamp, service date, trip and stop identifiers, scheduled and estimated
departure times, and estimated delay. Timestamps are Unix seconds. Reimporting
the same snapshot keeps one estimate per trip stop, service date, and feed
timestamp. Collection starts with the next import.

NSW TrainLink imports save candidate rail departure labels in the same
database under `nsw_departure_labels`. Each label uses a reported departure
timestamp matched to the timetable. The view excludes conflicting records
and marks departures at least 60 seconds late with
`late_at_least_one_minute = 1`. The exact signed delay is also available.
These labels cover NSW TrainLink rail services. Compare coverage across
service dates before training and reserve later dates for evaluating a model.

To see how many estimates were saved for each feed timestamp, run:

```sh
sqlite3 -readonly realtime_history.sqlite3 \
  'SELECT feed_timestamp, COUNT(*) FROM departure_estimates GROUP BY feed_timestamp;'
```
