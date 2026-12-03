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
    missing            TEXT
)"""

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
    "missing",
)

_INSERT = (
    f"INSERT OR REPLACE INTO market_context ({', '.join(_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _COLUMNS)})"
)


class MarketMapper(SQLiteMapper):
    def __init__(self, db_file: str = MARKET_DB_FILE):
        super().__init__(db_file, wal=True, row_factory=False)
        self.init_table()

    def init_table(self) -> None:
        with self._session() as conn:
            conn.execute(MARKET_CONTEXT_DDL)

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
