"""Fault injection against real SQLite, process groups and the offline CLI."""

import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

sys.path[:0] = [str(Path(__file__).resolve().parent), str(Path(__file__).resolve().parents[1])]
from support import check, fixture, until

from grok_swarm.board import Board
from grok_swarm.processes import identity
from grok_swarm.watch import watch


def expect(error, func, *args):
    try:
        func(*args)
    except error:
        return
    raise RuntimeError(f"expected {error.__name__}")


def locking():
    with fixture() as (f, b), Board(f.path) as peer:
        peer.db.execute("PRAGMA busy_timeout=50")
        with b.write():
            b._post("coordinator", "locked")
            check(peer.head() == 0, "dirty read")
            expect(sqlite3.OperationalError, peer.post, "coordinator", "contended")
        check(peer.post("coordinator", "after")["seq"] == 2, "lost lock")
        b.db.execute("""CREATE TRIGGER fail_batch BEFORE INSERT ON members WHEN new.name='batch-2'
                        BEGIN SELECT RAISE(ABORT,'batch failure'); END""")
        expect(sqlite3.IntegrityError, b.add_member, "batch", "test", None, None, "branch", 2)
        check(
            b.head() == 2 and not b.roster() and not (b.directory / "workspaces/batch-1").exists(),
            "rollback",
        )
        check(b.db.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "corruption")
    print("PASS contention, snapshot visibility and failed batch rollback")


def wake():
    with fixture() as (f, b):
        b.add_member("slow", "delayed")
        f.cli("start")
        until((f.turn("slow") / "started").exists)
        f.cli("run", rc=1)
        b.post("coordinator", "mail@slow @slowly")
        b.post("coordinator", "@SLOW arrived mid-turn")
        (f.turn("slow") / "release").touch()
        until(lambda: b.member("slow")["turns_run"] == 2 and b.member("slow")["state"] == "waiting")
        check("arrived mid-turn" in (f.turn("slow", 2) / "wake.txt").read_text(), "lost mention")
        check(f.cli("stop")["stopped"], "daemon stop")
        check(not f.cli("stop")["stopped"], "double stop")
        with patch("grok_swarm.watch.ctypes.CDLL", return_value=object()):
            check([m["seq"] for m in watch(b, "slow", 1, True, 0)] == [3], "poll fallback")
    print("PASS duplicate supervisor exclusion, mid-turn wake and inotify fallback")


def kill():
    with fixture() as (f, b):
        with subprocess.Popen(
            [sys.executable, "-I", "-c", "import time; time.sleep(20)"], start_new_session=True
        ) as unrelated:
            try:
                b.add_member("stale", "stale PID")
                with b.write():
                    b.update("stale", pid=unrelated.pid, pid_birth="wrong")
                b.kill("stale")
                check(unrelated.poll() is None, "signaled an unrelated process")
            finally:
                unrelated.terminate()
        b.add_member("busy", "keep running", workspace="branch")
        f.cli("start")
        until((f.turn("busy") / "started").exists)
        member = b.member("busy")
        check(member["pid_birth"] == identity(member["pid"]) is not None, "missing process")
        f.cli("kill", "--name", "busy")
        until(lambda: identity(member["pid"]) is None)
        b.post("coordinator", "@busy should stay dead")
        expect(ValueError, b.post, "busy", "late reply")
        f.cli("stop")
        check(
            b.member("busy")["state"] == "killed" and b.member("busy")["turns_run"] == 1, "resurrection"
        )
        check(not Path(member["workspace_path"]).exists() and not b.kill("busy")["killed"], "cleanup")
        b.add_member("tamper", "path check", workspace="branch")
        location = Path(b.member("tamper")["workspace_path"])
        location.rename(location.with_suffix(".saved"))
        location.symlink_to(f.work)
        try:
            expect(ValueError, b.kill, "tamper")
            check(f.work.is_dir(), "removed symlink target")
        finally:
            location.unlink()
            location.with_suffix(".saved").rename(location)
        b.kill("tamper")
    print("PASS stale PID, active group kill, no resurrection, symlink and cleanup retry")


def crash():
    with fixture() as (f, b):
        b.add_member("crash", "recover")
        with subprocess.Popen(f.args("start", "--foreground"), env=f.env) as daemon:
            try:
                until((f.turn("crash") / "started").exists)
                before = b.member("crash")
            finally:
                daemon.kill()
                daemon.wait(timeout=4)
        check(b.member("crash")["state"] == "working", "crash not simulated")
        f.cli("run")
        after = b.member("crash")
        check(identity(before["pid"]) is None and after["session_id"] != before["session_id"], "orphan")
        check(
            after["state"] == "waiting" and after["turns_run"] == 2 and b.head() == 2,
            "recovery duplicated",
        )
    print("PASS supervisor SIGKILL, orphan cleanup and fresh-session replay")


def fallback():
    with fixture() as (f, b):
        b.add_member("lost", "resume")
        f.cli("run")
        old = b.member("lost")["session_id"]
        b.post("coordinator", "@lost follow up")
        f.cli("run", "--max-restarts", "1")
        member = b.member("lost")
        check(member["restart_count"] == 1 and member["session_id"] != old, "session did not reset")
        check("follow up" in (f.turn("lost", 3) / "wake.txt").read_text() and b.head() == 4, "replay")
        for name in ("broken", "error"):
            b.add_member(name, "invalid output")
        f.cli("run", "--max-restarts", "0", rc=1)
        check(all(b.member(n)["state"] == "stopped" for n in ("broken", "error")), "bad envelope")
        check("must never leak" not in json.dumps(b.messages()), "posted failure")
        check(len(b.matches("coordinator", 4)) == 2, "missing failure alerts")
    print("PASS rejected resume, malformed JSON, error envelope and failure budget")


def guard():
    with fixture() as (f, b):
        b.add_member("busy", "timeout", time_limit=1)
        f.cli("run", "--min-mem-gib", "999999999", "--timeout", "0.2", rc=1)
        check(b.member("busy")["turns_run"] == 0, "launched despite guard")
        start = time.monotonic()
        f.cli("run", "--max-restarts", "0", rc=1)
        check(time.monotonic() - start < 8 and b.member("busy")["state"] == "stopped", "timeout failed")
    print("PASS forced RAM denial and worker timeout")


if __name__ == "__main__":
    for case in (locking, wake, kill, crash, fallback, guard):
        case()
