//! from carg_parser.c / carg_parser.h (standalone; does not use Ed)
#![allow(unused_variables, dead_code)]

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum HasArg { No, Yes, Maybe, YesMe }

#[derive(Clone, Copy, Debug)]
pub struct ApOption {
    /// Short option letter or code (code != 0)
    pub code: i32,
    /// Long option name (maybe None)
    pub long_name: Option<&'static str>,
    pub has_arg: HasArg,
}

#[derive(Default)]
pub struct ArgParser {}

impl ArgParser {
    /// ap_init. args[0] is the program name. Never fails (no out-of-memory case).
    pub fn new(args: &[Vec<u8>], options: &[ApOption], in_order: bool) -> ArgParser { todo!() }
    pub fn error(&self) -> Option<&[u8]> { todo!() }
    pub fn arguments(&self) -> usize { todo!() }
    pub fn code(&self, i: usize) -> i32 { todo!() }
    pub fn parsed_name(&self, i: usize) -> &[u8] { todo!() }
    pub fn argument(&self, i: usize) -> &[u8] { todo!() }
}
