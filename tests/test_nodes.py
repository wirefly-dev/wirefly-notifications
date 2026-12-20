"""ntfy, Gotify and Telegram nodes against fake servers (httpx.MockTransport)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import ValidationError
from wirefly.testing import NodeHarness

import notification_nodes as nn
from notification_nodes import Gotify, Ntfy, NtfyIn, Telegram, TelegramIn

Handler = Callable[[httpx.Request], httpx.Response]


async def node(cls: type, handler: Handler, **config: Any) -> NodeHarness:
    h = NodeHarness(cls, config)
    await h.start()
    await h.node._client.aclose()
    h.node._client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return h


def recorder(answer: Any = None, status: int = 200) -> tuple[list[httpx.Request], Handler]:
    seen: list[httpx.Request] = []

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        return httpx.Response(status, json=answer if answer is not None else {"id": "abc"})

    return seen, handler


# ------------------------------------------------------------------ ntfy


async def test_ntfy_text_with_settings_and_msg_overrides() -> None:
    seen, handler = recorder()
    h = await node(Ntfy, handler, topic="house", title="Home", priority="high", tags="warning, house", token="tk_x")
    await h.input({"payload": "Door open", "title": "Garage"})
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://ntfy.sh" and seen[0].headers["authorization"] == "Bearer tk_x"
    assert body == {
        "topic": "house",
        "title": "Garage",
        "priority": 4,
        "tags": ["warning", "house"],
        "message": "Door open",
    }
    assert h.sent[0][1]["ntfy"] == {"id": "abc"} and h.status["color"] == "green"


async def test_ntfy_object_with_actions() -> None:
    seen, handler = recorder()
    h = await node(Ntfy, handler)
    actions = [{"action": "view", "label": "Open", "url": "https://x"}]
    await h.input({"payload": {"message": "m", "priority": "urgent", "actions": actions, "click": "https://y"}})
    body = json.loads(seen[0].content)
    assert body["priority"] == 5 and body["actions"] == actions and body["click"] == "https://y"
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize(
    ("payload", "error"),
    [
        (None, "a text"),
        ({"message": "m", "colour": 1}, "unknown field 'colour'"),
        ({"message": "m", "priority": 9}, "priority"),
        ({"message": "m", "tags": [1]}, "tags"),
        ({"message": "m", "actions": "x"}, "actions"),
    ],
)
async def test_ntfy_bad_input(payload: Any, error: str) -> None:
    h = await node(Ntfy, recorder()[1])
    with pytest.raises(ValueError, match=error):
        await h.input({"payload": payload})


async def test_ntfy_server_refusal_is_an_error() -> None:
    h = await node(Ntfy, recorder({"code": 40301, "error": "forbidden"}, 403)[1])
    with pytest.raises(ConnectionError, match="ntfy 403: forbidden"):
        await h.input({"payload": "x"})


async def test_ntfy_unreachable() -> None:
    def down(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    h = await node(Ntfy, down)
    with pytest.raises(ConnectionError, match="cannot reach ntfy"):
        await h.input({"payload": "x"})


@pytest.mark.parametrize("cfg", [{"server": "ntfy.sh"}, {"topic": "a b"}, {"topic": ""}, {"priority": "loud"}])
def test_ntfy_bad_config(cfg: dict) -> None:
    with pytest.raises(ValidationError):
        Ntfy.Config(**cfg)


async def test_ntfy_in_reads_the_stream_and_resumes(monkeypatch) -> None:
    monkeypatch.setattr(nn, "RETRY", 0.01)
    seen: list[httpx.Request] = []
    lines = [
        {"id": "1", "event": "open", "topic": "t"},
        {"id": "2", "event": "message", "topic": "t", "message": "hello", "title": "Hi", "priority": 4, "tags": ["a"]},
        {"id": "3", "event": "keepalive"},
    ]

    def handler(r: httpx.Request) -> httpx.Response:
        seen.append(r)
        body = "\n".join(json.dumps(x) for x in lines) + "\nnot json\n" if len(seen) == 1 else ""
        return httpx.Response(200, text=body)

    original = httpx.AsyncClient
    monkeypatch.setattr(nn.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    h = NodeHarness(NtfyIn, {"topic": "t"})
    await h.start()
    for _ in range(100):
        if len(seen) >= 2:
            break
        await asyncio.sleep(0.01)
    await h.stop()
    [(_, m)] = h.sent
    assert (m["payload"], m["topic"], m["title"], m["priority"], m["tags"]) == ("hello", "t", "Hi", 4, ["a"])
    assert seen[0].url.path == "/t/json" and seen[1].url.params["since"] == "2"


# ------------------------------------------------------------------ Gotify


async def test_gotify_sends_with_the_app_token() -> None:
    seen, handler = recorder({"id": 7})
    h = await node(Gotify, handler, server="https://g.example", token="AbC", priority=8)
    await h.input({"payload": "Washing done", "title": "Laundry"})
    body = json.loads(seen[0].content)
    assert str(seen[0].url) == "https://g.example/message" and seen[0].headers["x-gotify-key"] == "AbC"
    assert body == {"message": "Washing done", "title": "Laundry", "priority": 8}
    assert h.sent[0][1]["gotify"] == {"id": 7}


async def test_gotify_object_and_errors() -> None:
    seen, handler = recorder()
    h = await node(Gotify, handler)
    await h.input(
        {
            "payload": {
                "message": "**m**",
                "priority": 0,
                "extras": {"client::display": {"contentType": "text/markdown"}},
            }
        }
    )
    assert json.loads(seen[0].content)["extras"]["client::display"]["contentType"] == "text/markdown"
    for payload, error in (
        ({"message": "m", "priority": 11}, "0 to 10"),
        ({"message": "m", "x": 1}, "unknown field"),
        ({}, "message: a text"),
    ):
        with pytest.raises(ValueError, match=error):
            await h.input({"payload": payload})
    h2 = await node(
        Gotify,
        recorder(
            {"error": "Unauthorized", "errorCode": 401, "errorDescription": "you need to provide a valid access token"},
            401,
        )[1],
    )
    with pytest.raises(ConnectionError, match="Gotify 401: you need to provide a valid access token"):
        await h2.input({"payload": "x"})


# ------------------------------------------------------------------ Telegram


async def test_telegram_text_and_chat_override() -> None:
    seen, handler = recorder({"ok": True, "result": {"message_id": 5}})
    h = await node(Telegram, handler, token="123:abc", chat="42", parse_mode="HTML", silent=True)
    await h.input({"payload": "<b>Hi</b>"})
    await h.input({"payload": "again", "chat_id": -1001})
    first, second = (json.loads(r.content) for r in seen)
    assert seen[0].url.path == "/bot123:abc/sendMessage"
    assert first == {"chat_id": "42", "disable_notification": True, "text": "<b>Hi</b>", "parse_mode": "HTML"}
    assert second["chat_id"] == -1001
    assert h.sent[0][1]["telegram"] == {"message_id": 5}


async def test_telegram_photo_and_document() -> None:
    seen, handler = recorder({"ok": True, "result": {"message_id": 6}})
    h = await node(Telegram, handler, chat="42")
    await h.input({"payload": b"\xff\xd8\xff image", "caption": "Front door"})
    await h.input({"payload": b"a,b\n1,2\n", "filename": "data.csv"})
    assert seen[0].url.path.endswith("/sendPhoto") and b'name="photo"; filename="photo.jpg"' in seen[0].content
    assert b"Front door" in seen[0].content
    assert seen[1].url.path.endswith("/sendDocument") and b'filename="data.csv"' in seen[1].content


@pytest.mark.parametrize(
    ("msg", "cfg", "error"),
    [
        ({"payload": "x"}, {}, "no chat"),
        ({"payload": "  "}, {"chat": "1"}, "empty message"),
        ({"payload": {"text": "x", "photo": 1}}, {"chat": "1"}, "unknown field"),
        ({"payload": {"text": "x", "parse_mode": "rtf"}}, {"chat": "1"}, "parse_mode"),
        ({"payload": ["x"]}, {"chat": "1"}, "a text"),
    ],
)
async def test_telegram_bad_input(msg: dict, cfg: dict, error: str) -> None:
    h = await node(Telegram, recorder()[1], **cfg)
    with pytest.raises(ValueError, match=error):
        await h.input(msg)


async def test_telegram_refusal_names_telegrams_words_not_the_token() -> None:
    h = await node(
        Telegram,
        recorder({"ok": False, "error_code": 400, "description": "Bad Request: chat not found"}, 400)[1],
        token="123:SECRET",
        chat="1",
    )
    with pytest.raises(ConnectionError, match="Telegram 400: Bad Request: chat not found"):
        await h.input({"payload": "x"})

    def down(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused to https://api.telegram.org/bot123:SECRET/sendMessage")

    h2 = await node(Telegram, down, token="123:SECRET", chat="1")
    with pytest.raises(ConnectionError) as info:
        await h2.input({"payload": "x"})
    assert "SECRET" not in str(info.value)


async def test_telegram_in_polls_filters_and_answers_buttons(monkeypatch) -> None:
    monkeypatch.setattr(nn, "EMPTY_WAIT", 0.01)
    calls: list[dict] = []
    updates = [
        {
            "update_id": 10,
            "message": {
                "chat": {"id": 42},
                "from": {"first_name": "Ada", "last_name": "L"},
                "text": "/start@my_bot now",
            },
        },
        {"update_id": 11, "message": {"chat": {"id": 99}, "from": {"first_name": "Eve"}, "text": "let me in"}},
        {
            "update_id": 12,
            "callback_query": {"data": "open", "from": {"username": "ada"}, "message": {"chat": {"id": 42}}},
        },
        {"update_id": 13, "message": {"chat": {"id": 42}, "from": {}, "photo": [], "caption": "look"}},
    ]

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(json.loads(r.content))
        return httpx.Response(200, json={"ok": True, "result": updates if len(calls) == 1 else []})

    original = httpx.AsyncClient
    monkeypatch.setattr(nn.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))
    h = NodeHarness(TelegramIn, {"token": "1:a", "allowed": "42"})
    await h.start()
    for _ in range(100):
        if len(calls) >= 2:
            break
        await asyncio.sleep(0.01)
    await h.stop()
    got = [(m["payload"], m["topic"], m["chat_id"], m["from"]) for _, m in h.sent]
    assert got == [("/start@my_bot now", "/start", 42, "Ada L"), ("open", "", 42, "ada"), ("look", "", 42, "")]
    assert calls[1]["offset"] == 14 and "1 dropped" in h.status["text"]


def test_telegram_in_bad_allowed() -> None:
    with pytest.raises(ValidationError):
        TelegramIn.Config(allowed="42, everyone")
    TelegramIn.Config(allowed="42, -1001, @mychannel")
