//! from buffer.c
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct BufferState {
    /// scratch buffer contents (in memory instead of C's tmpfile)
    pub sbuf: Vec<u8>,
    pub current_addr_: i32,
    pub last_addr_: i32,
    pub isbinary_: bool,
    pub modified_: u8,
    pub seek_write: bool,
    pub sfp: Option<*mut std::os::raw::c_void>, // FILE* is opaque, so we use *mut c_void
    pub sfpos: i64,
    pub yank_buffer_head: NodeId,
    pub get_sbuf_line_buf: Vec<u8>,
    pub get_sbuf_line_bufsz: i32,
    pub join_lines_buf: Vec<u8>,
    pub join_lines_bufsz: i32,
    pub search_line_node_lp: NodeId,
    pub search_line_node_o_addr: i32,
    pub ustack: Vec<UndoAtom>,
    pub usize: usize,
    pub u_len: usize,
    pub u_current_addr: i32,
    pub u_last_addr: i32,
    pub u_modified: bool,
}

impl Ed {
    pub fn append_lines(&mut self, cur: &mut Cursor, addr: i32, mut insert: bool, isglobal: bool) -> bool {
        // hand edit: rewritten from buffer.c append_lines (global-mode size, one undo atom)
        let mut size: i32 = 0;
        let mut up: Option<usize> = None;
        self.buffer.current_addr_ = addr;
        loop {
            let line: Vec<u8>;
            if !isglobal {
                match self.get_stdin_line(&mut size) {
                    None => return false, // error
                    Some(l) => {
                        if size <= 0 {
                            return true; // EOF
                        }
                        line = l;
                    }
                }
            } else {
                if cur.peek() == 0 {
                    return true;
                }
                let mut n = 0usize;
                loop {
                    let c = cur.at(n);
                    n += 1;
                    if c == b'\n' || cur.pos + n > cur.buf.len() {
                        break;
                    }
                }
                size = n as i32;
                line = cur.rest()[..n.min(cur.rest().len())].to_vec();
                cur.pos += n;
            }
            if size == 2 && line.first() == Some(&b'.') {
                return true;
            }
            self.disable_interrupts();
            if insert {
                insert = false;
                if self.buffer.current_addr_ > 0 {
                    self.buffer.current_addr_ -= 1;
                }
            }
            if self.put_sbuf_line(&line, size).is_none() {
                self.enable_interrupts();
                return false;
            }
            match up {
                Some(u) => {
                    let a = self.buffer.current_addr_;
                    self.ustack[u].tail = self.search_line_node(a);
                }
                None => {
                    let a = self.buffer.current_addr_;
                    up = self.push_undo_atom(UADD, a, a);
                    if up.is_none() {
                        self.enable_interrupts();
                        return false;
                    }
                }
            }
            self.buffer.modified_ = 1;
            self.enable_interrupts();
        }
    }

    pub fn close_sbuf(&mut self) -> bool {
        self.clear_yank_buffer();
        self.clear_undo_stack();
        if let Some(sfp) = self.buffer.sfp {
            // In Rust, we can't directly call fclose, but we'll simulate the behavior
            // by just clearing the file pointer
            self.buffer.sfp = None;
        }
        self.buffer.sbuf.clear();
        self.buffer.sfpos = 0;
        self.buffer.seek_write = false;
        true
    }

