"""发射台库连接。

每次进入 with 都保证表存在。提交或回滚由退出时决定，
调用方不要在外面再关一次。
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS staff (
    id INTEGER PRIMARY KEY,
    badge TEXT NOT NULL UNIQUE,
    display_name TEXT NOT NULL,
    pin_hash TEXT NOT NULL,
    desk TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS session_tokens (
    token TEXT PRIMARY KEY,
    staff_id INTEGER NOT NULL,
    badge TEXT NOT NULL,
    issued_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (staff_id) REFERENCES staff(id)
);

CREATE TABLE IF NOT EXISTS pi_catalog (
    pi_hex TEXT PRIMARY KEY,
    call_name TEXT NOT NULL,
    country_ecc TEXT NOT NULL,
    coverage TEXT NOT NULL,
    site_code TEXT NOT NULL,
    licensed_erp_w INTEGER NOT NULL,
    af_method TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS incoming_reels (
    id INTEGER PRIMARY KEY,
    reel_no TEXT NOT NULL,
    hex_body TEXT NOT NULL,
    note TEXT NOT NULL,
    badge TEXT NOT NULL,
    received_at TEXT NOT NULL,
    verdict TEXT NOT NULL,
    pi_hex TEXT NOT NULL,
    group_label TEXT NOT NULL,
    ps_text TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS on_air_slots (
    id INTEGER PRIMARY KEY,
    reel_id INTEGER NOT NULL,
    pi_hex TEXT NOT NULL,
    group_code TEXT NOT NULL,
    group_type INTEGER NOT NULL,
    version TEXT NOT NULL,
    pty INTEGER NOT NULL,
    pty_name TEXT NOT NULL,
    tp INTEGER NOT NULL,
    ta INTEGER NOT NULL,
    music INTEGER NOT NULL,
    segment_addr INTEGER NOT NULL,
    segment_text TEXT NOT NULL,
    af_codes TEXT NOT NULL,
    af_text TEXT NOT NULL,
    encoder_lane TEXT NOT NULL,
    crc_mode TEXT NOT NULL,
    aired_at TEXT NOT NULL,
    FOREIGN KEY (reel_id) REFERENCES incoming_reels(id)
);

CREATE TABLE IF NOT EXISTS reject_pile (
    id INTEGER PRIMARY KEY,
    reel_id INTEGER NOT NULL,
    reason_code TEXT NOT NULL,
    reason_text TEXT NOT NULL,
    pi_hex TEXT NOT NULL,
    hex_body TEXT NOT NULL,
    piled_at TEXT NOT NULL,
    FOREIGN KEY (reel_id) REFERENCES incoming_reels(id)
);

CREATE TABLE IF NOT EXISTS tx_power (
    id INTEGER PRIMARY KEY,
    site_code TEXT NOT NULL,
    site_name TEXT NOT NULL,
    needle_w INTEGER NOT NULL,
    licensed_w INTEGER NOT NULL,
    reflected_w INTEGER NOT NULL,
    vswr_x100 INTEGER NOT NULL,
    alarm TEXT NOT NULL,
    sampled_at TEXT NOT NULL
);

-- 时钟组节拍账。每个节目识别只记一条最新节拍。
-- 翻零回绕的旧节拍在这里认领失败，整帧丢弃，不进播出册也不进废组匣。
CREATE TABLE IF NOT EXISTS clock_beats (
    pi_hex TEXT PRIMARY KEY,
    beat INTEGER NOT NULL,
    sequence INTEGER NOT NULL,
    aired_at TEXT NOT NULL,
    FOREIGN KEY (pi_hex) REFERENCES pi_catalog(pi_hex)
);

CREATE INDEX IF NOT EXISTS ix_reels_time ON incoming_reels(received_at);
CREATE INDEX IF NOT EXISTS ix_air_pi ON on_air_slots(pi_hex, aired_at);
CREATE INDEX IF NOT EXISTS ix_session_exp ON session_tokens(expires_at);
CREATE INDEX IF NOT EXISTS ix_power_site ON tx_power(site_code, sampled_at);
"""


def row_dict(row: sqlite3.Row | None) -> dict | None:
    if row is None:
        return None
    return {key: row[key] for key in row.keys()}


class DeskConnection:
    def __init__(self, path: Path, write: bool = True) -> None:
        self.path = Path(path)
        self.write = write
        self._con: sqlite3.Connection | None = None

    def __enter__(self) -> DeskConnection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._con = sqlite3.connect(self.path, timeout=30.0, isolation_level=None)
        self._con.row_factory = sqlite3.Row
        self._con.execute("PRAGMA busy_timeout = 30000")
        # WAL 让看板读不挡推进写；写写之间由 BEGIN IMMEDIATE 排队。
        self._set_journal_mode()
        self._con.execute("PRAGMA synchronous = NORMAL")
        self._con.execute("PRAGMA foreign_keys = ON")
        if self.write:
            # executescript 自己会先提交未决事务，所以建表放在 BEGIN IMMEDIATE 之前。
            # busy_timeout 负责让同时冷启动的第二个进程等建表写锁。
            self._con.executescript(SCHEMA)
            # 整个推进用例是一笔写事务：预览读节拍账、认领、写带轴和播出册要么全见，
            # 要么全不见。翻零争议的并发入轨在这里被串行化，只有一路能认领成功。
            self._con.execute("BEGIN IMMEDIATE")
        elif not self._has_schema():
            # 只读看板不抢写锁；库还是空的时候才补一次建表。
            self._con.executescript(SCHEMA)
        return self

    def _set_journal_mode(self) -> None:
        # 冷启动时多个进程同时切 WAL 会短暂抢库；retry 到写锁可用为止。
        deadline = time.monotonic() + 30.0
        while True:
            try:
                self._con.execute("PRAGMA journal_mode = WAL")
                return
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() or time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)

    def _has_schema(self) -> bool:
        row = self._con.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name = 'clock_beats'"
        ).fetchone()
        return row is not None

    def __exit__(self, exc_type, exc, tb) -> bool:
        if self._con is None:
            return False
        try:
            if not self.write:
                return False
            if exc_type is None:
                self._con.execute("COMMIT")
            else:
                self._con.execute("ROLLBACK")
        finally:
            self._con.close()
            self._con = None
        return False

    def __repr__(self) -> str:  # pragma: no cover - 只为排障日志好读
        return f"DeskConnection({self.path}, write={self.write})"

    @property
    def raw(self) -> sqlite3.Connection:
        if self._con is None:
            raise RuntimeError("连接还没打开")
        return self._con

    def execute(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        return self.raw.execute(sql, params)

    def one(self, sql: str, params: tuple = ()) -> dict | None:
        return row_dict(self.execute(sql, params).fetchone())

    def all(self, sql: str, params: tuple = ()) -> list[dict]:
        return [row_dict(row) or {} for row in self.execute(sql, params).fetchall()]
