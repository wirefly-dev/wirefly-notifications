"""Notifications: send to ntfy, Gotify and Telegram, and receive from ntfy and Telegram."""

from __future__ import annotations

import asyncio
import json
from typing import Any, Literal

import httpx
from pydantic import field_validator
from wirefly.node import Field, Msg, Node, SendFn

PRIORITIES = {"min": 1, "low": 2, "default": 3, "high": 4, "urgent": 5, "max": 5}
RETRY = 5.0  # seconds before reconnecting a subscription that failed
EMPTY_WAIT = 1.0  # seconds before asking Telegram again when it answered nothing at once


def _url(v: str) -> str:
    v = v.strip().rstrip("/")
    if not v.startswith(("http://", "https://")):
        raise ValueError("an http:// or https:// address")
    return v


def _text(v: Any, what: str) -> str:
    if v is None or isinstance(v, dict | list | bytes | bytearray):
        raise ValueError(f"{what}: a text, got {type(v).__name__}")
    return str(v)


def _priority(v: Any) -> int:
    if isinstance(v, str) and v.strip().lower() in PRIORITIES:
        return PRIORITIES[v.strip().lower()]
    if isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= 5:
        return v
    raise ValueError(f"priority: 1 to 5, or min, low, default, high, urgent, got {v!r}")


def _tags(v: Any) -> list[str]:
    if isinstance(v, str):
        return [t.strip() for t in v.split(",") if t.strip()]
    if isinstance(v, list) and all(isinstance(t, str) for t in v):
        return v
    raise ValueError(f"tags: a list of texts, or comma-separated, got {v!r}")


def _check(r: httpx.Response, service: str) -> Any:
    """The JSON answer, or a ConnectionError naming the service's own message."""
    try:
        body = r.json()
    except ValueError:
        body = None
    if r.status_code >= 400 or (isinstance(body, dict) and body.get("ok") is False):
        detail = ""
        if isinstance(body, dict):
            detail = body.get("description") or body.get("errorDescription") or body.get("error") or ""
            if isinstance(detail, dict):
                detail = detail.get("message", "")
        raise ConnectionError(f"{service} {r.status_code}: {detail or r.text[:200] or r.reason_phrase}")
    return body


class _Http(Node):
    """A node with an httpx client, closed when it stops."""

    _client: httpx.AsyncClient

    async def on_start(self) -> None:
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(20, read=None if self.inputs == 0 else 20))

    async def on_stop(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, url: str, service: str, **kw: Any) -> Any:
        try:
            r = await self._client.request(method, url, **kw)
        except httpx.HTTPError as exc:
            raise ConnectionError(f"cannot reach {service}: {exc}") from None
        return _check(r, service)


# ------------------------------------------------------------------ ntfy


class _NtfyConfig(Node.Config):
    server: str = Field(default="https://ntfy.sh", title="Server")
    topic: str = Field(default="wirefly", title="Topic", check="required", max_length=64)
    token: str = Field(default="", title="Token", max_length=500, json_schema_extra={"format": "password"})

    @field_validator("server")
    @classmethod
    def _server(cls, v: str) -> str:
        return _url(v)

    @field_validator("topic")
    @classmethod
    def _topic(cls, v: str) -> str:
        if not v or not all(c.isalnum() or c in "-_" for c in v):
            raise ValueError("letters, digits, - and _")
        return v


