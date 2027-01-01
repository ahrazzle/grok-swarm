//! End-to-end execution through the pager adapter and the offline backend.
use std::path::{Path, PathBuf};
use std::process::Command;

struct Temp(PathBuf);

impl Drop for Temp {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

#[test]
fn board_lifecycle() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("../..");
    let dir = std::env::temp_dir().join(format!("grok-swarm-test-{}", std::process::id()));
    std::fs::create_dir(&dir).unwrap();
    let _cleanup = Temp(dir.clone());
    let invoke = |op: &str, args: &[&str], code: i32| {
        let out = Command::new(env!("CARGO_BIN_EXE_grok-harness"))
            .env("GROK_SWARM_BIN", root.join("bin/grok-swarm"))
            .env("GROK_SWARM_GROK", root.join("tests/fake_grok.py"))
            .env("GROK_SWARM_HOME", &dir)
            .env_remove("GROK_SWARM_BANNED_MODELS")
            .env_remove("VIBE_SWARM_BANNED_MODELS")
            .current_dir(&dir)
            .args(["swarm", op, "--swarm", "demo"])
            .args(args)
            .output()
            .unwrap();
        assert_eq!(out.status.code(), Some(code), "{op}: {:?}", out);
        String::from_utf8(out.stdout).unwrap()
    };
    invoke("init", &["--title", "Test", "--workdir", "."], 0);
    invoke("add", &["--name", "worker", "--brief", "answer"], 0);
    invoke("post", &["--text", "@worker $HOME"], 0);
    assert!(invoke("read", &[], 0).contains("@worker $HOME"));
    invoke(
        "watch",
        &["--for", "worker", "--since", "2", "--timeout", "0"],
        124,
    );
    invoke(
        "run",
        &[
            "--min-mem-gib",
            "0",
            "--max-load1",
            "100000",
            "--timeout",
            "10",
        ],
        0,
    );
    assert!(invoke("status", &[], 0).contains("waiting"));
    assert!(invoke("read", &[], 0).contains("worker online"));
    invoke("kill", &["--name", "all"], 0);
    assert!(invoke("status", &[], 0).contains("killed"));
}
