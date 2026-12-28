CREATE TABLE editorial_items (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    category TEXT,
    authors TEXT,
    source_date TEXT,
    score_total REAL,
    score_tech REAL,
    score_res REAL,
    score_source REAL,
    reasoning TEXT,
    summary TEXT NOT NULL,
    tags TEXT,
    telegram_published INTEGER NOT NULL DEFAULT 0,
    telegram_message_id INTEGER,
    telegram_post_url TEXT,
    telegram_text TEXT,
    processed_at TEXT NOT NULL DEFAULT (datetime('now', 'utc'))
, telegram_published_en INTEGER NOT NULL DEFAULT 0, telegram_message_id_en INTEGER, telegram_post_url_en TEXT, telegram_text_en TEXT);
CREATE TABLE item_sources (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id TEXT NOT NULL,
    source_type TEXT NOT NULL,
    source_value TEXT NOT NULL UNIQUE,
    FOREIGN KEY (item_id) REFERENCES editorial_items (id) ON DELETE CASCADE
);
CREATE INDEX idx_item_sources_val ON item_sources(source_value);
CREATE VIRTUAL TABLE editorial_fts USING fts5(
    item_id UNINDEXED,
    title,
    authors,
    summary,
    reasoning,
    tokenize = 'unicode61'
)
;
CREATE TRIGGER editorial_items_ai AFTER INSERT ON editorial_items BEGIN
    INSERT INTO editorial_fts(item_id, title, authors, summary, reasoning)
    VALUES (new.id, new.title, new.authors, new.summary, new.reasoning);
END;
CREATE TRIGGER editorial_items_ad AFTER DELETE ON editorial_items BEGIN
    DELETE FROM editorial_fts WHERE item_id = old.id;
END;
CREATE TRIGGER editorial_items_au AFTER UPDATE ON editorial_items BEGIN
    DELETE FROM editorial_fts WHERE item_id = old.id;
    INSERT INTO editorial_fts(item_id, title, authors, summary, reasoning)
    VALUES (new.id, new.title, new.authors, new.summary, new.reasoning);
END;
CREATE TABLE editorial_sources (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT NOT NULL,
            url TEXT UNIQUE NOT NULL,
            category TEXT NOT NULL,
            is_active INTEGER DEFAULT 1,
            added_at DATETIME DEFAULT CURRENT_TIMESTAMP
        );
CREATE TABLE trend_cycle_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    cycle_order TEXT NOT NULL DEFAULT '["ai","space","robotics"]',
    current_index INTEGER NOT NULL DEFAULT 0,
    issue_number INTEGER NOT NULL DEFAULT 1,
    window_days INTEGER NOT NULL DEFAULT 21,
    updated_at TEXT DEFAULT (datetime('now'))
);
CREATE TABLE trend_issues (
    issue_number INTEGER PRIMARY KEY,
    domain TEXT NOT NULL,
    window_from TEXT NOT NULL,
    window_to TEXT NOT NULL,
    main_trend_title TEXT NOT NULL,
    foundation_stack TEXT,
    telegram_text TEXT,
    article_json TEXT,
    status TEXT NOT NULL DEFAULT 'draft',
    created_at TEXT DEFAULT (datetime('now')),
    published_at TEXT
);
CREATE TABLE collector_rr_state (
            cursor_key TEXT PRIMARY KEY,
            offset INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT DEFAULT (datetime('now'))
        );
CREATE TABLE IF NOT EXISTS candidate_inbox (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    norm_url TEXT NOT NULL UNIQUE,
    url TEXT NOT NULL,
    title TEXT NOT NULL,
    norm_title TEXT NOT NULL,
    source_name TEXT NOT NULL,
    category TEXT NOT NULL,
    summary TEXT DEFAULT '',
    published_at TEXT,
    tier TEXT NOT NULL DEFAULT 'normal',
    status TEXT NOT NULL DEFAULT 'pending',
    discovered_at TEXT NOT NULL DEFAULT (datetime('now')),
    dispatched_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_candidate_inbox_status_tier
    ON candidate_inbox(status, tier, discovered_at);
CREATE TABLE IF NOT EXISTS source_poll_state (
    source_id INTEGER PRIMARY KEY,
    etag TEXT,
    last_modified TEXT,
    last_polled_at TEXT,
    consecutive_errors INTEGER NOT NULL DEFAULT 0,
    backoff_until TEXT
);
CREATE TABLE IF NOT EXISTS watcher_state (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at TEXT DEFAULT (datetime('now'))
);
