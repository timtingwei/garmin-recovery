"""拍照识别的验收测试（docs/specs/food-photo.md「PR B」B2、B3 和「PR B 验收标准」，Issue #35）。

数据集见 tests/webworld.py（alice → A "me" 上海，bob → B "family" 伦敦，D = 2026-11-20，
NOW = UTC 04:00 = 上海 12:00 = 伦敦 04:00）。这里用文件数据库，便于检查数据库文件内容。

接口约定（规格 B3）：
- garmin_recovery.vision.qwen：FoodItem、VisionError、FoodVision 协议、QwenVision、parse_items、
  HARD_KEYWORDS、hard_to_estimate
- create_app(store, *, now, food_vision=None)
- GET /api/food/vision → {enabled}；POST /api/food/recognize {images, hint?, meal}
- 错误响应沿用现有格式 {"detail": "<代码>"}

识别一律用 FakeVision（不访问网络）；QwenVision 只用 monkeypatch 的 urlopen 测请求构造和错误处理。
规格没写清楚的部分是测试暂用的假设，见 PR 描述的"规格缺口"。界面由 Lead 用 Playwright 冒烟。
"""

from __future__ import annotations

import asyncio
import base64
import importlib
import inspect
import io
import json
import logging
import sqlite3
import urllib.error
import urllib.request
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from fastapi.testclient import TestClient
from webworld import (
    PW_ALICE,
    PW_BOB,
    Clock,
    add_users,
    build_a,
    build_b,
    users_module,
    web_app_module,
)

from garmin_recovery.storage.db import Store

HINT = "馒头只吃了一半 HINT-MARKER-q7z3"
IMG_MARKER = b"IMG-MARKER-k2v9"
RAW_MODEL_MSG = "RAW-MODEL-REPLY-secret-xx81 upstream said no"
API_KEY = "sk-fake-dashscope-KEY-0000"  # noqa: S105 (fictional)
PW_CAROL = "carol-PW-correct-9d1e"  # noqa: S105 (fictional)
DEFAULT_BASE = "https://dashscope.aliyuncs.com/compatible-mode/v1"
LIMIT = 40
MAX_BYTES = 1_500_000  # 1.5 MB = 1,500,000 字节（规格缺口决议 2）
OVER_BYTES = MAX_BYTES + 1
HARD = ("坚果", "花生", "杏仁", "核桃", "腰果", "瓜子", "油", "酱", "沙拉", "芝麻", "黄油", "奶油")
ITEM_KEYS = {
    "name",
    "portion",
    "grams",
    "kcal_per_100g",
    "kcal",
    "confidence",
    "shared",
    "hard_to_estimate",
}
# 识别前后行数必须不变的数据表
DATA_TABLES = (
    "food_item",
    "food_log",
    "food_combo",
    "food_day",
    "manual_weigh_in",
    "weight_goal",
    "weigh_in",
    "daily_nutrition",
    "raw_payload",
    "daily_stats",
    "activity",
    "sync_log",
    "profile",
    "garmin_account",
)


def qwen() -> ModuleType:
    return importlib.import_module("garmin_recovery.vision.qwen")


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


# ---------------------------------------------------------------- 图片


def jpeg(tag: bytes = b"", size: int = 0) -> bytes:
    """看起来像 JPEG 的字节（SOI + APP0 JFIF 头 ... EOI），size > 0 时用 0 填充到该大小。"""
    head = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    body = IMG_MARKER + tag
    tail = b"\xff\xd9"
    pad = max(0, size - len(head) - len(body) - len(tail))
    return head + body + b"\x00" * pad + tail


def png(tag: bytes = b"") -> bytes:
    """看起来像 PNG 的字节（签名 + IHDR 块开头）。"""
    return (
        b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00"
        + IMG_MARKER
        + tag
    )


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# ---------------------------------------------------------------- 假识别


def item(
    name: str = "米饭",
    grams: float = 150,
    kcal_per_100g: float = 116,
    *,
    portion: str = "一碗",
    confidence: str = "high",
    shared: bool = False,
) -> Any:
    return qwen().FoodItem(
        name=name,
        portion=portion,
        grams=grams,
        kcal_per_100g=kcal_per_100g,
        confidence=confidence,
        shared=shared,
    )


class FakeVision:
    """实现 FoodVision 协议，不访问网络。

    - items：返回值（FoodItem 列表或无参函数，调用时才构造）
    - fail：要抛出的异常实例
    - 记录收到的 images、hint，以及调用时是否在事件循环里
    """

    def __init__(self, items: Any = None, fail: BaseException | None = None) -> None:
        self.items = items
        self.fail = fail
        self.calls: list[tuple[list[bytes], str | None]] = []
        self.in_loop: list[bool] = []

    def recognize(self, images: list[bytes], hint: str | None) -> list[Any]:
        self.calls.append((list(images), hint))
        self.in_loop.append(_in_event_loop())
        if self.fail is not None:
            raise self.fail
        if self.items is None:
            return [item()]
        return list(self.items() if callable(self.items) else self.items)


# ---------------------------------------------------------------- 环境


