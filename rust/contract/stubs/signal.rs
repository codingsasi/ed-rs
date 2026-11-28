//! from signal.c (may use the libc crate)
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct SignalState {}

impl Ed {
    pub fn disable_interrupts(&mut self) { todo!() }
    pub fn enable_interrupts(&mut self) { todo!() }
    pub fn home_directory(&mut self) -> Option<Vec<u8>> { todo!() }
    pub fn set_signals(&mut self) { todo!() }
    pub fn set_window_lines(&mut self, lines: i32) { todo!() }
    pub fn window_columns(&self) -> i32 { todo!() }
    pub fn window_lines(&self) -> i32 { todo!() }
    /// Replaces longjmp. Signal handlers only set atomic flags; this handles
    /// them. A pending SIGHUP is handled as in sighup_handler (save to
    /// ed.hup, exit). Returns true if a SIGINT was pending (the caller then
    /// reports the "Interrupt" error as main_loop.c does after longjmp).
    pub fn check_signals(&mut self) -> bool { todo!() }
}
