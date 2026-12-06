import json
from datetime import datetime, timezone


def _create_locations_table(db):
    db.execute(
        """CREATE TABLE locations (
            id TEXT NOT NULL,
            map_id INTEGER NOT NULL,
            slug TEXT,
            locked INTEGER NOT NULL DEFAULT 0 CHECK (locked IN (0, 1)),
            important INTEGER NOT NULL DEFAULT 0 CHECK (important IN (0, 1)),
            hidden INTEGER NOT NULL DEFAULT 0 CHECK (hidden IN (0, 1)),
            completed INTEGER NOT NULL DEFAULT 0 CHECK (completed IN (0, 1)),
            default_hidden INTEGER NOT NULL DEFAULT 0 CHECK (default_hidden IN (0, 1)),
            is_modified INTEGER NOT NULL DEFAULT 0 CHECK (is_modified IN (0, 1)),
            metadata_json TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            PRIMARY KEY (map_id, id),
            UNIQUE (map_id, slug)
        )"""
    )
    db.execute("CREATE INDEX idx_locations_map ON locations (map_id)")


def create_locations_table(db):
    table_exists = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'locations'"
    ).fetchone()
    if not table_exists:
        _create_locations_table(db)
        return

    columns = [row[1] for row in db.execute("PRAGMA table_info(locations)")]
    if "locked" in columns and "is_custom" not in columns:
        db.execute("CREATE INDEX IF NOT EXISTS idx_locations_map ON locations (map_id)")
        return

    rows = db.execute("SELECT * FROM locations").fetchall()
    legacy_rows = [
        dict(zip(columns, row))
        if not hasattr(row, "keys")
        else dict(row)
        for row in rows
    ]
    db.execute("DROP INDEX IF EXISTS idx_locations_map")
    db.execute("ALTER TABLE locations RENAME TO locations_legacy")
    _create_locations_table(db)
    for row in legacy_rows:
        metadata = json.loads(row["metadata_json"])
        if not isinstance(metadata, dict):
            raise RuntimeError("locations contains invalid metadata JSON")
        custom = bool(row.get("is_custom", False) or metadata.get("custom", False))
        if custom:
            metadata["custom"] = True
        else:
            metadata.pop("custom", None)
        locked = bool(row["locked"]) if "locked" in row else row["slug"] is not None
        db.execute(
            """INSERT INTO locations
               (id, map_id, slug, locked, important, hidden, completed,
                default_hidden, is_modified, metadata_json, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                row["id"],
                row["map_id"],
                row["slug"],
                int(locked),
                row["important"],
                row["hidden"],
                row["completed"],
                row["default_hidden"],
                row["is_modified"],
                json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                row["created_at"],
                row["updated_at"],
            ),
        )
    db.execute("DROP TABLE locations_legacy")


def location_from_row(row):
    location = json.loads(row["metadata_json"])
    location.update({
        "id": row["id"],
        "mapId": row["map_id"],
        "slug": row["slug"],
        "custom": bool(location.get("custom")),
        "locked": bool(row["locked"]),
        "important": bool(row["important"]),
        "hidden": bool(row["hidden"]),
        "completed": bool(row["completed"]),
        "defaultHidden": bool(row["default_hidden"]),
        "modified": bool(row["is_modified"]),
    })
    if location["custom"]:
        location["notes"] = location.get("description", "")
    return location


def insert_default_locations(db, markers, details, map_id):
    now = datetime.now(timezone.utc).isoformat()
    inserted = 0
    for marker in markers:
        slug = str(marker["slug"])
        metadata = {
            **marker,
            **details.get(slug, {}),
        }
        default_hidden = marker.get("defaultHidden") is True
        cursor = db.execute(
            """INSERT OR IGNORE INTO locations
               (id, map_id, slug, locked, important, hidden, completed,
                default_hidden, is_modified, metadata_json, created_at, updated_at)
               VALUES (?, ?, ?, 1, 0, ?, 0, ?, 0, ?, ?, ?)""",
            (
                str(marker["id"]),
                map_id,
                slug,
                int(default_hidden),
                int(default_hidden),
                json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
                now,
                now,
            ),
        )
        inserted += max(0, cursor.rowcount)
    return inserted


def insert_custom_location(db, marker, map_id, now=None):
    now = now or datetime.now(timezone.utc).isoformat()
    metadata = {
        "id": marker["id"],
        "name": marker["name"],
        "custom": True,
        "type": marker["type_slug"],
        "lat": marker["latitude"],
        "lng": marker["longitude"],
        "regionId": marker.get("region_id"),
        "description": marker["notes"],
        "linkedLocationIds": [],
        "media": [],
        "tags": [],
        "iconSlug": None,
        "checklistTaskId": None,
        "wikiPage": None,
    }
    db.execute(
        """INSERT INTO locations
           (id, map_id, slug, locked, important, hidden, completed,
            default_hidden, is_modified, metadata_json, created_at, updated_at)
           VALUES (?, ?, NULL, 0, 0, 0, 0, 0, 0, ?, ?, ?)""",
        (
            marker["id"],
            map_id,
            json.dumps(metadata, ensure_ascii=False, separators=(",", ":")),
            now,
            now,
        ),
    )
    row = db.execute(
        "SELECT * FROM locations WHERE map_id = ? AND id = ?",
        (map_id, marker["id"]),
    ).fetchone()
    return location_from_row(row)