class Env:
    """文件数据库 + webworld 的两个账号 + 网页用户 alice（A）、bob（B）、carol（也是 A）。"""

    def __init__(
        self, tmp_path: Path, vision: FakeVision | None = None, *, with_vision: bool = True
    ) -> None:
        self.db_path = tmp_path / "garmin.db"
        self.store = Store(self.db_path)
        self.a = build_a(self.store)
        self.b = build_b(self.store)
        add_users(self.store)
        users_module().UserStore(self.store).add_user("carol", PW_CAROL, "me")
        self.clock = Clock()
        self.vision = vision if vision is not None else FakeVision()
        self.with_vision = with_vision
        self._app: Any = None

    @property
    def app(self) -> Any:
        """第一次使用时才创建应用：create_app 不支持 food_vision 时是失败而不是 fixture 错误。"""
        if self._app is None:
            extra: dict[str, Any] = {"food_vision": self.vision} if self.with_vision else {}
            self._app = web_app_module().create_app(self.store, now=self.clock, **extra)
        return self._app

    def login(self, username: str, password: str) -> TestClient:
        c = TestClient(self.app)
        r = c.post("/api/login", json={"username": username, "password": password})
        assert r.status_code == 200, r.text
        return c

    def alice(self) -> TestClient:
        return self.login("alice", PW_ALICE)

    def bob(self) -> TestClient:
        return self.login("bob", PW_BOB)

    def carol(self) -> TestClient:
        return self.login("carol", PW_CAROL)

    def counts(self) -> dict[str, int]:
        con = sqlite3.connect(str(self.db_path))
        try:
            have = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            return {
                t: int(con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0])  # noqa: S608
                for t in DATA_TABLES
                if t in have
            }
        finally:
            con.close()

    def db_bytes(self) -> bytes:
        out = b""
        for suffix in ("", "-wal", "-shm", "-journal"):
            p = Path(str(self.db_path) + suffix)
            if p.exists():
                out += p.read_bytes()
        return out


@pytest.fixture
def env(tmp_path: Path) -> Env:
    return Env(tmp_path)


def recognize(
    c: TestClient,
    images: list[bytes] | None = None,
    *,
    hint: str | None = None,
    meal: str = "lunch",
    raw_images: list[str] | None = None,
) -> Any:
    body: dict[str, Any] = {
        "images": raw_images if raw_images is not None else [b64(i) for i in images or [jpeg()]],
        "meal": meal,
    }
    if hint is not None:
        body["hint"] = hint
    return c.post("/api/food/recognize", json=body)


def detail(r: Any) -> Any:
    try:
        return r.json().get("detail")
    except (ValueError, AttributeError):
        return None


# ================================================================ 模块接口


def test_module_interface() -> None:
    m = qwen()
    it = m.FoodItem(
        name="米饭",
        portion="一碗",
        grams=150.0,
        kcal_per_100g=116.0,
        confidence="high",
        shared=False,
    )
    assert (it.name, it.portion, it.grams, it.kcal_per_100g, it.confidence, it.shared) == (
        "米饭",
        "一碗",
        150.0,
        116.0,
        "high",
        False,
    )
    with pytest.raises(AttributeError):  # frozen
        it.name = "x"  # type: ignore[misc]
    assert issubclass(m.VisionError, Exception)
    assert callable(m.parse_items)
    assert callable(m.hard_to_estimate)
    assert hasattr(m, "FoodVision")


# ================================================================ parse_items


def items_json(*items: dict[str, Any]) -> str:
    return json.dumps({"items": list(items)}, ensure_ascii=False)


def raw(name: str = "米饭", grams: Any = 150, kcal: Any = 116, **kw: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "name": name,
        "portion": "一碗",
        "grams": grams,
        "kcal_per_100g": kcal,
        "confidence": "high",
        "shared": False,
    }
    d.update(kw)
    return d


def test_parse_items_plain_json() -> None:
    out = qwen().parse_items(
        items_json(raw(), raw("红烧肉", 200, 470, portion="一盘", confidence="medium", shared=True))
    )
    assert len(out) == 2
    a, b = out
    assert isinstance(a, qwen().FoodItem)
    assert (a.name, a.portion, a.grams, a.kcal_per_100g, a.confidence, a.shared) == (
        "米饭",
        "一碗",
        150,
        116,
        "high",
        False,
    )
    assert (b.name, b.portion, b.grams, b.kcal_per_100g, b.confidence, b.shared) == (
        "红烧肉",
        "一盘",
        200,
        470,
        "medium",
        True,
    )


def test_parse_items_ignores_model_kcal_field() -> None:
    """模型多给的字段（例如 kcal）不影响解析。"""
    out = qwen().parse_items(items_json(raw(kcal_total=9999, kcal_extra="x") | {"kcal": 9999}))
    assert [(i.name, i.grams, i.kcal_per_100g) for i in out] == [("米饭", 150, 116)]


def test_parse_items_json_fence() -> None:
    text = "```json\n" + items_json(raw()) + "\n```"
    assert [i.name for i in qwen().parse_items(text)] == ["米饭"]


