# Commissary v2

Lean, fast, single-container media requester, grabber, and organizer for **Movies, TV Shows, and Anime** — built specifically for **Prowlarr + qBittorrent + Plex** on Unraid.

## Features
* **Multi-user Plex Requests:** Sign in via Plex OAuth (verifying server access) or local admin account; approve/deny requests or enable per-user auto-approve.
* **Multiple Libraries:** Separate Movies, 4K Movies, TV Shows, and Anime libraries with per-library root folders, Plex section links, qBittorrent categories, path mappings, quality profiles, and Sonarr/Radarr `{Token}` naming templates.
* **Smart Video & Anime Acquisition:** Prowlarr search & RSS sync, season pack modes (`prefer_packs`, `packs_only`, finished-season-aware `only` hold, `episodes_only`), TMDB + TVDB v4 per-show episode numbering, fansub/arc release parsing, RAR-only torrent refusal + blocklist, file-size settle gate, rename-before-import, atomic hardlink/move imports, and seeding retention cleanup.
* **Manual Folder Importer:** Browse download folders and batch-import single files, season folders, or fansub-numbered anime folders with destination previews.
* **One-Shot SoulSync Migration:** Import existing libraries, quality profiles, per-title overrides, and active movie/episode wishlist from a SoulSync/Commissary `video_library.db` via Settings UI or CLI:
  ```bash
  python -m backend.migrate_soulsync /path/to/video_library.db
  ```

## Running with Docker (Unraid)
See [docker-compose.yml](docker-compose.yml). Default port is `8080`, volumes are `/config`, `/data`, `/media`, and `/downloads`, and the Unraid image is `ghcr.io/thymrman/commissary:v2` (`linux/amd64`, auto-published on every push to `v2`).
