# Adapted for grok-swarm from vibe-swarm, Copyright 2026 Silicon Concordat (Apache-2.0).
"""Coordinator interface. The CLI uses the same transactional API as MCP."""

import argparse
import json
import math
import os
import select
import sqlite3
import subprocess
import sys
from pathlib import Path

from . import mcp_server, supervisor, workers
from .board import Board, db_path, integer, validate_name
from .watch import watch

HELP = {
    "init": "Create a shared WAL board",
    "add": "Assign work to one or more seats",
    "coordinate": "Add a Grok coordinator to receive mentions and milestones",
    "start": "Supervise continuously, in the background by default",
    "run": "Process pending work in the foreground until idle",
    "stop": "Stop the supervisor and interrupt active turns",
    "status": "Show the roster and latest sequence",
    "mcp": "Serve the board over stdio",
    "bridge": "Print an Antigravity MCP configuration for this board",
    "post": "Publish a message and route mentions",
    "read": "Read history or roster",
    "watch": "Wait for matching messages (timeout exits 124)",
    "model": "Change the model on the next wake",
    "tune": "Update worker turn/time limits or reset stopped seats",
    "kill": "Terminate workers and remove their isolated workspaces",
    "export": "Export the roster, board and usage as JSON",
}


def parser():
    p = argparse.ArgumentParser(prog="grok-swarm")
    p.add_argument("--state-dir", help="parent directory for swarm state")
    sub = p.add_subparsers(dest="action", required=True)

    def cmd(name, worker=False):
        c = sub.add_parser(name, help=HELP[name])
        c.add_argument("--state-dir", default=argparse.SUPPRESS)
        c.add_argument("--swarm", required=True)
        if worker:
            c.add_argument("--name", required=True)
        return c

    def source(c, text, path):
        group = c.add_mutually_exclusive_group(required=True)
        group.add_argument("--" + text)
        group.add_argument("--" + path, type=Path)

    c = cmd("init")
    c.add_argument("--workdir", required=True)
    c.add_argument("--title", required=True)
    c.add_argument("--max-concurrent", type=int, default=4)
    for command in ("start", "run"):
        c = cmd(command)
        if command == "start":
            c.add_argument("--foreground", action="store_true")
        else:
            c.add_argument("--max-wakes", type=int, default=100)
            c.add_argument("--timeout", type=float, default=3600)
        c.add_argument("--min-mem-gib", type=float, default=8.0)
        c.add_argument("--max-load1", type=float, default=12.0)
        c.add_argument("--max-restarts", type=int, default=3)
    cmd("status").add_argument("--json", action="store_true")
    cmd("bridge").add_argument("--allow-manage", action="store_true")
    c = cmd("mcp")
    c.add_argument("--as", dest="agent", default="coordinator")
    c.add_argument("--allow-manage", action="store_true")
    c = cmd("coordinate")
    source(c, "brief", "brief-file")
    c.add_argument("--model")
    c.add_argument(
        "--thinking", help="Grok: off, low, medium (default), high or xhigh. Fast defaults to low."
    )
    c.add_argument("--context", choices=("250k", "500k"))
    cmd("stop")
    c = cmd("add", True)
    source(c, "brief", "brief-file")
    c.add_argument("--model")
    c.add_argument("--context", choices=("250k", "500k"))
    c.add_argument(
        "--thinking", help="Grok: off, low, medium (default), high or xhigh. Fast defaults to low."
    )
    c.add_argument("--workspace", default="inherit", choices=("inherit", "share", "branch"))
    c.add_argument("--can-manage", action="store_true")
    c.add_argument("--max-turns", type=int, default=40)
    c.add_argument("--time-limit", type=int, default=600)
    c.add_argument("--backend", default="grok", choices=("vibe", "codex", "grok"))
    c.add_argument(
        "--tools-mode",
        default="none",
        choices=("none", "readonly", "full"),
        help="Grok tool access per wake: none (default), readonly (plan) or full (execute).",
    )
    c.add_argument(
        "--tool-turns",
        type=int,
        default=None,
        help="Grok CLI turns per wake when --tools-mode is not none (default 30).",
    )
    group = c.add_mutually_exclusive_group()
    group.add_argument("--n", type=int)
    group.add_argument("--tasks", nargs="+")
    c = cmd("post")
    c.add_argument("--as", dest="sender", default="coordinator")
    c.add_argument("--external", action="store_true")
    source(c, "text", "file")
    c = cmd("read")
    c.add_argument("--since", type=int)
    c.add_argument("--limit", type=int, default=20)
    c.add_argument("--seqs", type=lambda s: [int(v) for v in s.split(",")])
    c.add_argument("--status", action="store_true")
    c.add_argument("--json", action="store_true")
    c = cmd("model", True)
    c.add_argument("--model", required=True)
    c.add_argument(
        "--thinking", help="Grok: off, low, medium (default), high or xhigh. Fast defaults to low."
    )
    c = cmd("tune")
    c.add_argument("--worker", "--name", dest="name", default="all")
    c.add_argument("--tool-turns", type=int)
    c.add_argument("--time-limit", type=int)
    c.add_argument("--max-turns", type=int)
    c.add_argument("--reset-stopped", action="store_true")
    cmd("kill", True)
    c = cmd("watch")
    c.add_argument("--for", dest="recipient", required=True)
    c.add_argument("--since", type=int, required=True)
    c.add_argument("--timeout", type=float, default=3600)
    group = c.add_mutually_exclusive_group()
    group.add_argument("--all", action="store_true")
    group.add_argument("--mentions-only", dest="all", action="store_false")
    c.set_defaults(all=False)
    c.add_argument("--json", action="store_true")
    c = cmd("export")
    c.add_argument("--out", type=Path)
    sub.add_parser("doctor", help="Check local Grok flags and resource limits")
    return p


