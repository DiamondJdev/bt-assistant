"""Smoke-test the direct WebSocket route and Python companion with a fake Codex CLI."""

import argparse
import asyncio
import json
import os
import re
import shlex
import signal
import socket
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing, suppress
from pathlib import Path

SCRIPT = Path(__file__).resolve()
SERVER = SCRIPT.parents[1] / "server"
FIXTURES = SERVER / "tests/fixtures"
PROFILE = "mac-dev-1"
ROUTE = "/runtime/v1/ws"
REPLY = "ready"
ACK_DROPPED = 1011


class SmokeFailure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SmokeFailure(message)


def verify_transcript(db, session_id, reply_id, user, reply):
    rows = db.execute("SELECT id, session_id, role, text FROM turns").fetchall()
    users = [row for row in rows if row[2] == "user"]
    replies = [row for row in rows if row[2] == "bt"]
    require(
        len(rows) == 2 and len(users) == len(replies) == 1,
        f"Expected 1 user and 1 reply. Found {len(users)} user and {len(replies)} replies ({len(rows)} rows).",
    )
    require(users[0][1:] == (session_id, "user", user), "The committed user message did not match.")
    require(replies[0] == (reply_id, session_id, "bt", reply), "The committed reply did not match the receipt.")


def fixture(name):
    version = {"companion": 1, "direct": 2}[name]
    return json.loads((FIXTURES / name / f"v{version}.json").read_text())


def python(python_bin, code, *args):
    return [str(python_bin), "-I", "-B", "-c", code, *map(str, args)]


def worker(python_bin, call, *args):
    return python(
        python_bin,
        "import asyncio, runpy, sys; "
        f"asyncio.run(runpy.run_path(sys.argv[1])[{call!r}](*sys.argv[2:]))",
        SCRIPT, *args,
    )


def stage_provider(root, tool):
    replay = (FIXTURES / "codex/text.ndjson").read_text().splitlines()
    replay.insert(4, json.dumps({
        "replay": "call_tool", "name": tool["name"], "arguments": tool["arguments"],
    }))
    replay_path = root / "codex.ndjson"
    replay_path.write_text("\n".join(replay) + "\n")
    # The companion filters its environment before running a provider.
    fake = SERVER / "tests/fakes/codex"
    command = shlex.join([
        "/usr/bin/env", f"FAKE_CODEX_FIXTURE={replay_path}", f"FAKE_CODEX_LOG={root / 'codex.log'}",
        sys.executable, "-I", "-B", str(fake),
    ])
    for name, body in (("codex", f'exec {command} "$@"'), ("claude", "exit 2")):
        path = root / "bin" / name
        path.write_text(f"#!/bin/sh\n{body}\n")
        path.chmod(0o700)


async def companion_turn(root, ticket):
    wire = fixture("companion")
    start = wire["live"]["start"]
    start["id"] = ticket["turn_id"]
    del start["body"]["model"], start["body"]["effort"]
    for key in ("provider", "session_id", "history", "revision", "seen_revision", "resume_ref"):
        start["body"][key] = ticket[key]
    _, request, result = wire["later"]
    request["body"]["turn"] = start["id"]
    exchanges = {row["name"]: row for row in wire["exchanges"]}
    child = await asyncio.create_subprocess_exec(
        *python(
            sys.executable,
            "import runpy, sys; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('bt.companion', run_name='__main__')",
            SERVER, "--serve",
        ),
        cwd=root / "profile", start_new_session=True,
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
    )

    async def send(frame):
        child.stdin.write(json.dumps(frame).encode() + b"\n")
        await child.stdin.drain()

    async def receive():
        line = await asyncio.wait_for(child.stdout.readline(), 10)
        require(line, "The companion closed its output before the turn ended.")
        return json.loads(line)

    try:
        require(await receive() == exchanges["ready"]["receive"][0], "The companion did not become ready.")
        await send(start)
        reads, deltas = 0, []
        async with asyncio.timeout(15):
            while True:
                frame = await receive()
                if frame["type"] == "ended":
                    break
                if frame["type"] == "delta" and frame["id"] == start["id"]:
                    deltas.append(frame["body"]["text"])
                    continue
                # Grant only the fixture calendar read for the active turn.
                require(frame | {"id": request["id"]} == request and reads == 0, "Unexpected companion tool request.")
                reads += 1
                await send(result | {"id": frame["id"]})
        end = frame["body"]
        require(end["status"] == "completed", f"The fixture provider ended with {end.get('code', end['status'])}.")
        require(reads == 1, "Expected one authorized calendar read.")
        require(
            frame["id"] == start["id"] and end["text"] == "".join(deltas) == REPLY and end["native_ref"],
            "The fixture provider did not complete with the expected reply.",
        )
        await send(exchanges["shutdown"]["send"])
        require(await asyncio.wait_for(child.wait(), 5) == 0, "The companion failed to shut down.")
        return end
    finally:
        if child.returncode is None:
            with suppress(ProcessLookupError):
                os.killpg(child.pid, signal.SIGKILL)
            await child.wait()


