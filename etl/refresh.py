import subprocess
import sys
from pathlib import Path


def main():
    project_directory = Path(__file__).resolve().parents[1]
    try:
        subprocess.run(
            [sys.executable, "-m", "etl.download"],
            cwd=project_directory,
            check=True,
        )
        subprocess.run(
            [sys.executable, "-m", "etl.load", "--refresh"],
            cwd=project_directory,
            check=True,
        )
    except subprocess.CalledProcessError as error:
        return error.returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
