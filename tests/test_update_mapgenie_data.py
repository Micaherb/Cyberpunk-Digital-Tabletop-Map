import json
import sqlite3
import unittest

from service.location_store import create_locations_table, insert_default_locations
from tools.update_mapgenie_data import rewrite_mapgenie_location_links


class MapGenieLocationLinkTests(unittest.TestCase):
    def test_rewrites_location_links_to_local_marker_references(self):
        source = (
            "- [Rite of Passage](https://mapgenie.io/cyberpunk-2077/maps/night-city"
            "?locationIds=605284#L) (Thievery)"
        )

        self.assertEqual(
            rewrite_mapgenie_location_links(source),
            "- [Rite of Passage](nc:605284) (Thievery)",
        )

    def test_preserves_non_location_links(self):
        source = "[Guide](https://example.com/guide) [Map](https://mapgenie.io/cyberpunk-2077/maps/night-city)"

        self.assertEqual(rewrite_mapgenie_location_links(source), source)


class LocationSeedingTests(unittest.TestCase):
    def test_seed_inserts_new_rows_and_does_not_overwrite_existing_rows(self):
        db = sqlite3.connect(":memory:")
        db.row_factory = sqlite3.Row
        create_locations_table(db)
        initial = [{
            "id": "test:night-city:100:1732",
            "slug": "100",
            "name": "First name",
            "type": "1732",
            "lat": 0.1,
            "lng": -0.2,
            "defaultHidden": True,
        }]
        self.assertEqual(insert_default_locations(db, initial, {"100": {"description": "Original"}}, 115), 1)

        row = db.execute("SELECT * FROM locations WHERE slug = '100'").fetchone()
        db.execute(
            "UPDATE locations SET important = 1, metadata_json = ? WHERE id = ?",
            (json.dumps({"name": "Edited name", "description": "Edited"}), row["id"]),
        )
        updated_source = [
            {**initial[0], "name": "Upstream name", "defaultHidden": False},
            {
                "id": "test:night-city:101:1732",
                "slug": "101",
                "name": "New location",
                "type": "1732",
                "lat": 0.3,
                "lng": -0.4,
            },
        ]
        self.assertEqual(insert_default_locations(db, updated_source, {}, 115), 1)

        existing = db.execute("SELECT * FROM locations WHERE slug = '100'").fetchone()
        added = db.execute("SELECT * FROM locations WHERE slug = '101'").fetchone()
        self.assertEqual(json.loads(existing["metadata_json"])["name"], "Edited name")
        self.assertEqual(existing["important"], 1)
        self.assertEqual(existing["locked"], 1)
        self.assertTrue(existing["default_hidden"])
        self.assertTrue(existing["hidden"])
        self.assertEqual(json.loads(added["metadata_json"])["name"], "New location")
        self.assertEqual(added["locked"], 1)


if __name__ == "__main__":
    unittest.main()
