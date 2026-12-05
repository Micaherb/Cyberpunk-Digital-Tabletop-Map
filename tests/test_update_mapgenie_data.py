import unittest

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


if __name__ == "__main__":
    unittest.main()
