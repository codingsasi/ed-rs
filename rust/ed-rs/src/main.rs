//! Hand-written entry point (not produced by the LLM).
use std::os::unix::ffi::OsStringExt;

// print! and println! go through out.rs, which buffers like C stdio (hand edit H17).
// Defined before the modules so that they shadow the std macros in all of them.
macro_rules! print {
    ($($arg:tt)*) => { $crate::out::write(format!($($arg)*).as_bytes()) };
}
macro_rules! println {
    () => { $crate::out::write(b"\n") };
    ($($arg:tt)*) => {{ let mut s = format!($($arg)*); s.push('\n'); $crate::out::write(s.as_bytes()) }};
}

pub mod out;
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
    out::flush();
    std::process::exit(code);
}
