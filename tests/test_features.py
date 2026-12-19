"""Offline tests for the Telegram channel, QR sign-in, payload fields, comment pool and daily report."""
import unittest
from datetime import date
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.core.bot import MusicPartnerBot
from src.core.comments import CommentPicker, load_pool
from src.core.daily_report import format_report, plan_text, progress_bar
from src.core.qrlogin import QrLogin, QrLoginError
from src.core.schedule import bounds, days_left
from src.core.signer import Signer, extra_score
from src.validators.cookie import CookiePair


class FakeConfig(dict):
    def get(self, key, default=None):
        return dict.get(self, key, default)

    def get_wait_time(self) -> float:
        return 0


class FakeSession:
    """按顺序回答 post；在第 cookie_at 次回答后把 Cookie 交给 CookieJar。"""

    def __init__(self, replies, cookies=None, cookie_at=0):
        self.cookies = {}
        self.replies = list(replies)
        self._cookies = cookies or {}
        self._cookie_at = cookie_at
        self.calls = 0

    def post(self, url, **kwargs):
        self.calls += 1
        if not self.replies:
            raise AssertionError("没有更多预置响应")
        reply = self.replies.pop(0)
        if self.calls == self._cookie_at:
            self.cookies.update(self._cookies)
        return SimpleNamespace(status_code=200, json=lambda: reply)


class QrLoginTests(unittest.TestCase):
    def setUp(self):
        self.logger = Mock()
        self.start = patch("src.core.qrlogin.time.sleep").start()
        self.addCleanup(patch.stopall)

    def run_login(self, replies, **kwargs):
        session = FakeSession(replies, **kwargs)
        prompt = []
        return QrLogin(session, self.logger), session, prompt

    def test_waiting_then_confirmed_returns_the_pairs(self):
        login, session, prompt = self.run_login(
            [{"code": 200, "unikey": "key-1"}, {"code": 801}, {"code": 802, "nickname": "x"}, {"code": 803}],
            cookies={"MUSIC_U": "u1", "__csrf": "c1"}, cookie_at=4,
        )
        pair = login.run(prompt.append)
        self.assertEqual(pair, CookiePair("u1", "c1"))
        self.assertEqual(prompt, ["https://music.163.com/login?codekey=key-1"])

    def test_expired_code_is_an_error_not_a_silent_retry(self):
        login, _, prompt = self.run_login([{"code": 200, "unikey": "k"}, {"code": 800}])
        with self.assertRaises(QrLoginError):
            login.run(prompt.append)

    def test_missing_unikey_is_an_error(self):
        login, _, prompt = self.run_login([{"code": 200}])
        with self.assertRaises(QrLoginError):
            login.run(prompt.append)

    def test_challenge_code_stops_the_polling(self):
        login, _, prompt = self.run_login([{"code": 8821, "message": "需要行为验证码"}])
        with self.assertRaises(QrLoginError) as ctx:
            login.run(prompt.append)
        # 提示要告诉用户「换平时网络手抄」而不是只说 code
        self.assertIn("8821", str(ctx.exception))
        self.assertIn("MUSIC_U", str(ctx.exception))

    def test_polling_interval_is_four_seconds(self):
        from src.core import qrlogin
        self.assertEqual(qrlogin.POLL_INTERVAL, 4)

    def test_timeout_without_scanning(self):
        login, _, prompt = self.run_login([{"code": 200, "unikey": "k"}])
        with patch("src.core.qrlogin.POLL_TIMEOUT", 0):
            with self.assertRaises(QrLoginError):
                login.run(prompt.append)

    def test_confirmed_without_cookie_is_rejected(self):
        login, _, prompt = self.run_login([{"code": 200, "unikey": "k"}, {"code": 803}])
        with self.assertRaises(QrLoginError):
            login.run(prompt.append)


class ExtraScoreTests(unittest.TestCase):
    def test_dimensions_follow_the_total_score(self):
        self.assertEqual(extra_score({"supportExtraEvaTypes": [2, 3, 4]}, "4"), '{"2":4,"3":4,"4":4}')

    def test_no_dimensions_gives_empty_object(self):
        self.assertEqual(extra_score({}, "4"), "{}")
        self.assertEqual(extra_score({"supportExtraEvaTypes": []}, "4"), "{}")


class PayloadTests(unittest.TestCase):
    def test_modern_payload_fields(self):
        config = FakeConfig(score=4, comment_prob=0)
        session = Mock()
        session.cookies = {"__csrf": "csrf"}
        sent = []

        def post(url, **kwargs):
            sent.append((url, kwargs.get("data")))
            return SimpleNamespace(status_code=200, json=lambda: {
                "code": 200, "data": {"evaluateRes": True}})

        session.post = post
        signer = Signer(session, "task-1", Mock(), config)
        work = {"id": 9, "name": "n", "authorName": "a", "supportExtraEvaTypes": [3]}
        with patch("src.core.signer.encode", lambda data: data):
            signer.sign(work)
        payload = sent[-1][1]
        self.assertEqual(payload["customTags"], "[]")
        self.assertEqual(payload["source"], "mp-music-partner")
        self.assertEqual(payload["extraScore"], '{"3":4}')
        self.assertEqual(payload["syncComment"], "false")
        self.assertEqual(payload["comment"], "")

    def test_comment_goes_through_antispam_first(self):
        config = FakeConfig(score=3, comment_prob=1)
        session = Mock()
        session.cookies = {"__csrf": "csrf"}
        urls = []

        def post(url, **kwargs):
            urls.append(url)
            return SimpleNamespace(status_code=200, json=lambda: {
                "code": 200, "data": {"evaluateRes": True}})

        session.post = post
        signer = Signer(session, "task-1", Mock(), config)
        work = {"id": 9, "name": "n", "authorName": "a"}
        with patch("src.core.signer.encode", lambda data: data):
            signer.sign(work)
        self.assertTrue(urls[0].endswith("/custom/content/antispam"))
        self.assertTrue(urls[1].endswith("/work/evaluate"))


