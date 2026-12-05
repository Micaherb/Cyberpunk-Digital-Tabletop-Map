import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from service import server


class DatabaseMigrationTests(unittest.TestCase):
    def test_found_column_migrates_to_important_without_losing_data(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "night-city.db"
            connection = sqlite3.connect(database_path)
            connection.executescript(
                """
                CREATE TABLE marked_locations (
                    map_id INTEGER NOT NULL,
                    location_id TEXT NOT NULL,
                    found INTEGER NOT NULL DEFAULT 1 CHECK (found IN (0, 1)),
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (map_id, location_id)
                );
                CREATE TABLE custom_markers (
                    id TEXT PRIMARY KEY,
                    map_id INTEGER NOT NULL,
                    name TEXT NOT NULL,
                    type_slug TEXT NOT NULL DEFAULT 'custom',
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    notes TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                INSERT INTO marked_locations VALUES (115, 'important-marker', 1, '2026-01-01');
                INSERT INTO marked_locations VALUES (115, 'unmarked-marker', 0, '2026-01-02');
                INSERT INTO custom_markers VALUES ('custom-1', 115, 'My marker', 'custom', 1, 2, '', 'created', 'updated');
                """
            )
            connection.commit()
            connection.close()

            with patch.object(server, "DATABASE_PATH", str(database_path)):
                server.initialize_database()
                server.initialize_database()
                with server.connect() as db:
                    columns = {row["name"] for row in db.execute("PRAGMA table_info(marked_locations)")}
                    statuses = db.execute(
                        "SELECT location_id, important, updated_at FROM marked_locations ORDER BY location_id"
                    ).fetchall()
                    custom_markers = db.execute("SELECT id, name FROM custom_markers").fetchall()

            self.assertIn("important", columns)
            self.assertNotIn("found", columns)
            self.assertEqual(
                [(row["location_id"], row["important"], row["updated_at"]) for row in statuses],
                [
                    ("important-marker", 1, "2026-01-01"),
                    ("unmarked-marker", 0, "2026-01-02"),
                ],
            )
            self.assertEqual([(row["id"], row["name"]) for row in custom_markers], [("custom-1", "My marker")])


if __name__ == "__main__":
    unittest.main()
