"""SQLite 저장소. 수집기가 쓰고 대시보드 서버가 읽는다 (WAL 모드)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from common import DATA_DIR, DB_PATH, MOVING_SOG_THRESHOLD, utcnow_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS vessel_state (
    mmsi            TEXT PRIMARY KEY,
    ais_name        TEXT,
    imo             TEXT,
    lat             REAL,
    lon             REAL,
    sog             REAL,
    cog             REAL,
    heading         REAL,
    nav_status      INTEGER,
    destination     TEXT,
    eta_utc         TEXT,
    draught         REAL,
    last_pos_utc    TEXT,
    last_static_utc TEXT,
    is_moving       INTEGER,
    moving_since    TEXT,
    updated_at      TEXT
);

CREATE TABLE IF NOT EXISTS position_history (
    mmsi       TEXT NOT NULL,
    ts_utc     TEXT NOT NULL,
    lat        REAL,
    lon        REAL,
    sog        REAL,
    cog        REAL,
    nav_status INTEGER,
    PRIMARY KEY (mmsi, ts_utc)
);

CREATE INDEX IF NOT EXISTS idx_history_mmsi_ts ON position_history (mmsi, ts_utc DESC);

CREATE TABLE IF NOT EXISTS collector_status (
    key        TEXT PRIMARY KEY,
    value      TEXT,
    updated_at TEXT
);
"""

# 이력은 이 조건 중 하나를 만족할 때만 남긴다 (DB 비대화 방지)
HISTORY_MIN_INTERVAL_SEC = 600      # 10분
HISTORY_MIN_MOVE_KM = 2.0


def connect(readonly: bool = False) -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if readonly and Path(DB_PATH).exists():
        conn = sqlite3.connect(f"file:{DB_PATH.as_posix()}?mode=ro", uri=True, timeout=5)
    else:
        conn = sqlite3.connect(DB_PATH, timeout=15)
    conn.row_factory = sqlite3.Row
    if not readonly:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA busy_timeout=8000")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(SCHEMA)


