//! Native pager entry point. Keep the SQLite writer and scheduler in one engine.
//! Using exec preserves signal delivery, stdio, and watch's timeout status (124).
use clap::{Args, ValueEnum};
use std::ffi::OsString;
use std::process::Command;

#[derive(Debug, Clone, Copy, ValueEnum)]
pub enum Operation {
    Init,
    Add,
    Post,
    Read,
    Watch,
    Run,
    Status,
    Kill,
    Start,
    Stop,
    Model,
    Coordinate,
    Mcp,
    Bridge,
    Export,
    Doctor,
}

#[derive(Debug, Clone, Args)]
#[command(after_help = "Use grok-swarm <operation> --help for engine options.")]
pub struct SwarmArgs {
    /// Board or supervisor operation
    pub operation: Operation,
    /// Options for this operation, forwarded verbatim to grok-swarm
    #[arg(
        trailing_var_arg = true,
        allow_hyphen_values = true,
        value_name = "ARG"
    )]
    pub args: Vec<OsString>,
}

impl SwarmArgs {
    fn command(self, engine: OsString) -> Command {
        let mut cmd = Command::new(engine);
        let name = self
            .operation
            .to_possible_value()
            .expect("visible operation");
        cmd.arg(name.get_name()).args(self.args);
        cmd
    }
}

pub fn run(args: SwarmArgs) -> anyhow::Result<()> {
    let engine = std::env::var_os("GROK_SWARM_BIN").unwrap_or_else(|| "grok-swarm".into());
    let mut cmd = args.command(engine);
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        let err = cmd.exec();
        Err(anyhow::Error::new(err)
            .context("cannot execute grok-swarm (check PATH or GROK_SWARM_BIN)"))
    }
    #[cfg(not(unix))]
    {
        let status = cmd.status()?;
        std::process::exit(status.code().unwrap_or(1))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use clap::Parser;

    #[derive(Parser)]
    struct Parse {
        #[command(flatten)]
        args: SwarmArgs,
    }

    #[test]
    fn operations_round_trip() {
        for op in [
            "init", "add", "post", "read", "watch", "run", "status", "kill",
        ] {
            let cmd = Parse::try_parse_from(["swarm", op, "--swarm", "one"])
                .unwrap()
                .args
                .command("engine".into());
            assert_eq!(cmd.get_args().collect::<Vec<_>>(), [op, "--swarm", "one"]);
        }
        assert!(Parse::try_parse_from(["swarm", "other"]).is_err());
    }

    #[test]
    fn preserve_values_without_a_shell() {
        let text = "@worker 'quoted' $HOME\nsecond line";
        let cmd = Parse::try_parse_from(["swarm", "post", "--text", text])
            .unwrap()
            .args
            .command("engine with spaces".into());
        assert_eq!(cmd.get_program(), "engine with spaces");
        assert_eq!(cmd.get_args().collect::<Vec<_>>(), ["post", "--text", text]);
    }
}
