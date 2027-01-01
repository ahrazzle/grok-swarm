#!/usr/bin/env -S python3 -I -B
"""An offline backend that can only see its prompt and argv, never the board."""

import json
import os
import sys
import time
from pathlib import Path


def arg(flag):
    return sys.argv[sys.argv.index(flag) + 1]


def main():
    if "--help" in sys.argv:
        print("--context" if os.getenv("FAKE_CONTEXT") else "--context-window")
        return 0
    if sys.argv[1] == "exec":
        if arg("--sandbox") != "read-only" or "Board records" not in sys.stdin.read():
            return 2
        Path(arg("--output-last-message")).write_text("Codex online")
        return 0
    prompt = Path(arg("--prompt-file"))
    text = prompt.read_text()
    turn = prompt.parent
    name = turn.parent.name
    if "--workdir" in sys.argv:
        print("Vibe online")
        return 0
    (turn / "argv.json").write_text(json.dumps(sys.argv[1:]))
    resume = "--resume" in sys.argv
    session = arg("--resume" if resume else "--session-id")
    if arg("--output-format") != "json" or Path(arg("--cwd")) != Path.cwd():
        return 2
    if "--no-subagents" not in sys.argv or "--always-approve" in sys.argv:
        return 2
    if name == "busy" or (name in ("slow", "crash") and int(turn.name) == 1):
        (turn / "started").touch()
        for _ in range(600):
            if (turn / "release").exists():
                break
            time.sleep(0.05)
    if name == "lost" and resume:
        print("session not found", file=sys.stderr)
        return 7
    if name == "caploop":
        if int(turn.name) == 1:
            print("Error: max turns reached", file=sys.stderr)
            return 1
        reply = "wrapped" if "PREVIOUS ATTEMPT STOPPED: Error: max turns reached" in text else "no-nudge"
        print(json.dumps(dict(result=reply, session_id=session, usage=dict(total_tokens=10))))
        return 0
    if name == "capdead":
        print("Error: max turns reached", file=sys.stderr)
        return 1
    if name == "broken":
        print("invalid json")
        return 0
    if name == "error":
        print(json.dumps(dict(is_error=True, text="must never leak")))
        return 0
    if name == "alpha":
        reply = "[done] @coordinator ACK" if "@alpha PONG" in text else "@beta PING"
    elif name == "beta":
        reply = "@alpha PONG" if "@beta PING" in text else "READY"
    elif name == "coordinator":
        reply = "summary"
    else:
        reply = f"{name} online"
    print(json.dumps(dict(result=reply, session_id=session, usage=dict(total_tokens=10))))
    return 0


if __name__ == "__main__":
    sys.exit(main())
