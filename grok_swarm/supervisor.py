# Adapted for grok-swarm from vibe-swarm, Copyright 2026 Silicon Concordat (Apache-2.0).
"""One foreground scheduler per swarm, with a flock held for its lifetime."""

import fcntl
import math
import os
import signal
import subprocess
import time
import uuid
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

from . import processes, workers
from .board import event, model_settings


def host():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1024**2, os.getloadavg()[0]
    raise OSError("MemAvailable missing from /proc/meminfo")


def admitted(mem, load, active, limit, min_mem_gib=8.0, max_load1=12.0):
    return mem >= min_mem_gib and load <= max_load1 and active < limit


def eligible(board, member):
    state = member["state"]
    if state == "pending":
        return member["retry_at"] <= time.time()
    if state in ("waiting", "stopped"):
        return bool(board.matches(member["name"], member["parked_since_seq"], member["mentions_only"]))
    return False


@dataclass
class Turn:
    worker: dict
    directory: Path
    start_seq: int
    process: subprocess.Popen | None = None
    deadline: float = 0
    error: str = ""


def launch(board, name):
    # Recheck the queue under the same write lock as PID registration.
    with board.write():
        m = board.member(name)
        if not eligible(board, m):
            return None
        replay = bool(m["reset_session"])
        if replay:
            m.update(session_id=str(uuid.uuid4()), has_started=0)
        seq = 0 if replay or m["backend"] == "codex" or name == "coordinator" else m["parked_since_seq"]
        messages = board.messages(seq, None)
        number = m["turns_run"] + 1
        retry_note = m.get("retry_note")
        directory = board.directory / "turns" / name / f"{number:06d}"
        directory.mkdir(parents=True, exist_ok=True)
        turn = Turn(m, directory, board.head())
        pid = None
        try:
            model_settings(m["model"], m["thinking"], m["backend"])
            args = workers.command(board, m, directory, messages, note=retry_note)
            with ExitStack() as stack:
                out = stack.enter_context((directory / "stdout.json").open("wb"))
                err = stack.enter_context((directory / "stderr.log").open("wb"))
                source = subprocess.DEVNULL
                if m["backend"] == "codex":
                    source = stack.enter_context((directory / "wake.txt").open("rb"))
                turn.process = subprocess.Popen(
                    args,
                    env=dict(os.environ, CUDA_VISIBLE_DEVICES=""),
                    cwd=m["workspace_path"],
                    stdin=source,
                    stdout=out,
                    stderr=err,
                    start_new_session=True,
                )
            pid = turn.process.pid
            turn.deadline = time.monotonic() + m["time_limit"]
        except (OSError, ValueError) as exc:
            turn.error = str(exc)
        board.update(
            name,
            state="working",
            pid=pid,
            pid_birth=processes.identity(pid),
            session_id=m["session_id"],
            has_started=int(bool(pid or m["has_started"])),
            turns_run=number,
            retry_at=0,
            reset_session=0,
            retry_note=None,
        )
    event(
        board.directory,
        "turn_start",
        name=name,
        turn=number,
        pid=pid,
        session_id=m["session_id"],
        resume=bool(m["has_started"] and m["backend"] != "codex"),
        replay=replay,
        since=seq,
        head_seq=turn.start_seq,
        model=m["model"],
        thinking=m["thinking"],
    )
    return turn


def auto_cursor(board, turn):
    # Never skip a peer's message arriving between the launch snapshot and an own post.
    after = board.messages(turn.start_seq, None)
    if after and all(msg["sender"] == turn.worker["name"] for msg in after):
        return after[-1]["seq"]
    return turn.start_seq