class Ntfy(_Http):
    """Sends a notification to phones and computers subscribed to an ntfy topic (ntfy.sh, or your own server).

    ### Inputs
    - `payload` a text — the message. `msg.title`, `msg.priority`, `msg.tags`, `msg.click` override the settings.
    - `payload` an object — `{"message", "title", "priority", "tags", "click", "actions", "attach"}`, as ntfy
      takes them; what is missing comes from the settings.

    ### Outputs
    - **Output** — the message, with `msg.ntfy` = ntfy's answer (`id`, `time`…).

    ### Configuration
    - **Server** — `https://ntfy.sh` (default) or your own ntfy server.
    - **Topic** — the topic the phones subscribe to. On ntfy.sh anyone who knows it can read it: pick one hard
      to guess, or use a token.
    - **Token** — an access token (`tk_…`) for a protected topic; empty for none. `${NTFY_TOKEN}` reads it from
      an **Env** node.
    - **Title**, **Priority** (`min` to `urgent`), **Tags** (comma-separated, emoji names such as `warning`).

    ### Details
    - `actions` are ntfy's buttons: `[{"action": "view", "label": "Open", "url": "https://…"}]`, or `http`
      actions that call a Wirefly HTTP in node back.
    - An error of the server (a wrong token, a topic refused) is the node's error, for a Catch node.
    """

    type = "ntfy"
    label = "ntfy"
    category = "network"
    icon = "bell-ring"
    color = "#317f6f"

    class Config(_NtfyConfig):
        title: str = Field(default="", title="Title", max_length=250)
        priority: Literal["min", "low", "default", "high", "urgent"] = Field(default="default", title="Priority")
        tags: str = Field(default="", title="Tags", hint="comma-separated: warning, house")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        c = self.config
        p = msg.get("payload")
        body: dict[str, Any] = {"topic": c.topic}
        if c.title:
            body["title"] = c.title
        body["priority"] = PRIORITIES[c.priority]
        if c.tags:
            body["tags"] = _tags(c.tags)
        given = dict(p) if isinstance(p, dict) else {"message": _text(p, "payload")}
        for key in ("title", "priority", "tags", "click"):
            if key not in given and msg.get(key) is not None:
                given[key] = msg[key]
        unknown = set(given) - {
            "message",
            "title",
            "priority",
            "tags",
            "click",
            "actions",
            "attach",
            "filename",
            "icon",
        }
        if unknown:
            raise ValueError(f"unknown field {min(unknown)!r} for ntfy")
        for key, v in given.items():
            if key == "priority":
                body[key] = _priority(v)
            elif key == "tags":
                body[key] = _tags(v)
            elif key == "actions":
                if not isinstance(v, list) or not all(isinstance(a, dict) for a in v):
                    raise ValueError("actions: a list of objects, such as {'action': 'view', 'label': ..., 'url': ...}")
                body[key] = v
            else:
                body[key] = _text(v, key)
        headers = {"Authorization": f"Bearer {c.token}"} if c.token else {}
        answer = await self._call("POST", c.server, "ntfy", json=body, headers=headers)
        self.status("green", f"sent · {body.get('title') or body.get('message', '')}"[:60])
        await send({**msg, "ntfy": answer})


class NtfyIn(_Http):
    """Receives the notifications of an ntfy topic: phone buttons, other apps, anything published to it.

    ### Outputs
    - **Output** — one message per notification: `payload` the message, `topic` the ntfy topic, `title`,
      `priority`, `tags`, and `msg.ntfy` the whole notification.

    ### Configuration
    - **Server**, **Topic**, **Token** — as in the ntfy node.

    ### Details
    - The node keeps a connection open to the server and reconnects after a failure, picking up what was
      published meanwhile (ntfy keeps messages 12 hours by default).
    - The status is green while connected, red while it waits to reconnect.
    """

    type = "ntfy-in"
    label = "ntfy in"
    category = "network"
    icon = "bell-ring"
    color = "#317f6f"
    inputs = 0

    class Config(_NtfyConfig):
        pass

    async def on_start(self) -> None:
        await super().on_start()
        self._since: str | None = None
        self.create_task(self._listen())

    async def _listen(self) -> None:
        c = self.config
        headers = {"Authorization": f"Bearer {c.token}"} if c.token else {}
        while True:
            try:
                params = {"since": self._since} if self._since else {}
                async with self._client.stream(
                    "GET", f"{c.server}/{c.topic}/json", params=params, headers=headers
                ) as r:
                    if r.status_code >= 400:
                        await r.aread()
                        _check(r, "ntfy")
                    self.status("green", f"listening to {c.topic}")
                    async for line in r.aiter_lines():
                        await self._line(line)
            except (httpx.HTTPError, ConnectionError) as exc:
                self.status("red", f"{exc}"[:120])
            await asyncio.sleep(RETRY)

    async def _line(self, line: str) -> None:
        try:
            event = json.loads(line)
        except ValueError:
            return
        if not isinstance(event, dict) or event.get("event") != "message":
            return
        self._since = event.get("id") or self._since
        await self.send(
            self.new_message(
                event.get("message", ""),
                topic=event.get("topic", ""),
                title=event.get("title"),
                priority=event.get("priority", 3),
                tags=event.get("tags", []),
                ntfy=event,
            )
        )


