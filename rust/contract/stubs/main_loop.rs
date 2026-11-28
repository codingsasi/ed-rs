//! from main_loop.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct MainLoopState {}

impl Ed {
    pub fn error_msg(&self) -> String { todo!() }
    pub fn first_e_command(&mut self, filename: &[u8]) -> i32 { todo!() }
    pub fn invalid_address(&mut self) { todo!() }
    pub fn main_loop(&mut self, initial_error: bool, loose: bool) -> i32 { todo!() }
    pub fn set_def_filename(&mut self, s: &[u8]) -> bool { todo!() }
    pub fn set_error_msg(&mut self, msg: &str) { todo!() }
    pub fn set_prompt(&mut self, s: &[u8]) -> bool { todo!() }
    pub fn set_verbose(&mut self) { todo!() }
    pub fn unmark_line_node(&mut self, lp: NodeId) { todo!() }
}
