//! from main.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct CliState {}

/// The C main(): args[0] is the program name. Returns the exit status.
/// It must flush stdout before returning.
pub fn ed_main(args: Vec<Vec<u8>>) -> i32 { todo!() }

impl Ed {
    pub fn extended_regexp(&self) -> bool { todo!() }
    /// true if stdin is not a regular file
    pub fn interactive(&self) -> bool { todo!() }
    pub fn may_access_filename(&mut self, name: &[u8]) -> bool { todo!() }
    pub fn print_filename(&mut self, filename: &[u8], to_stdout: bool) { todo!() }
    pub fn restricted(&self) -> bool { todo!() }
    pub fn scripted(&self) -> bool { todo!() }
    pub fn show_strerror(&mut self, filename: Option<&[u8]>, errcode: i32) { todo!() }
    pub fn show_warning(&mut self, filename: Option<&[u8]>, msg: &str) { todo!() }
    pub fn strip_cr(&self) -> bool { todo!() }
    pub fn traditional(&self) -> bool { todo!() }
}
