# Night City Interactive Map

A self-hosted interactive map for Cyberpunk 2077 collectors who want to track locations across Night City without a subscription or an arbitrary tracking limit.

The application includes 720 locations across 17 populated marker types, descriptions for Jobs & Activities and Fixers with cross-map navigation, category filters, text search, three switchable map views, persistent importance marks, editable default markers, custom markers, and JSON backup/restore.

> [!IMPORTANT]
> ### A note to the developers at MapGenie and IGN
> **It was never just about the money. It was about the feature.**
>
> Collectors want to own their progress, track every discovery without arbitrary limits, and keep the tools they rely on running on infrastructure they control. This project is a small proof that the feature matters enough to build, maintain, and self-host.

## Data updates

Upstream map-data refreshes are reviewed and documented before they are merged. Each dated report lists every added and removed location, changed descriptions and categories, sprite changes, validation results, and any known compatibility issues.

- [Latest update: November 16, 2026](docs/data-updates/2026-11-16.md) — 80 locations added, including 33 iconic weapons, 15 Other shard entries, seven tarot cards, and new vehicle contracts
- [Update history and documentation format](docs/data-updates/README.md)

## Screenshots

### District boundaries, labels, and category filters

![Night City map with district boundaries, labels, and category filters](docs/screenshots/map-view.png)

### Evening satellite view with the missing-locations filter

![Night City satellite map showing missing locations](docs/screenshots/satellite-view.png)

### Earlier progress view with related-loot progress

![Earlier progress view with inline related-loot progress and collection controls](docs/screenshots/found-view.png)

## Features

- Three switchable basemaps: the standard map, an Evening satellite view, and a brighter Morning satellite view
- Zoom-aware region and district boundaries with map labels
- 720 built-in locations across 17 populated marker types; Collectibles, Shards, Other, Autofixer Terminal, Drop Point, Airdrop, and Main Job markers are excluded
- The Black Market Vendor location is included under Weapon Shop
- Cyberjunkie, Cyberpsycho Sighting, and Increased Criminal Activity are included under NCPD Scanner Alert
- Vehicle Contract and Side Job markers are included under Gig; empty Main Job Objective and Point of Interest categories remain available
- Rich descriptions for Jobs & Activities and Fixers, with clickable links between related locations
- Inline collected/missing status and one-click progress controls for related loot
- Search, category, and marker filters with All, Highlight Important, Only Important, and admin-only Show Hidden views; category counts exclude hidden pins outside admin mode
- Sidebar category filter selections are stored per browser; marker hide/unhide overrides are shared through SQLite
- Unlimited important-location tracking with `!` badges on important pins
- Mark Jobs & Activities pins complete independently of importance; completed pins show a checkmark and remain full opacity. Completion state is stored in SQLite.
- Jobs & Activities and Fixer pins are hidden by default; each location's metadata and mutable state are stored together in SQLite
- Edit notes on default markers; editing their names/categories requires admin mode, while source coordinates and regions stay fixed
- Add, edit, and delete custom markers that use their selected category's icon and filters; built-in pins start locked, admins can lock or unlock any pin, and non-admins can delete only unlocked pins
- Admin-only import/export of importance and completion states, hidden markers, custom markers, and default marker overrides as JSON
- Admin-only Reset to Defaults reruns the updater, replacing location rows with current upstream defaults while preserving the admin password
- Persistent SQLite storage instead of browser sessions
- Single-user setup with a lightweight admin mode to help prevent accidental changes
- Self-hosted with Docker Compose, Traefik, and Nginx
- Automatic Let's Encrypt TLS certificates and renewal
- Automatic HTTP-to-HTTPS redirect with HTTP/2 support
- Responsive desktop and mobile interface

## Quick start

### Requirements

- Docker
- Docker Compose

### Run locally

No domain or environment file is required for local use:

```bash
docker compose up --build -d
```

Open <http://localhost:8081>.

The admin key button in the filters sidebar enables admin mode. The default password is `1234`; this simple prompt is intended only to prevent accidental changes, not as a security boundary. While admin mode is enabled, open the admin dialog to change the password by entering the current password and a new one. You can also update it directly in SQLite:

```bash
sqlite3 data/night-city.db "UPDATE app_settings SET value='your-new-password' WHERE key='admin_password';"
```

### Run with automatic TLS

Copy the example environment file:

```bash
cp .env.example .env
```

