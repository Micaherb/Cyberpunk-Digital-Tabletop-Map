import json
import sqlite3
import threading
import tempfile
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.request import Request, urlopen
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
                CREATE TABLE marker_overrides (
                    map_id INTEGER NOT NULL,
                    location_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    type_slug TEXT NOT NULL,
                    latitude REAL NOT NULL,
                    longitude REAL NOT NULL,
                    region_id TEXT,
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (map_id, location_id)
                );
                INSERT INTO marked_locations VALUES (115, 'important-marker', 1, '2026-01-01');
                INSERT INTO marked_locations VALUES (115, 'unmarked-marker', 0, '2026-01-02');
                INSERT INTO custom_markers VALUES ('custom-1', 115, 'My marker', 'custom', 1, 2, '', 'created', 'updated');
                INSERT INTO marker_overrides VALUES (115, 'default-1', 'Edited', '1732', 1, 2, '4795', 'Details', 'updated');
                """
            )
            connection.commit()
            connection.close()

            with patch.object(server, "DATABASE_PATH", str(database_path)):
                server.initialize_database()
                server.initialize_database()
                with server.connect() as db:
                    columns = {row["name"] for row in db.execute("PRAGMA table_info(marked_locations)")}
                    override_table = db.execute(
                        "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'marker_overrides'"
                    ).fetchone()
                    override_columns = {row["name"] for row in db.execute("PRAGMA table_info(marker_overrides)")}
                    override = db.execute(
                        "SELECT map_id, location_id, name, type_slug, description, updated_at FROM marker_overrides"
                    ).fetchone()
                    statuses = db.execute(
                        "SELECT location_id, important, updated_at FROM marked_locations ORDER BY location_id"
                    ).fetchall()
                    custom_markers = db.execute("SELECT id, name FROM custom_markers").fetchall()

            self.assertIn("important", columns)
            self.assertNotIn("found", columns)
            self.assertIsNotNone(override_table)
            self.assertNotIn("latitude", override_columns)
            self.assertNotIn("longitude", override_columns)
            self.assertNotIn("region_id", override_columns)
            self.assertEqual(
                tuple(override),
                (115, "default-1", "Edited", "1732", "Details", "updated"),
            )
            self.assertEqual(
                [(row["location_id"], row["important"], row["updated_at"]) for row in statuses],
                [
                    ("important-marker", 1, "2026-01-01"),
                    ("unmarked-marker", 0, "2026-01-02"),
                ],
            )
            self.assertEqual([(row["id"], row["name"]) for row in custom_markers], [("custom-1", "My marker")])


class MarkerOverrideApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "night-city.db"
        self.database_patcher = patch.object(server, "DATABASE_PATH", str(database_path))
        self.database_patcher.start()
        server.initialize_database()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.ApiHandler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.database_patcher.stop()
        self.temp_dir.cleanup()

    def request_json(self, method, path, payload=None):
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        request = Request(
            f"{self.base_url}{path}",
            data=body,
            method=method,
            headers={"Content-Type": "application/json"},
        )
        with urlopen(request) as response:
            return response.status, json.loads(response.read())

    def test_marker_override_can_be_saved_imported_and_reset(self):
        override = {
            "mapId": 115,
            "name": "Edited Apartment",
            "type": "1732",
            "description": "**Updated description**",
        }
        status, saved = self.request_json("PUT", "/api/v1/user/marker-overrides/917797", override)
        self.assertEqual(status, 200)
        self.assertEqual(saved["locationId"], "917797")
        self.assertEqual(saved["description"], override["description"])
        self.assertNotIn("lat", saved)
        self.assertNotIn("lng", saved)
        self.assertNotIn("regionId", saved)

        status, listed = self.request_json("GET", "/api/v1/user/marker-overrides?mapId=115")
        self.assertEqual(status, 200)
        self.assertEqual(listed["overrides"], [saved])

        status, imported = self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [],
            "custom": [],
            "markerOverrides": [saved],
        })
        self.assertEqual(status, 200)
        self.assertEqual(imported["markerOverrides"], 1)

        self.request_json("POST", "/api/v1/user/import", {"mapId": 115, "important": [], "custom": []})
        _status, listed = self.request_json("GET", "/api/v1/user/marker-overrides?mapId=115")
        self.assertEqual(len(listed["overrides"]), 1)
        self.assertEqual(listed["overrides"][0]["name"], override["name"])

        status, reset = self.request_json("DELETE", "/api/v1/user/marker-overrides/917797?mapId=115")
        self.assertEqual(status, 200)
        self.assertTrue(reset["deleted"])
        _status, listed = self.request_json("GET", "/api/v1/user/marker-overrides?mapId=115")
        self.assertEqual(listed["overrides"], [])


if __name__ == "__main__":
    unittest.main()
