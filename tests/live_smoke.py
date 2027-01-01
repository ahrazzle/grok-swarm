"""Billable, real Grok sessions. No test backend or generated board replies."""

import json
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MODEL = "grok-4.7-build-fast"
ROLES = {
    "alpha": "First turn output exactly @beta PING. Once beta sends PONG, output exactly [done] @coordinator ACK.",
    "beta": "If alpha has posted PING output exactly @alpha PONG. Otherwise output exactly READY.",
}


def check(condition, message):
    if not condition:
        raise RuntimeError(message)


def main():
    exe = shutil.which("grok")
    check(exe, "grok missing")
    version = subprocess.check_output([exe, "--version"], text=True).strip()
    check(version.startswith("grok "), "unexpected grok binary")
    with tempfile.TemporaryDirectory() as temp:
        env = dict(os.environ, GROK_SWARM_GROK=exe, GROK_SWARM_HOME=temp)
        board = Path(temp) / "live"
        work = Path(temp) / "project"
        work.mkdir()

        def cli(action, *args):
            run = subprocess.run(
                [ROOT / "bin/grok-swarm", action, "--swarm", "live", *args],
                env=env,
                capture_output=True,
                text=True,
                timeout=125,
            )
            if run.returncode:
                raise RuntimeError(f"{action} rc={run.returncode} {run.stderr}")
            return json.loads(run.stdout)

        cli("init", "--title", "Grok live exchange", "--workdir", work, "--max-concurrent", "2")
        for name, role in ROLES.items():
            cli(
                "add",
                "--name",
                name,
                "--brief",
                role,
                "--model",
                MODEL,
                "--thinking",
                "low",
                "--time-limit",
                "40",
                "--max-turns",
                "1",
            )
        run = cli("run", "--timeout", "105", "--max-wakes", "5", "--max-restarts", "0")
        data = cli("export")
        transcript = [f"#{m['seq']} {m['sender']}> {m['text']}" for m in data["messages"]]
        print(version, MODEL, "low")
        print(*transcript, sep="\n")
        posts = [(m["sender"], m["text"]) for m in data["messages"] if m["sender"] in ROLES]
        exchange = [p for p in posts if p != ("beta", "READY")]
        check(
            exchange
            == [("alpha", "@beta PING"), ("beta", "@alpha PONG"), ("alpha", "[done] @coordinator ACK")],
            "exchange did not converge",
        )
        events = [json.loads(line) for line in (board / "events.jsonl").read_text().splitlines()]
        ends = [e for e in events if e["event"] == "turn_end"]
        check(run["idle"] and run["wakes"] == len(ends) == len(posts), "unaccounted turns")
        check(all(e["rc"] == 0 for e in ends), "turn failed")
        sessions = set()
        for m in data["members"]:
            check(m["state"] == "waiting" and not m["pid"] and not m["restart_count"], "not parked")
            sessions.add(m["session_id"])
            replies = []
            for path in sorted((board / "turns" / m["name"]).glob("*/stdout.json")):
                raw = json.loads(path.read_text())
                check(
                    raw["sessionId"] == m["session_id"] and MODEL in raw["modelUsage"],
                    "session/model mismatch",
                )
                check(
                    raw["modelUsage"][MODEL]["modelCalls"] > 0 and raw["num_turns"] == 1, "invalid usage"
                )
                replies.append(raw["text"].strip())
            check(replies == [t for n, t in posts if n == m["name"]], "reply provenance failure")
        check(len(sessions) == 2 and any(e.get("resume") for e in events), "no isolated resume")
        receipt = dict(
            version=version,
            model=MODEL,
            thinking="low",
            transcript=transcript,
            turns=len(ends),
            resumed=sum(bool(e.get("resume")) for e in events),
            states={m["name"]: m["state"] for m in data["members"]},
            rc=0,
        )
        (ROOT / "LIVE_SMOKE_RECEIPT.json").write_text(json.dumps(receipt, indent=2) + "\n")
        print(f"PASS {len(ends)} live turns, two sessions, resumed, both waiting, rc=0")


if __name__ == "__main__":
    main()
