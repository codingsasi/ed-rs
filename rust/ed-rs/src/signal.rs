//! from signal.c
//!
//! HAND-WRITTEN (hand edit H19, docs/hand-edits.md). The LLM translation
//! called Rust code from inside its signal handlers, which aborted the
//! process on the first SIGINT or SIGHUP, and main_loop never handled the
//! signals. Without longjmp, the design in the contract is used: handlers
//! only set atomic flags; they are installed without SA_RESTART so that a
//! blocking read of stdin returns EINTR; the flags are acted on at safe points
//! (`signal_poll` in get_stdin_line, `check_signals` in main_loop,
//! `enable_interrupts`), with the same effects as the C handlers.

use crate::ed::*;
use std::sync::atomic::{AtomicBool, Ordering};

static SIGHUP_FLAG: AtomicBool = AtomicBool::new(false);
static SIGINT_FLAG: AtomicBool = AtomicBool::new(false);
static SIGWINCH_FLAG: AtomicBool = AtomicBool::new(false);

extern "C" fn on_sighup(_: libc::c_int) {
    SIGHUP_FLAG.store(true, Ordering::SeqCst);
}
extern "C" fn on_sigint(_: libc::c_int) {
    SIGINT_FLAG.store(true, Ordering::SeqCst);
}
extern "C" fn on_sigwinch(_: libc::c_int) {
    SIGWINCH_FLAG.store(true, Ordering::SeqCst);
}

fn set_signal(signum: libc::c_int, handler: libc::sighandler_t) {
    unsafe {
        let mut sa: libc::sigaction = std::mem::zeroed();
        sa.sa_sigaction = handler;
        libc::sigemptyset(&mut sa.sa_mask);
        sa.sa_flags = 0; // no SA_RESTART: a blocked read returns EINTR
        libc::sigaction(signum, &sa, std::ptr::null_mut());
    }
}

pub struct SignalState {
    /// if > 0, signals stay pending
    pub mutex: i32,
    /// LINES or argument of z command
    pub user_lines: i32,
    /// scroll lines set by the SIGWINCH handler
    pub window_lines_: i32,
    pub window_columns_: i32,
    home: Option<Option<Vec<u8>>>,
}

impl Default for SignalState {
    fn default() -> Self {
        // the C statics' initial values
        SignalState { mutex: 0, user_lines: -1, window_lines_: 22, window_columns_: 76, home: None }
    }
}

impl Ed {
    pub fn disable_interrupts(&mut self) {
        self.signal.mutex += 1;
    }

    pub fn enable_interrupts(&mut self) {
        self.signal.mutex -= 1;
        if self.signal.mutex <= 0 {
            self.signal.mutex = 0;
            if SIGHUP_FLAG.load(Ordering::SeqCst) {
                self.signal_sighup();
            }
            // a pending SIGINT is reported by main_loop (check_signals)
        }
    }

    pub fn home_directory(&mut self) -> Option<Vec<u8>> {
        if self.signal.home.is_none() {
            use std::os::unix::ffi::OsStrExt;
            let hd = std::env::var_os("HOME").filter(|h| !h.is_empty()).map(|h| h.as_bytes().to_vec());
            self.signal.home = Some(hd);
        }
        self.signal.home.clone().unwrap()
    }

    /// sighup_handler: save the buffer to ed.hup (or $HOME/ed.hup) and exit
    fn signal_sighup(&mut self) {
        SIGHUP_FLAG.store(false, Ordering::SeqCst);
        let hb: &[u8] = b"ed.hup";
        let last = self.last_addr();
        if last <= 0 || !self.modified() || self.write_file(hb, b"w", 1, last) >= 0 {
            crate::out::flush();
            std::process::exit(0);
        }
        let hd = match self.home_directory() {
            Some(h) if !h.is_empty() => h,
            _ => std::process::exit(1),
        };
        let mut hup = hd.clone();
        if *hd.last().unwrap() != b'/' {
            hup.push(b'/');
        }
        if hup.len() + hb.len() + 1 >= self.path_max(&[]) as usize {
            std::process::exit(1);
        }
        hup.extend_from_slice(hb);
        let ok = self.write_file(&hup, b"w", 1, last) >= 0;
        crate::out::flush();
        std::process::exit(if ok { 0 } else { 1 });
    }

    fn signal_sigwinch(&mut self) {
        let mut ws: libc::winsize = unsafe { std::mem::zeroed() };
        if unsafe { libc::ioctl(0, libc::TIOCGWINSZ, &mut ws) } >= 0 {
            // sanity check values of environment vars
            if ws.ws_row > 2 && ws.ws_row < 600 {
                self.signal.window_lines_ = ws.ws_row as i32 - 2;
            }
            if ws.ws_col > 8 && ws.ws_col < 1800 {
                self.signal.window_columns_ = ws.ws_col as i32 - 4;
            }
        }
    }

    pub fn set_signals(&mut self) {
        self.signal_sigwinch();
        if unsafe { libc::isatty(0) } == 1 {
            set_signal(libc::SIGWINCH, on_sigwinch as libc::sighandler_t);
        }
        set_signal(libc::SIGHUP, on_sighup as libc::sighandler_t);
        set_signal(libc::SIGQUIT, libc::SIG_IGN);
        set_signal(libc::SIGINT, on_sigint as libc::sighandler_t);
    }

    pub fn set_window_lines(&mut self, lines: i32) {
        self.signal.user_lines = lines;
    }

    pub fn window_columns(&self) -> i32 {
        self.signal.window_columns_
    }

    pub fn window_lines(&self) -> i32 {
        let user_lines = if self.signal.user_lines < 0 {
            // initial size from LINES (strtol: leading number)
            std::env::var("LINES")
                .ok()
                .and_then(|p| {
                    let d: String = p.trim_start().chars().take_while(|c| c.is_ascii_digit()).collect();
                    d.parse::<i64>().ok()
                })
                .filter(|&n| n > 0 && n <= i32::MAX as i64)
                .map(|n| n as i32)
                .unwrap_or(0)
        } else {
            self.signal.user_lines
        };
        if user_lines > 0 { user_lines } else { self.signal.window_lines_ }
    }

    /// Handle SIGWINCH and SIGHUP (unless interrupts are disabled). Returns
    /// whether a SIGINT is pending, without clearing it. Used by
    /// get_stdin_line on EINTR to decide whether to keep reading.
    pub fn signal_poll(&mut self) -> bool {
        if SIGWINCH_FLAG.swap(false, Ordering::SeqCst) {
            self.signal_sigwinch();
        }
        if self.signal.mutex <= 0 && SIGHUP_FLAG.load(Ordering::SeqCst) {
            self.signal_sighup();
        }
        SIGINT_FLAG.load(Ordering::SeqCst)
    }

    /// Replaces longjmp. Returns true (and clears it) if a SIGINT was
    /// pending; the caller then reports "Interrupt" as main_loop.c does.
    pub fn check_signals(&mut self) -> bool {
        self.signal_poll();
        SIGINT_FLAG.swap(false, Ordering::SeqCst)
    }
}
