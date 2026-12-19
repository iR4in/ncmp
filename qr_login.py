import requests

from src.core.tasks.cookie_refresh import CookieRefreshTask
from src.utils.config import Config
from src.utils.logger import Logger
from src.utils.notification import NotificationService
from src.validators.cookie import CookieError


def main() -> int:
    """手动入口（workflow_dispatch）：无视现有 Cookie，强制扫码登录并写回仓库 Secrets。"""
    logger = Logger()
    notifier = None
    try:
        config = Config()
        notifier = NotificationService(config, logger)
        with requests.Session() as session:
            success = CookieRefreshTask(config, logger, notifier).execute(
                session, renew=False, force=True
            )
        return 0 if success else 1
    except CookieError as exc:
        subject, message = exc.subject, str(exc)
    except Exception as exc:
        subject = "扫码登录异常"
        message = f"扫码登录程序异常（{type(exc).__name__}），请检查配置和依赖。"

    logger.error(message)
    if notifier:
        notifier.send_notification(f"网易云音乐合伙人 - {subject}", message)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
