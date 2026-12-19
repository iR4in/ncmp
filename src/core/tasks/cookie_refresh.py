import re

import requests

from ...utils.config import Config
from ...utils.logger import Logger
from ...utils.notification import NotificationService
from ...validators.cookie import CookieError, CookiePair, CookieValidator
from ..qrlogin import QrLogin, QrLoginError, qr_png


class CookieSaveError(CookieError):
    subject = "Cookie 保存失败"


class CookieRefreshTask:
    def __init__(self, config: Config, logger: Logger, notifier: NotificationService):
        self.config = config
        self.logger = logger
        self.notifier = notifier
        self.user_id = None

    def execute(self, session: requests.Session, *, renew: bool = True, force: bool = False) -> bool:
        """每周尝试续期。每日恢复则只在确认失效时登录，供同一次评分复用。

        force=True：现有 Cookie 还有效也强制重新登录（`qr_login.py` 手动入口）。
        """
        current = CookiePair.from_config(self.config)
        current.apply(session)
        validator = CookieValidator(session, self.logger)
        logged_in = validator.is_logged_in()
        self.user_id = validator.user_id
        if logged_in:
            validator.check_task_access()
            if not renew and not force:
                self.logger.info("现有 Cookie 仍有效，跳过登录")
                return True

        token = self.config.get("gh_token")
        repo = self.config.get("gh_repo")
        if not token or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
            if logged_in and not token:
                self.logger.info("Cookie 有效，未配置 GH_TOKEN，跳过自动续期")
                return True
            raise CookieError(
                "未配置 GH_TOKEN 或 GH_REPO，无法保存新 Cookie。"
                "请配置自动刷新，或手动更新 MUSIC_U 和 CSRF。"
            )

        # 仅在需要续期或登录时才加载登录、加密依赖。
        from ...utils.github import GitHubService

        previous_id = validator.user_id
        if logged_in and not force:
            from ...utils.auth import AuthService
            updated = AuthService(self.logger).refresh(current)
            if updated == current:
                self.logger.info("续期接口返回成功，Cookie 值未变化，无需写入 Secrets")
                return True
        else:
            updated = self._login()

        # 只用将要保存的两个字段复验，避免依赖登录过程中附带的其他 Cookie。
        session.cookies.clear()
        updated.apply(session)
        if not validator.is_logged_in():
            raise CookieError("新 Cookie 未通过登录验证，未更新 Secrets。")
        if previous_id is not None and previous_id != validator.user_id:
            raise CookieError("续期前后的账号不一致，已停止更新 Secrets。")
        validator.check_task_access()

        self.user_id = validator.user_id
        github = GitHubService(self.logger, token, repo)
        if not github.update_cookies(updated.secrets(), current.secrets()):
            raise CookieSaveError(
                "新 Cookie 验证通过，但写入 GitHub Secrets 失败。"
                "请检查 GH_TOKEN 的有效期、仓库 Secrets 写入权限和两项 Cookie 是否配套。"
            )
        self.logger.info("已验证新 Cookie 并更新 GitHub Secrets")
        self._remember(updated)
        self.notifier.send_notification(
            "网易云音乐合伙人 - Cookie 更新成功", "已验证新 Cookie 并更新 GitHub Secrets。"
        )
        return True

    def _remember(self, pair: CookiePair) -> None:
        """把内存里的 Cookie 也换成新值：否则同一轮结束时「滚动写回」会把它再写一遍 Secrets。"""
        data = getattr(self.config, "config_data", None)
        if isinstance(data, dict):
            data["Cookie_MUSIC_U"] = pair.music_u
            data["Cookie___csrf"] = pair.csrf

    def _login(self) -> CookiePair:
        """凭据失效时的登录方式。默认扫码：手机号密码登录已经被风控，留开关备用。"""
        method = str(self.config.get("login_method") or "qr").strip().lower()
        if method == "password":
            from ...utils.auth import AuthService
            return AuthService(self.logger).login(
                self.config.get("netease_phone"),
                password=self.config.get("netease_password"),
                md5_password=self.config.get("netease_md5_password"),
            )
        return self._qr_login()

    def _qr_login(self) -> CookiePair:
        """扫码登录。二维码图与链接只走 Telegram，不写日志。"""
        login = QrLogin(requests.Session(), self.logger)

        def prompt(url: str) -> None:
            caption = "网易云音乐扫码登录（约 4 分钟内有效）\n" + url
            png = qr_png(url)
            # 图发不出去（没配 TG 或没装 qrcode）就退回纯文本链接，不留死路。
            if not png or not self.notifier.send_tg_photo(png, caption):
                if not self.notifier.send_notification("网易云音乐扫码登录", caption):
                    raise QrLoginError("登录链接发送失败，请检查 Telegram 凭据配置。")

        return login.run(prompt)
