import json
from datetime import datetime, timezone


def create_locations_table(db):
    db.executescript(
        """
        CREATE TABLE IF NOT EXISTS locations (
            id TEXT NOT NULL,
            map_id INTEGER NOT NULL,
            slug TEXT,
            is_custom INTEGER NOT NULL DEFAULT 0 CHECK (is_custom IN (0, 1)),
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
        );
        CREATE INDEX IF NOT EXISTS idx_locations_map ON locations (map_id);
        """
    )


def location_from_row(row):
    location = json.loads(row["metadata_json"])
    location.update({
        "id": row["id"],
        "mapId": row["map_id"],
        "slug": row["slug"],
        "custom": bool(row["is_custom"]),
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
               (id, map_id, slug, is_custom, important, hidden, completed,
                default_hidden, is_modified, metadata_json, created_at, updated_at)
               VALUES (?, ?, ?, 0, 0, ?, 0, ?, 0, ?, ?, ?)""",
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
           (id, map_id, slug, is_custom, important, hidden, completed,
            default_hidden, is_modified, metadata_json, created_at, updated_at)
           VALUES (?, ?, NULL, 1, 0, 0, 0, 0, 0, ?, ?, ?)""",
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
