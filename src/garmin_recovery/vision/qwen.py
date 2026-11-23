"""拍照识别食物热量：阿里云百炼千问视觉模型（OpenAI 兼容接口）。

ADR-009，规格 docs/specs/food-photo.md「PR B」。

- 照片、补充说明、模型原始回复都不写日志；异常消息只写类型
- 用标准库 urllib，不新增第三方依赖
- 模型只负责"认出食物、估计克数和每 100 克热量"，总热量由服务器按克数重算
"""

from __future__ import annotations

import base64
import json
import logging
import math
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol

log = logging.getLogger(__name__)

DEFAULT_MODEL = "qwen3.8-flash"
DEFAULT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
MAX_GRAMS = 3000.0
MAX_KCAL_PER_100G = 950.0  # 纯油约 900
CONFIDENCE = ("high", "medium", "low")
HARD_KEYWORDS: tuple[str, ...] = (
    "坚果", "花生", "杏仁", "核桃", "腰果", "瓜子", "油", "酱", "沙拉", "芝麻", "黄油", "奶油",
)  # fmt: skip

PROMPT = """你是营养师。识别照片里的每一样食物，估计份量和每100克热量。
要求：
- 只列出照片里能看到的食物，每样一行；同一盘里的不同食物分开列；多张照片里同一样食物只列一次。
- 用照片中的筷子、碗、盘子、杯子作为大小参照来估计克数（液体按毫升≈克）。
- 每100克热量按《中国食物成分表》的常见数值。
- 一整盘、看起来是多人一起吃的菜，shared 写 true；一人份的写 false。
- 不确定的食物 confidence 写 "low"。
- 用户的补充说明当作事实（比如被挡住的食物、用了多少油、只吃了一半）。
只输出 JSON，不要其他文字：
{"items":[{"name":"食物名","portion":"份量描述，如1个大的/1碗/半根","grams":数字,"kcal_per_100g":数字,"confidence":"high|medium|low","shared":false}]}"""


@dataclass(frozen=True)
class FoodItem:
    name: str
    portion: str
    grams: float
    kcal_per_100g: float
    confidence: str  # high / medium / low
    shared: bool


class VisionError(Exception):
    """识别失败。消息只写失败类型，不带模型原始回复。"""


class FoodVision(Protocol):
    def recognize(self, images: list[bytes], hint: str | None) -> list[FoodItem]: ...


def hard_to_estimate(name: str) -> bool:
    """坚果、油、酱等高热量、体积小或看不见的食物，照片很难估准。"""
    return any(k in name for k in HARD_KEYWORDS)


def _num(v: Any) -> float | None:
    """数字或数字字符串 → float；布尔、NaN、无穷大和其他值 → None（Codex PR 36）。"""
    if isinstance(v, bool):
        return None
    out: float | None = None
    if isinstance(v, int | float):
        out = float(v)
    elif isinstance(v, str):
        try:
            out = float(v.strip())
        except ValueError:
            return None
    return out if out is not None and math.isfinite(out) else None


def parse_items(text: str) -> list[FoodItem]:
    """解析模型回复（可能带 ```json 包裹或前后多余文字），清洗后返回食物列表。

    丢弃：没有名字、grams 或 kcal_per_100g 缺失 / ≤ 0、grams > 3000、kcal_per_100g > 950 的项。
    confidence 不是 high/medium/low 时当 low；shared 规范为布尔。无法解析 JSON → VisionError。
    """
    m = re.search(r"\{.*\}", text, re.S)
    if m is None:
        raise VisionError("no_json")
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        raise VisionError("bad_json") from None
    raw = data.get("items") if isinstance(data, dict) else None
    if not isinstance(raw, list):
        raise VisionError("no_items")
    out: list[FoodItem] = []
    for it in raw:
        if not isinstance(it, dict):
            continue
        name = str(it.get("name") or "").strip()[:80]
        grams, per100 = _num(it.get("grams")), _num(it.get("kcal_per_100g"))
        if not name or grams is None or per100 is None:
            continue
        if grams <= 0 or per100 <= 0 or grams > MAX_GRAMS or per100 > MAX_KCAL_PER_100G:
            continue
        conf = str(it.get("confidence") or "").strip().lower()
        shared = it.get("shared")
        out.append(FoodItem(
            name=name,
            portion=str(it.get("portion") or "").strip()[:40],
            grams=grams,
            kcal_per_100g=per100,
            confidence=conf if conf in CONFIDENCE else "low",
            shared=shared is True or (isinstance(shared, str) and shared.lower() == "true"),
        ))  # fmt: skip
    return out


def _data_url(img: bytes) -> str:
    mime = "image/png" if img.startswith(b"\x89PNG") else "image/jpeg"
    return f"data:{mime};base64," + base64.b64encode(img).decode()


class QwenVision:
    """真实实现：调用 OpenAI 兼容的 /chat/completions，图片以 data:image/jpeg;base64 传入。"""

    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_MODEL,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 60,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def _body(self, images: list[bytes], hint: str | None) -> dict[str, Any]:
        content: list[dict[str, Any]] = [
            {
                "type": "image_url",
                "image_url": {"url": _data_url(img)},
            }
            for img in images
        ]
        text = PROMPT + (f"\n用户的补充说明：{hint}" if hint else "")
        content.append({"type": "text", "text": text})
        return {
            "model": self.model,
            "temperature": 0.1,
            "enable_thinking": False,
            "messages": [{"role": "user", "content": content}],
        }

    def recognize(self, images: list[bytes], hint: str | None) -> list[FoodItem]:
        req = urllib.request.Request(  # noqa: S310 - 固定的 https 地址
            self.base_url + "/chat/completions",
            data=json.dumps(self._body(images, hint)).encode(),
            headers={"Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json"},
            method="POST",
        )
        started = time.monotonic()
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:  # noqa: S310
                if resp.status != 200:
                    raise VisionError(f"http_{resp.status}")
                payload = json.loads(resp.read().decode("utf-8"))
            text = payload["choices"][0]["message"]["content"]
        except VisionError:
            raise
        except urllib.error.HTTPError as e:
            log.warning("food vision failed: HTTPError %s", e.code)
            raise VisionError(f"http_{e.code}") from None
        except Exception as e:  # noqa: BLE001 - 网络、超时、回复结构不对
            log.warning("food vision failed: %s", type(e).__name__)
            raise VisionError(type(e).__name__) from None
        items = parse_items(text if isinstance(text, str) else "")
        log.info(
            "food vision ok: model=%s images=%d items=%d %.1fs",
            self.model, len(images), len(items), time.monotonic() - started,
        )  # fmt: skip
        return items
