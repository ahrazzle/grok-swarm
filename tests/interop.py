"""Exercise a separate Vibe Swarm checkout without running either provider."""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

GROK = Path(__file__).resolve().parents[1] / "bin/grok-swarm"


def main():
    p = argparse.ArgumentParser()
    p.add_argument("vibe_swarm", type=Path)
    args = p.parse_args()
    vibe = args.vibe_swarm.resolve()
    with tempfile.TemporaryDirectory() as tmp:
        for owner, peer, name in ((vibe, GROK, "vibe"), (GROK, vibe, "grok")):

            def call(exe, action, *options):
                return json.loads(
                    subprocess.check_output([exe, action, "--swarm", name, "--state-dir", tmp, *options])
                )

            call(owner, "init", "--title", "interop", "--workdir", tmp)
            call(vibe, "add", "--name", "a", "--brief", "one")
            call(GROK, "add", "--name", "b", "--brief", "two", "--context", "250k")
            call(vibe, "post", "--as", "a", "--text", "@b hello")
            call(GROK, "post", "--as", "b", "--text", "@a reply")
            left = call(owner, "read", "--since", "0", "--json")
            right = call(peer, "read", "--since", "0", "--json")
            roster = call(vibe, "read", "--status", "--json")["members"]
            if (
                left != right
                or left["head_seq"] != 4
                or [m["backend"] for m in roster] != ["vibe", "grok"]
            ):
                raise RuntimeError("interop mismatch")
            for exe, recipient, seq in ((vibe, "a", 4), (GROK, "b", 3)):
                data = call(exe, "watch", "--since", "2", "--timeout", "0", "--for", recipient, "--json")
                if [m["seq"] for m in data["messages"]] != [seq]:
                    raise RuntimeError("routing mismatch")
            call(GROK, "kill", "--name", "all")
            print(f"PASS {name}-created board, shared roster, posts, reads and watches")


if __name__ == "__main__":
    main()
