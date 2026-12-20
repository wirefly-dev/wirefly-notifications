import asyncio

LABEL = 'Gotify · A wrong app token is an error'
SETTLE = 3.0


def verdict(msgs):
    shown = [m.get('error', {}).get('message', 'no error') for m in msgs if 'error' in m]
    return len(shown) == 1 and 'Gotify 401: you need to provide a valid access token' in shown[0], shown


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