async def fixture_client(root_path, port, phase):
    from websockets.asyncio.client import connect
    from websockets.exceptions import ConnectionClosedError

    root = Path(root_path)
    pending = root / "pending.json"
    frames = {row["name"]: row for row in fixture("direct")["exchanges"]}
    async with connect(f"ws://127.0.0.1:{int(port)}{ROUTE}", proxy=None, close_timeout=1) as ws:
        async def send(frame):
            await ws.send(json.dumps(frame))

        async def receive():
            return json.loads(await asyncio.wait_for(ws.recv(), 5))

        await send(frames["hello"]["send"])
        require(await receive() == frames["hello"]["receive"], "The hub did not accept the fixture profile.")
        if phase == "recover":
            await send(json.loads(pending.read_text()))
            receipt = await receive()
            require(receipt["type"] == "receipt", "The restarted client did not receive a finish receipt.")
            pending.unlink()
            print(json.dumps(receipt))
            return

        begin = frames["begin a new conversation"]["send"] | {"provider": "codex"}
        await send(begin)
        ticket = await receive()
        require(ticket["type"] == "ticket" and ticket["request_id"] == begin["request_id"], "No ticket for the fixture turn.")
        end = await companion_turn(root, ticket)
        finish = frames["finish"]["send"] | {k: ticket[k] for k in ("turn_id", "revision")} | end
        pending.write_text(json.dumps(finish))
        await send(finish)
        try:
            await receive()
        except ConnectionClosedError as error:
            require(error.rcvd and error.rcvd.code == ACK_DROPPED, "The finish socket closed before the injected drop.")
        else:
            raise SmokeFailure("The first client received a finish acknowledgement.")


async def run_fixture(root_path, port):
    sys.path.insert(0, str(SERVER))
    import uvicorn
    from fastapi import FastAPI

    from bt.gateway.direct import router
    from bt.transcript.store import get_store

    root = Path(root_path)
    wire = fixture("companion")
    stage_provider(root, wire["later"][1]["body"])
    store = get_store()
    hub = FastAPI()
    hub.include_router(router)
    dropped = None

    async def drop_first_receipt(scope, receive, send):
        async def drop(message):
            nonlocal dropped
            if dropped is None and message["type"] == "websocket.send":
                frame = json.loads(message["text"])
                if frame["type"] == "receipt":
                    dropped = frame
                    await send({"type": "websocket.close", "code": ACK_DROPPED})
                    return
            await send(message)

        await hub(scope, receive, drop)

    # Keep the bound socket so the client cannot race a different local service for the port.
    with closing(store), socket.socket() as listener:
        listener.bind(("127.0.0.1", int(port)))
        server = uvicorn.Server(uvicorn.Config(drop_first_receipt, log_level="error"))
        serving = asyncio.create_task(server.serve(sockets=[listener]))

        async def client(phase):
            child = await asyncio.create_subprocess_exec(
                *worker(sys.executable, "fixture_client", root, listener.getsockname()[1], phase),
                stdout=asyncio.subprocess.PIPE,
            )
            output, _ = await child.communicate()
            require(child.returncode == 0, f"The {phase} fixture client failed.")
            return output

        def check_rows(receipt):
            with closing(sqlite3.connect(root / "hub.sqlite3")) as db:
                user = fixture("direct")["exchanges"][1]["send"]["text"]
                verify_transcript(db, receipt["session_id"], receipt["reply_id"], user, REPLY)

        try:
            async with asyncio.timeout(5):
                while not server.started and not serving.done():
                    await asyncio.sleep(0.01)
            require(server.started, "The temporary hub did not start.")
            await client("start")
            require(dropped and dropped["status"] == "completed" and dropped["revision"] == 2, "The hub did not drop a completed receipt.")
            check_rows(dropped)
            receipt = json.loads(await client("recover"))
            require(receipt == dropped, "Finish replay returned a different receipt.")
            check_rows(receipt)
            require(not (root / "pending.json").exists(), "The restarted client did not clear its pending finish.")
        finally:
            server.should_exit = True
            await serving

    log = [json.loads(line) for line in (root / "codex.log").read_text().splitlines()]
    starts = [entry for entry in log if entry.get("method") == "turn/start"]
    require(len(starts) == 1, f"Expected 1 provider start. Found {len(starts)}.")
    results = [entry for entry in log if "tool_result" in entry]
    expected = wire["later"][2]["body"]["content"]
    require(len(results) == 1 and results[0]["status"] == 200, "Expected 1 successful MCP read.")
    tool_result = results[0]["tool_result"]
    require(not tool_result["isError"] and tool_result["content"][0]["text"] == expected, "The provider did not receive the calendar result.")
    print("Fixture passed. Finish receipt recovered after client restart. 1 provider start, 1 authorized read, 1 user, 1 reply.")


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--fixture", action="store_true", required=True)
    parser.add_argument("--profile", default=PROFILE, help=f"fixture profile ({PROFILE})")
    parser.add_argument("--url", default=f"ws://127.0.0.1:0{ROUTE}", help="bind the temporary hub to this loopback URL")
    args = parser.parse_args()
    if args.profile != PROFILE:
        parser.error(f"only the {PROFILE} fixture profile is allowed")
    target = re.fullmatch(rf"ws://127\.0\.0\.1:([0-9]{{1,5}}){ROUTE}", args.url)
    if not target or int(target[1]) > 65535:
        parser.error(f"the fixture hub requires a numeric loopback URL (ws://127.0.0.1:<port>{ROUTE})")

    server_python = SERVER / ".venv/bin/python"
    runtime_python = server_python if server_python.is_file() else sys.executable
    with tempfile.TemporaryDirectory(prefix="bt-runtime-fixture-") as path:
        root = Path(path)
        for directory in ("bin", "home", "profile"):
            (root / directory).mkdir()
        env = {
            "HOME": str(root / "home"), "PATH": f"{root / 'bin'}:/usr/bin:/bin",
            "USER": "bt-fixture", "TMPDIR": path, "BT_DB_PATH": str(root / "hub.sqlite3"),
            "BT_MEMORY_DIR": str(root / "memory"),
        }
        return subprocess.run(
            worker(runtime_python, "run_fixture", root, target[1]), cwd=root, env=env,
        ).returncode


if __name__ == "__main__":
    sys.exit(main())
