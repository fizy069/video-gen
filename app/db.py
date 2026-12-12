"""SQLite storage for projects, approvals, and generation jobs."""

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS projects (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    budget_limit_usd TEXT NOT NULL,
    script_text TEXT NOT NULL DEFAULT '',
    split_script_hash TEXT,
    voice_id TEXT NOT NULL,
    voice_speed TEXT NOT NULL,
    presenter_description TEXT NOT NULL DEFAULT '',
    outfit TEXT NOT NULL DEFAULT '',
    presenter_prompt TEXT NOT NULL DEFAULT '',
    motion_prompt TEXT NOT NULL DEFAULT '',
    motion_expressiveness TEXT NOT NULL DEFAULT 'low',
    presenter_image_path TEXT,
    presenter_image_sha TEXT,
    presenter_approved INTEGER NOT NULL DEFAULT 0,
    key_color TEXT NOT NULL DEFAULT '0x00FF00',
    key_similarity TEXT NOT NULL DEFAULT '0.15',
    key_blend TEXT NOT NULL DEFAULT '0.08',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sections (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    photo_path TEXT NOT NULL,
    photo_name TEXT NOT NULL,
    photo_sha TEXT NOT NULL,
    sentence_start INTEGER,
    sentence_end INTEGER,
    center_x TEXT NOT NULL,
    center_y TEXT NOT NULL,
    height_fraction TEXT NOT NULL,
    pan_x TEXT NOT NULL,
    pan_y TEXT NOT NULL,
    zoom_start TEXT NOT NULL,
    zoom_end TEXT NOT NULL,
    narration_path TEXT,
    narration_sha TEXT,
    duration_seconds TEXT,
    performance_id TEXT,
    export_path TEXT,
    export_sha TEXT,
    still_path TEXT,
    preview_path TEXT,
    UNIQUE(project_id, position)
);

CREATE TABLE IF NOT EXISTS quotes (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    amount_usd TEXT NOT NULL,
    remaining_usd TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    section_id TEXT,
    quote_id TEXT,
    batch_id TEXT,
    kind TEXT NOT NULL,
    status TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    cache_key TEXT,
    quote_usd TEXT NOT NULL,
    actual_cost_usd TEXT,
    external_job_id TEXT,
    polling_url TEXT,
    output_path TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS performances (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    section_id TEXT,
    cache_key TEXT NOT NULL,
    path TEXT NOT NULL,
    model TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS reviews (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    section_id TEXT NOT NULL,
    export_sha TEXT NOT NULL,
    lip_sync INTEGER NOT NULL,
    face INTEGER NOT NULL,
    clothing INTEGER NOT NULL,
    hair_edges INTEGER NOT NULL,
    lighting INTEGER NOT NULL,
    accepted INTEGER NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS batch_runs (
    id TEXT PRIMARY KEY,
    project_id TEXT NOT NULL,
    quote_id TEXT NOT NULL,
    status TEXT NOT NULL,
    section_ids TEXT NOT NULL,
    next_index INTEGER NOT NULL,
    error TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    return connection


def init_db(connection: sqlite3.Connection) -> None:
    connection.executescript(SCHEMA)
    connection.commit()
