import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch
from zipfile import BadZipFile

import refresh_timetable
from load_timetable import refresh_timetable as rebuild_database


class RefreshTimetableTest(unittest.TestCase):
    def test_failed_download_skips_database_refresh(self):
        download_command = [sys.executable, "download_timetable.py"]
        download_error = subprocess.CalledProcessError(1, download_command)

        with patch("refresh_timetable.subprocess.run", side_effect=download_error) as run:
            exit_code = refresh_timetable.main()

        self.assertEqual(exit_code, download_error.returncode)
        run.assert_called_once_with(
            download_command,
            cwd=Path(refresh_timetable.__file__).resolve().parent,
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
