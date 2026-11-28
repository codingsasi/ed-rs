//! from global.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct GlobalState {
    /// list of lines active in a global command
    active_list: Vec<Option<NodeId>>,
    active_len: usize,
    active_idx: usize,
    active_idxm: usize,
}

impl Ed {
    pub fn clear_active_list(&mut self) {
        self.disable_interrupts();
        self.global.active_list.clear();
        self.global.active_len = 0;
        self.global.active_idx = 0;
        self.global.active_idxm = 0;
        self.enable_interrupts();
    }

    pub fn next_active_node(&mut self) -> Option<NodeId> {
        while self.global.active_idx < self.global.active_len 
            && self.global.active_list[self.global.active_idx].is_none() {
            self.global.active_idx += 1;
        }
        if self.global.active_idx < self.global.active_len {
            let node_id = self.global.active_list[self.global.active_idx].unwrap();
            self.global.active_idx += 1;
            Some(node_id)
        } else {
            None
        }
    }

    pub fn set_active_node(&mut self, lp: NodeId) -> bool {
        if self.global.active_list.len() <= self.global.active_len {
            let min_size = (self.global.active_len + 1) * std::mem::size_of::<Option<NodeId>>();
            let new_size = if min_size < 512 {
                512
            } else if min_size >= i32::MAX as usize {
                self.set_error_msg("Too many matching lines");
                return false;
            } else {
                ((min_size / 512) * 1024).min(i32::MAX as usize - 1)
            };
            
            self.disable_interrupts();
            let old_len = self.global.active_list.len();
            self.global.active_list.resize(new_size / std::mem::size_of::<Option<NodeId>>(), None);
            self.enable_interrupts();
        }
        
        self.global.active_list[self.global.active_len] = Some(lp);
        self.global.active_len += 1;
        true
    }

    pub fn unset_active_nodes(&mut self, bp: NodeId, ep: NodeId) {
        let mut bp = bp;
        while bp != ep {
            let mut i = 0;
            while i < self.global.active_len {
                self.global.active_idxm = (self.global.active_idxm + 1) % self.global.active_len;
                if self.global.active_list[self.global.active_idxm].unwrap_or(0) == bp {
                    self.global.active_list[self.global.active_idxm] = None;
                    break;
                }
                i += 1;
            }
            bp = self.nodes[bp].q_forw;
        }
    }
}
