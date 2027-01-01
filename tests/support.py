"""Hermetic CLI fixtures shared by verification and fault injection."""

import json
import os
import subprocess
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

from grok_swarm.board import Board, db_path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "bin/grok-swarm"
FAKE = str(ROOT / "tests/fake_grok.py")
LIMITS = ["--min-mem-gib", "0", "--max-load1", "100000"]


def check(value, detail):
    if not value:
        raise RuntimeError(detail)


def until(test, seconds=8):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if test():
            return
        time.sleep(0.025)
    raise TimeoutError("condition never became true")


class Fixture:
    def __init__(self, tmp):
        self.tmp = Path(tmp)
        self.work = self.tmp / "trusted project"
        self.work.mkdir()
        self.env = {
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("GROK_SWARM_", "VIBE_SWARM_", "FAKE_", "GIT_"))
        }
        self.env.update(
            GROK_SWARM_HOME=tmp, GROK_SWARM_GROK=FAKE, GROK_SWARM_CODEX=FAKE, GROK_SWARM_VIBE=FAKE
        )
        self.path = db_path("test", tmp)

    def args(self, action, *args):
        limits = LIMITS if action in ("run", "start") else []
        return [CLI, action, "--swarm", "test", *limits, *args]

    def cli(self, *args, rc=0, stdin=None):
        run = subprocess.run(
            self.args(*args), env=self.env, timeout=20, capture_output=True, text=True, input=stdin
        )
        check(run.returncode == rc, (args, run.returncode, run.stdout, run.stderr))
        if rc == 0:
            check(not run.stderr, run.stderr)
            if stdin is not None:
                return [json.loads(line) for line in run.stdout.splitlines()]
            return json.loads(run.stdout)

    def turn(self, name, n=1):
        return self.path.parent / "turns" / name / f"{n:06d}"

    def events(self):
        return [
            json.loads(line) for line in (self.path.parent / "events.jsonl").read_text().splitlines()
        ]


@contextmanager
def fixture(slots=2):
    with tempfile.TemporaryDirectory() as tmp:
        f = Fixture(tmp)
        f.cli("init", "--title", "test", "--workdir", f.work, "--max-concurrent", str(slots))
        with Board(f.path) as board:
            try:
                yield f, board
            finally:
                if (board.directory / "supervisor.pid").exists():
                    f.cli("stop")
                board.kill("all")