def doctor():
    binary = workers.binary("grok")
    version = subprocess.check_output([binary, "--version"], text=True, timeout=15).strip()
    flags = workers.flags(binary)
    mem, load = supervisor.host()
    required = {
        "--model",
        "--reasoning-effort",
        "--prompt-file",
        "--output-format",
        "--session-id",
        "--resume",
        "--tools",
        "--disallowed-tools",
        "--no-subagents",
        "--no-memory",
        "--disable-web-search",
        "--cwd",
        "--permission-mode",
        "--max-turns",
    }
    return dict(
        ok=required <= flags,
        version=version,
        missing=sorted(required - flags),
        context="--context" in flags,
        mcp_config="--mcp-config" in flags,
        mcp_tools=list(mcp_server.BY_NAME),
        mem_available_gib=round(mem, 2),
        load1=load,
        host_admits_now=supervisor.admitted(mem, load, 0, 4),
    )


def start(path, a):
    if not path.is_file():
        raise ValueError("swarm not initialized")
    limits = (a.min_mem_gib, a.max_load1, a.max_restarts)
    if a.foreground:
        with Board(path) as board:
            supervisor.serve(board, *limits)
        return
    read_fd, write_fd = os.pipe()
    pid = os.fork()
    if not pid:
        os.close(read_fd)
        os.setsid()
        with open(os.devnull, "rb") as null, (path.parent / "supervisor.log").open("ab") as log:
            os.dup2(null.fileno(), 0)
            os.dup2(log.fileno(), 1)
            os.dup2(log.fileno(), 2)
        try:
            with Board(path) as daemon:
                supervisor.serve(daemon, *limits, ready=write_fd)
        except BaseException:
            import traceback

            traceback.print_exc()
            os._exit(1)
        os._exit(0)
    os.close(write_fd)
    try:
        if not select.select([read_fd], [], [], 30)[0] or not os.read(read_fd, 1):
            raise ValueError(
                f"supervisor failed to start or already running, see {path.parent}/supervisor.log"
            )
    finally:
        os.close(read_fd)
    return dict(pid=pid)


