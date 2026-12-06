import hmac
import json
import os
import re
import sqlite3
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


PROJECT_ROOT = Path(os.environ.get("PROJECT_ROOT", str(Path(__file__).resolve().parents[1])))
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from service.location_store import (
    create_locations_table,
    insert_custom_location,
    insert_default_locations,
    location_from_row,
)
from tools.update_mapgenie_data import generate_data


DATABASE_PATH = os.environ.get("DATABASE_PATH", "/data/night-city.db")
HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8000"))
DEFAULT_MAP_ID = 115


def utc_now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect():
    database_dir = os.path.dirname(DATABASE_PATH)
    if database_dir:
        os.makedirs(database_dir, exist_ok=True)
    connection = sqlite3.connect(DATABASE_PATH, timeout=10)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA journal_mode = WAL")
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _table_exists(db, table_name):
    return db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone() is not None


def _location_key(row):
    return str(row["slug"] or row["id"])


def _find_location(db, map_id, location_key):
    location_key = str(location_key)
    return db.execute(
        """SELECT * FROM locations
           WHERE map_id = ? AND (slug = ? OR id = ?)
           LIMIT 1""",
        (map_id, location_key, location_key),
    ).fetchone()


def _is_custom_location(row):
    return bool(row and location_from_row(row)["custom"])


def _is_admin_request(db, payload):
    password = payload.get("adminPassword")
    if not isinstance(password, str):
        return False
    row = db.execute(
        "SELECT value FROM app_settings WHERE key = 'admin_password'"
    ).fetchone()
    return bool(
        row
        and hmac.compare_digest(password.encode("utf-8"), row["value"].encode("utf-8"))
    )


def _insert_placeholder_location(
    db,
    map_id,
    location_id,
    *,
    metadata=None,
    default_hidden=False,
):
    location_id = str(location_id)
    now = utc_now()
    db.execute(
        """INSERT OR IGNORE INTO locations
           (id, map_id, slug, locked, important, hidden, completed,
            default_hidden, is_modified, metadata_json, created_at, updated_at)
           VALUES (?, ?, NULL, 0, 0, ?, 0, ?, 0, ?, ?, ?)""",
        (
            location_id,
            map_id,
            int(default_hidden),
            int(default_hidden),
            json.dumps(metadata or {"id": location_id, "name": location_id}, ensure_ascii=False),
            now,
            now,
        ),
    )
    return db.execute(
        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
        (map_id, location_id),
    ).fetchone()


