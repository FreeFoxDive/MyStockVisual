"""
交易记录统计模块
================
SQLite 持久化的多账户交易日志：注册/登录、买卖记录增删改查、按周/月/年统计盈亏与胜率。

仅依赖 Python 标准库 (sqlite3 / hashlib / secrets)，与 visual 项目"零额外依赖"保持一致。

数据表:
  - users    用户账户 (PBKDF2-SHA256 口令哈希)
  - sessions 会话令牌 (30 天过期)
  - models   量化模型 (全局共享, 软删除)
  - trades   交易记录 (open 持仓 / closed 平仓, 可选关联 model_id, 可选止盈/止损/保本)
  - trade_legs 批次交易腿
  - monitor_alerts 持仓监控告警 (去重)

数据库文件默认位于 `visual/data/trades.db`。
"""

import hashlib
import hmac
import json
import math
import re
import secrets
import sqlite3
from bisect import bisect_right
from collections import deque
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

# ── 路径与常量 ──
SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_DB_PATH = SCRIPT_DIR / "data" / "trades.db"

_db_path = DEFAULT_DB_PATH

# 所有入库时间戳统一北京时间 (naive UTC+8), 与容器/系统时区无关,
# 避免 UTC 容器下 fired_at 显示差 8 小时、加速告警冷却误判刷屏。
_CST = timezone(timedelta(hours=8))


def _now():
    return datetime.now(_CST).replace(tzinfo=None)

PBKDF2_ITERATIONS = 200_000      # PBKDF2-SHA256 迭代次数
SESSION_TTL_DAYS = 30            # 会话有效期 (天)
MONITOR_ALERT_RETENTION_DAYS = 365   # 监控告警保留期 (天), 超期由 monitor 每日清理

# ── 预设理由分类 (参考券商/交易社区常用口径) ──
ENTRY_REASONS = [
    "突破买入",
    "均线金叉",
    "MACD金叉",
    "回踩支撑",
    "超跌反弹",
    "趋势跟随",
    "形态突破",
    "放量上涨/资金流入",
    "业绩增长/基本面改善",
    "估值低估",
    "政策利好/行业景气",
    "题材热点/消息面",
    "动力绿转",
    "动力蓝转",
    "一买",
    "二买",
    "三买",
    "其他",
]

EXIT_REASONS = [
    "止盈(达到目标价)",
    "止损(跌破止损位)",
    "初始止损",
    "保本止损",
    "吊灯回撤",
    "20日新低",
    "均线死叉/MACD死叉",
    "跌破支撑/破位",
    "基本面恶化",
    "利空消息/政策风险",
    "资金流出/放量下跌",
    "调仓换股",
    "时间止损(持有超期)",
    "动力红转",
    "一卖",
    "二卖",
    "三卖",
    "其他",
]

# 信号忽视记录的预设剔除理由 (量化管理页用; 与交易理由一样可再补自由文本)
IGNORE_REASONS = [
    "量能不足",
    "位置过高/追高风险",
    "涨停或无法买入",
    "大盘环境不佳",
    "板块/题材不持续",
    "业绩/基本面存疑",
    "估值过高",
    "流动性不足(成交额小)",
    "已有同标的持仓",
    "风控/仓位已满",
    "信号与模型不符",
    "其他",
]

# ── 量化模型种子 (对齐回测管线 A–E) ──
# 策略描述默认留空，不暴露内部策略细节
# hold_days: 推荐持仓交易日; None = 不发到期平仓提醒
SEED_MODELS = [
    ("A 60分钟超短", "", 3),
    ("B 日线波段", "", 20),
    ("C 日线波段·阳包阴", "", 10),
    ("D 动力管线", "", 7),
    ("E K线反转管线", "", None),
]
SEED_HOLD_DAYS = {name: days for name, _desc, days in SEED_MODELS if days is not None}

_UNSET = object()
HOLD_DAYS_MIN = 1
HOLD_DAYS_MAX = 250

# ── 数据库表结构 ──
SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    username      TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    salt          TEXT NOT NULL,
    is_admin         INTEGER NOT NULL DEFAULT 0,
    monitor_enabled  INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    user_id    INTEGER NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

CREATE TABLE IF NOT EXISTS models (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    hold_days   INTEGER,                  -- 推荐持仓交易日, 空=不提醒平仓
    exit_mode   TEXT NOT NULL DEFAULT '', -- '' 原风控 / 'chandelier' 吊灯
    active      INTEGER NOT NULL DEFAULT 1,
    created_at  TEXT NOT NULL,
    deleted_at  TEXT
);
-- 启用中的模型名唯一 (软删后同名可复用)
CREATE UNIQUE INDEX IF NOT EXISTS idx_models_name_active
    ON models(name) WHERE active = 1;