def test_parse_items_fence_with_surrounding_text() -> None:
    text = (
        "好的，识别结果如下：\n\n```json\n"
        + items_json(raw(), raw("青菜", 100, 30))
        + "\n```\n希望有帮助！"
    )
    assert [i.name for i in qwen().parse_items(text)] == ["米饭", "青菜"]


def test_parse_items_bare_fence_without_language() -> None:
    text = "```\n" + items_json(raw()) + "\n```"
    assert [i.name for i in qwen().parse_items(text)] == ["米饭"]


def test_parse_items_extra_text_without_fence() -> None:
    text = "识别结果：" + items_json(raw()) + " 以上。"
    assert [i.name for i in qwen().parse_items(text)] == ["米饭"]


@pytest.mark.parametrize("missing", ["grams", "kcal_per_100g", "name"])
def test_parse_items_drops_item_missing_required_field(missing: str) -> None:
    bad = raw("坏的")
    del bad[missing]
    out = qwen().parse_items(items_json(raw(), bad))
    assert [i.name for i in out] == ["米饭"]


@pytest.mark.parametrize(
    ("grams", "kcal"),
    [
        (0, 116),
        (-10, 116),
        (150, 0),
        (150, -5),
        (3000.1, 116),
        (5000, 116),
        (150, 950.5),
        (150, 2000),
        (None, 116),
        (150, None),
        ("很多", 116),
        (150, "高"),
    ],
)
def test_parse_items_drops_unreasonable_numbers(grams: Any, kcal: Any) -> None:
    out = qwen().parse_items(items_json(raw(), raw("坏的", grams, kcal)))
    assert [i.name for i in out] == ["米饭"]


def test_parse_items_keeps_boundary_values() -> None:
    out = qwen().parse_items(items_json(raw("大", 3000, 950), raw("小", 0.5, 0.1)))
    assert [(i.name, i.grams, i.kcal_per_100g) for i in out] == [
        ("大", 3000, 950),
        ("小", 0.5, 0.1),
    ]


def test_parse_items_all_dropped_gives_empty_list() -> None:
    assert qwen().parse_items(items_json(raw("坏", 0, 0))) == []


def test_parse_items_empty_items() -> None:
    assert qwen().parse_items('{"items": []}') == []


@pytest.mark.parametrize("value", ["high", "medium", "low"])
def test_parse_items_confidence_valid_kept(value: str) -> None:
    (out,) = qwen().parse_items(items_json(raw(confidence=value)))
    assert out.confidence == value


@pytest.mark.parametrize("value", ["very high", "unknown", "", None, 0.9, 1, "高"])
def test_parse_items_confidence_invalid_becomes_low(value: Any) -> None:
    (out,) = qwen().parse_items(items_json(raw(confidence=value)))
    assert out.confidence == "low"


@pytest.mark.parametrize(
    ("value", "expected"), [("HIGH", "high"), ("Medium", "medium"), ("LOW", "low")]
)
def test_parse_items_confidence_case_insensitive(value: str, expected: str) -> None:
    """规格缺口决议 8。"""
    (out,) = qwen().parse_items(items_json(raw(confidence=value)))
    assert out.confidence == expected


def test_parse_items_missing_portion_is_empty_string() -> None:
    """规格缺口决议 8。"""
    r = raw()
    del r["portion"]
    (out,) = qwen().parse_items(items_json(r))
    assert out.portion == ""


NAN_TEXT = (
    '{"items": ['
    '{"name": "米饭", "portion": "一碗", "grams": 150, "kcal_per_100g": 116, '
    '"confidence": "high", "shared": false},'
    '{"name": "裸NaN克", "portion": "", "grams": NaN, "kcal_per_100g": 100},'
    '{"name": "裸NaN热量", "portion": "", "grams": 100, "kcal_per_100g": NaN},'
    '{"name": "裸Infinity", "portion": "", "grams": Infinity, "kcal_per_100g": 100},'
    '{"name": "裸负无穷", "portion": "", "grams": 100, "kcal_per_100g": -Infinity},'
    '{"name": "字符串NaN", "portion": "", "grams": "NaN", "kcal_per_100g": 100},'
    '{"name": "字符串nan热量", "portion": "", "grams": 100, "kcal_per_100g": "nan"},'
    '{"name": "字符串Infinity", "portion": "", "grams": "Infinity", "kcal_per_100g": 100},'
    '{"name": "字符串负无穷", "portion": "", "grams": 100, "kcal_per_100g": "-Infinity"},'
    '{"name": "青菜", "portion": "一份", "grams": 100, "kcal_per_100g": 30, '
    '"confidence": "low", "shared": false}'
    "]}"
)


def test_parse_items_drops_nan_and_infinity() -> None:
    """回归（Codex PR 36）：NaN / 无穷大（裸值或字符串）的项丢弃，其他正常项保留。"""
    out = qwen().parse_items(NAN_TEXT)
    assert [(i.name, i.grams, i.kcal_per_100g) for i in out] == [
        ("米饭", 150, 116),
        ("青菜", 100, 30),
    ]