def _migrate_legacy_data(db):
    if _table_exists(db, "custom_markers"):
        columns = {row["name"] for row in db.execute("PRAGMA table_info(custom_markers)")}
        required = {"id", "map_id", "name", "type_slug", "latitude", "longitude", "notes"}
        if not required.issubset(columns):
            raise RuntimeError("custom_markers has an unsupported legacy schema")
        for row in db.execute("SELECT * FROM custom_markers").fetchall():
            metadata = {
                "id": row["id"],
                "name": row["name"],
                "custom": True,
                "type": row["type_slug"],
                "lat": row["latitude"],
                "lng": row["longitude"],
                "regionId": row["region_id"] if "region_id" in columns else None,
                "description": row["notes"],
                "linkedLocationIds": [],
                "media": [],
                "tags": [],
                "iconSlug": None,
                "checklistTaskId": None,
                "wikiPage": None,
            }
            now = row["updated_at"] if "updated_at" in columns else utc_now()
            created_at = row["created_at"] if "created_at" in columns else now
            db.execute(
                """INSERT OR IGNORE INTO locations
                   (id, map_id, slug, locked, important, hidden, completed,
                    default_hidden, is_modified, metadata_json, created_at, updated_at)
                   VALUES (?, ?, NULL, 0, 0, 0, 0, 0, 0, ?, ?, ?)""",
                (
                    str(row["id"]),
                    row["map_id"],
                    json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                    created_at,
                    now,
                )
            )

    if _table_exists(db, "marked_locations"):
        columns = {row["name"] for row in db.execute("PRAGMA table_info(marked_locations)")}
        if not {"map_id", "location_id"}.issubset(columns):
            raise RuntimeError("marked_locations has an unsupported legacy schema")
        importance_column = "important" if "important" in columns else "found" if "found" in columns else None
        if importance_column is None:
            raise RuntimeError("marked_locations has no importance column")
        hidden_expression = "hidden" if "hidden" in columns else "NULL"
        completed_expression = "completed" if "completed" in columns else "0"
        updated_expression = "updated_at" if "updated_at" in columns else "''"
        rows = db.execute(
            f"""SELECT map_id, location_id, {importance_column} AS important,
                       {hidden_expression} AS hidden, {completed_expression} AS completed,
                       {updated_expression} AS updated_at
                FROM marked_locations"""
        ).fetchall()
        for row in rows:
            location = _find_location(db, row["map_id"], row["location_id"])
            if location is None:
                location = _insert_placeholder_location(db, row["map_id"], row["location_id"])
            db.execute(
                """UPDATE locations SET important = ?, hidden = ?, completed = ?,
                   updated_at = ? WHERE map_id = ? AND id = ?""",
                (
                    int(bool(row["important"])),
                    int(bool(row["hidden"])) if row["hidden"] is not None else int(location["hidden"]),
                    int(bool(row["completed"])),
                    row["updated_at"] or utc_now(),
                    row["map_id"],
                    location["id"],
                ),
            )

    if _table_exists(db, "marker_overrides"):
        columns = {row["name"] for row in db.execute("PRAGMA table_info(marker_overrides)")}
        required = {"map_id", "location_id", "name", "type_slug", "description"}
        if not required.issubset(columns):
            raise RuntimeError("marker_overrides has an unsupported legacy schema")
        for override in db.execute("SELECT * FROM marker_overrides").fetchall():
            location = _find_location(db, override["map_id"], override["location_id"])
            if location is None:
                location = _insert_placeholder_location(
                    db,
                    override["map_id"],
                    override["location_id"],
                )
            metadata = json.loads(location["metadata_json"])
            metadata.update({
                "name": override["name"],
                "type": override["type_slug"],
                "description": override["description"],
            })
            if {"latitude", "longitude"}.issubset(columns):
                metadata["lat"] = override["latitude"]
                metadata["lng"] = override["longitude"]
            if "region_id" in columns:
                metadata["regionId"] = override["region_id"]
            db.execute(
                """UPDATE locations SET metadata_json = ?, is_modified = 1, updated_at = ?
                   WHERE map_id = ? AND id = ?""",
                (
                    json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                    override["updated_at"] if "updated_at" in columns else utc_now(),
                    override["map_id"],
                    location["id"],
                ),
            )

    for table in ("marked_locations", "custom_markers", "marker_overrides"):
        if _table_exists(db, table):
            db.execute(f"DROP TABLE {table}")


def refresh_locations(*, replace=False):
    _current, output, details, _summary, _sprite = generate_data(PROJECT_ROOT)
    with connect() as db:
        create_locations_table(db)
        if replace:
            db.execute("DELETE FROM locations")
        return insert_default_locations(db, output["markers"], details, DEFAULT_MAP_ID)


def initialize_database():
    with connect() as db:
        create_locations_table(db)
        db.execute(
            "CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
        )
        db.execute(
            "INSERT OR IGNORE INTO app_settings (key, value) VALUES ('admin_password', '1234')"
        )
        location_count = db.execute("SELECT COUNT(*) FROM locations").fetchone()[0]

    if location_count == 0:
        refresh_locations()

    with connect() as db:
        _migrate_legacy_data(db)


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
        "id": str(marker_id or payload.get("id") or f"custom:{uuid.uuid4().hex}"),
        "map_id": int(payload.get("mapId", DEFAULT_MAP_ID)),
        "name": name,
        "type": str(payload.get("type") or "custom"),
        "latitude": latitude,
        "longitude": longitude,
        "notes": str(payload.get("notes") or "")[:500],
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
        "location_id": location_id,
        "name": name,
        "type": type_slug,
        "description": description,
    }


def _custom_marker_from_row(row):
    marker = location_from_row(row)
    marker.update({
        "lat": marker.get("lat"),
        "lng": marker.get("lng"),
        "notes": marker.get("description", ""),
        "createdAt": row["created_at"],
        "updatedAt": row["updated_at"],
    })
    return marker