PowerShell equivalent:

```powershell
Copy-Item .env.example .env
```

Edit `.env` and set your public hostname and Let's Encrypt account email:

```dotenv
DOMAIN=night-city.example.com
LETSENCRYPT_EMAIL=you@example.com
COMPOSE_PROFILES=tls
```

Before starting the stack, make sure:

- The domain's `A` and/or `AAAA` record points to this server.
- TCP ports `80` and `443` are reachable from the public internet.
- No other service on the host is already using ports `80` or `443`.

Start the stack with the same command:

```bash
docker compose up --build -d
```

Open `https://<your-domain>`. Traefik obtains the certificate from Let's Encrypt, redirects HTTP traffic to HTTPS, renews the certificate automatically, and negotiates HTTP/2 with supported clients.

> [!NOTE]
> Let's Encrypt does not issue certificates for `localhost`, private IP addresses, or hostnames that are not publicly reachable. A real public domain is required for this HTTP-01 setup.

### Docker Compose profiles

The default Compose profile starts only the application and SQLite API for local use on `localhost:8081`. Traefik belongs to the optional `tls` profile.

Setting the following value in `.env` activates that profile automatically whenever you run the normal Compose command:

```dotenv
COMPOSE_PROFILES=tls
```

You can also activate it explicitly without setting `COMPOSE_PROFILES`:

```bash
docker compose --profile tls up --build -d
```

When the `tls` profile is active, `DOMAIN` and `LETSENCRYPT_EMAIL` must contain real production values.

To stop the application:

```bash
docker compose down
```

Your progress is stored in the `night-city-data` Docker volume. Certificates and ACME account data are stored in the `traefik-certificates` volume. Both survive container recreation and `docker compose down`.

> [!WARNING]
> Running `docker compose down -v` also removes the SQLite volume and all saved progress. Export a JSON backup first if you need to preserve it.

## Updating

After pulling a newer version, rebuild the containers:

```bash
git pull
docker compose up --build -d
```

The existing SQLite volume will be reused.

### Update map metadata and locations

The dependency-free updater downloads the public Night City page and map-data response directly from MapGenie. No browser export, HAR file, cookies, or account credentials are needed. The immutable map structure remains in JSON; all locations and their metadata are stored in the SQLite `locations` table.

Validate the current upstream data without changing any files:

```bash
python3 tools/update_mapgenie_data.py --check
```

Append any newly discovered locations to the local database without overwriting existing rows:

```bash
python3 tools/update_mapgenie_data.py
```

On first startup, the service fetches upstream data to seed an empty `locations` table. Later startups use the existing rows without contacting the updater; pressing **Reset to Defaults** clears location rows and fetches fresh defaults.

If Python is not installed on the host, use the project's API image:

```bash
docker compose run --rm --no-deps \
  -v "$PWD:/work" -w /work night-city-api \
  python tools/update_mapgenie_data.py --check
```

The updater reads configuration and sprite metadata embedded in:

```text
https://mapgenie.io/cyberpunk-2077/maps/night-city
```

and location data from:

```text
https://mapgenie.io/api/v1/maps/115/data
```

The updater inserts new location rows, including descriptions, related-location links, tags, media, and default visibility, without changing existing rows. It retains immutable map settings, region geometry and styling, categories, and sprite metadata in `assets/data/map-data.json`; the marker sprite remains in `assets/images/markers@2x.png`. Jobs & Activities and Fixer locations are inserted hidden by default. Premium categories are excluded, invalid or inconsistent responses fail before any data is written, and unchanged map assets are not rewritten. The default source URLs are declared at the top of the script and can also be overridden with `--page-url` and `--data-url`.

The updater preserves local category overrides. MapGenie category `1724` is displayed as **Landmark** and uses the golden-pin sprite at offset `(99, 332)`. The Autofixer Terminal (`2092`), Drop Point (`1729`), Airdrop (`2091`), Main Job (`1734`), and selected Landmark markers are excluded. Black Market Vendor (`2081`) is merged into Weapon Shop (`1745`); Cyberjunkie (`1737`), Cyberpsycho Sighting (`1741`), and Increased Criminal Activity (`27968`) are merged into NCPD Scanner Alert (`1738`); Vehicle Contract (`1736`) and Side Job (`1735`) markers are merged into Gig (`1739`). Selected Landmark buildings, hotels, motels, camps, and apartments are reclassified as Apartment, including Mobile Camp; Dogtown Apartment is already in that category. Piez and Embers are included under Food/Restaurant, and Dark Matter under Bar. Aldecaldo Camp Apartment (I), Nomad Camp, and the Landmark-category Red Dirt Bar marker are excluded. Aldecaldo Camp Apartment (II) is renamed Aldecaldo Camp; the Gun Vendor and Hutch Spindler retain their source coordinates. The Food Vendor in region `4807` at `(0.6802951, -0.7480472)` is renamed Red Dirt Bar. Default descriptions are omitted from Locations and Services except for Fixers; media and tags are preserved. The Apartment marker named `Apartment` is excluded, and Judy's Apartment is renamed Kabuki Apartment.