    pub fn copy_lines(&mut self, first_addr: i32, second_addr: i32, addr: i32) -> bool {
        let mut np = self.search_line_node(first_addr);
        let mut up: Option<usize> = None;
        let mut n = second_addr - first_addr + 1;
        let mut m = 0;

        self.buffer.current_addr_ = addr;
        if addr >= first_addr && addr < second_addr {
            n = addr - first_addr + 1;
            m = second_addr - addr;
        }
        
        let mut n_copy = n;
        let mut m_copy = m;
        let mut np_copy = np;
        
        while n_copy > 0 || m_copy > 0 {
            if n_copy > 0 {
                let mut n_iter = n_copy;
                while n_iter > 0 {
                    if self.too_many_lines() {
                        return false;
                    }
                    self.disable_interrupts();
                    let lp = self.buffer_dup_line_node(Some(np_copy));
                    if lp.is_none() {
                        self.enable_interrupts();
                        return false;
                    }
                    self.buffer_add_line_node(lp.unwrap());
                    if let Some(atom_idx) = up {
                        let tail_node = self.search_line_node(self.buffer.current_addr_);
                        self.ustack[atom_idx].tail = tail_node;
                    } else {
                        let atom_idx = self.push_undo_atom(UADD, self.buffer.current_addr_, self.buffer.current_addr_);
                        if atom_idx.is_none() {
                            self.enable_interrupts();
                            return false;
                        }
                        up = Some(atom_idx.unwrap());
                    }
                    self.buffer.modified_ = 1;
                    self.enable_interrupts();
                    np_copy = self.nodes[np_copy].q_forw;
                    n_iter -= 1;
                }
                n_copy = m_copy;
                m_copy = 0;
                np_copy = self.search_line_node(self.buffer.current_addr_ + 1);
            } else {
                let mut m_iter = m_copy;
                while m_iter > 0 {
                    if self.too_many_lines() {
                        return false;
                    }
                    self.disable_interrupts();
                    let lp = self.buffer_dup_line_node(Some(np_copy));
                    if lp.is_none() {
                        self.enable_interrupts();
                        return false;
                    }
                    self.buffer_add_line_node(lp.unwrap());
                    if let Some(atom_idx) = up {
                        let tail_node = self.search_line_node(self.buffer.current_addr_);
                        self.ustack[atom_idx].tail = tail_node;
                    } else {
                        let atom_idx = self.push_undo_atom(UADD, self.buffer.current_addr_, self.buffer.current_addr_);
                        if atom_idx.is_none() {
                            self.enable_interrupts();
                            return false;
                        }
                        up = Some(atom_idx.unwrap());
                    }
                    self.buffer.modified_ = 1;
                    self.enable_interrupts();
                    np_copy = self.nodes[np_copy].q_forw;
                    m_iter -= 1;
                }
                m_copy = 0;
            }
        }
        true
    }

    pub fn current_addr(&self) -> i32 {
        self.buffer.current_addr_
    }

    pub fn dec_addr(&self, addr: i32) -> i32 {
        if addr - 1 < 0 {
            self.buffer.last_addr_
        } else {
            addr - 1
        }
    }

    pub fn delete_lines(&mut self, from: i32, to: i32, isglobal: bool) -> bool {
        if !self.yank_lines(from, to) {
            return false;
        }
        self.disable_interrupts();
        let up = self.push_undo_atom(UDEL, from, to);
        if up.is_none() {
            self.enable_interrupts();
            return false;
        }
        let up_idx = up.unwrap();
        let n = self.search_line_node(self.inc_addr(to));
        let p = self.search_line_node(from - 1); // this search_line_node last!
        if isglobal {
            let pf = self.nodes[p].q_forw;
            self.unset_active_nodes(pf, n);
        }
        self.buffer_link_nodes(p, n);
        self.buffer.last_addr_ -= to - from + 1;
        self.buffer.current_addr_ = from.min(self.buffer.last_addr_);
        self.buffer.modified_ = 1;
        self.enable_interrupts();
        true
    }

    pub fn get_line_node_addr(&mut self, lp: NodeId) -> i32 {
        let mut p = 0; // NodeId of buffer_head
        let mut addr = 0;

        while p != lp && {
            p = self.nodes[p].q_forw;
            p != 0 // buffer_head is at index 0
        } {
            addr += 1;
        }
        if addr != 0 && p == 0 {
            self.invalid_address();
            return -1;
        }
        addr
    }

    /// Returns a copy of the line's text (without '\n'), or None on error.
    pub fn get_sbuf_line(&mut self, lp: NodeId) -> Option<Vec<u8>> {
        if lp == 0 {
            return None;
        }
        self.buffer.seek_write = true; // force seek on write
        // out of position
        if self.buffer.sfpos != self.nodes[lp].pos {
            self.buffer.sfpos = self.nodes[lp].pos;
            // In C, we would use fseek, but in Rust we'll simulate the behavior
            // by just updating the position
        }
        let pos = self.nodes[lp].pos as usize;
        let len = self.nodes[lp].len as usize;
        Some(self.buffer.sbuf[pos..pos + len].to_vec())
    }

    pub fn inc_addr(&self, addr: i32) -> i32 {
        if addr + 1 > self.buffer.last_addr_ {
            0
        } else {
            addr + 1
        }
    }

    pub fn inc_current_addr(&mut self) -> i32 {
        self.buffer.current_addr_ += 1;
        if self.buffer.current_addr_ > self.buffer.last_addr_ {
            self.buffer.current_addr_ = self.buffer.last_addr_;
        }
        self.buffer.current_addr_
    }

