import os
import smtplib
import ssl
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart

import requests

from .config import Config
from .logger import Logger

TG_API = "https://api.telegram.org/bot{token}/{method}"


class NotificationService:
    """Telegram 优先、邮件可选的通道。任一通道成功即视为已通知。"""

    def __init__(self, config: 'Config', logger: Logger):
        self.config = config
        self.logger = logger
        # 环境变量（Actions Secrets）优先，其次配置文件。
        self.tg_token = (os.getenv("TG_BOT_TOKEN") or str(config.get("tg_bot_token") or "")).strip()
        self.tg_chat_id = (os.getenv("TG_CHAT_ID") or str(config.get("tg_chat_id") or "")).strip()

    @property
    def tg_enabled(self) -> bool:
        return bool(self.tg_token and self.tg_chat_id)

    def _tg(self, method: str, fields: dict, files: "dict | None" = None) -> bool:
        if not self.tg_enabled:
            return False
        try:
            response = requests.post(
                TG_API.format(token=self.tg_token, method=method),
                data=fields, files=files, timeout=(5, 20),
            )
        except requests.RequestException as exc:
            # 异常文本里可能带着含 token 的 URL，只记录类型。
            self.logger.error(f"Telegram 请求失败（{type(exc).__name__}）")
            return False
        if response.status_code != 200:
            self.logger.error(f"Telegram 通知失败（HTTP {response.status_code}）")
            return False
        try:
            accepted = response.json().get("ok") is True
        except ValueError:
            accepted = False
        if not accepted:
            self.logger.error("Telegram 通知被拒绝")
        return accepted

    def send_tg(self, subject: str, content: str) -> bool:
        """sendMessage。内容不得含凭据与歌名。"""
        if not self.tg_enabled:
            self.logger.info("未配置 Telegram 凭据，跳过 TG 通知")
            return False
        sent = self._tg("sendMessage", {
            "chat_id": self.tg_chat_id,
            "text": f"{subject}\n\n{content}",
            "disable_web_page_preview": "true",
        })
        if sent:
            self.logger.info(f"Telegram 通知已发送: {subject}")
        return sent

    def send_tg_photo(self, image: bytes, caption: str) -> bool:
        """sendPhoto：扫码登录用。image 是二维码 PNG 字节，caption 里带登录链接。"""
        if not self.tg_enabled:
            self.logger.warning("未配置 Telegram 凭据，无法发送登录二维码")
            return False
        sent = self._tg("sendPhoto",
                        {"chat_id": self.tg_chat_id, "caption": caption},
                        files={"photo": ("login-qr.png", image, "image/png")})
        self.logger.info("Telegram 登录二维码已发送" if sent else "Telegram 登录二维码发送失败")
        return sent

    def send_notification(self, subject: str, content: str) -> bool:
        """先 Telegram，未配置或失败再走邮件。"""
        if self.send_tg(subject, content):
            return True
        return self.send_email(subject, content)

    def send_email(self, subject: str, content: str) -> bool:
        """发送通知邮件"""
        notify_email = self.config.get("notify_email")
        if not notify_email:
            self.logger.info("未配置通知邮箱，跳过通知发送")
            return False

        email_password = self.config.get("email_password")
        if not email_password:
            self.logger.warning("未配置邮箱密码，无法发送通知")
            return False

        smtp_server = self.config.get("smtp_server", "smtp.gmail.com")
        smtp_ssl_port = int(self.config.get("smtp_port", 465))
        smtp_tls_port = 587

        # 创建邮件
        msg = MIMEMultipart()
        msg['From'] = notify_email
        msg['To'] = notify_email
        msg['Subject'] = subject

        body = MIMEText(content, 'plain', 'utf-8')
        msg.attach(body)

        email_sent_successfully = False

        # 尝试使用 SSL 连接发送邮件
        try:
            self.logger.debug(f"尝试使用 SSL 连接到 {smtp_server}:{smtp_ssl_port}")
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(smtp_server, smtp_ssl_port, context=context, timeout=15) as server:
                server.login(notify_email, email_password)
                server.send_message(msg)

                email_sent_successfully = True
                self.logger.info(f"通知邮件通过 SSL 发送成功: {subject}")
        except Exception as ssl_error:
            if not email_sent_successfully:
                self.logger.debug(f"SSL 连接或发送失败，将尝试使用 TLS: {type(ssl_error).__name__}")
            else:
                self.logger.warning(f"SSL 连接在邮件发送后出现错误 (可能在关闭连接时): {type(ssl_error).__name__}. 由于邮件已发送，不再尝试 TLS。")

        # 如果 SSL 尝试没有成功发送邮件，则尝试 TLS
        if not email_sent_successfully:
            try:
                self.logger.debug(f"尝试使用 TLS 连接到 {smtp_server}:{smtp_tls_port}")
                with smtplib.SMTP(smtp_server, smtp_tls_port, timeout=15) as server:
                    server.ehlo()
                    server.starttls()
                    server.ehlo()
                    server.login(notify_email, email_password)
                    server.send_message(msg)

                    email_sent_successfully = True
                    self.logger.info(f"通知邮件通过 TLS 发送成功: {subject}")

            except Exception as tls_error:
                if not email_sent_successfully:
                    self.logger.error(f"尝试使用 TLS 连接或发送失败: {type(tls_error).__name__}")
                else:
                    self.logger.warning(f"TLS 连接在邮件发送后出现错误 (可能在关闭连接时): {type(tls_error).__name__}")

        return email_sent_successfully
