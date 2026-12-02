import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import BadZipFile

from etl import refresh
from etl.load import refresh_timetable as rebuild_database


class RefreshTimetableTest(unittest.TestCase):
    def test_failed_download_skips_database_refresh(self):
        download_command = [sys.executable, "-m", "etl.download"]
        download_error = subprocess.CalledProcessError(1, download_command)

        with patch("etl.refresh.subprocess.run", side_effect=download_error) as run:
            exit_code = refresh.main([])

        self.assertEqual(exit_code, download_error.returncode)
        run.assert_called_once_with(
            download_command,
            cwd=Path(__file__).resolve().parents[1],
            check=True,
        )

    def test_invalid_zip_preserves_database(self):
        with TemporaryDirectory() as directory:
            database = Path(directory) / "transport.sqlite3"
            with closing(sqlite3.connect(database)) as connection:
                connection.execute("CREATE TABLE stops (stop_id TEXT PRIMARY KEY)")
                with connection:
                    connection.execute("INSERT INTO stops VALUES ('26401')")
            original_database = database.read_bytes()

            archive = Path(directory) / "invalid.zip"
            archive.write_bytes(b"Invalid timetable archive")

            with self.assertRaises(BadZipFile):
                rebuild_database(archive, database)

            self.assertEqual(database.read_bytes(), original_database)