    pub fn init_buffers(&mut self) -> bool {
        // setvbuf(stdin, 0, _IONBF, 0); // In Rust, we don't need to do this
        if !self.open_sbuf() {
            return false;
        }
        // C statics: u_current_addr = u_last_addr = -1 (undo disabled until the
        // first command), so the initial read cannot be undone
        self.buffer.u_current_addr = -1;
        self.buffer.u_last_addr = -1;
        // node 0 is the buffer head sentinel; the yank buffer head is node 1
        self.nodes.clear();
        self.nodes.push(LineNode::default());
        self.nodes.push(LineNode::default());
        self.buffer.yank_buffer_head = 1;
        self.buffer_link_nodes(0, 0); // buffer_head points to itself
        self.buffer_link_nodes(self.buffer.yank_buffer_head, self.buffer.yank_buffer_head);
        true
    }

    pub fn isbinary(&self) -> bool {
        self.buffer.isbinary_
    }

    pub fn join_lines(&mut self, from: i32, to: i32, isglobal: bool) -> bool {
        let mut size = 0;
        let ep = self.search_line_node(self.inc_addr(to));
        let mut bp = self.search_line_node(from);

        let mut buf = Vec::new();
        let mut bufsz = 0;
        
        while bp != ep {
            let s = self.get_sbuf_line(bp);
            if s.is_none() {
                return false;
            }
            let s_bytes = s.unwrap();
            if !self.buffer_resize_buffer(&mut buf, &mut bufsz, size + self.nodes[bp].len) {
                return false;
            }
            buf[size as usize..(size + self.nodes[bp].len) as usize].copy_from_slice(&s_bytes[..self.nodes[bp].len as usize]);
            size += self.nodes[bp].len;
            bp = self.nodes[bp].q_forw;
        }
        if !self.buffer_resize_buffer(&mut buf, &mut bufsz, size + 2) {
            return false;
        }
        buf[size as usize] = b'\n';
        buf[size as usize + 1] = 0;
        size += 2;
        if !self.delete_lines(from, to, isglobal) {
            return false;
        }
        self.buffer.current_addr_ = from - 1;
        self.disable_interrupts();
        if !self.put_sbuf_line(&buf[..size as usize], size).is_some() ||
           !self.push_undo_atom(UADD, self.buffer.current_addr_, self.buffer.current_addr_).is_some() {
            self.enable_interrupts();
            return false;
        }
        self.buffer.modified_ = 1;
        self.enable_interrupts();
        true
    }

    pub fn last_addr(&self) -> i32 {
        self.buffer.last_addr_
    }

    pub fn modified(&self) -> bool {
        (self.buffer.modified_ & 1) != 0
    }

    pub fn warned(&self) -> bool {
        self.buffer.modified_ == 3
    }

    pub fn move_lines(&mut self, first_addr: i32, second_addr: i32, addr: i32, isglobal: bool) -> bool {
        // hand edit: as buffer.c move_lines; b2 and a2 are used by unset_active_nodes
        let n = self.inc_addr(second_addr);
        let p = first_addr - 1;
        let (b2, a2);
        self.disable_interrupts();
        if addr == first_addr - 1 || addr == second_addr {
            a2 = self.search_line_node(n);
            b2 = self.search_line_node(p);
            self.buffer.current_addr_ = second_addr;
        } else if self.push_undo_atom(UMOV, p, n).is_none()
            || { let ia = self.inc_addr(addr); self.push_undo_atom(UMOV, addr, ia).is_none() }
        {
            self.enable_interrupts();
            return false;
        } else {
            let a1 = self.search_line_node(n);
            let b1;
            if addr < first_addr {
                b1 = self.search_line_node(p);
                b2 = self.search_line_node(addr); // this search_line_node last!
            } else {
                b2 = self.search_line_node(addr);
                b1 = self.search_line_node(p); // this search_line_node last!
            }
            a2 = self.nodes[b2].q_forw;
            let b1f = self.nodes[b1].q_forw;
            self.buffer_link_nodes(b2, b1f);
            let a1b = self.nodes[a1].q_back;
            self.buffer_link_nodes(a1b, a2);
            self.buffer_link_nodes(b1, a1);
            self.buffer.current_addr_ = addr + if addr < first_addr { second_addr - first_addr + 1 } else { 0 };
        }
        if isglobal {
            let b2f = self.nodes[b2].q_forw;
            self.unset_active_nodes(b2f, a2);
        }
        self.buffer.modified_ = 1;
        self.enable_interrupts();
        true
    }

