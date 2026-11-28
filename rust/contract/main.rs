//! Hand-written entry point (not produced by the LLM).
use std::os::unix::ffi::OsStringExt;

pub mod buffer;
pub mod carg_parser;
pub mod cli;
pub mod ed;
pub mod global;
pub mod io;
pub mod main_loop;
pub mod regex;
pub mod signal;

fn main() {
    let args: Vec<Vec<u8>> = std::env::args_os().map(|a| a.into_vec()).collect();
    let code = cli::ed_main(args);
    use std::io::Write;
    let _ = std::io::stdout().flush();
    std::process::exit(code);
}
