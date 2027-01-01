# Pager integration

Use the grok-build checkout matching SOURCE_REV. From this repository run

```sh
export PATH="$PWD/bin:$PATH"
cargo test --locked --manifest-path upstream_patch/rust/Cargo.toml
cmp upstream_patch/SOURCE_REV "$GROK_BUILD/SOURCE_REV"
git -C "$GROK_BUILD" apply --check "$PWD/upstream_patch/grok-swarm.patch"
git -C "$GROK_BUILD" apply "$PWD/upstream_patch/grok-swarm.patch"
(cd "$GROK_BUILD" && cargo build -p xai-grok-pager-bin)
"$GROK_BUILD/target/debug/xai-grok-pager" swarm doctor
```

The patch includes swarm.rs. It extends the pager Command enum and both exhaustive startup matches, then dispatches after sandbox setup. Rust validates the operation and passes arguments directly to the Python engine. Keep grok-swarm on PATH or set GROK_SWARM_BIN to its absolute path. Set GROK_SWARM_GROK to select the headless worker binary. The harness imports the same module. It does not compile the full pager.

Engine options such as --tools-mode and --tool-turns are forwarded
verbatim, so the pager patch needs no change for new Python flags.
