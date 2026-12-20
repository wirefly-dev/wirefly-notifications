import asyncio

LABEL = 'ntfy · A text goes to the topic'
SETTLE = 3.0


def verdict(msgs):
    out = [m for m in msgs if m.get('topic') != 'server']
    got = [m['payload'] for m in msgs if m.get('topic') == 'server']
    b = got[0]['body'] if got else {}
    return len(out) == 1 and out[0]['ntfy']['id'] == 'm1' and b == {'topic': 'house', 'title': 'Home', 'priority': 4, 'tags': ['warning'], 'message': 'Door open'}, (b, out)


MSGS = []  # not in the context, which is kept: the code runs afresh at each start, so a restart runs the check again
RUN = {}  # the pending verdict


async def decide(send):
    await asyncio.sleep(SETTLE)
    msgs = MSGS[:]
    try:
        ok, shown = verdict(msgs)
    except Exception as exc:
        ok, shown = False, repr(exc)
    ok = bool(ok)
    node.status("green" if ok else "red", "as expected" if ok else f"got {shown!r}"[:120])
    await send({"payload": shown, "ok": ok, "topic": LABEL})


def on_message(msg, send):
    MSGS.append(msg)
    if len(MSGS) == 1:
        RUN["task"] = asyncio.ensure_future(decide(send))