# ------------------------------------------------------------------ Gotify


class Gotify(_Http):
    """Sends a notification to a Gotify server, which pushes it to its Android app and web page.

    ### Inputs
    - `payload` a text — the message; `msg.title` and `msg.priority` override the settings.
    - `payload` an object — `{"message", "title", "priority", "extras"}`.

    ### Outputs
    - **Output** — the message, with `msg.gotify` = Gotify's answer (`id`, `date`…).

    ### Configuration
    - **Server** — the Gotify server, such as `https://gotify.example.com`.
    - **App token** — the token of a Gotify application (Apps › Create). `${GOTIFY_TOKEN}` reads it from an
      **Env** node.
    - **Title**, **Priority** — 0 to 10; Gotify's app makes a sound from 4 and shows a pop-up from 8.

    ### Details
    - `extras` are Gotify's: `{"client::display": {"contentType": "text/markdown"}}` for Markdown, or
      `{"client::notification": {"click": {"url": "https://…"}}}` to open a page.
    """

    type = "gotify"
    label = "Gotify"
    category = "network"
    icon = "bell"
    color = "#3daee9"

    class Config(Node.Config):
        server: str = Field(default="http://localhost:8080", title="Server")
        token: str = Field(
            default="${GOTIFY_TOKEN}", title="App token", max_length=500, json_schema_extra={"format": "password"}
        )
        title: str = Field(default="Wirefly", title="Title", max_length=250)
        priority: int = Field(default=5, ge=0, le=10, title="Priority")

        @field_validator("server")
        @classmethod
        def _server(cls, v: str) -> str:
            return _url(v)

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        c = self.config
        p = msg.get("payload")
        given = dict(p) if isinstance(p, dict) else {"message": _text(p, "payload")}
        unknown = set(given) - {"message", "title", "priority", "extras"}
        if unknown:
            raise ValueError(f"unknown field {min(unknown)!r} for Gotify")
        body: dict[str, Any] = {
            "message": _text(given.get("message"), "message"),
            "title": _text(given.get("title", msg.get("title") or c.title), "title"),
        }
        prio = given.get("priority", msg.get("priority", c.priority))
        if isinstance(prio, bool) or not isinstance(prio, int) or not 0 <= prio <= 10:
            raise ValueError(f"priority: 0 to 10, got {prio!r}")
        body["priority"] = prio
        if "extras" in given:
            if not isinstance(given["extras"], dict):
                raise ValueError("extras: an object")
            body["extras"] = given["extras"]
        answer = await self._call("POST", f"{c.server}/message", "Gotify", json=body, headers={"X-Gotify-Key": c.token})
        self.status("green", f"sent · {body['title']}"[:60])
        await send({**msg, "gotify": answer})


# ------------------------------------------------------------------ Telegram