def test_parse_items_drops_nan_inside_fence() -> None:
    out = qwen().parse_items("结果：\n```json\n" + NAN_TEXT + "\n```")
    assert [i.name for i in out] == ["米饭", "青菜"]


def test_recognize_ok_with_items_from_nan_reply(tmp_path: Path) -> None:
    """parse_items 清洗后的结果交给接口：照常 200，热量是有限整数。"""
    e = Env(tmp_path, FakeVision(lambda: qwen().parse_items(NAN_TEXT)))
    r = recognize(e.alice())
    assert r.status_code == 200, r.text
    body = r.json()
    assert [(i["name"], i["kcal"]) for i in body["items"]] == [("米饭", 174), ("青菜", 30)]
    assert body["total_kcal"] == 204


def test_parse_items_confidence_missing_becomes_low() -> None:
    r = raw()
    del r["confidence"]
    (out,) = qwen().parse_items(items_json(r))
    assert out.confidence == "low"


@pytest.mark.parametrize(("value", "expected"), [(True, True), (False, False), (None, False)])
def test_parse_items_shared_bool(value: Any, expected: bool) -> None:
    (out,) = qwen().parse_items(items_json(raw(shared=value)))
    assert out.shared is expected


def test_parse_items_shared_missing_is_false() -> None:
    r = raw()
    del r["shared"]
    (out,) = qwen().parse_items(items_json(r))
    assert out.shared is False


@pytest.mark.parametrize("value", ["true", "false", 1, 0, "yes"])
def test_parse_items_shared_always_bool(value: Any) -> None:
    (out,) = qwen().parse_items(items_json(raw(shared=value)))
    assert isinstance(out.shared, bool)


def test_parse_items_numbers_are_numbers() -> None:
    (out,) = qwen().parse_items(items_json(raw(grams=150.5, kcal=116.25)))
    assert isinstance(out.grams, int | float) and out.grams == 150.5
    assert isinstance(out.kcal_per_100g, int | float) and out.kcal_per_100g == 116.25


@pytest.mark.parametrize(
    "text",
    [
        "",
        "我看不清这张照片",
        "{broken json",
        '```json\n{"items": [\n```',
        "{}",
        '{"items": "x"}',
    ],
)
def test_parse_items_unparseable_raises_vision_error(text: str) -> None:
    with pytest.raises(qwen().VisionError):
        qwen().parse_items(text)


def test_parse_items_error_message_has_no_raw_text() -> None:
    with pytest.raises(qwen().VisionError) as ei:
        qwen().parse_items(RAW_MODEL_MSG)
    assert RAW_MODEL_MSG not in str(ei.value)
    assert "secret-xx81" not in repr(ei.value)


# ================================================================ hard_to_estimate


def test_hard_keywords_contains_spec_list() -> None:
    kws = qwen().HARD_KEYWORDS
    assert isinstance(kws, tuple)
    assert set(HARD) <= set(kws)


@pytest.mark.parametrize(
    "name",
    [
        "混合坚果",
        "凉拌花生米",
        "杏仁",
        "琥珀核桃",
        "腰果虾仁",
        "瓜子",
        "油条",
        "炸酱面",
        "蔬菜沙拉",
        "芝麻球",
        "黄油面包",
        "奶油蛋糕",
    ],
)
def test_hard_to_estimate_keywords(name: str) -> None:
    assert qwen().hard_to_estimate(name) is True


@pytest.mark.parametrize("name", ["米饭", "清蒸鱼", "馒头", "白灼虾", "苹果", ""])
def test_hard_to_estimate_other_foods(name: str) -> None:
    assert qwen().hard_to_estimate(name) is False


# ================================================================ QwenVision


class FakeResponse:
    def __init__(self, body: bytes, status: int = 200) -> None:
        self._body = body
        self.status = status
        self.headers: dict[str, str] = {"Content-Type": "application/json"}

    def read(self, *args: Any) -> bytes:
        return self._body

    def getcode(self) -> int:
        return self.status

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: Any) -> None:
        return None


def chat_body(content: str) -> bytes:
    return json.dumps(
        {"choices": [{"index": 0, "message": {"role": "assistant", "content": content}}]},
        ensure_ascii=False,
    ).encode()


class Capture:
    """替换 urlopen：记录请求，返回预设回复或抛预设异常。"""

    def __init__(self, reply: bytes | None = None, fail: BaseException | None = None) -> None:
        self.reply = reply if reply is not None else chat_body(items_json(raw()))
        self.fail = fail
        self.requests: list[Any] = []
        self.timeouts: list[Any] = []

    def __call__(self, req: Any, data: Any = None, timeout: Any = None, **kw: Any) -> Any:
        self.requests.append(req)
        self.timeouts.append(timeout)
        if self.fail is not None:
            raise self.fail
        return FakeResponse(self.reply)

    @property
    def req(self) -> Any:
        assert len(self.requests) == 1, self.requests
        return self.requests[0]

    def body(self) -> dict[str, Any]:
        data = self.req.data
        assert data is not None
        return dict(json.loads(data))


