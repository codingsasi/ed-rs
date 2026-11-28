//! Standard output with C stdio buffering (hand edit H17, docs/hand-edits.md).
//!
//! C ed writes with printf/putchar and flushes stdout only in main_loop.c
//! (at the top of each command, after the prompt, after echoing a shell
//! command) and at exit. glibc makes stdout line-buffered on a terminal and
//! fully buffered otherwise. Output order relative to shell commands, whose
//! output goes straight to fd 1, depends on this, so Rust's always
//! line-buffered `Stdout` cannot be used. `print!` and `println!` in this
//! crate are redirected here by macros in main.rs.

use std::cell::RefCell;
use std::io::Write;

/// glibc's buffer size for a pipe or regular file (st_blksize)
const BLOCK: usize = 4096;

thread_local! {
    static BUF: RefCell<Vec<u8>> = RefCell::new(Vec::with_capacity(BLOCK));
    static TTY: bool = unsafe { libc::isatty(1) == 1 };
}

fn write_fd(bytes: &[u8]) {
    let mut out = std::io::stdout().lock();
    let _ = out.write_all(bytes);
    let _ = out.flush();
}

/// putchar / fputs / printf on stdout
pub fn write(bytes: &[u8]) {
    let tty = TTY.with(|t| *t);
    BUF.with(|b| {
        let mut b = b.borrow_mut();
        b.extend_from_slice(bytes);
        if tty {
            // line buffered: write up to and including the last newline
            if let Some(i) = b.iter().rposition(|&c| c == b'\n') {
                write_fd(&b[..=i]);
                b.drain(..=i);
            }
        } else {
            // fully buffered: write whole blocks as the buffer fills
            while b.len() >= BLOCK {
                write_fd(&b[..BLOCK]);
                b.drain(..BLOCK);
            }
        }
    });
}

/// fflush( stdout )
pub fn flush() {
    BUF.with(|b| {
        let mut b = b.borrow_mut();
        if !b.is_empty() {
            write_fd(&b);
            b.clear();
        }
    });
}
