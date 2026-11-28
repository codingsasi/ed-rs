//! from regex.c
//!
//! HAND-WRITTEN (hand edit H9, docs/hand-edits.md). The LLM translation of
//! regex.c returned a pointer to a stack-allocated regex_t, passed lines
//! without a NUL terminator to regexec, and left line_replace as a placeholder.
//! This file is a direct translation of regex.c by a person. POSIX regcomp /
//! regexec (through the libc crate) are kept so that BRE/ERE syntax and GNU
//! extensions behave exactly as in C; the unsafe code is confined to `Regex`.

use crate::ed::*;
use std::rc::Rc;

const INV_I_SUF: &str = "Suffix 'I' not allowed on empty regexp";
const INV_PAT_DEL: &str = "Invalid pattern delimiter";
const MIS_PAT_DEL: &str = "Missing pattern delimiter";
const NO_MATCH: &str = "No match";
const NO_PREV_PAT: &str = "No previous pattern";
const SE_MAX: usize = 30; // max subexpressions in a regular expression

/// A compiled POSIX regex. regfree is called when the last Rc is dropped,
/// which replaces the explicit regfree calls on last_regexp / subst_regexp.
pub struct Regex {
    re: Box<libc::regex_t>,
}

impl Regex {
    fn compile(pat: &[u8], cflags: libc::c_int) -> Result<Regex, String> {
        let mut cpat = pat.to_vec();
        cpat.push(0);
        let mut re: Box<libc::regex_t> = Box::new(unsafe { std::mem::zeroed() });
        let n = unsafe { libc::regcomp(&mut *re, cpat.as_ptr() as *const libc::c_char, cflags) };
        if n != 0 {
            let mut buf = [0u8; 80];
            unsafe { libc::regerror(n, &*re, buf.as_mut_ptr() as *mut libc::c_char, buf.len()) };
            let end = buf.iter().position(|&b| b == 0).unwrap_or(buf.len());
            return Err(String::from_utf8_lossy(&buf[..end]).into_owned());
        }
        Ok(Regex { re })
    }

    /// re_nsub (number of parenthesized subexpressions). The libc crate keeps
    /// this field private, so it is read through a mirror of glibc's layout.
    fn nsub(&self) -> usize {
        #[repr(C)]
        struct GlibcRegex {
            buffer: *mut libc::c_void,
            allocated: libc::size_t,
            used: libc::size_t,
            syntax: libc::c_ulong,
            fastmap: *mut libc::c_char,
            translate: *mut libc::c_char,
            re_nsub: libc::size_t,
            bitfield: u8,
        }
        const _: () = assert!(std::mem::size_of::<GlibcRegex>() == std::mem::size_of::<libc::regex_t>());
        unsafe { (*(&*self.re as *const libc::regex_t as *const GlibcRegex)).re_nsub }
    }

    /// regexec on s (which must not contain NUL). Returns the match offsets
    /// (rm_so, rm_eo) of the first `nmatch` groups, -1 for unused groups.
    fn exec(&self, s: &[u8], nmatch: usize, eflags: libc::c_int) -> Option<Vec<(isize, isize)>> {
        let mut cs = Vec::with_capacity(s.len() + 1);
        cs.extend_from_slice(s);
        cs.push(0);
        let mut rm = vec![libc::regmatch_t { rm_so: -1, rm_eo: -1 }; nmatch.max(1)];
        let n = unsafe {
            libc::regexec(&*self.re, cs.as_ptr() as *const libc::c_char, nmatch, rm.as_mut_ptr(), eflags)
        };
        if n != 0 {
            return None;
        }
        Some(rm.iter().take(nmatch).map(|m| (m.rm_so as isize, m.rm_eo as isize)).collect())
    }

    fn is_match(&self, s: &[u8]) -> bool {
        self.exec(s, 0, 0).is_some()
    }
}

impl Drop for Regex {
    fn drop(&mut self) {
        unsafe { libc::regfree(&mut *self.re) };
    }
}

