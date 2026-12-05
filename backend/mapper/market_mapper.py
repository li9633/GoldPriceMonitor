"""跨品种比价与宏观序列的持久化（行情扩展 P2）。

与 `price_mapper` 分开的理由：
- `prices.db` 是**原始 tick**，10 秒一条，百万行级；
- `market.db` 是**派生/低频**量，5 分钟一条，十万行级。
两者写入频率差三个数量级，混在一张库会让备份、VACUUM、统计信息刷新
都被高频表拖住，而低频表本身几乎不占空间。

`market_context` 用 `timestamp` 作主键：同一秒内重复计算直接覆盖，
既避免并发写重、也天然幂等（重跑一次采集不会多出一行）。
"""

import json
import sqlite3

from config import MARKET_DB_FILE
from mapper.base import SQLiteMapper
from utils.logger import get_logger
from utils.time_utils import now

logger = get_logger("MarketMapper")

#: 比价快照表。字段全部可空 —— 数据源可能只给了一部分品种，
#: 缺的那几项必须是 NULL 而不是 0，否则「金银比 0」会被当成真实值。
MARKET_CONTEXT_DDL = """CREATE TABLE IF NOT EXISTS market_context (
    timestamp          INTEGER PRIMARY KEY,
    london_usd         REAL,
    london_cny         REAL,
    domestic           REAL,
    silver_usd         REAL,
    gold_silver_ratio  REAL,
    premium_cny        REAL,
    premium_pct        REAL,
    basis_usd          REAL,
    dxy                REAL,
    vix                REAL,
    oil_gold_ratio     REAL,
    copper_gold_ratio  REAL,
    shfe_oi            REAL,
    shfe_volume        REAL,
    td_volume          REAL,
    shfe_td_spread     REAL,
    fx_rate            REAL,
    fx_as_of           TEXT,
    fx_source          TEXT,
    fx_age_seconds     REAL,
    missing            TEXT
)"""

#: 老库补列（生产已有数据，不能重建表）。
#: 全部可空：历史行本来就没记过汇率，补成 NULL 是如实表达「当时没记」。
_CONTEXT_MIGRATIONS: tuple[tuple[str, str], ...] = (
    ("fx_rate", "REAL"),
    ("fx_as_of", "TEXT"),
    ("fx_source", "TEXT"),
    ("fx_age_seconds", "REAL"),
)

#: 列顺序与 `MarketContext.as_row()` 必须一致
_COLUMNS = (
    "timestamp",
    "london_usd",
    "london_cny",
    "domestic",
    "silver_usd",
    "gold_silver_ratio",
    "premium_cny",
    "premium_pct",
    "basis_usd",
    "dxy",
    "vix",
    "oil_gold_ratio",
    "copper_gold_ratio",
    "shfe_oi",
    "shfe_volume",
    "td_volume",
    "shfe_td_spread",
    "fx_rate",
    "fx_as_of",
    "fx_source",
    "fx_age_seconds",
    "missing",
)

_INSERT = (
    f"INSERT OR REPLACE INTO market_context ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _COLUMNS)})"
)

#: 宏观/日级序列表（行情扩展 P3）。
#:
#: 与 `market_context` 的区别：那里是「同一时刻的一组比价」，一行含十几个字段；
#: 这里是「一条时间序列一个点」，因为各源的频率与滞后完全不同
#: （上期所 T+1、FRED T+1、COT 周度、ETF 当日）。
#:
#: `series` 用点号命名空间（`shfe.` / `fred.` / `cot.` / `etf.`），
#: 便于按源批量读写，也便于以后加新源而不改表。
#:
#: `day` 是**数据自身的日期**（COT 用报告日而非发布日）：判断「数据是否陈旧」
#: 必须看数据本身有多旧，而不是看我们什么时候抓的。
MARKET_DAILY_DDL = """CREATE TABLE IF NOT EXISTS market_daily (
    series TEXT NOT NULL,
    day    TEXT NOT NULL,
    value  REAL NOT NULL,
    as_of  TEXT,
    meta   TEXT,
    PRIMARY KEY (series, day)
) WITHOUT ROWID"""

_DAILY_COLUMNS = ("series", "day", "value", "as_of", "meta")

_DAILY_UPSERT = (
    "INSERT OR REPLACE INTO market_daily "
    f"({', '.join(_DAILY_COLUMNS)}) VALUES (?, ?, ?, ?, ?)"
)


