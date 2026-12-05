import json
import os
import re
import sqlite3
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlparse


DATABASE_PATH = os.environ.get("DATABASE_PATH", "/data/night-city.db")
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))
DEFAULT_MAP_ID = 115


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def connect():
    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    return connection


def initialize_database():
    os.makedirs(os.path.dirname(DATABASE_PATH), exist_ok=True)
    with connect() as db:
        db.executescript(
            """
            CREATE TABLE IF NOT EXISTS marked_locations (
                map_id INTEGER NOT NULL,
                location_id TEXT NOT NULL,
                important INTEGER NOT NULL DEFAULT 1 CHECK (important IN (0, 1)),
                hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1)),
                completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0, 1)),
                updated_at TEXT NOT NULL,
                PRIMARY KEY (map_id, location_id)
            );

            CREATE TABLE IF NOT EXISTS custom_markers (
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

            CREATE TABLE IF NOT EXISTS marker_overrides (
                map_id INTEGER NOT NULL,
                location_id TEXT NOT NULL,
                name TEXT NOT NULL,
                type_slug TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                updated_at TEXT NOT NULL,
                PRIMARY KEY (map_id, location_id)
            );

            CREATE TABLE IF NOT EXISTS app_settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            CREATE INDEX IF NOT EXISTS idx_marked_locations_map
                ON marked_locations (map_id);
            CREATE INDEX IF NOT EXISTS idx_custom_markers_map
                ON custom_markers (map_id);
            CREATE INDEX IF NOT EXISTS idx_marker_overrides_map
                ON marker_overrides (map_id);
            """
        )
        db.execute(
            "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('admin_password', '1234')"
        )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(marked_locations)")}
        if "found" in columns and "important" not in columns:
            db.execute("ALTER TABLE marked_locations RENAME COLUMN found TO important")
        elif "found" in columns and "important" in columns:
            raise RuntimeError("marked_locations contains both found and important columns")
        columns = {row["name"] for row in db.execute("PRAGMA table_info(marked_locations)")}
        if "hidden" not in columns:
            db.execute(
                "ALTER TABLE marked_locations ADD COLUMN hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1))"
            )
        columns = {row["name"] for row in db.execute("PRAGMA table_info(marked_locations)")}
        if "completed" not in columns:
            db.execute(
                "ALTER TABLE marked_locations ADD COLUMN completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0, 1))"
            )
        override_columns = {row["name"] for row in db.execute("PRAGMA table_info(marker_overrides)")}
        if {"latitude", "longitude", "region_id"} & override_columns:
            required_columns = {"map_id", "location_id", "name", "type_slug", "description", "updated_at"}
            if not required_columns.issubset(override_columns):
                raise RuntimeError("marker_overrides has an unsupported legacy schema")
            db.execute("DROP INDEX IF EXISTS idx_marker_overrides_map")
            db.execute("ALTER TABLE marker_overrides RENAME TO marker_overrides_legacy")
            db.execute(
                """CREATE TABLE marker_overrides (
                    map_id INTEGER NOT NULL,
                    location_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    type_slug TEXT NOT NULL,
                    description TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    PRIMARY KEY (map_id, location_id)
                )"""
            )
            db.execute(
                """INSERT INTO marker_overrides
                   (map_id, location_id, name, type_slug, description, updated_at)
                   SELECT map_id, location_id, name, type_slug, description, updated_at
                   FROM marker_overrides_legacy"""
            )
            db.execute("DROP TABLE marker_overrides_legacy")
            db.execute("CREATE INDEX idx_marker_overrides_map ON marker_overrides (map_id)")


def marker_from_row(row):
    return {
        "id": row["id"],
        "mapId": row["map_id"],
        "name": row["name"],
        "type": row["type_slug"],
        "lat": row["latitude"],
        "lng": row["longitude"],
        "notes": row["notes"],
        "regionId": None,
        "custom": True,
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    }


def validate_marker(payload, marker_id=None):
    name = str(payload.get("name", "")).strip()
    if not name:
        raise ValueError("name is required")
    if len(name) > 100:
        raise ValueError("name must be 100 characters or fewer")
    try:
        latitude = float(payload["lat"])
        longitude = float(payload["lng"])
    except (KeyError, TypeError, ValueError):
        raise ValueError("lat and lng must be numbers")
    return {
        "id": marker_id or str(payload.get("id") or f"custom:{uuid.uuid4().hex}"),
        "map_id": int(payload.get("mapId", DEFAULT_MAP_ID)),
        "name": name,
        "type_slug": str(payload.get("type") or "custom"),
        "latitude": latitude,
        "longitude": longitude,
        "notes": str(payload.get("notes") or "")[:500],
    }