CREATE TABLE IF NOT EXISTS trades (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    symbol       TEXT NOT NULL,
    name         TEXT NOT NULL,
    status       TEXT NOT NULL,           -- 'open' 持仓 / 'closed' 已平仓
    entry_price  REAL NOT NULL,
    exit_price   REAL,                    -- open 时为空
    quantity     INTEGER NOT NULL,        -- 数量/股数
    entry_date   TEXT NOT NULL,           -- YYYY-MM-DD
    exit_date    TEXT,                    -- YYYY-MM-DD
    entry_time   TEXT,                    -- 交易所当地时间 HH:MM 或 HH:MM:SS
    exit_time    TEXT,
    financing_rate REAL,                  -- 单笔买入的融资年利率快照，NULL 为自有资金
    entry_reason TEXT NOT NULL,
    entry_note   TEXT,
    exit_reason  TEXT,                    -- open 时为空
    exit_note    TEXT,
    model_id     INTEGER,                 -- 量化模型 (可空, 软删不影响历史)
    type         TEXT NOT NULL DEFAULT 'simple',  -- 'simple' 单笔 / 'batch' 批次 / 'reverse_repo' 逆回购
    take_profit  REAL,                    -- 建议止盈价, 可空
    stop_loss    REAL,                    -- 建议止损价, 可空
    breakeven    REAL,                    -- 建议保本价, 可空
    atr_n        REAL,                    -- 吊灯 N (ATR), 仅吊灯模型
    ch_entry_date TEXT,                   -- 批次当前连续持仓首日，entry_date 仍为历史首买日
    batch_basis_key TEXT,                 -- 多笔买入的吊灯成本口径，防止同均价异日期的快照串用
    ch_asof      TEXT,                    -- 吊灯当日快照日期
    ch_stop      REAL,                    -- 当日盘中止损
    ch_armed     INTEGER,                 -- 保本已开 1/0
    ch_close     REAL,                    -- 当日收盘线
    ch_reason    TEXT,                    -- 吊灯回撤 / 20日新低 / 初始止损 / 保本
    ch_held      INTEGER,                 -- 含今日的有量持有天数
    ch_expire    INTEGER,                 -- 今日是第 15 个有量交易日
    ch_entry_scale REAL,                  -- 原成交价换至快照价位口径的倍率
    ch_basis_entry REAL,                  -- 开盘时持仓均价（逐笔换至快照价格口径）
    ch_reference_close REAL,              -- 上一有量交易日收盘（与快照同一口径）
    ch_basis_verified INTEGER,            -- 当日真实行情已核对快照的价格口径
    ch_pending   TEXT,                    -- 跌停封板时已触发的退出原因，开板提醒后清空
    ch_pending_day TEXT,                  -- 首次封板触发日，用于区分跨日补算的先后
    repo_days    INTEGER,                 -- 逆回购实际计息天数 (默认=期限, 可覆盖节假日放大)
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (model_id) REFERENCES models(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_trades_user_exit   ON trades(user_id, exit_date);
CREATE INDEX IF NOT EXISTS idx_trades_user_symbol ON trades(user_id, symbol);

CREATE TABLE IF NOT EXISTS signal_ignores (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,     -- 记录人
    symbol        TEXT NOT NULL,
    name          TEXT NOT NULL,
    model_id      INTEGER NOT NULL,     -- 模型必填 (软删模型仍保留历史行, 故 RESTRICT 不会误伤)
    reason        TEXT NOT NULL,        -- 剔除理由 (预设), 不可为空
    reason_note   TEXT,                 -- 剔除理由补充 (自由文本), 可空
    signal_date   TEXT NOT NULL,        -- YYYY-MM-DD
    current_price REAL,                 -- 现价, 可空
    take_profit   REAL,                 -- 止盈, 可空
    breakeven     REAL,                 -- 保本, 可空
    stop_loss     REAL,                 -- 止损, 可空
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (model_id) REFERENCES models(id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_signal_ignores_symbol ON signal_ignores(symbol);
CREATE INDEX IF NOT EXISTS idx_signal_ignores_date   ON signal_ignores(signal_date);

CREATE TABLE IF NOT EXISTS trade_legs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id   INTEGER NOT NULL,
    side       TEXT NOT NULL,            -- 'buy' | 'sell'
    price      REAL NOT NULL,
    quantity   INTEGER NOT NULL,
    date       TEXT NOT NULL,            -- YYYY-MM-DD
    time       TEXT,                     -- HH:MM[:SS], 可选; 用于同日内正T/反T排序
    financing_rate REAL,                 -- 仅融资买入有值，卖出按融资买入先后自动还款
    reason     TEXT,                     -- 该腿理由 (自由文本)
    note       TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (trade_id) REFERENCES trades(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_trade_legs_trade ON trade_legs(trade_id, date, id);

CREATE TABLE IF NOT EXISTS monitor_alerts (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL,
    trade_id    INTEGER,
    symbol      TEXT NOT NULL,
    alert_type  TEXT NOT NULL,
    trade_date  TEXT NOT NULL,
    fired_at    TEXT NOT NULL,
    price       REAL,
    detail      TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
    FOREIGN KEY (trade_id) REFERENCES trades(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS idx_monitor_alerts_lookup
    ON monitor_alerts(user_id, symbol, alert_type, fired_at);
CREATE INDEX IF NOT EXISTS idx_monitor_alerts_trade_day
    ON monitor_alerts(trade_id, trade_date, alert_type);

CREATE TABLE IF NOT EXISTS chandelier_close_checks (
    trade_id INTEGER NOT NULL REFERENCES trades(id) ON DELETE CASCADE,
    day      TEXT NOT NULL,
    snapshot TEXT NOT NULL,
    done     INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (trade_id, day)
);
CREATE INDEX IF NOT EXISTS idx_ch_close_due ON chandelier_close_checks(day) WHERE done=0;

CREATE TABLE IF NOT EXISTS price_alerts (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       INTEGER NOT NULL,
    symbol        TEXT NOT NULL,
    name          TEXT,
    rule          TEXT NOT NULL,        -- JSON 数组: [{"metric":"price","op":">=","value":2000}, ...] AND 组合
    note          TEXT,
    enabled       INTEGER NOT NULL DEFAULT 1,
    last_fired_at TEXT,
    created_at    TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_price_alerts_user ON price_alerts(user_id, enabled);

CREATE TABLE IF NOT EXISTS chart_drawings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL,
    symbol     TEXT NOT NULL,
    period     TEXT NOT NULL,
    drawings   TEXT NOT NULL,           -- JSON 数组 (前端 drawings.js 结构)
    updated_at TEXT NOT NULL,
    revision   INTEGER NOT NULL DEFAULT 0,
    version_required INTEGER NOT NULL DEFAULT 0,
    UNIQUE(user_id, symbol, period),
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);

-- 单独版本化。旧版画线客户端会丢弃不认识的画线类型并整组写回。
CREATE TABLE IF NOT EXISTS chan_lines (
    user_id    INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    symbol     TEXT NOT NULL,
    period     TEXT NOT NULL,
    lines      TEXT NOT NULL,
    revision   INTEGER NOT NULL,
    PRIMARY KEY (user_id, symbol, period)
);

-- 只记录主动调整过的选项。缺少的字段让旧线继续沿用原值。
CREATE TABLE IF NOT EXISTS chan_preferences (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    preferences TEXT NOT NULL,
    revision   INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS chart_drawing_links (
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    symbol        TEXT NOT NULL,
    parent_period TEXT NOT NULL,
    parent_id     TEXT NOT NULL,
    start_id      TEXT NOT NULL,
    end_id        TEXT NOT NULL,
    child_period  TEXT NOT NULL,
    child_id      TEXT NOT NULL,
    automatic     INTEGER NOT NULL,
    primary_link  INTEGER NOT NULL,
    active        INTEGER NOT NULL DEFAULT 1,
    parked        TEXT,
    PRIMARY KEY (user_id, symbol, parent_period, parent_id, start_id, end_id)
);
CREATE INDEX IF NOT EXISTS idx_chart_drawing_links_child
    ON chart_drawing_links(user_id, symbol, child_period, child_id);

-- 趋势线监控触发状态 (仅记 last_fired_at, 配置挂在 chart_drawings 的 JSON 内)
CREATE TABLE IF NOT EXISTS trendline_monitor_state (
    user_id       INTEGER NOT NULL,
    drawing_id    TEXT NOT NULL,         -- 画线对象 id (前端 uid)
    symbol        TEXT NOT NULL,
    period        TEXT NOT NULL,
    last_fired_at TEXT,
    PRIMARY KEY (user_id, drawing_id)
);
CREATE INDEX IF NOT EXISTS idx_trendline_state_symbol
    ON trendline_monitor_state(symbol);

-- 选股任务 (排队/运行/历史): 每用户只见自己的, 管理员另走 /api/admin/screener/runs
CREATE TABLE IF NOT EXISTS screener_runs (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id      INTEGER NOT NULL,
    status       TEXT NOT NULL,           -- queued/running/done/stopped/error
    mode         TEXT NOT NULL DEFAULT 'and',
    conditions   TEXT NOT NULL,           -- JSON 数组 (含 label 快照, 便于回显)
    universe     TEXT NOT NULL DEFAULT 'stock+etf',
    count_limit  INTEGER,                 -- 兼容旧 count 参数; NULL = 不限
    price_mode   TEXT NOT NULL DEFAULT 'close',   -- close=收盘口径 / live=盘中补当日bar
    stop_requested INTEGER NOT NULL DEFAULT 0,
    progress     INTEGER NOT NULL DEFAULT 0,
    total        INTEGER NOT NULL DEFAULT 0,
    truncated    INTEGER NOT NULL DEFAULT 0,  -- 结果被 SCREENER_RESULT_MAX 截断
    n_results    INTEGER,                 -- 结果行数 (摘要查询用, 避免解析 results)
    results      TEXT,                    -- JSON 数组
    data_version TEXT,                    -- 因子/行情数据版本 (第二批启用)
    cache_key    TEXT,                    -- 结果去重键 (第二批启用)
    error        TEXT,
    queued_at    TEXT NOT NULL,
    started_at   TEXT,
    done_at      TEXT,
    FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_screener_runs_user ON screener_runs(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_screener_runs_status ON screener_runs(status, id);
CREATE INDEX IF NOT EXISTS idx_screener_runs_cache ON screener_runs(cache_key, status);
"""


# ── 交易费率默认值 ──
# 比例均为小数 (如 0.0001 = 万分之一); reverse_repo_rates 为国债逆回购佣金率
# (十万分之X → 小数, 键为期限天数)。
DEFAULT_FEES = {
    "commission_rate_stock": 0.0001,   # 沪深股票 佣金 万一
    "commission_rate_etf":   0.0001,   # ETF     佣金 万一
    "commission_rate_hk":    0.0001,   # 港股通  佣金 万一
    "min_commission":        5.0,      # A股/ETF 每笔佣金起点 (元, 买卖各算)
    "stamp_duty_rate":       0.0005,   # 印花税 0.05% 仅卖出 (ETF 免征)
    "transfer_fee_rate":     0.00001,  # 过户费 0.001% 买卖双向
    "financing_rate":        0.0699,   # 融资买入默认年利率 6.99%，仅录入时使用
    "reverse_repo_rates": {            # 国债逆回购 佣金率 (十万分之X → 小数)
        "1": 0.00001, "2": 0.00002, "3": 0.00003, "4": 0.00004,
        "7": 0.00005, "14": 0.00010, "28": 0.00020,
        "91": 0.00030, "182": 0.00030,
    },
}

# 逆回购代码 → 期限 (天)
_REPO_SSE = {"001": "1", "002": "2", "003": "3", "004": "4", "007": "7",
             "014": "14", "028": "28", "091": "91", "182": "182"}   # 204xxx.SH
_REPO_SZSE = {"810": "1", "811": "2", "800": "3", "809": "4", "801": "7",
              "802": "14", "803": "28", "805": "91", "806": "182"}  # 1318xx.SZ


def _now_iso():
    return _now().isoformat(timespec="seconds")


def init_db(db_path=None):
    """建库建表 (幂等)。传入 db_path 可覆盖默认位置。"""
    global _db_path
    if db_path is not None:
        _db_path = Path(db_path)
    _db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(_db_path))
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        conn.executescript(SCHEMA)
        if __package__:
            from . import macd_store, review_store
            from .weekly_store import init_schema as init_weekly
        else:
            import macd_store
            import review_store
            from weekly_store import init_schema as init_weekly
        macd_store.init_schema(conn)
        review_store.init_schema(conn)
        review_store.cleanup_pending(conn)
        init_weekly(conn)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS weekly_service_keys (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                prefix TEXT NOT NULL, digest BLOB NOT NULL UNIQUE,
                created_at TEXT NOT NULL, last_used_at TEXT, revoked_at TEXT
            )
        """)
        drawing_cols = {row[1] for row in conn.execute("PRAGMA table_info(chart_drawings)")}
        for column in ("revision", "version_required"):
            if column not in drawing_cols:
                conn.execute(f"ALTER TABLE chart_drawings ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        # 迁移: 旧库 users 表补 is_admin 列 (CREATE TABLE IF NOT EXISTS 不会加列)
        cols = {r[1] for r in conn.execute("PRAGMA table_info(users)")}
        if "is_admin" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN is_admin INTEGER NOT NULL DEFAULT 0")
        # 迁移: 旧库 trades 表补 model_id 列
        tcols = {r[1] for r in conn.execute("PRAGMA table_info(trades)")}
        if "model_id" not in tcols:
            conn.execute(
                "ALTER TABLE trades ADD COLUMN model_id INTEGER "
                "REFERENCES models(id) ON DELETE SET NULL"
            )
        # 迁移: 旧库 trades 表补 type 列 (默认 'simple', 老数据零改动)
        if "type" not in tcols:
            conn.execute(
                "ALTER TABLE trades ADD COLUMN type TEXT NOT NULL DEFAULT 'simple'"
            )
        if conn.execute("PRAGMA user_version").fetchone()[0] < 1:
            conn.execute(
                "UPDATE trades SET entry_date=(SELECT MIN(date) FROM trade_legs "
                "WHERE trade_id=trades.id AND side='buy') WHERE type='batch' AND EXISTS "
                "(SELECT 1 FROM trade_legs WHERE trade_id=trades.id AND side='buy' AND date<trades.entry_date)"
            )
            conn.execute("PRAGMA user_version=1")
        # 迁移: 旧库 users 表补 fee_config 列 (TEXT 存 JSON; NULL = 用默认值)
        if "fee_config" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN fee_config TEXT")
        # 迁移: 旧库 users 表补 monitor_enabled 列 (管理员恒开，普通用户可自行开启)
        if "monitor_enabled" not in cols:
            conn.execute(
                "ALTER TABLE users ADD COLUMN monitor_enabled INTEGER NOT NULL DEFAULT 0"
            )
        # 迁移: 搜索/浏览历史 (JSON 数组, 跟账号走, 不依赖浏览器 localStorage)
        if "search_history" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN search_history TEXT")
        # 迁移: 图表面板设置 (JSON 对象, 跟账号同步, 跨设备/换浏览器恢复)
        if "panel_config" not in cols:
            conn.execute("ALTER TABLE users ADD COLUMN panel_config TEXT")
        # 迁移: 旧库 trades 表补风控价格列 (可空, 老数据零改动)
        for col in ("take_profit", "stop_loss", "breakeven"):
            if col not in tcols:
                conn.execute(f"ALTER TABLE trades ADD COLUMN {col} REAL")
        # 迁移: 旧库 trades 表补逆回购计息天数列 (可空, 老数据零改动)
        if "repo_days" not in tcols:
            conn.execute("ALTER TABLE trades ADD COLUMN repo_days INTEGER")
        if "financing_rate" not in {r[1] for r in conn.execute("PRAGMA table_info(trade_legs)")}:
            conn.execute("ALTER TABLE trade_legs ADD COLUMN financing_rate REAL")
        for col, decl in (
            ("entry_time", "TEXT"),
            ("exit_time", "TEXT"),
            ("financing_rate", "REAL"),
            ("atr_n", "REAL"),
            ("ch_entry_date", "TEXT"),
            ("batch_basis_key", "TEXT"),
            ("ch_asof", "TEXT"),
            ("ch_stop", "REAL"),
            ("ch_armed", "INTEGER"),
            ("ch_close", "REAL"),
            ("ch_reason", "TEXT"),
            ("ch_held", "INTEGER"),
            ("ch_expire", "INTEGER"),
            ("ch_entry_scale", "REAL"),
            ("ch_basis_entry", "REAL"),
            ("ch_reference_close", "REAL"),
            ("ch_basis_verified", "INTEGER"),
            ("ch_pending", "TEXT"),
            ("ch_pending_day", "TEXT"),
        ):
            if col not in tcols:
                conn.execute(f"ALTER TABLE trades ADD COLUMN {col} {decl}")
        # 迁移: 旧库 screener_runs 补 truncated 列 (结果被上限截断的标记; 老数据零改动)
        scols = {r[1] for r in conn.execute("PRAGMA table_info(screener_runs)")}
        if scols and "stop_requested" not in scols:
            conn.execute("ALTER TABLE screener_runs ADD COLUMN stop_requested INTEGER NOT NULL DEFAULT 0")
        if scols and "truncated" not in scols:
            conn.execute("ALTER TABLE screener_runs ADD COLUMN truncated INTEGER NOT NULL DEFAULT 0")
        # 迁移: n_results 让摘要查询不用解析 results JSON; 老行回填一次
        if scols and "n_results" not in scols:
            conn.execute("ALTER TABLE screener_runs ADD COLUMN n_results INTEGER")
            conn.execute(
                "UPDATE screener_runs SET n_results = "
                "(length(results) - length(replace(results, '\"symbol\"', ''))) / 8 "
                "WHERE results IS NOT NULL AND n_results IS NULL")
        # 迁移: 旧库 models 表补 hold_days; 仅在刚加列时回填 A–D 默认值, 之后不覆盖人工修改
        mcols = {r[1] for r in conn.execute("PRAGMA table_info(models)")}
        if "hold_days" not in mcols:
            conn.execute("ALTER TABLE models ADD COLUMN hold_days INTEGER")
            for name, days in SEED_HOLD_DAYS.items():
                conn.execute(
                    "UPDATE models SET hold_days=? WHERE name=?", (days, name)
                )
        if "exit_mode" not in mcols:
            conn.execute(
                "ALTER TABLE models ADD COLUMN exit_mode TEXT NOT NULL DEFAULT ''"
            )
        # 编辑建仓参数会清空 ch_asof，同时丢弃基于旧参数排队的收盘检查。
        conn.execute("CREATE TRIGGER IF NOT EXISTS reset_ch_close_checks "
                     "AFTER UPDATE OF ch_asof ON trades WHEN NEW.ch_asof IS NULL "
                     "BEGIN DELETE FROM chandelier_close_checks WHERE trade_id=NEW.id; END")
        # 种子模型 A–E (仅当 models 表为空时插入, 含停用行也计入)
        n = conn.execute("SELECT COUNT(*) FROM models").fetchone()[0]
        if n == 0:
            conn.executemany(
                "INSERT INTO models (name, description, hold_days, created_at) "
                "VALUES (?,?,?,?)",
                [(name, desc, days, _now_iso()) for name, desc, days in SEED_MODELS],
            )
        conn.commit()
    finally:
        conn.close()


def get_conn():
    """短连接 (每操作独立, 线程安全)。"""
    conn = sqlite3.connect(str(_db_path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


# ── 交易费率: 类型识别与单笔费用计算 ──
def classify_symbol(symbol):
    """按代码识别交易类型。

    返回 ("stock"|"etf"|"hk", None) 或 ("reverse_repo", 期限天数)。
    兼容多种写法: 00700 / 00700.HK / 600031.SH / 513290.SH / 204001.SH / 131810.SZ。
    """
    s = (symbol or "").upper()
    code = s.split(".")[0]
    if code.startswith("204") and code[3:] in _REPO_SSE:
        return ("reverse_repo", _REPO_SSE[code[3:]])
    if code.startswith("1318") and code[3:] in _REPO_SZSE:
        return ("reverse_repo", _REPO_SZSE[code[3:]])
    if s.endswith(".HK"):
        return ("hk", None)
    if len(code) == 6 and code[:2] in ("51", "56", "58", "15", "16"):
        return ("etf", None)   # 沪 51/56/58, 深 15/16 (含 LOF, 费率同 ETF)
    if code.isdigit() and len(code) < 6:
        return ("hk", None)    # 5 位及以下数字 → 港股通
    return ("stock", None)


def fee_cents(value):
    """费用内部保留四位，展示和汇总统一按十进制四舍五入到分。"""
    return float(Decimal(str(round(value, 4))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def pnl_cents(value, financed):
    """融资买入即便当日还清也按手续费规则取分，普通交易沿用原口径。"""
    return fee_cents(value) if financed else round(value, 2)


def _calc_fee_detail(trade, fees, side="closed", *, as_of=None):
    """计算单笔交易费用明细, fees 为已合并默认值的费率 dict。

    side="closed": 完整往返 (买入+卖出佣金 / 印花税 / 双向过户费);
    side="open":   买入侧费用和截至 as_of（默认北京时间今天）的融资利息。
    返回 dict: buy_comm/sell_comm/stamp/transfer/financing_interest/total (元)。
    """
    kind, tenor = classify_symbol(trade["symbol"])
    buy_amt = trade["entry_price"] * trade["quantity"]

    if kind == "reverse_repo":
        # 逆回购佣金: 成交额 × 期限费率 (单边), 仅买入算一次
        rate = fees.get("reverse_repo_rates", {}).get(tenor, 0.0)
        total = round(buy_amt * rate, 4)
        return {"buy_comm": 0.0, "sell_comm": 0.0, "stamp": 0.0,
                "transfer": 0.0, "total": total}

    rate = fees.get(
        {
            "stock": "commission_rate_stock",
            "etf": "commission_rate_etf",
            "hk": "commission_rate_hk",
        }[kind],
        0.0,
    )
    min_comm = fees.get("min_commission", 0.0) if kind in ("stock", "etf") else 0.0
    buy_comm = buy_amt * rate
    if min_comm:
        buy_comm = max(buy_comm, min_comm)
    buy_transfer = buy_amt * fees.get("transfer_fee_rate", 0.0)

    sell_comm = 0.0
    stamp = 0.0
    sell_transfer = 0.0
    if side == "closed":
        sell_amt = (trade["exit_price"] or 0.0) * trade["quantity"]
        sell_comm = sell_amt * rate
        if min_comm:
            sell_comm = max(sell_comm, min_comm)
        # 印花税: 仅卖出, 且 ETF 免征
        stamp = 0.0 if kind == "etf" else sell_amt * fees.get("stamp_duty_rate", 0.0)
        sell_transfer = sell_amt * fees.get("transfer_fee_rate", 0.0)

    interest = 0.0
    if trade.get("financing_rate") is not None:
        schedule = FinancingSchedule(trade_legs_for_calculation(trade))
        interest = schedule.accrued(as_of or trade.get("exit_date") or _today_iso())
    return {
        "buy_comm": round(buy_comm, 4),
        "sell_comm": round(sell_comm, 4),
        "stamp": round(stamp, 4),
        "transfer": round(buy_transfer + sell_transfer, 4),
        "financing_interest": interest,
        "total": round(buy_comm + sell_comm + stamp + buy_transfer + sell_transfer + interest, 4),
    }


def _calc_fees(trade, fees, side="closed"):
    """计算单笔交易费用合计 (元), 见 _calc_fee_detail。"""
    return _calc_fee_detail(trade, fees, side)["total"]


def _calc_side_fees(symbol, side, price, quantity, fees):
    """单边费用明细 (供批次交易每条腿各算一次)。

    side='buy'/'sell'。返回 dict: comm / stamp / transfer / total (元, 各 round(...,4))。
    与 _calc_fee_detail 的费率口径一致, 仅把买入侧/卖出侧拆开, 便于按腿累加。
    """
    kind, tenor = classify_symbol(symbol)
    amt = (price or 0.0) * quantity

    if kind == "reverse_repo":
        # 逆回购佣金: 成交额 × 期限费率 (单边), 仅买入算一次
        rate = fees.get("reverse_repo_rates", {}).get(tenor, 0.0)
        total = round(amt * rate, 4) if side == "buy" else 0.0
        return {"comm": 0.0, "stamp": 0.0, "transfer": 0.0, "total": total}

    rate = fees.get(
        {
            "stock": "commission_rate_stock",
            "etf": "commission_rate_etf",
            "hk": "commission_rate_hk",
        }[kind],
        0.0,
    )
    min_comm = fees.get("min_commission", 0.0) if kind in ("stock", "etf") else 0.0
    comm = amt * rate
    if min_comm:
        comm = max(comm, min_comm)
    transfer = amt * fees.get("transfer_fee_rate", 0.0)
    stamp = 0.0
    if side == "sell" and kind != "etf":
        stamp = amt * fees.get("stamp_duty_rate", 0.0)

    return {
        "comm": round(comm, 4),
        "stamp": round(stamp, 4),
        "transfer": round(transfer, 4),
        "total": round(comm + stamp + transfer, 4),
    }


def _financing_rate(value):
    """返回 (利率, 校验文案)。交易表用 NULL 区分自有资金，0% 仍算融资买入。"""
    try:
        rate = float(value)
    except (TypeError, ValueError, OverflowError):
        return None, "融资年利率无效"
    if isinstance(value, bool) or not math.isfinite(rate) or rate < 0:
        return None, "融资年利率须为非负有限数"
    return rate, None


def _clean_fees(config):
    """校验并规范化费率配置; 非法值抛 ValueError。仅保留 DEFAULT_FEES 中已知键。"""
    if not isinstance(config, dict):
        raise ValueError("配置必须是对象")

    def _num(key, allow_zero=True):
        v = config.get(key)
        if v is None:
            return None  # 未提供 → 由调用方保留默认
        try:
            f = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{key} 必须是数字")
        if allow_zero:
            if f < 0:
                raise ValueError(f"{key} 不能为负")
        elif f <= 0:
            raise ValueError(f"{key} 必须大于 0")
        return f

    clean = {}
    if "financing_rate" in config:
        rate, err = _financing_rate(config["financing_rate"])
        if err:
            raise ValueError(err)
        clean["financing_rate"] = rate
    for key in ("commission_rate_stock", "commission_rate_etf", "commission_rate_hk",
                "stamp_duty_rate", "transfer_fee_rate"):
        v = _num(key)
        if v is not None:
            clean[key] = v
    v = _num("min_commission", allow_zero=False)
    if v is not None:
        clean["min_commission"] = v

    rr = config.get("reverse_repo_rates")
    if rr is not None:
        if not isinstance(rr, dict):
            raise ValueError("reverse_repo_rates 必须是对象")
        clean_rr = {}
        for tenor in DEFAULT_FEES["reverse_repo_rates"]:
            tv = rr.get(tenor)
            if tv is None:
                continue
            try:
                f = float(tv)
            except (TypeError, ValueError):
                raise ValueError(f"reverse_repo_rates.{tenor} 必须是数字")
            if f < 0:
                raise ValueError(f"reverse_repo_rates.{tenor} 不能为负")
            clean_rr[tenor] = f
        clean["reverse_repo_rates"] = clean_rr
    return clean


def get_user_fees(user_id):
    """读取用户费率 (未设置则返回默认值)。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT fee_config FROM users WHERE id=?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if row and row["fee_config"]:
        try:
            merged = dict(DEFAULT_FEES)
            merged.update(json.loads(row["fee_config"]))
            return merged
        except (ValueError, TypeError):
            pass
    return dict(DEFAULT_FEES)


def update_user_fees(user_id, config):
    """保存用户费率 (校验并规范化后写库)。"""
    clean = _clean_fees(config)
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET fee_config=? WHERE id=?",
            (json.dumps(clean), user_id),
        )
        conn.commit()
    finally:
        conn.close()
    return clean


# ── 口令哈希 ──
def hash_password(password, salt=None):
    """PBKDF2-SHA256 派生密钥，返回 (hash_hex, salt_hex)。"""
    if salt is None:
        salt = secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), bytes.fromhex(salt), PBKDF2_ITERATIONS
    )
    return dk.hex(), salt


def verify_password(password, salt, password_hash):
    dk, _ = hash_password(password, salt)
    return hmac.compare_digest(dk, password_hash)


# ── 鉴权 ──
def create_user(username, password, is_admin=False):
    """创建用户并返回 user_id（不登录）。用户名已存在抛 ValueError。"""
    username = username.strip()
    if not (2 <= len(username) <= 32):
        raise ValueError("用户名长度需 2~32 个字符")
    if len(password) < 6:
        raise ValueError("密码至少 6 位")

    password_hash, salt = hash_password(password)
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO users(username, password_hash, salt, is_admin, created_at) VALUES(?,?,?,?,?)",
            (username, password_hash, salt, 1 if is_admin else 0, _now_iso()),
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError("用户名已存在")
    finally:
        conn.close()


def login(username, password):
    """校验口令，成功返回 (token, expires_iso)，失败返回 None。"""
    username = username.strip()
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, password_hash, salt FROM users WHERE username=?", (username,)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    if not verify_password(password, row["salt"], row["password_hash"]):
        return None
    return create_session(row["id"])


def create_session(user_id):
    token = secrets.token_hex(32)
    now = _now()
    expires = now + timedelta(days=SESSION_TTL_DAYS)
    conn = get_conn()
    try:
        # 顺带清扫: 过期 session 只有原 token 复现时才会被 get_session 删除,
        # 被遗弃的登录行会无限累积, 每次新建会话时一次性清掉
        conn.execute("DELETE FROM sessions WHERE expires_at < ?",
                     (now.isoformat(timespec="seconds"),))
        conn.execute(
            "INSERT INTO sessions(token, user_id, created_at, expires_at) VALUES(?,?,?,?)",
            (token, user_id, now.isoformat(timespec="seconds"),
             expires.isoformat(timespec="seconds")),
        )
        conn.commit()
    finally:
        conn.close()
    return token, expires.isoformat(timespec="seconds")


def get_session(token):
    """根据令牌返回当前用户 dict {id, username, is_admin, monitor_enabled}，无效/过期返回 None。"""
    if not token:
        return None
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT s.token, s.expires_at, u.id, u.username, u.is_admin, u.monitor_enabled "
            "FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token = ?",
            (token,),
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    try:
        expires = datetime.fromisoformat(row["expires_at"])
    except ValueError:
        return None
    if expires < _now():
        delete_session(token)
        return None
    return {
        "id": row["id"],
        "username": row["username"],
        "is_admin": bool(row["is_admin"]),
        "monitor_enabled": bool(row["monitor_enabled"]),
    }


def delete_session(token):
    if not token:
        return
    conn = get_conn()
    try:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
        conn.commit()
    finally:
        conn.close()


# ── 搜索/浏览历史 (跟账号持久化) ──
SEARCH_HISTORY_MAX = 20


def _normalize_search_history(raw):
    """校验为 [{symbol, name, ts?}, ...]，最多 SEARCH_HISTORY_MAX 条。

    排序：有 ts 的按 ts 降序在前；无 ts 的旧数据一律排在后面（保持原相对顺序）。
    同 symbol：优先保留带 ts 的；都有 ts 取较大者；都无 ts 保留先出现的。
    """
    if not isinstance(raw, list):
        return []
    best = {}
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        symbol = str(item.get("symbol") or "").strip()[:32]
        name = str(item.get("name") or symbol).strip()[:64]
        if not symbol:
            continue
        name = name or symbol
        ts = None
        if "ts" in item and item.get("ts") is not None:
            try:
                ts_val = int(item["ts"])
                if ts_val >= 0:
                    ts = ts_val
            except (TypeError, ValueError):
                ts = None
        entry = {"symbol": symbol, "name": name, "_i": i}
        if ts is not None:
            entry["ts"] = ts
        prev = best.get(symbol)
        if prev is None:
            best[symbol] = entry
            continue
        prev_ts = prev.get("ts")
        if ts is not None and (prev_ts is None or ts >= prev_ts):
            best[symbol] = entry
        # else: 当前无 ts 而 prev 有 ts → 保留 prev；都无 ts → 保留先出现的 prev

    with_ts = [e for e in best.values() if "ts" in e]
    without_ts = [e for e in best.values() if "ts" not in e]
    with_ts.sort(key=lambda e: e["ts"], reverse=True)
    without_ts.sort(key=lambda e: e["_i"])
    out = []
    for e in with_ts + without_ts:
        row = {"symbol": e["symbol"], "name": e["name"]}
        if "ts" in e:
            row["ts"] = e["ts"]
        out.append(row)
        if len(out) >= SEARCH_HISTORY_MAX:
            break
    return out


def get_search_history(user_id):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT search_history FROM users WHERE id=?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row or not row["search_history"]:
        return []
    try:
        raw = json.loads(row["search_history"])
    except (TypeError, json.JSONDecodeError):
        return []
    return _normalize_search_history(raw)


def set_search_history(user_id, history, *, allow_clear=True):
    """写入搜索历史。allow_clear=False 时，禁止用空列表抹掉已有记录（防客户端清缓存误上传）。"""
    cleaned = _normalize_search_history(history)
    if not cleaned and not allow_clear:
        existing = get_search_history(user_id)
        if existing:
            return existing
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET search_history=? WHERE id=?",
            (json.dumps(cleaned, ensure_ascii=False), user_id),
        )
        conn.commit()
    finally:
        conn.close()
    return cleaned


def delete_search_history(user_id, symbol):
    """删除单条搜索历史，返回删除后的列表。

    这是用户显式删除，与 set_search_history 的 allow_clear=False 保护相反：
    允许删到空列表，否则最后一条永远删不掉，下次前端同步会把它合并回来。
    symbol 精确匹配（与前端 h.symbol !== symbol 一致）；未命中则不写库。
    """
    key = str(symbol or "").strip()[:32]
    existing = get_search_history(user_id)
    if not key:
        return existing
    left = [h for h in existing if h["symbol"] != key]
    if len(left) == len(existing):
        return existing
    return set_search_history(user_id, left, allow_clear=True)


# ── 图表面板设置 (跟账号同步) ──
# 白名单与前端 saveConfig() 对齐; 未知键一律丢弃, 避免把任意 JSON 存进账号。
PANEL_CONFIG_BOOL_KEYS = (
    "volume", "macd", "kdj", "rsi", "atr", "obv", "chip", "info", "depth",
    "tipRsi", "tipKdj", "tipAtr", "impulse", "channel", "gap", "boll", "annualMa", "chanLines",
    "wr", "cci", "bias", "dmi", "cross", "patterns", "logScale", "risk",
    "periodMore", "indMore", "polyNumbers",
)
PANEL_CONFIG_ADJUSTS = ("forward", "hfq", "none")


def _normalize_panel_config(raw):
    """校验面板设置为 {key: value}，仅保留白名单键与合法取值。"""
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key in PANEL_CONFIG_BOOL_KEYS:
        if key in raw:
            out[key] = bool(raw[key])
    adjust = raw.get("adjust")
    if adjust in PANEL_CONFIG_ADJUSTS:
        out["adjust"] = adjust
    ma = raw.get("maPeriods")
    if (isinstance(ma, list) and len(ma) == 3
            and all(isinstance(n, int) and not isinstance(n, bool) and 0 < n <= 250 for n in ma)):
        out["maPeriods"] = list(ma)
    boll = raw.get("bollParams")
    if isinstance(boll, dict):
        n, k = boll.get("n"), boll.get("k")
        if (isinstance(n, int) and not isinstance(n, bool) and n > 1
                and isinstance(k, (int, float)) and not isinstance(k, bool) and k > 0):
            out["bollParams"] = {"n": n, "k": float(k)}
    pos = _clean_pos_calc(raw.get("posCalc"))
    if pos is not None:
        out["posCalc"] = pos
    return out


def _clean_pos_calc(raw):
    """仓位计算参数: 本金 1000..1e9, 风险% 0.05..50, 止损倍数 0.1..20, ATR 14 或 20。

    ATR 四字段任一非法则整包丢弃。半凯利是可选展示: 脏字段回退默认, 不抹掉合法 ATR。
    手填胜率/盈亏比在模型源下也保留, 计算不读它们, 切回手动时还在。
    """
    if not isinstance(raw, dict):
        return None

    def num(v, lo, hi):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        n = float(v)
        if n != n or n in (float("inf"), float("-inf")) or n < lo or n > hi:
            return None
        return int(n) if n.is_integer() else n

    def opt_num(v, lo, hi, *, open_lo=False):
        if v is None:
            return None
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return None
        n = float(v)
        if n != n or n in (float("inf"), float("-inf")) or n > hi:
            return None
        if open_lo:
            if n <= lo:
                return None
        elif n < lo:
            return None
        return int(n) if n.is_integer() else n

    capital = num(raw.get("capital"), 1000, 1_000_000_000)
    risk = num(raw.get("riskPct"), 0.05, 50)
    mult = num(raw.get("atrMult"), 0.1, 20)
    period = raw.get("atrPeriod")
    if isinstance(period, bool) or not isinstance(period, (int, float)):
        return None
    if float(period) not in (14.0, 20.0):
        return None
    if capital is None or risk is None or mult is None:
        return None
    source = raw.get("hkSource")
    if source not in ("manual", "model"):
        source = "manual"
    model_id = raw.get("hkModelId")
    if isinstance(model_id, bool):
        model_id = None
    elif isinstance(model_id, int) and model_id > 0:
        pass
    elif isinstance(model_id, float) and model_id.is_integer() and model_id > 0:
        model_id = int(model_id)
    elif model_id == "none":
        pass
    else:
        model_id = None
    win = opt_num(raw.get("hkWinRate"), 0, 100)
    payoff = opt_num(raw.get("hkPayoff"), 0, 1000, open_lo=True)
    return {
        "capital": capital,
        "riskPct": risk,
        "atrMult": mult,
        "atrPeriod": int(period),
        "halfKelly": raw.get("halfKelly") is True,
        "hkSource": source,
        "hkWinRate": win,
        "hkPayoff": payoff,
        "hkModelId": model_id,
    }


def get_panel_config(user_id):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT panel_config FROM users WHERE id=?", (user_id,)
        ).fetchone()
    finally:
        conn.close()
    if not row or not row["panel_config"]:
        return {}
    try:
        raw = json.loads(row["panel_config"])
    except (TypeError, json.JSONDecodeError):
        return {}
    return _normalize_panel_config(raw)


def set_panel_config(user_id, config, *, allow_clear=False):
    """写入面板设置。allow_clear=False 时, 空对象不覆盖已有配置 (防客户端首次加载误清空)。"""
    cleaned = _normalize_panel_config(config)
    if not cleaned and not allow_clear:
        existing = get_panel_config(user_id)
        if existing:
            return existing
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET panel_config=? WHERE id=?",
            (json.dumps(cleaned, ensure_ascii=False), user_id),
        )
        conn.commit()
    finally:
        conn.close()
    return cleaned


# ── 用户管理 (仅 admin) ──
def count_admins():
    """返回管理员数量，供启动引导判断。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT COUNT(*) c FROM users WHERE is_admin=1").fetchone()
        return row["c"]
    finally:
        conn.close()


def sync_admin_password(username, password):
    """将管理员口令与 .env 对齐 (启动时调用)。

    返回 'updated' | 'unchanged' | 'not_found' | 'not_admin'。
    口令变化时更新哈希并吊销该管理员全部会话 (旧口令/旧 token 立即失效)。
    """
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT id, password_hash, salt, is_admin FROM users WHERE username=?",
            (username,),
        ).fetchone()
    finally:
        conn.close()

    if not row:
        return "not_found"
    if not row["is_admin"]:
        return "not_admin"
    if verify_password(password, row["salt"], row["password_hash"]):
        return "unchanged"

    password_hash, salt = hash_password(password)
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE users SET password_hash=?, salt=? WHERE id=?",
            (password_hash, salt, row["id"]),
        )
        conn.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
        conn.commit()
    finally:
        conn.close()
    return "updated"


def list_users():
    """返回所有用户 {id, username, is_admin, monitor_enabled, created_at}（不含口令哈希/盐）。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, username, is_admin, monitor_enabled, created_at FROM users ORDER BY id"
        ).fetchall()
        return [
            {
                "id": r["id"],
                "username": r["username"],
                "is_admin": bool(r["is_admin"]),
                "monitor_enabled": bool(r["monitor_enabled"]),
                "created_at": r["created_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def set_user_monitor(user_id, enabled):
    """设置普通用户是否参与持仓监控。管理员恒开，用户不存在时返回 False。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE users SET monitor_enabled=? WHERE id=?",
            (1 if enabled else 0, user_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def user_can_monitor(user):
    """管理员恒开; 普通用户看 monitor_enabled。"""
    if not user:
        return False
    return bool(user.get("is_admin") or user.get("monitor_enabled"))


def delete_user(user_id):
    """删除用户 (级联删除其 trades/sessions)。管理员不可删，抛 ValueError。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT is_admin FROM users WHERE id=?", (user_id,)).fetchone()
        if not row:
            return False
        if row["is_admin"]:
            raise ValueError("不能删除管理员")
        conn.execute("DELETE FROM users WHERE id=?", (user_id,))
        conn.execute("INSERT OR IGNORE INTO review_cleanup(user_id) VALUES (?)", (user_id,))
        conn.commit()
        if __package__:
            from . import review_store
        else:
            import review_store
        review_store.cleanup_pending(conn)
        return True
    finally:
        conn.close()


def reset_password(user_id, new_password):
    """重置指定用户口令。密码过短抛 ValueError；用户不存在返回 False。"""
    if len(new_password) < 6:
        raise ValueError("密码至少 6 位")
    password_hash, salt = hash_password(new_password)
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE users SET password_hash=?, salt=? WHERE id=?",
            (password_hash, salt, user_id),
        )
        # 重置口令后吊销该用户所有会话，防止旧 token 继续有效
        conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ── 量化模型管理 (全局共享, 软删除) ──
def _parse_hold_days(value):
    """空/None → None (不提醒); 1~250 的整数原样返回; 其余抛 ValueError。"""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError("推荐持仓交易日无效")
    if isinstance(value, float):
        if value != int(value):
            raise ValueError("推荐持仓交易日须为整数")
        value = int(value)
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise ValueError("推荐持仓交易日无效")
    if isinstance(value, str) and value.strip() != str(n):
        raise ValueError("推荐持仓交易日无效")
    if n < HOLD_DAYS_MIN or n > HOLD_DAYS_MAX:
        raise ValueError(f"推荐持仓交易日须为 {HOLD_DAYS_MIN}~{HOLD_DAYS_MAX}")
    return n


def _parse_exit_mode(raw):
    """'' = 原风控三价; chandelier = 吊灯。"""
    if raw in (None, "", "classic"):
        return ""
    if raw == "chandelier":
        return "chandelier"
    raise ValueError("退出方式无效")


def _weekly_models(conn, user_id):
    """模型是全局的，周频委托仅对绑定账户生效。"""
    if user_id is None:
        return {}
    return dict(conn.execute(
        "SELECT model_id, strategy FROM weekly_accounts WHERE user_id=?", (user_id,)
    ))


def list_models(active_only=True, *, user_id=None):
    """返回模型列表 {id, name, description, hold_days, exit_mode, active, created_at, deleted_at}。

    active_only=True 只返回启用中的 (供交易下拉); False 返回全部 (供管理员列表)。
    """
    sql = ("SELECT id, name, description, hold_days, exit_mode, active, "
           "created_at, deleted_at FROM models")
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY id"
    conn = get_conn()
    try:
        weekly = _weekly_models(conn, user_id)
        rows = conn.execute(sql).fetchall()
        return [
            {
                "id": r["id"],
                "name": r["name"],
                "description": r["description"],
                "hold_days": r["hold_days"],
                "exit_mode": r["exit_mode"] or "",
                **({"weekly_strategy": weekly[r["id"]]} if r["id"] in weekly else {}),
                "active": bool(r["active"]),
                "created_at": r["created_at"],
                "deleted_at": r["deleted_at"],
            }
            for r in rows
        ]
    finally:
        conn.close()


def create_model(name, description, hold_days=None, exit_mode=""):
    """新增模型并返回 model_id。名称非空/启用中重名抛 ValueError。"""
    name = (name or "").strip()
    if not name:
        raise ValueError("模型名称不能为空")
    if len(name) > 64:
        raise ValueError("模型名称过长")
    description = (description or "").strip()
    days = _parse_hold_days(hold_days)
    mode = _parse_exit_mode(exit_mode)
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO models(name, description, hold_days, exit_mode, active, created_at) "
            "VALUES(?,?,?,?,1,?)",
            (name, description, days, mode, _now_iso()),
        )
        conn.commit()
        return cur.lastrowid
    except sqlite3.IntegrityError:
        raise ValueError("模型名已存在")
    finally:
        conn.close()


_RESET_CH_SNAPSHOT = (
    "UPDATE trades SET ch_asof=NULL, ch_stop=NULL, ch_armed=NULL, "
    "ch_close=NULL, ch_reason=NULL, ch_held=NULL, ch_expire=NULL, ch_pending=NULL, ch_pending_day=NULL, "
    "ch_entry_scale=NULL, ch_basis_entry=NULL, ch_reference_close=NULL, ch_basis_verified=NULL "
)


def update_model(model_id, name, description, hold_days=_UNSET, exit_mode=_UNSET):
    """更新模型名称/描述/推荐持仓日/退出方式。模型不存在返回 False；启用中重名抛 ValueError。

    hold_days、exit_mode 默认不改。hold_days 传入 None/'' 清空 (不再提醒平仓)。
    """
    name = (name or "").strip()
    if not name:
        raise ValueError("模型名称不能为空")
    if len(name) > 64:
        raise ValueError("模型名称过长")
    description = (description or "").strip()
    sets = ["name=?", "description=?"]
    args = [name, description]
    if hold_days is not _UNSET:
        sets.append("hold_days=?")
        args.append(_parse_hold_days(hold_days))
    if exit_mode is not _UNSET:
        sets.append("exit_mode=?")
        args.append(_parse_exit_mode(exit_mode))
    args.append(model_id)
    conn = get_conn()
    try:
        if exit_mode is not _UNSET:
            # 保留录入的 N，切换退出方式时使旧快照、待开板状态和收盘检查失效。
            conn.execute(
                _RESET_CH_SNAPSHOT + "WHERE status='open' AND model_id=? AND atr_n>0 "
                "AND EXISTS (SELECT 1 FROM models WHERE id=? AND exit_mode != ?)",
                (model_id, model_id, _parse_exit_mode(exit_mode)),
            )
        cur = conn.execute(
            f"UPDATE models SET {', '.join(sets)} WHERE id=?",
            args,
        )
        if cur.rowcount == 0:
            return False
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        raise ValueError("模型名已存在")
    finally:
        conn.close()


def delete_model(model_id):
    """软删除模型 (置 active=0, 不物理删行, 交易记录不受影响)。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE models SET active=0, deleted_at=? WHERE id=?",
            (_now_iso(), model_id),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def restore_model(model_id):
    """恢复停用模型 (置 active=1)。恢复后与启用中重名抛 ValueError。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE models SET active=1, deleted_at=NULL WHERE id=?",
            (model_id,),
        )
        if cur.rowcount == 0:
            return False
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        raise ValueError("模型名与启用中的模型重复")
    finally:
        conn.close()


def model_exit_mode(model_id):
    """模型退出方式。无模型或不存在返回 ''。"""
    if model_id in (None, ""):
        return ""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT exit_mode FROM models WHERE id=?", (int(model_id),)
        ).fetchone()
        return (row["exit_mode"] or "") if row else ""
    finally:
        conn.close()


def _model_exists(model_id):
    """模型存在 (含停用行) 返回 True, 否则 False。"""
    conn = get_conn()
    try:
        row = conn.execute("SELECT 1 FROM models WHERE id=?", (model_id,)).fetchone()
        return row is not None
    finally:
        conn.close()


# ── 信号忽视记录 (量化管理: 记录被人工剔除的信号; 仅管理员维护) ──
# 与 trades 的关键差异: 模型必填 (不可为空), 剔除理由必填;
# 现价/止盈/保本/止损都可留空 (事后补记时未必有这些价位)。
IGNORE_REASON_MAX = 64
IGNORE_NOTE_MAX = 500
_IGNORE_PRICE_KEYS = ("current_price", "take_profit", "stop_loss", "breakeven")
_IGNORE_RISK_ORDER = ("take_profit", "breakeven", "stop_loss")   # 止盈 > 保本 > 止损


def _parse_ignore_prices(merged):
    """解析 现价/止盈/保本/止损。空串或 None → 清空为 None; 非空须 > 0。

    与 _parse_risk_prices(enforce=True) 的差异: 不要求三个风控价齐全 (忽视记录
    允许只记止盈或只记止损), 但两两同时在时顺序不能反。
    返回 ({4 个字段}, error_msg)。
    """
    result = {}
    for key, label in (
        ("current_price", "现价"),
        ("take_profit", "止盈价"),
        ("stop_loss", "止损价"),
        ("breakeven", "保本价"),
    ):
        raw = merged.get(key, None)
        if raw in (None, ""):
            result[key] = None
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None, f"{label}无效"
        if val <= 0:
            return None, f"{label}必须大于 0"
        result[key] = val
    ordered = [result[k] for k in _IGNORE_RISK_ORDER if result[k] is not None]
    for a, b in zip(ordered, ordered[1:]):
        if not a > b:
            return None, "须满足止盈价 > 保本价 > 止损价"
    return result, None


def _clean_signal_ignore(data, existing=None):
    """校验并规范化信号忽视记录。返回 (clean_dict, error_msg)。"""
    merged = {}
    if existing:
        merged.update(existing)
    for k, v in data.items():
        if v is not None:
            merged[k] = v

    def s(v):
        return v.strip() if isinstance(v, str) else (v if v else "")

    symbol = s(merged.get("symbol")).upper()
    name = s(merged.get("name"))
    if not symbol:
        return None, "缺少股票代码"
    if not name:
        return None, "缺少股票名称"
    reason = s(merged.get("reason"))
    if not reason:
        return None, "请选择剔除理由"
    if len(reason) > IGNORE_REASON_MAX:
        return None, f"剔除理由不能超过 {IGNORE_REASON_MAX} 字"
    note = s(merged.get("reason_note"))
    if len(note) > IGNORE_NOTE_MAX:
        return None, f"剔除理由补充不能超过 {IGNORE_NOTE_MAX} 字"
    # 模型必填: 空/None/非法一律拒绝, 记录必须可追溯到具体模型
    mid = merged.get("model_id")
    if mid in (None, ""):
        return None, "请选择模型"
    try:
        model_id = int(mid)
    except (TypeError, ValueError):
        return None, "模型无效"
    if not _model_exists(model_id):
        return None, "模型不存在"
    signal_date = _canonical_date(merged.get("signal_date"))
    if not signal_date:
        return None, "信号日期无效"
    err = _reject_future_date(signal_date, "信号日期")
    if err:
        return None, err
    prices, err = _parse_ignore_prices(merged)
    if err:
        return None, err
    clean = {
        "symbol": symbol, "name": name, "model_id": model_id,
        "reason": reason, "reason_note": note or None, "signal_date": signal_date,
    }
    clean.update(prices)
    return clean, None


def validate_signal_ignore(data, existing=None):
    """信号忽视记录字段校验: 返回错误文案 (无错为 None)。

    文案由 _clean_signal_ignore 的固定规则产生, 不含异常原文。
    """
    _, err = _clean_signal_ignore(data, existing)
    return err


_SIGNAL_IGNORE_SELECT = (
    "SELECT i.*, m.name AS model_name, m.active AS model_active, u.username AS created_by "
    "FROM signal_ignores i "
    "LEFT JOIN models m ON m.id = i.model_id "
    "LEFT JOIN users u ON u.id = i.user_id"
)


def _signal_ignore_row(row):
    d = dict(row)
    d["model_active"] = bool(d.get("model_active"))
    return d


def get_signal_ignore(ignore_id):
    """按 id 取单条 (含 model_name/created_by), 不存在返回 None。"""
    conn = get_conn()
    try:
        row = conn.execute(_SIGNAL_IGNORE_SELECT + " WHERE i.id=?", (ignore_id,)).fetchone()
    finally:
        conn.close()
    return _signal_ignore_row(row) if row is not None else None


def list_signal_ignores(filters=None):
    """查询信号忽视记录, 返回 (records, total)。

    filters: q(代码/名称/理由模糊)/model_id/from/to(按信号日期)/limit/offset。
    """
    filters = filters or {}
    where, args = [], []
    if filters.get("q"):
        like = f"%{filters['q']}%"
        where.append(
            "(i.symbol LIKE ? OR i.name LIKE ? OR i.reason LIKE ? OR i.reason_note LIKE ?)"
        )
        args.extend([like] * 4)
    if filters.get("model_id") not in (None, ""):
        # 先转换再拼 SQL: 拼了占位符却转不出整数会让参数个数与语句不符
        try:
            model_id = int(filters["model_id"])
        except (TypeError, ValueError):
            model_id = None
        if model_id is not None:
            where.append("i.model_id=?")
            args.append(model_id)
    if filters.get("from"):
        where.append("i.signal_date >= ?")
        args.append(filters["from"])
    if filters.get("to"):
        where.append("i.signal_date <= ?")
        args.append(filters["to"])
    sql = _SIGNAL_IGNORE_SELECT
    if where:
        sql += " WHERE " + " AND ".join(where)
    conn = get_conn()
    try:
        total = conn.execute(f"SELECT COUNT(*) FROM ({sql})", args).fetchone()[0]
        sql += " ORDER BY i.signal_date DESC, i.id DESC LIMIT ? OFFSET ?"
        limit = _clamp_int(filters.get("limit"), 1, 500, 50)
        offset = max(0, _clamp_int(filters.get("offset"), 0, 10 ** 9, 0))
        rows = conn.execute(sql, args + [limit, offset]).fetchall()
    finally:
        conn.close()
    return [_signal_ignore_row(r) for r in rows], total


def create_signal_ignore(user_id, data):
    """新增信号忽视记录, 返回记录 dict; 校验失败抛 ValueError。"""
    clean, err = _clean_signal_ignore(data)
    if err:
        raise ValueError(err)
    now = _now_iso()
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO signal_ignores(user_id, symbol, name, model_id, reason, reason_note, "
            "signal_date, current_price, take_profit, breakeven, stop_loss, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                user_id, clean["symbol"], clean["name"], clean["model_id"], clean["reason"],
                clean["reason_note"], clean["signal_date"], clean["current_price"],
                clean["take_profit"], clean["breakeven"], clean["stop_loss"], now, now,
            ),
        )
        conn.commit()
        ignore_id = cur.lastrowid
    finally:
        conn.close()
    return get_signal_ignore(ignore_id)


def update_signal_ignore(ignore_id, data):
    """局部更新 (未提供的字段保留原值; 置空传空串)。返回记录 dict 或 None。"""
    existing = get_signal_ignore(ignore_id)
    if not existing:
        return None
    clean, err = _clean_signal_ignore(data, existing)
    if err:
        raise ValueError(err)
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE signal_ignores SET symbol=?, name=?, model_id=?, reason=?, reason_note=?, "
            "signal_date=?, current_price=?, take_profit=?, breakeven=?, stop_loss=?, updated_at=? "
            "WHERE id=?",
            (
                clean["symbol"], clean["name"], clean["model_id"], clean["reason"],
                clean["reason_note"], clean["signal_date"], clean["current_price"],
                clean["take_profit"], clean["breakeven"], clean["stop_loss"],
                _now_iso(), ignore_id,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return get_signal_ignore(ignore_id)


def delete_signal_ignore(ignore_id):
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM signal_ignores WHERE id=?", (ignore_id,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ── 交易记录 CRUD ──
def _canonical_date(s):
    """归一日期为 YYYY-MM-DD; 无法解析返回 None。

    3.11+ 的 date.fromisoformat 还接受 'YYYYMMDD' 紧凑写法, 直接入库会打挂
    未来日校验 (字典序 '20260805' > '2026-09-05') 和统计分桶 (split('-')),
    入库前必须归一。
    """
    if s is None:
        return None
    try:
        return date.fromisoformat(str(s).strip()[:10]).isoformat()
    except (ValueError, TypeError):
        return None


def _today_iso():
    return _now().date().isoformat()


def _clean_trade_time(value, label):
    """保留录入精度；旧批次允许的一位数字时、分、秒补零。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None, None
    raw = value.strip() if isinstance(value, str) else ""
    if re.fullmatch(r"[0-9]{4}(?:[0-9]{2})?", raw):
        parts = [raw[i:i + 2] for i in range(0, len(raw), 2)]
    elif re.fullmatch(r"[0-9]{1,2}(?::[0-9]{1,2}){1,2}", raw):
        parts = raw.split(":")
    else:
        parts = []
    if not parts or any(int(part) >= cap for part, cap in zip(parts, (24, 60, 60))):
        return None, f"{label}无效 (格式 HH:MM 或 HH:MM:SS)"
    return ":".join(part.zfill(2) for part in parts), None


def _leg_chronology(leg):
    # 09:35 与 09:35:00 属同一时刻，其次按入库笔序；没有 id 时 sorted 保留原序。
    clock, _ = _clean_trade_time(leg.get("time"), "时间")
    stamp = clock or "00:00"
    if len(stamp) == 5:
        stamp += ":00"
    return leg["date"], stamp, leg.get("id", 0)


def _ordered_batch_legs(legs):
    """返回核算顺序。旧顺序出现负持仓时，用当天原笔序定位未填时间的明细。"""
    days = {}
    for leg in legs:
        days.setdefault(leg["date"], []).append(leg)
    ordered = []
    held = 0
    for day in sorted(days):
        original = days[day]
        chronological = sorted(original, key=_leg_chronology)
        oversold = False
        for leg in chronological:
            held += leg["quantity"] if leg["side"] == "buy" else -leg["quantity"]
            if held < 0:
                oversold = True
        # 每日净变动与日内笔序无关，held 已含次日结转。保留能正常核算的旧批次成本。
        if oversold and any(not leg.get("time") for leg in original):
            # 数据库 id 递增即原笔序；未入库的草稿已经从第 1 笔排起。
            recorded = sorted(original, key=lambda leg: leg.get("id", 0))
            timed = iter(leg for leg in chronological if leg.get("time"))
            chronological = [next(timed) if leg.get("time") else leg for leg in recorded]
        ordered.extend(chronological)
    return ordered


def _financing_time_warning(legs):
    """只检查影响还款顺序的成交。相关笔全部留空时按笔序核算。"""
    days = {}
    for number, leg in enumerate(legs, 1):
        days.setdefault(leg["date"], []).append((number, leg))
    for day in sorted(days):
        entries = days[day]
        financed = [(i, leg) for i, leg in entries
                    if leg["side"] == "buy" and leg.get("financing_rate") is not None]
        if not financed:
            continue
        sold = any(leg["side"] == "sell" for _, leg in entries)
        # 当日无卖出时，融资买入之间的顺序仍决定后续分批还款的本金。
        relevant = entries if sold else financed
        missing = [str(i) for i, leg in relevant if not leg.get("time")]
        if missing and len(missing) < len(relevant):
            reason = "融资买入和卖出" if sold else "多笔融资买入"
            return (f"{day} 同日有{reason}，部分成交时间缺失，无法确定还款顺序。"
                    f"请补齐第{'、'.join(missing)}笔的成交时间。")
    return None


def _reject_future_date(date_str, label="日期"):
    """未来日返回错误文案，否则 None。"""
    if date_str > _today_iso():
        return f"{label}不能晚于今天"
    return None


def _batch_leg_label(i, n):
    """批次 API 数组与 UI 列表同序(最新在上); 第 N 笔与界面编号一致。"""
    return n - i


def _validate_price_against_bar(bar, date_str, price, side_label, leg_prefix=""):
    """用已取到的日 K 校验价与成交量。返回错误文案或 None。"""
    pfx = leg_prefix or ""
    if bar is None:
        return f"{pfx}{date_str} 无日K数据（行情暂不可用、非交易日或未上市，请稍后重试）"
    vol = bar.get("volume") or 0
    if vol <= 0:
        return f"{pfx}{date_str} 成交量为0，疑似停牌，不能录入"

    high = float(bar["high"])
    low = float(bar["low"])
    # 分位比较，避免浮点毛刺
    price_c = round(float(price) * 100)
    low_c = round(low * 100)
    high_c = round(high * 100)
    if price_c < low_c or price_c > high_c:
        return (
            f"{pfx}{side_label}价 {float(price):.2f} 不在当日振幅 "
            f"[{low:.2f}, {high:.2f}] 内"
        )
    return None


def _validate_price_on_bar(symbol, date_str, price, side_label, leg_prefix=""):
    """校验价在当日振幅内且成交量>0。返回错误文案或 None。

    side_label: '买入' / '卖出'；leg_prefix: '第N笔 '（可空）。
    当天优先由实时快照生成 OHLC；历史日期也必须有日 K，避免把非交易日
    或错价静默写入。
    """
    from market_hours import CalendarUnavailable
    try:
        from market import get_daily_bar
        bar = get_daily_bar(symbol, date_str)
    except CalendarUnavailable:
        raise
    except Exception:
        bar = None
    return _validate_price_against_bar(bar, date_str, price, side_label, leg_prefix)


def _repo_maturity(entry_date, tenor_days):
    """逆回购到期日 = 买入日 + 期限 (自然日); 落在非交易日则顺延到下一交易日。"""
    try:
        d = date.fromisoformat(str(entry_date)[:10]) + timedelta(days=int(tenor_days))
    except (ValueError, TypeError, OverflowError):
        return None
    import market_hours
    maturity = market_hours.next_trading_day(d, inclusive=True)
    return maturity.date().isoformat() if maturity else None


def _repo_net_income(principal, rate_pct, days, commission_rate):
    """逆回购净收益: 利息 - 佣金。principal 本金(元), rate_pct 年化利率(%), days 计息天数。"""
    interest = principal * (rate_pct / 100.0) * days / 365.0
    commission = principal * (commission_rate or 0.0)
    return interest, commission


def _clean_reverse_repo(data, existing=None):
    """校验并规范化逆回购交易 (type='reverse_repo')。

    字段映射: entry_price=年化利率(%), quantity=本金(元), entry_date=买入日,
    exit_date=到期日(自动), repo_days=实际计息天数(默认=期限)。status 恒 open,
    到期由 exit_date 判定 (自动视为平仓)。
    """
    merged = {}
    if existing:
        merged.update(existing)
    for k, v in data.items():
        if v is not None:
            merged[k] = v

    def s(v):
        return v.strip() if isinstance(v, str) else v

    symbol = s(merged.get("symbol", "")).upper()
    if not symbol:
        return None, "缺少逆回购代码"
    kind, tenor = classify_symbol(symbol)
    if kind != "reverse_repo":
        return None, f"{symbol} 不是逆回购代码 (应为 204xxx.SH 或 1318xx.SZ)"
    tenor = int(tenor)

    name = s(merged.get("name", ""))
    if not name:
        name = f"国债逆回购{tenor}天"

    raw_rate = merged.get("entry_price")
    if raw_rate in (None, ""):
        return None, "缺少成交利率"
    try:
        rate = float(raw_rate)
    except (TypeError, ValueError):
        return None, "成交利率无效"
    if rate <= 0:
        return None, "成交利率必须大于 0"

    raw_p = merged.get("quantity")
    if raw_p in (None, ""):
        return None, "缺少本金金额"
    try:
        principal = float(raw_p)
    except (TypeError, ValueError):
        return None, "本金无效"
    if principal <= 0:
        return None, "本金必须大于 0"
    if principal < 1000:
        return None, "逆回购最低 1000 元"

    entry_date = _canonical_date(s(merged.get("entry_date", "")))
    if not entry_date:
        return None, "买入日期无效 (格式 YYYY-MM-DD)"
    fut = _reject_future_date(entry_date, "买入日期")
    if fut:
        return None, fut

    days = tenor
    raw_days = merged.get("repo_days")
    if raw_days not in (None, ""):
        try:
            days = int(float(raw_days))
        except (TypeError, ValueError):
            return None, "计息天数无效"
        if days < 1 or days > 400:
            return None, "计息天数须为 1~400"

    exit_date = _repo_maturity(entry_date, tenor)
    if not exit_date:
        return None, "到期日计算失败"

    entry_reason = s(merged.get("entry_reason", ""))
    entry_note = s(merged.get("entry_note")) or None

    return {
        "symbol": symbol,
        "name": name,
        "status": "open",
        "type": "reverse_repo",
        "entry_price": rate,
        "exit_price": None,
        "quantity": principal,
        "entry_date": entry_date,
        "exit_date": exit_date,
        "entry_reason": entry_reason,
        "entry_note": entry_note,
        "exit_reason": None,
        "exit_note": None,
        "model_id": None,
        "repo_days": days,
        "take_profit": None,
        "stop_loss": None,
        "breakeven": None,
    }, None


_RISK_KEYS = ("take_profit", "stop_loss", "breakeven")


def _chandelier_prices(merged, symbol):
    """吊灯录入：N 与买入价必填，写出初始止损和保本价，不要求止盈。"""
    import chandelier

    raw = merged.get("atr_n")
    if raw in (None, ""):
        return None, "吊灯模型必须填写 N"
    try:
        n = float(raw)
    except (TypeError, ValueError, OverflowError):
        return None, "N 无效"
    if isinstance(raw, bool) or not math.isfinite(n):
        return None, "N 无效"
    if n <= 0:
        return None, "N 必须大于 0"
    try:
        entry = float(merged.get("entry_price"))
    except (TypeError, ValueError):
        return None, "买入价无效"
    stop = chandelier.initial_stop(entry, n, symbol)
    if not math.isfinite(stop) or stop <= 0:
        return None, "初始止损必须大于 0"
    return {
        "atr_n": n,
        "take_profit": None,
        "stop_loss": stop,
        "breakeven": chandelier.breakeven_price(entry, n),
    }, None


def _parse_risk_prices(merged, enforce=True):
    """解析止盈/止损/保本。空串或 None → 清空为 None; 非空须 > 0。

    enforce=True 时须全部留空或全部填写, 且 止盈 > 保本 > 止损。
    旧记录未改风控字段时 enforce=False, 允许历史不完整数据继续读出。

    返回 ({take_profit, stop_loss, breakeven}, error_msg)。
    """
    result = {}
    for key, label in (
        ("take_profit", "止盈价"),
        ("stop_loss", "止损价"),
        ("breakeven", "保本价"),
    ):
        raw = merged.get(key, None)
        if raw in (None, ""):
            result[key] = None
            continue
        try:
            val = float(raw)
        except (TypeError, ValueError):
            return None, f"{label}无效"
        if val <= 0:
            return None, f"{label}必须大于 0"
        result[key] = val
    if not enforce:
        return result, None
    filled = [k for k in _RISK_KEYS if result[k] is not None]
    if not filled:
        return result, None
    if len(filled) != 3:
        return None, "止盈/止损/保本须全部填写或全部留空"
    if not (result["take_profit"] > result["breakeven"] > result["stop_loss"]):
        return None, "须满足止盈价 > 保本价 > 止损价"
    return result, None


def _apply_trade_risk(clean, merged, data, existing, *, weekly, entry_price):
    """单笔与批次共用风控校验。批次的价格只来自成交明细。"""
    mode = "" if weekly else model_exit_mode(clean["model_id"])
    clean["exit_mode"] = mode
    # 模型可在持仓创建后启用吊灯。同模型旧记录（含互转）允许继续沿用原风控，
    # 一旦填写 N 则迁入吊灯，不允许清空 N 退回旧模式。
    legacy = (existing and existing.get("model_id") == clean["model_id"]
              and existing.get("atr_n") is None and merged.get("atr_n") in (None, ""))
    if mode == "chandelier" and not legacy:
        prices, err = _chandelier_prices({**merged, "entry_price": entry_price}, clean["symbol"])
    else:
        if existing and existing.get("atr_n") is not None:
            # 离开吊灯后不继承由 N 推算的价格，只接受本次明确填写的普通风控。
            merged.update({k: data.get(k) for k in _RISK_KEYS})
        enforce = existing is None or any(k in data for k in _RISK_KEYS)
        prices, err = _parse_risk_prices(merged, enforce=enforce)
        clean["atr_n"] = None
    if not err:
        clean.update(prices)
    return err


def batch_position(legs, *, ordered=False):
    """按成交顺序滚动，返回余量、末次持仓均价及该轮明细。监控已排序时传 ordered=True。"""
    if not ordered:
        legs = _ordered_batch_legs(legs)
    held = cycle_start = 0
    cost_total = avg = 0.0
    for i, leg in enumerate(legs):
        qty = leg["quantity"]
        if leg["side"] == "buy":
            if not held:
                cycle_start = i
            cost_total += leg["price"] * qty
            held += qty
            avg = cost_total / held
        else:
            if qty > held:
                raise ValueError("卖出数量超过当前持仓")
            held -= qty
            cost_total = avg * held
    return held, round(avg, 4), legs[cycle_start:]


def _batch_basis_key(cycle):
    """仅多笔买入需要额外校验复权口径。末次买入后的减仓不改变均价。"""
    last_buy = max(i for i, leg in enumerate(cycle) if leg["side"] == "buy")
    if not last_buy:
        return None
    basis = [(leg["date"], leg["price"], leg["quantity"]) if leg["side"] == "buy"
             else (-leg["quantity"],) for leg in cycle[:last_buy + 1]]
    return hashlib.sha256(json.dumps(basis).encode()).hexdigest()


def _clean_batch(data, existing=None, *, weekly=False):
    """校验并规范化批次交易 (type='batch')。返回 (clean_dict, error_msg)。

    入库顺序为笔数第1…第N (API 数组先反转); 超卖仅用日期时间副本滚动校验;
    并回填父行汇总字段 (净持仓/加权均价/首买日/末卖日/status)。
    """
    merged = {}
    if existing:
        merged.update(existing)
    for k, v in data.items():
        if v is not None or k in ("model_id", "atr_n") or k in _RISK_KEYS:
            merged[k] = v

    def s(v):
        return v.strip() if isinstance(v, str) else v

    symbol = s(merged.get("symbol", "")).upper()
    name = s(merged.get("name", ""))
    if not symbol:
        return None, "缺少股票代码"
    if not name:
        return None, "缺少股票名称"

    model_id = None
    if merged.get("model_id") not in (None, ""):
        try:
            model_id = int(merged["model_id"])
        except (TypeError, ValueError):
            return None, "模型无效"
        if not _model_exists(model_id):
            return None, "模型不存在"

    raw_legs = merged.get("legs")
    if not isinstance(raw_legs, list) or not raw_legs:
        return None, "批次交易至少需要一笔"
    if existing and data.get("legs") is None:
        # 未传明细的局部更新复用数据库笔序；校验入口按编辑器的反向笔序处理。
        raw_legs = list(reversed(raw_legs))

    legs = []
    has_buy = False
    n_legs = len(raw_legs)
    for i, leg in enumerate(raw_legs):
        leg_no = _batch_leg_label(i, n_legs)
        if not isinstance(leg, dict):
            return None, f"第{leg_no}笔格式无效"
        side = s(leg.get("side", ""))
        if side not in ("buy", "sell"):
            return None, f"第{leg_no}笔方向必须为买入或卖出"
        try:
            price = float(leg.get("price"))
        except (TypeError, ValueError):
            return None, f"第{leg_no}笔价格无效"
        if not math.isfinite(price) or price <= 0:
            return None, f"第{leg_no}笔价格必须大于 0"
        try:
            qty = int(leg.get("quantity"))
        except (TypeError, ValueError):
            return None, f"第{leg_no}笔数量无效"
        if qty <= 0:
            return None, f"第{leg_no}笔数量必须大于 0"
        date_str = _canonical_date(s(leg.get("date", "")))
        if not date_str:
            return None, f"第{leg_no}笔日期无效 (格式 YYYY-MM-DD)"
        fut = _reject_future_date(date_str, f"第{leg_no}笔日期")
        if fut:
            return None, fut
        time_str, err = _clean_trade_time(leg.get("time"), f"第{leg_no}笔时间")
        if err:
            return None, err
        rate = leg.get("financing_rate")
        if rate is not None:
            if side != "buy":
                return None, f"第{leg_no}笔卖出不能设置融资年利率"
            rate, err = _financing_rate(rate)
            if err:
                return None, f"第{leg_no}笔{err}"
        if side == "buy":
            has_buy = True
        legs.append({
            "side": side,
            "price": price,
            "quantity": qty,
            "date": date_str,
            "time": time_str,
            "financing_rate": rate,
            "reason": s(leg.get("reason")) or None,
            "note": s(leg.get("note")) or None,
            "_leg_no": leg_no,
        })

    if not has_buy:
        return None, "批次交易至少需要一笔买入"

    # 校验、提示按第 1 到第 N 笔，未提交明细的局部更新允许保留旧记录。
    if data.get("legs") is not None:
        warning = _financing_time_warning(legs[::-1])
        if warning:
            return None, warning

    from market_hours import CalendarUnavailable
    try:
        from market import get_daily_bars
        bars = get_daily_bars(symbol, [leg["date"] for leg in legs])
    except CalendarUnavailable:
        raise
    except Exception:
        bars = {}
    for leg in legs:
        side_label = "买入" if leg["side"] == "buy" else "卖出"
        bar_err = _validate_price_against_bar(
            bars.get(leg["date"]), leg["date"], leg["price"], side_label,
            leg_prefix=f"第{leg['_leg_no']}笔 ",
        )
        if bar_err:
            return None, bar_err
        del leg["_leg_no"]

    # 编辑器/API 数组从上到下 = 第N笔…第1笔; 反转后为笔数序 第1…第N。
    # 理由展示与入库均按笔数, 不按日期/时间重排 (同日同时也保持笔数).
    # 超卖/持仓滚动仍按实际日期时间校验.
    legs.reverse()
    try:
        held, avg_cost, cycle = batch_position(legs)
    except ValueError:
        return None, "卖出数量超过当前持仓"

    status = "closed" if held == 0 else "open"
    first_buy = next(l for l in legs if l["side"] == "buy")
    sells = [l for l in legs if l["side"] == "sell"]
    # 买入/卖出理由字段均以该侧笔数最前一笔为准
    first_sell = sells[0] if sells else None
    # 末卖日取日历上最后一笔卖出 (与笔数序无关)
    last_sell_by_date = max(sells, key=_leg_chronology) if sells else None

    clean = {
        "symbol": symbol,
        "name": name,
        "model_id": model_id,
        "type": "batch",
        "legs": legs,
        "status": status,
        "entry_price": avg_cost if held else 0.0,
        "quantity": held,
        "entry_date": min(leg["date"] for leg in legs if leg["side"] == "buy"),
        "exit_price": None,
        "exit_date": last_sell_by_date["date"] if status == "closed" and last_sell_by_date else None,
        "entry_reason": first_buy.get("reason") or "",
        "entry_note": first_buy.get("note"),
        "exit_reason": first_sell.get("reason") if first_sell else None,
        "exit_note": first_sell.get("note") if first_sell else None,
    }
    # 平仓仍保留平仓前的初始风控价，账面持仓均价和数量照旧归零。
    err = _apply_trade_risk(clean, merged, data, existing, weekly=weekly, entry_price=avg_cost)
    if err:
        return None, err
    if clean["atr_n"] is not None:
        clean["ch_entry_date"] = cycle[0]["date"]
        clean["batch_basis_key"] = _batch_basis_key(cycle)
    return clean, None


def _clean(data, existing=None, *, user_id=None):
    """合并并规范化字段。返回 (clean_dict, error_msg)。"""
    ttype = data.get("type") or (existing or {}).get("type") or "simple"
    if ttype != "simple" and data.get("financing_rate") is not None:
        return None, "融资年利率只能设置在单笔买入或批次买入明细上"
    if ttype == "reverse_repo":
        return _clean_reverse_repo(data, existing)
    if ttype not in ("simple", "batch"):
        return None, "type 必须为 simple 或 batch 或 reverse_repo"
    mid = data.get("model_id", (existing or {}).get("model_id"))
    try:
        mid_i = int(mid) if mid not in (None, "") else None
    except (TypeError, ValueError):
        return None, "模型无效"
    weekly = False
    if mid_i and user_id is not None:
        with closing(get_conn()) as conn:
            weekly = mid_i in _weekly_models(conn, user_id)
    if weekly:
        # 周频 ATR 和止损线由收盘脚本维护，不接收隐藏表单中的三价。
        data = {**data, **dict.fromkeys(_RISK_KEYS), "atr_n": None}
    if ttype == "batch":
        return _clean_batch(data, existing, weekly=weekly)

    merged = {}
    if existing:
        merged.update(existing)
    for k, v in data.items():
        if v is not None or k in ("model_id", "entry_time", "exit_time", "atr_n", "financing_rate") or k in _RISK_KEYS:
            merged[k] = v

    def s(v):
        return v.strip() if isinstance(v, str) else v

    status = s(merged.get("status", "open"))
    if status not in ("open", "closed"):
        return None, "status 必须为 open 或 closed"

    symbol = s(merged.get("symbol", "")).upper()
    name = s(merged.get("name", ""))
    if not symbol:
        return None, "缺少股票代码"
    if not name:
        return None, "缺少股票名称"

    try:
        entry_price = float(merged.get("entry_price"))
    except (TypeError, ValueError):
        return None, "买入价无效"
    if not math.isfinite(entry_price) or entry_price <= 0:
        return None, "买入价必须大于 0"

    rate = merged.get("financing_rate")
    if rate is not None:
        rate, err = _financing_rate(rate)
        if err:
            return None, err

    try:
        quantity = int(merged.get("quantity"))
    except (TypeError, ValueError):
        return None, "数量无效"
    if quantity <= 0:
        return None, "数量必须大于 0"

    entry_date = _canonical_date(s(merged.get("entry_date", "")))
    if not entry_date:
        return None, "买入日期无效 (格式 YYYY-MM-DD)"
    entry_time, err = _clean_trade_time(merged.get("entry_time"), "买入时间")
    if err:
        return None, err
    fut = _reject_future_date(entry_date, "买入日期")
    if fut:
        return None, fut
    bar_err = _validate_price_on_bar(symbol, entry_date, entry_price, "买入")
    if bar_err:
        return None, bar_err
    entry_reason = s(merged.get("entry_reason", ""))
    if not entry_reason:
        return None, "缺少买入理由"

    entry_note = s(merged.get("entry_note")) or None
    exit_note = s(merged.get("exit_note")) or None

    # 量化模型: 允许空/空串 → None (「无」); 非空须为存在模型的 id (含停用行)
    model_id = None
    if merged.get("model_id") not in (None, ""):
        try:
            model_id = int(merged["model_id"])
        except (TypeError, ValueError):
            return None, "模型无效"
        if not _model_exists(model_id):
            return None, "模型不存在"

    clean = {
        "symbol": symbol,
        "name": name,
        "status": status,
        "type": "simple",
        "entry_price": entry_price,
        "quantity": quantity,
        "entry_date": entry_date,
        "entry_time": entry_time,
        "financing_rate": rate,
        "entry_reason": entry_reason,
        "entry_note": entry_note,
        "model_id": model_id,
    }

    err = _apply_trade_risk(clean, merged, data, existing, weekly=weekly, entry_price=entry_price)
    if err:
        return None, err

    if status == "closed":
        try:
            exit_price = float(merged.get("exit_price"))
        except (TypeError, ValueError):
            return None, "退出价无效"
        if exit_price <= 0:
            return None, "退出价必须大于 0"

        exit_date = _canonical_date(s(merged.get("exit_date", "")))
        if not exit_date:
            return None, "卖出日期无效 (格式 YYYY-MM-DD)"
        exit_time, err = _clean_trade_time(merged.get("exit_time"), "卖出时间")
        if err:
            return None, err
        if exit_date < entry_date:
            return None, "卖出日期不能早于买入日期"
        fut = _reject_future_date(exit_date, "卖出日期")
        if fut:
            return None, fut
        bar_err = _validate_price_on_bar(symbol, exit_date, exit_price, "卖出")
        if bar_err:
            return None, bar_err

        exit_reason = s(merged.get("exit_reason", ""))
        if not exit_reason:
            return None, "缺少卖出理由"

        clean.update({
            "exit_price": exit_price,
            "exit_date": exit_date,
            "exit_time": exit_time,
            "exit_reason": exit_reason,
            "exit_note": exit_note,
        })
    else:
        clean.update({
            "exit_price": None,
            "exit_date": None,
            "exit_reason": None,
            "exit_note": None,
        })

    return clean, None


def _leg_from_row(row):
    leg = dict(row)
    if leg.get("time"):
        # 早期校验使用 strptime，允许 9:3:2 并原样入库。读出即补零，保留秒精度。
        clock, error = _clean_trade_time(leg["time"], "时间")
        if not error:
            leg["time"] = clock
    return leg


def attach_batch_legs(conn, rows):
    """在读取交易的同一快照内，按笔数序批量加载成交腿。"""
    batches = {r["id"]: r for r in rows if r.get("type") == "batch"}
    for row in batches.values():
        row["legs"] = []
    ids = list(batches)
    for start in range(0, len(ids), 500):
        group = ids[start:start + 500]
        placeholders = ",".join("?" for _ in group)
        for leg in conn.execute(
            "SELECT trade_id,id,side,price,quantity,date,time,financing_rate,reason,note FROM trade_legs "
            f"WHERE trade_id IN ({placeholders}) ORDER BY trade_id,id", group
        ):
            item = _leg_from_row(leg)
            batches[item.pop("trade_id")]["legs"].append(item)


def _get_legs(trade_id):
    """读取批次交易的全部腿 (按 id = 入库笔数序 第1…第N)。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, side, price, quantity, date, time, financing_rate, reason, note "
            "FROM trade_legs WHERE trade_id=? ORDER BY id",
            (trade_id,),
        ).fetchall()
        return [_leg_from_row(r) for r in rows]
    finally:
        conn.close()


def trade_legs_for_calculation(row):
    """统一普通交易的核算顺序，保留批次原始笔序供编辑器显示。"""
    if row.get("type") == "batch":
        return _ordered_batch_legs(row["legs"])
    legs = [dict(side="buy", price=row["entry_price"], quantity=row["quantity"],
                 date=row["entry_date"], financing_rate=row.get("financing_rate"))]
    if row.get("status") == "closed" and row.get("exit_date"):
        legs.append(dict(side="sell", price=row["exit_price"], quantity=row["quantity"],
                         date=row["exit_date"]))
    return legs


class FinancingSchedule:
    """按买入顺序归还融资股数。偿还日结息与历日累计计息共用同一组本金变化。

    settled 与核算顺序逐笔对应，仅卖出日结清对应数量的利息。
    _points 记录已结清利息、当轮累计的本金×年利率×天数及未偿本金×年利率。
    按十进制累计，结息或查询时才除以 360，避免分拆同日卖出改变计息结果。
    """

    @staticmethod
    def _interest(weighted_days):
        return (weighted_days / 360).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)

    def __init__(self, ordered_legs):
        self.settled = [0.0] * len(ordered_legs)
        self._points = []
        lots = deque()
        settled_base = weighted_days = annual = repaid_days = Decimal(0)
        for i, leg in enumerate(ordered_legs):
            buy = leg["side"] == "buy"
            if (buy and leg.get("financing_rate") is None) or (not buy and not lots):
                continue
            day = date.fromisoformat(leg["date"]).toordinal()
            if self._points:
                weighted_days += (day - self._points[-1][0]) * annual
            qty = leg["quantity"]
            if buy:
                per_share = Decimal(str(leg["price"])) * Decimal(str(leg["financing_rate"]))
                lots.append((day, per_share, qty))
                annual += qty * per_share
            else:
                before = self._interest(repaid_days)
                while lots and qty > 0:
                    start, per_share, remaining = lots.popleft()
                    paid = min(qty, remaining)
                    repaid_days += (day - start) * paid * per_share
                    annual -= paid * per_share
                    qty -= paid
                    if paid < remaining:
                        lots.appendleft((start, per_share, remaining - paid))
                # 逐笔取累计结息的差值，避免多次小额还款的舍入误差相加。
                repaid = self._interest(repaid_days)
                self.settled[i] = float(repaid - before)
                if not lots:
                    # 本金还清时锁定四位结息额，避免未显示的小数尾差影响下一次融资。
                    settled_base += repaid
                    weighted_days = annual = repaid_days = Decimal(0)
            self._points.append((day, settled_base, weighted_days, annual))

    def accrued(self, day):
        """截至指定日期（不含当日）的累计利息，含已还款部分。"""
        if not self._points:
            return 0.0
        ordinal = date.fromisoformat(day).toordinal()
        idx = bisect_right(self._points, ordinal, key=lambda point: point[0])
        if not idx:
            return 0.0
        start, settled_base, weighted_days, annual = self._points[idx - 1]
        return float(settled_base + self._interest(weighted_days + (ordinal - start) * annual))


def _batch_metrics(symbol, legs, fee_config, *, as_of=None):
    """批次交易滚动盈亏/费用 (移动加权平均, 卖出不改变均价)。

    legs 为腿列表 (含 id 可选)。返回:
      pnl / return_pct / fees / cost / total_buy_amt / total_sell_amt /
      net_qty / avg_cost / cost_price / first_date / last_date / fee_breakdown
      position_cost: 剩余持仓的总成本，不将展示均价乘回股数。
      valuation: 未平仓时已结算的盈亏和本轮净支出，供实时行情估值。
      closed_cycle_pnl: 按核算顺序记录清仓笔下标和该轮净盈亏，供量化回放对齐。

    口径说明 (与 simple 路径的差异, 有意为之):
      - pnl        = 已实现毛盈亏 - 费用。
      - cost       = 累计买入金额 total_buy_amt (收益率分母)。
      - return_pct = pnl / cost * 100。注意: 未平仓批次也会返回非空 return_pct
        (已实现盈亏/累计买入), 而 simple open 恒为 None —— 字段语义不统一, 消费方需自辨。
      - avg_cost   = 移动加权均价, 随买入更新、卖出不变, 平仓后归 0。
      - cost_price = 买入均价 Σ(价×量)/Σ量, 不随卖出更新 —— 与 avg_cost 是两个概念,
        仅作"平均买入价"展示用, 勿当作移动加权成本。
    """
    legs = _ordered_batch_legs(legs)
    financing = None
    if fee_config and any(leg.get("financing_rate") is not None for leg in legs):
        financing = FinancingSchedule(legs)
    closed_cycle_pnl = {}
    closed_interest = closed_net = 0.0
    cycle_gross = cycle_fees = 0.0
    seen_financing = cycle_financed = False
    held = 0
    cost_total = 0.0
    realized = 0.0
    total_buy_amt = 0.0
    total_buy_qty = 0
    total_sell_amt = 0.0
    fees = 0.0
    bd = {"buy_comm": 0.0, "sell_comm": 0.0, "stamp": 0.0, "transfer": 0.0}
    first_date = None
    last_date = None

    def pnl_components(interest):
        # 首次融资买入前沿用自有资金的整批口径。之后各轮独立计算，含当天还清的融资。
        if not seen_financing:
            return 0.0, realized - round(fees, 4)
        cycle_interest = round(interest - closed_interest, 4)
        return closed_net, cycle_gross - round(cycle_fees + cycle_interest, 4)

    for index, leg in enumerate(legs):
        p = leg["price"]
        q = leg["quantity"]
        d = leg["date"]
        first_date = d if first_date is None else min(first_date, d)
        last_date = d if last_date is None else max(last_date, d)
        if leg["side"] == "buy":
            if financing and leg.get("financing_rate") is not None:
                seen_financing = cycle_financed = True
            cost_total += p * q
            held += q
            total_buy_amt += p * q
            total_buy_qty += q
        else:
            if q > held:
                raise ValueError("卖出数量超过当前持仓")
            avg = cost_total / held if held else 0.0
            gross = (p - avg) * q
            realized += gross
            cycle_gross += gross
            held -= q
            cost_total = held * avg
            total_sell_amt += p * q
        if fee_config:
            f = _calc_side_fees(symbol, leg["side"], p, q, fee_config)
            fees += f["total"]
            cycle_fees += f["total"]
            if leg["side"] == "buy":
                bd["buy_comm"] += f["comm"]
            else:
                bd["sell_comm"] += f["comm"]
            bd["stamp"] += f["stamp"]
            bd["transfer"] += f["transfer"]

        if held == 0:
            # 清仓后锁定当轮盈亏。即使同日重新买入，也不能将尾差挪给下一轮。
            accrued = financing.accrued(d) if financing else 0.0
            settled, current = pnl_components(accrued)
            net = round(settled + pnl_cents(current, cycle_financed), 2)
            closed_cycle_pnl[index] = round(net - closed_net, 2)
            closed_interest, closed_net = accrued, net
            cycle_gross = cycle_fees = 0.0
            cycle_financed = False

    interest = financing.accrued(as_of or _today_iso()) if financing and held else closed_interest
    pnl = closed_net
    valuation = None
    if held:
        settled, current = pnl_components(interest)
        pnl = round(settled + fee_cents(current), 2)
        # 按市值减净支出计算本轮盈亏，避免已实现部分和浮盈分别取分。
        valuation = {"settled_pnl": settled, "net_outlay": round(cost_total - current, 4)}
    fees = round(fees + interest, 4)
    return {
        "closed_cycle_pnl": closed_cycle_pnl,
        "position_cost": cost_total,
        "valuation": valuation,
        # 未平仓时前端还要叠加精确浮盈，两部分合并后再取位。
        "gross_pnl": realized if held else round(realized, 4),
        "pnl": pnl,
        "return_pct": round(pnl / total_buy_amt * 100, 2) if total_buy_amt else None,
        "fees": fees,
        "cost": total_buy_amt,
        "total_buy_amt": total_buy_amt,
        "total_sell_amt": total_sell_amt,
        "total_buy_qty": total_buy_qty,
        "net_qty": held,
        "avg_cost": round(cost_total / held, 4) if held else 0.0,
        "cost_price": round(total_buy_amt / total_buy_qty, 4) if total_buy_qty else 0.0,  # 买入均价, 非移动加权
        "first_date": first_date,
        "last_date": last_date,
        "fee_breakdown": {
            "buy_comm": round(bd["buy_comm"], 4),
            "sell_comm": round(bd["sell_comm"], 4),
            "stamp": round(bd["stamp"], 4),
            "transfer": round(bd["transfer"], 4),
            "financing_interest": interest,
            "total": fees,
        },
    }


def _t_stats(legs, start=None, end=None):
    """做T统计: 同日既有买又有卖记一次做T (机械定义, 不要求先有底仓)。

    正T = 当日首腿为买; 反T = 当日首腿为卖。
    T盈亏 = (当日平均卖价 - 当日平均买价) × min(买量, 卖量); > 0 记为成功。
    返回 {count, positive, reverse, success, success_rate, pnl}。
    """
    days = {}
    for leg in _ordered_batch_legs(legs):
        day = leg["date"]
        if (start is None or day >= start) and (end is None or day <= end):
            days.setdefault(day, []).append(leg)

    count = 0
    positive = 0
    reverse = 0
    success = 0
    pnl = 0.0
    for ls in days.values():
        buy_qty = sum(l["quantity"] for l in ls if l["side"] == "buy")
        sell_qty = sum(l["quantity"] for l in ls if l["side"] == "sell")
        if not buy_qty or not sell_qty:
            continue
        count += 1
        if ls[0]["side"] == "buy":
            positive += 1
        else:
            reverse += 1
        matched = min(buy_qty, sell_qty)
        buy_amt = sum(l["price"] * l["quantity"] for l in ls if l["side"] == "buy")
        sell_amt = sum(l["price"] * l["quantity"] for l in ls if l["side"] == "sell")
        avg_buy = buy_amt / buy_qty
        avg_sell = sell_amt / sell_qty
        t_pnl = (avg_sell - avg_buy) * matched
        pnl += t_pnl
        if t_pnl > 0:
            success += 1

    return {
        "count": count,
        "positive": positive,
        "reverse": reverse,
        "success": success,
        "success_rate": round(success / count * 100, 2) if count else None,
        "pnl": round(pnl, 2),
    }


def _trade_metrics(trade_row, fee_config=None, deduct_fees=True, *, as_of=None):
    """归一化单笔交易指标 (simple / batch / reverse_repo 的单一数据源)。

    返回 {pnl, return_pct, fees, cost, fee_breakdown, t_stats, legs}。
    legs 仅 batch 交易非 None; t_stats 仅 batch 交易非 None。
    逆回购: pnl=净收益(利息-佣金), fees=佣金, cost=本金, 始终可算 (到期判定由调用方按 exit_date)。
    """
    t = dict(trade_row)

    if t.get("type") == "reverse_repo":
        rr = {}
        if deduct_fees:
            cfg = fee_config or DEFAULT_FEES
            rr = cfg.get("reverse_repo_rates", {})
        tenor = int(classify_symbol(t["symbol"])[1] or 0)
        interest, commission = _repo_net_income(
            t["quantity"], t["entry_price"], int(t.get("repo_days") or tenor), rr.get(str(tenor), 0.0),
        )
        return {
            "pnl": round(interest - commission, 2),
            "return_pct": round((interest - commission) / t["quantity"] * 100, 4) if t["quantity"] else None,
            "fees": round(commission, 2),
            "cost": t["quantity"],
            "interest": round(interest, 2),
            "repo_days": int(t.get("repo_days") or tenor),
            "tenor": tenor,
            "cost_price": None,
            "fee_breakdown": None,
            "t_stats": None,
            "legs": None,
        }

    if t.get("type") == "batch":
        legs = t.get("legs")
        if legs is None:
            legs = _get_legs(t["id"])
        cfg = fee_config if (deduct_fees and fee_config) else None
        m = _batch_metrics(t["symbol"], legs, cfg, as_of=as_of)
        return {
            "closed_cycle_pnl": m["closed_cycle_pnl"],
            "position_cost": m["position_cost"],
            "valuation": m["valuation"],
            "gross_pnl": m["gross_pnl"],
            "pnl": m["pnl"],
            "return_pct": m["return_pct"],
            "fees": m["fees"],
            "cost": m["cost"],
            "cost_price": m["cost_price"],
            "total_buy_qty": m["total_buy_qty"],
            "fee_breakdown": m["fee_breakdown"],
            "t_stats": _t_stats(legs),
            "legs": legs,
        }

    # 单笔买卖
    pnl = None
    return_pct = None
    fees = 0.0
    detail = None
    cost = t["entry_price"] * t["quantity"]
    if t["status"] == "closed" and t["exit_price"] is not None:
        if fee_config and deduct_fees:
            detail = _calc_fee_detail(t, fee_config, "closed", as_of=as_of)
            fees = detail["total"]
        pnl = pnl_cents((t["exit_price"] - t["entry_price"]) * t["quantity"] - fees,
                        detail is not None and t.get("financing_rate") is not None)
        if cost:
            return_pct = round(pnl / cost * 100, 2)
    elif t["status"] == "open" and fee_config and deduct_fees:
        # 持仓: 买入侧费用和已计利息，浮盈亏由前端 (现价-买入价)*数量 - fees 计算
        detail = _calc_fee_detail(t, fee_config, "open", as_of=as_of)
        fees = detail["total"]

    return {
        "pnl": pnl,
        "return_pct": return_pct,
        "fees": fees,
        "cost": cost,
        "cost_price": None,
        "fee_breakdown": detail,
        "t_stats": None,
        "legs": None,
    }


def _row_to_dict(row, fee_config=None):
    d = dict(row)
    m = _trade_metrics(d, fee_config=fee_config, deduct_fees=True)
    d["pnl"] = m["pnl"]
    d["return_pct"] = m["return_pct"]
    d["fees"] = m["fees"]
    d["fee_breakdown"] = m["fee_breakdown"]
    if fee_config and d["fee_breakdown"]:
        detail = d["fee_breakdown"]
        detail["total_display"] = fee_cents(detail["total"])
        detail["financing_interest_display"] = fee_cents(detail.get("financing_interest", 0.0))
    d["cost"] = m["cost"]
    if m.get("cost_price") is not None:
        d["cost_price"] = m["cost_price"]
    if d.get("type") == "reverse_repo":
        d["interest"] = m.get("interest")
        d["repo_days"] = m.get("repo_days")
        d["tenor"] = m.get("tenor")
    if m["legs"] is not None:
        d["legs"] = m["legs"]
        d["gross_pnl"] = m["gross_pnl"]
        if m["valuation"] is not None:
            d["position_cost"] = m["position_cost"]
            d["valuation"] = m["valuation"]
        warning = _financing_time_warning(m["legs"])
        if warning:
            d["financing_time_warning"] = warning
        d["t_stats"] = m["t_stats"]
        d["total_buy_qty"] = m["total_buy_qty"]
    return d


def _chandelier_entry_date(row):
    return row.get("ch_entry_date") or row.get("entry_date")


def _chandelier_snapshot_stale(existing, clean):
    """按当前持仓的起点和成本口径判断。只减仓或改备注时沿用已核验快照。"""
    if not existing:
        return False
    for key in ("atr_n", "model_id", "symbol", "status"):
        if existing.get(key) != clean.get(key):
            return True
    entry = _chandelier_entry_date(existing)
    if entry != _chandelier_entry_date(clean):
        return True
    if all(existing.get(k) == clean.get(k) for k in ("entry_price", "batch_basis_key")):
        return False
    # 当日加仓不改变已生效的盘中线和收盘核对，保留已触发的待开板状态。
    asof = existing.get("ch_asof")
    if asof and entry < asof and clean.get("type") == "batch" and clean.get("atr_n"):
        def opening_basis(row):
            if row["type"] != "batch":
                return (row["entry_price"], None)
            legs = [leg for leg in row["legs"] if leg["date"] < asof]
            held, avg, cycle = batch_position(legs)
            return (avg, _batch_basis_key(cycle)) if held else None
        return opening_basis(existing) != opening_basis(clean)
    return True


def _batch_snapshot_prices(row):
    """前端展示快照日的有效线，不能整批套用首买日的换算倍率。"""
    if (row.get("type") != "batch" or not row.get("ch_basis_entry")
            or not row.get("atr_n") or not row.get("symbol")):
        return
    import chandelier
    entry = row["ch_basis_entry"]
    n = row["atr_n"] * (row.get("ch_entry_scale") or 1)
    row["ch_initial_stop"] = chandelier.initial_stop(entry, n, row["symbol"])
    row["ch_breakeven"] = chandelier.breakeven_price(entry, n)


def _attach_hold_days(records, user_id):
    """给交易 dict 补 hold_days / exit_mode (来自关联模型, 无模型为 None / '')。"""
    if not records:
        return records
    mids = {d.get("model_id") for d in records if d.get("model_id")}
    hold_map = {}
    mode_map = {}
    weekly = {}
    if mids:
        conn = get_conn()
        try:
            weekly = _weekly_models(conn, user_id)
            q = "SELECT id, hold_days, exit_mode FROM models WHERE id IN (%s)" % (
                ",".join("?" * len(mids))
            )
            for r in conn.execute(q, list(mids)):
                hold_map[r["id"]] = r["hold_days"]
                mode_map[r["id"]] = r["exit_mode"] or ""
        finally:
            conn.close()
    for d in records:
        mid = d.get("model_id")
        if mid in weekly:
            d.update(weekly_strategy=weekly[mid], hold_days=None, exit_mode="")
            continue
        d["hold_days"] = hold_map.get(mid) if mid else None
        d["exit_mode"] = mode_map.get(mid, "") if mid else ""
        if d.get("atr_n") and d["exit_mode"] != "chandelier" and d.get("status") == "open":
            # 停用吊灯后原派生价仍保存在库中，不能用作普通风控价。
            d.update(dict.fromkeys(_RISK_KEYS))
        _batch_snapshot_prices(d)
    return records


def get_trade(user_id, tid):
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT * FROM trades WHERE id=? AND user_id=?", (tid, user_id)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return None
    return _attach_hold_days([_row_to_dict(row)], user_id)[0]


_CHART_TRADE_FIELDS = (
    "id", "type", "status", "entry_date", "exit_date", "entry_price", "exit_price", "quantity",
    "entry_time", "exit_time", "ch_entry_date",
    "model_id", "atr_n", "take_profit", "breakeven", "stop_loss", "ch_asof", "ch_stop",
    "ch_armed", "ch_close", "ch_reason", "ch_held", "ch_entry_scale", "ch_basis_entry", "ch_basis_verified",
)


def _chart_trades(conn, rows, user_id):
    records = [dict(row) for row in rows]
    batches = {row["id"]: row for row in records if row["type"] == "batch"}
    if batches:
        placeholders = ",".join("?" for _ in batches)
        for row in batches.values():
            row["legs"] = []
        for leg in conn.execute(
            "SELECT trade_id, side, price, quantity, date, time FROM trade_legs "
            f"WHERE trade_id IN ({placeholders}) ORDER BY id", list(batches),
        ):
            item = _leg_from_row(leg)
            batches[item.pop("trade_id")]["legs"].append(item)
        for row in batches.values():
            buys = [leg for leg in row["legs"] if leg["side"] == "buy"]
            qty = sum(leg["quantity"] for leg in buys)
            row["cost_price"] = round(sum(leg["price"] * leg["quantity"] for leg in buys) / qty, 4) if qty else 0.0
    return _attach_hold_days(records, user_id)


def list_trades(user_id, filters=None, fee_config=None, *, chart=False):
    """查询交易记录，返回 (records, total)。filters: status/symbol/q/from/to/model_id/limit/offset。

    model_id: 空不加条件; 'none'/'null' 匹配未关联模型; 正整数精确匹配。
    fee_config 非空时计入已发生交易费用和累计融资利息。
    """
    filters = filters or {}
    columns = ", ".join(_CHART_TRADE_FIELDS) if chart else "*"
    sql = f"SELECT {columns} FROM trades WHERE user_id=?"
    args = [user_id]

    if filters.get("status"):
        st = filters["status"]
        # 逆回购 DB status 恒为 open, 到期由 exit_date 判定 (与前端徽章一致)
        if st == "open":
            today = _now().strftime("%Y-%m-%d")
            sql += (
                " AND ((type!='reverse_repo' AND status='open')"
                " OR (type='reverse_repo' AND exit_date>?))"
            )
            args.append(today)
        elif st == "closed":
            today = _now().strftime("%Y-%m-%d")
            sql += (
                " AND ((type!='reverse_repo' AND status='closed')"
                " OR (type='reverse_repo' AND exit_date IS NOT NULL"
                " AND exit_date<=?))"
            )
            args.append(today)
        else:
            sql += " AND status=?"
            args.append(st)
    if filters.get("symbol"):
        sql += " AND symbol=?"
        args.append(filters["symbol"].upper())
    if filters.get("q"):
        like = f"%{filters['q']}%"
        sql += " AND (symbol LIKE ? OR name LIKE ?)"
        args.extend([like, like])
    mid = filters.get("model_id")
    if mid in ("none", "null"):
        sql += " AND model_id IS NULL"
    elif mid not in (None, ""):
        try:
            sql += " AND model_id=?"
            args.append(int(mid))
        except (TypeError, ValueError):
            pass
    # 归属日期: 逆回购按买入日 (到期日可能超出查询区间导致看不到);
    # 其余用 COALESCE(exit_date, entry_date)
    date_col = "CASE WHEN type='reverse_repo' THEN entry_date "
    date_col += "ELSE COALESCE(exit_date, entry_date) END"
    if filters.get("from") or filters.get("to"):
        if filters.get("from"):
            sql += f" AND {date_col} >= ?"
            args.append(filters["from"])
        if filters.get("to"):
            sql += f" AND {date_col} <= ?"
            args.append(filters["to"])

    conn = get_conn()
    try:
        conn.execute("BEGIN")
        total = conn.execute(
            f"SELECT COUNT(*) FROM ({sql})", args
        ).fetchone()[0]

        sql += f" ORDER BY {date_col} DESC, id DESC"
        limit = _clamp_int(filters.get("limit"), 1, 500, 50)
        offset = max(0, _clamp_int(filters.get("offset"), 0, 10 ** 9, 0))
        sql += " LIMIT ? OFFSET ?"
        args.extend([limit, offset])
        rows = conn.execute(sql, args).fetchall()
        if chart:
            return _chart_trades(conn, rows, user_id), total
        rows = [dict(row) for row in rows]
        attach_batch_legs(conn, rows)
    finally:
        conn.close()
    recs = [_row_to_dict(r, fee_config) for r in rows]
    return _attach_hold_days(recs, user_id), total


def _clamp_int(v, lo, hi, default):
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return lo if n < lo else (hi if n > hi else n)


def _insert_legs(conn, trade_id, legs):
    now = _now_iso()
    conn.executemany(
        "INSERT INTO trade_legs(trade_id, side, price, quantity, date, time, financing_rate, reason, note, "
        "created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
        [
            (
                trade_id, leg["side"], leg["price"], leg["quantity"], leg["date"],
                leg.get("time"), leg.get("financing_rate"), leg.get("reason"), leg.get("note"), now, now,
            )
            for leg in legs
        ],
    )


class TradeValidationError(ValueError):
    """交易字段未通过校验。"""


def validate_trade(data, existing=None):
    """交易字段校验: 返回错误文案 (无错为 None)。

    文案由 _clean 的固定规则产生, 不含异常原文。
    """
    return _clean(data, existing)[1]


def create_trade(user_id, data):
    trade, error = try_create_trade(user_id, data)
    if error:
        raise TradeValidationError(error)
    return trade


def try_create_trade(user_id, data):
    """创建交易，返回 (交易, 校验文案)。"""
    clean, err = _clean(data, user_id=user_id)
    if err:
        return None, err
    now = _now_iso()
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO trades(user_id, symbol, name, status, entry_price, exit_price, "
            "quantity, entry_date, exit_date, entry_reason, entry_note, exit_reason, "
            "exit_note, model_id, type, take_profit, stop_loss, breakeven, atr_n, repo_days, "
            "entry_time, exit_time, financing_rate, ch_entry_date, batch_basis_key, created_at, updated_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                user_id, clean["symbol"], clean["name"], clean["status"],
                clean["entry_price"], clean["exit_price"], clean["quantity"],
                clean["entry_date"], clean["exit_date"], clean["entry_reason"],
                clean["entry_note"], clean["exit_reason"], clean["exit_note"],
                clean["model_id"], clean.get("type", "simple"),
                clean.get("take_profit"), clean.get("stop_loss"), clean.get("breakeven"),
                clean.get("atr_n"), clean.get("repo_days"),
                clean.get("entry_time"), clean.get("exit_time"), clean.get("financing_rate"),
                clean.get("ch_entry_date"), clean.get("batch_basis_key"),
                now, now,
            ),
        )
        tid = cur.lastrowid
        if clean.get("type") == "batch":
            _insert_legs(conn, tid, clean["legs"])
        conn.commit()
    finally:
        conn.close()
    return get_trade(user_id, tid), None


def update_trade(user_id, tid, data):
    trade, error = try_update_trade(user_id, tid, data)
    if error:
        raise TradeValidationError(error)
    return trade


def try_update_trade(user_id, tid, data):
    """更新交易，返回 (交易, 校验文案)。记录不存在时两项均为空。"""
    existing = get_trade(user_id, tid)
    if not existing:
        return None, None
    clean, err = _clean(data, existing, user_id=user_id)
    if err:
        return None, err
    conn = get_conn()
    try:
        conn.execute(
            "UPDATE trades SET symbol=?, name=?, status=?, entry_price=?, exit_price=?, "
            "quantity=?, entry_date=?, exit_date=?, entry_reason=?, entry_note=?, "
            "exit_reason=?, exit_note=?, model_id=?, type=?, "
            "take_profit=?, stop_loss=?, breakeven=?, atr_n=?, repo_days=?, entry_time=?, exit_time=?, "
            "financing_rate=?, ch_entry_date=?, batch_basis_key=?, updated_at=? "
            "WHERE id=? AND user_id=?",
            (
                clean["symbol"], clean["name"], clean["status"], clean["entry_price"],
                clean["exit_price"], clean["quantity"], clean["entry_date"],
                clean["exit_date"], clean["entry_reason"], clean["entry_note"],
                clean["exit_reason"], clean["exit_note"], clean["model_id"],
                clean.get("type", "simple"),
                clean.get("take_profit"), clean.get("stop_loss"), clean.get("breakeven"),
                clean.get("atr_n"), clean.get("repo_days"),
                clean.get("entry_time"), clean.get("exit_time"), clean.get("financing_rate"),
                clean.get("ch_entry_date"), clean.get("batch_basis_key"),
                _now_iso(), tid, user_id,
            ),
        )
        if _chandelier_snapshot_stale(existing, clean):
            conn.execute(
                _RESET_CH_SNAPSHOT + "WHERE id=? AND user_id=?",
                (tid, user_id),
            )
        conn.execute("DELETE FROM trade_legs WHERE trade_id=?", (tid,))
        if clean.get("type") == "batch":
            _insert_legs(conn, tid, clean["legs"])
        conn.commit()
    finally:
        conn.close()
    return get_trade(user_id, tid), None


def delete_trade(user_id, tid):
    conn = get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM trades WHERE id=? AND user_id=?", (tid, user_id)
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


# ── 统计 ──
def _bucket_label(d, granularity):
    d = _canonical_date(d)
    if not d:
        return None
    y, m, day = d.split("-")
    if granularity == "year":
        return y
    if granularity == "month":
        return f"{y}-{m}"
    if granularity == "week":
        iso = date(int(y), int(m), int(day)).isocalendar()
        return f"{iso[0]}-W{iso[1]:02d}"
    return y


def _win_rate(wins, losses):
    denom = wins + losses
    return round(wins / denom * 100, 2) if denom else None


def fee_summary(total_fees, financing_interest):
    """合计已包含利息，汇总和明细共用分位展示规则。"""
    return {"total_fees": fee_cents(total_fees), "total_financing_interest": fee_cents(financing_interest)}


def compute_stats(user_id, start=None, end=None, deduct_fees=False, fee_config=None):
    """统计 closed 交易 (按 exit_date 过滤 [start,end]) 的盈亏/胜率/分桶序列/按股票汇总。

    deduct_fees=True 且传入 fee_config 时, 每笔 pnl 扣除交易费用及融资利息。
    """
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        open_rows = [dict(r) for r in conn.execute(
            "SELECT id, type, symbol, name, entry_price, quantity, take_profit, stop_loss, "
            "breakeven, model_id "
            "FROM trades WHERE user_id=? AND status='open' AND type != 'reverse_repo' "
            "ORDER BY entry_date",
            (user_id,),
        )]
        attach_batch_legs(conn, open_rows)
        open_count = len(open_rows)
        weekly = _weekly_models(conn, user_id)
        where = " WHERE user_id=?"
        params = [user_id]
        if start:
            where += " AND exit_date>=?"
            params.append(start)
        if end:
            where += " AND exit_date<=?"
            params.append(end)
        rows = [dict(r) for r in conn.execute(
            "SELECT * FROM trades" + where + " AND status='closed' ORDER BY exit_date", params
        )]
        attach_batch_legs(conn, rows)
        repo_rows = conn.execute(
            "SELECT * FROM trades" + where + " AND type='reverse_repo' ORDER BY entry_date", params
        ).fetchall()
    finally:
        conn.close()

    open_positions = [
        {
            "symbol": r["symbol"],
            "name": r["name"],
            "entry_price": r["entry_price"],
            "position_cost": (_batch_metrics(r["symbol"], r["legs"], None)["position_cost"]
                              if r["type"] == "batch" else r["entry_price"] * r["quantity"]),
            "quantity": r["quantity"],
            "take_profit": r["take_profit"],
            "stop_loss": r["stop_loss"],
            "breakeven": r["breakeven"],
            "model_id": r["model_id"],
            **({"weekly_strategy": weekly[r["model_id"]]} if r["model_id"] in weekly else {}),
        }
        for r in open_rows
    ]

    trades = []
    for r in rows:
        t = dict(r)
        m = _trade_metrics(t, fee_config=fee_config, deduct_fees=deduct_fees)
        t["fees"] = m["fees"]
        t["financing_interest"] = (m["fee_breakdown"] or {}).get("financing_interest", 0.0)
        t["pnl"] = m["pnl"]
        t["cost"] = m["cost"]
        t["return_pct"] = m["return_pct"] if m["return_pct"] is not None else 0.0
        t["t_stats"] = m["t_stats"]
        trades.append(t)

    wins = [t for t in trades if t["pnl"] > 0]
    losses = [t for t in trades if t["pnl"] < 0]
    break_even = [t for t in trades if t["pnl"] == 0]

    # 逆回购: 按到期日 (exit_date) 落在 [start,end] 的净收益合计, 单独汇总不并总盈亏
    repo_income = 0.0
    repo_count = 0
    repo_list = []
    for r in repo_rows:
        t = dict(r)
        m = _trade_metrics(t, fee_config=fee_config, deduct_fees=deduct_fees)
        repo_income += m["pnl"]
        repo_count += 1
        repo_list.append({
            "symbol": t["symbol"], "name": t["name"], "entry_date": t["entry_date"],
            "exit_date": t["exit_date"], "entry_price": t["entry_price"],
            "quantity": t["quantity"], "net": m["pnl"],
        })

    total_pnl = sum(t["pnl"] for t in trades)
    total_cost = sum(t["cost"] for t in trades)
    total_return_pct = (total_pnl / total_cost * 100) if total_cost else 0.0

    gross_win = sum(t["pnl"] for t in wins)
    gross_loss = abs(sum(t["pnl"] for t in losses))
    avg_win = (gross_win / len(wins)) if wins else None
    avg_loss = (-gross_loss / len(losses)) if losses else None
    profit_factor = (gross_win / gross_loss) if gross_loss > 0 else None

    max_win = max(wins, key=lambda t: t["pnl"]) if wins else None
    max_loss = min(losses, key=lambda t: t["pnl"]) if losses else None

    holding_days = []
    for t in trades:
        try:
            d0 = date.fromisoformat(t["entry_date"])
            d1 = date.fromisoformat(t["exit_date"])
            holding_days.append((d1 - d0).days)
        except (ValueError, TypeError):
            pass
    avg_holding_days = (
        round(sum(holding_days) / len(holding_days), 1) if holding_days else None
    )

    t_count = t_positive = t_reverse = t_success = 0
    t_pnl = 0.0
    for t in trades:
        ts = t.get("t_stats")
        if not ts:
            continue
        t_count += ts["count"]
        t_positive += ts["positive"]
        t_reverse += ts["reverse"]
        t_success += ts["success"]
        t_pnl += ts["pnl"]
    summary_t_stats = {
        "count": t_count,
        "positive": t_positive,
        "reverse": t_reverse,
        "success": t_success,
        "success_rate": round(t_success / t_count * 100, 2) if t_count else None,
        "pnl": round(t_pnl, 2),
    }

    summary = {
        "closed_count": len(trades),
        "open_count": open_count,
        "total_pnl": round(total_pnl, 2),
        "total_return_pct": round(total_return_pct, 2),
        "win_count": len(wins),
        "loss_count": len(losses),
        "break_even_count": len(break_even),
        "win_rate": _win_rate(len(wins), len(losses)),
        "avg_win": round(avg_win, 2) if avg_win is not None else None,
        "avg_loss": round(avg_loss, 2) if avg_loss is not None else None,
        "profit_factor": round(profit_factor, 2) if profit_factor is not None else None,
        "avg_holding_days": avg_holding_days,
        **fee_summary(sum(t["fees"] for t in trades), sum(t["financing_interest"] for t in trades)),
        "deduct_fees": deduct_fees,
        "t_stats": summary_t_stats,
        "repo_income": round(repo_income, 2),
        "repo_count": repo_count,
        "repo_list": repo_list,
        "max_win": (
            {
                "symbol": max_win["symbol"], "name": max_win["name"],
                "pnl": round(max_win["pnl"], 2),
                "return_pct": round(max_win["return_pct"], 2),
            } if max_win else None
        ),
        "max_loss": (
            {
                "symbol": max_loss["symbol"], "name": max_loss["name"],
                "pnl": round(max_loss["pnl"], 2),
                "return_pct": round(max_loss["return_pct"], 2),
            } if max_loss else None
        ),
    }

    series = {}
    for granularity in ("week", "month", "year"):
        buckets = {}
        for t in trades:
            label = _bucket_label(t["exit_date"], granularity)
            if label is None:
                continue  # 历史遗留的坏日期行, 跳过而不是打挂整个统计
            b = buckets.setdefault(label, {"pnl": 0.0, "count": 0, "wins": 0, "losses": 0})
            b["pnl"] += t["pnl"]
            b["count"] += 1
            if t["pnl"] > 0:
                b["wins"] += 1
            elif t["pnl"] < 0:
                b["losses"] += 1
        series[granularity] = [
            {
                "label": label,
                "pnl": round(b["pnl"], 2),
                "count": b["count"],
                "win_rate": _win_rate(b["wins"], b["losses"]),
            }
            for label, b in sorted(buckets.items())
        ]

    by_symbol = {}
    for t in trades:
        s = by_symbol.setdefault(
            t["symbol"], {"symbol": t["symbol"], "name": t["name"],
                           "pnl": 0.0, "count": 0, "wins": 0, "losses": 0}
        )
        s["pnl"] += t["pnl"]
        s["count"] += 1
        if t["pnl"] > 0:
            s["wins"] += 1
        elif t["pnl"] < 0:
            s["losses"] += 1
    by_symbol = [
        {
            "symbol": s["symbol"], "name": s["name"], "pnl": round(s["pnl"], 2),
            "count": s["count"], "win_rate": _win_rate(s["wins"], s["losses"]),
        }
        for s in sorted(by_symbol.values(), key=lambda x: -x["pnl"])
    ]

    # 按模型汇总 (model_id=None 归入「无」; 停用模型历史仍计入并标注)
    model_names = {}
    conn = get_conn()
    try:
        for r in conn.execute("SELECT id, name, active FROM models"):
            model_names[r["id"]] = (r["name"], bool(r["active"]))
    finally:
        conn.close()

    by_model = {}
    for t in trades:
        mid = t.get("model_id")
        m = by_model.setdefault(
            mid, {"model_id": mid, "pnl": 0.0, "count": 0, "wins": 0, "losses": 0}
        )
        m["pnl"] += t["pnl"]
        m["count"] += 1
        if t["pnl"] > 0:
            m["wins"] += 1
        elif t["pnl"] < 0:
            m["losses"] += 1

    def _model_label(mid):
        if mid is None:
            return "无"
        name, active = model_names.get(mid, ("未知模型", True))
        return name if active else f"{name}（已删除）"

    by_model = [
        {
            "model_id": m["model_id"],
            "name": _model_label(m["model_id"]),
            "active": m["model_id"] is None or model_names.get(m["model_id"], (None, True))[1],
            "pnl": round(m["pnl"], 2),
            "count": m["count"],
            "win_rate": _win_rate(m["wins"], m["losses"]),
        }
        for m in sorted(by_model.values(), key=lambda x: -x["pnl"])
    ]

    return {
        "summary": summary,
        "series": series,
        "by_symbol": by_symbol,
        "by_model": by_model,
        "open_positions": open_positions,
    }


# ── 持仓监控 ──
# 所有基于交易的自动监控共用相同边界，包含已排队的吊灯收盘检查。
_NON_WEEKLY = ("AND NOT EXISTS (SELECT 1 FROM weekly_accounts w "
               "WHERE w.user_id=t.user_id AND w.model_id=t.model_id) ")
_CH_ENTRY = "COALESCE(t.ch_entry_date,t.entry_date)"


def _attach_chandelier_legs(conn, positions):
    """补算日线时批量取当前这一轮成交，盘中轮询无需加载明细。"""
    attach_batch_legs(conn, positions)
    for pos in positions:
        if pos["type"] == "batch":
            _, _, cycle = batch_position(pos["legs"])
            pos["legs"] = [{k: leg.get(k) for k in ("date", "time", "side", "price", "quantity")}
                           for leg in cycle]
    return positions


def _queue_chandelier_close(conn, trade_id, asof):
    row = conn.execute(
        f"SELECT {_CH_ENTRY} AS entry_date, entry_price, batch_basis_key, atr_n, model_id, symbol, stop_loss, ch_asof, "
        "ch_stop, ch_close, ch_armed, ch_held, ch_reason, ch_expire, ch_entry_scale, "
        f"ch_basis_entry, ch_reference_close, ch_basis_verified FROM trades t WHERE id=? AND {_CH_ENTRY} < ? "
        f"AND t.status='open' AND t.atr_n>0 {_NON_WEEKLY}",
        (trade_id, asof),
    ).fetchone()
    if row:
        snapshot = dict(row)
        if snapshot["ch_asof"] != asof:
            # 停机期间错过了早盘。待正式日K齐备后，按这个交易日重新计算。
            snapshot.update({k: None for k in snapshot if k.startswith("ch_")})
            snapshot["ch_asof"] = asof
        conn.execute(
            "INSERT INTO chandelier_close_checks(trade_id, day, snapshot) VALUES(?,?,?) "
            "ON CONFLICT(trade_id,day) DO UPDATE SET snapshot=excluded.snapshot WHERE done=0",
            (trade_id, asof, json.dumps(snapshot, ensure_ascii=False)),
        )


def due_chandelier_closes(through_day):
    """保留每个交易日当时的线，支持日K延迟发布以及进程重启后补确认。"""
    import market_hours

    conn = get_conn()
    try:
        positions = conn.execute(
            "SELECT t.id, (SELECT MAX(q.day) FROM chandelier_close_checks q WHERE q.trade_id=t.id AND q.day<?) "
            "AS previous, EXISTS(SELECT 1 FROM chandelier_close_checks q WHERE q.trade_id=t.id AND q.day=?) "
            "AS queued FROM trades t JOIN models m ON m.id=t.model_id JOIN users u ON u.id=t.user_id "
            f"WHERE {_CH_ENTRY}<? AND t.status='open' AND m.exit_mode='chandelier' AND t.atr_n>0 "
            f"AND (u.monitor_enabled=1 OR u.is_admin=1) {_NON_WEEKLY}",
            (through_day, through_day, through_day),
        ).fetchall()
        for row in positions:
            if row["previous"]:
                next_day = market_hours.next_trading_day(row["previous"])
                while next_day and next_day.date().isoformat() < through_day:
                    _queue_chandelier_close(conn, row["id"], next_day.date().isoformat())
                    next_day = market_hours.next_trading_day(next_day)
            if not row["queued"]:
                _queue_chandelier_close(conn, row["id"], through_day)
        conn.commit()
        conn.execute("BEGIN")
        rows = conn.execute(
            "SELECT t.id, t.user_id, t.name, t.type, t.ch_pending, t.ch_pending_day, u.username, "
            "t.entry_price, t.batch_basis_key, "
            "m.exit_mode, q.snapshot, EXISTS(SELECT 1 FROM monitor_alerts a WHERE "
            "a.trade_id=t.id AND a.trade_date=q.day AND a.alert_type IN ('ch_close_1449','ch_close_1454')) "
            "AS had_preview, EXISTS(SELECT 1 FROM monitor_alerts a WHERE a.trade_id=t.id AND "
            "((a.trade_date>=q.day AND a.alert_type IN ('ch_stop','ch_close_final')) OR "
            "(a.trade_date=q.day AND a.alert_type='ch_close_clear'))) AS resolved "
            "FROM chandelier_close_checks q JOIN trades t ON t.id=q.trade_id "
            "JOIN users u ON u.id=t.user_id JOIN models m ON m.id=t.model_id "
            "WHERE q.done=0 AND q.day<=? AND t.status='open' AND m.exit_mode='chandelier' "
            f"AND t.atr_n>0 AND q.day>{_CH_ENTRY} "
            "AND NOT EXISTS (SELECT 1 FROM chandelier_close_checks older "
            "WHERE older.trade_id=t.id AND older.done=0 AND older.day<q.day) "
            f"AND (u.monitor_enabled=1 OR u.is_admin=1) {_NON_WEEKLY} ORDER BY q.day, t.id",
            (through_day,),
        ).fetchall()
        # 保留的开盘线可能早于当天加仓。并发校验使用读队列时的最新持仓版本。
        due = [{**json.loads(r["snapshot"]), **dict(r), "_close_snapshot": r["snapshot"]}
               for r in rows]
        return _attach_chandelier_legs(conn, due)
    finally:
        conn.close()


def finish_chandelier_check(position):
    with closing(get_conn()) as conn, conn:
        conn.execute(
            "UPDATE chandelier_close_checks SET done=1 WHERE trade_id=? AND day=? AND snapshot=? "
            "AND EXISTS(SELECT 1 FROM trades t WHERE t.id=trade_id AND t.ch_pending IS ? "
            "AND t.ch_pending_day IS ?)",
            (position["id"], position["ch_asof"], position["_close_snapshot"],
             position.get("ch_pending"), position.get("ch_pending_day")),
        )


def list_monitored_positions(user_id=None):
    """授权用户 (管理员恒开 / monitor_enabled=1) 的 open 持仓, 且至少填了一个风控价。

    user_id 非空时只返回该用户的持仓 (监控页自视图); 缺省返回全部授权用户 (监控循环用)。
    """
    conn = get_conn()
    try:
        sql = (
            f"SELECT t.id, t.user_id, t.symbol, t.name, t.status, t.type, {_CH_ENTRY} AS entry_date, t.batch_basis_key, "
            "t.entry_price, t.quantity, t.take_profit, t.stop_loss, t.breakeven, "
            "t.atr_n, t.model_id, t.ch_asof, t.ch_stop, t.ch_armed, t.ch_close, "
            "t.ch_entry_scale, t.ch_basis_entry, t.ch_reference_close, t.ch_basis_verified, "
            "t.ch_reason, t.ch_held, t.ch_expire, t.ch_pending, t.ch_pending_day, "
            "m.exit_mode, m.name AS model_name, "
            "u.username, u.is_admin, u.monitor_enabled "
            "FROM trades t JOIN users u ON u.id = t.user_id "
            "LEFT JOIN models m ON m.id = t.model_id "
            "WHERE t.status='open' "
            "AND t.type != 'reverse_repo' "
            "AND (u.is_admin=1 OR u.monitor_enabled=1) "
            "AND (t.atr_n IS NULL OR m.exit_mode='chandelier') "
            "AND (t.take_profit IS NOT NULL OR t.stop_loss IS NOT NULL "
            f"     OR t.breakeven IS NOT NULL) {_NON_WEEKLY}"
        )
        args = []
        if user_id is not None:
            sql += "AND t.user_id=? "
            args.append(user_id)
        sql += "ORDER BY t.user_id, t.symbol"
        rows = [dict(r) for r in conn.execute(sql, args)]
        for row in rows:
            _batch_snapshot_prices(row)
        return rows
    finally:
        conn.close()


def list_chandelier_positions(*, pending_for=None):
    """未平仓的吊灯持仓（授权用户）。指定日期时只加载当天仍需补算的仓位和明细。"""
    conn = get_conn()
    try:
        conn.execute("BEGIN")
        pending = "AND (t.ch_asof IS NOT ? OR NOT COALESCE(t.ch_entry_scale, 0)) " if pending_for else ""
        rows = conn.execute(
            f"SELECT t.id, t.user_id, t.symbol, t.name, t.type, {_CH_ENTRY} AS entry_date, t.entry_price, t.batch_basis_key, "
            "t.atr_n, t.stop_loss, t.breakeven, t.ch_asof, t.ch_stop, t.ch_armed, "
            "t.ch_entry_scale, t.ch_basis_entry, t.ch_reference_close, t.ch_basis_verified, "
            "t.ch_close, t.ch_reason, t.ch_held, t.ch_expire, t.ch_pending, t.ch_pending_day, t.model_id, u.username "
            "FROM trades t "
            "JOIN models m ON m.id = t.model_id "
            "JOIN users u ON u.id = t.user_id "
            "WHERE t.status='open' AND t.type != 'reverse_repo' "
            "AND m.exit_mode='chandelier' AND t.atr_n>0 "
            f"AND (u.is_admin=1 OR u.monitor_enabled=1) {_NON_WEEKLY}{pending}"
            "ORDER BY t.user_id, t.symbol", (pending_for,) if pending_for else ()
        ).fetchall()
        return _attach_chandelier_legs(conn, [dict(r) for r in rows])
    finally:
        conn.close()


def save_chandelier_snapshot(trade_id, asof, levels, *, expected=None):
    """写入计算时读到的那一版持仓；并行修改、平仓或另一轮已写入则重试。"""
    conn = get_conn()
    try:
        sql = ("UPDATE trades AS t SET ch_asof=?, ch_stop=?, ch_armed=?, ch_close=?, "
               "ch_reason=?, ch_held=?, ch_expire=?, ch_entry_scale=?, ch_basis_entry=?, ch_reference_close=?, "
               f"ch_basis_verified=? WHERE id=? AND status='open' AND atr_n>0 {_NON_WEEKLY}"
               "AND EXISTS (SELECT 1 FROM models WHERE id=t.model_id AND exit_mode='chandelier')")
        args = [asof, levels["stop"], int(levels["armed"]), levels["close"],
                levels["reason"], levels["held"], int(levels["expire"]),
                levels.get("entry_scale", 1.0), levels.get("basis_entry"), levels.get("reference_close"),
                int(levels.get("basis_verified", True)), trade_id]
        if expected is not None:
            sql += f" AND {_CH_ENTRY} IS ?"
            args.append(_chandelier_entry_date(expected))
            for key in ("symbol", "entry_price", "atr_n", "model_id", "batch_basis_key",
                        "ch_asof", "ch_entry_scale", "ch_basis_verified"):
                sql += f" AND {key} IS ?"
                args.append(expected.get(key))
            # 早盘和盘中监控查询都联表带回用户名。取行情期间若已撤权或改变待开板
            # 状态，不再写入并通知旧快照。普通交易记录的非监控计算不受此限制。
            if "username" in expected and "user_id" in expected:
                sql += (" AND t.user_id=? AND t.ch_pending IS ? AND t.ch_pending_day IS ?"
                        " AND EXISTS (SELECT 1 FROM users u WHERE u.id=t.user_id"
                        " AND (u.is_admin=1 OR u.monitor_enabled=1))")
                args.extend((expected["user_id"], expected.get("ch_pending"), expected.get("ch_pending_day")))
        saved = conn.execute(sql, args).rowcount == 1
        if saved:
            _queue_chandelier_close(conn, trade_id, asof)
        conn.commit()
        return saved
    finally:
        conn.close()


def list_positions_missing_risk_prices(user_id=None):
    """授权用户的 open 持仓, 且止盈/保本/止损三者都未设置 (每日提醒用)。

    口径与 list_monitored_positions 完全对齐 (管理员恒开 / monitor_enabled=1):
    未授权用户不进监控, 其持仓也不该出现在推到共用群的提醒里。
    reverse_repo (逆回购) 到期还本付息, 不需要风控价, 排除。
    三者全空 = 界面上的「未设置」; 风控价按 all-or-none 校验, 部分为空不会出现,
    这里仍用 AND 三条件而不是任一为空, 以免把单边填写的异常数据当未设置。
    """
    conn = get_conn()
    try:
        sql = (
            "SELECT t.id, t.user_id, t.symbol, t.name, t.status, t.entry_date, "
            "t.entry_price, t.quantity, t.take_profit, t.stop_loss, t.breakeven, "
            "u.username, u.is_admin, u.monitor_enabled, m.exit_mode "
            "FROM trades t JOIN users u ON u.id = t.user_id "
            "LEFT JOIN models m ON m.id=t.model_id "
            "WHERE t.status='open' "
            "AND t.type != 'reverse_repo' "
            "AND (u.is_admin=1 OR u.monitor_enabled=1) "
            "AND ((t.take_profit IS NULL AND t.breakeven IS NULL AND t.stop_loss IS NULL) "
            f"OR (t.atr_n>0 AND COALESCE(m.exit_mode, '') != 'chandelier')) {_NON_WEEKLY}"
        )
        args = []
        if user_id is not None:
            sql += "AND t.user_id=? "
            args.append(user_id)
        sql += "ORDER BY t.user_id, t.symbol"
        rows = conn.execute(sql, args).fetchall()
        return [{**dict(r), **dict.fromkeys(_RISK_KEYS)} for r in rows]
    finally:
        conn.close()


def list_hold_expire_positions():
    """授权用户的 open 持仓, 且关联模型填了 hold_days。不要求风控价。

    吊灯持仓（填了 N）用 15 日到期，不进这里。模型改成吊灯后、还没填 N 的旧仓仍走这里。
    hold_anchor_date: 单笔用买入日; 批次用最晚一笔买入腿日期。
    """
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT t.id, t.user_id, t.symbol, t.name, t.status, t.entry_date, "
            "t.type, t.entry_price, t.quantity, t.model_id, "
            "m.name AS model_name, m.hold_days, u.username, "
            "CASE WHEN t.type='batch' THEN ("
            "  SELECT MAX(l.date) FROM trade_legs l "
            "  WHERE l.trade_id=t.id AND l.side='buy'"
            ") ELSE t.entry_date END AS hold_anchor_date "
            "FROM trades t "
            "JOIN users u ON u.id = t.user_id "
            "JOIN models m ON m.id = t.model_id "
            "WHERE t.status='open' "
            "AND (u.is_admin=1 OR u.monitor_enabled=1) "
            "AND m.hold_days IS NOT NULL AND m.hold_days > 0 "
            "AND (m.exit_mode IS NULL OR m.exit_mode != 'chandelier' "
            f"     OR t.atr_n IS NULL) {_NON_WEEKLY}"
            "ORDER BY t.user_id, t.symbol"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def record_chandelier_alert(pos, trade_date, alert):
    """持仓输入仍有效时，原子完成提醒去重、记录和跌停待卖状态转换。"""
    if pos.get("ch_entry_date"):
        pos = {**pos, "entry_date": _chandelier_entry_date(pos)}
    kind = alert["alert_type"]
    tid = pos["id"]
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        snapshot = pos.get("_close_snapshot")
        if snapshot is not None and not conn.execute(
            "SELECT 1 FROM chandelier_close_checks WHERE trade_id=? AND day=? AND snapshot=? AND done=0",
            (tid, trade_date, snapshot),
        ).fetchone():
            return False
        row = conn.execute(
            f"SELECT t.symbol, {_CH_ENTRY} AS entry_date, t.entry_price, t.batch_basis_key, "
            "t.atr_n, t.model_id, t.ch_pending, t.ch_pending_day "
            "FROM trades t JOIN models m ON m.id=t.model_id "
            "JOIN users u ON u.id=t.user_id "
            "WHERE t.id=? AND t.user_id=? AND t.status='open' AND m.exit_mode='chandelier' "
            f"AND t.atr_n>0 AND {_CH_ENTRY}<? AND (u.is_admin=1 OR u.monitor_enabled=1) {_NON_WEEKLY}",
            (tid, pos["user_id"], trade_date),
        ).fetchone()
        if row is None or any(row[k] != pos[k] for k in row.keys() if k in pos):
            return False
        if row["ch_pending"] and (kind != "ch_stop" or (row["ch_pending_day"] or "") > trade_date):
            return False
        # 当天盘中止损、最终退出与收回预警三者互斥；两个预警窗口各一次。
        existing = conn.execute(
            "SELECT 1 FROM monitor_alerts WHERE trade_id=? AND ("
            "(trade_date=? AND alert_type IN (?, 'ch_stop', 'ch_close_final', 'ch_close_clear')) OR "
            "(trade_date>? AND alert_type IN ('ch_stop', 'ch_close_final', 'ch_pending'))) LIMIT 1",
            (tid, trade_date, kind, trade_date),
        ).fetchone()
        if existing:
            return False
        if kind == "ch_pending":
            conn.execute("UPDATE trades SET ch_pending=?, ch_pending_day=? WHERE id=?",
                         (alert["pending_reason"], trade_date, tid))
        elif row["ch_pending"]:
            conn.execute("UPDATE trades SET ch_pending=NULL, ch_pending_day=NULL WHERE id=?", (tid,))
        conn.execute(
            "INSERT INTO monitor_alerts(user_id, trade_id, symbol, alert_type, "
            "trade_date, fired_at, price, detail) VALUES(?,?,?,?,?,?,?,?)",
            (pos["user_id"], tid, pos["symbol"], kind, trade_date, _now_iso(),
             alert["price"], alert["detail"]),
        )
        if snapshot is not None:
            conn.execute("UPDATE chandelier_close_checks SET done=1 WHERE trade_id=? AND day=?",
                         (tid, trade_date))
        conn.commit()
        return True
    finally:
        conn.close()


def insert_monitor_alert(user_id, trade_id, symbol, alert_type, trade_date,
                         price=None, detail=None):
    """写入一条监控告警。若扫描期间改绑周频，返回 False 并阻止推送。"""
    now = _now_iso()
    conn = get_conn()
    try:
        if trade_id is not None:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute(
                "SELECT 1 FROM trades t JOIN weekly_accounts w "
                "ON w.user_id=t.user_id AND w.model_id=t.model_id WHERE t.id=? AND t.user_id=?",
                (trade_id, user_id),
            ).fetchone():
                return False
        cur = conn.execute(
            "INSERT INTO monitor_alerts(user_id, trade_id, symbol, alert_type, "
            "trade_date, fired_at, price, detail) VALUES(?,?,?,?,?,?,?,?)",
            (user_id, trade_id, symbol, alert_type, trade_date, now, price, detail),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def prune_monitor_alerts(retention_days=None):
    """删除超过保留期的监控告警 (表 append-only, 防止多年累积膨胀)。

    fired_at 为北京墙钟 ISO 字符串 (秒精度), 字典序即时间序。返回删除行数。
    """
    days = MONITOR_ALERT_RETENTION_DAYS if retention_days is None else int(retention_days)
    cutoff = (_now() - timedelta(days=days)).isoformat(timespec="seconds")
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM monitor_alerts WHERE fired_at < ?", (cutoff,))
        conn.execute("DELETE FROM chandelier_close_checks WHERE done=1 AND day<?", (cutoff[:10],))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def last_monitor_alert(user_id, symbol, alert_type, trade_id=None):
    """最近一条同用户同标的同类型告警, 无则 None。trade_id 非空时再按持仓行过滤。"""
    conn = get_conn()
    try:
        sql = (
            "SELECT id, trade_id, trade_date, fired_at, price, detail "
            "FROM monitor_alerts "
            "WHERE user_id=? AND symbol=? AND alert_type=?"
        )
        args = [user_id, symbol, alert_type]
        if trade_id is not None:
            sql += " AND trade_id=?"
            args.append(trade_id)
        sql += " ORDER BY fired_at DESC, id DESC LIMIT 1"
        row = conn.execute(sql, args).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def list_monitor_alerts(user_id, limit=20):
    """当前用户最近 limit 条告警 (新→旧)。"""
    limit = _clamp_int(limit, 1, 200, 20)
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, trade_id, symbol, alert_type, trade_date, fired_at, price, detail "
            "FROM monitor_alerts a WHERE a.user_id=? "
            "AND (a.alert_type <> 'risk_missing' OR NOT EXISTS ("
            "SELECT 1 FROM trades t JOIN weekly_accounts w "
            "ON w.user_id=t.user_id AND w.model_id=t.model_id "
            "WHERE t.id=a.trade_id AND t.user_id=a.user_id)) "
            "ORDER BY fired_at DESC, id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()



# ── 选股任务 (排队 + 历史) ──
SCREENER_RUN_KEEP = 10            # 每用户保留的已结束任务数 (页面显示最近 3 条)
SCREENER_ACTIVE = ("queued", "running")
_SCREENER_JSON = {"conditions", "results"}


# 摘要查询显式列出的列: 不含 results (单条最多数千行 JSON, 轮询每次解析它是主要开销)
_SCREENER_SUMMARY_COLS = (
    "id, user_id, status, mode, conditions, universe, count_limit, price_mode, "
    "progress, total, truncated, n_results, data_version, cache_key, error, "
    "queued_at, started_at, done_at")


def _screener_json(obj):
    """扫描表的缺失数值以 JSON null 存储，浏览器可直接解析。"""
    def finite(value):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if isinstance(value, list):
            return [finite(v) for v in value]
        if isinstance(value, dict):
            return {k: finite(v) for k, v in value.items()}
        return value
    return json.dumps(finite(obj), ensure_ascii=False, allow_nan=False)


def _screener_run_row(row, parse_results=True):
    """行 → dict, 解析 JSON 字段 (脏数据退化为空, 不抛)。

    parse_results=False 用于摘要 (status/队列轮询): 不带 results 列, 也不解析它。
    """
    d = dict(row)
    keys = _SCREENER_JSON if parse_results else ("conditions",)
    for k in keys:
        raw = d.get(k)
        if raw is None:
            d[k] = [] if k == "conditions" else None
            continue
        try:
            d[k] = json.loads(raw, parse_constant=lambda _: None)
        except (TypeError, ValueError):
            d[k] = [] if k == "conditions" else None
    if d.get("conditions") is None:
        d["conditions"] = []
    return d


def create_screener_run(user_id, conditions, *, mode="and", universe="stock+etf",
                        count_limit=None, price_mode="close", status="queued",
                        results=None, data_version=None, cache_key=None,
                        progress=0, total=0, error=None, truncated=0):
    """原子提交。已有活动任务返回 None，成功返回新任务 ID。"""
    now = _now_iso()
    finished = status not in SCREENER_ACTIVE
    conditions_json = _screener_json(conditions or [])
    results_json = None if results is None else _screener_json(results)
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        active = conn.execute("SELECT 1 FROM screener_runs WHERE user_id=? "
                              "AND status IN ('queued','running') LIMIT 1", (user_id,)).fetchone()
        if active:
            return None
        cur = conn.execute(
            "INSERT INTO screener_runs(user_id, status, mode, conditions, universe, "
            "count_limit, price_mode, progress, total, truncated, n_results, results, "
            "data_version, cache_key, error, queued_at, started_at, done_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (user_id, status, mode, conditions_json,
             universe, count_limit, price_mode, progress, total, int(bool(truncated)),
             None if results is None else len(results),
             results_json,
             data_version, cache_key, error, now,
             now if status == "running" else None,
             now if finished else None))
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def get_screener_run(run_id):
    """单条任务 (含 username: 推送文案与管理员视图都要显示是谁的任务)。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT r.*, u.username FROM screener_runs r JOIN users u ON u.id=r.user_id "
            "WHERE r.id=?", (run_id,)).fetchone()
        return _screener_run_row(row) if row else None
    finally:
        conn.close()


def active_screener_run(user_id=None):
    """最早的 queued/running 任务 (user_id 为空 = 全局队列头), 无则 None。

    只取摘要列: 认领/轮询不需要结果 JSON。
    """
    conn = get_conn()
    try:
        sql = (f"SELECT {_SCREENER_SUMMARY_COLS} FROM screener_runs "
               "WHERE status IN ('queued','running') ")
        args = []
        if user_id is not None:
            sql += "AND user_id=? "
            args.append(user_id)
        sql += "ORDER BY id LIMIT 1"
        row = conn.execute(sql, args).fetchone()
        return _screener_run_row(row, parse_results=False) if row else None
    finally:
        conn.close()


def list_screener_runs(user_id, limit=3, include_active=False):
    """该用户最近的任务 (新→旧)。默认只含已结束的 (历史), 界面上限 3 条。

    只取摘要列: 历史列表只展示条数, 详情走 get_screener_run。
    """
    limit = _clamp_int(limit, 1, 50, 3)
    conn = get_conn()
    try:
        sql = f"SELECT {_SCREENER_SUMMARY_COLS} FROM screener_runs WHERE user_id=?"
        if not include_active:
            sql += " AND status NOT IN ('queued','running')"
        sql += " ORDER BY id DESC LIMIT ?"
        rows = conn.execute(sql, (user_id, limit)).fetchall()
        return [_screener_run_row(r, parse_results=False) for r in rows]
    finally:
        conn.close()


def claim_screener_run(run_id):
    """queued → running (原子, 并发只有一个 worker 能抢到)。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "UPDATE screener_runs SET status='running', started_at=?, progress=0, error=NULL "
            "WHERE id=? AND status='queued'", (_now_iso(), run_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def update_screener_run(run_id, **fields):
    """更新白名单字段; JSON 字段自动序列化。返回是否改到行。

    写 results 时同步写 n_results: 摘要查询只读这个数, 不再解析 JSON。
    """
    allowed = {"status", "progress", "total", "results", "error", "done_at",
               "started_at", "data_version", "cache_key", "mode", "conditions",
               "universe", "count_limit", "price_mode", "truncated", "n_results"}
    sets, args = [], []
    if "results" in fields and "n_results" not in fields:
        fields["n_results"] = None if fields["results"] is None else len(fields["results"])
    for k, v in fields.items():
        if k not in allowed:
            continue
        if k in _SCREENER_JSON and v is not None:
            v = _screener_json(v)
        if k == "status" and v in ("done", "error"):
            sets.append("status=CASE WHEN stop_requested=1 THEN 'stopped' ELSE ? END")
        else:
            sets.append(f"{k}=?")
        args.append(v)
    if not sets:
        return False
    args.append(run_id)
    conn = get_conn()
    try:
        cur = conn.execute(f"UPDATE screener_runs SET {', '.join(sets)} WHERE id=?", args)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def stop_screener_run(run_id):
    """停止任务。返回值:

    'cancelled'  排队中 → 已直接置 stopped (无需 worker 介入)
    'stopping'   运行中 → 取消请求已入库，由持有任务的 worker 收尾
    'done'/'stopped'/'error'  已结束的现状 (调用方提示「任务已结束」)
    None         任务不存在
    """
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT status FROM screener_runs WHERE id=?", (run_id,)).fetchone()
        if row is None:
            return None
        status = row["status"]
        if status == "queued":
            conn.execute("UPDATE screener_runs SET status='stopped', done_at=? "
                         "WHERE id=? AND status='queued'", (_now_iso(), run_id))
            conn.commit()
            return "cancelled"
        if status == "running":
            conn.execute("UPDATE screener_runs SET stop_requested=1 WHERE id=?", (run_id,))
            conn.commit()
            return "stopping"
        return status
    finally:
        conn.close()


def screener_stop_requested(run_id):
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT stop_requested FROM screener_runs WHERE id=?", (run_id,)).fetchone()
        return bool(row and row[0])


def prune_screener_runs(user_id, keep=SCREENER_RUN_KEEP):
    """每用户只保留最近 keep 条已结束任务 (排队/运行中的不动)。返回删除行数。"""
    conn = get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM screener_runs WHERE user_id=? "
            "AND status NOT IN ('queued','running') AND id NOT IN ("
            "  SELECT id FROM screener_runs WHERE user_id=? "
            "  AND status NOT IN ('queued','running') ORDER BY id DESC LIMIT ?)",
            (user_id, user_id, _clamp_int(keep, 1, 200, SCREENER_RUN_KEEP)))
        conn.commit()
        return cur.rowcount
    finally:
        conn.close()


def screener_queue_position(run_id):
    """该任务前面还有几个排队任务 (不含自己); 非排队返回 0。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM screener_runs WHERE status='queued' AND id<?",
            (run_id,)).fetchone()
        return int(row["n"]) if row else 0
    finally:
        conn.close()


def find_screener_run_by_cache(cache_key, exclude_id=None):
    """同 cache_key 且已完成的最近一条任务 (跨用户: 结果只由条件+数据版本决定)。

    用于「当日收盘后同样条件不再扫」——命中即复用其结果, 只落一条新的完成记录。
    """
    if not cache_key:
        return None
    conn = get_conn()
    try:
        sql = ("SELECT * FROM screener_runs WHERE cache_key=? AND status='done' ")
        args = [cache_key]
        if exclude_id is not None:
            sql += "AND id != ? "
            args.append(int(exclude_id))
        sql += "ORDER BY id DESC LIMIT 1"
        row = conn.execute(sql, args).fetchone()
        return _screener_run_row(row) if row else None
    finally:
        conn.close()


def list_screener_queue(limit=50):
    """管理员: 全部排队/运行中的任务 (含用户名, 按入队顺序)。

    只取摘要列: 管理页 5 秒刷新一次, 不该每次解析全部结果 JSON。
    """
    limit = _clamp_int(limit, 1, 500, 50)
    conn = get_conn()
    try:
        rows = conn.execute(
            f"SELECT r.id, r.user_id, r.status, r.mode, r.conditions, r.universe, "
            "r.count_limit, r.price_mode, r.progress, r.total, r.truncated, r.n_results, "
            "r.data_version, r.cache_key, r.error, r.queued_at, r.started_at, r.done_at, "
            "u.username FROM screener_runs r JOIN users u ON u.id=r.user_id "
            "WHERE r.status IN ('queued','running') ORDER BY r.id LIMIT ?",
            (limit,)).fetchall()
        return [_screener_run_row(r, parse_results=False) for r in rows]
    finally:
        conn.close()


def list_recent_screener_runs(limit=20):
    """管理员: 全部用户最近结束的任务 (新→旧)。只取摘要列, 命中数用 n_results。"""
    limit = _clamp_int(limit, 1, 200, 20)
    conn = get_conn()
    try:
        rows = conn.execute(
            f"SELECT r.id, r.user_id, r.status, r.mode, r.conditions, r.universe, "
            "r.count_limit, r.price_mode, r.progress, r.total, r.truncated, r.n_results, "
            "r.data_version, r.cache_key, r.error, r.queued_at, r.started_at, r.done_at, "
            "u.username FROM screener_runs r JOIN users u ON u.id=r.user_id "
            "WHERE r.status NOT IN ('queued','running') ORDER BY r.id DESC LIMIT ?",
            (limit,)).fetchall()
        return [_screener_run_row(r, parse_results=False) for r in rows]
    finally:
        conn.close()


# ── 图表画线 (主面板画线模式, 按 用户+代码+周期 整体同步) ──

CHART_DRAWINGS_MAX = 500          # 单 (symbol, period) 画线数量上限
_CHART_DRAWINGS_BYTES = 512 * 1024  # JSON 大小上限，自动框标题按一位段号计
DRAWING_DRILL_PERIODS = {"1M": "1w", "1w": "1d", "1d": "30m", "30m": "5m", "5m": "1m"}
DRAWING_PARENT_PERIODS = {child: parent for parent, child in DRAWING_DRILL_PERIODS.items()}
CHAN_EXTRA_STEPS = {"60m": "30m", "15m": "5m"}
CHAN_DRILL_PERIODS = {**DRAWING_DRILL_PERIODS, **CHAN_EXTRA_STEPS}
_DRILL_LABELS = {"1M": "月K", "1w": "周K", "1d": "日K", "60m": "60 分钟", "30m": "30 分钟",
                 "15m": "15 分钟", "5m": "5 分钟"}


class DrawingConflict(ValueError):
    """画线版本过期，或请求所指的父线段已消失。"""


def chan_preferences(user_id, *, preferences=None, revision=None):
    """账号全局外观独立版本化，改动不需要重写其他标的或周期的历史快照。"""
    with closing(get_conn()) as conn:
        if preferences is not None:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT preferences, revision FROM chan_preferences WHERE user_id=?", (user_id,)
        ).fetchone()
        current = row["revision"] if row else 0
        values = json.loads(row["preferences"]) if row else {}
        if preferences is None or preferences == values:
            return {"preferences": values, "revision": current}
        if revision != current:
            raise DrawingConflict("缠论配置已在其他页面更新")
        conn.execute(
            """INSERT INTO chan_preferences(user_id, preferences, revision) VALUES (?, ?, ?)
               ON CONFLICT(user_id) DO UPDATE SET
                   preferences=excluded.preferences, revision=excluded.revision""",
            (user_id, json.dumps(preferences, separators=(",", ":"), sort_keys=True), current + 1),
        )
        conn.commit()
        return {"preferences": preferences, "revision": current + 1}


def chan_line_snapshot(user_id, symbol, period, *, lines=None, revision=None):
    """返回 (整组缠论折线, 版本)。提交时同一事务切换跟踪线并冻结上一条。"""
    key = (user_id, symbol, period)
    payload = None
    if lines is not None:
        payload = json.dumps(lines, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        if len(payload.encode("utf-8")) > 950_000:
            raise ValueError("缠论折线超过存储容量")
    with closing(get_conn()) as conn:
        if payload is not None:
            conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT lines, revision FROM chan_lines WHERE user_id=? AND symbol=? AND period=?", key
        ).fetchone()
        current = row["revision"] if row else 0
        if payload is None:
            return (json.loads(row["lines"]) if row else []), current
        if row and payload == row["lines"]:
            return lines, current  # 网络中断后重发相同版本的完整提交
        if current != revision:
            raise DrawingConflict("缠论折线已在其他页面更新")
        conn.execute(
            """INSERT INTO chan_lines(user_id, symbol, period, lines, revision)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id, symbol, period) DO UPDATE SET
                    lines=excluded.lines, revision=excluded.revision""",
            (*key, payload, current + 1),
        )
        conn.commit()
        return lines, current + 1


def _read_drawings(conn, scope):
    row = conn.execute(
        "SELECT drawings, revision, version_required FROM chart_drawings WHERE user_id=? AND symbol=? AND period=?",
        scope,
    ).fetchone()
    if not row:
        return [], 0, False
    try:
        data = json.loads(row["drawings"])
    except (TypeError, json.JSONDecodeError):
        data = []
    return (data if isinstance(data, list) else []), row["revision"], bool(row["version_required"])


def get_chart_drawing_snapshot(user_id, symbol, period):
    conn = get_conn()
    try:
        drawings, revision, _ = _read_drawings(conn, (user_id, symbol, period))
        return drawings, revision
    finally:
        conn.close()


def get_chart_drawings(user_id, symbol, period):
    return get_chart_drawing_snapshot(user_id, symbol, period)[0]


def get_chart_drawing_view(user_id, symbol, period):
    scope = (user_id, symbol, period)
    with closing(get_conn()) as conn:
        conn.execute("BEGIN")
        drawings, revision, _ = _read_drawings(conn, scope)
        sources = _drawing_sources(conn, scope, drawings)
        return drawings, revision, sorted(sources)


def _drawing_payload(drawings, *, conn=None, scope=None, title_keys=None):
    if not isinstance(drawings, list) or any(not isinstance(d, dict) for d in drawings):
        raise ValueError("drawings 必须为对象数组")
    if len(drawings) > CHART_DRAWINGS_MAX:
        raise ValueError(f"画线数量超过上限 {CHART_DRAWINGS_MAX}")
    payload = json.dumps(drawings, ensure_ascii=False, separators=(",", ":"))
    excess = len(payload.encode("utf-8")) - _CHART_DRAWINGS_BYTES
    if excess > 0 and (conn is None or excess > _drill_title_growth(conn, scope, drawings, title_keys)):
        raise ValueError("画线数据过大")
    return payload


def _write_drawings(conn, scope, drawings, version_required, *, title_keys=None):
    payload = _drawing_payload(drawings, conn=conn, scope=scope, title_keys=title_keys)
    # 空列表也保留版本，防止延迟写入复活已经删除的画线。
    row = conn.execute(
        """INSERT INTO chart_drawings (user_id, symbol, period, drawings, updated_at, revision, version_required)
           VALUES (?, ?, ?, ?, ?, 1, ?)
           ON CONFLICT(user_id, symbol, period) DO UPDATE SET drawings=excluded.drawings,
               updated_at=excluded.updated_at, revision=chart_drawings.revision + 1,
               version_required=MAX(chart_drawings.version_required, excluded.version_required)
           RETURNING revision""",
        (*scope, payload, _now_iso(), version_required),
    ).fetchone()
    return row["revision"]


def _drawing_ids(drawings):
    return {d["id"]: d for d in drawings if isinstance(d, dict) and isinstance(d.get("id"), str)}


def _poly_segments(drawings):
    segments = {}
    for drawing_id, drawing in _drawing_ids(drawings).items():
        points = drawing.get("points")
        if drawing.get("type") != "poly" or not isinstance(points, list):
            continue
        for index, (a, b) in enumerate(zip(points, points[1:])):
            if isinstance(a, dict) and isinstance(b, dict):
                start = a.get("nodeId") or f"legacy-{index}"
                end = b.get("nodeId") or f"legacy-{index + 1}"
                if isinstance(start, str) and isinstance(end, str):
                    segments[drawing_id, start, end] = (a, b)
    return segments


def _poly_segment_numbers(segments, period):
    """与 drawings.js 的 polySegmentsInTimeOrder 一致，按每条折线的时间顺序编号。"""
    def time_key(point):
        stamp = point.get("t")
        if not isinstance(stamp, str) or not stamp:
            # 无日期的预测点按相对于最新一根 K 线的偏移排序。
            off = point.get("off")
            return (1, "", off if type(off) in (int, float) else 0)
        if period == "1M":
            stamp = stamp[:7]
        elif period == "1w":
            try:
                day = date.fromisoformat(stamp[:10])
                stamp = (day - timedelta(days=day.weekday())).isoformat()
            except ValueError:
                pass
        fraction = point.get("subBar")
        return (0, stamp, fraction if type(fraction) in (int, float) and 0 < fraction < 1 else 0)

    by_line = {}
    for key, (a, b) in segments.items():
        bounds = sorted((time_key(a), time_key(b)))
        by_line.setdefault(key[0], []).append((bounds, key))
    # 稳定排序，起止时间都相同时保留原折线的连接顺序。
    return {key: rank for line in by_line.values()
            for rank, (_, key) in enumerate(sorted(line, key=lambda item: item[0]), 1)}


def _legacy_segment_key(segment):
    a, b = segment
    key = [a.get("t"), a.get("p"), b.get("t"), b.get("p")]
    if a.get("subBar") or b.get("subBar"):
        key += [a.get("subBar") or 0, b.get("subBar") or 0]
    return key


def _link_key(link):
    return link["parent_id"], link["start_id"], link["end_id"]


def _parent_links(conn, scope):
    return conn.execute(
        "SELECT rowid, * FROM chart_drawing_links WHERE user_id=? AND symbol=? AND parent_period=?", scope,
    ).fetchall()


def _child_links(conn, scope):
    return conn.execute(
        "SELECT rowid, * FROM chart_drawing_links WHERE user_id=? AND symbol=? AND child_period=?", scope,
    ).fetchall()


def _legacy_links(segments, children, linked_ids):
    """旧框的端点可能已挪动，以保存的来源标识回接唯一线段。"""
    for rectangle in _drawing_ids(children).values():
        drawing_id = rectangle.get("sourceDrawingId")
        stored_key = rectangle.get("sourceSegmentKey")
        if (rectangle.get("type") != "rect" or not rectangle.get("coverBars")
                or not isinstance(stored_key, str) or rectangle["id"] in linked_ids):
            continue
        try:
            anchors = json.loads(stored_key)
        except ValueError:
            continue
        matches = [key for key, segment in segments.items()
                   if key[0] == drawing_id and _legacy_segment_key(segment) == anchors]
        if len(matches) == 1:
            yield matches[0], rectangle


def _add_drawing_link(conn, scope, key, child_period, child_id, automatic, primary):
    conn.execute(
        """INSERT INTO chart_drawing_links
           (user_id, symbol, parent_period, parent_id, start_id, end_id, child_period, child_id, automatic, primary_link)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(user_id, symbol, parent_period, parent_id, start_id, end_id) DO UPDATE SET
               child_id=excluded.child_id, automatic=excluded.automatic, primary_link=excluded.primary_link,
               active=1, parked=NULL""",
        (*scope, *key, child_period, child_id, automatic, primary),
    )
    conn.executemany(
        "UPDATE chart_drawings SET version_required=1 WHERE user_id=? AND symbol=? AND period=?",
        (scope, (*scope[:2], child_period)),
    )


def _migrate_parent_links(conn, scope, child_scope, segments, children):
    existing = {_link_key(link) for link in _parent_links(conn, scope)}
    linked_ids = {link["child_id"] for link in _child_links(conn, child_scope)}
    migrated = False
    for key, rectangle in _legacy_links(segments, children, linked_ids):
        if key not in existing:
            _add_drawing_link(conn, scope, key, child_scope[2], rectangle["id"], True, True)
            existing.add(key)
            migrated = True
    return migrated


def _primary_segment_keys(links, segments, children):
    """标题归属于生成矩形的原始线段。保留停用的主关联，其他同区间线段不能接管。"""
    keys = {link["child_id"]: _link_key(link) for link in links
            if link["automatic"] and link["primary_link"]}
    linked_ids = {link["child_id"] for link in links}
    bound_keys = {_link_key(link) for link in links}
    for key, rectangle in _legacy_links(segments, children, linked_ids):
        if key not in bound_keys:
            keys[rectangle["id"]] = key
    return keys


def _drill_title_number(prefix, text):
    if not isinstance(text, str):
        return None
    base = text[1:-3] if text.startswith("原") and text.endswith("不存在") else text
    # 512 KiB 以内的父折线至多六位段号，不把任意长的数字串当作系统标题。
    match = re.fullmatch(rf"{prefix}([1-9][0-9]{{0,5}}) 段", base)
    return match[1] if match else None


def _drill_title_growth(conn, scope, children, keys):
    """仅在超限时核算系统生成的标题增量，手画框和用户文字仍按完整字节数计。"""
    period = DRAWING_PARENT_PERIODS.get(scope[2])
    if not period:
        return 0
    requested = _drawing_ids(children)
    current = None
    if keys is None:
        # 子周期 PUT 必须和库中原框的当前展示标题一致，不能信任请求自带的来源、段号。
        # 父周期级联和下钻写入已在本事务中按主关联生成标题，直接使用它们的 keys。
        stored, _, _ = _read_drawings(conn, scope)
        parents, _, _ = _read_drawings(conn, (*scope[:2], period))
        segments = _poly_segments(parents)
        keys = _primary_segment_keys(_child_links(conn, scope), segments, stored)
        current = _drawing_ids(stored)
        # 撤销手动删框时，只有原主关联还在。按父段重算恢复框的标题，不能改写用户请求。
        for child_id, rect in requested.items():
            if child_id in keys and child_id not in current:
                current[child_id] = rect.copy()
        _refresh_drill_titles(period, current.values(), keys, _poly_segment_numbers(segments, period))
    prefix = _DRILL_LABELS[period] + " 第 "
    base_bytes = len(f"{prefix}1 段".encode("utf-8"))
    growth = 0
    for child_id, rect in requested.items():
        text = rect.get("text")
        if child_id not in keys or rect.get("type") != "rect" or not _drill_title_number(prefix, text):
            continue
        if current is not None and (current[child_id].get("text") != text or not rect.get("coverBars")
                                    or rect.get("sourceDrawingId") != keys[child_id][0]):
            continue
        growth += len(text.encode("utf-8")) - base_bytes
    return growth


def _refresh_drill_titles(period, children, keys, numbers, previous=None):
    """只改系统生成的标题，保留手调过的范围、样式和自定义文字。"""
    changed = False
    prefix = _DRILL_LABELS[period] + " 第 "
    for child_id, rectangle in _drawing_ids(children).items():
        key = keys.get(child_id)
        text = rectangle.get("text")
        if not key or rectangle.get("type") != "rect":
            continue
        last = _drill_title_number(prefix, text)
        if not last:
            continue
        number = numbers.get(key)
        if number is None:
            if previous:
                last = previous.get(key, last)
            title = f"原{prefix}{last} 段不存在"
        else:
            title = f"{prefix}{number} 段"
        if text != title:
            rectangle["text"] = title
            changed = True
    return changed


def _sync_parent_links(conn, scope, child_scope, before, after, *, unversioned=False):
    children, _, _ = _read_drawings(conn, child_scope)
    old_segments = _poly_segments(before)
    migrated = _migrate_parent_links(conn, scope, child_scope, old_segments, children)
    if migrated and unversioned:
        # 旧页面按数组位置识别节点，首端续画会让旧关联指向另一段。
        raise DrawingConflict("旧画线需要重新加载后才能保存关联")
    links = _parent_links(conn, scope)
    if not links:
        return
    live_segments = _poly_segments(after)
    restored = {}
    for link in links:
        active = _link_key(link) in live_segments
        if active != bool(link["active"]):
            conn.execute("UPDATE chart_drawing_links SET active=? WHERE rowid=?", (active, link["rowid"]))
            # 只有旧版曾级联删除的框才有快照。用户主动删除的框不能因父段恢复而复活。
            if active and link["parked"]:
                restored[link["child_id"]] = json.loads(link["parked"])
    if restored:
        present = _drawing_ids(children)
        for child_id, (index, rectangle) in sorted(restored.items(), key=lambda item: item[1][0]):
            if child_id not in present:
                children.insert(index, rectangle)
            conn.execute(
                "UPDATE chart_drawing_links SET parked=NULL WHERE user_id=? AND symbol=? AND child_period=? AND child_id=?",
                (*child_scope, child_id),
            )

    # 首端续画、拖动、加点也会使仍然有效的线段重新编号。
    keys = _primary_segment_keys(links, live_segments, children)
    numbers = _poly_segment_numbers(live_segments, scope[2])
    previous = (_poly_segment_numbers(old_segments, scope[2])
                if any(key not in numbers and key in old_segments for key in keys.values()) else None)
    if _refresh_drill_titles(scope[2], children, keys, numbers, previous) or restored:
        _write_drawings(conn, child_scope, children, True, title_keys=keys)


def update_chart_drawings(user_id, symbol, period, drawings, revision=None, *, check_revision=True):
    scope = (user_id, symbol, period)
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        before, current_revision, version_required = _read_drawings(conn, scope)
        stale = revision != current_revision if revision is not None else version_required
        if check_revision and stale:
            if revision is not None and drawings == before:
                return current_revision
            raise DrawingConflict("画线已在其他页面更新，请重新加载")
        new_revision = _write_drawings(conn, scope, drawings, revision is not None)
        child_period = DRAWING_DRILL_PERIODS.get(period)
        if child_period:
            _sync_parent_links(conn, scope, (user_id, symbol, child_period), before, drawings,
                               unversioned=check_revision and revision is None)
        conn.commit()
    finally:
        conn.close()
    _drop_line_monitor_cache(user_id, symbol, period)
    return new_revision


def save_chart_drawings(user_id, symbol, period, drawings):
    update_chart_drawings(user_id, symbol, period, drawings, check_revision=False)
    return len(drawings)


def _drop_line_monitor_cache(user_id, symbol, period):
    """画线变了就让监控线程的 60s 快照失效。monitor 反向 import trades, 这里惰性引。"""
    try:
        import monitor
        monitor.invalidate_line_monitors(user_id, symbol, period)
    except Exception:
        pass


def delete_chart_drawings(user_id, symbol, period):
    drawings, revision = get_chart_drawing_snapshot(user_id, symbol, period)
    update_chart_drawings(user_id, symbol, period, [], check_revision=False)
    return bool(drawings or revision)


def _drill_state(conn, scope, key, revision, *, migrate=False):
    parents, current_revision, _ = _read_drawings(conn, scope)
    if revision != current_revision:
        raise DrawingConflict("父周期画线已更新，请重新加载")
    segments = _poly_segments(parents)
    if key not in segments:
        raise DrawingConflict("父线段已不存在，请重新加载")
    child_scope = (*scope[:2], DRAWING_DRILL_PERIODS[scope[2]])
    children, _, _ = _read_drawings(conn, child_scope)
    if migrate:
        _migrate_parent_links(conn, scope, child_scope, segments, children)
    links = _child_links(conn, child_scope)
    keys = _primary_segment_keys(links, segments, children)
    link = next((link for link in links if link["active"] and _link_key(link) == key), None)
    child_id = link["child_id"] if link else next((cid for cid, source in keys.items() if source == key), None)
    # 手动删除后保留原引用。撤销恢复同一矩形 ID 时，关联随即恢复。
    rectangle = _drawing_ids(children).get(child_id)
    if rectangle and rectangle.get("type") != "rect":
        rectangle = None
    return child_scope, children, rectangle, segments, keys


def get_drawing_drill(user_id, symbol, source_period, key, revision):
    with closing(get_conn()) as conn:
        conn.execute("BEGIN")
        _, _, rectangle, segments, keys = _drill_state(conn, (user_id, symbol, source_period), key, revision)
        if rectangle:
            _refresh_drill_titles(source_period, [rectangle], keys, _poly_segment_numbers(segments, source_period))
        return rectangle


def _drawing_sources(conn, scope, drawings):
    parent_period = DRAWING_PARENT_PERIODS.get(scope[2])
    rectangles = {key: drawing for key, drawing in _drawing_ids(drawings).items()
                  if drawing.get("type") == "rect" and drawing.get("coverBars") and drawing.get("sourceDrawingId")}
    if not parent_period or not rectangles:
        return {}
    parent_scope = (*scope[:2], parent_period)
    parents, revision, _ = _read_drawings(conn, parent_scope)
    segments = _poly_segments(parents)
    links = _parent_links(conn, parent_scope)
    keys = _primary_segment_keys(links, segments, rectangles.values())
    # 旧版在再次下钻前可能仍存着续画前的段号。读取时校正视图，不写库或推进版本。
    _refresh_drill_titles(parent_period, rectangles.values(), keys, _poly_segment_numbers(segments, parent_period))
    return {child_id: {"period": parent_period, "revision": revision, "drawing_id": key[0],
                       "start_id": key[1], "end_id": key[2], "points": segments[key]}
            for child_id, key in keys.items() if child_id in rectangles and key in segments}


def get_drawing_source(user_id, symbol, child_period, rectangle_id):
    scope = (user_id, symbol, child_period)
    with closing(get_conn()) as conn:
        conn.execute("BEGIN")
        children, _, _ = _read_drawings(conn, scope)
        rectangle = _drawing_ids(children).get(rectangle_id)
        return _drawing_sources(conn, scope, [rectangle]).get(rectangle_id)


def _drill_window(dates, period):
    if all(isinstance(stamp, str) and stamp for stamp in dates):
        if period == "1w":
            try:
                days = [date.fromisoformat(stamp) for stamp in dates]
            except ValueError:
                return None
            dates = [(day - timedelta(days=day.weekday())).isoformat() for day in days]
        return sorted(dates)
    return None


def _rect_window(drawing, period):
    points = drawing.get("points")
    if drawing.get("type") != "rect" or not isinstance(points, list) or len(points) < 2:
        return None
    return _drill_window([point.get("t") if isinstance(point, dict) else None for point in points[:2]], period)


def _new_drill_rectangle(first, last, high, low, direction, title, **origin):
    return {
        "id": "d" + secrets.token_hex(12), "type": "rect", "rectKind": "normal", "coverBars": True,
        "points": [{"t": first, "p": high}, {"t": last, "p": low}],
        "text": title, **origin,
        "style": {"color": "#f56c6c" if direction > 0 else "#67c23a", "width": 2},
        "createdAt": int(datetime.now().timestamp() * 1000),
    }


def save_chan_drill(user_id, symbol, source, revision, line_id, kind, number, start, end,
                    first, last, high, low, direction):
    """原子校验缠论来源并向子周期普通画线追加框，不覆盖其他页面的新标注。"""
    target = CHAN_DRILL_PERIODS[source]
    child_scope = (user_id, symbol, target)
    # 笔号会因起点调整而改变。按来源线与端点时段认回用户移动过的框。
    anchors = _drill_window([start, end], source)
    if source == "1M":
        anchors = [start[:7], end[:7]]
    key = json.dumps([source, line_id, kind, *anchors], separators=(",", ":"))
    with closing(get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute(
            "SELECT lines, revision FROM chan_lines WHERE user_id=? AND symbol=? AND period=?",
            (user_id, symbol, source),
        ).fetchone()
        if not row or row["revision"] != revision or not any(
                line["id"] == line_id and not line.get("hidden") for line in json.loads(row["lines"])):
            raise DrawingConflict("缠论来源已变化，请重新加载后再下钻")
        children, _, _ = _read_drawings(conn, child_scope)
        rectangles = [d for d in _drawing_ids(children).values() if d.get("type") == "rect"]
        rect = next((d for d in rectangles if d.get("chanSourceKey") == key), None)
        prefix = f"{_DRILL_LABELS[source]} 缠论第 "
        unit = "笔" if kind == "pen" else "线段"
        title = f"{prefix}{number} {unit}"
        if rect is not None:
            previous = rect.get("text")
            if (isinstance(previous, str) and previous != title
                    and re.fullmatch(re.escape(prefix) + r"[1-9][0-9]* " + unit, previous)):
                rect["text"] = title
                _write_drawings(conn, child_scope, children, True)
                conn.commit()
            return rect, False
        # 同区间已有标注时沿用，不接管其样式、标题或普通折线的回跳关联。
        window = _drill_window([first, last], target)
        rect = next((d for d in rectangles if _rect_window(d, target) == window), None)
        if rect is not None:
            return rect, False
        rect = _new_drill_rectangle(first, last, high, low, direction, title, chanSourceKey=key)
        children.append(rect)
        _write_drawings(conn, child_scope, children, True)
        conn.commit()
        return rect, True


def save_drawing_drill(user_id, symbol, source_period, key, revision, first, last, high, low, direction, existing_id,
                       *, segment_number):
    scope = (user_id, symbol, source_period)
    with closing(get_conn()) as conn:
        conn.execute("BEGIN IMMEDIATE")
        child_scope, children, rectangle, segments, keys = _drill_state(conn, scope, key, revision, migrate=True)
        if existing_id and (not rectangle or rectangle["id"] != existing_id):
            raise DrawingConflict("子周期矩形已更新，请重新下钻")
        numbers = _poly_segment_numbers(segments, source_period)
        changed = _refresh_drill_titles(source_period, children, keys, numbers)
        created = False
        if rectangle is None:
            child_period = child_scope[2]
            window = _drill_window([first, last], child_period)
            # 保留原段已消失的自动框，不能按时间范围把它配给新线段。
            rectangle = next((d for d in _drawing_ids(children).values()
                              if window is not None and _rect_window(d, child_period) == window
                              and (not (d.get("coverBars") and d.get("sourceDrawingId"))
                                   or keys.get(d["id"]) in segments)), None)
            if rectangle is None and direction:
                # 保留旧客户端的 segment_number 参数，最终段号以本事务中的父折线为准。
                title = f"{_DRILL_LABELS[source_period]} 第 {numbers[key]} 段"
                rectangle = _new_drill_rectangle(
                    first, last, high, low, direction, title, sourceDrawingId=key[0],
                    sourceSegmentKey=json.dumps(_legacy_segment_key(segments[key]), separators=(",", ":")),
                )
                children.append(rectangle)
                keys[rectangle["id"]] = key
                created = changed = True
            if rectangle:
                automatic = rectangle["id"] in keys
                _add_drawing_link(conn, scope, key, child_period, rectangle["id"], automatic, created)
        if changed:
            _write_drawings(conn, child_scope, children, True, title_keys=keys)
        conn.commit()
        return rectangle, created


# ── 趋势线监控 (配置存 chart_drawings JSON 的 monitor 字段, 这里只管状态) ──

def line_monitor_name(value):
    """兼容历史画线的非字符串名称，按未命名展示，保留原监控条件。"""
    return value.strip() if isinstance(value, str) else ""


def line_monitor_adjust(period, line_type, adjust):
    """监控列表、开关和告警共用的复权口径。返回 None 表示不支持该周期与线型。"""
    if period in ("1d", "1w", "1M") and line_type in ("trend", "ray", "hline"):
        return adjust if adjust in ("forward", "hfq", "none") else "forward"
    if line_type == "hline":
        # market 引用 trades，按需读取看盘页支持的分钟周期。分钟 K 固定前复权。
        from market import MINUTE_PERIODS
        if period in MINUTE_PERIODS:
            return "forward"
    return None


def list_chart_drawing_rows():
    """全部画线原始行 (跨用户, 监控循环用, 过滤与缓存由 monitor.py 做)。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT user_id, symbol, period, drawings, updated_at FROM chart_drawings"
        ).fetchall()
    finally:
        conn.close()
    return [dict(r) for r in rows]


def list_trendline_monitors(user_id):
    """某用户的监控线列表 (预警弹窗展示), 附最近触发时间。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT symbol, period, drawings FROM chart_drawings WHERE user_id=?",
            (user_id,),
        ).fetchall()
        state = {
            r["drawing_id"]: r["last_fired_at"]
            for r in conn.execute(
                "SELECT drawing_id, last_fired_at FROM trendline_monitor_state "
                "WHERE user_id=?",
                (user_id,),
            ).fetchall()
        }
    finally:
        conn.close()
    out = []
    for r in rows:
        try:
            data = json.loads(r["drawings"])
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(data, list):
            continue
        for d in data:
            if not isinstance(d, dict):
                continue
            mon = d.get("monitor")
            if not isinstance(mon, dict) or not mon.get("enabled"):
                continue
            adjust = line_monitor_adjust(r["period"], d.get("type"), mon.get("adjust"))
            if adjust is None:
                continue
            try:
                pct = float(mon.get("pct"))
            except (TypeError, ValueError):
                pct = None
            did = str(d.get("id") or "")
            out.append({
                "drawing_id": did,
                "symbol": r["symbol"],
                "period": r["period"],
                "name": line_monitor_name(d.get("name")),
                "line_type": d["type"],
                "pct": pct,
                "dir": "up" if mon.get("dir") == "up" else "down",
                "adjust": adjust,
                "last_fired_at": state.get(did),
            })
    return out


def set_trendline_monitor_enabled(user_id, drawing_id, enabled):
    """翻转该用户某条画线的 monitor.enabled, 返回 (ok, symbol, period)。

    只扫描 user_id 自己的画线行, 因此天然按用户隔离; 找不到目标画线 (或该画线没有
    monitor 配置) 返回 (False, None, None)。
    """
    drawing_id = str(drawing_id or "")
    if not drawing_id:
        return False, None, None
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        rows = conn.execute(
            "SELECT symbol, period, drawings, updated_at FROM chart_drawings WHERE user_id=?",
            (user_id,),
        ).fetchall()
        for row in rows:
            try:
                data = json.loads(row["drawings"])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(data, list):
                continue
            target = None
            for d in data:
                if (isinstance(d, dict) and str(d.get("id") or "") == drawing_id
                        and isinstance(d.get("monitor"), dict)):
                    target = d
                    break
            if target is None:
                continue
            # 旧数据里不支持的线仍允许停用，不能重新开启无效监控。
            if enabled and line_monitor_adjust(
                    row["period"], target.get("type"), target["monitor"].get("adjust")) is None:
                return False, None, None
            target["monitor"]["enabled"] = bool(enabled)
            # monitor._load_line_monitors 以 (user, symbol, period)+updated_at 做缓存,
            # _now_iso() 精度只到秒, 同秒写入不会失效; 这里保证 updated_at 严格递增。
            updated_at = _now_iso()
            if updated_at <= str(row["updated_at"] or ""):
                try:
                    prev = datetime.fromisoformat(str(row["updated_at"]))
                    updated_at = (prev + timedelta(seconds=1)).isoformat(timespec="seconds")
                except (TypeError, ValueError):
                    updated_at = _now_iso()
            conn.execute(
                "UPDATE chart_drawings SET drawings=?, updated_at=?, revision=revision+1 "
                "WHERE user_id=? AND symbol=? AND period=?",
                (json.dumps(data, ensure_ascii=False, separators=(",", ":")),
                 updated_at, user_id, row["symbol"], row["period"]),
            )
            conn.commit()
            _drop_line_monitor_cache(user_id, row["symbol"], row["period"])
            return True, row["symbol"], row["period"]
        return False, None, None
    finally:
        conn.close()


def get_trendline_fired(user_id, drawing_id):
    """该监控线最近一次触发时间 (isoformat 字符串) 或 None。"""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT last_fired_at FROM trendline_monitor_state "
            "WHERE user_id=? AND drawing_id=?",
            (user_id, drawing_id),
        ).fetchone()
    finally:
        conn.close()
    return row["last_fired_at"] if row else None


def mark_trendline_fired(user_id, drawing_id, symbol, period, fired_at):
    """记录触发时间 (upsert)。"""
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO trendline_monitor_state
                 (user_id, drawing_id, symbol, period, last_fired_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(user_id, drawing_id)
               DO UPDATE SET symbol=excluded.symbol, period=excluded.period,
                             last_fired_at=excluded.last_fired_at""",
            (user_id, drawing_id, symbol, period, fired_at),
        )
        conn.commit()
    finally:
        conn.close()


# ── 任意条件预警 (price alerts) ──

_ALERT_METRICS = {"price", "change_pct"}
_ALERT_OPS = (">=", "<=")


def _clean_price_alert_rule(rule):
    """校验规则数组: 1-3 条 {metric, op, value}, metric/op 白名单, value 数值。"""
    if not isinstance(rule, list) or not (1 <= len(rule) <= 3):
        raise ValueError("规则须为 1-3 条条件")
    clean = []
    for cond in rule:
        if not isinstance(cond, dict):
            raise ValueError("条件格式无效")
        metric = str(cond.get("metric") or "").strip()
        op = str(cond.get("op") or "").strip()
        try:
            value = float(cond.get("value"))
        except (TypeError, ValueError):
            raise ValueError("条件 value 必须为数值")
        if metric not in _ALERT_METRICS:
            raise ValueError(f"不支持的指标: {metric} (可选 price / change_pct)")
        if op not in _ALERT_OPS:
            raise ValueError(f"不支持的操作符: {op} (可选 >= / <=)")
        clean.append({"metric": metric, "op": op, "value": value})
    return clean


def list_price_alerts(user_id):
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, symbol, name, rule, note, enabled, last_fired_at, created_at "
            "FROM price_alerts WHERE user_id=? ORDER BY id DESC", (user_id,)
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["rule"] = json.loads(d["rule"])
            except (TypeError, json.JSONDecodeError):
                d["rule"] = []
            out.append(d)
        return out
    finally:
        conn.close()


def list_enabled_price_alerts():
    """监控循环用: 全部启用中的预警 (跨用户)。"""
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT id, user_id, symbol, name, rule, note, last_fired_at "
            "FROM price_alerts WHERE enabled=1"
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            try:
                d["rule"] = json.loads(d["rule"])
            except (TypeError, json.JSONDecodeError):
                continue
            out.append(d)
        return out
    finally:
        conn.close()


def create_price_alert(user_id, symbol, name, rule, note=None):
    clean = _clean_price_alert_rule(rule)
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO price_alerts(user_id, symbol, name, rule, note, enabled, created_at) "
            "VALUES(?,?,?,?,?,1,?)",
            (user_id, str(symbol).strip().upper(), str(name or "").strip(),
             json.dumps(clean, ensure_ascii=False), str(note or "").strip(), _now_iso()),
        )
        conn.commit()
        return cur.lastrowid
    finally:
        conn.close()


def update_price_alert(user_id, alert_id, data):
    """部分更新: rule / note / enabled。返回是否更新。"""
    sets, args = [], []
    if "rule" in data:
        clean = _clean_price_alert_rule(data["rule"])
        sets.append("rule=?")
        args.append(json.dumps(clean, ensure_ascii=False))
    if "note" in data:
        sets.append("note=?")
        args.append(str(data["note"] or "").strip())
    if "enabled" in data:
        sets.append("enabled=?")
        args.append(1 if data["enabled"] in (True, 1) else 0)
    if not sets:
        return False
    args += [user_id, alert_id]
    conn = get_conn()
    try:
        cur = conn.execute(
            f"UPDATE price_alerts SET {', '.join(sets)} WHERE user_id=? AND id=?", args)
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_price_alert(user_id, alert_id):
    conn = get_conn()
    try:
        cur = conn.execute(
            "DELETE FROM price_alerts WHERE user_id=? AND id=?", (user_id, alert_id))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def mark_price_alert_fired(alert_id):
    conn = get_conn()
    try:
        conn.execute("UPDATE price_alerts SET last_fired_at=? WHERE id=?",
                     (_now_iso(), alert_id))
        conn.commit()
    finally:
        conn.close()