def strings_in(obj: Any) -> list[str]:
    if isinstance(obj, str):
        return [obj]
    if isinstance(obj, dict):
        return [s for v in obj.values() for s in strings_in(v)]
    if isinstance(obj, list):
        return [s for v in obj for s in strings_in(v)]
    return []


@pytest.fixture
def capture(monkeypatch: pytest.MonkeyPatch) -> Capture:
    cap = Capture()
    monkeypatch.setattr(urllib.request, "urlopen", cap)
    try:
        m = qwen()
    except ImportError:  # 模块未实现：让测试本身失败，而不是 fixture 错误
        return cap
    if hasattr(m, "urlopen"):
        monkeypatch.setattr(m, "urlopen", cap)
    return cap


def test_qwen_constructor_defaults() -> None:
    sig = inspect.signature(qwen().QwenVision.__init__)
    params = sig.parameters
    assert "api_key" in params
    assert params["api_key"].default is inspect.Parameter.empty
    assert isinstance(params["model"].default, str) and params["model"].default
    assert params["base_url"].default == DEFAULT_BASE
    assert params["timeout"].default == 60


def test_qwen_implements_protocol() -> None:
    v = qwen().QwenVision(API_KEY)
    assert callable(v.recognize)


def test_qwen_request_shape(capture: Capture) -> None:
    img1, img2 = jpeg(b"one"), jpeg(b"two")
    v = qwen().QwenVision(
        API_KEY, model="my-test-model", base_url="https://vision.example.invalid/v1", timeout=12.5
    )
    v.recognize([img1, img2], HINT)
    req = capture.req
    assert isinstance(req, urllib.request.Request)
    assert req.full_url == "https://vision.example.invalid/v1/chat/completions"
    assert req.get_method() == "POST"
    assert req.get_header("Authorization") == f"Bearer {API_KEY}"
    body = capture.body()
    assert body["model"] == "my-test-model"
    strs = strings_in(body)
    for img in (img1, img2):
        assert f"data:image/jpeg;base64,{b64(img)}" in strs
    assert any(HINT in s for s in strs)
    assert capture.timeouts == [12.5]


def test_qwen_png_data_url(capture: Capture) -> None:
    """规格缺口决议 11：按文件头标注 data URL 类型。"""
    p, j = png(b"p"), jpeg(b"j")
    qwen().QwenVision(API_KEY).recognize([p, j], None)
    strs = strings_in(capture.body())
    assert f"data:image/png;base64,{b64(p)}" in strs
    assert f"data:image/jpeg;base64,{b64(j)}" in strs
    assert f"data:image/jpeg;base64,{b64(p)}" not in strs


def test_qwen_default_base_url(capture: Capture) -> None:
    qwen().QwenVision(API_KEY).recognize([jpeg()], None)
    assert capture.req.full_url == DEFAULT_BASE + "/chat/completions"
    assert capture.timeouts == [60]


def test_qwen_model_param_is_used(capture: Capture) -> None:
    qwen().QwenVision(API_KEY, "another-model-x").recognize([jpeg()], None)
    assert capture.body()["model"] == "another-model-x"


def test_qwen_returns_parsed_items(capture: Capture) -> None:
    capture.reply = chat_body(
        "```json\n"
        + items_json(
            raw("米饭", 150, 116) | {"kcal": 9999}, raw("坏的", 0, 100), raw("青菜", 100, 30)
        )
        + "\n```"
    )
    out = qwen().QwenVision(API_KEY).recognize([jpeg()], None)
    assert [(i.name, i.grams, i.kcal_per_100g) for i in out] == [
        ("米饭", 150, 116),
        ("青菜", 100, 30),
    ]


def _assert_vision_error(capture: Capture, *, hint: str | None = None) -> None:
    with pytest.raises(qwen().VisionError) as ei:
        qwen().QwenVision(API_KEY).recognize([jpeg()], hint)
    text = str(ei.value) + repr(ei.value)
    assert "RAW-MODEL-REPLY" not in text
    assert "secret-xx81" not in text
    assert API_KEY not in text


def test_qwen_network_error(capture: Capture) -> None:
    capture.fail = urllib.error.URLError(RAW_MODEL_MSG)
    _assert_vision_error(capture)


def test_qwen_timeout(capture: Capture) -> None:
    capture.fail = TimeoutError(RAW_MODEL_MSG)
    _assert_vision_error(capture)


def test_qwen_os_error(capture: Capture) -> None:
    capture.fail = ConnectionResetError(RAW_MODEL_MSG)
    _assert_vision_error(capture)


@pytest.mark.parametrize("status", [400, 401, 429, 500, 503])
def test_qwen_http_error(capture: Capture, status: int) -> None:
    capture.fail = urllib.error.HTTPError(
        "https://dashscope.example.invalid/v1/chat/completions",
        status,
        RAW_MODEL_MSG,
        None,  # type: ignore[arg-type]
        io.BytesIO(json.dumps({"error": {"message": RAW_MODEL_MSG}}).encode()),
    )
    _assert_vision_error(capture)