def show(result, as_json):
    if as_json:
        print(json.dumps(result, ensure_ascii=False))
    elif "members" in result:
        print(f"head_seq={result['head_seq']}  {result['swarm']['title']}")
        for m in result["members"]:
            print(
                f"{m['name']:<24} {m['state']:<8} {m['backend']:<5} {m['model']} {m['thinking']} "
                f"turns={m['turns_run']} cursor={m['parked_since_seq']} pid={m['pid']}"
            )
    else:
        for m in result["messages"]:
            print(f"#{m['seq']} {m['sender']}> {m['text']}")


def execute(a):
    if a.action == "doctor":
        result = doctor()
        print(json.dumps(result, indent=2))
        return 0 if result["ok"] else 1
    path = db_path(a.swarm, a.state_dir)
    if a.action == "init":
        print(json.dumps(Board.init(path, a.swarm, a.title, a.workdir, a.max_concurrent)))
        return 0
    if a.action == "start":
        result = start(path, a)
        if result is not None:
            print(json.dumps(result))
        return 0
    with Board(path) as b:
        match a.action:
            case "bridge":
                engine = Path(__file__).resolve().parents[1] / "bin/grok-swarm"
                args = ["mcp", "--state-dir", str(path.parents[1]), "--swarm", a.swarm]
                if a.allow_manage:
                    args.append("--allow-manage")
                result = {"mcpServers": {"grok-swarm": {"command": str(engine), "args": args}}}
            case "mcp":
                mcp_server.serve(b, a.agent, a.allow_manage)
                return 0
            case "status":
                show(b.read(status=True), a.json)
                return 0
            case "coordinate":
                brief = a.brief_file.read_text() if a.brief_file else a.brief
                result = b.add_member(
                    "coordinator", brief, a.model, a.thinking, coordinator=True, context=a.context
                )
            case "run":
                result = supervisor.serve(
                    b,
                    a.min_mem_gib,
                    a.max_load1,
                    a.max_restarts,
                    drain=True,
                    max_wakes=a.max_wakes,
                    timeout=a.timeout,
                )
            case "stop":
                result = supervisor.stop(b.directory)
            case "add":
                brief = a.brief_file.read_text() if a.brief_file else a.brief
                result = b.add_member(
                    a.name,
                    brief,
                    a.model,
                    a.thinking,
                    a.workspace,
                    a.n,
                    a.tasks,
                    a.can_manage,
                    a.max_turns,
                    a.time_limit,
                    backend=a.backend,
                    tools_mode=a.tools_mode,
                    tool_turns=a.tool_turns,
                    context=a.context,
                )
            case "post":
                result = b.post(
                    a.sender, a.file.read_text() if a.file else a.text, allow_external=a.external
                )
            case "read":
                show(b.read(a.since, a.limit, a.seqs, a.status), a.json)
                return 0
            case "model":
                result = b.model(a.name, a.model, a.thinking)
            case "tune":
                result = b.tune(
                    a.name,
                    tool_turns=a.tool_turns,
                    time_limit=a.time_limit,
                    max_turns=a.max_turns,
                    reset_stopped=a.reset_stopped,
                )
            case "kill":
                result = b.kill(a.name)
            case "watch":
                if a.recipient != "coordinator":
                    validate_name(a.recipient)
                if not math.isfinite(a.timeout) or a.timeout < 0:
                    raise ValueError("invalid timeout")
                rows = watch(b, a.recipient, integer(a.since), not a.all, a.timeout)
                show(dict(messages=rows, head_seq=rows[-1]["seq"] if rows else a.since), a.json)
                return 0 if rows else 124
            case "export":
                content = json.dumps(workers.export(b), indent=2, ensure_ascii=False) + "\n"
                if a.out:
                    a.out.write_text(content)
                else:
                    sys.stdout.write(content)
                return 0
        if result is not None:
            print(json.dumps(result, ensure_ascii=False))
    return 0


def main():
    os.umask(0o077)
    try:
        return execute(parser().parse_args())
    except (OSError, ValueError, KeyError, sqlite3.Error, subprocess.SubprocessError) as exc:
        print(f"grok-swarm: {exc}", file=sys.stderr)
        return 1
