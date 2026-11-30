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

## Run the tests

```sh
python -m unittest discover -s tests -v
```

The tests run offline and require no API token.

## Explore the timetable

After refreshing the timetable, start the local dashboard from the repository
root with the virtual environment active.

```sh
python dashboard.py
```

Open [the local dashboard](http://127.0.0.1:8000) and select a station and
service date. The chart updates without reloading the page and shows scheduled
departure records per service hour.
Times at or above 24:00 belong to the selected service date and occur after
midnight. The counts can include records where passenger boarding is
unavailable. The dashboard reads the local SQLite database and requires no API
token.