    pub fn open_sbuf(&mut self) -> bool {
        self.buffer.isbinary_ = false;
        self.reset_unterminated_line();
        // In C, we would use tmpfile(), but in Rust we'll simulate the behavior
        // by just setting up the file pointer
        self.buffer.sfp = Some(std::ptr::null_mut());
        self.buffer.sbuf.clear();
        true
    }

    pub fn path_max(&self, filename: &[u8]) -> i32 {
        // pathconf(filename or "/", _PC_PATH_MAX), as in buffer.c
        let mut name = if filename.is_empty() { b"/".to_vec() } else { filename.to_vec() };
        name.push(0);
        let result = unsafe { libc::pathconf(name.as_ptr() as *const libc::c_char, libc::_PC_PATH_MAX) };
        if result < 0 { 256 } else if result < 256 { 256 } else { result as i32 }
    }

    pub fn put_lines(&mut self, addr: i32) -> bool {
        let mut up: Option<usize> = None;
        let mut lp = self.nodes[self.buffer.yank_buffer_head].q_forw;

        if lp == self.buffer.yank_buffer_head {
            self.set_error_msg("Nothing to put");
            return false;
        }
        self.buffer.current_addr_ = addr;
        while lp != self.buffer.yank_buffer_head {
            if self.too_many_lines() {
                return false;
            }
            self.disable_interrupts();
            let p = self.buffer_dup_line_node(Some(lp));
            if p.is_none() {
                self.enable_interrupts();
                return false;
            }
            self.buffer_add_line_node(p.unwrap());
            if let Some(atom_idx) = up {
                let tail_node = self.search_line_node(self.buffer.current_addr_);
                self.ustack[atom_idx].tail = tail_node;
            } else {
                let atom_idx = self.push_undo_atom(UADD, self.buffer.current_addr_, self.buffer.current_addr_);
                if atom_idx.is_none() {
                    self.enable_interrupts();
                    return false;
                }
                up = Some(atom_idx.unwrap());
            }
            self.buffer.modified_ = 1;
            lp = self.nodes[lp].q_forw;
            self.enable_interrupts();
        }
        true
    }

    /// Stores the line starting at buf[0] (up to and including its '\n';
    /// size is the number of valid bytes in buf) after the current line.
    /// Returns the number of bytes consumed (the C version returns a pointer
    /// just past the newline), or None on error.
    pub fn put_sbuf_line(&mut self, buf: &[u8], size: i32) -> Option<usize> {
        // Find the newline
        let newline_pos = buf.iter().position(|&c| c == b'\n');
        if newline_pos.is_none() {
            self.set_error_msg("internal error: unterminated line passed to put_sbuf_line");
            return None;
        }
        let p = newline_pos.unwrap();
        let len = p;
        if self.too_many_lines() {
            return None;
        }

        if self.buffer.seek_write { // out of position
            // In C, we would use fseek, but in Rust we'll just simulate
            self.buffer.seek_write = false;
        }
        
        // the scratch buffer is append-only: text goes at its end
        self.buffer.sfpos = self.buffer.sbuf.len() as i64;
        let mut lp = self.buffer_dup_line_node(None);
        if lp.is_none() {
            return None;
        }
        let lp_idx = lp.unwrap();
        self.nodes[lp_idx].pos = self.buffer.sfpos;
        self.nodes[lp_idx].len = len as i32;
        self.buffer_add_line_node(lp_idx);
        self.buffer.sbuf.extend_from_slice(&buf[..len]);
        self.buffer.sfpos += len as i64; // update file position
        Some(p + 1)
    }

    pub fn search_line_node(&mut self, addr: i32) -> NodeId {
        self.disable_interrupts();
        if self.buffer.search_line_node_o_addr < addr {
            if self.buffer.search_line_node_o_addr + self.buffer.last_addr_ >= 2 * addr {
                while self.buffer.search_line_node_o_addr < addr {
                    self.buffer.search_line_node_o_addr += 1;
                    self.buffer.search_line_node_lp = self.nodes[self.buffer.search_line_node_lp].q_forw;
                }
            } else {
                self.buffer.search_line_node_lp = self.nodes[0].q_back;
                self.buffer.search_line_node_o_addr = self.buffer.last_addr_;
                while self.buffer.search_line_node_o_addr > addr {
                    self.buffer.search_line_node_o_addr -= 1;
                    self.buffer.search_line_node_lp = self.nodes[self.buffer.search_line_node_lp].q_back;
                }
            }
        } else if self.buffer.search_line_node_o_addr <= 2 * addr {
            while self.buffer.search_line_node_o_addr > addr {
                self.buffer.search_line_node_o_addr -= 1;
                self.buffer.search_line_node_lp = self.nodes[self.buffer.search_line_node_lp].q_back;
            }
        } else {
            self.buffer.search_line_node_lp = 0; // buffer_head
            self.buffer.search_line_node_o_addr = 0;
            while self.buffer.search_line_node_o_addr < addr {
                self.buffer.search_line_node_o_addr += 1;
                self.buffer.search_line_node_lp = self.nodes[self.buffer.search_line_node_lp].q_forw;
            }
        }
        self.enable_interrupts();
        self.buffer.search_line_node_lp
    }

