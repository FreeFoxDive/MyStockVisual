"""周频业务校验。只有预定义的原因可以向客户端展示。"""
from enum import StrEnum


class Reason(StrEnum):
    INVALID_REQUEST_ID = "需要有效的请求编号"
    REUSED_REQUEST_ID = "同一请求编号的内容已改变"
    AMOUNT_OUT_OF_RANGE = "金额超出范围"
    INVALID_AMOUNT = "金额无效"
    NONPOSITIVE_AMOUNT = "金额必须大于零"
    UNKNOWN_STRATEGY = "未知周频策略"
    INVALID_POSITION_SETTINGS = "无效仓位模式或单只上限，上限范围为 (0,1]"
    STALE_VERSION = "策略或交易数据已更新，请刷新后重试"

    ACCOUNT_NOT_FOUND = "账户不存在"
    INACTIVE_MODEL = "请选择启用中的模型"
    MODEL_ALREADY_BOUND = "此模型已绑定其他周频策略"
    CAPITAL_CHANGE_REQUIRES_FLOW = "运行后请在资金流水中更正本金或追加资金"
    MODEL_CHANGE_BLOCKED = "已有交易或历史估值，不能替换绑定模型"

    INVALID_FLOW_TIME = "请填写有效的资金发生时间"
    FLOW_TIME_OUT_OF_RANGE = "资金发生时间请用北京时间，不能晚于当前时间"
    INVALID_FLOW_KIND = "无效资金操作"
    INVALID_TRANSFER_TARGET = "请选择其他目标策略"
    NOTE_TOO_LONG = "备注不能超过 500 字"
    FLOW_REQUIRES_BINDING = "请先完成策略绑定"
    CASH_NOT_CONFIRMED = "成交变化后，请先核对可用现金"
    INSUFFICIENT_CASH = "操作后现金余额不足，请核对金额及发生时间"

    INVALID_MARK_DATE = "无效估值日期"
    MISSING_HOLDINGS = "缺少持仓检查点"
    HOLDING_STRATEGY_MISMATCH = "持仓策略不一致"
    INVALID_HOLDING = "持仓代码重复或数量无效"
    POSITIONS_CHANGED = "持仓与 Visual 实际成交不符，请核对"
    MARKET_VALUE_MISMATCH = "持仓市值与数量不符"
    MISSING_CLOSE = "缺少有效持仓收盘价"
    INCORRECT_MARKET_VALUE = "持仓市值与实际数量及收盘价不符"

    INVALID_HISTORY = "历史估值须为列表"
    BACKFILL_BEFORE_FIRST_CLOSE = "首次收盘前不能补写历史估值"
    INVALID_BACKFILL_DATE = "补估日期超出范围、重复或非交易日"
    UNCHANGED_HISTORY = "不能覆盖成交未变的历史估值"

    INACTIVE_STRATEGY = "策略未绑定或已停用"
    STALE_CHECKPOINT = "不能用过期检查点覆盖最新持仓"
    LATER_TRADES = "当前成交已超出检查日期"
    PLAN_ALREADY_PUBLISHED = "本期正式周选已发布"
    INVALID_PLAN = "周选计划无效"
    PLAN_NOT_CONFIRMED = "资金或信号未确认，不能发布正式周选"
    POSITION_MODE_CHANGED = "仓位模式已变化"
    PLAN_CAPITAL_MISMATCH = "周选资金与实际权益不符"

    INVALID_SUBMISSION = "提交命令、日期或账户列表无效"
    MARKET_NOT_CLOSED = "只能提交已经收盘的交易日"
    INVALID_NEXT_OPEN = "下一交易日与日历不符"
    NOT_WEEK_END = "周选只能在当周最后一个交易日发布"

    PREVIEW_REQUIRES_BINDING = "请先绑定策略"
    NO_PLAN = "暂无有效周选名单"
    PREVIEW_REQUIRES_MARK = "请先核对现金并更新收盘估值"
    NO_KELLY_SAMPLE = "没有有效半凯利样本"
    MISSING_REFERENCE_PRICE = "缺少参考价格"


class ValidationError(ValueError):
    def __init__(self, reason: Reason):
        super().__init__(reason)
        self.reason = reason if isinstance(reason, Reason) else None
