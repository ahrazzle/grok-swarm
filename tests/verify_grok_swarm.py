"""Deterministic acceptance tests, including CLI, scheduler, MCP and real Git."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from support import ROOT, check, fixture

from grok_swarm.board import FAST, Board, mentions, model_settings
from grok_swarm.supervisor import admitted
from grok_swarm.workspaces import git


def board_contract():
    with fixture() as (f, b):
        check(b.db.execute("PRAGMA journal_mode").fetchone()[0] == "wal", "WAL")
        check(mentions("@A @a @a-b e@x.org @@no @all") == ["a", "a-b", "all"], "mention parsing")
        check(
            model_settings() == ("grok-4.7", "medium") and model_settings(FAST)[1] == "low", "defaults"
        )
        for level in ("off", "low", "medium", "high", "xhigh"):
            check(model_settings(FAST, level)[1] == level, "level")
        for name in ("all", "coordinator", "../escape", "A"):
            f.cli("add", "--name", name, "--brief", "invalid", rc=1)
        f.cli("add", "--name", "dev", "--tasks", "one", "two", "--brief", "review")
        b.post("dev-1", "@ALL attention")
        check(len(b.matches("dev-1", 2)) == 0 and len(b.matches("dev-2", 2)) == 1, "self suppression")
        check([m["seq"] for m in b.messages(limit=2)] == [2, 3], "tail")
        check([m["seq"] for m in b.messages(seqs=[3, 1])] == [1, 3], "lookup")
        f.cli("post", "--external", "--as", "antigravity", "--text", "[milestone] review")
        result = f.cli("watch", "--for", "coordinator", "--since", "3", "--timeout", "0", "--json")
        check(result["messages"][0]["sender"] == "antigravity", "external bridge")
        f.cli("watch", "--for", "dev-1", "--since", "3", "--timeout", "0", rc=124)

        def writer(i):
            with Board(f.path) as peer:
                return peer.post("coordinator", f"concurrent {i}")["seq"]

        with ThreadPoolExecutor(6) as pool:
            check(sorted(pool.map(writer, range(36))) == list(range(5, 41)), "concurrent commits")
        check(b.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "integrity")
    print("PASS WAL, names, effort, routing, external bridge, cursors and 36 concurrent commits")


def swarm():
    with fixture() as (f, b):
        f.cli("add", "--name", "alpha", "--brief", "initiate", "--context", "500k")
        f.cli("add", "--name", "beta", "--brief", "answer", "--model", FAST)
        result = f.cli("run", "--max-wakes", "5")
        check(result["idle"] and result["wakes"] == 4, "four turns")
        check(all(m["state"] == "waiting" and not m["pid"] for m in b.roster()), "waiting")
        check(b.messages()[-1]["text"] == "[done] @coordinator ACK", "handoff")
        check(f.cli("run")["wakes"] == 0, "duplicate wake")
        for name in ("alpha", "beta"):
            first, second = [json.loads((f.turn(name, i) / "argv.json").read_text()) for i in (1, 2)]
            check(
                first[first.index("--session-id") + 1] == second[second.index("--resume") + 1], "session"
            )
            check("--context" not in first and "--continue" not in second, "fallback")
        check(any(e["event"] == "context_unsupported" for e in f.events()), "context event")
        f.env["FAKE_CONTEXT"] = "1"
        old = b.member("alpha")["session_id"]
        f.cli("model", "--name", "alpha", "--model", FAST, "--thinking", "off")
        b.post("coordinator", "@alpha follow up")
        f.cli("run")
        args = json.loads((f.turn("alpha", 3) / "argv.json").read_text())
        check(
            args[args.index("--context") + 1] == "500k"
            and args[args.index("--reasoning-effort") + 1] == "none",
            "context/off",
        )
        check(b.member("alpha")["session_id"] != old and "--session-id" in args, "reset")
        check(f.cli("export")["members"][0]["usage"]["total_tokens"] == 30, "usage")
    print("PASS two-way mentions, resume, idle, capability fallback, model reset, export")


def peers():
    with fixture(1) as (f, b):
        for backend in ("vibe", "codex", "grok"):
            f.cli("add", "--backend", backend, "--name", backend, "--brief", "check")
        f.cli("coordinate", "--brief", "summarize")
        f.cli("run")
        b.post("vibe", "[done] report")
        check(f.cli("run")["wakes"] == 1 and b.member("coordinator")["turns_run"] == 2, "coordinator")
        check(
            {"Vibe online", "Codex online", "grok online", "summary"}
            <= {m["text"] for m in b.messages()},
            "peers",
        )
        check(len(f.cli("status", "--json")["members"]) == 4, "roster")
        live = 0
        for event in f.events():
            live += {"turn_start": 1, "turn_end": -1}.get(event["event"], 0)
            check(0 <= live <= 1, "slot guard")
        check(
            live == 0
            and not admitted(7, 0, 0, 1)
            and not admitted(10, 13, 0, 1)
            and not admitted(10, 1, 1, 1),
            "guard",
        )
    print("PASS mixed backend adapters, Grok coordinator, slot, memory and load guards")


def mcp():
    with fixture() as (f, b):
        b.add_member("lead", "delegate", can_manage=True)
        b.add_member("other", "stay")

        def request(i, method, **params):
            return json.dumps(dict(jsonrpc="2.0", id=i, method=method, params=params)) + "\n"

        def tool(i, operation, **args):
            return request(i, "tools/call", name="swarm_" + operation, arguments=args)

        payload = (
            "bad\n"
            + request(1, "initialize", protocolVersion="2025-06-18")
            + '{"jsonrpc":"2.0","method":"notifications/initialized"}\n'
            + request(2, "tools/list")
            + tool(3, "manage", action="add", name="helper", brief="assist")
            + tool(4, "manage", action="kill", name="other")
            + tool(5, "post_message", text="@helper check")
            + tool(6, "read_board", since=2)
            + tool(7, "wait", since=4)
        )
        rows = f.cli("mcp", "--as", "lead", "--allow-manage", stdin=payload)
        check(len(rows) == 8 and rows[0]["error"]["code"] == -32700, "framing")
        check(len(rows[2]["result"]["tools"]) == 4 and rows[4]["result"]["isError"], "tools")
        check(all(not rows[i]["result"]["isError"] for i in (3, 5, 6, 7)), "MCP calls")
        check(
            b.member("helper")["parent_name"] == "lead" and b.member("lead")["state"] == "waiting",
            "authority",
        )
        bridge = f.cli("bridge")["mcpServers"]["grok-swarm"]
        b.post("lead", "[done] ready")
        raw = subprocess.check_output(
            [bridge["command"], *bridge["args"]], input=tool(1, "wait", since=4), text=True, timeout=3
        )
        body = json.loads(json.loads(raw)["result"]["content"][0]["text"])
        check(body["messages"][0]["sender"] == "lead" and body["cursor"] == 5, "Antigravity bridge")
        denied = f.cli("mcp", stdin=tool(1, "manage", action="kill", name="all"))
        check(denied[0]["result"]["isError"], "management opt-in")
    print("PASS MCP negotiation, protocol errors, four tools and delegated permissions")


def isolation():
    with fixture() as (f, b):
        git(f.work, "init", "-q")
        original = f.work / "sample"
        original.write_text("source")
        git(f.work, "add", "sample")
        git(
            f.work,
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.invalid",
            "commit",
            "-qm",
            "seed",
        )
        for mode in ("share", "branch", "inherit"):
            b.add_member(mode, "inspect", workspace=mode)
            path = Path(b.member(mode)["workspace_path"])
            if mode == "inherit":
                check(path == f.work, "inherit")
            else:
                check((path / ".git").is_file() == (mode == "share"), "worktree/clone")
                (path / "sample").write_text("edit")
            b.kill(mode)
            check(path.exists() == (mode == "inherit") and original.read_text() == "source", "teardown")
        check(not git(f.work, "branch", "--list", "vibe-swarm/*"), "branch leak")
    print("PASS inherited workspace, Git worktree, isolated clone and teardown")


def legacy():
    with fixture() as (f, b):
        b.add_member("old", "legacy", backend="vibe")
        b.db.execute("ALTER TABLE members DROP COLUMN backend")
        status = subprocess.check_output(
            [ROOT / "bin/grok-build-swarm", "status", "--swarm", "test", "--json"], env=f.env
        )
        check(json.loads(status)["members"][0]["backend"] == "vibe", "migration")
        b.add_member("new", "current")
        check(b.member("new")["backend"] == "grok", "new default")
    print("PASS legacy schema migration, backend defaults and alias")


def tools_mode():
    with fixture() as (f, b):
        f.cli("add", "--name", "plain", "--brief", "no tools")
        f.cli(
            "add", "--name", "reader", "--brief", "read only",
            "--tools-mode", "readonly", "--tool-turns", "8",
        )
        f.cli("add", "--name", "writer", "--brief", "full tools", "--tools-mode", "full")
        f.cli("add", "--backend", "codex", "--name", "cx", "--brief", "check", "--tools-mode", "full")
        f.cli("add", "--name", "bad", "--brief", "x", "--tools-mode", "sideways", rc=2)
        f.cli("add", "--name", "bad2", "--brief", "x", "--tools-mode", "full", "--tool-turns", "0", rc=1)
        plain = b.member("plain")
        check(plain["tools_mode"] == "none" and plain["tool_turns"] == plain["max_turns"], "none defaults")
        reader = b.member("reader")
        check(reader["tools_mode"] == "readonly" and reader["tool_turns"] == 8, "readonly persisted")
        writer = b.member("writer")
        check(writer["tools_mode"] == "full" and writer["tool_turns"] == 30, "full default turns")
        f.cli("run")
        check(b.member("cx")["state"] == "waiting", "codex ignores tools_mode")

        def argv(name):
            return json.loads((f.turn(name) / "argv.json").read_text())

        def value(args, flag):
            return args[args.index(flag) + 1]

        locked = argv("plain")
        check(value(locked, "--permission-mode") == "dontAsk", "none permission")
        check(value(locked, "--tools") == "WebSearch", "none tools")
        check("--disable-web-search" in locked, "none web search off")
        check(value(locked, "--disallowed-tools") == "search_tool,use_tool", "none disallowed")
        check(value(locked, "--max-turns") == str(plain["max_turns"]), "none max turns")
        for name, mode, turns in (("reader", "plan", "8"), ("writer", "bypassPermissions", "30")):
            args = argv(name)
            check(value(args, "--permission-mode") == mode, mode)
            check(
                "--tools" not in args
                and "--disable-web-search" not in args
                and "--disallowed-tools" not in args,
                "locks dropped",
            )
            check(value(args, "--max-turns") == turns, "tool turns")
            check("--no-subagents" in args and "--no-memory" in args, "grok guards")
            check("Use the available tools" in (f.turn(name) / "wake.txt").read_text(), "tool prompt")
        check(
            "No author prefix, quotes, JSON or tools."
            in (f.turn("plain") / "wake.txt").read_text(),
            "none prompt unchanged",
        )

        b.add_member("lead", "delegate", can_manage=True)
        payload = json.dumps(
            dict(
                jsonrpc="2.0",
                id=1,
                method="tools/call",
                params=dict(
                    name="swarm_manage",
                    arguments=dict(
                        action="add", name="mcpworker", brief="assist",
                        tools_mode="full", tool_turns=5,
                    ),
                ),
            )
        ) + "\n"
        rows = f.cli("mcp", "--as", "lead", "--allow-manage", stdin=payload)
        check(not rows[0]["result"]["isError"], "MCP tools_mode add")
        member = b.member("mcpworker")
        check(member["tools_mode"] == "full" and member["tool_turns"] == 5, "MCP persisted")

        b.db.execute("ALTER TABLE members DROP COLUMN tools_mode")
        b.db.execute("ALTER TABLE members DROP COLUMN tool_turns")
        status = f.cli("status", "--json")
        check(all(m["tools_mode"] == "none" for m in status["members"]), "migration default")
        f.cli("add", "--name", "after", "--brief", "post migration", "--tools-mode", "readonly")
        check(b.member("after")["tools_mode"] == "readonly", "post-migration add")
    print("PASS tools modes none/readonly/full, tool turns, MCP and schema migration")


def tune_and_max_turns():
    with fixture() as (f, b):
        f.cli(
            "add", "--name", "caploop", "--brief", "loop once",
            "--tools-mode", "full", "--tool-turns", "12", "--time-limit", "300",
        )
        f.cli(
            "add", "--name", "capdead", "--brief", "always cap",
            "--tools-mode", "full", "--tool-turns", "10", "--time-limit", "120",
        )
        f.cli("add", "--name", "steady", "--brief", "idle")
        # Nothing-to-tune and invalid values must fail loudly.
        f.cli("tune", rc=1)
        f.cli("tune", "--worker", "caploop", "--tool-turns", "0", rc=1)
        f.cli("tune", "--name", "caploop", "--time-limit", "0", rc=1)
        f.cli("tune", "--worker", "caploop", "--max-turns", "0", rc=1)

        # Single-worker tune via --worker and --name alias.
        res = f.cli("tune", "--worker", "caploop", "--tool-turns", "24", "--time-limit", "900")
        check(res["updated"] == ["caploop"] and res["reset"] == [], "tune single")
        check(
            b.member("caploop")["tool_turns"] == 24 and b.member("caploop")["time_limit"] == 900,
            "tune persisted",
        )
        check(b.member("capdead")["tool_turns"] == 10, "tune isolated")

        # Run caploop alone via --max-restarts 1: turn 1 hits max turns, turn 2 gets nudge and clears it.
        head = b.head()
        with b.write():
            b.update("capdead", state="waiting", parked_since_seq=head)
            b.update("steady", state="waiting", parked_since_seq=head)
        f.cli("run", "--max-restarts", "1")
        check(b.member("caploop")["state"] == "waiting", "caploop recovered")
        check(b.member("caploop")["retry_note"] is None, "retry_note cleared on launch")
        check(b.messages()[-1]["text"] == "wrapped", "nudge delivered on retry")
        wake2 = (f.turn("caploop", 2) / "wake.txt").read_text()
        check("tool_turns=24" in wake2, "nudge uses tuned tool_turns")
        err_ev = [e for e in f.events() if e["event"] == "worker_error" and e["name"] == "caploop"]
        check(err_ev and err_ev[0].get("reason_code") == "max_turns_reached", "max_turns event")

        # Exhausted capdead posts clear max turns reason and stops.
        b.update("capdead", state="pending", failures=0)
        f.cli("run", "--max-restarts", "0", rc=1)
        check(b.member("capdead")["state"] == "stopped", "capdead stopped")
        check("max turns reached" in (b.member("capdead")["last_error"] or ""), "last_error clear")
        check("max turns reached" in b.messages()[-1]["text"], "coordinator alert clear")

        # Bulk tune resets stopped worker without touching waiting ones' state.
        res2 = f.cli("tune", "--tool-turns", "50", "--reset-stopped")
        check(res2["reset"] == ["capdead"] and set(res2["updated"]) == {"caploop", "capdead", "steady"}, "bulk tune")
        check(
            b.member("capdead")["state"] == "pending"
            and b.member("capdead")["failures"] == 0
            and b.member("capdead")["last_error"] is None
            and b.member("steady")["state"] == "waiting",
            "reset stopped only",
        )
        check(b.member("steady")["tool_turns"] == 50, "bulk tool_turns applied")

        # Schema migration test for retry_note.
        b.db.execute("ALTER TABLE members DROP COLUMN retry_note")
        status = f.cli("status", "--json")
        check(all(m["retry_note"] is None for m in status["members"]), "retry_note migration")
    print("PASS tune CLI, max_turns detection, retry nudge, exhausted alert and retry_note migration")


if __name__ == "__main__":
    for case in (board_contract, swarm, peers, mcp, isolation, legacy, tools_mode, tune_and_max_turns):
        case()