def set_status(conn: sqlite3.Connection, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO collector_status (key, value, updated_at) VALUES (?,?,?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value, updated_at=excluded.updated_at",
        (key, str(value), utcnow_iso()),
    )


def get_status(conn: sqlite3.Connection) -> dict[str, str]:
    try:
        rows = conn.execute("SELECT key, value, updated_at FROM collector_status").fetchall()
    except sqlite3.Error:
        return {}
    out: dict[str, str] = {}
    for row in rows:
        out[row["key"]] = row["value"]
        out[f"{row['key']}__at"] = row["updated_at"]
    return out


def upsert_position(
    conn: sqlite3.Connection,
    *,
    mmsi: str,
    ais_name: str,
    lat: float,
    lon: float,
    sog: float | None,
    cog: float | None,
    heading: float | None,
    nav_status: int | None,
    ts_utc: str,
) -> None:
    """위치 보고 반영. 정지<->항해 전환 시점(moving_since)을 함께 관리한다."""
    prev = conn.execute(
        "SELECT sog, is_moving, moving_since, last_pos_utc, lat, lon FROM vessel_state WHERE mmsi=?",
        (mmsi,),
    ).fetchone()

    speed = sog if sog is not None else 0.0
    moving = 1 if speed >= MOVING_SOG_THRESHOLD else 0

    if prev is None or prev["is_moving"] is None or prev["is_moving"] != moving:
        moving_since = ts_utc
    else:
        moving_since = prev["moving_since"] or ts_utc

    # 순서가 뒤바뀐 오래된 메시지는 상태를 덮어쓰지 않는다.
    if prev is not None and prev["last_pos_utc"] and ts_utc < prev["last_pos_utc"]:
        return

    conn.execute(
        """
        INSERT INTO vessel_state
            (mmsi, ais_name, lat, lon, sog, cog, heading, nav_status,
             last_pos_utc, is_moving, moving_since, updated_at)
        VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(mmsi) DO UPDATE SET
            ais_name     = COALESCE(NULLIF(excluded.ais_name,''), vessel_state.ais_name),
            lat          = excluded.lat,
            lon          = excluded.lon,
            sog          = excluded.sog,
            cog          = excluded.cog,
            heading      = excluded.heading,
            nav_status   = excluded.nav_status,
            last_pos_utc = excluded.last_pos_utc,
            is_moving    = excluded.is_moving,
            moving_since = excluded.moving_since,
            updated_at   = excluded.updated_at
        """,
        (mmsi, ais_name, lat, lon, sog, cog, heading, nav_status,
         ts_utc, moving, moving_since, utcnow_iso()),
    )

    if _should_record_history(conn, mmsi, lat, lon, ts_utc, prev):
        conn.execute(
            "INSERT OR IGNORE INTO position_history (mmsi, ts_utc, lat, lon, sog, cog, nav_status) "
            "VALUES (?,?,?,?,?,?,?)",
            (mmsi, ts_utc, lat, lon, sog, cog, nav_status),
        )


def _should_record_history(conn, mmsi, lat, lon, ts_utc, prev) -> bool:
    from common import haversine_km
    from datetime import datetime

    last = conn.execute(
        "SELECT ts_utc, lat, lon FROM position_history WHERE mmsi=? ORDER BY ts_utc DESC LIMIT 1",
        (mmsi,),
    ).fetchone()
    if last is None:
        return True
    try:
        gap = (datetime.fromisoformat(ts_utc) - datetime.fromisoformat(last["ts_utc"])).total_seconds()
    except ValueError:
        return True
    if gap >= HISTORY_MIN_INTERVAL_SEC:
        return True
    if last["lat"] is not None and haversine_km(lat, lon, last["lat"], last["lon"]) >= HISTORY_MIN_MOVE_KM:
        return True
    return False


def upsert_static(
    conn: sqlite3.Connection,
    *,
    mmsi: str,
    ais_name: str,
    imo: str,
    destination: str,
    eta_utc: str,
    draught: float | None,
    ts_utc: str,
) -> None:
    conn.execute(
        """
        INSERT INTO vessel_state
            (mmsi, ais_name, imo, destination, eta_utc, draught, last_static_utc, updated_at)
        VALUES (?,?,?,?,?,?,?,?)
        ON CONFLICT(mmsi) DO UPDATE SET
            ais_name        = COALESCE(NULLIF(excluded.ais_name,''), vessel_state.ais_name),
            imo             = COALESCE(NULLIF(excluded.imo,''), vessel_state.imo),
            destination     = COALESCE(NULLIF(excluded.destination,''), vessel_state.destination),
            eta_utc         = excluded.eta_utc,
            draught         = COALESCE(excluded.draught, vessel_state.draught),
            last_static_utc = excluded.last_static_utc,
            updated_at      = excluded.updated_at
        """,
        (mmsi, ais_name, imo, destination, eta_utc, draught, ts_utc, utcnow_iso()),
    )


def get_all_states(conn: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    rows = conn.execute("SELECT * FROM vessel_state").fetchall()
    return {row["mmsi"]: row for row in rows}


def get_track(conn: sqlite3.Connection, mmsi: str, limit: int = 300) -> list[dict]:
    rows = conn.execute(
        "SELECT ts_utc, lat, lon, sog, cog FROM position_history "
        "WHERE mmsi=? ORDER BY ts_utc DESC LIMIT ?",
        (mmsi, limit),
    ).fetchall()
    return [dict(r) for r in reversed(rows)]


def prune_history(conn: sqlite3.Connection, keep_days: int = 90) -> int:
    cur = conn.execute(
        "DELETE FROM position_history WHERE ts_utc < datetime('now', ?)",
        (f"-{keep_days} days",),
    )
    return cur.rowcount
