# Adapted for grok-swarm from vibe-swarm, Copyright 2026 Silicon Concordat (Apache-2.0).
"""MCP over one JSON-RPC envelope per line. Stdout is protocol only."""

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from grok_swarm.board import Board, integer, validate_name
from grok_swarm.watch import watch


def schema(name, description, fields, required=()):
    return dict(
        name=name,
        description=description,
        inputSchema=dict(
            type="object", properties=fields, required=list(required), additionalProperties=False
        ),
    )


STRING = {"type": "string"}
NUMBER = {"type": "integer", "minimum": 0}
BOOL = {"type": "boolean"}
TOOLS = [
    schema(
        "swarm_post_message",
        "Post a public update. @name or @all wakes others.",
        {"text": STRING},
        ["text"],
    ),
    schema(
        "swarm_read_board",
        "Read after since, exact seqs, latest page, or status for roster.",
        {"since": NUMBER, "limit": NUMBER, "seqs": {"type": "array", "items": NUMBER}, "status": BOOL},
    ),
    schema(
        "swarm_wait",
        "Park a worker after the last processed sequence. Coordinators instead wait up to 20 seconds for a message.",
        {"since": NUMBER, "mentions_only": BOOL},
        ["since"],
    ),
    schema(
        "swarm_manage",
        "View status, or as manager add helpers, change their model or kill them. Omit n and tasks to add a single named worker.",
        {
            "action": {"enum": ["status", "add", "model", "kill"], "type": "string"},
            "name": STRING,
            "model": STRING,
            "thinking": STRING,
            "context": {"enum": ["250k", "500k"], "type": "string"},
            "backend": {"enum": ["vibe", "codex", "grok"], "type": "string"},
            "brief": STRING,
            "workspace": STRING,
            "n": {
                "type": "integer",
                "description": "Optional copy count to spawn <name>-1..<name>-<n>; omit for 1 worker. NOT max_turns (max 8 per call for delegated managers).",
            },
            "tasks": {"type": "array", "items": STRING},
            "max_turns": {
                "type": "integer",
                "description": "Optional max turns per wake (1..60, default 40).",
            },
            "tools_mode": {
                "enum": ["none", "readonly", "full"],
                "type": "string",
                "description": "Optional Grok tool access per wake: none (default), readonly (plan) or full (execute).",
            },
            "tool_turns": {
                "type": "integer",
                "description": "Optional Grok CLI turns per wake when tools_mode is not none (default 30).",
            },
            "time_limit": {
                "type": "integer",
                "description": "Optional wall-clock seconds per wake (60..1800, default 600).",
            },
        },
        ["action"],
    ),
]
BY_NAME = {t["name"]: t["inputSchema"] for t in TOOLS}
VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def call(board, agent, manage, tool, args):
    spec = BY_NAME.get(tool)
    if not spec or not isinstance(args, dict):
        raise ValueError("unknown tool or invalid arguments")
    if args.keys() - spec["properties"].keys() or set(spec["required"]) - args.keys():
        raise ValueError("unexpected or missing tool arguments")
    if tool == "swarm_post_message":
        return board.post(agent, args["text"])
    if tool == "swarm_read_board":
        if type(args.get("status", False)) is not bool:
            raise ValueError("expected boolean status")
        integer(args.get("limit", 20), 1)
        return board.read(**args)
    if tool == "swarm_wait":
        if agent == "coordinator":
            since = integer(args["since"])
            mentions_only = args.get("mentions_only", True)
            if type(mentions_only) is not bool:
                raise ValueError("expected boolean mentions_only")
            rows = watch(board, agent, since, mentions_only, 20)
            return dict(messages=rows, cursor=rows[-1]["seq"] if rows else since)
        result = board.park(agent, turn_dir=os.getenv("GROK_SWARM_TURN_DIR"), **args)
        result["directive"] = "End this turn NOW. No further tools. Reply only PARKED."
        return result
    action = args["action"]
    if action == "status":
        return board.read(status=True)
    if not manage:
        raise PermissionError("start MCP with --allow-manage and a manager role")
    name = args.get("name")
    if action == "add":
        max_turns = 40 if args.get("max_turns") is None else integer(args["max_turns"], 1)
        time_limit = 600 if args.get("time_limit") is None else integer(args["time_limit"], 60)
        if max_turns > 60:
            raise ValueError("max_turns must be <= 60")
        if time_limit > 1800:
            raise ValueError("time_limit must be <= 1800")
        tools_mode = args.get("tools_mode", "none")
        if tools_mode not in ("none", "readonly", "full"):
            raise ValueError("tools_mode must be none, readonly or full")
        tool_turns = args.get("tool_turns")
        if tool_turns is not None:
            tool_turns = integer(tool_turns, 1)
        return board.add_member(
            name,
            args.get("brief"),
            model=args.get("model"),
            thinking=args.get("thinking"),
            backend="grok" if args.get("backend") is None else args["backend"],
            context=args.get("context"),
            workspace=args.get("workspace", "inherit"),
            n=args.get("n"),
            tasks=args.get("tasks"),
            max_turns=max_turns,
            time_limit=time_limit,
            tools_mode=tools_mode,
            tool_turns=tool_turns,
            actor=agent,
        )
    if action == "model":
        return board.model(name, args.get("model"), args.get("thinking"), actor=agent)
    if action == "kill":
        return board.kill(name, actor=agent)
    raise ValueError("unknown action")