class _Bot(_Http):
    API = "https://api.telegram.org"

    class Config(Node.Config):
        token: str = Field(
            default="${TELEGRAM_TOKEN}", title="Bot token", max_length=200, json_schema_extra={"format": "password"}
        )
        api: str = Field(default="", title="API URL", hint="tests only: empty for Telegram's")

        @field_validator("api")
        @classmethod
        def _api(cls, v: str) -> str:
            return _url(v) if v.strip() else ""

    def _method(self, name: str) -> str:
        return f"{self.config.api or self.API}/bot{self.config.token}/{name}"

    async def _bot(self, name: str, **kw: Any) -> Any:
        try:
            r = await self._client.post(self._method(name), **kw)
        except httpx.HTTPError as exc:
            # the URL holds the token: name the method, not the URL
            raise ConnectionError(f"cannot reach Telegram ({name}): {type(exc).__name__}") from None
        return _check(r, "Telegram")["result"]


class Telegram(_Bot):
    """Sends a message, a photo or a document to a Telegram chat, through your bot.

    ### Inputs
    - `payload` a text — a message. `msg.chat_id` overrides **Chat** (answer the chat a Telegram in node heard).
    - `payload` bytes — a photo (JPEG, PNG) or, with `msg.filename`, a document; `msg.caption` is its caption.
    - `payload` an object — `{"text", "chat_id", "parse_mode", "silent"}`.

    ### Outputs
    - **Output** — the message, with `msg.telegram` = the message Telegram sent (`message_id`, `chat`…).

    ### Configuration
    - **Bot token** — from @BotFather (`123456:ABC…`). `${TELEGRAM_TOKEN}` (default) reads it from an **Env**
      node.
    - **Chat** — the chat id: yours, a group's (negative), or `@channel`. Send a message to the bot and look at
      `msg.chat_id` in a Telegram in node to find it.
    - **Format** — `text` (default), `Markdown` or `HTML`.
    - **Silent** — delivers without a sound.

    ### Details
    - Telegram's refusals (a wrong token, a chat the bot cannot write to, a message too long) are the node's
      error, with Telegram's own words, for a Catch node.
    """

    type = "telegram"
    label = "Telegram"
    category = "network"
    icon = "send"
    color = "#2aabee"

    class Config(_Bot.Config):
        chat: str = Field(default="", title="Chat", hint="chat id, or @channel")
        parse_mode: Literal["text", "Markdown", "HTML"] = Field(default="text", title="Format")
        silent: bool = Field(default=False, title="Silent")

    async def on_message(self, msg: Msg, send: SendFn) -> None:
        c = self.config
        p = msg.get("payload")
        given = dict(p) if isinstance(p, dict) else {}
        unknown = set(given) - {"text", "chat_id", "parse_mode", "silent"}
        if unknown:
            raise ValueError(f"unknown field {min(unknown)!r} for Telegram")
        chat = given.get("chat_id", msg.get("chat_id") or c.chat)
        if chat in (None, "") or isinstance(chat, bool) or not isinstance(chat, int | str):
            raise ValueError("no chat: set Chat, or msg.chat_id")
        data: dict[str, Any] = {"chat_id": chat, "disable_notification": bool(given.get("silent", c.silent))}
        mode = given.get("parse_mode", c.parse_mode)
        if mode not in ("text", "Markdown", "MarkdownV2", "HTML"):
            raise ValueError(f"parse_mode: text, Markdown or HTML, got {mode!r}")
        if isinstance(p, bytes | bytearray):
            if msg.get("caption") is not None:
                data["caption"] = _text(msg["caption"], "caption")
            if mode != "text":
                data["parse_mode"] = mode
            name = msg.get("filename")
            method, field = ("sendDocument", "document") if name else ("sendPhoto", "photo")
            files = {field: (str(name or "photo.jpg"), bytes(p))}
            sent = await self._bot(
                method,
                data={k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in data.items()},
                files=files,
            )
        else:
            text = _text(given["text"] if "text" in given else p, "text")
            if not text.strip():
                raise ValueError("an empty message")
            data["text"] = text
            if mode != "text":
                data["parse_mode"] = mode
            sent = await self._bot("sendMessage", json=data)
        self.status("green", f"sent to {chat}")
        await send({**msg, "telegram": sent})


