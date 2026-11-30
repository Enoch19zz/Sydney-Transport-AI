import subprocess
import sys
from pathlib import Path


def main():
    project_directory = Path(__file__).resolve().parent
    try:
        subprocess.run(
            [sys.executable, "download_timetable.py"],
            cwd=project_directory,
            check=True,
        )
        subprocess.run(
            [sys.executable, "load_timetable.py", "--refresh"],
            cwd=project_directory,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        return error.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