def marker_override_from_row(row):
    return {
        "locationId": row["location_id"],
        "mapId": row["map_id"],
        "name": row["name"],
        "type": row["type_slug"],
        "description": row["description"],
        "updatedAt": row["updated_at"],
    }


def validate_marker_override(payload, location_id):
    location_id = str(location_id or "").strip()
    if not location_id:
        raise ValueError("locationId is required")
    name = str(payload.get("name", "")).strip()
    if not name:
        raise ValueError("name is required")
    if len(name) > 100:
        raise ValueError("name must be 100 characters or fewer")
    type_slug = str(payload.get("type") or "").strip()
    if not type_slug:
        raise ValueError("type is required")
    description = payload.get("description", "")
    if not isinstance(description, str):
        raise ValueError("description must be a string")
    if len(description) > 10000:
        raise ValueError("description must be 10000 characters or fewer")
    return {
        "map_id": int(payload.get("mapId", DEFAULT_MAP_ID)),
        "location_id": str(location_id),
        "name": name,
        "type_slug": type_slug,
        "description": description,
    }


class ApiHandler(BaseHTTPRequestHandler):
    server_version = "NightCityLocal/1.0"

    def log_message(self, format_string, *args):
        print(f"{self.address_string()} - {format_string % args}")

    def send_json(self, status, payload):
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def read_json(self):
        length = int(self.headers.get("Content-Length", "0"))
        if length > 2_000_000:
            raise ValueError("request body is too large")
        if length == 0:
            return {}
        return json.loads(self.rfile.read(length).decode("utf-8"))

    def route(self):
        parsed = urlparse(self.path)
        return parsed.path, parse_qs(parsed.query)

    def map_id_from(self, query, payload=None):
        if payload and "mapId" in payload:
            return int(payload["mapId"])
        return int(query.get("mapId", [DEFAULT_MAP_ID])[0])

    def do_GET(self):
        path, query = self.route()
        if path == "/healthz":
            return self.send_json(200, {"status": "ok"})

        match = re.fullmatch(r"/api/v1/user/map-data/(\d+)", path)
        if match:
            map_id = int(match.group(1))
            with connect() as db:
                rows = db.execute(
                    "SELECT location_id, important, hidden, completed FROM marked_locations WHERE map_id = ?",
                    (map_id,),
                ).fetchall()
            important = {row["location_id"]: True for row in rows if row["important"]}
            hidden = {row["location_id"]: True for row in rows if row["hidden"]}
            completed = {row["location_id"]: True for row in rows if row["completed"]}
            return self.send_json(200, {
                "important": important,
                "hidden": hidden,
                "hiddenOverrides": {row["location_id"]: bool(row["hidden"]) for row in rows},
                "completed": completed,
                "importantLocationsCount": len(important),
                "hiddenLocationsCount": len(hidden),
                "completedLocationsCount": len(completed),
                "hasPro": False,
                "trackedCategoryIds": [],
                "suggestions": [],
                "presets": None,
                "notes": [],
                "maxMarkedLocations": 100000,
                "profiles": [],
                "profileId": None,
            })

        if path == "/api/v1/user/custom-markers":
            map_id = self.map_id_from(query)
            with connect() as db:
                rows = db.execute(
                    "SELECT * FROM custom_markers WHERE map_id = ? ORDER BY created_at",
                    (map_id,),
                ).fetchall()
            return self.send_json(200, {"markers": [marker_from_row(row) for row in rows]})

        if path == "/api/v1/user/marker-overrides":
            map_id = self.map_id_from(query)
            with connect() as db:
                rows = db.execute(
                    "SELECT * FROM marker_overrides WHERE map_id = ? ORDER BY location_id",
                    (map_id,),
                ).fetchall()
            return self.send_json(200, {"overrides": [marker_override_from_row(row) for row in rows]})

        return self.send_json(404, {"error": "not found"})

    def do_PUT(self):
        path, query = self.route()
        completion_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)/completed", path)
        hidden_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)/hidden", path)
        location_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)", path)
        marker_match = re.fullmatch(r"/api/v1/user/custom-markers/([^/]+)", path)
        override_match = re.fullmatch(r"/api/v1/user/marker-overrides/([^/]+)", path)
        try:
            payload = self.read_json()
            if completion_match:
                location_id = unquote(completion_match.group(1))
                map_id = self.map_id_from(query, payload)
                is_completed = payload.get("completed")
                default_hidden = payload.get("defaultHidden")
                if not isinstance(is_completed, bool):
                    raise ValueError("completed must be a boolean")
                if not isinstance(default_hidden, bool):
                    raise ValueError("defaultHidden must be provided as a boolean")
                with connect() as db:
                    db.execute(
                        """INSERT INTO marked_locations
                           (map_id, location_id, important, hidden, completed, updated_at)
                           VALUES (?, ?, 0, ?, ?, ?)
                           ON CONFLICT(map_id, location_id)
                           DO UPDATE SET completed = excluded.completed, updated_at = excluded.updated_at""",
                        (map_id, location_id, int(default_hidden), int(is_completed), utc_now()),
                    )
                return self.send_json(200, {"locationId": location_id, "completed": is_completed})

            if location_match:
                location_id = unquote(location_match.group(1))
                map_id = self.map_id_from(query, payload)
                default_hidden = payload.get("defaultHidden", False)
                if "defaultHidden" not in payload or not isinstance(default_hidden, bool):
                    raise ValueError("defaultHidden must be provided as a boolean")
                with connect() as db:
                    db.execute(
                        """INSERT INTO marked_locations (map_id, location_id, important, hidden, updated_at)
                           VALUES (?, ?, 1, ?, ?)
                           ON CONFLICT(map_id, location_id)
                           DO UPDATE SET important = 1, updated_at = excluded.updated_at""",
                        (map_id, location_id, int(default_hidden), utc_now()),
                    )
                    row = db.execute(
                        "SELECT hidden FROM marked_locations WHERE map_id = ? AND location_id = ?",
                        (map_id, location_id),
                    ).fetchone()
                return self.send_json(200, {
                    "locationId": location_id,
                    "important": True,
                    "hiddenOverride": bool(row["hidden"]),
                })

            if hidden_match:
                location_id = unquote(hidden_match.group(1))
                map_id = self.map_id_from(query, payload)
                is_hidden = payload.get("hidden", True)
                if not isinstance(is_hidden, bool):
                    raise ValueError("hidden must be a boolean")
                with connect() as db:
                    db.execute(
                        """INSERT INTO marked_locations (map_id, location_id, important, hidden, updated_at)
                           VALUES (?, ?, 0, ?, ?)
                           ON CONFLICT(map_id, location_id)
                           DO UPDATE SET hidden = excluded.hidden, updated_at = excluded.updated_at""",
                        (map_id, location_id, int(is_hidden), utc_now()),
                    )
                return self.send_json(200, {"locationId": location_id, "hidden": is_hidden})

            if marker_match:
                marker_id = unquote(marker_match.group(1))
                marker = validate_marker(payload, marker_id)
                now = utc_now()
                with connect() as db:
                    existing = db.execute("SELECT created_at FROM custom_markers WHERE id = ?", (marker_id,)).fetchone()
                    if not existing:
                        return self.send_json(404, {"error": "custom marker not found"})
                    db.execute(
                        """UPDATE custom_markers
                           SET map_id = ?, name = ?, type_slug = ?, latitude = ?, longitude = ?, notes = ?, updated_at = ?
                           WHERE id = ?""",
                        (marker["map_id"], marker["name"], marker["type_slug"], marker["latitude"], marker["longitude"], marker["notes"], now, marker_id),
                    )
                    row = db.execute("SELECT * FROM custom_markers WHERE id = ?", (marker_id,)).fetchone()
                return self.send_json(200, marker_from_row(row))

            if override_match:
                location_id = unquote(override_match.group(1))
                override = validate_marker_override(payload, location_id)
                now = utc_now()
                with connect() as db:
                    db.execute(
                        """INSERT INTO marker_overrides
                           (map_id, location_id, name, type_slug, description, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?)
                           ON CONFLICT(map_id, location_id)
                           DO UPDATE SET name = excluded.name, type_slug = excluded.type_slug,
                               description = excluded.description,
                               updated_at = excluded.updated_at""",
                        (
                            override["map_id"], override["location_id"], override["name"], override["type_slug"],
                            override["description"], now,
                        ),
                    )
                    row = db.execute(
                        "SELECT * FROM marker_overrides WHERE map_id = ? AND location_id = ?",
                        (override["map_id"], location_id),
                    ).fetchone()
                return self.send_json(200, marker_override_from_row(row))
        except (ValueError, json.JSONDecodeError) as error:
            return self.send_json(400, {"error": str(error)})
        return self.send_json(404, {"error": "not found"})

    def do_POST(self):
        path, _query = self.route()
        try:
            payload = self.read_json()
            if path == "/api/v1/admin/login":
                password = payload.get("password")
                if not isinstance(password, str):
                    return self.send_json(401, {"error": "invalid password"})
                with connect() as db:
                    row = db.execute(
                        "SELECT value FROM app_settings WHERE key = 'admin_password'"
                    ).fetchone()
                if row is None:
                    return self.send_json(500, {"error": "admin password is not configured"})
                if password != row["value"]:
                    return self.send_json(401, {"error": "invalid password"})
                return self.send_json(200, {"admin": True})

            if path == "/api/v1/admin/password":
                current_password = payload.get("currentPassword")
                new_password = payload.get("newPassword")
                if not isinstance(current_password, str) or not isinstance(new_password, str) or not new_password:
                    return self.send_json(400, {"error": "current password and a non-empty new password are required"})
                with connect() as db:
                    row = db.execute(
                        "SELECT value FROM app_settings WHERE key = 'admin_password'"
                    ).fetchone()
                    if row is None:
                        return self.send_json(500, {"error": "admin password is not configured"})
                    if current_password != row["value"]:
                        return self.send_json(401, {"error": "invalid current password"})
                    db.execute(
                        "UPDATE app_settings SET value = ? WHERE key = 'admin_password'",
                        (new_password,),
                    )
                return self.send_json(200, {"updated": True})

            if path == "/api/v1/admin/reset":
                with connect() as db:
                    deleted = {
                        "markedLocations": db.execute("DELETE FROM marked_locations").rowcount,
                        "customMarkers": db.execute("DELETE FROM custom_markers").rowcount,
                        "markerOverrides": db.execute("DELETE FROM marker_overrides").rowcount,
                    }
                    db.execute("DELETE FROM app_settings WHERE key != 'admin_password'")
                return self.send_json(200, {"reset": True, "deleted": deleted})

            if path == "/api/v1/user/custom-markers":
                marker = validate_marker(payload)
                now = utc_now()
                with connect() as db:
                    db.execute(
                        """INSERT INTO custom_markers
                           (id, map_id, name, type_slug, latitude, longitude, notes, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (marker["id"], marker["map_id"], marker["name"], marker["type_slug"], marker["latitude"], marker["longitude"], marker["notes"], now, now),
                    )
                    row = db.execute("SELECT * FROM custom_markers WHERE id = ?", (marker["id"],)).fetchone()
                return self.send_json(201, marker_from_row(row))

            if path == "/api/v1/user/import":
                map_id = int(payload.get("mapId", DEFAULT_MAP_ID))
                important_values = payload.get("important", payload.get("found", []))
                if not isinstance(important_values, list):
                    raise ValueError("important must be an array")
                important = [str(value) for value in important_values]
                has_hidden = "hidden" in payload
                hidden_values = payload.get("hidden", [])
                if has_hidden and not isinstance(hidden_values, list):
                    raise ValueError("hidden must be an array")
                hidden = [str(value) for value in hidden_values]
                has_hidden_overrides = "hiddenOverrides" in payload
                hidden_override_values = payload.get("hiddenOverrides", {})
                if (
                    has_hidden_overrides
                    and (
                        not isinstance(hidden_override_values, dict)
                        or any(not isinstance(value, bool) for value in hidden_override_values.values())
                    )
                ):
                    raise ValueError("hiddenOverrides must map marker IDs to booleans")
                completed_values = payload.get("completed", [])
                if not isinstance(completed_values, list):
                    raise ValueError("completed must be an array")
                completed = list(dict.fromkeys(str(value) for value in completed_values))
                default_hidden_values = payload.get("defaultHidden")
                if (
                    not isinstance(default_hidden_values, dict)
                    or any(not isinstance(value, bool) for value in default_hidden_values.values())
                ):
                    raise ValueError("defaultHidden must map marker IDs to booleans")
                if any(location_id not in default_hidden_values for location_id in important):
                    raise ValueError("defaultHidden must include every important marker")
                if any(location_id not in default_hidden_values for location_id in completed):
                    raise ValueError("defaultHidden must include every completed marker")
                custom_values = payload.get("custom", [])
                if not isinstance(custom_values, list) or not all(isinstance(value, dict) for value in custom_values):
                    raise ValueError("custom must be an array of marker objects")
                markers = [validate_marker({**value, "mapId": map_id}, value.get("id")) for value in custom_values]
                override_values = None
                if "markerOverrides" in payload:
                    override_values = payload["markerOverrides"]
                    if not isinstance(override_values, list) or not all(isinstance(value, dict) for value in override_values):
                        raise ValueError("markerOverrides must be an array of override objects")
                    overrides = [
                        validate_marker_override({**value, "mapId": map_id}, value.get("locationId"))
                        for value in override_values
                    ]
                else:
                    overrides = []
                now = utc_now()
                with connect() as db:
                    db.execute(
                        "UPDATE marked_locations SET completed = 0, updated_at = ? WHERE map_id = ?",
                        (now, map_id),
                    )
                    if has_hidden or has_hidden_overrides:
                        statuses = {}
                        for location_id in important:
                            statuses[location_id] = [
                                1,
                                int(default_hidden_values.get(location_id, False)),
                            ]
                        if has_hidden_overrides:
                            for location_id, is_hidden in hidden_override_values.items():
                                statuses.setdefault(location_id, [
                                    0,
                                    int(default_hidden_values.get(location_id, False)),
                                ])[1] = int(is_hidden)
                        else:
                            for location_id in hidden:
                                statuses.setdefault(location_id, [
                                    0,
                                    int(default_hidden_values.get(location_id, False)),
                                ])[1] = 1
                        db.execute(
                            "UPDATE marked_locations SET important = 0, updated_at = ? WHERE map_id = ?",
                            (now, map_id),
                        )
                        for location_id, is_hidden in default_hidden_values.items():
                            db.execute(
                                "UPDATE marked_locations SET hidden = ? WHERE map_id = ? AND location_id = ?",
                                (int(is_hidden), map_id, location_id),
                            )
                        db.executemany(
                            """INSERT INTO marked_locations (map_id, location_id, important, hidden, updated_at)
                               VALUES (?, ?, ?, ?, ?)
                               ON CONFLICT(map_id, location_id)
                               DO UPDATE SET important = excluded.important, hidden = excluded.hidden,
                                   updated_at = excluded.updated_at""",
                            [
                                (map_id, location_id, flags[0], flags[1], now)
                                for location_id, flags in statuses.items()
                            ],
                        )
                    else:
                        db.execute(
                            "UPDATE marked_locations SET important = 0, updated_at = ? WHERE map_id = ?",
                            (now, map_id),
                        )
                        db.executemany(
                            """INSERT INTO marked_locations (map_id, location_id, important, hidden, updated_at)
                               VALUES (?, ?, 1, ?, ?)
                               ON CONFLICT(map_id, location_id)
                               DO UPDATE SET important = 1, updated_at = excluded.updated_at""",
                            [
                                (map_id, location_id, int(default_hidden_values.get(location_id, False)), now)
                                for location_id in important
                            ],
                        )
                    db.executemany(
                        """INSERT INTO marked_locations
                           (map_id, location_id, important, hidden, completed, updated_at)
                           VALUES (?, ?, 0, ?, 1, ?)
                           ON CONFLICT(map_id, location_id)
                           DO UPDATE SET completed = 1, updated_at = excluded.updated_at""",
                        [
                            (map_id, location_id, int(default_hidden_values.get(location_id, False)), now)
                            for location_id in completed
                        ],
                    )
                    db.execute("DELETE FROM custom_markers WHERE map_id = ?", (map_id,))
                    db.executemany(
                        """INSERT INTO custom_markers
                           (id, map_id, name, type_slug, latitude, longitude, notes, created_at, updated_at)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        [(marker["id"], map_id, marker["name"], marker["type_slug"], marker["latitude"], marker["longitude"], marker["notes"], now, now) for marker in markers],
                    )
                    if override_values is not None:
                        db.execute("DELETE FROM marker_overrides WHERE map_id = ?", (map_id,))
                        db.executemany(
                            """INSERT INTO marker_overrides
                               (map_id, location_id, name, type_slug, description, updated_at)
                               VALUES (?, ?, ?, ?, ?, ?)""",
                            [
                                (
                                    override["map_id"], override["location_id"], override["name"], override["type_slug"],
                                    override["description"], now,
                                )
                                for override in overrides
                            ],
                        )
                return self.send_json(200, {
                    "important": len(important),
                    "completed": len(completed),
                    "hidden": len(hidden) if has_hidden else None,
                    "customMarkers": len(markers),
                    "markerOverrides": len(overrides) if override_values is not None else None,
                })
        except (ValueError, json.JSONDecodeError, sqlite3.IntegrityError) as error:
            return self.send_json(400, {"error": str(error)})
        return self.send_json(404, {"error": "not found"})

    def do_DELETE(self):
        path, query = self.route()
        hidden_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)/hidden", path)
        location_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)", path)
        marker_match = re.fullmatch(r"/api/v1/user/custom-markers/([^/]+)", path)
        override_match = re.fullmatch(r"/api/v1/user/marker-overrides/([^/]+)", path)
        try:
            payload = self.read_json()
            map_id = self.map_id_from(query, payload)
            if location_match:
                location_id = unquote(location_match.group(1))
                with connect() as db:
                    db.execute(
                        "UPDATE marked_locations SET important = 0, updated_at = ? WHERE map_id = ? AND location_id = ?",
                        (utc_now(), map_id, location_id),
                    )
                    row = db.execute(
                        "SELECT hidden FROM marked_locations WHERE map_id = ? AND location_id = ?",
                        (map_id, location_id),
                    ).fetchone()
                return self.send_json(200, {
                    "locationId": location_id,
                    "important": False,
                    "hiddenOverride": bool(row["hidden"]) if row else None,
                })

            if path == "/api/v1/user/locations":
                with connect() as db:
                    cursor = db.execute(
                        "UPDATE marked_locations SET important = 0, updated_at = ? WHERE map_id = ? AND important = 1",
                        (utc_now(), map_id),
                    )
                return self.send_json(200, {"deleted": cursor.rowcount})

            if hidden_match:
                location_id = unquote(hidden_match.group(1))
                with connect() as db:
                    db.execute(
                        """INSERT INTO marked_locations (map_id, location_id, important, hidden, updated_at)
                           VALUES (?, ?, 0, 0, ?)
                           ON CONFLICT(map_id, location_id)
                           DO UPDATE SET hidden = 0, updated_at = excluded.updated_at""",
                        (map_id, location_id, utc_now()),
                    )
                return self.send_json(200, {"locationId": location_id, "hidden": False})

            if marker_match:
                marker_id = unquote(marker_match.group(1))
                with connect() as db:
                    cursor = db.execute("DELETE FROM custom_markers WHERE map_id = ? AND id = ?", (map_id, marker_id))
                    if cursor.rowcount:
                        db.execute(
                            "DELETE FROM marked_locations WHERE map_id = ? AND location_id = ?",
                            (map_id, marker_id),
                        )
                if cursor.rowcount == 0:
                    return self.send_json(404, {"error": "custom marker not found"})
                return self.send_json(200, {"id": marker_id, "deleted": True})

            if override_match:
                location_id = unquote(override_match.group(1))
                with connect() as db:
                    cursor = db.execute(
                        "DELETE FROM marker_overrides WHERE map_id = ? AND location_id = ?",
                        (map_id, location_id),
                    )
                return self.send_json(200, {"locationId": location_id, "deleted": cursor.rowcount > 0})
        except (ValueError, json.JSONDecodeError) as error:
            return self.send_json(400, {"error": str(error)})
        return self.send_json(404, {"error": "not found"})


if __name__ == "__main__":
    initialize_database()
    server = ThreadingHTTPServer((HOST, PORT), ApiHandler)
    print(f"Night City API listening on {HOST}:{PORT}; database={DATABASE_PATH}")
    server.serve_forever()
