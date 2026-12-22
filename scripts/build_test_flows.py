"""Writes examples/tests: the test flows of the pack, run in a real Wirefly (tests/test_flows.py).

No real service: HTTP-in nodes of the same Wirefly play ntfy, Gotify and Telegram's Bot API, and the nodes
are pointed at them. A fake server that receives a message passes it to the check too, so a check sees both
what the node sent out and what the server got. Each check is a small flow ending in a Function that gathers what
arrives and decides after SETTLE seconds, a Light on the Tests page, and a link to the Summary tab.

    uv run python scripts/build_test_flows.py
"""

from __future__ import annotations

import json
import shutil
import textwrap
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent / "examples" / "tests"
CHANNEL = "notifications-tests-results"
BASE = "http://127.0.0.1:${WIREFLY_PORT:-1890}"  # the pytest sets WIREFLY_PORT, `wirefly run` too

TABS = {"ntfy": "ntfy", "gotify": "Gotify", "telegram": "Telegram"}


@dataclass
class Check:
    tab: str
    slug: str
    label: str
    nodes: list[dict[str, Any]]  # ids local to the check; a wire to "check" reaches the deciding Function
    verdict: str  # body of verdict(msgs) -> (ok, shown)


def n(id_: str, type_: str, x: int, dy: int, config: dict[str, Any] | None = None, to: list[str] | None = None) -> dict:
    return {"id": id_, "type": type_, "x": x, "y": dy, "config": config or {}, "wires": [to] if to is not None else []}


def inject(payload: Any, to: str, x: int = 0, dy: int = 0, id_: str = "in") -> dict:
    return n(
        id_,
        "inject",
        x,
        dy,
        {
            "name": "send",
            "once": True,
            "payload": payload if isinstance(payload, str) else json.dumps(payload),
        },
        [to],
    )


def fn(id_: str, code: str, to: list[str], x: int, dy: int = 0) -> dict:
    body = textwrap.indent(textwrap.dedent(code).strip(), "    ")
    return n(id_, "function", x, dy, {"name": id_, "code": f"def on_message(msg, send):\n{body}\n"}, to)


# a fake server: HTTP-in routes into a Function that answers like the service and copies the request to the check
def server(name: str, routes: list[tuple[str, str]], answer: str, dy: int = 120) -> tuple[str, list[dict]]:
    root = f"/fake-{name}"
    code = f"""\
got = {{"path": msg["req"]["path"], "headers": msg["req"]["headers"], "body": msg["payload"], "query": msg["req"]["query"]}}
{answer}
send([msg, {{"payload": got, "topic": "server"}}])
return None"""
    return BASE + root, [
        *(
            n(f"ep{i}", "http-in", 230, dy + 60 * i, {"method": m, "url": root + p}, ["answer"])
            for i, (m, p) in enumerate(routes)
        ),
        {
            **(a := fn("answer", code, ["resp"], 460, dy + 60)),
            "wires": [["resp"], []],
            "config": {**a["config"], "outputs": 2},
        },
        n("resp", "http-response", 690, dy + 60, {}, None),
    ]


def wire_server(nodes: list[dict]) -> list[dict]:
    """The fake server's second output goes to the check."""
    for nd in nodes:
        if nd["id"] == "answer":
            nd["wires"] = [["resp"], ["check"]]
            nd["config"]["outputs"] = 2
    return nodes


NTFY_OK = 'msg["payload"] = {"id": "m1", "event": "message"}'
GOTIFY_OK = """\
if msg["req"]["headers"].get("x-gotify-key") != "app-token":
    msg["statusCode"] = 401
    msg["payload"] = {"error": "Unauthorized", "errorCode": 401, "errorDescription": "you need to provide a valid access token"}
else:
    msg["payload"] = {"id": 7}"""
TELEGRAM_OK = """\
if "/bot123:test/" not in msg["req"]["path"]:
    msg["statusCode"] = 401
    msg["payload"] = {"ok": False, "error_code": 401, "description": "Unauthorized"}
elif msg["req"]["path"].endswith("/getUpdates"):
    first = not globals().get("served")  # not the context, which a restart keeps
    globals()["served"] = True
    updates = [
        {"update_id": 5, "message": {"chat": {"id": 42}, "from": {"first_name": "Ada"}, "text": "/lights on"}},
        {"update_id": 6, "message": {"chat": {"id": 66}, "from": {"first_name": "Eve"}, "text": "hello"}},
    ]
    msg["payload"] = {"ok": True, "result": updates if first else []}
else:
    msg["payload"] = {"ok": True, "result": {"message_id": 1}}"""
NTFY_STREAM = """\
import json
lines = [{"id": "1", "event": "open", "topic": "t"}, {"id": "2", "event": "message", "topic": "t", "message": "door open", "priority": 5}]
msg["payload"] = "\\n".join(json.dumps(x) for x in lines) + "\\n" if not globals().get("served") else ""
globals()["served"] = True  # not the context, which a restart keeps
msg["headers"] = {"content-type": "application/x-ndjson"}"""


