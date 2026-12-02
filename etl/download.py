import argparse
import os
import shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile


TIMETABLE_URL = "https://api.transport.nsw.gov.au/v1/gtfs/schedule/sydneytrains"
TIMETABLE_PATH = Path("/tmp/sydneytrains-gtfs.zip")
METRO_TIMETABLE_URL = "https://api.transport.nsw.gov.au/v2/gtfs/schedule/metro"
METRO_TIMETABLE_PATH = Path("/tmp/metro-gtfs.zip")
REQUIRED_FILES = {"stops.txt", "routes.txt", "calendar.txt", "trips.txt", "stop_times.txt"}


def download_timetable(api_key, destination, *, url=TIMETABLE_URL):
    request = Request(url, headers={"Authorization": f"apikey {api_key}"})
    with TemporaryDirectory(dir=destination.parent) as temporary_directory:
        candidate = Path(temporary_directory) / destination.name
        with urlopen(request, timeout=30) as response, candidate.open("wb") as output:
            shutil.copyfileobj(response, output)

        with ZipFile(candidate) as archive:
            missing_files = REQUIRED_FILES.difference(archive.namelist())
            if missing_files:
                raise BadZipFile(f"Missing timetable files: {', '.join(sorted(missing_files))}")
            corrupt_file = archive.testzip()
            if corrupt_file is not None:
                raise BadZipFile(f"Corrupt ZIP member: {corrupt_file}")

        # Publish the ZIP only after the download and validation succeed.
        candidate.replace(destination)


def main():
    parser = argparse.ArgumentParser(description="Download a TfNSW timetable.")
    parser.add_argument("--metro", action="store_true", help="Download the Sydney Metro timetable.")
    args = parser.parse_args()
    api_key = os.environ.get("TFNSW_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("Set the TFNSW_API_KEY environment variable before running this script.")

    destination = METRO_TIMETABLE_PATH if args.metro else TIMETABLE_PATH
    url = METRO_TIMETABLE_URL if args.metro else TIMETABLE_URL
    try:
        download_timetable(api_key, destination, url=url)
    except HTTPError as error:
        raise SystemExit(f"Timetable download failed: HTTP {error.code}.") from None
    except URLError as error:
        raise SystemExit(f"Timetable download failed: {error.reason}.") from None
    except (BadZipFile, OSError) as error:
        raise SystemExit(f"Could not save the timetable ZIP: {error}") from None

    print(f"Saved the timetable ZIP to {destination}")


if __name__ == "__main__":
    main()
