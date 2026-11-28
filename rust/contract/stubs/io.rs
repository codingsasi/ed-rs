//! from io.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct IoState {}

impl Ed {
    /// Extends the command line in cur with further stdin lines while it ends
    /// in an escaped newline. On success cur.buf holds the whole extended
    /// line (with its final '\n'), cur.pos is 0 and *len is its length.
    pub fn get_extended_line(&mut self, cur: &mut Cursor, len: &mut i32, strip_escaped_newlines: bool) -> bool { todo!() }
    /// Reads one line from stdin, including its '\n'. *size gets its length.
    /// Returns None on error; at end of input returns Some(empty) with *size 0.
    pub fn get_stdin_line(&mut self, size: &mut i32) -> Option<Vec<u8>> { todo!() }
    pub fn linenum(&self) -> i32 { todo!() }
    pub fn print_lines(&mut self, from: i32, to: i32, pflags: i32) -> bool { todo!() }
    pub fn read_file(&mut self, filename: &[u8], addr: i32, read_only: &mut bool) -> i32 { todo!() }
    /// mode is b"w" or b"a"
    pub fn write_file(&mut self, filename: &[u8], mode: &[u8], from: i32, to: i32) -> i32 { todo!() }
    pub fn reset_unterminated_line(&mut self) { todo!() }
    pub fn unmark_unterminated_line(&mut self, lp: NodeId) { todo!() }
}
