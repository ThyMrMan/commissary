-- Commissary v2 SQLite schema (WAL mode, single unified database)

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    encrypted INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT NOT NULL UNIQUE,
    role TEXT NOT NULL DEFAULT 'member' CHECK (role IN ('admin', 'member')),
    password_hash TEXT,
    plex_account_id TEXT UNIQUE,
    plex_username TEXT,
    plex_thumb TEXT,
    auto_approve INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS quality_profiles (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'show')),
    allowed_qualities_json TEXT NOT NULL DEFAULT '[]',
    cutoff_quality TEXT NOT NULL DEFAULT 'WEBDL-1080p',
    upgrade_allowed INTEGER NOT NULL DEFAULT 1,
    custom_formats_json TEXT NOT NULL DEFAULT '[]',
    season_pack_preference TEXT NOT NULL DEFAULT 'prefer_packs',
    min_pack_episodes INTEGER NOT NULL DEFAULT 2,
    preferred_languages_json TEXT NOT NULL DEFAULT '["en"]',
    reject_terms_json TEXT NOT NULL DEFAULT '[]',
    require_terms_json TEXT NOT NULL DEFAULT '[]',
    min_size_mb INTEGER NOT NULL DEFAULT 0,
    max_size_mb INTEGER NOT NULL DEFAULT 0,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS libraries (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'show')),
    series_type TEXT NOT NULL DEFAULT 'standard' CHECK (series_type IN ('standard', 'anime')),
    root_path TEXT NOT NULL DEFAULT '',
    plex_section_key TEXT NOT NULL DEFAULT '',
    qbit_category TEXT NOT NULL DEFAULT '',
    path_mapping_from TEXT NOT NULL DEFAULT '',
    path_mapping_to TEXT NOT NULL DEFAULT '',
    quality_profile_id INTEGER REFERENCES quality_profiles(id) ON DELETE SET NULL,
    naming_template TEXT NOT NULL DEFAULT '',
    folder_template TEXT NOT NULL DEFAULT '',
    season_folder_template TEXT NOT NULL DEFAULT 'Season {Season:00}',
    colon_replacement TEXT NOT NULL DEFAULT 'smart',
    auto_search INTEGER NOT NULL DEFAULT 1,
    allow_upgrades INTEGER NOT NULL DEFAULT 1,
    is_default INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS movies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER,
    imdb_id TEXT,
    plex_rating_key TEXT,
    library_id INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    poster_url TEXT,
    overview TEXT,
    runtime_minutes INTEGER,
    monitored INTEGER NOT NULL DEFAULT 1,
    import_locked INTEGER NOT NULL DEFAULT 0,
    has_file INTEGER NOT NULL DEFAULT 0,
    file_path TEXT,
    resolution TEXT,
    quality_label TEXT,
    size_bytes INTEGER DEFAULT 0,
    media_info_json TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_movies_tmdb ON movies(tmdb_id);
CREATE INDEX IF NOT EXISTS idx_movies_library ON movies(library_id);
CREATE INDEX IF NOT EXISTS idx_movies_plex_key ON movies(plex_rating_key);

CREATE TABLE IF NOT EXISTS shows (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    tmdb_id INTEGER,
    tvdb_id INTEGER,
    imdb_id TEXT,
    plex_rating_key TEXT,
    library_id INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    original_title TEXT,
    year INTEGER,
    poster_url TEXT,
    overview TEXT,
    status TEXT,
    series_type TEXT NOT NULL DEFAULT 'standard' CHECK (series_type IN ('standard', 'anime')),
    numbering_source TEXT NOT NULL DEFAULT 'tmdb' CHECK (numbering_source IN ('tmdb', 'tvdb')),
    monitored INTEGER NOT NULL DEFAULT 1,
    import_locked INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_shows_tmdb ON shows(tmdb_id);
CREATE INDEX IF NOT EXISTS idx_shows_tvdb ON shows(tvdb_id);
CREATE INDEX IF NOT EXISTS idx_shows_library ON shows(library_id);
CREATE INDEX IF NOT EXISTS idx_shows_plex_key ON shows(plex_rating_key);

CREATE TABLE IF NOT EXISTS episodes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    show_id INTEGER NOT NULL REFERENCES shows(id) ON DELETE CASCADE,
    season_number INTEGER NOT NULL,
    episode_number INTEGER NOT NULL,
    absolute_number INTEGER,
    tvdb_season INTEGER,
    tvdb_episode INTEGER,
    title TEXT,
    air_date TEXT,
    runtime_minutes INTEGER,
    monitored INTEGER NOT NULL DEFAULT 1,
    has_file INTEGER NOT NULL DEFAULT 0,
    file_path TEXT,
    resolution TEXT,
    quality_label TEXT,
    size_bytes INTEGER DEFAULT 0,
    media_info_json TEXT,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE(show_id, season_number, episode_number)
);
CREATE INDEX IF NOT EXISTS idx_episodes_show ON episodes(show_id);