#[derive(Default)]
pub struct RegexState {
    /// last regex found
    last_regexp: Option<Rc<Regex>>,
    /// regex of last substitution
    subst_regexp: Option<Rc<Regex>>,
    /// replacement buffer (None until the first substitution)
    rbuf: Option<Vec<u8>>,
}

fn same(a: &Option<Rc<Regex>>, b: &Option<Rc<Regex>>) -> bool {
    match (a, b) {
        (Some(x), Some(y)) => Rc::ptr_eq(x, y),
        (None, None) => true,
        _ => false,
    }
}

fn islf_or_nul(ch: u8) -> bool {
    ch == b'\n' || ch == 0
}

/// overwrite ASCII NULs with newlines
fn nul_to_newline(s: &mut [u8]) {
    for c in s.iter_mut() {
        if *c == 0 {
            *c = b'\n';
        }
    }
}

/// overwrite newlines with ASCII NULs
fn newline_to_nul(s: &mut [u8]) {
    for c in s.iter_mut() {
        if *c == b'\n' {
            *c = 0;
        }
    }
}

/// expand and skip a POSIX character class. `p` indexes the byte after '['.
/// Returns the index of the closing ']', or None.
fn parse_char_class(cur: &Cursor, mut p: usize) -> Option<usize> {
    let at = |i: usize| -> u8 { *cur.buf.get(i).unwrap_or(&0) };
    if at(p) == b'^' {
        p += 1;
    }
    if at(p) == b']' {
        p += 1;
    }
    while at(p) != b']' && !islf_or_nul(at(p)) {
        let d = at(p + 1);
        if at(p) == b'[' && (d == b'.' || d == b':' || d == b'=') {
            // for( ++p, c = *++p; *p != ']' || c != d; ++p ) if( islf_or_nul( c = *p ) ) return 0;
            p += 1;
            p += 1;
            let mut c = at(p);
            while at(p) != b']' || c != d {
                c = at(p);
                if islf_or_nul(c) {
                    return None;
                }
                p += 1;
            }
        }
        p += 1;
    }
    if at(p) == b']' { Some(p) } else { None }
}

impl Ed {
    /// Copy a pattern from the command buffer, leaving the cursor on the
    /// closing delimiter, final newline or end. The delimiter is not copied.
    fn regex_extract_pattern(&mut self, cur: &mut Cursor, delimiter: u8) -> Option<Vec<u8>> {
        let at = |c: &Cursor, i: usize| -> u8 { *c.buf.get(i).unwrap_or(&0) };
        let mut nd = cur.pos;
        while at(cur, nd) != delimiter && !islf_or_nul(at(cur, nd)) {
            if at(cur, nd) == b'[' {
                nd += 1;
                match parse_char_class(cur, nd) {
                    Some(p) => nd = p,
                    None => {
                        self.set_error_msg("Unbalanced brackets ([])");
                        return None;
                    }
                }
            } else if at(cur, nd) == b'\\' {
                nd += 1;
                if islf_or_nul(at(cur, nd)) {
                    self.set_error_msg("Trailing backslash (\\)");
                    return None;
                }
            }
            nd += 1;
        }
        let mut buf = cur.buf[cur.pos..nd.min(cur.buf.len())].to_vec();
        cur.pos = nd;
        if self.isbinary() {
            nul_to_newline(&mut buf);
        }
        Some(buf)
    }

    /// Compile pat and make it last_regexp. None on error.
    fn regex_compile(&mut self, pat: &[u8], ignore_case: bool) -> Option<Rc<Regex>> {
        let cflags = (if self.extended_regexp() { libc::REG_EXTENDED } else { 0 })
            | (if ignore_case { libc::REG_ICASE } else { 0 });
        match Regex::compile(pat, cflags) {
            Ok(re) => {
                let re = Rc::new(re);
                self.regex.last_regexp = Some(re.clone());
                Some(re)
            }
            Err(msg) => {
                self.set_error_msg(&msg);
                None
            }
        }
    }