class TelegramIn(_Bot):
    """Receives what people send to your bot: texts, commands, photos, button presses.

    ### Outputs
    - **Output** — one message per update: `payload` the text (or the caption, or the button's data),
      `topic` the command (`/start`) or empty, `chat_id` (to answer with a Telegram node), `from` the sender's
      name, and `msg.telegram` the whole update.

    ### Configuration
    - **Bot token** — as in the Telegram node.
    - **Allowed chats** — the chat ids that may talk to the bot, comma-separated; empty lets everyone in.
      Anyone can find a bot: set it before wiring the bot to anything that acts.

    ### Details
    - The node asks Telegram for new updates (long polling); a bot can have one reader: two Telegram in
      nodes, or another program, on the same bot take updates from each other.
    - Updates of chats not allowed are dropped; the status counts them.
    """

    type = "telegram-in"
    label = "Telegram in"
    category = "network"
    icon = "send"
    color = "#2aabee"
    inputs = 0
    POLL = 30  # seconds Telegram holds a request when there is nothing new

    class Config(_Bot.Config):
        allowed: str = Field(default="", title="Allowed chats", hint="chat ids, comma-separated; empty: anyone")

        @field_validator("allowed")
        @classmethod
        def _allowed(cls, v: str) -> str:
            for part in v.split(","):
                part = part.strip()
                if part and not part.lstrip("-").isdigit() and not part.startswith("@"):
                    raise ValueError(f"{part!r}: a chat id such as 123456789")
            return v

    async def on_start(self) -> None:
        await super().on_start()
        self._offset = 0
        self._dropped = 0
        self.create_task(self._listen())

    def _allowed_chats(self) -> set[str]:
        return {p.strip() for p in self.config.allowed.split(",") if p.strip()}

    async def _listen(self) -> None:
        while True:
            try:
                updates = await self._bot(
                    "getUpdates",
                    json={"offset": self._offset, "timeout": self.POLL},
                    timeout=self.POLL + 10,
                )
                self.status("green", "listening" + (f" · {self._dropped} dropped" if self._dropped else ""))
                for u in updates if isinstance(updates, list) else []:
                    self._offset = max(self._offset, int(u.get("update_id", 0)) + 1)
                    await self._update(u)
                if not updates:  # a long poll answered at once: don't spin
                    await asyncio.sleep(EMPTY_WAIT)
            except (ConnectionError, ValueError, TypeError, KeyError) as exc:
                self.status("red", f"{exc}"[:120])
                await asyncio.sleep(RETRY)

    async def _update(self, u: dict[str, Any]) -> None:
        m = u.get("message") or u.get("edited_message") or u.get("channel_post")
        data = None
        if m is None and isinstance(u.get("callback_query"), dict):
            q = u["callback_query"]
            m, data = q.get("message") or {}, q.get("data")
            sender = q.get("from") or {}
        else:
            sender = (m or {}).get("from") or {}
        if not isinstance(m, dict):
            return
        chat = (m.get("chat") or {}).get("id")
        allowed = self._allowed_chats()
        if allowed and str(chat) not in allowed and f"@{(m.get('chat') or {}).get('username')}" not in allowed:
            self._dropped += 1
            return
        text = data if data is not None else m.get("text") or m.get("caption") or ""
        topic = text.split()[0].split("@")[0] if text.startswith("/") else ""
        name = " ".join(x for x in (sender.get("first_name"), sender.get("last_name")) if x) or sender.get(
            "username", ""
        )
        await self.send(self.new_message(text, topic=topic, chat_id=chat, **{"from": name}, telegram=u))


NODES = [Ntfy, NtfyIn, Gotify, Telegram, TelegramIn]
