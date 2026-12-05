#!/usr/bin/env python3
"""Download Night City map metadata and insert new locations into SQLite.

The updater is intentionally dependency-free. It downloads MapGenie's public
Night City page and map-data response, normalizes them, and preserves immutable
map structure in JSON while storing locations in SQLite.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import re
import sqlite3
import sys
from collections import Counter
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from service.location_store import create_locations_table, insert_default_locations


MAP_ID = 115
MAP_SLUG = "night-city"
GAME_SLUG = "cyberpunk-2077"
MAP_PAGE_URL = f"https://mapgenie.io/{GAME_SLUG}/maps/{MAP_SLUG}"
MAP_DATA_URL = f"https://mapgenie.io/api/v1/maps/{MAP_ID}/data"
LOCATION_LINK_RE = re.compile(r"[?&]locationIds?=(\d+)")
MAPGENIE_LOCATION_MARKDOWN_RE = re.compile(
    r"\]\(https?://(?:www\.)?mapgenie\.io/[^)\s]*[?&]locationIds?=(\d+)[^)\s]*\)",
    re.IGNORECASE,
)
HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{3,8}$")
EXCLUDED_GROUP_TITLES = {"Collectibles", "Shards", "Other"}
DEFAULT_DESCRIPTION_REMOVAL_GROUPS = {"Locations", "Services"}
DEFAULT_DESCRIPTION_REMOVAL_EXEMPT_CATEGORY_SLUGS = {"1740"}
DEFAULT_HIDDEN_GROUP_TITLES = {"Jobs & Activities"}
DEFAULT_HIDDEN_CATEGORY_TITLES_BY_GROUP = {"Services": {"Fixer"}}
EXCLUDED_MARKER_CATEGORY_SLUGS = {"2092", "2091", "1734", "1729"}
HIDDEN_CATEGORY_SLUGS = {"2092", "2091", "2081", "1737", "1741", "27968", "1736", "1729"}
LOCAL_CATEGORY_REASSIGNMENTS = {
    "2081": "1745",
    "1737": "1738",
    "1741": "1738",
    "27968": "1738",
    "1736": "1739",
    "1735": "1739",
}
LOCAL_CATEGORY_RENAMES = {
    "1724": "Landmark",
    "1734": "Main Job Objective",
    "1735": "Point of Interest",
    "1738": "NCPD Scanner Alert",
}
LOCAL_CATEGORY_ICON_OFFSETS = {"1724": (99, 332)}
LOCAL_EXCLUDED_MARKERS = {
    "605662": ("1724", "Northside Apartment"),
    "606157": ("1724", "Riot"),
    "605249": ("1724", "Afterlife"),
    "926229": ("1724", "Japantown Apartment"),
    "605021": ("1732", "Apartment"),
    "931790": ("1724", "Nomad Camp"),
    "926521": ("1724", "Trailer Park"),
    "926228": ("1724", "Corpo Plaza Apartment"),
    "926167": ("1724", "Glen Apartment"),
    "931631": ("1732", "Aldecaldo Camp Apartment (I)"),
    "927315": ("1724", "Red Dirt Bar"),
}
LOCAL_MARKER_CATEGORY_REASSIGNMENTS: dict[str, tuple[str, str]] = {
    "605036": ("1724", "1732"),
    "926140": ("1724", "1732"),
    "605717": ("1724", "1732"),
    "927771": ("1724", "1732"),
    "926529": ("1724", "1732"),
    "927775": ("1724", "1732"),
    "927786": ("1724", "1732"),
    "927796": ("1724", "1732"),
    "927800": ("1724", "1732"),
    "926164": ("1724", "1732"),
    "927112": ("1724", "1732"),
    "927546": ("1724", "1732"),
    "927530": ("1724", "1732"),
    "942881": ("1724", "1732"),
    "927500": ("1724", "1732"),
    "927733": ("1724", "1732"),
    "927483": ("1724", "1747"),
    "927126": ("1724", "1747"),
    "927294": ("1724", "1728"),
    "926604": ("1724", "1732"),
}
LOCAL_MARKER_RENAMES = {
    "933104": ("Judy's Apartment", "Kabuki Apartment"),
    "927313": ("Food Vendor", "Red Dirt Bar"),
    "933103": ("Aldecaldo Camp Apartment (II)", "Aldecaldo Camp"),
}
LOCAL_MARKER_RENAME_EXPECTATIONS = {
    "927313": (4807, 0.6802951, -0.7480472),
}
LOCAL_MARKER_COORDINATE_EXPECTATIONS = {
    "926608": ("Gun Vendor", 4813, 0.7106443, -0.5488864),
    "926605": ("Hutch Spindler", 4813, 0.7100012, -0.5481656),
}
REQUEST_HEADERS = {
    "Accept-Encoding": "identity",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "no-cache",
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/131.0.0.0 Safari/537.36"
    ),
}


def rewrite_mapgenie_location_links(description: str) -> str:
    return MAPGENIE_LOCATION_MARKDOWN_RE.sub(r"](nc:\1)", description)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Download Night City data and insert new locations into SQLite."
    )
    parser.add_argument(
        "--page-url",
        default=MAP_PAGE_URL,
        help=f"Map page containing configuration metadata (default: {MAP_PAGE_URL})",
    )
    parser.add_argument(
        "--data-url",
        default=MAP_DATA_URL,
        help=f"Public map-data endpoint (default: {MAP_DATA_URL})",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="Timeout in seconds for each HTTP request (default: 30)",
    )
    parser.add_argument(
        "--project-root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Project root containing map structure data (default: inferred from this script)",
    )
    parser.add_argument(
        "--database-path",
        type=Path,
        help="SQLite database to receive new location rows",
    )
    parser.add_argument(
        "--database-only",
        action="store_true",
        help="Insert new location rows without writing map assets",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="Validate and print a summary without writing assets or database rows",
    )
    return parser.parse_args()


def fetch_text(url: str, *, accept: str, timeout: float) -> str:
    request = Request(url, headers={**REQUEST_HEADERS, "Accept": accept})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read()
            content_encoding = (response.headers.get("Content-Encoding") or "identity").lower()
            if content_encoding == "gzip":
                payload = gzip.decompress(payload)
            elif content_encoding not in {"identity", ""}:
                raise ValueError(f"GET {url} returned unsupported encoding: {content_encoding}")
            charset = response.headers.get_content_charset() or "utf-8"
            return payload.decode(charset)
    except HTTPError as error:
        raise ValueError(f"GET {url} failed with HTTP {error.code}") from error
    except URLError as error:
        raise ValueError(f"GET {url} failed: {error.reason}") from error


def fetch_binary(url: str, *, accept: str, timeout: float) -> bytes:
    request = Request(url, headers={**REQUEST_HEADERS, "Accept": accept})
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = response.read()
            content_encoding = (response.headers.get("Content-Encoding") or "identity").lower()
            if content_encoding == "gzip":
                payload = gzip.decompress(payload)
            elif content_encoding not in {"identity", ""}:
                raise ValueError(f"GET {url} returned unsupported encoding: {content_encoding}")
            return payload
    except HTTPError as error:
        raise ValueError(f"GET {url} failed with HTTP {error.code}") from error
    except URLError as error:
        raise ValueError(f"GET {url} failed: {error.reason}") from error


def extract_js_json(source: str, prefix: str) -> object:
    start = source.find(prefix)
    if start < 0:
        raise ValueError(f"Embedded value not found in map page: {prefix.strip()}")
    start += len(prefix)
    while start < len(source) and source[start].isspace():
        start += 1
    value, _end = json.JSONDecoder().raw_decode(source[start:])
    return value


def extract_js_string(source: str, variable: str) -> str:
    match = re.search(
        rf"const\s+{re.escape(variable)}\s*=\s*(['\"])(.*?)\1",
        source,
    )
    if not match:
        raise ValueError(f"Embedded string not found in map page: {variable}")
    return match.group(2)


def extract_js_integer(source: str, variable: str) -> int:
    match = re.search(rf"const\s+{re.escape(variable)}\s*=\s*(\d+)", source)
    if not match:
        raise ValueError(f"Embedded integer not found in map page: {variable}")
    return int(match.group(1))


def png_dimensions(payload: bytes) -> tuple[int, int]:
    if len(payload) < 24 or payload[:8] != b"\x89PNG\r\n\x1a\n" or payload[12:16] != b"IHDR":
        raise ValueError("Marker sprite response is not a valid PNG image")
    return int.from_bytes(payload[16:20], "big"), int.from_bytes(payload[20:24], "big")


def scaled_icon(sprite: dict | None) -> dict | None:
    if not sprite:
        return None
    ratio = sprite.get("pixelRatio") or 1
    width = sprite["width"] / ratio
    height = sprite["height"] / ratio

    def clean_number(value: float) -> int | float:
        return int(value) if float(value).is_integer() else value

    return {
        "width": clean_number(width),
        "height": clean_number(height),
        "anchorX": clean_number(width / 2),
        "anchorY": clean_number(height),
        "offsetX": clean_number(sprite["x"] / ratio),
        "offsetY": clean_number(sprite["y"] / ratio),
        "pixelRatio": 1,
    }


def sanitize_media(media: object) -> list[dict]:
    if not isinstance(media, list):
        return []
    result = []
    for item in media:
        if not isinstance(item, dict) or not item.get("url"):
            continue
        result.append(
            {
                "id": item.get("id"),
                "title": item.get("title") or "",
                "url": item["url"],
                "type": item.get("type"),
                "mimeType": item.get("mime_type"),
                "attribution": item.get("attribution") or "",
                "order": item.get("order"),
            }
        )
    return result


def sanitize_color(value: object, fallback: str) -> str:
    return value if isinstance(value, str) and HEX_COLOR_RE.fullmatch(value) else fallback


def normalize_regions(api_payload: dict) -> list[dict]:
    source_regions = api_payload.get("regions")
    if not isinstance(source_regions, list) or not source_regions:
        raise ValueError("Map data response contains no regions")

    source_styles = api_payload.get("styles", {}).get("regionStyles", {})
    if not isinstance(source_styles, dict):
        source_styles = {}

    regions = []
    for source in source_regions:
        region_id = source.get("id")
        title = source.get("title")
        if region_id is None or not isinstance(title, str) or not title.strip():
            raise ValueError("Map data response contains a region without an id or title")

        features = []
        for feature in source.get("features") or []:
            geometry = feature.get("geometry") if isinstance(feature, dict) else None
            if not isinstance(geometry, dict):
                continue
            geometry_type = geometry.get("type")
            coordinates = geometry.get("coordinates")
            if geometry_type not in {"Polygon", "MultiPolygon"} or not isinstance(coordinates, list):
                continue
            features.append(
                {
                    "type": "Feature",
                    "geometry": {"type": geometry_type, "coordinates": coordinates},
                    "properties": {"id": region_id},
                }
            )
        if not features:
            raise ValueError(f"Region {region_id} ({title}) contains no polygon geometry")

        center = None
        if source.get("center_x") is not None and source.get("center_y") is not None:
            center = {
                "lat": float(source["center_y"]),
                "lng": float(source["center_x"]),
            }

        style = source_styles.get(str(region_id), {})
        if not isinstance(style, dict):
            style = {}
        regions.append(
            {
                "id": region_id,
                "parentId": source.get("parent_region_id"),
                "name": title.strip(),
                "subtitle": source.get("subtitle"),
                "order": source.get("order", 0),
                "color": sanitize_color(style.get("fill-color"), "#fcee0a"),
                "textColor": sanitize_color(style.get("text-color"), "#eeeddf"),
                "haloColor": sanitize_color(style.get("text-halo-color"), "#111318"),
                "center": center,
                "features": features,
            }
        )

    regions.sort(key=lambda region: (region["order"], region["name"], region["id"]))
    return regions


def build_output(
    api_payload: dict,
    page_html: str,
    current: dict,
    *,
    page_url: str,
    data_url: str,
    icon_manifest: dict | None = None,
) -> tuple[dict, dict, dict, dict]:
    map_data = extract_js_json(page_html, "window.mapData = ")
    if icon_manifest:
        atlas = icon_manifest.get("atlas", {})
        category_icons = icon_manifest.get("categories", {})
        marker_icons = icon_manifest.get("markers", {})
        if not isinstance(atlas, dict) or not isinstance(category_icons, dict) or not isinstance(marker_icons, dict):
            raise ValueError("Icon manifest contains invalid atlas or category data")

        sprite_positions = {}
        for category_id, category_icon in category_icons.items():
            if not isinstance(category_icon, dict):
                continue
            marker = marker_icons.get(category_icon.get("marker"))
            if not isinstance(marker, dict):
                continue
            sprite_positions[str(category_id)] = {
                "x": marker["x"],
                "y": marker["y"],
                "width": marker["w"],
                "height": marker["h"],
                "pixelRatio": marker.get("ratio") or 1,
            }
        sprite_url = atlas.get("url")
        sprite_width = atlas.get("width")
        sprite_height = atlas.get("height")
        if not isinstance(sprite_url, str) or not isinstance(sprite_width, int) or not isinstance(sprite_height, int):
            raise ValueError("Icon manifest contains an invalid atlas")
    else:
        sprite_positions = extract_js_json(page_html, "const MARKER_SPRITE_POSITIONS_V3 = ")
        sprite_url = extract_js_string(page_html, "MARKER_IMAGES_URL")
        sprite_width = extract_js_integer(page_html, "MARKER_IMAGES_WIDTH")
        sprite_height = extract_js_integer(page_html, "MARKER_IMAGES_HEIGHT")

    sprite_ratios = {
        int(sprite.get("pixelRatio") or 1)
        for sprite in sprite_positions.values()
        if sprite
    }
    if len(sprite_ratios) != 1:
        raise ValueError(f"Marker sprite has inconsistent pixel ratios: {sorted(sprite_ratios)}")
    sprite_ratio = sprite_ratios.pop()
    sprite_css_width = sprite_width / sprite_ratio
    sprite_css_height = sprite_height / sprite_ratio
    if not sprite_css_width.is_integer() or not sprite_css_height.is_integer():
        raise ValueError("Marker sprite dimensions are not divisible by its pixel ratio")
    sprite_css_width = int(sprite_css_width)
    sprite_css_height = int(sprite_css_height)

    if str(map_data.get("map", {}).get("id")) != str(MAP_ID):
        raise ValueError(f"Map page contains map {map_data.get('map', {}).get('id')}, expected {MAP_ID}")

    locations = api_payload.get("locations")
    regions = normalize_regions(api_payload)
    groups = map_data.get("groups")
    tile_sets = map_data.get("mapConfig", {}).get("tile_sets")
    if not isinstance(locations, list) or not locations:
        raise ValueError("Map data response contains no locations")
    if not isinstance(groups, list) or not groups:
        raise ValueError("Map page contains no category groups")
    if not isinstance(tile_sets, list) or not tile_sets:
        raise ValueError("Map page contains no tile sets")

    excluded_category_ids = {
        str(category["id"])
        for group in groups
        if group.get("title") in EXCLUDED_GROUP_TITLES
        for category in group.get("categories", [])
    }
    excluded_category_ids.update(EXCLUDED_MARKER_CATEGORY_SLUGS)
    included_locations = []
    for location in locations:
        location_id = str(location.get("id"))
        source_category_id = str(location.get("category_id"))
        if source_category_id in excluded_category_ids:
            continue
        excluded_marker = LOCAL_EXCLUDED_MARKERS.get(location_id)
        if excluded_marker:
            expected_category_id, expected_name = excluded_marker
            if source_category_id != expected_category_id or location.get("title") != expected_name:
                raise ValueError(f"Local marker exclusion {location_id} no longer matches its source data")
            continue
        normalized_location = {**location, "_source_category_id": source_category_id}
        marker_reassignment = LOCAL_MARKER_CATEGORY_REASSIGNMENTS.get(location_id)
        if marker_reassignment:
            expected_category_id, target_category_id = marker_reassignment
            if source_category_id != expected_category_id:
                raise ValueError(f"Local marker reassignment {location_id} no longer matches its source category")
            normalized_location["category_id"] = target_category_id
        else:
            normalized_location["category_id"] = LOCAL_CATEGORY_REASSIGNMENTS.get(
                source_category_id, source_category_id
            )
        included_locations.append(normalized_location)
    locations = included_locations
    groups = [group for group in groups if group.get("title") not in EXCLUDED_GROUP_TITLES]

    descriptionless_category_ids = {
        str(category["id"])
        for group in groups
        if group.get("title") in DEFAULT_DESCRIPTION_REMOVAL_GROUPS
        for category in group.get("categories", [])
        if str(category["id"]) not in DEFAULT_DESCRIPTION_REMOVAL_EXEMPT_CATEGORY_SLUGS
    }

    location_counts = Counter(str(location.get("category_id")) for location in locations)
    category_by_id: dict[str, dict] = {}
    default_hidden_type_slugs = set()
    found_default_hidden_groups = set()
    found_default_hidden_categories = set()
    types = []
    for group in groups:
        categories = [
            category
            for category in group.get("categories", [])
            if not category.get("premium")
            and str(category["id"]) not in HIDDEN_CATEGORY_SLUGS
        ]
        child_slugs = [str(category["id"]) for category in categories]
        if group["title"] in DEFAULT_HIDDEN_GROUP_TITLES:
            found_default_hidden_groups.add(group["title"])
            default_hidden_type_slugs.update(child_slugs)
        types.append(
            {
                "slug": str(group["id"]),
                "name": group["title"],
                "parent": None,
                "isParent": True,
                "childTypes": child_slugs,
                "count": 0,
                "icon": None,
            }
        )
        for category in categories:
            slug = str(category["id"])
            if category["title"] in DEFAULT_HIDDEN_CATEGORY_TITLES_BY_GROUP.get(group["title"], set()):
                default_hidden_type_slugs.add(slug)
                found_default_hidden_categories.add((group["title"], category["title"]))
            category_by_id[slug] = category
            name = LOCAL_CATEGORY_RENAMES.get(slug, category["title"])
            icon = scaled_icon(sprite_positions.get(slug))
            if slug in LOCAL_CATEGORY_ICON_OFFSETS:
                if icon is None:
                    raise ValueError(f"Local category override {slug} has no sprite icon")
                icon["offsetX"], icon["offsetY"] = LOCAL_CATEGORY_ICON_OFFSETS[slug]
            types.append(
                {
                    "slug": slug,
                    "name": name,
                    "parent": str(group["id"]),
                    "isParent": False,
                    "childTypes": [],
                    "count": location_counts[slug],
                    "icon": icon,
                }
            )

    missing_default_hidden_groups = DEFAULT_HIDDEN_GROUP_TITLES - found_default_hidden_groups
    missing_default_hidden_categories = {
        (group_title, category_title)
        for group_title, category_titles in DEFAULT_HIDDEN_CATEGORY_TITLES_BY_GROUP.items()
        for category_title in category_titles
        if (group_title, category_title) not in found_default_hidden_categories
    }
    if missing_default_hidden_groups or missing_default_hidden_categories:
        missing = sorted(
            [*missing_default_hidden_groups, *(f"{group}: {category}" for group, category in missing_default_hidden_categories)]
        )
        raise ValueError(f"Default-hidden categories were not found: {', '.join(missing)}")

    unknown_categories = sorted(
        category_id for category_id in location_counts if category_id not in category_by_id
    )
    if unknown_categories:
        raise ValueError(f"Locations reference unknown/free-hidden categories: {', '.join(unknown_categories)}")

    existing_by_slug = {
        str(marker.get("slug")): marker
        for marker in current.get("markers", [])
        if marker.get("slug") is not None
    }
    markers = []
    details = {}
    for location in locations:
        slug = str(location["id"])
        type_slug = str(location["category_id"])
        source_type_slug = str(location["_source_category_id"])
        category = category_by_id[type_slug]
        previous = existing_by_slug.get(slug, {})
        marker_name = location["title"]
        marker_rename = LOCAL_MARKER_RENAMES.get(slug)
        if marker_rename:
            expected_name, marker_name = marker_rename
            if location["title"] != expected_name:
                raise ValueError(f"Local marker rename {slug} no longer matches its source name")
            expected_location = LOCAL_MARKER_RENAME_EXPECTATIONS.get(slug)
            if expected_location:
                expected_region, expected_lat, expected_lng = expected_location
                if (
                    str(location.get("region_id")) != str(expected_region)
                    or round(float(location["latitude"]), 7) != expected_lat
                    or round(float(location["longitude"]), 7) != expected_lng
                ):
                    raise ValueError(f"Local marker rename {slug} no longer matches its expected region/coordinates")
        marker_lat = float(location["latitude"])
        marker_lng = float(location["longitude"])
        coordinate_expectation = LOCAL_MARKER_COORDINATE_EXPECTATIONS.get(slug)
        if coordinate_expectation:
            expected_name, expected_region, expected_lat, expected_lng = coordinate_expectation
            if (
                location["title"] != expected_name
                or str(location.get("region_id")) != str(expected_region)
                or round(marker_lat, 7) != expected_lat
                or round(marker_lng, 7) != expected_lng
            ):
                raise ValueError(f"Local marker coordinates {slug} no longer match their source marker")
        marker = {
            "id": f"{GAME_SLUG}:{MAP_SLUG}:{slug}:{source_type_slug}",
            "slug": slug,
            "name": marker_name,
            "type": type_slug,
            "defaultHidden": type_slug in default_hidden_type_slugs,
            "iconSlug": category.get("icon"),
            "lat": marker_lat,
            "lng": marker_lng,
            "regionId": location.get("region_id"),
            "checklistTaskId": previous.get("checklistTaskId"),
            "wikiPage": previous.get("wikiPage"),
        }
        markers.append(marker)

        description = location.get("description") or ""
        if type_slug in descriptionless_category_ids:
            description = ""
        media = sanitize_media(location.get("media"))
        tags = location.get("tags") if isinstance(location.get("tags"), list) else []
        linked_ids = list(dict.fromkeys(LOCATION_LINK_RE.findall(description)))
        description = rewrite_mapgenie_location_links(description)
        if description.strip() or media or tags:
            details[slug] = {
                "description": description,
                "linkedLocationIds": linked_ids,
                "media": media,
                "tags": tags,
            }

    map_config = map_data["mapConfig"]
    tile_sets = sorted(tile_sets, key=lambda item: item.get("order", 0))
    current_map = current.get("map", {})
    output = {
        "generatedFrom": page_url,
        "dataSource": data_url,
        "map": {
            "name": map_data["map"]["title"],
            "slug": map_data["map"]["slug"],
            "objectName": current_map.get("objectName", "Cyberpunk 2077"),
            "initialZoom": map_config["initial_zoom"],
            "minZoom": max(tile_set["min_zoom"] for tile_set in tile_sets),
            "maxZoom": max(tile_set["max_zoom"] for tile_set in tile_sets),
            "maxNativeZoom": min(tile_set["tiles_max_zoom"] for tile_set in tile_sets),
            "regionDetailZoom": 13,
            "initialLat": map_config["start_lat"],
            "initialLng": map_config["start_lng"],
            "backgroundColor": current_map.get("backgroundColor", "#110b0b"),
            "tilesets": [
                f"https://tiles.mapgenie.io/games/{tile_set['pattern']}" for tile_set in tile_sets
            ],
            "markerSprite": "assets/images/markers@2x.png",
            "markerSpriteWidth": sprite_css_width,
            "markerSpriteHeight": sprite_css_height,
        },
        "types": types,
        "regions": regions,
        "markers": markers,
    }
    summary = {
        "locations": len(markers),
        "regions": len(regions),
        "details": len(details),
        "descriptions": sum(bool(detail["description"].strip()) for detail in details.values()),
        "linkedDescriptions": sum(bool(detail["linkedLocationIds"]) for detail in details.values()),
        "mediaLocations": sum(bool(detail["media"]) for detail in details.values()),
        "newLocations": len(markers),
    }
    sprite = {
        "url": sprite_url,
        "width": sprite_width,
        "height": sprite_height,
        "cssWidth": sprite_css_width,
        "cssHeight": sprite_css_height,
    }
    return output, details, summary, sprite


def generate_data(
    project_root: Path,
    *,
    page_url: str = MAP_PAGE_URL,
    data_url: str = MAP_DATA_URL,
    timeout: float = 30.0,
):
    map_path = project_root / "assets" / "data" / "map-data.json"
    with map_path.open("r", encoding="utf-8") as handle:
        current = json.load(handle)
    page_html = fetch_text(page_url, accept="text/html,application/xhtml+xml", timeout=timeout)
    api_payload = json.loads(fetch_text(data_url, accept="application/json", timeout=timeout))
    game_data = extract_js_json(page_html, "window.game = ")
    icon_manifest_url = game_data.get("config", {}).get("icon_manifest_url")
    icon_manifest = None
    if isinstance(icon_manifest_url, str) and icon_manifest_url:
        icon_manifest = json.loads(
            fetch_text(icon_manifest_url, accept="application/json", timeout=timeout)
        )
    output, details, summary, sprite = build_output(
        api_payload,
        page_html,
        current,
        page_url=page_url,
        data_url=data_url,
        icon_manifest=icon_manifest,
    )
    return current, output, details, summary, sprite


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as handle:
        json.dump(value, handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")
    temporary.replace(path)


def write_binary(path: Path, value: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_bytes(value)
    temporary.replace(path)


def main() -> int:
    args = parse_args()
    project_root = args.project_root.resolve()
    map_path = project_root / "assets" / "data" / "map-data.json"
    sprite_path = project_root / "assets" / "images" / "markers@2x.png"
    database_path = args.database_path or Path(
        os.environ.get("DATABASE_PATH", str(project_root / "data" / "night-city.db"))
    )
    try:
        current, output, details, summary, sprite = generate_data(
            project_root,
            page_url=args.page_url,
            data_url=args.data_url,
            timeout=args.timeout,
        )
        map_structure = {key: value for key, value in output.items() if key != "markers"}
        map_changed = map_structure != current
        sprite_payload = None
        sprite_changed = False
        if not args.database_only:
            sprite_payload = fetch_binary(sprite["url"], accept="image/png", timeout=args.timeout)
            actual_sprite_size = png_dimensions(sprite_payload)
            expected_sprite_size = (sprite["width"], sprite["height"])
            if actual_sprite_size != expected_sprite_size:
                raise ValueError(
                    f"Marker sprite is {actual_sprite_size[0]}x{actual_sprite_size[1]}, "
                    f"expected {expected_sprite_size[0]}x{expected_sprite_size[1]}"
                )
            sprite_changed = not sprite_path.exists() or sprite_path.read_bytes() != sprite_payload

        if args.check:
            existing_ids = set()
            if database_path.exists():
                with sqlite3.connect(database_path) as db:
                    table = db.execute(
                        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'locations'"
                    ).fetchone()
                    if table:
                        existing_ids = {
                            str(row[0])
                            for row in db.execute(
                                "SELECT id FROM locations WHERE map_id = ?",
                                (MAP_ID,),
                            )
                        }
            summary["newLocations"] = sum(
                str(marker["id"]) not in existing_ids for marker in output["markers"]
            )
        else:
            database_path.parent.mkdir(parents=True, exist_ok=True)
            with sqlite3.connect(database_path) as db:
                create_locations_table(db)
                summary["newLocations"] = insert_default_locations(
                    db,
                    output["markers"],
                    details,
                    MAP_ID,
                )
            if not args.database_only:
                if map_changed:
                    write_json(map_path, map_structure)
                if sprite_changed and sprite_payload is not None:
                    write_binary(sprite_path, sprite_payload)
        mode = "Checked" if args.check else "Updated"
        print(f"{mode} Night City data")
        print(f"  page: {args.page_url}")
        print(f"  data: {args.data_url}")
        for key, value in summary.items():
            print(f"  {key}: {value}")
        print(f"  mapDataChanged: {str(map_changed).lower()}")
        print(f"  markerSprite: {sprite['url']}")
        print(f"  markerSpriteSize: {sprite['width']}x{sprite['height']}")
        print(f"  markerSpriteChanged: {str(sprite_changed).lower()}")
        print(f"  database: {database_path}")
        print(f"  databaseOnly: {str(args.database_only).lower()}")
        if args.check:
            print("  no files or database rows written (--check)")
        elif args.database_only or not map_changed and not sprite_changed:
            print("  map assets not written (database-only)" if args.database_only else "  map assets already up to date")
        return 0
    except (OSError, ValueError, KeyError, json.JSONDecodeError, sqlite3.Error) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
