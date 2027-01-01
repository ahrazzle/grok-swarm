//! Test the actual module under a small replica of the pager's parse boundary.
use clap::{Parser, Subcommand};

#[path = "../swarm.rs"]
mod swarm;

#[derive(Parser)]
struct PagerArgs {
    #[arg(value_name = "PROMPT")]
    prompt: Vec<String>,
    #[command(subcommand)]
    command: Option<Command>,
}

#[derive(Subcommand)]
enum Command {
    Swarm(swarm::SwarmArgs),
}

fn main() -> anyhow::Result<()> {
    match PagerArgs::parse().command {
        Some(Command::Swarm(args)) => swarm::run(args),
        None => anyhow::bail!("expected swarm command"),
    }
}

#[test]
fn command_precedes_positional_prompt() {
    let parsed = PagerArgs::try_parse_from(["grok", "swarm", "watch", "--timeout", "0"]).unwrap();
    assert!(matches!(parsed.command, Some(Command::Swarm(_))));
    assert!(parsed.prompt.is_empty());
}