def error(request_id, code, message):
    return dict(jsonrpc="2.0", id=request_id, error=dict(code=code, message=message))


def handle(board, agent, manage, request):
    if (
        not isinstance(request, dict)
        or request.get("jsonrpc") != "2.0"
        or not isinstance(request.get("method"), str)
    ):
        return error(None, -32600, "Invalid Request")
    if "id" not in request:
        return None
    rid, method = request["id"], request["method"]
    params = request.get("params", {})
    if not isinstance(params, dict):
        return error(rid, -32602, "Invalid params")
    if method == "initialize":
        version = params.get("protocolVersion")
        result = dict(
            protocolVersion=version if version in VERSIONS else VERSIONS[0],
            capabilities={"tools": {"listChanged": False}},
            serverInfo={"name": "grok-swarm", "version": "0.1.0"},
        )
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = dict(tools=TOOLS)
    elif method == "tools/call":
        failed = False
        try:
            value = call(board, agent, manage, params.get("name"), params.get("arguments", {}))
        except (
            ValueError,
            TypeError,
            KeyError,
            OSError,
            sqlite3.Error,
            subprocess.SubprocessError,
        ) as exc:
            value, failed = dict(error=str(exc)), True
        result = dict(
            content=[dict(type="text", text=json.dumps(value, ensure_ascii=False))], isError=failed
        )
    else:
        return error(rid, -32601, "Method not found")
    return dict(jsonrpc="2.0", id=rid, result=result)


def serve(board, agent="coordinator", manage=False):
    if agent != "coordinator":
        member = board.member(validate_name(agent))
        if member["state"] == "killed":
            raise ValueError("killed worker")
        manage = manage and bool(member["can_manage"])
    for line in sys.stdin.buffer:
        try:
            request = json.loads(line)
        except (ValueError, UnicodeError):
            reply = error(None, -32700, "Parse error")
        else:
            reply = handle(board, agent, manage, request)
        if reply is not None:
            print(json.dumps(reply), flush=True)


def main():
    if not os.getenv("GROK_SWARM_DB"):
        return
    agent = validate_name(os.environ["GROK_SWARM_AGENT"])
    manage = os.getenv("GROK_SWARM_CAN_MANAGE") == "1"
    with Board(os.environ["GROK_SWARM_DB"]) as board:
        serve(board, agent, manage)


if __name__ == "__main__":
    main()