### Local marker links

Use `[Rite of Passage](nc:605284)` to link to a built-in marker by its numeric slug. Link to a generated custom marker with `[My custom gig](nc:c:custom:YOUR-UUID)`, replacing `custom:YOUR-UUID` after `nc:c:` with the marker's full `id` from a JSON backup. The updater converts MapGenie location links in bundled descriptions to the built-in format; other Markdown links are unchanged. Links to hidden markers are plain text for non-admins, while admins can still use them. Category and search filters do not affect link visibility.

## Architecture

| Component | Purpose |
| --- | --- |
| Traefik | Terminates TLS, obtains and renews Let's Encrypt certificates, redirects HTTP to HTTPS, and serves HTTP/2 |
| Nginx | Serves the frontend and immutable map structure; proxies location and state APIs on the private Docker network; and caches the Morning tile proxy in the browser |
| Python service | Provides the small REST API using only the Python standard library |
| SQLite | Stores built-in and custom locations, metadata, lock state, importance, visibility, completion, and edit state in one `locations` table; custom identity is retained in location metadata |
| Docker Compose | Runs the frontend and API services and manages persistent storage |

In TLS mode, Traefik exposes public ports `80` and `443`. Nginx also binds to `127.0.0.1:8081` for host-local access, while the API remains available only on the private Docker network. The frontend, database-backed location API, immutable map structure, and marker sprite are served locally.

The standard and Evening backgrounds use MapGenie tiles. The Morning view uses Piggyback/CD PROJEKT RED WebP tiles adapted to the existing marker coordinate system and routed through Nginx with long-lived browser caching. All markers, districts, filters, popups, and progress data remain on the same application map when switching views. Loading any background layer requires internet access to its upstream tile service.

## Verify TLS and HTTP/2

After Let's Encrypt has issued the certificate:

```bash
curl -I --http2 https://night-city.example.com
```

The status line should report HTTP/2. Certificate events can be inspected with:

```bash
docker compose logs traefik
```

## API

Admin endpoints:

```text
POST   /api/v1/admin/login
POST   /api/v1/admin/password
POST   /api/v1/admin/reset
```

The importance-marking routes follow the same basic shape used by the original map:

```text
GET    /api/v1/locations?mapId=115
GET    /api/v1/user/map-data/115
PUT    /api/v1/user/locations/:locationId
DELETE /api/v1/user/locations/:locationId
DELETE /api/v1/user/locations?mapId=115
PUT    /api/v1/user/locations/:locationId/hidden
DELETE /api/v1/user/locations/:locationId/hidden
PUT    /api/v1/locations/:locationId/lock
DELETE /api/v1/locations/:locationId
```

The locations API returns marker metadata and state from SQLite. Importance, visibility, completion, lock state, and edits update the same row; category filter checkboxes remain browser-local. Lock changes and deletion of locked pins require the admin password.

Custom marker and backup routes:

```text
GET    /api/v1/user/custom-markers?mapId=115
POST   /api/v1/user/custom-markers
PUT    /api/v1/user/custom-markers/:id
DELETE /api/v1/user/custom-markers/:id?mapId=115
POST   /api/v1/user/import
```

Example:

```bash
curl -X PUT http://localhost:8081/api/v1/user/locations/605347 \
  -H "Content-Type: application/json" \
  -d '{"mapId":115,"defaultHidden":false}'
```

## Data and trademarks

This is an unofficial, fan-made project intended for personal use. It is not affiliated with or endorsed by CD PROJEKT RED, IGN, or MapGenie. Cyberpunk 2077 and related names and marks belong to their respective owners.

The location dataset is generated from information publicly available through the referenced interactive map. Do not use this project to access restricted or paid content.
