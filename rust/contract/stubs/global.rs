//! from global.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct GlobalState {}

impl Ed {
    pub fn clear_active_list(&mut self) { todo!() }
    pub fn next_active_node(&mut self) -> Option<NodeId> { todo!() }
    pub fn set_active_node(&mut self, lp: NodeId) -> bool { todo!() }
    pub fn unset_active_nodes(&mut self, bp: NodeId, ep: NodeId) { todo!() }
}