@pytest.mark.parametrize(
    "reply",
    [
        b"not json " + RAW_MODEL_MSG.encode(),
        json.dumps({"error": {"message": RAW_MODEL_MSG}}).encode(),
        json.dumps({"choices": []}).encode(),
        chat_body(RAW_MODEL_MSG),
        chat_body("```json\n{broken " + RAW_MODEL_MSG + "\n```"),
    ],
)
def test_qwen_unparseable_reply(capture: Capture, reply: bytes) -> None:
    capture.reply = reply
    _assert_vision_error(capture)


# ================================================================ GET /api/food/vision


def test_vision_enabled_when_configured(env: Env) -> None:
    r = env.alice().get("/api/food/vision")
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": True}


def test_vision_disabled_when_not_configured(tmp_path: Path) -> None:
    e = Env(tmp_path, with_vision=False)
    r = e.alice().get("/api/food/vision")
    assert r.status_code == 200, r.text
    assert r.json() == {"enabled": False}


def test_vision_endpoints_require_login(env: Env) -> None:
    c = TestClient(env.app)
    assert c.get("/api/food/vision").status_code == 401
    assert recognize(c).status_code == 401
    assert env.vision.calls == []


# ================================================================ POST /api/food/recognize：未配置


def test_recognize_unavailable_when_not_configured(tmp_path: Path) -> None:
    e = Env(tmp_path, with_vision=False)
    r = recognize(e.alice())
    assert r.status_code == 503, r.text
    assert detail(r) == "vision_unavailable"


# ================================================================ 校验


def test_recognize_passes_images_and_hint(env: Env) -> None:
    imgs = [jpeg(b"1"), png(b"2"), jpeg(b"3"), jpeg(b"4")]
    r = recognize(env.alice(), imgs, hint=HINT)
    assert r.status_code == 200, r.text
    assert env.vision.calls == [(imgs, HINT)]


def test_recognize_without_hint(env: Env) -> None:
    r = recognize(env.alice())
    assert r.status_code == 200, r.text
    assert len(env.vision.calls) == 1
    assert env.vision.calls[0][1] is None


@pytest.mark.parametrize(
    ("hint", "expected"), [("", None), ("   ", None), ("  馒头一半 ", "馒头一半")]
)
def test_recognize_hint_stripped(env: Env, hint: str, expected: str | None) -> None:
    """规格缺口决议 9：hint 去首尾空格，空的当 None。"""
    r = recognize(env.alice(), hint=hint)
    assert r.status_code == 200, r.text
    assert env.vision.calls[-1][1] == expected


def test_recognize_png_accepted(env: Env) -> None:
    assert recognize(env.alice(), [png()]).status_code == 200


def test_recognize_size_limit_boundary(env: Env) -> None:
    big = jpeg(size=MAX_BYTES)
    assert len(big) == MAX_BYTES
    r = recognize(env.alice(), [big])
    assert r.status_code == 200, r.text


def test_recognize_too_large(env: Env) -> None:
    r = recognize(env.alice(), [jpeg(), jpeg(size=OVER_BYTES)])
    assert r.status_code == 422, r.text
    assert detail(r) == "invalid_image"
    assert env.vision.calls == []


def test_recognize_too_many_images(env: Env) -> None:
    r = recognize(env.alice(), [jpeg(bytes([i])) for i in range(5)])
    assert r.status_code == 422, r.text
    assert detail(r) == "too_many_images"
    assert env.vision.calls == []


def test_recognize_no_images(env: Env) -> None:
    r = recognize(env.alice(), raw_images=[])
    assert r.status_code == 422, r.text
    assert detail(r) == "invalid_image"
    assert env.vision.calls == []


@pytest.mark.parametrize("bad", ["!!!not base64!!!", "abc", "####", "ab$d"])
def test_recognize_bad_base64(env: Env, bad: str) -> None:
    r = recognize(env.alice(), raw_images=[b64(jpeg()), bad])
    assert r.status_code == 422, r.text
    assert detail(r) == "invalid_image"
    assert env.vision.calls == []


@pytest.mark.parametrize(
    "data",
    [
        b"GIF89a\x01\x00\x01\x00" + IMG_MARKER,
        b"RIFF\x00\x00\x00\x00WEBPVP8 " + IMG_MARKER,
        b"just some text " + IMG_MARKER,
        b"%PDF-1.4 " + IMG_MARKER,
        b"",
    ],
)
def test_recognize_not_jpeg_or_png(env: Env, data: bytes) -> None:
    r = recognize(env.alice(), [jpeg(), data])
    assert r.status_code == 422, r.text
    assert detail(r) == "invalid_image"
    assert env.vision.calls == []


def test_recognize_hint_limit(env: Env) -> None:
    c = env.alice()
    assert recognize(c, hint="饭" * 100).status_code == 200
    r = recognize(c, hint="饭" * 101)
    assert r.status_code == 422, r.text
    assert detail(r) == "invalid_hint"
    assert len(env.vision.calls) == 1


def test_recognize_invalid_meal(env: Env) -> None:
    r = recognize(env.alice(), meal="midnight")
    assert r.status_code == 422, r.text
    assert env.vision.calls == []


# ================================================================ 成功结果


