//! Shared types for ed-rs, the Rust translation of GNU ed 1.22.
//!
//! This file is the hand-written translation contract (the Rust counterpart
//! of ed.h). It is not produced by the LLM. Design decisions:
//!
//! * All of ed's global state lives in one `Ed` value. Each C file `x.c`
//!   becomes a module `x.rs` that defines `pub struct XState` (its former
//!   `static` variables) and an `impl Ed { ... }` block with its functions.
//!   Functions take `&mut self` (or `&self`) instead of touching globals.
//! * `line_node *` becomes `NodeId`, an index into the arena `Ed::nodes`.
//!   `NodeId` 0 is reserved for the buffer head sentinel (see buffer.rs).
//! * Text is bytes (`Vec<u8>` / `&[u8]`), never `String`: ed edits binary files.
//! * `const char ** ibufpp` (the cursor into the current command line)
//!   becomes `&mut Cursor`. `Cursor::peek` returns 0 at the end, like the
//!   C string's NUL terminator.
//! * There is no setjmp/longjmp. Signal handlers only set atomic flags;
//!   `Ed::check_signals` (signal.rs) handles them at safe points.

use crate::buffer::BufferState;
use crate::global::GlobalState;
use crate::io::IoState;
use crate::main_loop::MainLoopState;
use crate::regex::RegexState;
use crate::signal::SignalState;
use crate::cli::CliState;

/// print suffixes (enum Pflags)
pub const PF_L: i32 = 0x01;
pub const PF_N: i32 = 0x02;
pub const PF_P: i32 = 0x04;

/// undo atom types
pub const UADD: i32 = 0;
pub const UDEL: i32 = 1;
pub const UMOV: i32 = 2;
pub const VMOV: i32 = 3;

pub const MEM_MSG: &str = "Memory exhausted";
pub const NO_PREV_SUBST: &str = "No previous substitution";

/// Index of a line node in `Ed::nodes` (replaces `line_node *`).
pub type NodeId = usize;

/// struct line_node
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct LineNode {
    pub q_forw: NodeId,
    pub q_back: NodeId,
    /// position of text in scratch buffer
    pub pos: i64,
    /// length of line ('\n' is not stored)
    pub len: i32,
}

/// struct undo_atom
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct UndoAtom {
    pub typ: i32,
    /// head of list
    pub head: NodeId,
    /// tail of list
    pub tail: NodeId,
}

/// Replaces `const char ** ibufpp`: a command line plus a read position.
#[derive(Clone, Debug, Default)]
pub struct Cursor {
    pub buf: Vec<u8>,
    pub pos: usize,
}

impl Cursor {
    pub fn new(buf: Vec<u8>) -> Self {
        Cursor { buf, pos: 0 }
    }
    /// The byte at the cursor, or 0 at/after the end (C's NUL terminator).
    pub fn peek(&self) -> u8 {
        self.at(0)
    }
    /// The byte `off` positions after the cursor, or 0 past the end.
    pub fn at(&self, off: usize) -> u8 {
        *self.buf.get(self.pos + off).unwrap_or(&0)
    }
    /// Return the current byte and advance (like `*(*ibufpp)++`).
    pub fn bump(&mut self) -> u8 {
        let c = self.peek();
        self.pos += 1;
        c
    }
    /// The unread bytes, without any terminator.
    pub fn rest(&self) -> &[u8] {
        if self.pos >= self.buf.len() { &[] } else { &self.buf[self.pos..] }
    }
}

/// All of ed's state. Each field belongs to one module.
#[derive(Default)]
pub struct Ed {
    /// arena of line nodes, shared by buffer, global, io, regex, main_loop
    pub nodes: Vec<LineNode>,
    /// undo stack (buffer.c's `ustack`), shared with io and regex
    pub ustack: Vec<UndoAtom>,
    pub buffer: BufferState,
    pub global: GlobalState,
    pub io: IoState,
    pub cli: CliState,
    pub main_loop: MainLoopState,
    pub regex: RegexState,
    pub signal: SignalState,
}
