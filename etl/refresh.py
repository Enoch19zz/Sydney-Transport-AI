import argparse
import subprocess
import sys
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Download and reload a TfNSW timetable.")
    parser.add_argument("--metro", action="store_true", help="Refresh the Sydney Metro timetable.")
    args = parser.parse_args(argv)
    network = ["--metro"] if args.metro else []
    project_directory = Path(__file__).resolve().parents[1]
    try:
        subprocess.run(
            [sys.executable, "-m", "etl.download", *network],
            cwd=project_directory,
            check=True,
        )
        subprocess.run(
            [sys.executable, "-m", "etl.load", "--refresh", *network],
            cwd=project_directory,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        return error.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