    pub fn set_binary(&mut self) {
        self.buffer.isbinary_ = true;
    }

    pub fn set_current_addr(&mut self, addr: i32) {
        self.buffer.current_addr_ = addr;
    }

    pub fn set_modified(&mut self, b: bool) {
        self.buffer.modified_ = b as u8;
    }

    pub fn set_warned(&mut self, b: bool) {
        if b {
            self.buffer.modified_ |= 2;
        } else {
            self.buffer.modified_ &= 1;
        }
    }

    pub fn yank_lines(&mut self, from: i32, to: i32) -> bool {
        let ep = self.search_line_node(self.inc_addr(to));
        let mut bp = self.search_line_node(from);
        let mut lp = self.buffer.yank_buffer_head;

        self.clear_yank_buffer();
        while bp != ep {
            self.disable_interrupts();
            let p = self.buffer_dup_line_node(Some(bp));
            if p.is_none() {
                self.enable_interrupts();
                return false;
            }
            self.buffer_insert_node(p.unwrap(), lp);
            bp = self.nodes[bp].q_forw;
            lp = p.unwrap();
            self.enable_interrupts();
        }
        true
    }

    pub fn clear_undo_stack(&mut self) {
        while self.buffer.u_len > 0 {
            self.buffer.u_len -= 1;
            if self.ustack[self.buffer.u_len].typ == UDEL {
                let ep = self.ustack[self.buffer.u_len].tail;
                let mut bp = self.ustack[self.buffer.u_len].head;
                while bp != ep {
                    let lp = self.nodes[bp].q_forw;
                    self.unmark_line_node(bp);
                    self.unmark_unterminated_line(bp);
                    // In C, we would free(bp), but in Rust we don't need to
                    bp = lp;
                }
            }
        }
        self.buffer.u_len = 0;
        self.buffer.u_current_addr = self.buffer.current_addr_;
        self.buffer.u_last_addr = self.buffer.last_addr_;
        self.buffer.u_modified = self.modified();
    }

    /// Returns the index of the new atom in self.ustack, or None on error.
    pub fn push_undo_atom(&mut self, typ: i32, from: i32, to: i32) -> Option<usize> {
        let min_size = (self.buffer.u_len + 1) * std::mem::size_of::<UndoAtom>();
        if min_size >= i32::MAX as usize {
            self.set_error_msg("Undo stack too long");
            self.buffer_free_undo_stack();
            return None;
        }
        let new_size = if min_size < 512 {
            512
        } else if min_size >= i32::MAX as usize / 2 {
            i32::MAX as usize - 1
        } else {
            (min_size / 512) * 1024
        };
        
        if new_size > self.buffer.usize {
            // In C, we would reallocate, but in Rust we'll just grow the vector
            self.ustack.resize(new_size / std::mem::size_of::<UndoAtom>(), UndoAtom::default());
            self.buffer.usize = new_size;
        }
        
        let atom_idx = self.buffer.u_len;
        self.ustack[atom_idx].typ = typ;
        let tail_node = self.search_line_node(to);
        self.ustack[atom_idx].tail = tail_node;
        let head_node = self.search_line_node(from);
        self.ustack[atom_idx].head = head_node;
        self.buffer.u_len += 1;
        Some(atom_idx)
    }

    pub fn reset_undo_state(&mut self) {
        self.clear_undo_stack();
        self.buffer.u_current_addr = -1;
        self.buffer.u_last_addr = -1;
        self.buffer.u_modified = false;
    }

