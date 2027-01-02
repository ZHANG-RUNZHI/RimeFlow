"""SQLite storage. Legacy auto-commit history is read-only to the typing path."""
from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any


def default_data_dir() -> Path:
    # Use %USERPROFILE%\.zrm-flow instead of %LOCALAPPDATA% because Microsoft Store Python
    # virtualizes %LOCALAPPDATA% into AppContainer LocalCache, making it invisible to Win32 Weasel!
    path = Path.home() / ".zrm-flow"
    path.mkdir(parents=True, exist_ok=True)
    # One-time seamless migration from legacy %LOCALAPPDATA%\zrm-flow if present
    dst_db = path / "zrm_flow.db"
    if not dst_db.exists():
        local_app = os.environ.get("LOCALAPPDATA")
        if local_app:
            old_db = Path(local_app) / "zrm-flow" / "zrm_flow.db"
            if old_db.exists():
                try:
                    shutil.copy2(old_db, dst_db)
                except OSError:
                    pass
    return path


DISABLED_COMMIT_FLAGS = {"l4_auto_commit", "l4_unique_auto_commit", "l2_auto_commit", "l68_auto_commit", "auto_commit_typo"}

DEFAULT_SETTINGS: dict[str, Any] = {
    "enabled": True,
    "l4_auto_commit": False,
    "l4_unique_auto_commit": False,
    "l2_auto_commit": False,
    "l2_auto_promote": False,
    "auto_push_5th_key": True,
    "single_push_enabled": True,
    "pseudo_split_enabled": True,
    "single_push_min_commits": 3,
    "single_push_min_ratio": 0.75,
    "auto_commit_threshold": 0.90,
    "auto_commit_typo": False,
    "semantic_typo_enabled": True,
    "undo_window_sec": 4.5,
    "sentence_idle_sec": 25.0,
    "window_draft_ttl_sec": 60.0,
    "mouse_click_flush": False,
    "l68_auto_commit": False,
    "prune_inactive_days": 90,
    "show_ai_badge": True,

    # 本地实时模型（支持 GPU 加速或纯 CPU 零显存模式）
    "local_ai_enabled": True,
    "local_ai_url": "http://127.0.0.1:11434",
    "local_ai_model": "qwen2.5:0.5b",
    "local_ai_num_ctx": 512,
    "local_ai_keep_alive": "5m",
    "local_ai_cpu_only": False,
    "local_predict_l2": True,
    "local_predict_l4": True,

    # 云端习惯与图谱分析 AI（OpenAI 兼容接口）
    "cloud_ai_enabled": False,
    "cloud_ai_base_url": "https://api.openai.com/v1",
    "cloud_ai_api_key": "",
    "cloud_ai_model": "gpt-4o-mini",
    "cloud_auto_interval_sentences": 15,
}


def context_suffixes(text: str, last: str) -> list[str]:
    """Keep only short, uninterrupted Hanzi endings longer than the previous word."""
    if not last or not text.endswith(last):
        return []
    return [text[-size:] for size in (6, 4)
            if len(last) < size <= len(text) and re.fullmatch(r"[\u3400-\u9fff]+", text[-size:])]