def sender(type_: str, payload: Any, server_routes, answer: str, name: str, **config: Any) -> list[dict]:
    url, fake = server(name, server_routes, answer)
    key = "api" if type_ == "telegram" else "server"
    return [
        inject(payload, "node"),
        {**n("node", type_, 230, 0, {key: url, **config}), "wires": [["check"]]},
        n("catch", "catch", 460, 60, {"scope": "selected nodes", "nodes": ["node"]}, ["check"]),
        *wire_server(fake),
    ]


def receiver(type_: str, server_routes, answer: str, name: str, **config: Any) -> list[dict]:
    url, fake = server(name, server_routes, answer)
    key = "api" if type_ == "telegram-in" else "server"
    return [{**n("node", type_, 230, 0, {key: url, **config}), "wires": [["check"]]}, *fake]


ONLY = "out = [m for m in msgs if m.get('topic') != 'server']\ngot = [m['payload'] for m in msgs if m.get('topic') == 'server']\n"
ERR = "shown = [m.get('error', {}).get('message', 'no error') for m in msgs if 'error' in m]\n"
NTFY = [("POST", "")]
GOTIFY = [("POST", "/message")]
TELEGRAM_SEND = [("POST", "/bot123:test/sendMessage"), ("POST", "/bot123:test/sendPhoto")]
TELEGRAM_POLL = [("POST", "/bot123:test/getUpdates")]

CHECKS = [
    Check(
        "ntfy",
        "send",
        "A text goes to the topic",
        sender(
            "ntfy",
            '"Door open"',
            NTFY,
            NTFY_OK,
            "ntfy-send",
            topic="house",
            title="Home",
            priority="high",
            tags="warning",
        ),
        ONLY
        + "b = got[0]['body'] if got else {}\nreturn len(out) == 1 and out[0]['ntfy']['id'] == 'm1' and b == {'topic': 'house', 'title': 'Home', 'priority': 4, 'tags': ['warning'], 'message': 'Door open'}, (b, out)",
    ),
    Check(
        "ntfy",
        "receive",
        "A subscription gets the topic's messages",
        receiver("ntfy-in", [("GET", "/t/json")], NTFY_STREAM, "ntfy-in", topic="t"),
        "return len(msgs) >= 1 and msgs[0]['payload'] == 'door open' and msgs[0]['priority'] == 5, msgs",
    ),
    Check(
        "ntfy",
        "bad-priority",
        "A priority out of range is an error",
        sender("ntfy", {"message": "x", "priority": 9}, NTFY, NTFY_OK, "ntfy-bad"),
        ERR + "return len(shown) == 1 and 'priority' in shown[0], shown",
    ),
    Check(
        "gotify",
        "send",
        "A message goes with the app token",
        sender(
            "gotify", '"Washing done"', GOTIFY, GOTIFY_OK, "gotify-send", token="app-token", title="Laundry", priority=8
        ),
        ONLY
        + "b = got[0]['body'] if got else {}\nreturn len(out) == 1 and b == {'message': 'Washing done', 'title': 'Laundry', 'priority': 8}, (b, out)",
    ),
    Check(
        "gotify",
        "bad-token",
        "A wrong app token is an error",
        sender("gotify", '"x"', GOTIFY, GOTIFY_OK, "gotify-token", token="wrong"),
        ERR + "return len(shown) == 1 and 'Gotify 401: you need to provide a valid access token' in shown[0], shown",
    ),
    Check(
        "telegram",
        "send",
        "A text goes to the chat",
        sender(
            "telegram",
            '"<b>Hi</b>"',
            TELEGRAM_SEND,
            TELEGRAM_OK,
            "tg-send",
            token="123:test",
            chat="42",
            parse_mode="HTML",
        ),
        ONLY
        + "b = got[0]['body'] if got else {}\nreturn len(out) == 1 and b['chat_id'] == '42' and b['text'] == '<b>Hi</b>' and b['parse_mode'] == 'HTML', (b, out)",
    ),
    Check(
        "telegram",
        "no-chat",
        "No chat is an error",
        sender("telegram", '"x"', TELEGRAM_SEND, TELEGRAM_OK, "tg-nochat", token="123:test"),
        ERR + "return len(shown) == 1 and 'no chat' in shown[0], shown",
    ),
    Check(
        "telegram",
        "receive",
        "Messages of allowed chats come in, others are dropped",
        receiver("telegram-in", TELEGRAM_POLL, TELEGRAM_OK, "tg-in", token="123:test", allowed="42"),
        "return [(m['payload'], m['topic'], m['chat_id']) for m in msgs] == [('/lights on', '/lights', 42)], msgs",
    ),
]