    /// Compiled regex from the command buffer, or the previous one for an
    /// empty RE. None on error.
    fn regex_get_compiled(&mut self, cur: &mut Cursor) -> Option<Rc<Regex>> {
        let delimiter = cur.peek();
        if delimiter == b' ' || islf_or_nul(delimiter) {
            self.set_error_msg(INV_PAT_DEL);
            return None;
        }
        cur.bump();
        if cur.peek() == delimiter || islf_or_nul(cur.peek()) {
            // empty RE
            let last = match &self.regex.last_regexp {
                Some(r) => r.clone(),
                None => {
                    self.set_error_msg(NO_PREV_PAT);
                    return None;
                }
            };
            if cur.peek() == delimiter {
                cur.bump(); // remove delimiter
                if cur.peek() == b'I' {
                    self.set_error_msg(INV_I_SUF);
                    return None;
                }
            }
            Some(last)
        } else {
            let pat = self.regex_extract_pattern(cur, delimiter)?;
            let mut ignore_case = false;
            if cur.peek() == delimiter {
                cur.bump(); // remove delimiter
                if cur.peek() == b'I' {
                    ignore_case = true;
                    cur.bump(); // remove suffix
                }
            }
            self.regex_compile(&pat, ignore_case)
        }
    }

    /// Returns the pattern (a copy), or None on error.
    pub fn get_pattern_for_s(&mut self, cur: &mut Cursor) -> Option<Vec<u8>> {
        let delimiter = cur.peek();
        if delimiter == b' ' || delimiter == b'\n' {
            self.set_error_msg(INV_PAT_DEL);
            return None;
        }
        cur.bump();
        if cur.peek() == delimiter {
            // empty RE
            if self.regex.last_regexp.is_none() {
                self.set_error_msg(NO_PREV_PAT);
                return None;
            }
            return Some(Vec::new());
        }
        let pat = self.regex_extract_pattern(cur, delimiter)?;
        if cur.peek() != delimiter {
            self.set_error_msg(MIS_PAT_DEL);
            return None;
        }
        Some(pat)
    }

    pub fn set_subst_regex(&mut self, pat: Option<&[u8]>, ignore_case: bool) -> bool {
        let pat = match pat {
            Some(p) => p,
            None => return false,
        };
        if pat.is_empty() && ignore_case {
            self.set_error_msg(INV_I_SUF);
            return false;
        }
        self.disable_interrupts();
        let exp = if !pat.is_empty() { self.regex_compile(pat, ignore_case) } else { self.regex.last_regexp.clone() };
        if exp.is_some() && !same(&exp, &self.regex.subst_regexp) {
            self.regex.subst_regexp = exp.clone();
        }
        self.enable_interrupts();
        exp.is_some()
    }

    /// set subst_regexp to last RE found
    pub fn replace_subst_re_by_search_re(&mut self) -> bool {
        if self.regex.last_regexp.is_none() {
            self.set_error_msg(NO_PREV_PAT);
            return false;
        }
        if !same(&self.regex.last_regexp, &self.regex.subst_regexp) {
            self.disable_interrupts();
            self.regex.subst_regexp = self.regex.last_regexp.clone();
            self.enable_interrupts();
        }
        true
    }

    pub fn subst_regex(&self) -> bool {
        self.regex.subst_regexp.is_some()
    }

    /// add lines matching a regular expression to the global-active list
    pub fn build_active_list(&mut self, cur: &mut Cursor, first_addr: i32, second_addr: i32, matched: bool) -> bool {
        let exp = match self.regex_get_compiled(cur) {
            Some(e) => e,
            None => return false,
        };
        self.clear_active_list();
        let mut lp = self.search_line_node(first_addr);
        let mut addr = first_addr;
        while addr <= second_addr {
            let mut s = match self.get_sbuf_line(lp) {
                Some(s) => s,
                None => return false,
            };
            if self.isbinary() {
                nul_to_newline(&mut s);
            }
            if matched == exp.is_match(&s) && !self.set_active_node(lp) {
                return false;
            }
            addr += 1;
            lp = self.nodes[lp].q_forw;
        }
        true
    }