class FlowStorage:
    def __init__(self, db_path: Path | None = None) -> None:
        self.db_path = db_path or (default_data_dir() / "zrm_flow.db")
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._speed_cache: tuple[int, dict[str, Any]] | None = None
        self._conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()
        self._seed_defaults()

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                PRAGMA journal_mode=WAL;

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS l4_rules (
                    code TEXT PRIMARY KEY,
                    mode TEXT NOT NULL,
                    word TEXT DEFAULT '',
                    confidence REAL DEFAULT 0.96,
                    source TEXT DEFAULT 'user',
                    reason TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS l2_rules (
                    rule_key TEXT PRIMARY KEY,
                    prev_word TEXT NOT NULL,
                    trigger_code TEXT NOT NULL,
                    word TEXT NOT NULL,
                    confidence REAL DEFAULT 0.95,
                    status TEXT DEFAULT 'active',
                    collisions INTEGER DEFAULT 0,
                    heal_streak INTEGER DEFAULT 0,
                    source TEXT DEFAULT 'user',
                    reason TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS l68_rules (
                    code TEXT PRIMARY KEY,
                    level TEXT NOT NULL, -- 'L6' | 'L8'
                    word TEXT NOT NULL,
                    confidence REAL DEFAULT 0.96,
                    source TEXT DEFAULT 'user',
                    reason TEXT DEFAULT '',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS typo_rules (
                    wrong_code TEXT NOT NULL,
                    correct_code TEXT NOT NULL DEFAULT '',
                    word TEXT NOT NULL,
                    occurrences INTEGER DEFAULT 1,
                    confidence REAL DEFAULT 0.88,
                    auto_commit INTEGER DEFAULT 0,
                    enabled INTEGER DEFAULT 1,
                    source TEXT DEFAULT 'auto',
                    updated_at REAL NOT NULL,
                    PRIMARY KEY(wrong_code, correct_code, word)
                );

                CREATE TABLE IF NOT EXISTS auto_commits (
                    event_id TEXT PRIMARY KEY,
                    level TEXT NOT NULL,
                    trigger_code TEXT NOT NULL,
                    full_code TEXT DEFAULT '',
                    committed TEXT NOT NULL,
                    candidates_json TEXT NOT NULL,
                    context_before TEXT DEFAULT '',
                    sentence_before TEXT DEFAULT '',
                    scene TEXT DEFAULT 'general',
                    reason TEXT NOT NULL,
                    confidence REAL DEFAULT 0.95,
                    verdict TEXT DEFAULT 'pending',
                    feedback_source TEXT DEFAULT '',
                    corrected_to TEXT DEFAULT '',
                    created_at REAL NOT NULL,
                    updated_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_ac_created ON auto_commits(created_at DESC);

                CREATE TABLE IF NOT EXISTS word_stats (
                    code TEXT NOT NULL,
                    word TEXT NOT NULL,
                    commits INTEGER DEFAULT 0,
                    auto_accepts INTEGER DEFAULT 0,
                    auto_rejects INTEGER DEFAULT 0,
                    non_top1 INTEGER DEFAULT 0,
                    streak INTEGER DEFAULT 0,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (code, word)
                );

                CREATE TABLE IF NOT EXISTS transition_stats (
                    prev_word TEXT NOT NULL,
                    code TEXT NOT NULL,
                    word TEXT NOT NULL,
                    accepts INTEGER DEFAULT 0,
                    rejects INTEGER DEFAULT 0,
                    last_seen REAL NOT NULL,
                    PRIMARY KEY (prev_word, code, word)
                );

                CREATE TABLE IF NOT EXISTS staging_sentences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    words_json TEXT NOT NULL,
                    scene TEXT DEFAULT 'general',
                    end_reason TEXT DEFAULT 'punct',
                    hwnd INTEGER DEFAULT 0,
                    window_title TEXT DEFAULT '',
                    status TEXT DEFAULT 'pending', -- 'pending' | 'cleaned' | 'discarded'
                    note TEXT DEFAULT '',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_stg_status ON staging_sentences(status, id ASC);

                CREATE TABLE IF NOT EXISTS sentences (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    text TEXT NOT NULL,
                    words_json TEXT NOT NULL,
                    scene TEXT DEFAULT 'general',
                    source TEXT DEFAULT 'cleaned',
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_sent_created ON sentences(created_at DESC);

                CREATE TABLE IF NOT EXISTS graph_nodes (
                    node_id TEXT PRIMARY KEY,
                    node_type TEXT NOT NULL,
                    code TEXT DEFAULT '',
                    freq INTEGER DEFAULT 1,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS graph_edges (
                    src TEXT NOT NULL,
                    dst TEXT NOT NULL,
                    edge_type TEXT NOT NULL,
                    weight REAL DEFAULT 1.0,
                    hits INTEGER DEFAULT 1,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (src, dst, edge_type)
                );
                CREATE INDEX IF NOT EXISTS idx_ge_src ON graph_edges(src);
                CREATE INDEX IF NOT EXISTS idx_ge_weight ON graph_edges(weight DESC);

                CREATE TABLE IF NOT EXISTS choice_samples (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    choice_id TEXT UNIQUE NOT NULL,
                    outcome TEXT NOT NULL,
                    eligible INTEGER NOT NULL,
                    data_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS choices_time ON choice_samples(created_at, id);

                CREATE TABLE IF NOT EXISTS raw_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_type TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS analysis_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    provider TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    details_json TEXT NOT NULL,
                    created_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS metrics (
                    key TEXT PRIMARY KEY,
                    val INTEGER DEFAULT 0
                );

                CREATE TABLE IF NOT EXISTS key_confusions (
                    pos_role TEXT NOT NULL,
                    wrong_key TEXT NOT NULL,
                    right_key TEXT NOT NULL,
                    hits INTEGER DEFAULT 1,
                    updated_at REAL NOT NULL,
                    PRIMARY KEY (pos_role, wrong_key, right_key)
                );

                CREATE TABLE IF NOT EXISTS single_push_rules (
                    code TEXT PRIMARY KEY,
                    word TEXT NOT NULL,
                    mode TEXT NOT NULL, -- 'allow' | 'block'
                    source TEXT DEFAULT 'user',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS single_push_exemptions (
                    prefix3 TEXT PRIMARY KEY,
                    hits INTEGER DEFAULT 1,
                    source TEXT DEFAULT 'auto',
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS pseudo_split_rules (
                    code4 TEXT PRIMARY KEY,
                    head_word TEXT NOT NULL,
                    hits INTEGER DEFAULT 1,
                    source TEXT DEFAULT 'auto',
                    updated_at REAL NOT NULL
                );
                """
            )
            # Clean migration if existing v2 DB had 2-char L2 rows or missing columns
            # Preserve v1 choices while allowing one typo to refer to several words.
            pk = [r["name"] for r in self._conn.execute("PRAGMA table_info(typo_rules)") if r["pk"]]
            if pk == ["wrong_code"]:
                self._conn.executescript("""
                    BEGIN IMMEDIATE;
                    CREATE TABLE typo_multi (
                        wrong_code TEXT NOT NULL, correct_code TEXT NOT NULL DEFAULT '',
                        word TEXT NOT NULL, occurrences INTEGER DEFAULT 1, confidence REAL DEFAULT 0.88,
                        auto_commit INTEGER DEFAULT 0, enabled INTEGER DEFAULT 1,
                        source TEXT DEFAULT 'auto', updated_at REAL NOT NULL,
                        PRIMARY KEY(wrong_code, correct_code, word)
                    );
                    INSERT INTO typo_multi SELECT wrong_code, COALESCE(correct_code,''), word,
                        occurrences, confidence, 0, enabled, source, updated_at FROM typo_rules;
                    DROP TABLE typo_rules;
                    ALTER TABLE typo_multi RENAME TO typo_rules;
                    COMMIT;
                """)
            cols_ac = {r["name"] for r in self._conn.execute("PRAGMA table_info(auto_commits)").fetchall()}
            if "sentence_before" not in cols_ac:
                self._conn.execute("ALTER TABLE auto_commits ADD COLUMN sentence_before TEXT DEFAULT ''")
            if "scene" not in cols_ac:
                self._conn.execute("ALTER TABLE auto_commits ADD COLUMN scene TEXT DEFAULT 'general'")
            # Enforce strict 2-key = single-char rule & migrate legacy l2_rules.full_code NOT NULL column
            cols_sent = {r["name"] for r in self._conn.execute("PRAGMA table_info(sentences)").fetchall()}
            if "source" not in cols_sent:
                self._conn.execute("ALTER TABLE sentences ADD COLUMN source TEXT DEFAULT 'cleaned'")
            cols_l2 = {r["name"] for r in self._conn.execute("PRAGMA table_info(l2_rules)").fetchall()}
            if "full_code" in cols_l2:
                self._conn.executescript(
                    """
                    CREATE TABLE l2_rules_new (
                        rule_key TEXT PRIMARY KEY,
                        prev_word TEXT NOT NULL,
                        trigger_code TEXT NOT NULL,
                        word TEXT NOT NULL,
                        confidence REAL DEFAULT 0.95,
                        status TEXT DEFAULT 'active',
                        collisions INTEGER DEFAULT 0,
                        source TEXT DEFAULT 'user',
                        reason TEXT DEFAULT '',
                        updated_at REAL NOT NULL
                    );
                    INSERT OR IGNORE INTO l2_rules_new
                        (rule_key, prev_word, trigger_code, word, confidence, status, collisions, source, reason, updated_at)
                    SELECT rule_key, prev_word, trigger_code, word, confidence, status, collisions, source, reason, updated_at
                    FROM l2_rules WHERE length(word) = 1;
                    DROP TABLE l2_rules;
                    ALTER TABLE l2_rules_new RENAME TO l2_rules;
                    """
                )
            else:
                self._conn.execute("DELETE FROM l2_rules WHERE length(word) != 1")
            self._conn.execute("CREATE INDEX IF NOT EXISTS idx_l2_context ON l2_rules(prev_word, status)")
            cols_l2_now = {r["name"] for r in self._conn.execute("PRAGMA table_info(l2_rules)").fetchall()}
            if "heal_streak" not in cols_l2_now:
                self._conn.execute("ALTER TABLE l2_rules ADD COLUMN heal_streak INTEGER DEFAULT 0")
            cols_ws = {r["name"] for r in self._conn.execute("PRAGMA table_info(word_stats)").fetchall()}
            if "streak" not in cols_ws:
                self._conn.execute("ALTER TABLE word_stats ADD COLUMN streak INTEGER DEFAULT 0")
            self._conn.commit()

    def _seed_defaults(self) -> None:
        # 零预设起步：仅初始化默认配置与统计计数器，不写入任何预设词条、规则或图谱边
        with self._lock:
            cur = self._conn.cursor()
            for k, v in DEFAULT_SETTINGS.items():
                cur.execute(
                    "INSERT OR IGNORE INTO settings (key, value_json) VALUES (?, ?)",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
            cur.execute("INSERT OR IGNORE INTO metrics (key, val) VALUES ('seeded_v3', 1)")
            cur.execute("INSERT OR IGNORE INTO metrics (key, val) VALUES ('seeded_l68_v2', 1)")
            for mk in (
                "keys_saved_l2",
                "spaces_saved_l4",
                "spaces_saved_l68",
                "spaces_saved_push",
                "no_number_selects",
                "total_auto_commits",
                "total_approves",
                "total_rejects",
                "top1_commits",
                "non_top1_commits",
                "peak_cpm_x10",
                "sentences_recorded",
                "staging_discarded",
            ):
                cur.execute("INSERT OR IGNORE INTO metrics (key, val) VALUES (?, 0)", (mk,))
            if not cur.execute("SELECT val FROM metrics WHERE key = 'backfilled_top1_v1'").fetchone():
                m_t1 = cur.execute("SELECT val FROM metrics WHERE key = 'top1_commits'").fetchone()
                m_nt1 = cur.execute("SELECT val FROM metrics WHERE key = 'non_top1_commits'").fetchone()
                if (not m_t1 or int(m_t1["val"]) == 0) and (not m_nt1 or int(m_nt1["val"]) == 0):
                    agg = cur.execute(
                        "SELECT COALESCE(SUM(MAX(0, commits - non_top1)), 0) AS t1, COALESCE(SUM(non_top1), 0) AS nt1 FROM word_stats"
                    ).fetchone()
                    if agg and (int(agg["t1"]) > 0 or int(agg["nt1"]) > 0):
                        cur.execute("INSERT OR REPLACE INTO metrics (key, val) VALUES ('top1_commits', ?)", (int(agg["t1"]),))
                        cur.execute("INSERT OR REPLACE INTO metrics (key, val) VALUES ('non_top1_commits', ?)", (int(agg["nt1"]),))
                cur.execute("INSERT OR REPLACE INTO metrics (key, val) VALUES ('backfilled_top1_v1', 1)")
            self._conn.commit()

    # ---------- Settings ----------
    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            rows = self._conn.execute("SELECT key, value_json FROM settings").fetchall()
            out = dict(DEFAULT_SETTINGS)
            for r in rows:
                if r["key"] in DEFAULT_SETTINGS:
                    try:
                        out[r["key"]] = json.loads(r["value_json"])
                    except json.JSONDecodeError:
                        pass
            out.update(dict.fromkeys(DISABLED_COMMIT_FLAGS, False))
            return out

    def update_settings(self, updates: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            cur = self._conn.cursor()
            for k, v in updates.items():
                if k in DEFAULT_SETTINGS:
                    if k in DISABLED_COMMIT_FLAGS:
                        v = False
                    cur.execute(
                        "INSERT OR REPLACE INTO settings (key, value_json) VALUES (?, ?)",
                        (k, json.dumps(v, ensure_ascii=False)),
                    )
            self._conn.commit()
            return self.get_settings()

    # ---------- Metrics ----------
    def inc_metric(self, key: str, delta: int = 1) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO metrics (key, val) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET val = val + excluded.val",
                (key, delta),
            )
            self._conn.commit()

    def add_rhythm(self, counts: dict[str, int]) -> None:
        if not counts:
            return
        day = int(time.strftime("%Y%m%d"))
        with self._lock, self._conn:
            previous = self._conn.execute("SELECT val FROM metrics WHERE key='rhythm_date'").fetchone()
            if not previous or previous[0] != day:
                self._conn.execute("DELETE FROM metrics WHERE key GLOB 'daily_*'")
                self._conn.execute("INSERT OR REPLACE INTO metrics(key,val) VALUES('rhythm_date',?)", (day,))
            self._conn.executemany(
                "INSERT INTO metrics(key,val) VALUES(?,?) ON CONFLICT(key) DO UPDATE SET val=val+excluded.val",
                [(prefix+key, value) for key,value in counts.items() for prefix in ("flow_", "daily_")])

    def get_metrics(self) -> dict[str, int]:
        with self._lock:
            return {r["key"]: int(r["val"]) for r in self._conn.execute("SELECT key, val FROM metrics").fetchall()}

    # ---------- Staging Buffer (Bronze: pending raw fragments) ----------
    def enqueue_staging(
        self,
        text: str,
        words: list[str],
        scene: str,
        end_reason: str,
        hwnd: int = 0,
        window_title: str = "",
    ) -> int:
        t = text.strip()
        if not t or not words:
            return 0
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO staging_sentences
                    (text, words_json, scene, end_reason, hwnd, window_title, status, note, created_at)
                VALUES (?, ?, ?, ?, ?, ?, 'pending', '', ?)
                """,
                (t, json.dumps(words, ensure_ascii=False), scene, end_reason, int(hwnd), window_title, now),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def list_staging(self, status: str = "pending", limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            if status:
                rows = self._conn.execute(
                    "SELECT * FROM staging_sentences WHERE status = ? ORDER BY id ASC LIMIT ?", (status, limit)
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM staging_sentences ORDER BY id DESC LIMIT ?", (limit,)
                ).fetchall()
            return [
                {
                    "id": r["id"],
                    "text": r["text"],
                    "words": json.loads(r["words_json"] or "[]"),
                    "scene": r["scene"],
                    "end_reason": r["end_reason"],
                    "hwnd": r["hwnd"],
                    "window_title": r["window_title"],
                    "status": r["status"],
                    "note": r["note"],
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    def count_pending_staging(self) -> int:
        with self._lock:
            row = self._conn.execute("SELECT COUNT(*) AS c FROM staging_sentences WHERE status = 'pending'").fetchone()
            return int(row["c"]) if row else 0

    def mark_staging(self, ids: list[int], status: str, note: str = "") -> None:
        if not ids:
            return
        with self._lock:
            q = ",".join("?" for _ in ids)
            self._conn.execute(
                f"UPDATE staging_sentences SET status = ?, note = ? WHERE id IN ({q})",
                [status, note, *ids],
            )
            self._conn.commit()
        if status == "discarded":
            self.inc_metric("staging_discarded", len(ids))

    def clear_pending_staging(self) -> None:
        with self._lock:
            self._conn.execute("UPDATE staging_sentences SET status = 'discarded', note = '手动清空' WHERE status = 'pending'")
            self._conn.commit()

    # ---------- Verified Sentences (Gold: only after AI denoise/stitch/dedup) ----------
    def save_sentence(self, text: str, words: list[str], scene: str, source: str = "cleaned") -> None:
        t = text.strip()
        if not t or not words:
            return
        with self._lock:
            self._conn.execute(
                "INSERT INTO sentences (text, words_json, scene, source, created_at) VALUES (?, ?, ?, ?, ?)",
                (t, json.dumps(words, ensure_ascii=False), scene, source, time.time()),
            )
            self._conn.commit()
        self.inc_metric("sentences_recorded", 1)

    def list_sentences(self, limit: int = 50) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM sentences ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [
                {
                    "id": r["id"],
                    "text": r["text"],
                    "words": json.loads(r["words_json"] or "[]"),
                    "scene": r["scene"],
                    "source": r["source"] if "source" in r.keys() else "cleaned",
                    "created_at": r["created_at"],
                }
                for r in rows
            ]

    # ---------- Raw events ----------
    def save_choice(self, row: dict[str, Any]) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO choice_samples(choice_id,outcome,eligible,data_json,created_at) VALUES(?,?,?,?,?)",
                (row["id"],row["outcome"],int(row["eligible"]),json.dumps(row,ensure_ascii=False),row["time"]),
            )
            self._conn.commit()
            return bool(cur.rowcount)

    def choices(self, limit: int = 5000) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT data_json FROM choice_samples ORDER BY created_at DESC,id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [json.loads(row[0]) for row in reversed(rows)]

    def log_raw_event(self, event_type: str, payload: dict[str, Any]) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO raw_events (event_type, payload_json, created_at) VALUES (?, ?, ?)",
                (event_type, json.dumps(payload, ensure_ascii=False), time.time()),
            )
            self._conn.commit()

    def get_recent_raw_events(self, limit: int = 250) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM raw_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [
                {"id": r["id"], "event_type": r["event_type"], "payload": json.loads(r["payload_json"] or "{}"), "created_at": r["created_at"]}
                for r in rows
            ]

    def get_typing_speed_stats(self, max_events: int = 5000) -> dict[str, Any]:
        """
        Compute real-world average & peak typing speed (chars/min) from active typing bursts:
        - Active burst splits on pauses > 4.0s (thinking/idle time never drags down average)
        - Excludes each burst's first word (timer starts after 1st commit) and requires >= 4 chars & >= 1.5s
        - Peak uses a >= 5.0s & >= 10 chars sliding window to prevent short-word spikes
        - Deduplicates < 0.25s identical-word logs and caches by latest raw_events.id
        """
        commit_types = ("manual_commit", "auto_push", "manual_select", "auto_commit", "semantic_typo_pick")
        with self._lock:
            last_row = self._conn.execute(
                "SELECT COALESCE(MAX(id), 0) AS mid FROM raw_events WHERE event_type IN (?, ?, ?, ?, ?)",
                commit_types,
            ).fetchone()
            max_id = int(last_row["mid"]) if last_row else 0
            if self._speed_cache is not None and self._speed_cache[0] == max_id:
                return dict(self._speed_cache[1])

            peak_row = self._conn.execute("SELECT val FROM metrics WHERE key = 'peak_cpm_x10'").fetchone()
            stored_peak = (int(peak_row["val"]) / 10.0) if peak_row else 0.0

            rows = self._conn.execute(
                """
                SELECT created_at, payload_json FROM (
                    SELECT id, created_at, payload_json
                    FROM raw_events
                    WHERE event_type IN (?, ?, ?, ?, ?)
                    ORDER BY id DESC
                    LIMIT ?
                ) ORDER BY created_at ASC
                """,
                (*commit_types, int(max_events)),
            ).fetchall()

        events: list[tuple[float, int, str]] = []
        total_chars = 0
        for r in rows:
            try:
                payload = json.loads(r["payload_json"] or "{}")
            except json.JSONDecodeError:
                continue
            word = str(payload.get("committed") or "").strip()
            if not word:
                continue
            ts = float(r["created_at"] or 0.0)
            if events and events[-1][2] == word and abs(ts - events[-1][0]) < 0.25:
                continue
            wlen = len(word)
            events.append((ts, wlen, word))
            total_chars += wlen

        bursts: list[list[tuple[float, int, str]]] = []
        cur: list[tuple[float, int, str]] = []
        for ev in events:
            if cur and (ev[0] - cur[-1][0]) > 4.0:
                bursts.append(cur)
                cur = [ev]
            else:
                cur.append(ev)
        if cur:
            bursts.append(cur)

        active_chars = 0
        active_sec = 0.0
        valid_bursts = 0
        peak_cpm = stored_peak

        for b in bursts:
            if len(b) < 3:
                continue
            dur = b[-1][0] - b[0][0]
            chars = sum(x[1] for x in b[1:])
            if dur >= 1.5 and chars >= 4:
                active_chars += chars
                active_sec += dur
                valid_bursts += 1
            for i in range(len(b)):
                c_sum = 0
                for j in range(i + 1, len(b)):
                    c_sum += b[j][1]
                    dt = b[j][0] - b[i][0]
                    if dt >= 5.0 and c_sum >= 10:
                        cpm = (c_sum / dt) * 60.0
                        if cpm > peak_cpm:
                            peak_cpm = cpm
                        break

        avg_cpm = round((active_chars / active_sec) * 60.0, 1) if active_sec > 0 else 0.0
        peak_cpm = round(peak_cpm, 1)

        if peak_cpm > stored_peak:
            with self._lock:
                self._conn.execute(
                    "INSERT OR REPLACE INTO metrics (key, val) VALUES ('peak_cpm_x10', ?)",
                    (int(round(peak_cpm * 10)),),
                )
                self._conn.commit()

        result = {
            "avg_cpm": avg_cpm,
            "peak_cpm": peak_cpm,
            "total_chars": total_chars,
            "active_bursts": valid_bursts,
        }
        with self._lock:
            self._speed_cache = (max_id, dict(result))
        return result

    # ---------- L4 Rules (2-char words) ----------
    def upsert_l4_rule(
        self, code: str, mode: str, word: str = "", confidence: float = 0.96, source: str = "user", reason: str = ""
    ) -> None:
        with self._lock:
            if source not in ("user", "user_locked") and self._conn.execute(
                "SELECT 1 FROM l4_rules WHERE code=? AND (source IN ('user','user_locked') OR mode IN ('pin','blacklist'))",
                (code.strip().lower(),),
            ).fetchone():
                return
            self._conn.execute(
                "INSERT OR REPLACE INTO l4_rules (code, mode, word, confidence, source, reason, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (code.strip().lower(), mode, word.strip(), float(confidence), source, reason, time.time()),
            )
            self._conn.commit()

    def delete_l4_rule(self, code: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM l4_rules WHERE code = ?", (code.strip().lower(),))
            self._conn.commit()

    def list_l4_rules(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM l4_rules ORDER BY mode, updated_at DESC").fetchall()]

    # ---------- L2 Rules (strictly 1-char single characters!) ----------
    def upsert_l2_rule(
        self,
        prev_word: str,
        trigger_code: str,
        word: str,
        confidence: float = 0.95,
        status: str = "active",
        source: str = "user",
        reason: str = "",
    ) -> bool:
        w = word.strip()
        tc = trigger_code.strip().lower()
        pw = prev_word.strip()
        if len(w) != 1 or len(tc) != 2 or not pw:
            return False
        rk = f"{pw}|{tc}"
        with self._lock:
            if source not in ("user", "user_locked") and self._conn.execute(
                "SELECT 1 FROM l2_rules WHERE rule_key=? AND source IN ('user','user_locked')", (rk,)
            ).fetchone():
                return False
            self._conn.execute(
                """
                INSERT INTO l2_rules
                    (rule_key, prev_word, trigger_code, word, confidence, status, collisions, source, reason, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?)
                ON CONFLICT(rule_key) DO UPDATE SET
                    word = excluded.word,
                    confidence = excluded.confidence,
                    status = excluded.status,
                    source = excluded.source,
                    reason = excluded.reason,
                    updated_at = excluded.updated_at
                """,
                (rk, pw, tc, w, float(confidence), status, source, reason, time.time()),
            )
            self._conn.commit()
        return True

    def downgrade_l2_rule(self, prev_word: str, trigger_code: str, reason: str = "碰撞已暂停") -> None:
        rk = f"{prev_word.strip()}|{trigger_code.strip().lower()}"
        with self._lock:
            self._conn.execute(
                "UPDATE l2_rules SET status = 'downgraded', collisions = collisions + 1, heal_streak = 0, reason = ?, updated_at = ? WHERE rule_key = ?",
                (reason, time.time(), rk),
            )
            self._conn.commit()

    def set_l2_status(self, rule_key: str, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE l2_rules SET status = ?, updated_at = ? WHERE rule_key = ?",
                (status, time.time(), rule_key),
            )
            self._conn.commit()

    def delete_l2_rule(self, rule_key: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM l2_rules WHERE rule_key = ?", (rule_key,))
            self._conn.commit()

    def list_l2_rules(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM l2_rules ORDER BY CASE status WHEN 'pending' THEN 0 WHEN 'active' THEN 1 ELSE 2 END, updated_at DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    # ---------- L6 / L8 Rules (non-decomposable 3-char / 4-char words) ----------
    def upsert_l68_rule(
        self, code: str, word: str, confidence: float = 0.96, source: str = "user", reason: str = ""
    ) -> bool:
        c = code.strip().lower()
        w = word.strip()
        if (len(w) == 3 and len(c) == 6) or (len(w) == 4 and len(c) == 8):
            lvl = "L6" if len(w) == 3 else "L8"
            with self._lock:
                if source not in ("user", "user_locked") and self._conn.execute(
                    "SELECT 1 FROM l68_rules WHERE code=? AND source IN ('user','user_locked')", (c,)
                ).fetchone():
                    return False
                self._conn.execute(
                    "INSERT OR REPLACE INTO l68_rules (code, level, word, confidence, source, reason, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (c, lvl, w, float(confidence), source, reason, time.time()),
                )
                self._conn.commit()
            return True
        return False

    def delete_l68_rule(self, code: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM l68_rules WHERE code = ?", (code.strip().lower(),))
            self._conn.commit()

    def list_l68_rules(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM l68_rules ORDER BY level, updated_at DESC").fetchall()]

    # ---------- Inactive / Unused Dictionary & Memory Pruning ----------
    def preview_prune(self, inactive_days: int = 90) -> dict[str, Any]:
        cutoff = time.time() - max(1, int(inactive_days)) * 86400
        with self._lock:
            stale_words = self._conn.execute(
                "SELECT code, word, commits, last_seen FROM word_stats WHERE last_seen < ? AND commits <= 3 ORDER BY last_seen ASC LIMIT 200",
                (cutoff,),
            ).fetchall()
            stale_edges = self._conn.execute(
                "SELECT src, dst, edge_type, weight FROM graph_edges WHERE updated_at < ? AND weight < 1.0 ORDER BY weight ASC LIMIT 200",
                (cutoff,),
            ).fetchall()
            stale_auto_l4 = self._conn.execute(
                "SELECT code, word, source FROM l4_rules WHERE updated_at < ? AND mode = 'whitelist' AND source NOT IN ('user_locked', 'user', 'seed', 'user_approved')",
                (cutoff,),
            ).fetchall()
            stale_auto_l68 = self._conn.execute(
                "SELECT code, word, level FROM l68_rules WHERE updated_at < ? AND source NOT IN ('user_locked', 'user', 'seed', 'user_approved')",
                (cutoff,),
            ).fetchall()
            old_logs = self._conn.execute(
                "SELECT COUNT(*) AS c FROM raw_events WHERE created_at < ?", (cutoff,)
            ).fetchone()["c"]
            old_stg = self._conn.execute(
                "SELECT COUNT(*) AS c FROM staging_sentences WHERE status != 'pending' AND created_at < ?", (cutoff,)
            ).fetchone()["c"]
            return {
                "inactive_days": int(inactive_days),
                "stale_words_count": len(stale_words),
                "stale_edges_count": len(stale_edges),
                "stale_auto_l4_count": len(stale_auto_l4),
                "stale_auto_l68_count": len(stale_auto_l68),
                "old_logs_count": int(old_logs),
                "old_staging_count": int(old_stg),
                "sample_words": [f"{r['word']}({r['code']})" for r in stale_words[:12]],
                "sample_edges": [f"{r['src']}→{r['dst']}" for r in stale_edges[:10]],
            }

    def execute_prune(self, inactive_days: int = 90) -> dict[str, Any]:
        cutoff = time.time() - max(1, int(inactive_days)) * 86400
        with self._lock:
            c1 = self._conn.execute("DELETE FROM word_stats WHERE last_seen < ? AND commits <= 3", (cutoff,)).rowcount
            c2 = self._conn.execute("DELETE FROM graph_edges WHERE updated_at < ? AND weight < 1.0", (cutoff,)).rowcount
            # Remove orphan graph nodes with no remaining edges
            c3 = self._conn.execute(
                """
                DELETE FROM graph_nodes
                WHERE node_type = 'word'
                  AND updated_at < ?
                  AND node_id NOT IN (SELECT src FROM graph_edges UNION SELECT dst FROM graph_edges)
                """,
                (cutoff,),
            ).rowcount
            c4 = self._conn.execute(
                "DELETE FROM l4_rules WHERE updated_at < ? AND mode = 'whitelist' AND source NOT IN ('user_locked', 'user', 'seed', 'user_approved')",
                (cutoff,),
            ).rowcount
            c5 = self._conn.execute(
                "DELETE FROM l68_rules WHERE updated_at < ? AND source NOT IN ('user_locked', 'user', 'seed', 'user_approved')",
                (cutoff,),
            ).rowcount
            self._conn.execute("DELETE FROM choice_samples WHERE created_at < ?", (cutoff,))
            c6 = self._conn.execute("DELETE FROM raw_events WHERE created_at < ?", (cutoff,)).rowcount
            c7 = self._conn.execute(
                "DELETE FROM staging_sentences WHERE status != 'pending' AND created_at < ?", (cutoff,)
            ).rowcount
            self._conn.commit()
            self._conn.execute("VACUUM")
            self._speed_cache = None
            return {
                "pruned_words": c1,
                "pruned_edges": c2,
                "pruned_orphan_nodes": c3,
                "pruned_auto_l4": c4,
                "pruned_auto_l68": c5,
                "pruned_logs": c6,
                "pruned_staging": c7,
            }

    def reset_all_learning(self, keep_ai_config: bool = True) -> dict[str, Any]:
        """
        True blank-slate reset: wipes ALL rules (including built-in seed words), stats,
        feedback history, staging buffer, sentences, graph, typos, and logs to 0 rows.
        Marks seed flags as done so restarting the daemon will NEVER re-inject demo seed words.
        Preserves AI API/model settings when keep_ai_config=True.
        """
        with self._lock:
            for tbl in (
                "auto_commits",
                "word_stats",
                "transition_stats",
                "staging_sentences",
                "sentences",
                "graph_nodes",
                "graph_edges",
                "choice_samples",
                "raw_events",
                "analysis_reports",
                "l2_rules",
                "l4_rules",
                "l68_rules",
                "typo_rules",
                "key_confusions",
                "single_push_rules",
                "single_push_exemptions",
                "pseudo_split_rules",
                "metrics",
            ):
                self._conn.execute(f"DELETE FROM {tbl}")
            if not keep_ai_config:
                self._conn.execute("DELETE FROM settings")
            for k, v in DEFAULT_SETTINGS.items():
                self._conn.execute(
                    "INSERT OR IGNORE INTO settings (key, value_json) VALUES (?, ?)",
                    (k, json.dumps(v, ensure_ascii=False)),
                )
            # Keep seed flags marked so restarts stay truly clean without re-seeding demo words
            for flag in ("seeded_v3", "seeded_l68_v2", "backfilled_top1_v1"):
                self._conn.execute("INSERT OR REPLACE INTO metrics (key, val) VALUES (?, 1)", (flag,))
            for mk in (
                "keys_saved_l2",
                "spaces_saved_l4",
                "spaces_saved_l68",
                "spaces_saved_push",
                "no_number_selects",
                "total_auto_commits",
                "total_approves",
                "total_rejects",
                "top1_commits",
                "non_top1_commits",
                "peak_cpm_x10",
                "sentences_recorded",
                "staging_discarded",
            ):
                self._conn.execute("INSERT OR REPLACE INTO metrics (key, val) VALUES (?, 0)", (mk,))
            self._conn.commit()
            try:
                self._conn.execute("VACUUM")
            except sqlite3.OperationalError:
                pass
            self._speed_cache = None
        return {"ok": True, "keep_ai_config": keep_ai_config, "blank_slate": True}

    # ---------- Typos ----------
    def upsert_typo(
        self,
        wrong_code: str,
        correct_code: str,
        word: str,
        confidence: float = 0.88,
        auto_commit: bool = False,
        enabled: bool = True,
        source: str = "auto",
        increment_occ: bool = True,
    ) -> None:
        wc, cc = wrong_code.strip().lower(), correct_code.strip().lower()
        now = time.time()
        with self._lock:
            if increment_occ:
                self._conn.execute(
                    """
                    INSERT INTO typo_rules (wrong_code, correct_code, word, occurrences, confidence, auto_commit, enabled, source, updated_at)
                    VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?)
                    ON CONFLICT(wrong_code, correct_code, word) DO UPDATE SET
                        correct_code = CASE WHEN excluded.correct_code != '' THEN excluded.correct_code ELSE typo_rules.correct_code END,
                        word = excluded.word,
                        occurrences = typo_rules.occurrences + 1,
                        confidence = MIN(0.99, MAX(typo_rules.confidence, excluded.confidence) + 0.03),
                        updated_at = excluded.updated_at
                    """,
                    (wc, cc, word.strip(), float(confidence), 0, int(enabled), source, now),
                )
            else:
                self._conn.execute(
                    """
                    INSERT OR REPLACE INTO typo_rules (wrong_code, correct_code, word, occurrences, confidence, auto_commit, enabled, source, updated_at)
                    VALUES (?, ?, ?, COALESCE((SELECT occurrences FROM typo_rules WHERE wrong_code = ? AND correct_code = ? AND word = ?), 1), ?, ?, ?, ?, ?)
                    """,
                    (wc, cc, word.strip(), wc, cc, word.strip(), float(confidence), 0, int(enabled), source, now),
                )
            self._conn.commit()

    def delete_typo(self, wrong_code: str, correct_code: str | None = None, word: str | None = None) -> None:
        with self._lock:
            if correct_code is not None and word is not None:
                self._conn.execute("DELETE FROM typo_rules WHERE wrong_code=? AND correct_code=? AND word=?",
                                   (wrong_code.strip().lower(), correct_code, word))
            else:
                self._conn.execute("DELETE FROM typo_rules WHERE wrong_code = ?", (wrong_code.strip().lower(),))
            self._conn.commit()

    def list_typos(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM typo_rules ORDER BY enabled DESC, occurrences DESC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["auto_commit"] = False
                d["rule_id"] = json.dumps([d["wrong_code"], d["correct_code"], d["word"]], ensure_ascii=False)
                d["enabled"] = bool(d["enabled"])
                out.append(d)
            return out

    # ---------- Personal Double-Pinyin Key Confusions ----------
    def record_key_confusion(self, pos_role: str, wrong_key: str, right_key: str, delta: int = 1) -> None:
        role = pos_role if pos_role in ("initial", "final") else "any"
        wk = (wrong_key or "").strip().lower()
        rk = (right_key or "").strip().lower()
        if len(wk) != 1 or len(rk) != 1 or wk == rk or not (wk.isalpha() and rk.isalpha()):
            return
        now = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO key_confusions (pos_role, wrong_key, right_key, hits, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(pos_role, wrong_key, right_key) DO UPDATE SET
                    hits = key_confusions.hits + excluded.hits,
                    updated_at = excluded.updated_at
                """,
                (role, wk, rk, max(1, int(delta)), now),
            )
            self._conn.commit()

    def learn_key_confusions_from_pair(self, wrong_code: str, correct_code: str) -> bool:
        wc = (wrong_code or "").strip().lower()
        cc = (correct_code or "").strip().lower()
        from core.keymap import is_slip
        if not is_slip(wc, cc):
            return False
        diffs = [i for i in range(len(wc)) if wc[i] != cc[i]]
        if len(diffs) != 1:
            return False
        idx = diffs[0]
        role = "initial" if (idx % 2 == 0) else "final"
        self.record_key_confusion(role, wc[idx], cc[idx])
        return True

    def list_key_confusions(self, min_hits: int = 1) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM key_confusions WHERE hits >= ? ORDER BY hits DESC, updated_at DESC",
                (max(1, int(min_hits)),),
            ).fetchall()
            return [dict(r) for r in rows]

    def delete_key_confusion(self, pos_role: str, wrong_key: str, right_key: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM key_confusions WHERE pos_role = ? AND wrong_key = ? AND right_key = ?",
                (pos_role, wrong_key.strip().lower(), right_key.strip().lower()),
            )
            self._conn.commit()

    # ---------- Single-Char Push (Layer 1) & Pseudo-Split (Layer 2) ----------
    def upsert_single_push_rule(self, code: str, word: str = "", mode: str = "allow", source: str = "user") -> bool:
        c = (code or "").strip().lower()
        w = (word or "").strip()
        m = mode if mode in ("allow", "block") else "allow"
        if len(c) != 2 or not c.isalpha():
            return False
        if m == "allow" and len(w) != 1:
            return False
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO single_push_rules (code, word, mode, source, updated_at) VALUES (?, ?, ?, ?, ?)",
                (c, w, m, source, time.time()),
            )
            self._conn.commit()
        return True

    def delete_single_push_rule(self, code: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM single_push_rules WHERE code = ?", ((code or "").strip().lower(),))
            self._conn.commit()

    def list_single_push_rules(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM single_push_rules ORDER BY mode, updated_at DESC").fetchall()]

    def record_single_push_exemption(self, prefix3: str, source: str = "auto") -> bool:
        p3 = (prefix3 or "").strip().lower()
        if len(p3) != 3 or not p3.isalpha():
            return False
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO single_push_exemptions (prefix3, hits, source, updated_at)
                VALUES (?, 1, ?, ?)
                ON CONFLICT(prefix3) DO UPDATE SET
                    hits = single_push_exemptions.hits + 1,
                    updated_at = excluded.updated_at
                """,
                (p3, source, time.time()),
            )
            self._conn.commit()
        return True

    def delete_single_push_exemption(self, prefix3: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM single_push_exemptions WHERE prefix3 = ?", ((prefix3 or "").strip().lower(),))
            self._conn.commit()

    def list_single_push_exemptions(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM single_push_exemptions ORDER BY hits DESC, updated_at DESC").fetchall()]

    def record_pseudo_split(self, code4: str, head_word: str, source: str = "auto") -> bool:
        c4 = (code4 or "").strip().lower()
        hw = (head_word or "").strip()
        if len(c4) != 4 or not c4.isalpha() or len(hw) != 1:
            return False
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO pseudo_split_rules (code4, head_word, hits, source, updated_at)
                VALUES (?, ?, 1, ?, ?)
                ON CONFLICT(code4) DO UPDATE SET
                    head_word = excluded.head_word,
                    hits = pseudo_split_rules.hits + 1,
                    updated_at = excluded.updated_at
                """,
                (c4, hw, source, time.time()),
            )
            self._conn.commit()
        return True

    def delete_pseudo_split(self, code4: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM pseudo_split_rules WHERE code4 = ?", ((code4 or "").strip().lower(),))
            self._conn.commit()

    def list_pseudo_splits(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM pseudo_split_rules ORDER BY hits DESC, updated_at DESC").fetchall()]

    def penalize_accidental_word_stat(self, code: str, wrong_word: str) -> None:
        c = (code or "").strip().lower()
        w = (wrong_word or "").strip()
        if not c or not w:
            return
        with self._lock:
            self._conn.execute(
                "UPDATE word_stats SET commits = MAX(0, commits - 2), streak = 0, auto_rejects = auto_rejects + 1 WHERE code = ? AND word = ?",
                (c, w),
            )
            self._conn.execute("DELETE FROM word_stats WHERE code = ? AND word = ? AND commits <= 0", (c, w))
            self._conn.commit()

    # ---------- Graph Persistence ----------
    def load_all_graph(self) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with self._lock:
            nodes = [dict(r) for r in self._conn.execute("SELECT * FROM graph_nodes").fetchall()]
            edges = [dict(r) for r in self._conn.execute("SELECT * FROM graph_edges ORDER BY weight DESC").fetchall()]
            return nodes, edges

    def upsert_graph_node(self, node_id: str, node_type: str = "word", code: str = "", delta_freq: int = 1) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO graph_nodes (node_id, node_type, code, freq, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(node_id) DO UPDATE SET
                    code = CASE WHEN excluded.code != '' THEN excluded.code ELSE graph_nodes.code END,
                    freq = graph_nodes.freq + excluded.freq,
                    updated_at = excluded.updated_at
                """,
                (node_id, node_type, code, max(1, delta_freq), time.time()),
            )
            self._conn.commit()

    def upsert_graph_edge(self, src: str, dst: str, edge_type: str, delta_weight: float = 0.5) -> None:
        with self._lock:
            if delta_weight <= 0:
                self._conn.execute(
                    "UPDATE graph_edges SET weight=MAX(0.05,weight+?), updated_at=? WHERE src=? AND dst=? AND edge_type=?",
                    (delta_weight, time.time(), src, dst, edge_type),
                )
                self._conn.commit()
                return
            self._conn.execute(
                """
                INSERT INTO graph_edges (src, dst, edge_type, weight, hits, updated_at)
                VALUES (?, ?, ?, ?, 1, ?)
                ON CONFLICT(src, dst, edge_type) DO UPDATE SET
                    weight = MAX(0.05, MIN(10.0, graph_edges.weight + excluded.weight)),
                    hits = graph_edges.hits + 1,
                    updated_at = excluded.updated_at
                """,
                (src, dst, edge_type, max(0.05, delta_weight), time.time()),
            )
            self._conn.commit()

    def delete_graph_edge(self, src: str, dst: str, edge_type: str) -> None:
        with self._lock:
            self._conn.execute(
                "DELETE FROM graph_edges WHERE src = ? AND dst = ? AND edge_type = ?", (src, dst, edge_type)
            )
            self._conn.commit()

    # ---------- Auto-Commits & Feedback ----------
    def record_auto_commit(
        self,
        event_id: str,
        level: str,
        trigger_code: str,
        full_code: str,
        committed: str,
        candidates: list[str],
        context_before: str,
        sentence_before: str,
        scene: str,
        reason: str,
        confidence: float,
    ) -> None:
        now = time.time()
        stat_code = full_code or trigger_code
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO auto_commits
                    (event_id, level, trigger_code, full_code, committed, candidates_json, context_before,
                     sentence_before, scene, reason, confidence, verdict, feedback_source, corrected_to, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', '', '', ?, ?)
                """,
                (
                    event_id, level, trigger_code, full_code, committed,
                    json.dumps(candidates, ensure_ascii=False), context_before,
                    sentence_before, scene, reason, float(confidence), now, now,
                ),
            )
            self._conn.execute(
                """
                INSERT INTO word_stats (code, word, commits, last_seen)
                VALUES (?, ?, 1, ?)
                ON CONFLICT(code, word) DO UPDATE SET commits = commits + 1, last_seen = excluded.last_seen
                """,
                (stat_code, committed, now),
            )
            self._conn.commit()
        self.inc_metric("total_auto_commits", 1)
        if level == "L2":
            self.inc_metric("keys_saved_l2", 1)
        elif level in ("L6", "L8"):
            self.inc_metric("spaces_saved_l68", 1)
        else:
            self.inc_metric("spaces_saved_l4", 1)

    def mark_auto_commit_edited(self, event_id: str, feedback_source: str = "backspace") -> None:
        """
        Editorial backspace (user rephrasing a sentence, NOT an IME error):
        Marks the commit neutrally as 'edited' with ZERO penalty to rules, word_stats, or PersonalGraph.
        """
        with self._lock:
            self._conn.execute(
                "UPDATE auto_commits SET verdict = 'edited', feedback_source = ?, updated_at = ? WHERE event_id = ? AND verdict = 'pending'",
                (feedback_source, time.time(), event_id),
            )
            self._conn.commit()

    def apply_verdict(
        self, event_id: str, verdict: str, feedback_source: str, corrected_to: str = ""
    ) -> dict[str, Any] | None:
        now = time.time()
        with self._lock:
            row = self._conn.execute("SELECT * FROM auto_commits WHERE event_id = ?", (event_id,)).fetchone()
            if not row:
                return None

            prev_v = row["verdict"]
            level, trig, full_c, committed, ctx = (
                row["level"], row["trigger_code"], row["full_code"] or row["trigger_code"],
                row["committed"], row["context_before"] or "",
            )

            self._conn.execute(
                "UPDATE auto_commits SET verdict = ?, feedback_source = ?, corrected_to = ?, updated_at = ? WHERE event_id = ?",
                (verdict, feedback_source, corrected_to, now, event_id),
            )

            if verdict == "approved" and prev_v != "approved":
                heal_dec = 1 if prev_v in ("rejected", "blacklisted") else 0
                self._conn.execute(
                    """
                    INSERT INTO word_stats (code, word, commits, auto_accepts, streak, last_seen)
                    VALUES (?, ?, 1, 1, 1, ?)
                    ON CONFLICT(code, word) DO UPDATE SET
                        auto_accepts = auto_accepts + 1,
                        streak = streak + 1,
                        auto_rejects = MAX(0, auto_rejects - ?),
                        last_seen = excluded.last_seen
                    """,
                    (full_c, committed, now, heal_dec),
                )
                if feedback_source == "dashboard":
                    if level == "L2" and ctx and len(committed) == 1:
                        self.upsert_l2_rule(ctx, trig, committed, 0.98, "active", "user_approved", "确认单字直出")
                    elif len(full_c) == 4 and len(committed) == 2:
                        self.upsert_l4_rule(full_c, "whitelist", committed, 0.99, "user_approved", "确认四键直出")
                self._conn.commit()
                self.inc_metric("total_approves", 1)

            elif verdict in ("rejected", "blacklisted") and prev_v not in ("rejected", "blacklisted"):
                self._conn.execute(
                    """
                    INSERT INTO word_stats (code, word, commits, auto_rejects, streak, last_seen)
                    VALUES (?, ?, 1, 1, 0, ?)
                    ON CONFLICT(code, word) DO UPDATE SET
                        auto_rejects = auto_rejects + 1,
                        streak = 0,
                        last_seen = excluded.last_seen
                    """,
                    (full_c, committed, now),
                )
                if corrected_to and corrected_to != committed:
                    self._conn.execute(
                        """
                        INSERT INTO word_stats (code, word, commits, non_top1, last_seen)
                        VALUES (?, ?, 1, 1, ?)
                        ON CONFLICT(code, word) DO UPDATE SET commits = commits + 1, non_top1 = non_top1 + 1, last_seen = excluded.last_seen
                        """,
                        (full_c, corrected_to, now),
                    )
                if level == "L2" and ctx:
                    self.downgrade_l2_rule(ctx, trig, f"{feedback_source} 撤回暂停")
                elif level in ("L6", "L8"):
                    self._conn.execute("DELETE FROM l68_rules WHERE code = ? AND source != 'user_locked'", (full_c,))
                    if verdict == "blacklisted":
                        self.upsert_l4_rule(full_c, "blacklist", committed, 0.0, feedback_source, "禁止直出")
                elif verdict == "blacklisted":
                    self.upsert_l4_rule(full_c, "blacklist", committed, 0.0, feedback_source, "禁止直出")
                else:
                    existing = self._conn.execute("SELECT mode, source FROM l4_rules WHERE code = ?", (full_c,)).fetchone()
                    if existing and existing["mode"] == "whitelist":
                        if feedback_source == "dashboard" or existing["source"] != "user_locked":
                            self._conn.execute("DELETE FROM l4_rules WHERE code = ?", (full_c,))
                    if feedback_source == "dashboard" and corrected_to:
                        self.upsert_l4_rule(full_c, "pin", corrected_to, 0.92, "dashboard_fix", "纠偏置顶")
                self._conn.commit()
                self.inc_metric("total_rejects", 1)
            else:
                if verdict == "blacklisted" and len(full_c) == 4:
                    self.upsert_l4_rule(full_c, "blacklist", committed, 0.0, feedback_source, "禁止直出")
                self._conn.commit()

            updated = self._conn.execute("SELECT * FROM auto_commits WHERE event_id = ?", (event_id,)).fetchone()
            return self._row_to_ac(updated)

    @staticmethod
    def _row_to_ac(r: sqlite3.Row) -> dict[str, Any]:
        return {
            "event_id": r["event_id"],
            "level": r["level"],
            "trigger_code": r["trigger_code"],
            "full_code": r["full_code"],
            "committed": r["committed"],
            "candidates": json.loads(r["candidates_json"] or "[]"),
            "context_before": r["context_before"],
            "sentence_before": r["sentence_before"],
            "scene": r["scene"],
            "reason": r["reason"],
            "confidence": r["confidence"],
            "verdict": r["verdict"],
            "feedback_source": r["feedback_source"],
            "corrected_to": r["corrected_to"],
            "created_at": r["created_at"],
        }

    def list_auto_commits(self, limit: int = 80, verdict: str = "", level: str = "") -> list[dict[str, Any]]:
        with self._lock:
            clauses, params = [], []
            if verdict:
                clauses.append("verdict = ?")
                params.append(verdict)
            if level:
                clauses.append("level = ?")
                params.append(level)
            where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
            params.append(limit)
            rows = self._conn.execute(
                f"SELECT * FROM auto_commits {where} ORDER BY created_at DESC LIMIT ?", params
            ).fetchall()
            return [self._row_to_ac(r) for r in rows]

    def record_normal_commit(
        self,
        code: str,
        word: str,
        selected_index: int = -1,
        was_push: bool = False,
        no_num: bool = False,
        context_before: str = "",
        clause: str = "",
    ) -> bool:
        """
        Records a normal/pushed commit AND runs self-healing:
        - Repeated clean commits of (code, word) build a streak and decay old accidental auto_rejects.
        - 3 consecutive clean hits of a downgraded L2 rule (context_before|code -> word) automatically reactivate it!
        Returns True if any rule auto-healed.
        """
        # Passive pushes are not confirmations. An unobserved rank must not
        # enter the top-1 denominator or strengthen a previously demoted rule.
        if was_push:
            self.inc_metric("spaces_saved_push", 1)
            return False
        if selected_index < 0:
            return False
        now = time.time()
        healed = False
        with self._lock:
            # Competing homophones under the same code lose their consecutive streak
            self._conn.execute(
                "UPDATE word_stats SET streak = 0 WHERE code = ? AND word != ?",
                (code, word),
            )
            self._conn.execute(
                """
                INSERT INTO word_stats (code, word, commits, non_top1, streak, last_seen)
                VALUES (?, ?, 1, ?, 1, ?)
                ON CONFLICT(code, word) DO UPDATE SET
                    commits = commits + 1,
                    non_top1 = non_top1 + excluded.non_top1,
                    streak = streak + 1,
                    last_seen = excluded.last_seen
                """,
                (code, word, 0 if selected_index == 0 else 1, now),
            )
            ws = self._conn.execute(
                "SELECT streak, auto_rejects FROM word_stats WHERE code = ? AND word = ?",
                (code, word),
            ).fetchone()
            if ws and ws["auto_rejects"] > 0 and ws["streak"] >= 3 and (ws["streak"] % 3 == 0):
                self._conn.execute(
                    "UPDATE word_stats SET auto_rejects = MAX(0, auto_rejects - 1), last_seen = ? WHERE code = ? AND word = ?",
                    (now, code, word),
                )
                healed = True

            # Record explicit contextual choices. Only a matching L2 rule can heal.
            if context_before and len(code) in (2, 4, 6, 8) and len(word) * 2 == len(code):
                pw = context_before.strip()
                lc = code.strip().lower()
                if pw:
                    # Longer conditioning is only used for 4/6/8-code choices.
                    # Query the longest repeated context rather than counting
                    # a single decision as three independent confirmations.
                    contexts = [pw] + (context_suffixes(clause, pw) if len(lc) >= 4 else [])
                    self._conn.executemany(
                        """
                        INSERT INTO transition_stats (prev_word, code, word, accepts, rejects, last_seen)
                        VALUES (?, ?, ?, 1, 0, ?)
                        ON CONFLICT(prev_word, code, word) DO UPDATE SET
                            accepts = accepts + 1,
                            last_seen = excluded.last_seen
                        """,
                        [(ctx, lc, word, now) for ctx in contexts],
                    )
                rk = f"{pw}|{lc}"
                l2 = self._conn.execute(
                    "SELECT status, word, heal_streak FROM l2_rules WHERE rule_key = ?", (rk,)
                ).fetchone()
                if l2 and l2["status"] == "downgraded":
                    if l2["word"] == word:
                        nxt_heal = int(l2["heal_streak"] or 0) + 1
                        if nxt_heal >= 3:
                            self._conn.execute(
                                "UPDATE l2_rules SET status = 'active', heal_streak = 0, reason = '连续命中自动恢复', updated_at = ? WHERE rule_key = ?",
                                (now, rk),
                            )
                            healed = True
                        else:
                            self._conn.execute(
                                "UPDATE l2_rules SET heal_streak = ?, updated_at = ? WHERE rule_key = ?",
                                (nxt_heal, now, rk),
                            )
                    else:
                        self._conn.execute("UPDATE l2_rules SET heal_streak = 0 WHERE rule_key = ?", (rk,))

            self._conn.commit()
        if selected_index == 0:
            self.inc_metric("top1_commits", 1)
        else:
            self.inc_metric("non_top1_commits", 1)
        if no_num:
            self.inc_metric("no_number_selects", 1)
        return healed

    def list_transition_stats(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM transition_stats ORDER BY accepts DESC, last_seen DESC LIMIT ?",
                (limit,),
            ).fetchall()
            return [dict(r) for r in rows]

    def word_stats_for_codes(self, codes: list[str]) -> list[dict[str, Any]]:
        keys = sorted(set(codes))
        rows = []
        with self._lock:
            for start in range(0, len(keys), 500):
                batch = keys[start:start + 500]
                marks = ",".join("?" for _ in batch)
                rows.extend(dict(r) for r in self._conn.execute(
                    f"SELECT * FROM word_stats WHERE code IN ({marks})", batch))
        return rows

    def transitions_for_context(self, prev_word: str, limit: int = 32) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM transition_stats WHERE prev_word=? ORDER BY (accepts-rejects) DESC, last_seen DESC LIMIT ?",
                (prev_word, max(0, limit)))]

    def active_l2_for_context(self, prev_word: str) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute(
                "SELECT * FROM l2_rules WHERE prev_word=? AND status='active'", (prev_word,))]

    def get_all_word_stats(self) -> list[dict[str, Any]]:
        with self._lock:
            return [dict(r) for r in self._conn.execute("SELECT * FROM word_stats ORDER BY commits DESC").fetchall()]

    def save_report(self, provider: str, summary: str, details: dict[str, Any]) -> dict[str, Any]:
        now = time.time()
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO analysis_reports (provider, summary, details_json, created_at) VALUES (?, ?, ?, ?)",
                (provider, summary, json.dumps(details, ensure_ascii=False), now),
            )
            self._conn.commit()
            return {"id": cur.lastrowid, "provider": provider, "summary": summary, "details": details, "created_at": now}

    def list_reports(self, limit: int = 12) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM analysis_reports ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            return [
                {"id": r["id"], "provider": r["provider"], "summary": r["summary"], "details": json.loads(r["details_json"] or "{}"), "created_at": r["created_at"]}
                for r in rows
            ]

    def close(self) -> None:
        with self._lock:
            self._conn.close()
