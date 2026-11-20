from pydantic import BaseModel


class AlertConfigModel(BaseModel):
    enable_absolute_alert: bool = True
    absolute_low_price: float = 915.0
    enable_relative_alert: bool = True
    relative_window_hours: int = 24
    enable_breakout_alert: bool = True
    consolidation_hours: int = 12
    volatility_threshold: float = 0.003
    enable_trend_alert: bool = True
    enable_volatility_alert: bool = True
    enable_ma_cross_alert: bool = True
    ma_short_period: int = 12
    ma_long_period: int = 48
    enable_consecutive_alert: bool = True
    consecutive_count: int = 5
    enable_rapid_change_alert: bool = True
    rapid_change_threshold: float = 0.015
    rapid_change_window_minutes: int = 30
    enable_long_term_low_alert: bool = True


class AIConfigModel(BaseModel):
    enabled: bool = True
    prompt_check: bool = False
    temperature: float = 0.3
    max_tokens: int = 4096
    check_interval_minutes: int = 5
    max_retries: int = 2
    retry_base_delay: float = 0.5
    cache_ttl_minutes: int = 60


class WechatConfigModel(BaseModel):
    enabled: bool = True
    webhook_url: str = ""


class EmailConfigModel(BaseModel):
    enabled: bool = True
    smtp_server: str = "smtp.qq.com"
    smtp_port: int = 587
    sender_email: str = ""
    sender_password: str = ""
    receiver_email: str = ""


class MonitorConfigModel(BaseModel):
    main_symbol: str = "gds_AUTD"
    monitor_symbols: list[str] = ["gds_AUTD", "hf_XAU"]
    trading_hours: list[list[str]] = [
        ["09:00", "11:30"],
        ["13:30", "15:30"],
        ["20:00", "23:59"],
        ["00:00", "02:30"],
    ]
    ounce_to_gram: float = 31.1035
    check_interval: int = 10
    auto_import_on_start: bool = True
    min_records_threshold: int = 100
    periods: list[str] = ["60d", "1y"]


class MessageConfigModel(BaseModel):
    include_time: bool = True
    price_format: str = "¥{:.2f}"
    max_conditions: int = 5
    enable_suggestions: bool = True
    suggestion_level: str = "medium"
    include_stop_loss: bool = True


class SymbolConfigItem(BaseModel):
    symbol: str
    display_name: str
    sort_order: int = 0


class LogConfigModel(BaseModel):
    max_bytes: int = 10485760
    backup_count: int = 5
    compress_backup: bool = True
    console_output: bool = True
    keep_days: int = 30
    log_level: str = "DEBUG"


class NotificationChannelModel(BaseModel):
    """通知渠道配置"""

    channel_type: str
    display_name: str = ""
    enabled: bool = True
    priority: int = 100
    config: dict = {}


class NotificationStrategyModel(BaseModel):
    """通知策略配置"""

    stop_on_first_success: bool = True


class DataSourceStatusModel(BaseModel):
    """数据源链中单个源的状态（设置页只读展示）"""

    name: str
    api_url: str = ""
    #: 主源 / 备源
    role: str = "备源"
    #: 当前是否生效（主备切换后的实际状态）
    active: bool = False


class InfrastructureConfigModel(BaseModel):
    """基础设施配置 — 前端只读展示"""

    gold_price_api_url: str = ""
    gold_price_sources: list[DataSourceStatusModel] = []
    exchange_rate_sources: list[DataSourceStatusModel] = []
    timezone: str = "UTC+8"
    debug_mode: bool = False
    log_dir: str = "logs"
    log_file_count: int = 0
    log_files: list[str] = []
    log_dir_size_bytes: int = 0
    db_dir: str = "data"
    db_file_count: int = 0
    db_files: list[str] = []
    db_dir_size_bytes: int = 0


class AdviceConfigModel(BaseModel):
    """建议配置 — 决定「这次该买多少克」与推送节奏。

    `total_investable` / `target_grams` 是建议能否给出**具体克数**的前提：
    没有它们，建议只能给方向（买/等/持有），给不出数量。
    """

    enabled: bool = True
    total_investable: float = 0.0
    available_cash: float = 0.0
    target_grams: float = 0.0
    target_position_ratio: float = 0.0
    risk_level: str = "balanced"
    enable_llm: bool = True
    price_move_trigger_pct: float = 0.5
    # ---- 通知触发器（阶段 D）----
    volatility_enabled: bool = True
    volatility_trigger_pct: float = 1.0
    volatility_critical_pct: float = 2.5
    volatility_cooldown_minutes: float = 60.0
    digest_enabled: bool = True
    digest_time: str = "20:00"
    reopen_gap_enabled: bool = True
    reopen_gap_time: str = "20:00"