    /// address of the next line matching a regular expression in a given
    /// direction, wrapping around the buffer
    pub fn next_matching_node_addr(&mut self, cur: &mut Cursor) -> i32 {
        let forward = cur.peek() == b'/';
        let exp = self.regex_get_compiled(cur);
        let mut addr = self.current_addr();
        let exp = match exp {
            Some(e) => e,
            None => return -1,
        };
        loop {
            addr = if forward { self.inc_addr(addr) } else { self.dec_addr(addr) };
            if addr != 0 {
                let lp = self.search_line_node(addr);
                let mut s = match self.get_sbuf_line(lp) {
                    Some(s) => s,
                    None => return -1,
                };
                if self.isbinary() {
                    nul_to_newline(&mut s);
                }
                if exp.is_match(&s) {
                    return addr;
                }
            }
            if addr == self.current_addr() {
                break;
            }
        }
        self.set_error_msg(NO_MATCH);
        -1
    }

    /// Extract the substitution replacement from the command buffer.
    /// If isglobal, newlines in command-list are unescaped.
    pub fn extract_replacement(&mut self, cur: &mut Cursor, isglobal: bool) -> bool {
        let delimiter = cur.peek();
        if delimiter == b'\n' {
            self.set_error_msg(MIS_PAT_DEL);
            return false;
        }
        cur.bump();
        if cur.peek() == b'%'
            && (cur.at(1) == delimiter || (cur.at(1) == b'\n' && (!isglobal || cur.at(2) == 0)))
        {
            // replacement is a single '%'
            cur.bump();
            if self.regex.rbuf.is_none() {
                self.set_error_msg(NO_PREV_SUBST);
                return false;
            }
            return true;
        }
        let mut buf: Vec<u8> = Vec::new();
        while cur.peek() != delimiter {
            if cur.peek() == b'\n' && (!isglobal || cur.at(1) == 0) {
                break;
            }
            let c = cur.bump();
            buf.push(c);
            if c == b'\\' {
                let c2 = cur.bump();
                buf.push(c2);
                if c2 == b'\n' && !isglobal {
                    // not reached if isglobal; in command-list, newlines are unescaped
                    let mut size = 0;
                    match self.get_stdin_line(&mut size) {
                        None => return false, // error
                        Some(line) => {
                            if size <= 0 {
                                return false; // EOF
                            }
                            *cur = Cursor::new(line);
                        }
                    }
                }
            }
        }
        self.disable_interrupts();
        self.regex.rbuf = Some(buf);
        self.enable_interrupts();
        true
    }

    /// Append the replacement for one match to txtbuf (replace_matched_text).
    fn regex_replace_matched_text(&self, txtbuf: &mut Vec<u8>, txt: &[u8], rm: &[(isize, isize)], re_nsub: usize) {
        let rbuf = self.regex.rbuf.as_deref().unwrap_or(&[]);
        let mut i = 0;
        while i < rbuf.len() {
            if rbuf[i] == b'&' {
                let (j, k) = rm[0];
                txtbuf.extend_from_slice(&txt[j as usize..k as usize]);
            } else if rbuf[i] == b'\\' && {
                i += 1;
                i < rbuf.len() && rbuf[i] >= b'1' && rbuf[i] <= b'9' && ((rbuf[i] - b'0') as usize) <= re_nsub
            } {
                let n = (rbuf[i] - b'0') as usize;
                let (j, k) = rm[n];
                if j >= 0 && k >= j {
                    txtbuf.extend_from_slice(&txt[j as usize..k as usize]);
                }
            } else if i < rbuf.len() {
                // preceding 'if' skipped escaping backslashes
                txtbuf.push(rbuf[i]);
            }
            i += 1;
        }
    }