CREATE TABLE IF NOT EXISTS title_overrides (
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'show')),
    tmdb_id INTEGER NOT NULL,
    library_id INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    quality_profile_id INTEGER REFERENCES quality_profiles(id) ON DELETE SET NULL,
    pack_preference TEXT NOT NULL DEFAULT 'auto',
    series_type TEXT,
    numbering_source TEXT,
    release_group_allow_json TEXT NOT NULL DEFAULT '[]',
    release_group_block_json TEXT NOT NULL DEFAULT '[]',
    manual_aliases_json TEXT NOT NULL DEFAULT '[]',
    import_locked INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY(kind, tmdb_id)
);

CREATE TABLE IF NOT EXISTS requests (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'show')),
    tmdb_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    year INTEGER,
    poster_url TEXT,
    target_library_id INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    seasons_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'approved', 'denied', 'available')),
    note TEXT NOT NULL DEFAULT '',
    admin_note TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_requests_status ON requests(status);
CREATE INDEX IF NOT EXISTS idx_requests_tmdb ON requests(kind, tmdb_id);

CREATE TABLE IF NOT EXISTS wishlist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'episode')),
    tmdb_id INTEGER NOT NULL,
    library_id INTEGER,
    target_library_id INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    title TEXT NOT NULL,
    year INTEGER,
    poster_url TEXT,
    season_number INTEGER,
    episode_number INTEGER,
    air_date TEXT,
    requested_by_user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    request_id INTEGER REFERENCES requests(id) ON DELETE SET NULL,
    status TEXT NOT NULL DEFAULT 'wanted' CHECK (status IN ('wanted', 'grabbed', 'completed', 'held')),
    note TEXT NOT NULL DEFAULT '',
    last_searched_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_wishlist_status ON wishlist(status);
CREATE INDEX IF NOT EXISTS idx_wishlist_lookup ON wishlist(kind, tmdb_id, season_number, episode_number);

CREATE TABLE IF NOT EXISTS downloads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL CHECK (kind IN ('movie', 'episode', 'season')),
    tmdb_id INTEGER,
    target_library_id INTEGER REFERENCES libraries(id) ON DELETE SET NULL,
    wishlist_id INTEGER REFERENCES wishlist(id) ON DELETE SET NULL,
    request_id INTEGER REFERENCES requests(id) ON DELETE SET NULL,
    release_title TEXT NOT NULL,
    indexer_name TEXT NOT NULL DEFAULT '',
    info_url TEXT NOT NULL DEFAULT '',
    download_url TEXT NOT NULL DEFAULT '',
    qbit_hash TEXT,
    qbit_category TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued' CHECK (
        status IN ('queued', 'downloading', 'settling', 'importing', 'seeding', 'completed', 'failed')
    ),
    progress REAL NOT NULL DEFAULT 0.0,
    size_bytes INTEGER NOT NULL DEFAULT 0,
    src_path TEXT,
    dest_path TEXT,
    quality_label TEXT,
    context_json TEXT NOT NULL DEFAULT '{}',
    error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_downloads_status ON downloads(status);
CREATE INDEX IF NOT EXISTS idx_downloads_hash ON downloads(qbit_hash);

CREATE TABLE IF NOT EXISTS release_blocklist (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kind TEXT NOT NULL,
    tmdb_id INTEGER,
    release_title TEXT NOT NULL,
    qbit_hash TEXT,
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_blocklist_title ON release_blocklist(release_title);

CREATE TABLE IF NOT EXISTS metadata_cache (
    cache_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    expires_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS job_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT NOT NULL,
    status TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    details_json TEXT NOT NULL DEFAULT '{}',
    started_at TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_job_runs_name ON job_runs(job_name, id DESC);
