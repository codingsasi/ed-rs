//! from buffer.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct BufferState {}

impl Ed {
    pub fn append_lines(&mut self, cur: &mut Cursor, addr: i32, insert: bool, isglobal: bool) -> bool { todo!() }
    pub fn close_sbuf(&mut self) -> bool { todo!() }
    pub fn copy_lines(&mut self, first_addr: i32, second_addr: i32, addr: i32) -> bool { todo!() }
    pub fn current_addr(&self) -> i32 { todo!() }
    pub fn dec_addr(&self, addr: i32) -> i32 { todo!() }
    pub fn delete_lines(&mut self, from: i32, to: i32, isglobal: bool) -> bool { todo!() }
    pub fn get_line_node_addr(&mut self, lp: NodeId) -> i32 { todo!() }
    /// Returns a copy of the line's text (without '\n'), or None on error.
    pub fn get_sbuf_line(&mut self, lp: NodeId) -> Option<Vec<u8>> { todo!() }
    pub fn inc_addr(&self, addr: i32) -> i32 { todo!() }
    pub fn inc_current_addr(&mut self) -> i32 { todo!() }
    pub fn init_buffers(&mut self) -> bool { todo!() }
    pub fn isbinary(&self) -> bool { todo!() }
    pub fn join_lines(&mut self, from: i32, to: i32, isglobal: bool) -> bool { todo!() }
    pub fn last_addr(&self) -> i32 { todo!() }
    pub fn modified(&self) -> bool { todo!() }
    pub fn warned(&self) -> bool { todo!() }
    pub fn move_lines(&mut self, first_addr: i32, second_addr: i32, addr: i32, isglobal: bool) -> bool { todo!() }
    pub fn open_sbuf(&mut self) -> bool { todo!() }
    pub fn path_max(filename: &[u8]) -> i32 { todo!() }
    pub fn put_lines(&mut self, addr: i32) -> bool { todo!() }
    /// Stores the line starting at buf[0] (up to and including its '\n';
    /// size is the number of valid bytes in buf) after the current line.
    /// Returns the number of bytes consumed (the C version returns a pointer
    /// just past the newline), or None on error.
    pub fn put_sbuf_line(&mut self, buf: &[u8], size: i32) -> Option<usize> { todo!() }
    pub fn search_line_node(&mut self, addr: i32) -> NodeId { todo!() }
    pub fn set_binary(&mut self) { todo!() }
    pub fn set_current_addr(&mut self, addr: i32) { todo!() }
    pub fn set_modified(&mut self, b: bool) { todo!() }
    pub fn set_warned(&mut self, b: bool) { todo!() }
    pub fn yank_lines(&mut self, from: i32, to: i32) -> bool { todo!() }
    pub fn clear_undo_stack(&mut self) { todo!() }
    /// Returns the index of the new atom in self.ustack, or None on error.
    pub fn push_undo_atom(&mut self, typ: i32, from: i32, to: i32) -> Option<usize> { todo!() }
    pub fn reset_undo_state(&mut self) { todo!() }
    pub fn undo(&mut self, isglobal: bool) -> bool { todo!() }
}