    /// New text of a line with one or all matches replaced (line_replace).
    /// Returns None on error, Some(empty) if nothing changed, else the new
    /// text ending in '\n'.
    fn regex_line_replace(&mut self, lp: NodeId, snum: i32) -> Option<Vec<u8>> {
        let exp = self.regex.subst_regexp.clone()?;
        let mut line = self.get_sbuf_line(lp)?;
        if self.isbinary() {
            nul_to_newline(&mut line);
        }
        let global = snum <= 0;
        let mut changed = false;
        let mut out: Vec<u8> = Vec::new();
        let mut t = 0usize; // C's txt pointer, as an offset into line
        if let Some(mut rm) = exp.exec(&line, SE_MAX, 0) {
            let mut matchno = 0;
            let mut infloop = false;
            loop {
                let so = rm[0].0 as usize;
                let eo = rm[0].1 as usize;
                matchno += 1;
                if global || snum == matchno {
                    changed = true;
                    // C: newline_to_nul( txt, rm[0].rm_eo ) in place, so that the
                    // matched text copied by '&' or '\N' has its NULs back too
                    if self.isbinary() {
                        newline_to_nul(&mut line[t..t + eo]);
                    }
                    out.extend_from_slice(&line[t..t + so]);
                    let txt = line[t..].to_vec();
                    self.regex_replace_matched_text(&mut out, &txt, &rm, exp.nsub());
                } else {
                    if self.isbinary() {
                        newline_to_nul(&mut line[t..t + eo]);
                    }
                    out.extend_from_slice(&line[t..t + eo]);
                }
                t += eo;
                if global && eo == 0 {
                    if !infloop {
                        infloop = true; // 's/^/#/g' is valid
                    } else {
                        self.set_error_msg("Infinite substitution loop");
                        return None;
                    }
                }
                if !(t < line.len() && (!changed || global)) {
                    break;
                }
                match exp.exec(&line[t..], SE_MAX, libc::REG_NOTBOL) {
                    Some(m) => rm = m,
                    None => break,
                }
            }
            if self.isbinary() {
                newline_to_nul(&mut line[t..]);
            }
            out.extend_from_slice(&line[t..]); // tail copy
            out.push(b'\n');
        }
        Some(if changed { out } else { Vec::new() })
    }

    /// for each line in a range, change text matching a regular expression
    /// according to the replacement; false on error
    pub fn search_and_replace(&mut self, first_addr: i32, second_addr: i32, snum: i32, isglobal: bool) -> bool {
        let mut addr = first_addr;
        let mut match_found = false;
        let mut lc = 0;
        while lc <= second_addr - first_addr {
            let lp = self.search_line_node(addr);
            let txt = match self.regex_line_replace(lp, snum) {
                Some(t) => t,
                None => return false,
            };
            if !txt.is_empty() {
                let mut up: Option<usize> = None;
                self.disable_interrupts();
                if !self.delete_lines(addr, addr, isglobal) {
                    self.enable_interrupts();
                    return false;
                }
                self.set_current_addr(addr - 1);
                let mut pos = 0usize;
                while pos != txt.len() {
                    match self.put_sbuf_line(&txt[pos..], (txt.len() - pos) as i32) {
                        Some(n) => pos += n,
                        None => {
                            self.enable_interrupts();
                            return false;
                        }
                    }
                    match up {
                        Some(u) => {
                            let a = self.current_addr();
                            self.ustack[u].tail = self.search_line_node(a);
                        }
                        None => {
                            let a = self.current_addr();
                            up = self.push_undo_atom(UADD, a, a);
                            if up.is_none() {
                                self.enable_interrupts();
                                return false;
                            }
                        }
                    }
                }
                self.enable_interrupts();
                addr = self.current_addr();
                match_found = true;
            }
            lc += 1;
            addr += 1;
        }
        if !match_found && !isglobal {
            self.set_error_msg(NO_MATCH);
            return false;
        }
        true
    }
}