CHECK_CODE = """\
import asyncio

LABEL = {label!r}
SETTLE = 3.0


def verdict(msgs):
{verdict}


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {{}}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {{shown!r}}"[:120])
    await send({{"payload": shown, "ok": ok, "topic": LABEL}})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
"""

SUMMARY_CODE = '''\
TOTAL = {total}


def on_message(msg, send):
    """Counts the results of the checks (one per Light of the Tests page)."""
    results = context.get("results", {{}})
    results[msg["topic"]] = bool(msg.get("ok"))
    context.set("results", results)
    failed = sorted(k for k, ok in results.items() if not ok)
    passed = sum(results.values())
    ok = passed == TOTAL
    text = f"{{passed}}/{{TOTAL}} passed"
    if failed:
        text += " — failed: " + ", ".join(failed)
    elif len(results) < TOTAL:
        text += f" — {{TOTAL - len(results)}} waiting"
    node.status("green" if ok else ("red" if failed else "blue"), text[:120])
    return {{"payload": text, "ok": ok, "topic": "All tests"}}
'''


def dump(path: Path, data: Any) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110))


def build() -> None:
    if ROOT.exists():
        shutil.rmtree(ROOT)
    flows_dir = ROOT / "flows"
    flows_dir.mkdir(parents=True)
    layouts = [
        {"id": "notifications-summary-light", "x": 0, "y": 0, "w": 3, "h": 1},
        {"id": "notifications-summary-text", "x": 3, "y": 0, "w": 9, "h": 1},
    ]
    order = ["notifications-summary"]
    for tab, title in TABS.items():
        (flows_dir / tab).mkdir()
        nodes = [n(f"{tab}-report", "link-out", 1380, -90, {"name": "to the summary", "channel": CHANNEL})]
        y = 0
        for c in [c for c in CHECKS if c.tab == tab]:
            base = f"{tab}-{c.slug}"
            label = f"{title} · {c.label}"
            check_id, light_id = f"{base}-check", f"{base}-light"
            local = {node["id"]: f"{base}-{node['id']}" for node in c.nodes} | {"check": check_id}
            for node in c.nodes:
                node = yaml.safe_load(yaml.safe_dump(node))  # a copy
                node["id"] = local[node["id"]]
                node["y"] += y
                node["wires"] = [[local[w] for w in out] for out in node["wires"]]
                if node["type"] == "catch":
                    node["config"]["nodes"] = [local[i] for i in node["config"]["nodes"]]
                nodes.append(node)
            (flows_dir / tab / f"{base}-check.py").write_text(
                CHECK_CODE.format(label=label, verdict=textwrap.indent(c.verdict, "    "))
            )
            code = {"$file": f"{tab}/{base}-check.py"}
            nodes.append(
                n(
                    check_id,
                    "function",
                    920,
                    y,
                    {"name": f"check: {c.label}", "code": code},
                    [light_id, f"{tab}-report"],
                )
            )
            nodes.append(
                n(light_id, "ui-light", 1150, y, {"name": c.label, "group": "Tests", "label": label, "property": "ok"})
            )
            i = len(layouts) - 2
            layouts.append({"id": light_id, "x": 3 * i % 12, "y": 1 + i // 4, "w": 3, "h": 1})
            y += 160
        dump(flows_dir / f"{tab}.yaml", {"id": tab, "label": title, "nodes": nodes})
        order.append(tab)

    (flows_dir / "notifications-summary").mkdir()
    (flows_dir / "notifications-summary" / "notifications-summary-count.py").write_text(
        SUMMARY_CODE.format(total=len(CHECKS))
    )
    summary = [
        n(
            "notifications-summary-in",
            "link-in",
            0,
            0,
            {"name": "results", "channel": CHANNEL},
            ["notifications-summary-count"],
        ),
        n(
            "notifications-summary-count",
            "function",
            230,
            0,
            {"name": "count the results", "code": {"$file": "notifications-summary/notifications-summary-count.py"}},
            ["notifications-summary-light", "notifications-summary-text"],
        ),
        n(
            "notifications-summary-light",
            "ui-light",
            460,
            0,
            {"name": "All tests", "group": "Tests", "label": "All tests", "property": "ok"},
        ),
        n("notifications-summary-text", "ui-text", 460, 90, {"name": "Results", "group": "Tests", "label": "Results"}),
    ]
    dump(
        flows_dir / "notifications-summary.yaml", {"id": "notifications-summary", "label": "Summary", "nodes": summary}
    )
    (ROOT / "dashboard.yaml").write_text(
        yaml.safe_dump({"pages": ["Tests"], "layouts": {"Tests": layouts}}, sort_keys=False)
    )
    (ROOT / "wirefly.yaml").write_text(yaml.safe_dump({"name": "notifications-tests", "flows": order}, sort_keys=False))
    print(f"{len(CHECKS)} checks in {len(order)} tabs → {ROOT}")


if __name__ == "__main__":
    build()