def test_recognize_result_kcal_recomputed(tmp_path: Path) -> None:
    v = FakeVision(
        [
            item("米饭", 155, 116),  # 179.8 → 180
            item("红烧肉", 200, 470, portion="一盘", confidence="medium", shared=True),  # 940
            item("凉拌花生米", 30, 567, confidence="low"),  # 170.1 → 170
        ]
    )
    e = Env(tmp_path, v)
    r = recognize(e.alice(), hint=HINT)
    assert r.status_code == 200, r.text
    body = r.json()
    items = body["items"]
    assert [set(i) for i in items] == [ITEM_KEYS] * 3
    assert [(i["name"], i["kcal"]) for i in items] == [
        ("米饭", 180),
        ("红烧肉", 940),
        ("凉拌花生米", 170),
    ]
    assert all(isinstance(i["kcal"], int) for i in items)
    assert body["total_kcal"] == 180 + 940 + 170
    rice, pork, nuts = items
    assert (rice["portion"], rice["grams"], rice["kcal_per_100g"]) == ("一碗", 155, 116)
    assert (rice["confidence"], rice["shared"], rice["hard_to_estimate"]) == ("high", False, False)
    assert (pork["confidence"], pork["shared"], pork["hard_to_estimate"]) == ("medium", True, False)
    assert (nuts["confidence"], nuts["shared"], nuts["hard_to_estimate"]) == ("low", False, True)


def test_recognize_kcal_rounds_half_up(tmp_path: Path) -> None:
    """规格写"四舍五入"：162.5 → 163（不是银行家舍入的 162）。"""
    e = Env(tmp_path, FakeVision([item("馒头", 125, 130)]))
    r = recognize(e.alice())
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["kcal"] == 163


def test_recognize_hard_to_estimate_flags(tmp_path: Path) -> None:
    names = ["炸酱面", "蔬菜沙拉", "清蒸鱼", "黄油面包", "苹果"]
    e = Env(tmp_path, FakeVision([item(n) for n in names]))
    r = recognize(e.alice())
    assert r.status_code == 200, r.text
    assert [i["hard_to_estimate"] for i in r.json()["items"]] == [True, True, False, True, False]


def test_recognize_empty_result(tmp_path: Path) -> None:
    e = Env(tmp_path, FakeVision([]))
    r = recognize(e.alice())
    assert r.status_code == 200, r.text
    assert r.json() == {"items": [], "total_kcal": 0}


def test_recognize_runs_in_thread(env: Env) -> None:
    assert recognize(env.alice()).status_code == 200
    assert env.vision.in_loop == [False]


# ================================================================ 失败


def test_recognize_vision_error_502(tmp_path: Path) -> None:
    e = Env(tmp_path, FakeVision(fail=qwen().VisionError(RAW_MODEL_MSG)))
    r = recognize(e.alice())
    assert r.status_code == 502, r.text
    assert detail(r) == "vision_failed"
    assert "RAW-MODEL-REPLY" not in r.text
    assert "secret-xx81" not in r.text


def test_recognize_other_exception_not_leaked(tmp_path: Path) -> None:
    """规格缺口决议 6：任何异常都是 502 vision_failed，不透传原始消息。"""
    e = Env(tmp_path, FakeVision(fail=RuntimeError(RAW_MODEL_MSG)))
    c = TestClient(e.app, raise_server_exceptions=False)
    assert c.post("/api/login", json={"username": "alice", "password": PW_ALICE}).status_code == 200
    r = recognize(c)
    assert r.status_code == 502, r.text
    assert detail(r) == "vision_failed"
    assert "RAW-MODEL-REPLY" not in r.text
    assert "secret-xx81" not in r.text


# ================================================================ 不写数据 / 不写日志


def test_recognize_writes_nothing(env: Env) -> None:
    c = env.alice()
    before = env.counts()
    assert before.get("food_log") is not None
    food_before = c.get("/api/food").json()
    assert recognize(c, [jpeg(b"x"), png(b"y")], hint=HINT).status_code == 200
    assert env.counts() == before
    assert c.get("/api/food").json() == food_before


def test_failed_recognize_writes_nothing(tmp_path: Path) -> None:
    e = Env(tmp_path, FakeVision(fail=qwen().VisionError("x")))
    c = e.alice()
    before = e.counts()
    assert recognize(c, hint=HINT).status_code == 502
    assert e.counts() == before


def _secrets(imgs: list[bytes]) -> list[str]:
    out = ["HINT-MARKER-q7z3", "馒头只吃了一半", IMG_MARKER.decode()]
    out += [b64(i) for i in imgs]
    out += [b64(i)[:40] for i in imgs]
    return out


def test_photos_and_hint_not_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    e = Env(tmp_path, FakeVision([item("米饭")]))
    imgs = [jpeg(b"log-a"), png(b"log-b")]
    c = e.alice()
    assert recognize(c, imgs, hint=HINT).status_code == 200
    assert recognize(c, [jpeg(), b"GIF89a" + IMG_MARKER], hint=HINT).status_code == 422
    assert recognize(c, hint="饭" * 101 + "HINT-MARKER-q7z3").status_code == 422
    log_text = caplog.text + " ".join(str(rec.args) + str(rec.__dict__) for rec in caplog.records)
    for s in _secrets(imgs):
        assert s not in log_text, s


