//! from regex.c (may use the libc crate's regcomp/regexec)
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct RegexState {}

impl Ed {
    pub fn build_active_list(&mut self, cur: &mut Cursor, first_addr: i32, second_addr: i32, matched: bool) -> bool { todo!() }
    /// Returns the pattern (a copy), or None on error.
    pub fn get_pattern_for_s(&mut self, cur: &mut Cursor) -> Option<Vec<u8>> { todo!() }
    pub fn extract_replacement(&mut self, cur: &mut Cursor, isglobal: bool) -> bool { todo!() }
    pub fn next_matching_node_addr(&mut self, cur: &mut Cursor) -> i32 { todo!() }
    pub fn search_and_replace(&mut self, first_addr: i32, second_addr: i32, snum: i32, isglobal: bool) -> bool { todo!() }
    pub fn set_subst_regex(&mut self, pat: Option<&[u8]>, ignore_case: bool) -> bool { todo!() }
    pub fn replace_subst_re_by_search_re(&mut self) -> bool { todo!() }
    pub fn subst_regex(&self) -> bool { todo!() }
}