def _tail_text(path, limit=16384):
    try:
        with path.open("rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - limit))
            return fh.read().decode("utf-8", errors="ignore")
    except OSError:
        return ""


def is_max_turns_error(turn):
    haystacks = [turn.error or "", _tail_text(turn.directory / "stderr.log")]
    haystacks.append(_tail_text(turn.directory / "stdout.json"))
    return any("max turns reached" in text.lower() for text in haystacks)


def max_turns_nudge(member):
    if member["tools_mode"] != "none":
        limit = member["tool_turns"] or member["max_turns"]
        kind = "tool_turns"
    else:
        limit = member["max_turns"]
        kind = "max_turns"
    return (
        f"PREVIOUS ATTEMPT STOPPED: Error: max turns reached ({kind}={limit}). "
        "Do NOT restart full exploration from scratch. Check files already written in the workspace, "
        "batch independent commands/reads, save partial state promptly, and return your board post "
        "before hitting the turn limit."
    )


def failure(board, member, turn, rc, max_restarts):
    name = member["name"]
    hit_max_turns = is_max_turns_error(turn)
    if hit_max_turns:
        limit = (
            (member["tool_turns"] or member["max_turns"])
            if member["tools_mode"] != "none"
            else member["max_turns"]
        )
        reason = f"rc={rc} max turns reached (limit={limit})"
        nudge = max_turns_nudge(member)
        reason_code = "max_turns_reached"
    else:
        reason = f"rc={rc} {turn.error or 'see private turn logs'}"
        nudge = None
        reason_code = None
    failures = member["failures"] + 1
    exhausted = failures > max_restarts
    board.update(
        name,
        last_error=reason,
        restart_count=member["restart_count"] + 1,
        state="stopped" if exhausted else "pending",
        failures=0 if exhausted else failures,
        retry_at=0 if exhausted else time.time() + min(60, 2 ** min(failures - 1, 6)),
        reset_session=1,
        retry_note=None if exhausted else nudge,
        mentions_only=1 if exhausted else member["mentions_only"],
        parked_since_seq=turn.start_seq if exhausted else member["parked_since_seq"],
    )
    extra = dict(reason_code=reason_code) if reason_code else {}
    event(board.directory, "worker_error", name=name, rc=rc, failures=failures, error=reason, **extra)
    if exhausted:
        detail = ", max turns reached" if hit_max_turns else ""
        return board._post(
            name, f"@coordinator {name} stopped after {failures} failed attempts (rc={rc}{detail})."
        )


def finish(board, turn, rc, max_restarts, stopping=False):
    name = turn.worker["name"]
    posted = None
    if rc == 0 and not stopping:
        try:
            text = workers.reply(turn)
        except (OSError, ValueError) as exc:
            turn.error = str(exc)
            rc = 65
    with board.write():
        m = board.member(name)
        board.update(name, pid=None, pid_birth=None)
        if m["state"] == "killed":
            pass
        elif stopping:
            board.update(name, state="stopped", reset_session=1, parked_since_seq=turn.start_seq)
        elif rc == 0:
            # One transaction for publication and acknowledgment. A crash before
            # commit replays the input without duplicating a published answer.
            posted = board._post(name, text)
            board.update(
                name,
                state="waiting",
                failures=0,
                last_error=None,
                parked_since_seq=auto_cursor(board, turn),
            )
        else:
            posted = failure(board, m, turn, rc, max_restarts)
        final = board.member(name)
    if posted:
        event(board.directory, "msg_posted", **posted)
    info = dict(name=name, turn=final["turns_run"], session_id=turn.worker["session_id"])
    counts = workers.usage(turn.directory)
    if counts:
        event(board.directory, "tokens", **info, **counts)
    event(
        board.directory,
        "turn_end",
        **info,
        rc=rc,
        state=final["state"],
        explicit_park=(turn.directory / "PARKED.json").exists(),
    )


def recover(board):
    for m in board.roster():
        if m["pid"]:
            processes.terminate(m["pid"], m["pid_birth"])
        if m["state"] == "working" or m["pid"]:
            with board.write():
                current = board.member(m["name"])
                state = "pending" if current["state"] == "working" else current["state"]
                board.update(m["name"], pid=None, pid_birth=None, state=state, reset_session=1)


def serve(
    board,
    min_mem_gib=8.0,
    max_load1=12.0,
    max_restarts=3,
    ready=None,
    drain=False,
    max_wakes=100,
    timeout=3600,
):
    for bound in (min_mem_gib, max_load1, max_restarts, max_wakes, timeout):
        if not math.isfinite(bound) or bound < 0:
            raise ValueError("invalid supervisor limits")
    lock = (board.directory / "supervisor.lock").open("a")
    with lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError("supervisor already running") from exc
        stopping = False

        def shutdown(*_):
            nonlocal stopping
            stopping = True

        signal.signal(signal.SIGTERM, shutdown)
        signal.signal(signal.SIGINT, shutdown)
        processes.adopt_orphans()
        recover(board)
        limit = board.meta()["max_concurrent"]
        active = {}
        pidfile = board.directory / "supervisor.pid"
        pidfile.write_text(str(os.getpid()) + "\n")
        idle_version = None
        wakes = 0
        deadline = time.monotonic() + timeout
        try:
            if ready is not None:
                os.write(ready, b"1")
                os.close(ready)
            while not stopping:
                if drain and time.monotonic() >= deadline:
                    raise TimeoutError("swarm run timed out")
                version = board.db.execute("PRAGMA data_version").fetchone()[0]
                if version == idle_version:
                    time.sleep(0.55)
                    continue
                idle_version = None
                for name, turn in list(active.items()):
                    proc = turn.process
                    rc = proc.poll() if proc else 127
                    if rc is None and time.monotonic() > turn.deadline:
                        processes.terminate(proc.pid, board.member(name)["pid_birth"])
                        rc = proc.wait()
                    if rc is not None:
                        finish(board, turn, rc, max_restarts)
                        del active[name]
                processes.reap_orphans(t.process.pid for t in active.values() if t.process)
                queued = False
                for m in sorted(board.roster(), key=lambda item: item["turns_run"]):
                    if stopping or len(active) >= limit:
                        break
                    name = m["name"]
                    if m["state"] == "pending":
                        queued = True
                    if name in active or not eligible(board, m):
                        continue
                    if not admitted(*host(), len(active), limit, min_mem_gib, max_load1):
                        queued = True
                        break
                    if drain and wakes >= max_wakes:
                        if active:
                            break
                        raise ValueError("swarm exceeded wake limit")
                    turn = launch(board, name)
                    if turn:
                        active[name] = turn
                        wakes += 1
                if not stopping and not active and not queued and not processes.children(os.getpid()):
                    if drain:
                        if board.db.execute("PRAGMA data_version").fetchone()[0] != version:
                            continue
                        stopped = [m["name"] for m in board.roster() if m["state"] == "stopped"]
                        if stopped:
                            raise ValueError("stopped workers: " + ", ".join(stopped))
                        return dict(wakes=wakes, head_seq=board.head(), idle=True)
                    idle_version = version
                time.sleep(0.15 if active else 0.55)
            if drain:
                raise InterruptedError("run interrupted")
        finally:
            processes.terminate_groups(
                (turn.process.pid, board.member(name)["pid_birth"])
                for name, turn in active.items()
                if turn.process and turn.process.poll() is None
            )
            for name, turn in active.items():
                proc = turn.process
                finish(board, turn, proc.wait() if proc else 127, max_restarts, stopping=True)
            while processes.children(os.getpid()):
                processes.reap_orphans([])
            pidfile.unlink(missing_ok=True)


def stop(directory):
    path = directory / "supervisor.pid"
    with (directory / "supervisor.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return dict(stopped=False)
        except BlockingIOError:
            pass
        pid = int(path.read_text())
        # Only signal the process holding this swarm's lock.
        lock_file = directory / "supervisor.lock"
        fd = os.pidfd_open(pid)
        try:
            for p in Path(f"/proc/{pid}/fd").iterdir():
                try:
                    if p.readlink() == lock_file:
                        break
                except FileNotFoundError:
                    continue
            else:
                raise ValueError("supervisor PID does not own this lock")
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            os.close(fd)
        until = time.monotonic() + 30
        while time.monotonic() < until:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return dict(stopped=True, pid=pid)
            except BlockingIOError:
                time.sleep(0.05)
        raise TimeoutError("supervisor shutdown timed out")
