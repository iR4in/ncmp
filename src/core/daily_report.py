"""每日 Telegram 报告：平台实计口径（不显示账本估算），附带期号倒计时与 Cookie 剩余天数。"""
import time
from datetime import date, timedelta, timezone

from .partner import PartnerReader, StopReading
from .schedule import bounds, days_left

BJT = timezone(timedelta(hours=8))
BAR_WIDTH = 10


def cookie_days_left(session) -> "int | None":
    """MUSIC_U 到期还剩几天；平台没下发 Expires/Max-Age 时返回 None。"""
    for cookie in session.cookies:
        if cookie.name == "MUSIC_U" and cookie.expires:
            return max(0, round((cookie.expires - time.time()) / 86400))
    return None


def progress_bar(value: int, target: int) -> tuple:
    pct = max(0, min(100, round(value * 100 / target))) if target else 0
    filled = round(pct / BAR_WIDTH)
    return "▓" * filled + "░" * (BAR_WIDTH - filled), pct


def plan_text(config) -> str:
    target = config.get("target_points")
    return f"达标即停（目标 {target}）" if target else "跑满（不设上限）"


def collect(session, logger) -> dict:
    """读本期积分与期号。任何失败都只影响报告本身，不影响评分结果。"""
    reader = PartnerReader(session)
    try:
        home = reader.read("home")
        user = reader.read("user")
    except Exception as exc:  # 日报不是关键路径：接口受限、网络或格式问题都不该让它炸掉
        logger.warning(f"积分与期号读取失败（{type(exc).__name__}），日报只用已知信息。")
        return {}
    period = home.get("period") if isinstance(home, dict) else None
    integral = user.get("integral") if isinstance(user, dict) else None
    return {
        "period": period if type(period) is int and 1 <= period <= 9999 else None,
        "integral": integral if type(integral) is int and integral >= 0 else None,
    }


def format_report(*, period, integral, target, gained, cookie_days, plan,
                  today: "date | None" = None) -> str:
    lines = []
    if period:
        start, end = bounds(period)
        today = today or date.today()
        line = f"{period} 期 · {start:%m-%d} ~ {end:%m-%d}（还剩 {days_left(period, today)} 天）"
        if not start <= today <= end:
            # 锚点（74 期 = 2026-11-09）过期时，这里会先把话说明白。
            line += "  ⚠ 期号与日期对不上，检查锚点"
        lines.append(line)
    else:
        lines.append("期号未知（平台接口未返回）")
    lines.append("")

    if integral is None:
        lines.append("目前积分  查询失败")
    elif target:
        bar, pct = progress_bar(integral, target)
        lines.append(f"目前积分  {integral} / {target}  {bar} {pct}%   还差 {max(0, target - integral)}")
    else:
        lines.append(f"目前积分  {integral}")
    if gained is not None:
        lines.append(f"今天      +{gained} 分")
    lines.append(f"方案      {plan}")
    lines.append("Cookie    " + (f"还剩 {cookie_days} 天" if cookie_days is not None else "到期时间未知"))
    return "\n".join(lines)