    pub fn undo(&mut self, isglobal: bool) -> bool {
        let o_current_addr = self.buffer.current_addr_;
        let o_last_addr = self.buffer.last_addr_;
        let o_modified = self.modified();

        if self.buffer.u_len <= 0 || self.buffer.u_current_addr < 0 || self.buffer.u_last_addr < 0 {
            self.set_error_msg("Nothing to undo");
            return false;
        }
        self.search_line_node(0); // reset cached value
        self.disable_interrupts();
        let mut n = self.buffer.u_len as isize - 1;
        while n >= 0 {
            let i = n as usize;
            let (head, tail) = (self.ustack[i].head, self.ustack[i].tail);
            match self.ustack[i].typ {
                UADD => {
                    self.buffer_link_nodes(self.nodes[head].q_back, self.nodes[tail].q_forw);
                }
                UDEL => {
                    self.buffer_link_nodes(self.nodes[head].q_back, head);
                    self.buffer_link_nodes(tail, self.nodes[tail].q_forw);
                }
                UMOV | VMOV => {
                    let (phead, ptail) = (self.ustack[i - 1].head, self.ustack[i - 1].tail);
                    self.buffer_link_nodes(phead, self.nodes[head].q_forw);
                    self.buffer_link_nodes(self.nodes[tail].q_back, ptail);
                    self.buffer_link_nodes(head, tail);
                    n -= 1;
                }
                _ => {}
            }
            self.ustack[n as usize].typ ^= 1;
            n -= 1;
        }
        // reverse undo stack order
        let mut n = 0;
        while n < self.buffer.u_len - 1 - n {
            let tmp = self.ustack[n];
            self.ustack[n] = self.ustack[self.buffer.u_len - 1 - n];
            self.ustack[self.buffer.u_len - 1 - n] = tmp;
            n += 1;
        }
        if isglobal {
            self.clear_active_list();
        }
        self.buffer.current_addr_ = self.buffer.u_current_addr;
        self.buffer.u_current_addr = o_current_addr;
        self.buffer.last_addr_ = self.buffer.u_last_addr;
        self.buffer.u_last_addr = o_last_addr;
        self.buffer.modified_ = self.buffer.u_modified as u8;
        self.buffer.u_modified = o_modified;
        self.enable_interrupts();
        true
    }

    // Private helper functions
    fn buffer_link_nodes(&mut self, prev: NodeId, next: NodeId) {
        self.nodes[prev].q_forw = next;
        self.nodes[next].q_back = prev;
    }

    fn buffer_insert_node(&mut self, lp: NodeId, prev: NodeId) {
        self.buffer_link_nodes(lp, self.nodes[prev].q_forw);
        self.buffer_link_nodes(prev, lp);
    }

    fn buffer_add_line_node(&mut self, lp: NodeId) {
        let current_addr = self.buffer.current_addr_;
        let prev_node = self.search_line_node(current_addr);
        self.buffer_insert_node(lp, prev_node);
        self.buffer.current_addr_ += 1;
        self.buffer.last_addr_ += 1;
    }

    fn buffer_dup_line_node(&mut self, lp: Option<NodeId>) -> Option<NodeId> {
        let mut new_node = LineNode::default();
        if let Some(node) = lp {
            new_node.pos = self.nodes[node].pos;
            new_node.len = self.nodes[node].len;
        }
        self.nodes.push(new_node);
        Some(self.nodes.len() - 1)
    }

    fn too_many_lines(&mut self) -> bool {
        if self.buffer.last_addr_ < i32::MAX - 2 {
            false
        } else {
            self.set_error_msg("Too many lines in buffer");
            true
        }
    }

    fn clear_yank_buffer(&mut self) {
        let mut lp = self.nodes[self.buffer.yank_buffer_head].q_forw;
        self.disable_interrupts();
        while lp != self.buffer.yank_buffer_head {
            let p = self.nodes[lp].q_forw;
            self.buffer_link_nodes(self.nodes[lp].q_back, self.nodes[lp].q_forw);
            // In C, we would free(lp), but in Rust we don't need to
            lp = p;
        }
        self.enable_interrupts();
    }

    fn buffer_resize_buffer(&mut self, buf: &mut Vec<u8>, size: &mut i32, min_size: i32) -> bool {
        if min_size > *size {
            buf.resize(min_size as usize, 0);
            *size = min_size;
        }
        true
    }

    fn buffer_free_undo_stack(&mut self) {
        self.clear_undo_stack();
        self.ustack.clear();
        self.buffer.usize = 0;
        self.buffer.u_len = 0;
        self.buffer.u_current_addr = -1;
        self.buffer.u_last_addr = -1;
    }
}
