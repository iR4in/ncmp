import argparse
import os
from datetime import datetime

import requests

from src.core.bot import MusicPartnerBot
from src.core.daily_report import BJT, collect, cookie_days_left, format_report, plan_text
from src.core.tasks.cookie_refresh import CookieRefreshTask, CookieSaveError
from src.utils.config import Config
from src.utils.logger import Logger
from src.utils.notification import NotificationService
from src.validators.cookie import CookieError, CookiePair, CookieValidator


def roll_cookies(config, session, logger) -> bool:
    """把平台在响应里下发的新 Cookie 写回 Secrets —— 不写回去，到期日永远不会被刷新。"""
    token, repo = config.get("gh_token"), config.get("gh_repo")
    if not token or not repo:
        return True
    previous = CookiePair.from_config(config)
    latest = CookiePair(session.cookies.get("MUSIC_U") or previous.music_u,
                        session.cookies.get("__csrf") or previous.csrf)
    if latest == previous:
        return True
    from src.utils.github import GitHubService
    if GitHubService(logger, token, repo).update_cookies(latest.secrets(), previous.secrets()):
        logger.info("Cookie 已随本次运行刷新，写回仓库 Secrets")
        return True
    logger.error("Cookie 有变化，但写回仓库 Secrets 失败")
    return False


def report_enabled(config, notifier) -> bool:
    """没有通知通道时不必去查积分（也少两次只读请求）。"""
    if notifier is None:
        return False
    return notifier.tg_enabled or bool(config.get("notify_email") and config.get("email_password"))


def send_daily_report(config, session, logger, notifier, before: dict, reached=None) -> None:
    """日报失败不影响评分结果。"""
    if not report_enabled(config, notifier):
        logger.info("未配置 Telegram 或邮箱，跳过每日报告")
        return
    try:
        info = collect(session, logger)
        integral = info.get("integral")
        gained = None
        if before.get("integral") is not None and integral is not None:
            gained = max(0, integral - before["integral"])
        plan = plan_text(config)
        if reached is not None:
            plan = f"已达标（{reached} ≥ {config.get('target_points')}），今天跳过"
        body = format_report(
            period=info.get("period") or before.get("period"),
            integral=integral,
            target=config.get("target_points"),
            gained=gained,
            cookie_days=cookie_days_left(session),
            plan=plan,
        )
        subject = "网易云音乐合伙人 · " + datetime.now(BJT).strftime("%Y-%m-%d")
        if not notifier.send_notification(subject, body):
            logger.warning("日报没有可用通知通道（未配置 Telegram 或邮箱）")
    except Exception as exc:
        logger.warning(f"日报生成失败（不影响评分结果）：{type(exc).__name__}")


def main(*, defer_login: bool = False, recover: bool = False) -> int:
    logger = Logger()
    notifier = None
    try:
        config = Config()
        notifier = NotificationService(config, logger)
        saved = True
        daily_data = None
        with requests.Session() as session:
            if recover:
                task = CookieRefreshTask(config, logger, notifier)
                try:
                    task.execute(session, renew=False)
                except CookieSaveError as exc:
                    # 当前会话已经通过验证。继续当天评分，最终仍报告写入失败。
                    logger.error(str(exc))
                    notifier.send_notification(f"网易云音乐合伙人 - {exc.subject}", str(exc))
                    saved = False
                user_id = task.user_id
            else:
                CookiePair.from_config(config).apply(session)
                validator = CookieValidator(session, logger)
                if not validator.is_logged_in():
                    if defer_login and os.getenv("GITHUB_OUTPUT"):
                        # 只向下一步传递布尔值，不传递凭据。
                        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
                            output.write("login_required=true\n")
                        logger.info("Cookie 缺失或已失效，转交自动恢复步骤")
                        return 0
                    raise CookieError("Cookie 缺失或已失效，请更新 MUSIC_U 和 CSRF。")
                daily_data = validator.check_task_access()
                user_id = validator.user_id

            before = collect(session, logger) if report_enabled(config, notifier) else {}
            bot = MusicPartnerBot(config, logger, session, user_id=user_id, notifier=notifier,
                                  daily_data=daily_data)
            if bot.run():
                logger.info("✅ 评分执行成功")
                if saved:
                    saved = roll_cookies(config, session, logger)
                send_daily_report(config, session, logger, notifier, before,
                                  reached=bot.reached_target)
                return 0 if saved else 1
            subject, message = "执行失败提醒", bot.failure or "评分任务失败，请检查日志。"
    except CookieError as exc:
        subject, message = exc.subject, str(exc)
    except Exception as exc:
        subject = "异常提醒"
        message = f"评分程序异常（{type(exc).__name__}），请检查配置和依赖。"

    logger.error(message)
    if notifier:
        notifier.send_notification(f"网易云音乐合伙人 - {subject}", message)
    return 1


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--defer-login", action="store_true", help="将失效状态交给 Actions 恢复步骤")
    mode.add_argument("--recover", action="store_true", help="失效时自动登录（默认扫码）并继续评分")
    raise SystemExit(main(**vars(parser.parse_args())))