def _override_from_row(row):
    location = location_from_row(row)
    return {
        "locationId": _location_key(row),
        "mapId": row["map_id"],
        "name": location.get("name", ""),
        "type": location.get("type", ""),
        "description": location.get("description", ""),
        "updatedAt": row["updated_at"],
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

        map_match = re.fullmatch(r"/api/v1/user/map-data/(\d+)", path)
        if map_match:
            map_id = int(map_match.group(1))
            with connect() as db:
                rows = db.execute(
                    "SELECT * FROM locations WHERE map_id = ? ORDER BY created_at, id",
                    (map_id,),
                ).fetchall()
            keys = {_location_key(row): row for row in rows}
            important = {key: True for key, row in keys.items() if row["important"]}
            hidden = {key: True for key, row in keys.items() if row["hidden"]}
            completed = {key: True for key, row in keys.items() if row["completed"]}
            return self.send_json(200, {
                "important": important,
                "hidden": hidden,
                "hiddenOverrides": {key: bool(row["hidden"]) for key, row in keys.items()},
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

        if path == "/api/v1/locations":
            map_id = self.map_id_from(query)
            with connect() as db:
                rows = db.execute(
                    """SELECT * FROM locations
                       WHERE map_id = ?
                       ORDER BY created_at, id""",
                    (map_id,),
                ).fetchall()
            locations = [
                location_from_row(row)
                for row in rows
                if row["slug"] is not None or _is_custom_location(row)
            ]
            return self.send_json(200, {"locations": locations})

        if path == "/api/v1/user/custom-markers":
            map_id = self.map_id_from(query)
            with connect() as db:
                rows = db.execute(
                    "SELECT * FROM locations WHERE map_id = ? AND slug IS NULL ORDER BY created_at",
                    (map_id,),
                ).fetchall()
            markers = [_custom_marker_from_row(row) for row in rows if _is_custom_location(row)]
            return self.send_json(200, {"markers": markers})

        if path == "/api/v1/user/marker-overrides":
            map_id = self.map_id_from(query)
            with connect() as db:
                rows = db.execute(
                    "SELECT * FROM locations WHERE map_id = ? AND slug IS NOT NULL AND is_modified = 1 ORDER BY slug",
                    (map_id,),
                ).fetchall()
            return self.send_json(200, {
                "overrides": [_override_from_row(row) for row in rows if not _is_custom_location(row)]
            })

        return self.send_json(404, {"error": "not found"})

    def do_PUT(self):
        path, query = self.route()
        lock_match = re.fullmatch(r"/api/v1/locations/([^/]+)/lock", path)
        completion_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)/completed", path)
        hidden_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)/hidden", path)
        location_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)", path)
        marker_match = re.fullmatch(r"/api/v1/user/custom-markers/([^/]+)", path)
        override_match = re.fullmatch(r"/api/v1/user/marker-overrides/([^/]+)", path)
        try:
            payload = self.read_json()
            if lock_match:
                locked = payload.get("locked")
                if not isinstance(locked, bool):
                    raise ValueError("locked must be a boolean")
                location_id = unquote(lock_match.group(1))
                map_id = self.map_id_from(query, payload)
                with connect() as db:
                    if not _is_admin_request(db, payload):
                        return self.send_json(403, {"error": "admin mode is required"})
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        return self.send_json(404, {"error": "location not found"})
                    db.execute(
                        "UPDATE locations SET locked = ?, updated_at = ? WHERE map_id = ? AND id = ?",
                        (int(locked), utc_now(), map_id, row["id"]),
                    )
                return self.send_json(200, {"locationId": location_id, "locked": locked})

            if completion_match:
                location_id = unquote(completion_match.group(1))
                map_id = self.map_id_from(query, payload)
                is_completed = payload.get("completed")
                if not isinstance(is_completed, bool):
                    raise ValueError("completed must be a boolean")
                default_hidden = payload.get("defaultHidden")
                if not isinstance(default_hidden, bool):
                    raise ValueError("defaultHidden must be provided as a boolean")
                with connect() as db:
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        row = _insert_placeholder_location(
                            db,
                            map_id,
                            location_id,
                            default_hidden=default_hidden,
                        )
                    db.execute(
                        "UPDATE locations SET completed = ?, updated_at = ? WHERE map_id = ? AND id = ?",
                        (int(is_completed), utc_now(), map_id, row["id"]),
                    )
                return self.send_json(200, {"locationId": location_id, "completed": is_completed})

            if location_match:
                location_id = unquote(location_match.group(1))
                map_id = self.map_id_from(query, payload)
                default_hidden = payload.get("defaultHidden")
                if not isinstance(default_hidden, bool):
                    raise ValueError("defaultHidden must be provided as a boolean")
                with connect() as db:
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        row = _insert_placeholder_location(
                            db,
                            map_id,
                            location_id,
                            default_hidden=default_hidden,
                        )
                    db.execute(
                        "UPDATE locations SET important = 1, updated_at = ? WHERE map_id = ? AND id = ?",
                        (utc_now(), map_id, row["id"]),
                    )
                    hidden_override = bool(row["hidden"])
                return self.send_json(200, {
                    "locationId": location_id,
                    "important": True,
                    "hiddenOverride": hidden_override,
                })

            if hidden_match:
                location_id = unquote(hidden_match.group(1))
                map_id = self.map_id_from(query, payload)
                is_hidden = payload.get("hidden", True)
                if not isinstance(is_hidden, bool):
                    raise ValueError("hidden must be a boolean")
                with connect() as db:
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        row = _insert_placeholder_location(db, map_id, location_id)
                    db.execute(
                        "UPDATE locations SET hidden = ?, updated_at = ? WHERE map_id = ? AND id = ?",
                        (int(is_hidden), utc_now(), map_id, row["id"]),
                    )
                return self.send_json(200, {"locationId": location_id, "hidden": is_hidden})

            if marker_match:
                marker_id = unquote(marker_match.group(1))
                marker = validate_marker(payload, marker_id)
                with connect() as db:
                    row = db.execute(
                        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
                        (marker["map_id"], marker_id),
                    ).fetchone()
                    if not _is_custom_location(row):
                        return self.send_json(404, {"error": "custom marker not found"})
                    metadata = json.loads(row["metadata_json"])
                    metadata.update({
                        "name": marker["name"],
                        "type": marker["type"],
                        "lat": marker["latitude"],
                        "lng": marker["longitude"],
                        "description": marker["notes"],
                    })
                    db.execute(
                        """UPDATE locations SET metadata_json = ?, updated_at = ?
                           WHERE map_id = ? AND id = ?""",
                        (
                            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                            utc_now(),
                            marker["map_id"],
                            marker_id,
                        ),
                    )
                    saved = db.execute(
                        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
                        (marker["map_id"], marker_id),
                    ).fetchone()
                return self.send_json(200, _custom_marker_from_row(saved))

            if override_match:
                location_id = unquote(override_match.group(1))
                override = validate_marker_override(payload, location_id)
                with connect() as db:
                    row = _find_location(db, override["map_id"], location_id)
                    if row is None or _is_custom_location(row):
                        row = _insert_placeholder_location(db, override["map_id"], location_id)
                    metadata = json.loads(row["metadata_json"])
                    metadata.update({
                        "name": override["name"],
                        "type": override["type"],
                        "description": override["description"],
                    })
                    db.execute(
                        """UPDATE locations SET metadata_json = ?, is_modified = 1, updated_at = ?
                           WHERE map_id = ? AND id = ?""",
                        (
                            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                            utc_now(),
                            override["map_id"],
                            row["id"],
                        ),
                    )
                    saved = db.execute(
                        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
                        (override["map_id"], row["id"]),
                    ).fetchone()
                return self.send_json(200, _override_from_row(saved))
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
                    old_count = db.execute("SELECT COUNT(*) FROM locations").fetchone()[0]
                try:
                    inserted = refresh_locations(replace=True)
                except (OSError, TypeError, ValueError, sqlite3.Error) as error:
                    return self.send_json(502, {"error": f"Unable to refresh location defaults: {error}"})
                with connect() as db:
                    db.execute("DELETE FROM app_settings WHERE key != 'admin_password'")
                return self.send_json(200, {
                    "reset": True,
                    "deleted": {"locations": old_count},
                    "inserted": inserted,
                })

            if path == "/api/v1/user/custom-markers":
                marker = validate_marker(payload)
                with connect() as db:
                    insert_custom_location(
                        db,
                        {
                            "id": marker["id"],
                            "name": marker["name"],
                            "type_slug": marker["type"],
                            "latitude": marker["latitude"],
                            "longitude": marker["longitude"],
                            "notes": marker["notes"],
                        },
                        marker["map_id"],
                    )
                    row = db.execute(
                        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
                        (marker["map_id"], marker["id"]),
                    ).fetchone()
                return self.send_json(201, _custom_marker_from_row(row))

            if path == "/api/v1/user/import":
                map_id = int(payload.get("mapId", DEFAULT_MAP_ID))
                important_values = payload.get("important", payload.get("found", []))
                if not isinstance(important_values, list):
                    raise ValueError("important must be an array")
                important_ids = list(dict.fromkeys(str(value) for value in important_values))
                completed_values = payload.get("completed", [])
                if not isinstance(completed_values, list):
                    raise ValueError("completed must be an array")
                completed_ids = list(dict.fromkeys(str(value) for value in completed_values))
                default_hidden = payload.get("defaultHidden")
                if (
                    not isinstance(default_hidden, dict)
                    or any(not isinstance(value, bool) for value in default_hidden.values())
                ):
                    raise ValueError("defaultHidden must map marker IDs to booleans")
                custom_values = payload.get("custom", [])
                if not isinstance(custom_values, list) or not all(isinstance(value, dict) for value in custom_values):
                    raise ValueError("custom must be an array of marker objects")
                markers = [validate_marker({**value, "mapId": map_id}, value.get("id")) for value in custom_values]
                hidden_values = payload.get("hidden", [])
                if not isinstance(hidden_values, list):
                    raise ValueError("hidden must be an array")
                hidden_ids = set(str(value) for value in hidden_values)
                hidden_overrides = payload.get("hiddenOverrides")
                if hidden_overrides is not None and (
                    not isinstance(hidden_overrides, dict)
                    or any(not isinstance(value, bool) for value in hidden_overrides.values())
                ):
                    raise ValueError("hiddenOverrides must map marker IDs to booleans")
                for location_id in important_ids + completed_ids:
                    if location_id not in default_hidden:
                        raise ValueError("defaultHidden must include every marked location")

                with connect() as db:
                    custom_rows = db.execute(
                        "SELECT * FROM locations WHERE map_id = ? AND slug IS NULL",
                        (map_id,),
                    ).fetchall()
                    for row in custom_rows:
                        if _is_custom_location(row):
                            db.execute(
                                "DELETE FROM locations WHERE map_id = ? AND id = ?",
                                (map_id, row["id"]),
                            )
                    for marker in markers:
                        insert_custom_location(
                            db,
                            {
                                "id": marker["id"],
                                "name": marker["name"],
                                "type_slug": marker["type"],
                                "latitude": marker["latitude"],
                                "longitude": marker["longitude"],
                                "notes": marker["notes"],
                            },
                            map_id,
                        )
                    for location_id, is_default_hidden in default_hidden.items():
                        if _find_location(db, map_id, location_id) is None:
                            _insert_placeholder_location(
                                db,
                                map_id,
                                location_id,
                                default_hidden=is_default_hidden,
                            )
                    if hidden_overrides is not None:
                        for location_id in hidden_overrides:
                            if _find_location(db, map_id, location_id) is None:
                                _insert_placeholder_location(db, map_id, location_id)
                    db.execute(
                        "UPDATE locations SET important = 0, completed = 0, updated_at = ? WHERE map_id = ?",
                        (utc_now(), map_id),
                    )
                    if hidden_overrides is not None:
                        for location_id, is_hidden in hidden_overrides.items():
                            row = _find_location(db, map_id, location_id)
                            if row:
                                db.execute(
                                    "UPDATE locations SET hidden = ? WHERE map_id = ? AND id = ?",
                                    (int(is_hidden), map_id, row["id"]),
                                )
                    elif "hidden" in payload:
                        for location_id, is_hidden in default_hidden.items():
                            row = _find_location(db, map_id, location_id)
                            if row:
                                db.execute(
                                    "UPDATE locations SET hidden = ? WHERE map_id = ? AND id = ?",
                                    (int(is_hidden or location_id in hidden_ids), map_id, row["id"]),
                                )
                    for location_id in important_ids:
                        row = _find_location(db, map_id, location_id)
                        if row:
                            db.execute(
                                "UPDATE locations SET important = 1 WHERE map_id = ? AND id = ?",
                                (map_id, row["id"]),
                            )
                    for location_id in completed_ids:
                        row = _find_location(db, map_id, location_id)
                        if row:
                            db.execute(
                                "UPDATE locations SET completed = 1 WHERE map_id = ? AND id = ?",
                                (map_id, row["id"]),
                            )

                    override_values = payload.get("markerOverrides")
                    if override_values is not None:
                        if not isinstance(override_values, list) or not all(isinstance(value, dict) for value in override_values):
                            raise ValueError("markerOverrides must be an array of override objects")
                        for value in override_values:
                            override = validate_marker_override(
                                {**value, "mapId": map_id},
                                value.get("locationId"),
                            )
                            row = _find_location(db, map_id, override["location_id"])
                            if row and not _is_custom_location(row):
                                metadata = json.loads(row["metadata_json"])
                                metadata.update({
                                    "name": override["name"],
                                    "type": override["type"],
                                    "description": override["description"],
                                })
                                db.execute(
                                    """UPDATE locations SET metadata_json = ?, is_modified = 1,
                                       updated_at = ? WHERE map_id = ? AND id = ?""",
                                    (
                                        json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                                        utc_now(),
                                        map_id,
                                        row["id"],
                                    ),
                                )
                return self.send_json(200, {
                    "important": len(important_ids),
                    "completed": len(completed_ids),
                    "hidden": len(hidden_ids) if "hidden" in payload else None,
                    "customMarkers": len(markers),
                    "markerOverrides": len(payload.get("markerOverrides", []))
                    if "markerOverrides" in payload else None,
                })
        except (ValueError, json.JSONDecodeError, sqlite3.IntegrityError) as error:
            return self.send_json(400, {"error": str(error)})
        except (OSError, sqlite3.Error) as error:
            return self.send_json(500, {"error": str(error)})
        return self.send_json(404, {"error": "not found"})

    def do_DELETE(self):
        path, query = self.route()
        delete_location_match = re.fullmatch(r"/api/v1/locations/([^/]+)", path)
        hidden_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)/hidden", path)
        location_match = re.fullmatch(r"/api/v1/user/locations/([^/]+)", path)
        marker_match = re.fullmatch(r"/api/v1/user/custom-markers/([^/]+)", path)
        try:
            payload = self.read_json()
            map_id = self.map_id_from(query, payload)
            if delete_location_match:
                location_id = unquote(delete_location_match.group(1))
                with connect() as db:
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        return self.send_json(404, {"error": "location not found"})
                    if row["locked"] and not _is_admin_request(db, payload):
                        return self.send_json(403, {"error": "locked locations cannot be deleted"})
                    db.execute(
                        "DELETE FROM locations WHERE map_id = ? AND id = ?",
                        (map_id, row["id"]),
                    )
                return self.send_json(200, {"locationId": location_id, "deleted": True})

            if location_match:
                location_id = unquote(location_match.group(1))
                with connect() as db:
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        return self.send_json(404, {"error": "location not found"})
                    db.execute(
                        "UPDATE locations SET important = 0, updated_at = ? WHERE map_id = ? AND id = ?",
                        (utc_now(), map_id, row["id"]),
                    )
                    hidden_override = bool(row["hidden"])
                return self.send_json(200, {
                    "locationId": location_id,
                    "important": False,
                    "hiddenOverride": hidden_override,
                })

            if path == "/api/v1/user/locations":
                with connect() as db:
                    cursor = db.execute(
                        "UPDATE locations SET important = 0, updated_at = ? WHERE map_id = ? AND important = 1",
                        (utc_now(), map_id),
                    )
                return self.send_json(200, {"deleted": cursor.rowcount})

            if hidden_match:
                location_id = unquote(hidden_match.group(1))
                with connect() as db:
                    row = _find_location(db, map_id, location_id)
                    if row is None:
                        return self.send_json(404, {"error": "location not found"})
                    db.execute(
                        "UPDATE locations SET hidden = 0, updated_at = ? WHERE map_id = ? AND id = ?",
                        (utc_now(), map_id, row["id"]),
                    )
                return self.send_json(200, {"locationId": location_id, "hidden": False})

            if marker_match:
                marker_id = unquote(marker_match.group(1))
                with connect() as db:
                    row = db.execute(
                        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
                        (map_id, marker_id),
                    ).fetchone()
                    if not _is_custom_location(row):
                        return self.send_json(404, {"error": "custom marker not found"})
                    if row["locked"] and not _is_admin_request(db, payload):
                        return self.send_json(403, {"error": "locked locations cannot be deleted"})
                    db.execute(
                        "DELETE FROM locations WHERE map_id = ? AND id = ?",
                        (map_id, marker_id),
                    )
                return self.send_json(200, {"id": marker_id, "deleted": True})

        except (ValueError, json.JSONDecodeError) as error:
            return self.send_json(400, {"error": str(error)})
        return self.send_json(404, {"error": "not found"})


if __name__ == "__main__":
    initialize_database()
    server = ThreadingHTTPServer((HOST, PORT), ApiHandler)
    print(f"Night City API listening on {HOST}:{PORT}; database={DATABASE_PATH}")
    server.serve_forever()