def test_failure_raw_message_not_logged(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    e = Env(tmp_path, FakeVision(fail=qwen().VisionError(RAW_MODEL_MSG)))
    imgs = [jpeg(b"fail-a")]
    assert recognize(e.alice(), imgs, hint=HINT).status_code == 502
    log_text = caplog.text + " ".join(str(rec.args) for rec in caplog.records)
    for s in [*_secrets(imgs), "RAW-MODEL-REPLY", "secret-xx81"]:
        assert s not in log_text, s


def test_photos_and_hint_not_in_database_file(env: Env) -> None:
    imgs = [jpeg(b"db-a"), png(b"db-b")]
    c = env.alice()
    assert recognize(c, imgs, hint=HINT).status_code == 200
    env.store.db.commit()
    data = env.db_bytes()
    assert IMG_MARKER not in data
    assert b"HINT-MARKER-q7z3" not in data
    assert HINT.encode() not in data
    for i in imgs:
        assert b64(i).encode() not in data
        assert b64(i)[:40].encode() not in data


# ================================================================ 每天 40 次


def _use_up(c: TestClient, n: int = LIMIT) -> None:
    for k in range(n):
        r = recognize(c)
        assert r.status_code == 200, (k, r.text)


def test_rate_limit_40_per_day(env: Env) -> None:
    c = env.alice()
    _use_up(c)
    r = recognize(c)
    assert r.status_code == 429, r.text
    assert detail(r) == "rate_limited"
    assert len(env.vision.calls) == LIMIT  # 超限时不调用识别


def test_rate_limit_per_web_user(env: Env) -> None:
    alice, bob, carol = env.alice(), env.bob(), env.carol()
    _use_up(alice)
    assert recognize(alice).status_code == 429
    # bob（另一个账号）和 carol（同一个账号的另一个网页用户）都不受影响
    assert recognize(bob).status_code == 200
    assert recognize(carol).status_code == 200


def test_rate_limit_resets_next_day(env: Env) -> None:
    c = env.alice()
    _use_up(c)
    assert recognize(c).status_code == 429
    env.clock.advance(hours=12)  # 上海 2026-11-21 00:00
    assert recognize(c).status_code == 200


def test_rate_limit_uses_account_timezone(env: Env) -> None:
    """UTC 15:30 = 上海 23:30 / 伦敦 15:30；推进 1 小时后上海换日，伦敦没有。"""
    env.clock.advance(hours=11, minutes=30)
    alice, bob = env.alice(), env.bob()
    _use_up(alice)
    _use_up(bob)
    assert recognize(alice).status_code == 429
    assert recognize(bob).status_code == 429
    env.clock.advance(hours=1)
    assert recognize(alice).status_code == 200  # 上海 11-21 00:30
    r = recognize(bob)  # 伦敦 11-20 16:30
    assert r.status_code == 429, r.text
    assert detail(r) == "rate_limited"
    env.clock.advance(hours=8)  # 伦敦 11-21 00:30
    assert recognize(bob).status_code == 200


def test_rate_limit_previous_day_not_counted(env: Env) -> None:
    """前一天用掉的次数不算到今天：昨天 39 次 + 今天 40 次都成功。"""
    c = env.alice()
    _use_up(c, LIMIT - 1)
    env.clock.advance(days=1)
    _use_up(c)
    assert recognize(c).status_code == 429


# ---------------------------------------------------------------- 判断顺序与计次（规格缺口决议 7）


def test_unavailable_before_validation(tmp_path: Path) -> None:
    e = Env(tmp_path, with_vision=False)
    r = recognize(e.alice(), raw_images=[])
    assert r.status_code == 503, r.text
    assert detail(r) == "vision_unavailable"


def test_validation_errors_not_counted(env: Env) -> None:
    c = env.alice()
    for _ in range(5):
        assert recognize(c, raw_images=[]).status_code == 422
        assert recognize(c, hint="饭" * 101).status_code == 422
    _use_up(c)
    assert recognize(c).status_code == 429


def test_validation_before_rate_limit(env: Env) -> None:
    c = env.alice()
    _use_up(c)
    r = recognize(c, [b"GIF89a" + IMG_MARKER])
    assert r.status_code == 422, r.text
    assert detail(r) == "invalid_image"
    assert recognize(c).status_code == 429


def test_unavailable_not_counted(tmp_path: Path) -> None:
    e = Env(tmp_path, with_vision=False)
    c = e.alice()
    for _ in range(LIMIT + 5):
        assert recognize(c).status_code == 503


def test_failed_calls_are_counted(tmp_path: Path) -> None:
    v = FakeVision(fail=qwen().VisionError("x"))
    e = Env(tmp_path, v)
    c = e.alice()
    for k in range(LIMIT):
        assert recognize(c).status_code == 502, k
    r = recognize(c)
    assert r.status_code == 429, r.text
    assert len(v.calls) == LIMIT