class CommentPickerTests(unittest.TestCase):
    def test_pool_is_not_reused_within_a_day(self):
        picker = CommentPicker(["a", "b", "c"], probability=1.0)
        picks = [picker.pick() for _ in range(3)]
        self.assertEqual(sorted(picks), ["a", "b", "c"])
        self.assertEqual(picker.pick(), "")

    def test_zero_probability_never_comments(self):
        picker = CommentPicker(["a"], probability=0.0)
        self.assertEqual(picker.pick(), "")

    def test_repository_pool_loads(self):
        pool = load_pool()
        self.assertGreaterEqual(len(pool), 20)
        self.assertEqual(len(pool), len(set(pool)))


class ScheduleTests(unittest.TestCase):
    def test_period_window(self):
        start, end = bounds(75)
        self.assertEqual((start.isoformat(), end.isoformat()), ("2026-12-07", "2027-01-03"))

    def test_days_left_includes_today(self):
        self.assertEqual(days_left(75, date(2026, 12, 19)), 16)


class ReportTests(unittest.TestCase):
    def test_bar_and_percent(self):
        bar, pct = progress_bar(158, 320)
        self.assertEqual(pct, 49)
        self.assertEqual(bar, "▓▓▓▓▓░░░░░")

    def test_report_with_target(self):
        text = format_report(period=75, integral=158, target=320, gained=43,
                             cookie_days=21, plan="跑满（不设上限）", today=date(2026, 12, 19))
        self.assertIn("75 期", text)
        self.assertIn("还剩 16 天", text)
        self.assertIn("158 / 320", text)
        self.assertIn("还差 162", text)
        self.assertIn("+43 分", text)
        self.assertIn("还剩 21 天", text)

    def test_report_without_target_or_integral(self):
        text = format_report(period=None, integral=None, target=None, gained=None,
                             cookie_days=None, plan=plan_text(FakeConfig()))
        self.assertIn("期号未知", text)
        self.assertIn("查询失败", text)
        self.assertIn("到期时间未知", text)
        self.assertIn("跑满（不设上限）", text)

    def test_plan_text_follows_the_target_setting(self):
        self.assertEqual(plan_text(FakeConfig(target_points=320)), "达标即停（目标 320）")
        self.assertEqual(plan_text(FakeConfig()), "跑满（不设上限）")


class TargetTests(unittest.TestCase):
    DAILY = {
        "id": 1, "count": 1, "completedCount": 0,
        "works": [{"completed": False, "work": {"id": 5, "name": "n", "authorName": "a"}}],
        "dailyTaskScoreLimit": {"dailyBasicTaskScore": 8, "dailyExtendEvaluateScore": 1,
                                "dailyMaxExtendEvaluateScore": 15},
    }
    HOME = {"period": 75, "week": 2, "integral": {"currentWeekIntegral": 10}}

    def bot(self, target):
        return MusicPartnerBot(FakeConfig(target_points=target), Mock(), Mock(),
                               user_id=7, daily_data=self.DAILY)

    def test_reached_target_skips_scoring(self):
        reads = []

        def read(reader, query, section=None):
            reads.append(query)
            return self.HOME if query == "home" else {"integral": 320}

        progress = Mock()
        bot = self.bot(320)
        with patch("src.core.partner.PartnerReader.read", read):
            week = bot._daily(progress)
        self.assertEqual(week, "75-2")
        self.assertEqual(bot.reached_target, 320)
        progress.begin.assert_not_called()
        self.assertIn("user", reads)

    def test_no_target_never_reads_period_points(self):
        reads = []

        def read(reader, query, section=None):
            reads.append(query)
            return self.HOME

        progress = Mock()
        progress.begin.side_effect = RuntimeError("stop here")
        bot = self.bot(None)
        with patch("src.core.partner.PartnerReader.read", read):
            with self.assertRaises(RuntimeError):
                bot._daily(progress)
        self.assertNotIn("user", reads)
        self.assertIsNone(bot.reached_target)

    def test_missing_integral_stops_the_run(self):
        from src.core.bot import period_points
        from src.core.errors import TaskError
        from src.core.partner import PartnerReader
        with patch("src.core.partner.PartnerReader.read", lambda self, q, s=None: {}):
            with self.assertRaises(TaskError):
                period_points(PartnerReader(Mock()))


class ConfigValidationTests(unittest.TestCase):
    """新加的三个字段写错类型要在加载时就报错，别等到运行期。"""
    BASE = {"Cookie_MUSIC_U": "u", "Cookie___csrf": "c"}

    def validate(self, **extra):
        from src.utils.config import Config
        config = Config.__new__(Config)
        config._validate_config({**self.BASE, **extra})

    def test_valid_new_fields_pass(self):
        self.validate(target_points=320, comment_prob=0.4, login_method="password")

    def test_wrong_types_are_rejected(self):
        for bad in ({"target_points": "320"}, {"target_points": -1},
                    {"comment_prob": "0.5"}, {"comment_prob": 1.5},
                    {"login_method": "sms"}):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    self.validate(**bad)


if __name__ == "__main__":
    unittest.main()
