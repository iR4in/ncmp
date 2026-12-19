"""扫码登录：unikey → 链接/二维码 → 轮询 → MUSIC_U/__csrf。

2026-12-19 实测（weapi，不需要 eapi）：
  POST /weapi/login/qrcode/unikey         {"type": 3}             → code 200 + unikey
  POST /weapi/login/qrcode/client/login   {"key": ..., "type": 3} → code 801「等待扫码」
800/801/802/803 是状态而不是错误，必须和 200 一起作为允许的返回码，否则轮询第一步就被当异常。

unikey 与登录链接都是凭据：不写日志、不进 GITHUB_OUTPUT，只走 Telegram。
"""
import io
import time

import requests

from ..validators.cookie import CookieError, CookiePair
from .weapi import encode

HOST = "https://interface.music.163.com"
QR_PAGE = "https://music.163.com/login?codekey={key}"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/17.0 Safari/605.1.15")
POLL_INTERVAL = 4
POLL_TIMEOUT = 240
QR_CODES = (200, 800, 801, 802, 803)


class QrLoginError(CookieError):
    subject = "扫码登录失败"


def qr_png(url: str) -> bytes:
    """二维码 PNG 字节。缺 qrcode 依赖时返回空字节，由调用方退回纯文本链接。"""
    try:
        import qrcode
    except ImportError:
        return b""
    image = qrcode.make(url)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


class QrLogin:
    """一次扫码登录。prompt(url) 负责把登录链接送到用户手里。"""

    def __init__(self, session: requests.Session, logger):
        self.session = session
        self.logger = logger

    def _post(self, path: str, data: dict) -> dict:
        csrf = self.session.cookies.get("__csrf", "")
        try:
            response = self.session.post(
                HOST + path, params={"csrf_token": csrf},
                data=encode({**data, "csrf_token": csrf}),
                headers={"Referer": "https://mp.music.163.com/", "User-Agent": UA},
                timeout=(5, 15), allow_redirects=False,
            )
            reply = response.json()
        except (requests.RequestException, ValueError):
            raise QrLoginError("扫码接口请求失败，请稍后重试。") from None
        if response.status_code != 200:
            raise QrLoginError(f"扫码接口请求失败（HTTP {response.status_code}）。")
        code = reply.get("code")
        if code == 8821:
            # 常见于 Actions 的数据中心出口 IP；换平时网络手抄一次最稳。
            raise QrLoginError(
                "网易云要求行为验证码（8821）。Actions 出口 IP 容易被风控："
                "请用平时网络在 music.163.com 扫码登录后，把 MUSIC_U 和 CSRF 更新到 Secrets。"
            )
        if type(code) is not int or code not in QR_CODES:
            # 8821（行为验证码）等都在这里被拦下，不再继续轮询。
            raise QrLoginError(f"扫码接口被拒绝（code={code}）。")
        return reply

    def run(self, prompt) -> CookiePair:
        key = self._post("/weapi/login/qrcode/unikey", {"type": 3}).get("unikey")
        if not isinstance(key, str) or not key:
            raise QrLoginError("平台没有返回登录二维码。")
        prompt(QR_PAGE.format(key=key))
        self.logger.info("登录码已发送，等待扫码（约 4 分钟内有效）")

        deadline = time.monotonic() + POLL_TIMEOUT
        scanned = False
        while time.monotonic() < deadline:
            time.sleep(POLL_INTERVAL)
            code = self._post("/weapi/login/qrcode/client/login", {"key": key, "type": 3})["code"]
            if code == 800:
                raise QrLoginError("二维码已过期，请重新发起。")
            if code == 802 and not scanned:
                scanned = True
                self.logger.info("已扫码，等手机上确认")
            if code == 803:
                music_u = self.session.cookies.get("MUSIC_U")
                csrf = self.session.cookies.get("__csrf")
                if not music_u or not csrf:
                    raise QrLoginError("扫码确认成功但没有拿到完整 Cookie。")
                self.logger.info("扫码登录成功")
                return CookiePair(music_u, csrf)
        raise QrLoginError("等待扫码超时，请重新发起。")
