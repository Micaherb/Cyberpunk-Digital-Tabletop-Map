import json
import sqlite3
import threading
import tempfile
import unittest
from pathlib import Path
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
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
                        "SELECT location_id, important, hidden, completed, updated_at FROM marked_locations ORDER BY location_id"
                    ).fetchall()
                    custom_markers = db.execute("SELECT id, name FROM custom_markers").fetchall()

            self.assertIn("important", columns)
            self.assertIn("hidden", columns)
            self.assertIn("completed", columns)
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
                [
                    (row["location_id"], row["important"], row["hidden"], row["completed"], row["updated_at"])
                    for row in statuses
                ],
                [
                    ("important-marker", 1, 0, 0, "2026-01-01"),
                    ("unmarked-marker", 0, 0, 0, "2026-01-02"),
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
        try:
            with urlopen(request) as response:
                return response.status, json.loads(response.read())
        except HTTPError as response:
            with response:
                return response.code, json.loads(response.read())

    def test_admin_login_uses_password_from_database(self):
        status, response = self.request_json("POST", "/api/v1/admin/login", {"password": "1234"})
        self.assertEqual(status, 200)
        self.assertTrue(response["admin"])

        status, response = self.request_json("POST", "/api/v1/admin/login", {"password": "wrong"})
        self.assertEqual(status, 401)
        self.assertEqual(response["error"], "invalid password")

        with server.connect() as db:
            db.execute(
                "UPDATE app_settings SET value = ? WHERE key = 'admin_password'",
                ("4321",),
            )
        status, _response = self.request_json("POST", "/api/v1/admin/login", {"password": "1234"})
        self.assertEqual(status, 401)
        status, response = self.request_json("POST", "/api/v1/admin/login", {"password": "4321"})
        self.assertEqual(status, 200)
        self.assertTrue(response["admin"])

    def test_admin_password_can_be_updated_with_current_password(self):
        status, response = self.request_json(
            "POST",
            "/api/v1/admin/password",
            {"currentPassword": "1234", "newPassword": "new-secret"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(response["updated"])

        with server.connect() as db:
            row = db.execute(
                "SELECT value FROM app_settings WHERE key = 'admin_password'"
            ).fetchone()
        self.assertEqual(row["value"], "new-secret")

        status, _response = self.request_json("POST", "/api/v1/admin/login", {"password": "1234"})
        self.assertEqual(status, 401)
        status, response = self.request_json("POST", "/api/v1/admin/login", {"password": "new-secret"})
        self.assertEqual(status, 200)
        self.assertTrue(response["admin"])

    def test_admin_password_update_rejects_wrong_or_empty_passwords(self):
        status, response = self.request_json(
            "POST",
            "/api/v1/admin/password",
            {"currentPassword": "wrong", "newPassword": "new-secret"},
        )
        self.assertEqual(status, 401)
        self.assertEqual(response["error"], "invalid current password")

        status, response = self.request_json(
            "POST",
            "/api/v1/admin/password",
            {"currentPassword": "1234", "newPassword": ""},
        )
        self.assertEqual(status, 400)
        self.assertIn("new password", response["error"])
        with server.connect() as db:
            row = db.execute(
                "SELECT value FROM app_settings WHERE key = 'admin_password'"
            ).fetchone()
        self.assertEqual(row["value"], "1234")

    def test_reset_clears_user_data_and_preserves_admin_password(self):
        with server.connect() as db:
            db.execute(
                """INSERT INTO marked_locations
                   (map_id, location_id, important, hidden, completed, updated_at)
                   VALUES (115, 'marker-1', 1, 1, 1, 'updated')"""
            )
            db.execute(
                """INSERT INTO custom_markers
                   (id, map_id, name, type_slug, latitude, longitude, notes, created_at, updated_at)
                   VALUES ('custom-1', 115, 'My marker', 'custom', 1, 2, '', 'created', 'updated')"""
            )
            db.execute(
                """INSERT INTO marker_overrides
                   (map_id, location_id, name, type_slug, description, updated_at)
                   VALUES (115, 'marker-2', 'Edited', '1732', 'Details', 'updated')"""
            )
            db.execute(
                "INSERT INTO app_settings (key, value) VALUES ('extra_setting', 'value')"
            )

        status, response = self.request_json("POST", "/api/v1/admin/reset", {})

        self.assertEqual(status, 200)
        self.assertEqual(response, {
            "reset": True,
            "deleted": {
                "markedLocations": 1,
                "customMarkers": 1,
                "markerOverrides": 1,
            },
        })
        with server.connect() as db:
            remaining = {
                table: db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                for table in ("marked_locations", "custom_markers", "marker_overrides")
            }
            settings = db.execute(
                "SELECT key, value FROM app_settings ORDER BY key"
            ).fetchall()
        self.assertEqual(remaining, {
            "marked_locations": 0,
            "custom_markers": 0,
            "marker_overrides": 0,
        })
        self.assertEqual([(row["key"], row["value"]) for row in settings], [("admin_password", "1234")])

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
            "defaultHidden": {},
            "custom": [],
            "markerOverrides": [saved],
        })
        self.assertEqual(status, 200)
        self.assertEqual(imported["markerOverrides"], 1)

        self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [],
            "defaultHidden": {},
            "custom": [],
        })
        _status, listed = self.request_json("GET", "/api/v1/user/marker-overrides?mapId=115")
        self.assertEqual(len(listed["overrides"]), 1)
        self.assertEqual(listed["overrides"][0]["name"], override["name"])

        status, reset = self.request_json("DELETE", "/api/v1/user/marker-overrides/917797?mapId=115")
        self.assertEqual(status, 200)
        self.assertTrue(reset["deleted"])
        _status, listed = self.request_json("GET", "/api/v1/user/marker-overrides?mapId=115")
        self.assertEqual(listed["overrides"], [])

    def test_important_and_hidden_flags_preserve_each_other(self):
        location_id = "default-marker"
        self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}",
            {"mapId": 115, "defaultHidden": False},
        )
        self.request_json("PUT", f"/api/v1/user/locations/{location_id}/hidden", {"mapId": 115})

        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertIn(location_id, state["important"])
        self.assertIn(location_id, state["hidden"])

        self.request_json("DELETE", f"/api/v1/user/locations/{location_id}")
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertNotIn(location_id, state["important"])
        self.assertIn(location_id, state["hidden"])
        with server.connect() as db:
            row = db.execute(
                "SELECT important, hidden FROM marked_locations WHERE map_id = 115 AND location_id = ?",
                (location_id,),
            ).fetchone()
        self.assertEqual(tuple(row), (0, 1))

        self.request_json("DELETE", f"/api/v1/user/locations/{location_id}/hidden")
        with server.connect() as db:
            row = db.execute(
                "SELECT important, hidden FROM marked_locations WHERE map_id = 115 AND location_id = ?",
                (location_id,),
            ).fetchone()
        self.assertEqual(tuple(row), (0, 0))

        self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}",
            {"mapId": 115, "defaultHidden": False},
        )
        self.request_json("PUT", f"/api/v1/user/locations/{location_id}/hidden", {"mapId": 115})
        self.request_json("DELETE", f"/api/v1/user/locations/{location_id}/hidden")
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertIn(location_id, state["important"])
        self.assertNotIn(location_id, state["hidden"])

        self.request_json("PUT", f"/api/v1/user/locations/{location_id}/hidden", {"mapId": 115})
        self.request_json("DELETE", "/api/v1/user/locations?mapId=115")
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertNotIn(location_id, state["important"])
        self.assertIn(location_id, state["hidden"])

        self.request_json("DELETE", f"/api/v1/user/locations/{location_id}/hidden")
        with server.connect() as db:
            row = db.execute(
                "SELECT important, hidden FROM marked_locations WHERE map_id = 115 AND location_id = ?",
                (location_id,),
            ).fetchone()
        self.assertEqual(tuple(row), (0, 0))

    def test_completion_is_persisted_independently_and_preserves_defaults(self):
        location_id = "job-marker"
        status, response = self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}/completed",
            {"mapId": 115, "completed": True},
        )
        self.assertEqual(status, 400)
        self.assertIn("defaultHidden", response["error"])

        status, saved = self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}/completed",
            {"mapId": 115, "completed": True, "defaultHidden": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(saved["completed"])

        status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertEqual(status, 200)
        self.assertEqual(state["completed"], {location_id: True})
        self.assertIn(location_id, state["hidden"])
        self.assertNotIn(location_id, state["important"])

        self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}",
            {"mapId": 115, "defaultHidden": True},
        )
        self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}/completed",
            {"mapId": 115, "completed": False, "defaultHidden": True},
        )
        with server.connect() as db:
            row = db.execute(
                "SELECT important, hidden, completed FROM marked_locations WHERE map_id = 115 AND location_id = ?",
                (location_id,),
            ).fetchone()
        self.assertEqual(tuple(row), (1, 1, 0))

    def test_import_restores_and_clears_completed_markers(self):
        location_id = "job-marker"
        status, imported = self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [location_id],
            "completed": [location_id],
            "hiddenOverrides": {location_id: True},
            "defaultHidden": {location_id: True},
            "custom": [],
        })
        self.assertEqual(status, 200)
        self.assertEqual(imported["completed"], 1)

        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertIn(location_id, state["completed"])
        self.assertIn(location_id, state["important"])
        self.assertIn(location_id, state["hidden"])

        self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [],
            "completed": [],
            "hiddenOverrides": {location_id: True},
            "defaultHidden": {location_id: True},
            "custom": [],
        })
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertNotIn(location_id, state["completed"])
        self.assertNotIn(location_id, state["important"])
        self.assertIn(location_id, state["hidden"])

    def test_importance_row_copies_default_hidden_and_db_override_wins(self):
        location_id = "job-marker"
        status, _response = self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}",
            {"mapId": 115},
        )
        self.assertEqual(status, 400)

        status, saved = self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}",
            {"mapId": 115, "defaultHidden": True},
        )
        self.assertEqual(status, 200)
        self.assertTrue(saved["hiddenOverride"])

        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertIn(location_id, state["hidden"])
        self.assertTrue(state["hiddenOverrides"][location_id])

        self.request_json(
            "PUT",
            f"/api/v1/user/locations/{location_id}/hidden",
            {"mapId": 115, "hidden": False},
        )
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertNotIn(location_id, state["hidden"])
        self.assertFalse(state["hiddenOverrides"][location_id])

        with server.connect() as db:
            row = db.execute(
                "SELECT important, hidden FROM marked_locations WHERE map_id = 115 AND location_id = ?",
                (location_id,),
            ).fetchone()
        self.assertEqual(tuple(row), (1, 0))

    def test_import_restores_explicit_false_hidden_overrides(self):
        status, _response = self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [],
            "hidden": [],
            "hiddenOverrides": {"job-marker": False, "hidden-marker": True},
            "defaultHidden": {"job-marker": True},
            "custom": [],
        })
        self.assertEqual(status, 200)
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertNotIn("job-marker", state["hidden"])
        self.assertIn("hidden-marker", state["hidden"])
        self.assertFalse(state["hiddenOverrides"]["job-marker"])
        self.assertTrue(state["hiddenOverrides"]["hidden-marker"])

    def test_import_restores_hidden_flags_and_preserves_them_for_legacy_backups(self):
        self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": ["important-marker"],
            "hidden": ["hidden-marker"],
            "defaultHidden": {"important-marker": False, "hidden-marker": False},
            "custom": [],
        })
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertIn("important-marker", state["important"])
        self.assertIn("hidden-marker", state["hidden"])
        self.assertNotIn("important-marker", state["hidden"])

        self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": ["new-important-marker"],
            "defaultHidden": {"new-important-marker": False},
            "custom": [],
        })
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertNotIn("important-marker", state["important"])
        self.assertIn("new-important-marker", state["important"])
        self.assertIn("hidden-marker", state["hidden"])

        self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [],
            "hidden": [],
            "defaultHidden": {
                "important-marker": False,
                "new-important-marker": False,
                "hidden-marker": False,
            },
            "custom": [],
        })
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertEqual(state["important"], {})
        self.assertEqual(state["hidden"], {})
        with server.connect() as db:
            row = db.execute(
                "SELECT important, hidden FROM marked_locations WHERE map_id = 115 AND location_id = ?",
                ("hidden-marker",),
            ).fetchone()
        self.assertEqual(tuple(row), (0, 0))


if __name__ == "__main__":
    unittest.main()
