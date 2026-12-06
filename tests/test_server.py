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


def generated_test_data():
    markers = [
        {
            "id": "test:night-city:default-1:1732",
            "slug": "default-1",
            "name": "Default marker",
            "type": "1732",
            "defaultHidden": False,
            "lat": 1.0,
            "lng": 2.0,
            "regionId": "4795",
        },
        {
            "id": "test:night-city:917797:1732",
            "slug": "917797",
            "name": "Apartment",
            "type": "1732",
            "defaultHidden": False,
            "lat": 1.0,
            "lng": 2.0,
            "regionId": "4795",
        },
    ]
    return {}, {"markers": markers}, {}, {}, {}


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
                INSERT INTO marked_locations VALUES (115, '917797', 1, '2026-01-03');
                INSERT INTO custom_markers VALUES ('custom-1', 115, 'My marker', 'custom', 1, 2, '', 'created', 'updated');
                INSERT INTO marker_overrides VALUES (115, 'default-1', 'Edited', '1732', 1, 2, '4795', 'Details', 'updated');
                """
            )
            connection.commit()
            connection.close()

            legacy_data = generated_test_data()
            legacy_data[1]["markers"][1]["defaultHidden"] = True
            with (
                patch.object(server, "DATABASE_PATH", str(database_path)),
                patch.object(server, "generate_data", return_value=legacy_data),
            ):
                server.initialize_database()
                server.initialize_database()
                with server.connect() as db:
                    table_names = {
                        row["name"] for row in db.execute(
                            "SELECT name FROM sqlite_master WHERE type = 'table'"
                        )
                    }
                    override = server._find_location(db, 115, "default-1")
                    statuses = db.execute(
                        """SELECT id, important, hidden, completed, updated_at
                           FROM locations
                           WHERE id IN ('important-marker', 'unmarked-marker')
                           ORDER BY id"""
                    ).fetchall()
                    custom_marker = db.execute(
                        "SELECT * FROM locations WHERE id = 'custom-1'"
                    ).fetchone()
                    default_hidden = server._find_location(db, 115, "917797")

            self.assertNotIn("marked_locations", table_names)
            self.assertNotIn("custom_markers", table_names)
            self.assertNotIn("marker_overrides", table_names)
            self.assertIn("locations", table_names)
            self.assertTrue(override["is_modified"])
            self.assertEqual(default_hidden["hidden"], 1)
            self.assertEqual(default_hidden["important"], 1)
            self.assertEqual(
                json.loads(override["metadata_json"])["name"],
                "Edited",
            )
            self.assertEqual(json.loads(override["metadata_json"])["description"], "Details")
            self.assertEqual(
                [
                    (row["id"], row["important"], row["hidden"], row["completed"], row["updated_at"])
                    for row in statuses
                ],
                [
                    ("important-marker", 1, 0, 0, "2026-01-01"),
                    ("unmarked-marker", 0, 0, 0, "2026-01-02"),
                ],
            )
            self.assertEqual(json.loads(custom_marker["metadata_json"])["name"], "My marker")
            self.assertTrue(json.loads(custom_marker["metadata_json"])["custom"])
            self.assertEqual(custom_marker["locked"], 0)

    def test_locations_schema_migrates_custom_identity_and_default_locks(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            database_path = Path(temp_dir) / "night-city.db"
            connection = sqlite3.connect(database_path)
            connection.executescript(
                """
                CREATE TABLE locations (
                    id TEXT NOT NULL,
                    map_id INTEGER NOT NULL,
                    slug TEXT,
                    is_custom INTEGER NOT NULL DEFAULT 0,
                    important INTEGER NOT NULL DEFAULT 0,
                    hidden INTEGER NOT NULL DEFAULT 0,
                    completed INTEGER NOT NULL DEFAULT 0,
                    default_hidden INTEGER NOT NULL DEFAULT 0,
                    is_modified INTEGER NOT NULL DEFAULT 0,
                    metadata_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (map_id, id),
                    UNIQUE (map_id, slug)
                );
                CREATE INDEX idx_locations_map ON locations (map_id);
                INSERT INTO locations VALUES
                    ('builtin', 115, '123', 0, 1, 1, 1, 0, 1,
                     '{"name":"Built-in"}', 'created', 'updated');
                INSERT INTO locations VALUES
                    ('custom', 115, NULL, 1, 0, 0, 0, 0, 0,
                     '{"name":"Custom"}', 'created', 'updated');
                """
            )
            connection.commit()
            connection.close()

            with patch.object(server, "DATABASE_PATH", str(database_path)):
                with server.connect() as db:
                    server.create_locations_table(db)
                    columns = {
                        row["name"] for row in db.execute("PRAGMA table_info(locations)")
                    }
                    builtin = db.execute(
                        "SELECT * FROM locations WHERE id = 'builtin'"
                    ).fetchone()
                    custom = db.execute(
                        "SELECT * FROM locations WHERE id = 'custom'"
                    ).fetchone()

            self.assertIn("locked", columns)
            self.assertNotIn("is_custom", columns)
            self.assertEqual(builtin["locked"], 1)
            self.assertEqual(builtin["important"], 1)
            self.assertEqual(builtin["hidden"], 1)
            self.assertEqual(builtin["completed"], 1)
            self.assertEqual(builtin["is_modified"], 1)
            self.assertEqual(custom["locked"], 0)
            self.assertTrue(json.loads(custom["metadata_json"])["custom"])

    def test_startup_only_seeds_when_locations_table_is_empty(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server, "DATABASE_PATH", str(Path(temp_dir) / "night-city.db")),
                patch.object(server, "generate_data", return_value=generated_test_data()) as updater,
            ):
                server.initialize_database()
                updater.assert_called_once()
                updater.reset_mock()
                server.initialize_database()
                updater.assert_not_called()

    def test_updater_inserts_new_rows_without_overwriting_existing_locations(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            with (
                patch.object(server, "DATABASE_PATH", str(Path(temp_dir) / "night-city.db")),
                patch.object(server, "generate_data", return_value=generated_test_data()),
            ):
                server.initialize_database()
                with server.connect() as db:
                    row = server._find_location(db, 115, "default-1")
                    metadata = json.loads(row["metadata_json"])
                    metadata["name"] = "User-edited name"
                    db.execute(
                        """UPDATE locations SET important = 1, metadata_json = ?
                           WHERE map_id = 115 AND id = ?""",
                        (json.dumps(metadata), row["id"]),
                    )

                current, output, details, summary, sprite = generated_test_data()
                output["markers"].append({
                    "id": "test:night-city:new-location:1732",
                    "slug": "new-location",
                    "name": "New location",
                    "type": "1732",
                    "defaultHidden": False,
                    "lat": 3.0,
                    "lng": 4.0,
                    "regionId": "4795",
                })
                with patch.object(
                    server,
                    "generate_data",
                    return_value=(current, output, details, summary, sprite),
                ):
                    self.assertEqual(server.refresh_locations(), 1)

                with server.connect() as db:
                    existing = server._find_location(db, 115, "default-1")
                    added = server._find_location(db, 115, "new-location")
                self.assertEqual(json.loads(existing["metadata_json"])["name"], "User-edited name")
                self.assertEqual(existing["important"], 1)
                self.assertEqual(json.loads(added["metadata_json"])["name"], "New location")


class MarkerOverrideApiTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        database_path = Path(self.temp_dir.name) / "night-city.db"
        self.database_patcher = patch.object(server, "DATABASE_PATH", str(database_path))
        self.database_patcher.start()
        self.data_patcher = patch.object(server, "generate_data", return_value=generated_test_data())
        self.data_mock = self.data_patcher.start()
        server.initialize_database()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), server.ApiHandler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.base_url = f"http://127.0.0.1:{self.httpd.server_port}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join()
        self.data_patcher.stop()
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

    def test_locations_api_serves_default_and_custom_records_from_one_table(self):
        with server.connect() as db:
            server._insert_placeholder_location(db, 115, "old-orphan")
        status, response = self.request_json("GET", "/api/v1/locations?mapId=115")
        self.assertEqual(status, 200)
        default = next(location for location in response["locations"] if location["slug"] == "default-1")
        self.assertEqual(default["name"], "Default marker")
        self.assertEqual(default["type"], "1732")
        self.assertFalse(default["custom"])

        status, custom = self.request_json("POST", "/api/v1/user/custom-markers", {
            "mapId": 115,
            "name": "Custom location",
            "type": "1732",
            "lat": 3,
            "lng": 4,
            "notes": "Stored with its location metadata",
        })
        self.assertEqual(status, 201)
        self.assertTrue(custom["custom"])

        status, response = self.request_json("GET", "/api/v1/locations?mapId=115")
        self.assertEqual(status, 200)
        self.assertEqual(len(response["locations"]), 3)
        self.assertTrue(next(location for location in response["locations"] if location["id"] == custom["id"])["custom"])
        with server.connect() as db:
            table_names = {
                row["name"] for row in db.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
        self.assertIn("locations", table_names)
        self.assertNotIn("marked_locations", table_names)
        self.assertNotIn("custom_markers", table_names)
        self.assertNotIn("marker_overrides", table_names)

    def test_import_preserves_custom_location_progress_in_unified_row(self):
        custom_id = "custom:important"
        status, _response = self.request_json("POST", "/api/v1/user/import", {
            "mapId": 115,
            "important": [custom_id],
            "defaultHidden": {custom_id: False},
            "custom": [{
                "id": custom_id,
                "name": "Custom gig",
                "type": "1739",
                "lat": 0.3,
                "lng": -0.4,
                "notes": "Custom notes",
            }],
        })
        self.assertEqual(status, 200)
        _status, state = self.request_json("GET", "/api/v1/user/map-data/115")
        self.assertIn(custom_id, state["important"])
        _status, locations = self.request_json("GET", "/api/v1/locations?mapId=115")
        marker = next(location for location in locations["locations"] if location["id"] == custom_id)
        self.assertTrue(marker["custom"])
        self.assertTrue(marker["important"])
        self.assertEqual(marker["notes"], "Custom notes")

    def test_admin_locking_and_locked_pin_deletion_rules(self):
        _status, response = self.request_json("GET", "/api/v1/locations?mapId=115")
        default = next(location for location in response["locations"] if location["slug"] == "default-1")
        self.assertTrue(default["locked"])

        status, _response = self.request_json(
            "PUT",
            f"/api/v1/locations/{default['slug']}/lock",
            {"mapId": 115, "locked": False},
        )
        self.assertEqual(status, 403)
        status, _response = self.request_json(
            "DELETE",
            f"/api/v1/locations/{default['slug']}?mapId=115",
            {"mapId": 115},
        )
        self.assertEqual(status, 403)

        status, response = self.request_json(
            "PUT",
            f"/api/v1/locations/{default['slug']}/lock",
            {"mapId": 115, "locked": False, "adminPassword": "1234"},
        )
        self.assertEqual(status, 200)
        self.assertFalse(response["locked"])
        status, response = self.request_json(
            "DELETE",
            f"/api/v1/locations/{default['slug']}?mapId=115",
            {"mapId": 115},
        )
        self.assertEqual(status, 200)
        self.assertTrue(response["deleted"])

        status, locked_marker = self.request_json("POST", "/api/v1/user/custom-markers", {
            "mapId": 115,
            "name": "Locked custom location",
            "type": "1732",
            "lat": 3,
            "lng": 4,
        })
        self.assertEqual(status, 201)
        status, _response = self.request_json(
            "PUT",
            f"/api/v1/locations/{locked_marker['id']}/lock",
            {"mapId": 115, "locked": True, "adminPassword": "1234"},
        )
        self.assertEqual(status, 200)
        status, _response = self.request_json(
            "DELETE",
            f"/api/v1/user/custom-markers/{locked_marker['id']}?mapId=115",
            {"mapId": 115},
        )
        self.assertEqual(status, 403)
        status, response = self.request_json(
            "DELETE",
            f"/api/v1/user/custom-markers/{locked_marker['id']}?mapId=115",
            {"mapId": 115, "adminPassword": "1234"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(response["deleted"])

        status, response = self.request_json(
            "DELETE",
            "/api/v1/locations/917797?mapId=115",
            {"mapId": 115, "adminPassword": "1234"},
        )
        self.assertEqual(status, 200)
        self.assertTrue(response["deleted"])

    def test_custom_markers_start_unlocked_and_can_be_deleted(self):
        status, marker = self.request_json("POST", "/api/v1/user/custom-markers", {
            "mapId": 115,
            "name": "Custom location",
            "type": "1732",
            "lat": 3,
            "lng": 4,
        })
        self.assertEqual(status, 201)
        self.assertFalse(marker["locked"])

        status, response = self.request_json(
            "DELETE",
            f"/api/v1/user/custom-markers/{marker['id']}?mapId=115",
            {"mapId": 115},
        )
        self.assertEqual(status, 200)
        self.assertTrue(response["deleted"])

    def test_reset_clears_user_data_and_preserves_admin_password(self):
        with server.connect() as db:
            server._insert_placeholder_location(
                db,
                115,
                "marker-1",
                default_hidden=True,
            )
            db.execute(
                """UPDATE locations SET important = 1, completed = 1
                   WHERE map_id = 115 AND id = 'marker-1'"""
            )
            db.execute(
                """INSERT INTO locations
                   (id, map_id, slug, locked, important, hidden, completed,
                    default_hidden, is_modified, metadata_json, created_at, updated_at)
                   VALUES ('custom-1', 115, NULL, 0, 0, 0, 0, 0, 0,
                           '{"id":"custom-1","name":"My marker","custom":true}', 'created', 'updated')"""
            )
            default_row = server._insert_placeholder_location(db, 115, "marker-2")
            metadata = json.loads(default_row["metadata_json"])
            metadata.update({"name": "Edited", "type": "1732", "description": "Details"})
            db.execute(
                """UPDATE locations SET metadata_json = ?, is_modified = 1
                   WHERE map_id = 115 AND id = 'marker-2'""",
                (json.dumps(metadata),),
            )
            db.execute(
                "INSERT INTO app_settings (key, value) VALUES ('extra_setting', 'value')"
            )

        status, response = self.request_json("POST", "/api/v1/admin/reset", {})

        self.assertEqual(status, 200)
        self.assertEqual(response["reset"], True)
        self.assertGreaterEqual(response["deleted"]["locations"], 5)
        self.assertEqual(response["inserted"], 2)
        self.assertEqual(self.data_mock.call_count, 2)
        with server.connect() as db:
            remaining = db.execute("SELECT COUNT(*) FROM locations").fetchone()[0]
            settings = db.execute(
                "SELECT key, value FROM app_settings ORDER BY key"
            ).fetchall()
        self.assertEqual(remaining, 2)
        self.assertEqual([(row["key"], row["value"]) for row in settings], [("admin_password", "1234")])

    def test_marker_override_can_be_saved_and_imported(self):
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
            row = server._find_location(db, 115, location_id)
        self.assertEqual((row["important"], row["hidden"]), (0, 1))

        self.request_json("DELETE", f"/api/v1/user/locations/{location_id}/hidden")
        with server.connect() as db:
            row = server._find_location(db, 115, location_id)
        self.assertEqual((row["important"], row["hidden"]), (0, 0))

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
            row = server._find_location(db, 115, location_id)
        self.assertEqual((row["important"], row["hidden"]), (0, 0))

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
            row = server._find_location(db, 115, location_id)
        self.assertEqual((row["important"], row["hidden"], row["completed"]), (1, 1, 0))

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
            row = server._find_location(db, 115, location_id)
        self.assertEqual((row["important"], row["hidden"]), (1, 0))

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
            row = server._find_location(db, 115, "hidden-marker")
        self.assertEqual((row["important"], row["hidden"]), (0, 0))


if __name__ == "__main__":
    unittest.main()
