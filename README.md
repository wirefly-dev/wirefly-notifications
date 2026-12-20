# Wirefly — Notifications

Tell your phone what happens at home, and let it answer. Five nodes:

- **ntfy** and **ntfy in**: publish to and subscribe to an [ntfy](https://ntfy.sh) topic, on ntfy.sh or your
  own server.
- **Gotify**: a message to a [Gotify](https://gotify.net) server.
- **Telegram** and **Telegram in**: a bot that sends texts, photos and files to a chat, and receives the
  messages and commands sent to it.

They need no Python package: Wirefly already has everything they use.

## Install

In Wirefly: **Manage palette** › **Install**, then either pick **Notifications** in the catalogue, or choose
*From git* and give this repository's address, `https://github.com/wirefly-dev/wirefly-notifications`. Then
**Preview**. The nodes appear in the palette's **Network** category.

## Nodes

![A door alert to ntfy, Telegram and Gotify; a Telegram bot answering /status](docs/nodes/notifications.png)

### ntfy

Sends `msg.payload` (a text) to **Topic** on **Server** (`https://ntfy.sh` by default). **Title**, **Priority**
(`min` to `urgent`) and **Tags** (comma-separated: emojis such as `warning`) are the defaults;
`msg.title`, `msg.priority` and `msg.tags` override them. An object payload uses ntfy's own fields:
`{"message", "title", "priority", "tags", "click", "actions", "attach"}`, so a notification can carry buttons.
**Token** is an access token of a protected topic. On ntfy.sh, anyone who knows a topic can read it: pick a
name nobody can guess.

### ntfy in

Subscribes to a topic and sends one message per notification published to it: `payload` the text, `topic`,
`title`, `priority`, `tags`, `ntfy` the whole event. It reconnects by itself and asks for what it missed.

### Gotify

Sends `msg.payload` to **Server** with an application token (**Token**, `${GOTIFY_TOKEN}` by default).
**Title** and **Priority** (0 to 10) can be overridden by `msg.title` and `msg.priority`; an object payload
takes `{"message", "title", "priority", "extras"}`.

### Telegram

Create a bot with [@BotFather](https://t.me/BotFather), keep its token in `TELEGRAM_TOKEN` (an **Env** node,
secret row), send `/start` to your bot, and put your chat id in **Chat** (**Telegram in** shows it as
`msg.chat_id`). The payload is a text, an image (bytes: sent as a photo, `msg.caption` under it) or other bytes
(a file named `msg.filename`). `msg.chat_id` overrides **Chat**. **Format** is `text`, `Markdown` or `HTML`;
**Silent** sends without a sound.

### Telegram in

Receives what is sent to the bot: `payload` the text (or a button's data, or a photo's caption), `topic` the
command (`/status` for `/status now`), `chat_id`, `from` (the sender's name) and `telegram` (the whole update).
**Allowed chats** lists the chat ids that may talk to it; messages of other chats are dropped (the status counts
them). Leave it empty only to find your own chat id.

Every node raises an error for a Catch node when the server refuses (wrong token, unknown chat) or cannot be
reached; the error never shows the token.

## Example flows

`examples/notifications.yaml` sends "The garage door is open" to ntfy, Telegram and Gotify, answers `/status`
on Telegram, and shows what is published to an ntfy topic. Set the tokens and the topics first.

```bash
cp examples/notifications.yaml <project>/flows/
```

## Test flows

`examples/tests` checks the nodes without any service: HTTP-in nodes of the same Wirefly play ntfy, Gotify and
Telegram's Bot API. Eight checks: sending to ntfy, subscribing, a priority out of range, Gotify with the right
and a wrong token, Telegram to a chat, without a chat, and a bot that drops a chat it does not know. **All
tests** turns green on the **Tests** page in a few seconds.

```bash
cp -r examples/tests/{flows,dashboard.yaml,wirefly.yaml} <project>/   # an empty project: they replace its flows
```

## Development

```bash
uv sync
uv run wirefly pack check
uv run ruff check . && uv run ruff format --check .
uv run pytest
uv run python scripts/build_test_flows.py   # writes examples/tests again after a change of its checks
```

The CI (`.github/workflows/ci.yml`) runs ruff, `wirefly pack check --head` and the tests against the newest
Wirefly release, on every push and every Monday.
