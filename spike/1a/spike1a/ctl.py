"""Spike control CLI: uv run python -m spike1a.ctl <command> ..."""

import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path

from .capture import Capture
from .config import ROOT, load
from .latency import report
from .plivo_rest import PlivoRest
from .scrub import Scrubber, find_leaks, trim_media
from .state import ModeStore

APP_NAME = "kahiye-spike-1a"


def app_state(auth_id: str) -> Path:
    return ROOT / "state" / f"app-{auth_id}.json"


def _print(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def resolve_auth_token(auth_id: str | None, auth_token: str | None) -> str | None:
    """Keep a subaccount token out of shell history: --auth-token still works, but --auth-id
    alone reads SPIKE_SUB_AUTH_TOKEN or prompts (getpass, not echoed)."""
    if not auth_id or auth_token:
        return auth_token
    return os.environ.get("SPIKE_SUB_AUTH_TOKEN") or getpass.getpass("Sub-account auth token: ")


async def _rest(fn, auth_id: str | None = None, auth_token: str | None = None):
    s = load()
    client = PlivoRest(auth_id or s.plivo_auth_id, auth_token or s.plivo_auth_token)
    try:
        return await fn(client, s)
    finally:
        await client.aclose()


async def setup_app(client: PlivoRest, s, with_fallback: bool, auth_id: str) -> dict:
    answer, hangup = f"{s.public_url}/plivo/answer", f"{s.public_url}/plivo/hangup"
    fallback = f"{s.public_url}/plivo/fallback" if with_fallback else ""
    state = app_state(auth_id)
    if state.exists():
        app_id = json.loads(state.read_text())["app_id"]
        result = await client.update_app(app_id, answer_url=answer, answer_method="POST", hangup_url=hangup,
                                         hangup_method="POST", fallback_answer_url=fallback, fallback_method="GET")
    else:
        result = await client.create_app(APP_NAME, answer, hangup, fallback or None)
        app_id = result["body"].get("app_id")
        if not app_id:
            return result
        state.parent.mkdir(parents=True, exist_ok=True)
        state.write_text(json.dumps({"app_id": app_id}))
    link = await client.link_number(s.dev_number, app_id)
    return {"app": result, "app_id": app_id, "link": link, "answer_url": answer, "fallback_answer_url": fallback}


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(prog="spike1a.ctl")
    sub = p.add_subparsers(dest="cmd", required=True)
    m = sub.add_parser("mode", help="show or change the experiment mode")
    m.add_argument("--answer")
    m.add_argument("--delay", type=float)
    m.add_argument("--ws")
    m.add_argument("--ws-after", type=float)
    m.add_argument("--reset", action="store_true")
    a = sub.add_parser("setup-app", help="create/update the Plivo Application and link the dev number")
    a.add_argument("--fallback", action="store_true", help="also set fallback_answer_url")
    a.add_argument("--auth-id", help="subaccount auth id (default: main account)")
    a.add_argument("--auth-token")
    c = sub.add_parser("call", help="outbound call from the dev number")
    c.add_argument("--to")
    h = sub.add_parser("hangup")
    h.add_argument("call_uuid")
    h.add_argument("--auth-id")
    h.add_argument("--auth-token")
    t = sub.add_parser("transfer")
    t.add_argument("call_uuid")
    t.add_argument("--method", default="GET", choices=["GET", "POST"])
    g = sub.add_parser("get-call")
    g.add_argument("call_uuid")
    g.add_argument("--live", action="store_true")
    sub.add_parser("account")
    sa = sub.add_parser("subaccount-create")
    sa.add_argument("name")
    an = sub.add_parser("assign-number", help="move the dev number to a subaccount (use the main auth id to move it back)")
    an.add_argument("subaccount_auth_id")
    r = sub.add_parser("report", help="latency summary from captures/events.jsonl")
    r.add_argument("--call", action="append", default=[], dest="calls", metavar="UUID", help="only include this call (repeatable)")
    r.add_argument("--exclude", action="append", default=[], metavar="UUID", help="exclude this call (repeatable)")
    sc = sub.add_parser("scrub", help="write a commit-safe copy of the captures")
    sc.add_argument("--out", default=str(ROOT / "golden" / "events.scrubbed.jsonl"))
    sc.add_argument("--extra-account-id", action="append", default=[])
    sc.add_argument("--max-media-per-call", type=int, default=100)
    vg = sub.add_parser("verify-golden", help="scan a scrubbed capture file for anything that leaked")
    vg.add_argument("--path", default=str(ROOT / "golden" / "events.scrubbed.jsonl"))
    vg.add_argument("--extra-account-id", action="append", default=[])
    vg.add_argument("--forbid", action="append", default=[])
    args = p.parse_args(argv)

    if args.cmd == "mode":
        store = ModeStore(ROOT / "state" / "mode.json")
        _print(store.reset() if args.reset else store.set(answer=args.answer, delay_s=args.delay, ws=args.ws, ws_after_s=args.ws_after))
    elif args.cmd == "setup-app":
        auth_token = resolve_auth_token(args.auth_id, args.auth_token)
        _print(asyncio.run(_rest(
            lambda cl, s: setup_app(cl, s, args.fallback, args.auth_id or s.plivo_auth_id), args.auth_id, auth_token)))
    elif args.cmd == "call":
        _print(asyncio.run(_rest(lambda cl, s: cl.make_call(
            s.dev_number, args.to or s.my_phone, f"{s.public_url}/plivo/answer/outbound", f"{s.public_url}/plivo/hangup"))))
    elif args.cmd == "hangup":
        auth_token = resolve_auth_token(args.auth_id, args.auth_token)
        _print(asyncio.run(_rest(lambda cl, s: cl.hangup(args.call_uuid), args.auth_id, auth_token)))
    elif args.cmd == "transfer":
        _print(asyncio.run(_rest(lambda cl, s: cl.transfer(args.call_uuid, f"{s.public_url}/plivo/transfer.xml", args.method))))
    elif args.cmd == "get-call":
        _print(asyncio.run(_rest(lambda cl, s: cl.get_call(args.call_uuid, live=args.live))))
    elif args.cmd == "account":
        _print(asyncio.run(_rest(lambda cl, s: cl.account())))
    elif args.cmd == "subaccount-create":
        _print(asyncio.run(_rest(lambda cl, s: cl.create_subaccount(args.name))))
    elif args.cmd == "assign-number":
        _print(asyncio.run(_rest(lambda cl, s: cl.assign_number_to_subaccount(s.dev_number, args.subaccount_auth_id))))
    elif args.cmd == "report":
        s = load()
        _print(report(
            Capture(s.capture_dir).read(),
            calls=set(args.calls) or None,
            exclude=set(args.exclude) or None,
        ))
    elif args.cmd == "scrub":
        s = load()
        scrubber = Scrubber(
            [s.dev_number, s.my_phone, s.second_phone], [s.plivo_auth_id, *args.extra_account_id],
            local_prefixes=[str(ROOT) + "/"],
        )
        out = Path(args.out)
        out.parent.mkdir(parents=True, exist_ok=True)
        events = trim_media(Capture(s.capture_dir).read(), args.max_media_per_call)
        out.write_text("".join(json.dumps(scrubber.event(e), ensure_ascii=False) + "\n" for e in events), encoding="utf-8")
        print(f"wrote {len(events)} events to {out}")
    elif args.cmd == "verify-golden":
        s = load()
        lines = Path(args.path).read_text(encoding="utf-8").splitlines()
        events = [json.loads(line) for line in lines if line.strip()]
        problems = find_leaks(
            events,
            [s.dev_number, s.my_phone, s.second_phone],
            [s.plivo_auth_id, *args.extra_account_id],
            tuple(args.forbid),
        )
        if problems:
            for problem in problems:
                print(problem)
            raise SystemExit(1)
        print("golden clean")


if __name__ == "__main__":
    main()
