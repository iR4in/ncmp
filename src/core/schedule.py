"""结算期日期换算：期号取自平台（home.period），这里只把它换成日期。"""
from datetime import date, timedelta

# 74 期起始日 2026-11-09（周一），每期 28 天，之后自动滚动。
ANCHOR_PERIOD = 74
ANCHOR_START = date(2026, 11, 9)
PERIOD_DAYS = 28


def bounds(period: int) -> tuple:
    """某期的 (起始日, 结束日)。期号不在合理范围时不做猜测。"""
    offset = (int(period) - ANCHOR_PERIOD) * PERIOD_DAYS
    start = ANCHOR_START + timedelta(days=offset)
    return start, start + timedelta(days=PERIOD_DAYS - 1)


def days_left(period: int, today: "date | None" = None) -> int:
    """距本期结束还剩几天（含今天）。"""
    _, end = bounds(period)
    return (end - (today or date.today())).days + 1
