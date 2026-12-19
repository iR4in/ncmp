"""乐评语料池与当日去重。"""
import json
import random
from pathlib import Path

POOL_PATH = Path(__file__).resolve().parents[2] / "config" / "comment_pool.json"


def load_pool(path: "Path | None" = None) -> list:
    """读语料池。文件缺失或格式不对就返回空列表（= 本次不发评论）。"""
    try:
        data = json.loads((path or POOL_PATH).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    pool = data.get("comment_pool") if isinstance(data, dict) else data
    if not isinstance(pool, list):
        return []
    return [item for item in pool if isinstance(item, str) and item.strip()]


class CommentPicker:
    """当天不重复地从池里挑一条。池用完就返回空串 —— 重复模板正是官方「恶意刷分」的特征。"""

    def __init__(self, pool: list, probability: float = 1.0, rng=None):
        self.pool = list(pool)
        try:
            value = float(probability)
        except (TypeError, ValueError):
            value = 1.0  # 配置没写或不是数字时按「每首都留评」处理
        self.probability = max(0.0, min(1.0, value))
        self.rng = rng or random.Random()
        self.used = set()

    def pick(self) -> str:
        if not self.pool or self.rng.random() >= self.probability:
            return ""
        unused = [item for item in self.pool if item not in self.used]
        if not unused:
            return ""
        choice = self.rng.choice(unused)
        self.used.add(choice)
        return choice
