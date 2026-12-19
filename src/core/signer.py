import json
import re
import time
from dataclasses import dataclass
from typing import Optional, Tuple

import requests

from .comments import CommentPicker, load_pool
from .errors import TaskError, UncertainSubmission
from .weapi import encode


@dataclass(frozen=True)
class Receipt:
    accepted: bool
    score: int
    points: Optional[int] = None
    extra_count: Optional[int] = None


def extra_score(work: dict, score: str) -> str:
    """小评分（旋律/演唱/歌词）：按平台给的 supportExtraEvaTypes 逐项打分，跟随总评分。

    必须用 json.dumps —— str(dict) 出单引号，不是合法 JSON，真客户端不会这么发。
    """
    dims = work.get("supportExtraEvaTypes") or []
    if not isinstance(dims, list) or not dims:
        return "{}"
    return json.dumps({str(dim): int(score) for dim in dims}, separators=(",", ":"))


def post_action(session, url, data):
    csrf = session.cookies["__csrf"]
    body = encode({**data, "csrf_token": csrf})
    try:
        response = session.post(
            url, params={"csrf_token": csrf}, data=body,
            headers={"Referer": "https://mp.music.163.com/"},
            timeout=(5, 15), allow_redirects=False,
        )
        reply = response.json()
    except (requests.RequestException, ValueError):
        raise UncertainSubmission("请求结果不明，已停止提交，避免重复操作。") from None
    if not isinstance(reply, dict) or not re.fullmatch(r"-?[0-9]{1,5}", str(reply.get("code"))):
        raise UncertainSubmission("服务端回执格式异常，已停止提交。")
    if str(reply.get("code")) == "8821":
        raise TaskError("网易云要求行为验证码（8821），本次已停止。")
    if response.status_code != 200:
        raise UncertainSubmission("请求未获得有效回执，已停止提交。")
    return reply


class Signer:
    def __init__(self, session, task_id, logger, config):
        self.session = session
        self.task_id = task_id
        self.logger = logger
        self.config = config
        self.sign_url = "https://interface.music.163.com/weapi/music/partner/work/evaluate"
        self.antispam_url = "https://interface.music.163.com/weapi/music/partner/custom/content/antispam"
        self.comment_picker = CommentPicker(load_pool(), config.get("comment_prob", 1.0))

    def _antispam(self, comment: str, work: dict) -> bool:
        """乐评内容预检。跳过这一步评论只会贴出去、不记分（+1/首 不发）。"""
        try:
            reply = post_action(self.session, self.antispam_url, {
                "type": "comment", "content": comment,
                "taskId": self.task_id, "workId": work["id"],
            })
        except TaskError:
            raise
        except Exception as exc:
            self.logger.warning(f"乐评预检失败（{type(exc).__name__}），本次不带评论提交。")
            return False
        if str(reply.get("code")) == "200":
            return True
        self.logger.warning("乐评预检未通过，本次不带评论提交。")
        return False

    def _comment(self, work: dict) -> str:
        comment = self.comment_picker.pick()
        if not comment:
            return ""
        return comment if self._antispam(comment, work) else ""

    def _get_score_and_tag(self, work: dict) -> Tuple[str, str]:
        """Only strategies 1 and 2 still depend on the work's name or artist."""
        strategy = int(self.config.get("score", 3))
        if strategy in (1, 2):
            strategy += int(bool(re.match(r".*[a-zA-Z]", work["name"] + work["authorName"])))
        score = str(strategy if strategy in (1, 2, 3) else 4)
        return score, f"{score}-A-1"

    def sign(self, work: dict, is_extra: bool = False, *, before_send=None, choose_arm=None) -> Receipt:
        trial = self.config.get("score_five_test", False) is True
        if trial:
            if not choose_arm or not before_send:
                raise TaskError("五档对照缺少可信的当日进度，未提交评分。")
            score = str(choose_arm(is_extra))
            tag = f"{score}-A-1"
        else:
            score, tag = self._get_score_and_tag(work)
        comment = self._comment(work)
        data = {
            "taskId": self.task_id,
            "workId": work["id"],
            "score": score,
            "tags": tag,
            # 真 Web 端发的就是 "[]"；旧抓包里的 %5B%5D 是 URL 编码残留。
            "customTags": "[]",
            "comment": comment,
            "syncComment": "true" if comment else "false",
            "syncYunCircle": "true",
            "extraScore": extra_score(work, score),
            "source": "mp-music-partner",
        }
        if is_extra:
            data["extraResource"] = "true"

        # Retry only a definite, explicit frequency rejection, never a lost response.
        for attempt in range(2):
            time.sleep(self.config.get_wait_time())
            if before_send:
                before_send(int(score), trial)
            reply = post_action(self.session, self.sign_url, data)
            code = str(reply.get("code"))
            if code == "200":
                result = reply.get("data")
                if not isinstance(result, dict) or type(result.get("evaluateRes")) is not bool:
                    raise UncertainSubmission("评分回执缺少明确的受理结果，已停止提交。")
                points, count = result.get("curScore"), result.get("todayExtendEvaNum")
                return Receipt(
                    result["evaluateRes"], int(score),
                    points if type(points) is int and points >= 0 else None,
                    count if type(count) is int and count >= 0 else None,
                )
            message = str(reply.get("message") or reply.get("msg", ""))
            if code == "405" and "资源状态异常" in message:
                self.logger.warning("资源状态异常，已跳过，未计入完成数。")
                return Receipt(False, int(score))
            if code in {"301", "302", "401", "403", "429", "703", "-460"}:
                raise TaskError("评分受到访问限制或登录失效，本次已停止。")
            if 500 <= int(code) < 600:
                raise UncertainSubmission("平台处理结果不明，已停止提交。")
            if "频繁" not in message:
                raise TaskError("平台拒绝评分，本次已停止。")
            if attempt == 0:
                self.logger.warning("评分受频率限制，等待后仅重试一次。")
        raise TaskError("评分持续受频率限制，本次已停止。")