class MarketMapper(SQLiteMapper):
    def __init__(self, db_file: str = MARKET_DB_FILE):
        super().__init__(db_file, wal=True, row_factory=False)
        self.init_table()

    def init_table(self) -> None:
        with self._session() as conn:
            conn.execute(MARKET_CONTEXT_DDL)
            self._migrate_context_columns(conn)
            conn.execute(MARKET_DAILY_DDL)

    @staticmethod
    def _migrate_context_columns(conn) -> None:
        """给已存在的 market_context 补 fx_* 列（幂等）"""
        existing = {row[1] for row in conn.execute("PRAGMA table_info(market_context)")}
        for name, ddl in _CONTEXT_MIGRATIONS:
            if name not in existing:
                try:
                    conn.execute(
                        f"ALTER TABLE market_context ADD COLUMN {name} {ddl}"
                    )
                except sqlite3.OperationalError as exc:
                    logger.warning(f"迁移 market_context.{name} 失败：{exc}")

    # ==================== 宏观/日级序列（market_daily） ====================

    def upsert_daily(self, rows: list[tuple]) -> int:
        """批量写入 `(series, day, value, as_of, meta)`；按主键幂等覆盖"""
        if not rows:
            return 0
        with self._session() as conn:
            conn.executemany(_DAILY_UPSERT, rows)
        return len(rows)

    def latest_daily(self, series: str) -> dict | None:
        with self._session() as conn:
            row = conn.execute(
                f"SELECT {', '.join(_DAILY_COLUMNS)} FROM market_daily "
                "WHERE series = ? ORDER BY day DESC LIMIT 1",
                (series,),
            ).fetchone()
        return dict(zip(_DAILY_COLUMNS, row, strict=True)) if row else None

    def latest_day(self, series: str) -> str | None:
        """该序列最新一天的日期字符串（YYYY-MM-DD），用于「是否该再抓一次」"""
        latest = self.latest_daily(series)
        return latest["day"] if latest else None

    def daily_series(self, series: str, limit: int = 400) -> list[dict]:
        """近 N 个点（正序）—— P4 算分位数/趋势要用"""
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_DAILY_COLUMNS)} FROM market_daily "
                "WHERE series = ? ORDER BY day DESC LIMIT ?",
                (series, limit),
            ).fetchall()
        return [dict(zip(_DAILY_COLUMNS, row, strict=True)) for row in reversed(rows)]

    def list_daily_series(self) -> list[str]:
        with self._session() as conn:
            rows = conn.execute(
                "SELECT DISTINCT series FROM market_daily ORDER BY series"
            ).fetchall()
        return [row[0] for row in rows]

    def count_daily(self) -> int:
        with self._session() as conn:
            row = conn.execute("SELECT COUNT(*) FROM market_daily").fetchone()
        return int(row[0]) if row else 0

    def save_context(self, timestamp: int, row: tuple) -> None:
        """`row` 为 `MarketContext.as_row()` 的输出（不含 timestamp 之外的派生）"""
        with self._session() as conn:
            conn.execute(_INSERT, (timestamp, *row))

    def get_latest_context(self) -> dict | None:
        with self._session() as conn:
            row = conn.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM market_context "
                "ORDER BY timestamp DESC LIMIT 1"
            ).fetchone()
        if row is None:
            return None
        data = dict(zip(_COLUMNS, row, strict=True))
        data["missing"] = _decode_missing(data.get("missing"))
        return data

    def get_context_series(self, hours: float, limit: int = 500) -> list[dict]:
        """近 N 小时的比价序列（正序）—— P4 算分位数/趋势要用"""
        cutoff = int(now().timestamp() - hours * 3600)
        with self._session() as conn:
            rows = conn.execute(
                f"SELECT {', '.join(_COLUMNS)} FROM market_context "
                "WHERE timestamp >= ? ORDER BY timestamp DESC LIMIT ?",
                (cutoff, limit),
            ).fetchall()
        series = [dict(zip(_COLUMNS, row, strict=True)) for row in reversed(rows)]
        for item in series:
            item["missing"] = _decode_missing(item.get("missing"))
        return series

    def count_context(self) -> int:
        with self._session() as conn:
            row = conn.execute("SELECT COUNT(*) FROM market_context").fetchone()
        return int(row[0]) if row else 0

    def prune_context(self, keep_days: int) -> int:
        """删除超过保留期的比价快照。

        288 条/天，一年不到 11 万行，本可以不裁；但保留裁剪能力，
        避免以后把采集频率调高之后没人记得清理。
        """
        cutoff = int(now().timestamp() - keep_days * 86400)
        with self._session() as conn:
            cur = conn.execute(
                "DELETE FROM market_context WHERE timestamp < ?", (cutoff,)
            )
            return cur.rowcount

    def optimize(self) -> None:
        with self._session() as conn:
            conn.execute("PRAGMA optimize")


def _decode_missing(raw) -> list[str]:
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return []
    return value if isinstance(value, list) else []


def encode_missing(names: list[str]) -> str | None:
    """把「哪几项没算出来」编码成入库格式（服务层不必知道是 JSON）"""
    return json.dumps(names, ensure_ascii=False) if names else None
