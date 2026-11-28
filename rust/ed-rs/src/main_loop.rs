//! from main_loop.c
#![allow(unused_variables, dead_code)]
use crate::ed::*;

#[derive(Default)]
pub struct MainLoopState {
    /// default filename
    def_filename: Vec<u8>,
    /// error message buffer
    errmsg: Vec<u8>,
    /// command prompt
    /// None until -p sets it; C's default is "*"
    prompt_str: Option<Vec<u8>>,
    /// first address
    first_addr: i32,
    /// second address
    second_addr: i32,
    /// show command prompt
    prompt_on: bool,
    /// loaded file is not writable
    read_only: bool,
    /// print all error messages
    verbose: bool,
    /// filename buffer
    filename_buf: Vec<u8>,
    /// filename buffer size
    filename_bufsz: i32,
    /// prompt buffer
    prompt_buf: Vec<u8>,
    /// prompt buffer size
    prompt_bufsz: i32,
    /// line markers
    mark: [Option<NodeId>; 26],
    /// line marker count
    markno: i32,
    /// temporary buffer for shell commands
    shell_buf: Vec<u8>,
    /// shell buffer size
    shell_bufsz: i32,
    /// shell command buffer
    shcmd: Vec<u8>,
    /// shell command buffer size
    shcmdsz: i32,
    /// shell command length
    shcmdlen: i32,
    /// filename buffer for get_filename
    get_filename_buf: Vec<u8>,
    /// filename buffer size for get_filename
    get_filename_bufsz: i32,
    /// print suffixes for command_s
    pflags: i32,
    /// the print suffixes to be toggled for command_s
    pmask: i32,
    /// > 0 count, <= 0 global substitute for command_s
    snum: i32,
    /// tmpname buffer
    tmpname_buf: Vec<u8>,
    /// tmpname buffer size
    tmpname_bufsz: i32,
    /// command buffer for exec_global
    exec_global_buf: Vec<u8>,
    /// command buffer size for exec_global
    exec_global_bufsz: i32,
}

impl Ed {
    pub fn error_msg(&self) -> String {
        String::from_utf8_lossy(&self.main_loop.errmsg).into_owned()
    }

    pub fn first_e_command(&mut self, filename: &[u8]) -> i32 {
        let mut read_only = self.main_loop.read_only;
        let n = self.read_file(filename, 0, &mut read_only);
        self.main_loop.read_only = read_only;
        n
    }

    pub fn invalid_address(&mut self) {
        self.set_error_msg("Invalid address");
    }

    pub fn main_loop(&mut self, initial_error: bool, loose: bool) -> i32 {
        use std::io::{self, Write};
        let mut status: i32 = 0;
        let mut err_status = 0;
        let mut len = 0;
        let mut ibufp = Vec::new();
        let mut ibufpp = Cursor::new(ibufp);

        self.disable_interrupts();
        self.set_signals();

        self.enable_interrupts();
        if initial_error {
            status = 1;
            err_status = 1;
        }

        loop {
            crate::out::flush(); // fflush( stdout ); fflush( stderr );
            io::stderr().flush().unwrap();

            if status < 0 && self.main_loop.verbose {
                println!("{}", String::from_utf8_lossy(&self.main_loop.errmsg));
                crate::out::flush();
            }

            if self.main_loop.prompt_on {
                crate::out::write(self.main_loop.prompt_str.as_deref().unwrap_or(b"*"));
                crate::out::flush();
            }

            match self.get_stdin_line(&mut len) {
                Some(line) => {
                    ibufpp.buf = line;
                    ibufpp.pos = 0;
                }
                None => {
                    if self.main_loop_interrupted() {
                        status = -1;
                        continue;
                    }
                    return 2;
                }
            }

            if len <= 0 {
                if !self.modified() || status == -3 {
                    status = -1; // QUIT
                } else {
                    status = -3; // EMOD
                    if !loose {
                        err_status = 2;
                    }
                }
            } else {
                let ibufpp_ptr = &mut ibufpp;
                status = self.exec_command(ibufpp_ptr, false);
            }
            if self.main_loop_interrupted() {
                status = -1;
                continue;
            }

            if status == 0 {
                if self.main_loop.read_only && self.modified() {
                    self.main_loop.read_only = false;
                    let def_filename = self.main_loop.def_filename.clone();
                    self.show_warning(
                        Some(&def_filename),
                        "warning: read-only file",
                    );
                }
                continue;
            }

            if status == -1 { // QUIT
                return err_status;
            }

            println!("?"); // fputs( "?\n", stdout ), no flush

            if !loose && err_status == 0 {
                err_status = 1;
            }

            self.set_warned(status == -3); // EMOD

            if self.warned() {
                self.set_error_msg("Warning: buffer modified");
            }

            if !self.interactive() {
                if self.main_loop.verbose {
                    println!(
                        "script, line {}: {}",
                        self.linenum(),
                        String::from_utf8_lossy(&self.main_loop.errmsg)
                    );
                }
                return if status == -4 { 1 } else { err_status }; // FATAL
            }

            if status == -4 { // FATAL
                if self.main_loop.verbose {
                    println!("{}", String::from_utf8_lossy(&self.main_loop.errmsg));
                }
                return 1;
            }
        }
    }

    /// What main_loop.c does after longjmp from sigint_handler: status = -1,
    /// print "\n?\n", set "Interrupt", remove the filter temp file.
    fn main_loop_interrupted(&mut self) -> bool {
        if !self.check_signals() {
            return false;
        }
        print!("\n?\n");
        self.set_error_msg("Interrupt");
        if let Some(t) = self.get_tmpname(false) {
            if !t.is_empty() {
                use std::os::unix::ffi::OsStrExt;
                let _ = std::fs::remove_file(std::ffi::OsStr::from_bytes(&t));
            }
        }
        true
    }

    pub fn set_def_filename(&mut self, s: &[u8]) -> bool {
        if !Self::main_loop_resize_buffer(&mut self.main_loop.filename_buf, &mut self.main_loop.filename_bufsz, s.len() + 1) {
            return false;
        }
        self.main_loop.def_filename.clear();
        self.main_loop.def_filename.extend_from_slice(s);
        self.main_loop.read_only = false;
        true
    }

    pub fn set_error_msg(&mut self, msg: &str) {
        self.main_loop.errmsg.clear();
        self.main_loop.errmsg.extend_from_slice(msg.as_bytes());
        if self.main_loop.errmsg.len() >= 80 {
            self.main_loop.errmsg.truncate(79);
        }
    }

    pub fn set_prompt(&mut self, s: &[u8]) -> bool {
        if !Self::main_loop_resize_buffer(&mut self.main_loop.prompt_buf, &mut self.main_loop.prompt_bufsz, s.len() + 1) {
            return false;
        }
        self.main_loop.prompt_str = Some(s.to_vec());
        self.main_loop.prompt_on = true;
        true
    }

    pub fn set_verbose(&mut self) {
        self.main_loop.verbose = true;
    }

    pub fn unmark_line_node(&mut self, lp: NodeId) {
        for i in 0..26 {
            if self.main_loop.mark[i] == Some(lp) {
                self.main_loop.mark[i] = None;
                self.main_loop.markno -= 1;
            }
        }
    }

    fn main_loop_resize_buffer(buf: &mut Vec<u8>, size: &mut i32, min_size: impl TryInto<usize>) -> bool {
        let min_size: usize = min_size.try_into().unwrap_or(0);
        if min_size as i32 > *size {
            let new_size = if *size == 0 { 128 } else { *size * 2 };
            if new_size < min_size as i32 {
                *size = min_size as i32;
            } else {
                *size = new_size;
            }
            buf.resize(*size as usize, 0);
        }
        true
    }

    fn mark_line_node(&mut self, lp: NodeId, c: u8) -> bool {
        let c_idx = (c - b'a') as usize;
        if c_idx >= 26 {
            self.set_error_msg("Invalid mark character");
            return false;
        }
        if self.main_loop.mark[c_idx].is_none() {
            self.main_loop.markno += 1;
        }
        self.main_loop.mark[c_idx] = Some(lp);
        true
    }

    fn get_marked_node_addr(&mut self, c: u8) -> i32 {
        let c_idx = c.wrapping_sub(b'a') as usize;
        if c_idx >= 26 {
            self.set_error_msg("Invalid mark character");
            return -1;
        }
        match self.main_loop.mark[c_idx] {
            Some(node_id) => self.get_line_node_addr(node_id),
            // C passes the NULL mark to get_line_node_addr, which walks the whole list
            None => {
                if self.last_addr() > 0 {
                    self.invalid_address();
                    -1
                } else {
                    0
                }
            }
        }
    }

    fn get_shell_command(&mut self, ibufpp: &mut Cursor) -> Option<Vec<u8>> {
        let mut i = 0;
        let mut len = 0;
        let mut replacement = false;

        if self.restricted() {
            self.set_error_msg("Shell access restricted");
            return None;
        }

        if !self.get_extended_line(ibufpp, &mut len, true) {
            return None;
        }

        if !Self::main_loop_resize_buffer(&mut self.main_loop.shell_buf, &mut self.main_loop.shell_bufsz, len + 1) {
            return None;
        }

        if ibufpp.peek() != b'!' {
            self.main_loop.shell_buf[i] = b'!';
            i += 1;
        } else {
            if self.main_loop.shcmdlen <= 0 || (self.traditional() && self.main_loop.shcmdlen == 1) {
                self.set_error_msg("No previous command");
                return None;
            }
            self.main_loop.shell_buf[..self.main_loop.shcmdlen as usize].copy_from_slice(&self.main_loop.shcmd[..self.main_loop.shcmdlen as usize]);
            i += self.main_loop.shcmdlen as usize;
            ibufpp.bump();
            replacement = true;
        }

        while ibufpp.peek() != b'\n' {
            if ibufpp.peek() == b'%' {
                if self.main_loop.def_filename.is_empty() {
                    self.set_error_msg("No current filename");
                    return None;
                }
                let def_filename = &self.main_loop.def_filename;
                if !Self::main_loop_resize_buffer(&mut self.main_loop.shell_buf, &mut self.main_loop.shell_bufsz, i + def_filename.len()) {
                    return None;
                }
                self.main_loop.shell_buf[i..i + def_filename.len()].copy_from_slice(def_filename);
                i += def_filename.len();
                ibufpp.bump();
                replacement = true;
            } else {
                let ch = ibufpp.bump();
                if !Self::main_loop_resize_buffer(&mut self.main_loop.shell_buf, &mut self.main_loop.shell_bufsz, i + 2) {
                    return None;
                }
                if ch != b'\\' {
                    self.main_loop.shell_buf[i] = ch;
                    i += 1;
                    continue;
                }
                let ch = ibufpp.bump();
                if ch != b'%' {
                    self.main_loop.shell_buf[i] = b'\\';
                    i += 1;
                }
                self.main_loop.shell_buf[i] = ch;
                i += 1;
            }
        }

        if ibufpp.peek() == b'\n' {
            ibufpp.bump();
        }

        if !Self::main_loop_resize_buffer(&mut self.main_loop.shcmd, &mut self.main_loop.shcmdsz, i + 1) {
            return None;
        }
        self.main_loop.shcmd[..i].copy_from_slice(&self.main_loop.shell_buf[..i]);
        self.main_loop.shcmd[i] = 0;
        self.main_loop.shcmdlen = i as i32;

        if replacement {
            println!("{}", String::from_utf8_lossy(&self.main_loop.shcmd[1..self.main_loop.shcmdlen as usize]));
            crate::out::flush();
        }

        Some(self.main_loop.shcmd[..self.main_loop.shcmdlen as usize].to_vec())
    }

    fn skip_blanks(ibufpp: &mut Cursor) {
        while (ibufpp.peek() as u8).is_ascii_whitespace() && ibufpp.peek() != b'\n' {
            ibufpp.bump();
        }
    }

    fn get_filename(&mut self, ibufpp: &mut Cursor, traditional_f_command: bool) -> Option<Vec<u8>> {
        Self::skip_blanks(ibufpp);

        if ibufpp.peek() == b'\n' {
            if !traditional_f_command && self.main_loop.def_filename.is_empty() {
                self.set_error_msg("No current filename");
                return None;
            }
            ibufpp.bump();
            return Some(Vec::new());
        }

        let mut hd = Vec::new();
        let mut hdsize = 0;
        let mut size = 0;

        if !self.get_extended_line(ibufpp, &mut size, true) {
            return None;
        }

        if ibufpp.peek() == b'!' {
            ibufpp.bump();
            return self.get_shell_command(ibufpp);
        }

        if ibufpp.peek() == b'~' && ibufpp.at(1) == b'/' {
            if let Some(home) = self.home_directory() {
                if !home.is_empty() {
                    hd = home;
                    hdsize = hd.len();
                    size -= 1;
                    ibufpp.bump();
                    ibufpp.bump();
                }
            }
        }

        if hdsize + size as usize > self.path_max(&[]).max(0) as usize {
            self.set_error_msg("Filename too long");
            return None;
        }

        if !Self::main_loop_resize_buffer(&mut self.main_loop.get_filename_buf, &mut self.main_loop.get_filename_bufsz, hdsize + size as usize + 1) {
            return None;
        }

        if hdsize > 0 {
            self.main_loop.get_filename_buf[..hdsize].copy_from_slice(&hd);
        }

        let mut i = hdsize;
        while i < hdsize + size as usize && ibufpp.peek() != b'\n' {
            self.main_loop.get_filename_buf[i] = ibufpp.bump();
            i += 1;
        }
        self.main_loop.get_filename_buf[i] = 0;

        if ibufpp.peek() == b'\n' {
            ibufpp.bump();
        }

        let filename = self.main_loop.get_filename_buf[..i].to_vec();
        if self.may_access_filename(&filename) {
            Some(filename)
        } else {
            None
        }
    }

    fn parse_int(&mut self, i: &mut i32, ibufpp: &mut Cursor) -> bool {
        // hand edit: like strtol(*ibufpp, &tail, 10): blanks, optional sign, digits
        let mut p = ibufpp.pos;
        let at = |c: &Cursor, k: usize| -> u8 { *c.buf.get(k).unwrap_or(&0) };
        while matches!(at(ibufpp, p), b' ' | b'\t' | b'\n' | b'\x0b' | b'\x0c' | b'\r') {
            p += 1;
        }
        let mut neg = false;
        if at(ibufpp, p) == b'+' || at(ibufpp, p) == b'-' {
            neg = at(ibufpp, p) == b'-';
            p += 1;
        }
        let start = p;
        let mut li: i128 = 0;
        while at(ibufpp, p).is_ascii_digit() {
            if li <= i64::MAX as i128 {
                li = li * 10 + (at(ibufpp, p) - b'0') as i128;
            }
            p += 1;
        }
        if p == start {
            self.set_error_msg("Invalid number");
            return false;
        }
        if neg {
            li = -li;
        }
        if li > i32::MAX as i128 || li < -(i32::MAX as i128) {
            self.set_error_msg("Number out of range");
            return false;
        }
        ibufpp.pos = p;
        *i = li as i32;
        true
    }

    fn extract_addresses(&mut self, ibufpp: &mut Cursor) -> i32 {
        let mut first = true;
        self.main_loop.first_addr = -1;
        self.main_loop.second_addr = -1;

        Self::skip_blanks(ibufpp);

        loop {
            let ch = ibufpp.peek();
            if ch.is_ascii_digit() {
                let mut n = 0;
                if !self.parse_int(&mut n, ibufpp) {
                    return -1;
                }
                if first {
                    first = false;
                    self.main_loop.second_addr = n;
                } else {
                    self.main_loop.second_addr += n;
                }
            } else {
                match ch {
                    b'\t' | b' ' => {
                        ibufpp.bump();
                        Self::skip_blanks(ibufpp);
                    }
                    b'+' | b'-' => {
                        if first {
                            first = false;
                            self.main_loop.second_addr = self.current_addr();
                        }
                        if ibufpp.at(1).is_ascii_digit() {
                            let mut n = 0;
                            if !self.parse_int(&mut n, ibufpp) {
                                return -1;
                            }
                            self.main_loop.second_addr += n;
                        } else {
                            ibufpp.bump();
                            if ch == b'+' {
                                self.main_loop.second_addr += 1;
                            } else {
                                self.main_loop.second_addr -= 1;
                            }
                        }
                    }
                    b'.' | b'$' => {
                        if !first {
                            self.invalid_address();
                            return -1;
                        }
                        first = false;
                        ibufpp.bump();
                        self.main_loop.second_addr = if ch == b'.' {
                            self.current_addr()
                        } else {
                            self.last_addr()
                        };
                    }
                    b'/' | b'?' => {
                        if !first {
                            self.invalid_address();
                            return -1;
                        }
                        self.main_loop.second_addr = self.next_matching_node_addr(ibufpp);
                        if self.main_loop.second_addr < 0 {
                            return -1;
                        }
                        first = false;
                    }
                    b'\'' => {
                        if !first {
                            self.invalid_address();
                            return -1;
                        }
                        first = false;
                        ibufpp.bump();
                        let addr = self.get_marked_node_addr(ibufpp.bump());
                        if addr < 0 {
                            return -1;
                        }
                        self.main_loop.second_addr = addr;
                    }
                    b'%' | b',' | b';' => {
                        if first {
                            if self.main_loop.first_addr < 0 {
                                self.main_loop.first_addr = if ch == b';' {
                                    self.current_addr()
                                } else {
                                    1
                                };
                                self.main_loop.second_addr = self.last_addr();
                            } else {
                                self.main_loop.first_addr = self.main_loop.second_addr;
                            }
                        } else {
                            if self.main_loop.second_addr < 0 || self.main_loop.second_addr > self.last_addr() {
                                self.invalid_address();
                                return -1;
                            }
                            if ch == b';' {
                                self.set_current_addr(self.main_loop.second_addr);
                            }
                            self.main_loop.first_addr = self.main_loop.second_addr;
                            first = true;
                        }
                        ibufpp.bump();
                    }
                    _ => {
                        if !first && (self.main_loop.second_addr < 0 || self.main_loop.second_addr > self.last_addr()) {
                            self.invalid_address();
                            return -1;
                        }
                        let addr_cnt = if self.main_loop.second_addr >= 0 {
                            if self.main_loop.first_addr >= 0 {
                                2
                            } else {
                                1
                            }
                        } else {
                            0
                        };
                        if addr_cnt <= 0 {
                            self.main_loop.second_addr = self.current_addr();
                        }
                        if addr_cnt <= 1 {
                            self.main_loop.first_addr = self.main_loop.second_addr;
                        }
                        return addr_cnt;
                    }
                }
            }
        }
    }

    fn get_third_addr(&mut self, ibufpp: &mut Cursor, addr: &mut i32) -> bool {
        let old1 = self.main_loop.first_addr;
        let old2 = self.main_loop.second_addr;
        let addr_cnt = self.extract_addresses(ibufpp);

        if addr_cnt < 0 {
            return false;
        }

        if self.traditional() && addr_cnt == 0 {
            self.set_error_msg("Destination expected");
            return false;
        }

        if self.main_loop.second_addr < 0 || self.main_loop.second_addr > self.last_addr() {
            self.invalid_address();
            return false;
        }

        *addr = self.main_loop.second_addr;
        self.main_loop.first_addr = old1;
        self.main_loop.second_addr = old2;
        true
    }

    fn set_addr_range(&mut self, n: i32, m: i32, addr_cnt: i32) -> bool {
        if addr_cnt == 0 {
            self.main_loop.first_addr = n;
            self.main_loop.second_addr = m;
        }
        if self.main_loop.first_addr < 1 || self.main_loop.first_addr > self.main_loop.second_addr || self.main_loop.second_addr > self.last_addr() {
            self.invalid_address();
            return false;
        }
        true
    }

    fn set_addr_range2(&mut self, addr_cnt: i32) -> bool {
        self.set_addr_range(self.current_addr(), self.current_addr(), addr_cnt)
    }

    fn set_second_addr(&mut self, addr: i32, addr_cnt: i32) -> bool {
        if addr_cnt == 0 {
            self.main_loop.second_addr = addr;
        }
        if self.main_loop.second_addr < 1 || self.main_loop.second_addr > self.last_addr() {
            self.invalid_address();
            return false;
        }
        true
    }

    fn get_command_suffix(&mut self, ibufpp: &mut Cursor, pflagsp: &mut i32) -> bool {
        loop {
            let ch = ibufpp.peek();
            match ch {
                b'l' => {
                    if *pflagsp & PF_L != 0 {
                        break;
                    } else {
                        *pflagsp |= PF_L;
                    }
                }
                b'n' => {
                    if *pflagsp & PF_N != 0 {
                        break;
                    } else {
                        *pflagsp |= PF_N;
                    }
                }
                b'p' => {
                    if *pflagsp & PF_P != 0 {
                        break;
                    } else {
                        *pflagsp |= PF_P;
                    }
                }
                _ => break,
            }
            ibufpp.bump();
        }

        if ibufpp.bump() != b'\n' {
            self.set_error_msg("Invalid command suffix");
            return false;
        }
        true
    }

    fn get_command_s_suffix(&mut self, ibufpp: &mut Cursor, pflagsp: &mut i32, snump: &mut i32, ignore_casep: &mut bool) -> bool {
        let mut rep = false;
        let mut error = false;

        loop {
            let ch = ibufpp.peek();
            if ch >= b'1' && ch <= b'9' {
                let mut n = 0;
                if rep || !self.parse_int(&mut n, ibufpp) || n <= 0 {
                    error = true;
                    break;
                }
                rep = true;
                *snump = n;
                continue;
            } else if ch == b'g' {
                if rep {
                    break;
                } else {
                    rep = true;
                    *snump = 0;
                }
            } else if ch == b'i' || ch == b'I' {
                if *ignore_casep {
                    break;
                } else {
                    *ignore_casep = true;
                }
            } else if ch == b'l' {
                if *pflagsp & PF_L != 0 {
                    break;
                } else {
                    *pflagsp |= PF_L;
                }
            } else if ch == b'n' {
                if *pflagsp & PF_N != 0 {
                    break;
                } else {
                    *pflagsp |= PF_N;
                }
            } else if ch == b'p' {
                if *pflagsp & PF_P != 0 {
                    break;
                } else {
                    *pflagsp |= PF_P;
                }
            } else {
                break;
            }
            ibufpp.bump();
        }

        if error || ibufpp.bump() != b'\n' {
            self.set_error_msg("Invalid command suffix");
            return false;
        }
        true
    }

    fn unexpected_address(&mut self, addr_cnt: i32) -> bool {
        if addr_cnt > 0 {
            self.set_error_msg("Unexpected address");
            true
        } else {
            false
        }
    }

    fn unexpected_command_suffix(&mut self, ch: u8) -> bool {
        if !ch.is_ascii_whitespace() {
            self.set_error_msg("Unexpected command suffix");
            true
        } else {
            false
        }
    }

    fn command_s(&mut self, ibufpp: &mut Cursor, pflagsp: &mut i32, addr_cnt: i32, isglobal: bool) -> bool {
        let mut pflags = self.main_loop.pflags;
        let mut pmask = self.main_loop.pmask;
        let mut snum = self.main_loop.snum;
        let mut sflags = 0;

        if !self.set_addr_range2(addr_cnt) {
            return false;
        }

        loop {
            let mut error = false;
            let ch = ibufpp.peek();
            if ch >= b'1' && ch <= b'9' {
                let mut n = 0;
                if (sflags & 0x01) != 0 || !self.parse_int(&mut n, ibufpp) || n <= 0 {
                    error = true;
                } else {
                    sflags |= 0x01;
                    snum = n;
                }
            } else {
                match ch {
                    b'\n' => {
                        sflags |= 0x08;
                    }
                    b'g' => {
                        if (sflags & 0x01) != 0 {
                            error = true;
                        } else {
                            sflags |= 0x01;
                            snum = if snum == 0 { 1 } else { 0 }; // C's !snum
                            ibufpp.bump();
                        }
                    }
                    b'p' => {
                        if (sflags & 0x02) != 0 {
                            error = true;
                        } else {
                            sflags |= 0x02;
                            ibufpp.bump();
                        }
                    }
                    b'r' => {
                        if (sflags & 0x04) != 0 {
                            error = true;
                        } else {
                            sflags |= 0x04;
                            ibufpp.bump();
                        }
                    }
                    _ => {
                        if sflags != 0 {
                            error = true;
                        }
                    }
                }
            }
            if error {
                self.set_error_msg("Invalid command suffix");
                return false;
            }
            if !(sflags != 0 && ibufpp.peek() != b'\n') {
                break; // do { ... } while( sflags && **ibufpp != '\n' )
            }
        }

        if sflags != 0 {
            if !self.subst_regex() {
                self.set_error_msg("No previous substitution");
                return false;
            }
            if (sflags & 0x04) != 0 && !self.replace_subst_re_by_search_re() {
                return false;
            }
            if (sflags & 0x02) != 0 {
                pflags ^= pmask;
            }
        } else {
            let pat = self.get_pattern_for_s(ibufpp);
            if pat.is_none() {
                return false;
            }
            let pat = pat.unwrap();
            let delimiter = ibufpp.peek();
            if !self.extract_replacement(ibufpp, isglobal) {
                return false;
            }
            pflags = 0;
            snum = 1;
            let mut ignore_case = false;
            if ibufpp.peek() == b'\n' {
                ibufpp.bump();
                pflags = PF_P;
            } else {
                if ibufpp.peek() == delimiter {
                    ibufpp.bump();
                }
                if !self.get_command_s_suffix(ibufpp, &mut pflags, &mut snum, &mut ignore_case) {
                    return false;
                }
            }
            pmask = pflags & (PF_L | PF_N | PF_P);
            if pmask == 0 {
                pmask = PF_P;
            }
            if !self.set_subst_regex(Some(&pat), ignore_case) {
                return false;
            }
        }

        // pflags, pmask and snum are static in C
        self.main_loop.pflags = pflags;
        self.main_loop.pmask = pmask;
        self.main_loop.snum = snum;
        *pflagsp = pflags;
        if !isglobal {
            self.clear_undo_stack();
        }
        if !self.search_and_replace(self.main_loop.first_addr, self.main_loop.second_addr, snum, isglobal) {
            return false;
        }
        true
    }

    fn get_tmpname(&mut self, init: bool) -> Option<Vec<u8>> {
        if self.main_loop.tmpname_buf.is_empty() && init {
            const NUM_CODES: usize = 36;
            const CODES: &str = "0123456789abcdefghijklmnopqrstuvwxyz";
            let p = std::env::var("TMPDIR").unwrap_or_else(|_| "/tmp".to_string());
            let prefix = "/ed-";
            let pos = p.len() + prefix.len();
            let len = pos + 7 + 1;
            if !Self::main_loop_resize_buffer(&mut self.main_loop.tmpname_buf, &mut self.main_loop.tmpname_bufsz, len) {
                return None;
            }
            self.main_loop.tmpname_buf[..pos].copy_from_slice(format!("{}{}", p, prefix).as_bytes());
            let mut n = std::process::id();
            let mut pos = pos;
            loop {
                let code = (n % NUM_CODES as u32) as usize;
                self.main_loop.tmpname_buf[pos] = CODES.as_bytes()[code];
                pos += 1;
                n /= NUM_CODES as u32;
                if n == 0 {
                    break;
                }
            }
            self.main_loop.tmpname_buf[pos] = 0;
        }
        let end = self.main_loop.tmpname_buf.iter().position(|&b| b == 0).unwrap_or(self.main_loop.tmpname_buf.len());
        Some(self.main_loop.tmpname_buf[..end].to_vec())
    }

    fn command_shell(&mut self, ibufpp: &mut Cursor, addr_cnt: i32, isglobal: bool) -> bool {
        let fnp = self.get_shell_command(ibufpp);
        if fnp.is_none() {
            return false;
        }
        let fnp = fnp.as_deref().unwrap();

        if addr_cnt == 0 {
            let result = std::process::Command::new("sh")
                .arg("-c")
                .arg(<std::ffi::OsStr as std::os::unix::ffi::OsStrExt>::from_bytes(&fnp[1..]))
                .status();
            // C: system( fnp + 1 ) < 0 is the only failure; the command's exit status is ignored
            if result.is_err() {
                self.set_error_msg("Can't create shell process");
                return false;
            }
            if !self.scripted() {
                println!("!"); // no fflush in C
            }
            return true;
        }

        if !self.set_addr_range2(addr_cnt) {
            return false;
        }

        for &ch in fnp.iter().skip(1) {
            if ch == b'<' || ch == b'>' {
                self.set_error_msg("Redirection not allowed");
                return false;
            }
        }

        let tmpname = self.get_tmpname(true);
        if tmpname.is_none() {
            self.set_error_msg("Memory exhausted");
            return false;
        }
        let tmpname = tmpname.unwrap();

        // snprintf( command, len, "%s > %s 2>&1", fnp, tmpname ), without a NUL terminator
        let mut command = fnp.to_vec();
        command.extend_from_slice(b" > ");
        command.extend_from_slice(&tmpname);
        command.extend_from_slice(b" 2>&1");

        if self.write_file(&command, b"w", self.main_loop.first_addr, self.main_loop.second_addr) < 0 {
            std::fs::remove_file(std::str::from_utf8(&tmpname).unwrap()).unwrap_or_else(|_| ());
            return false;
        }

        if !isglobal {
            self.clear_undo_stack();
        }

        if !self.delete_lines(self.main_loop.first_addr, self.main_loop.second_addr, isglobal) {
            std::fs::remove_file(std::str::from_utf8(&tmpname).unwrap()).unwrap_or_else(|_| ());
            return false;
        }

        let line_count = self.read_file(&tmpname, self.current_addr() - if self.current_addr() >= self.main_loop.first_addr { 1 } else { 0 }, &mut false);
        if self.current_addr() <= 0 && self.last_addr() > 0 {
            self.set_current_addr(1);
        }
        std::fs::remove_file(std::str::from_utf8(&tmpname).unwrap()).unwrap_or_else(|_| ());
        line_count >= 0
    }

    fn exec_global(&mut self, ibufpp: &mut Cursor, pflags: i32, interactive: bool) -> i32 {
        // hand edit: rewritten from main_loop.c exec_global (interactive G/V read the
        // command from the new stdin line; '&' repeats the previous command list)
        let mut cmd: Option<Vec<u8>> = None;
        if !interactive {
            if self.traditional() && ibufpp.rest() == b"\n" {
                cmd = Some(b"p\n".to_vec()); // null cmd_list == 'p'
            } else {
                let mut len = 0;
                if !self.get_extended_line(ibufpp, &mut len, false) {
                    return -2; // ERR
                }
                cmd = Some(ibufpp.rest().to_vec());
            }
            ibufpp.pos = ibufpp.buf.len(); // the command list is consumed below
        }
        self.clear_undo_stack();
        loop {
            let lp = match self.next_active_node() {
                Some(lp) => lp,
                None => break,
            };
            let a = self.get_line_node_addr(lp);
            self.set_current_addr(a);
            if self.current_addr() < 0 {
                return -2; // ERR
            }
            if interactive {
                // print current_addr; get a command in global syntax
                let mut len = 0;
                let ca = self.current_addr();
                if !self.print_lines(ca, ca, pflags) {
                    return -2; // ERR
                }
                let line = match self.get_stdin_line(&mut len) {
                    Some(l) => l,
                    None => return -2, // error
                };
                if len <= 0 {
                    return -2; // EOF
                }
                if len == 1 && line == b"\n" {
                    continue;
                }
                if len == 2 && line == b"&\n" {
                    if cmd.is_none() {
                        self.set_error_msg("No previous command");
                        return -2; // ERR
                    }
                } else {
                    let mut c = Cursor::new(line);
                    if !self.get_extended_line(&mut c, &mut len, false) {
                        return -2; // ERR
                    }
                    let end = (c.pos + len as usize).min(c.buf.len());
                    cmd = Some(c.buf[c.pos..end].to_vec());
                }
            }
            let mut local = Cursor::new(cmd.clone().unwrap_or_default());
            while local.peek() != 0 {
                let status = self.exec_command(&mut local, true);
                if status != 0 {
                    return status;
                }
            }
        }
        0
    }

    fn exec_command(&mut self, ibufpp: &mut Cursor, isglobal: bool) -> i32 {
        let mut pflags = 0;
        let mut addr = 0;
        let mut c = 0;
        let mut n = 0;
        let addr_cnt = self.extract_addresses(ibufpp);

        if addr_cnt < 0 {
            return -2; // ERR
        }

        Self::skip_blanks(ibufpp);
        c = ibufpp.bump();

        match c {
            b'a' => {
                if !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.append_lines(ibufpp, self.main_loop.second_addr, false, isglobal) {
                    return -2; // ERR
                }
            }
            b'c' => {
                if !self.set_addr_range2(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.delete_lines(self.main_loop.first_addr, self.main_loop.second_addr, isglobal) || !self.append_lines(ibufpp, self.current_addr(), self.current_addr() >= self.main_loop.first_addr, isglobal) {
                    return -2; // ERR
                }
            }
            b'd' => {
                if !self.set_addr_range2(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.delete_lines(self.main_loop.first_addr, self.main_loop.second_addr, isglobal) {
                    return -2; // ERR
                }
            }
            b'e' | b'E' => {
                if c == b'e' && self.modified() && !self.warned() {
                    return -3; // EMOD (C: case 'e' falls through to case 'E')
                }
                if self.unexpected_address(addr_cnt) || self.unexpected_command_suffix(ibufpp.peek()) {
                    return -2; // ERR
                }
                let fnp = self.get_filename(ibufpp, false);
                if fnp.is_none() || !self.delete_lines(1, self.last_addr(), isglobal) || !self.close_sbuf() {
                    return -2; // ERR
                }
                self.set_modified(false);
                if !self.open_sbuf() {
                    return -4; // FATAL
                }
                if !fnp.as_deref().unwrap().is_empty() && fnp.as_deref().unwrap().first().copied().unwrap_or(0) != b'!' && !self.set_def_filename(fnp.as_deref().unwrap()) {
                    return -2; // ERR
                }
                let name = if !fnp.as_deref().unwrap().is_empty() { fnp.as_deref().unwrap().to_vec() } else { self.main_loop.def_filename.clone() };
                let mut read_only = self.main_loop.read_only;
                let r = self.read_file(&name, 0, &mut read_only);
                self.main_loop.read_only = read_only;
                if r < 0 {
                    return -2; // ERR
                }
                self.reset_undo_state();
            }
            b'f' => {
                if self.unexpected_address(addr_cnt) || self.unexpected_command_suffix(ibufpp.peek()) {
                    return -2; // ERR
                }
                let fnp = self.get_filename(ibufpp, self.traditional());
                if fnp.is_none() {
                    return -2; // ERR
                }
                if fnp.as_deref().unwrap().first().copied().unwrap_or(0) == b'!' {
                    self.set_error_msg("Invalid redirection");
                    return -2; // ERR
                }
                if !fnp.as_deref().unwrap().is_empty() && !self.set_def_filename(fnp.as_deref().unwrap()) {
                    return -2; // ERR
                }
                let def_filename = self.main_loop.def_filename.clone();
                self.print_filename(&def_filename, true);
                println!();
            }
            b'g' | b'v' | b'G' | b'V' => {
                if isglobal {
                    self.set_error_msg("Cannot nest global commands");
                    return -2; // ERR
                }
                let n = if c == b'g' || c == b'G' { 1 } else { 0 };
                if !self.set_addr_range(1, self.last_addr(), addr_cnt) || !self.build_active_list(ibufpp, self.main_loop.first_addr, self.main_loop.second_addr, n != 0) {
                    return -2; // ERR
                }
                let n = if c == b'G' || c == b'V' { 1 } else { 0 };
                if n != 0 && !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                let status = self.exec_global(ibufpp, pflags, n != 0);
                if status != 0 {
                    return status;
                }
            }
            b'h' | b'H' => {
                if self.unexpected_address(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if c == b'H' {
                    self.main_loop.verbose = !self.main_loop.verbose;
                }
                if (c == b'h' || self.main_loop.verbose) && !self.main_loop.errmsg.is_empty() {
                    println!("{}", String::from_utf8_lossy(&self.main_loop.errmsg));
                }
            }
            b'i' => {
                if !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.append_lines(ibufpp, self.main_loop.second_addr, true, isglobal) {
                    return -2; // ERR
                }
            }
            b'j' => {
                if !self.set_addr_range(self.current_addr(), self.current_addr() + 1, addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if self.main_loop.first_addr < self.main_loop.second_addr && !self.join_lines(self.main_loop.first_addr, self.main_loop.second_addr, isglobal) {
                    return -2; // ERR
                }
            }
            b'k' => {
                let n = ibufpp.bump();
                if self.main_loop.second_addr == 0 {
                    self.invalid_address();
                    return -2; // ERR
                }
                if !self.get_command_suffix(ibufpp, &mut pflags) || { let lp = self.search_line_node(self.main_loop.second_addr); !self.mark_line_node(lp, n) } {
                    return -2; // ERR
                }
            }
            b'l' | b'n' | b'p' => {
                n = if c == b'l' { PF_L } else if c == b'n' { PF_N } else { PF_P };
                if !self.set_addr_range2(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) || !self.print_lines(self.main_loop.first_addr, self.main_loop.second_addr, pflags | n) {
                    return -2; // ERR
                }
                pflags = 0;
            }
            b'm' => {
                if !self.set_addr_range2(addr_cnt) || !self.get_third_addr(ibufpp, &mut addr) {
                    return -2; // ERR
                }
                if addr >= self.main_loop.first_addr && addr < self.main_loop.second_addr {
                    self.set_error_msg("Invalid destination");
                    return -2; // ERR
                }
                if !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.move_lines(self.main_loop.first_addr, self.main_loop.second_addr, addr, isglobal) {
                    return -2; // ERR
                }
            }
            b'P' | b'q' | b'Q' => {
                if self.unexpected_address(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if c == b'P' {
                    self.main_loop.prompt_on = !self.main_loop.prompt_on;
                } else {
                    return if c == b'q' && self.modified() && !self.warned() { -3 } else { -1 }; // EMOD or QUIT
                }
            }
            b'r' => {
                if self.unexpected_command_suffix(ibufpp.peek()) {
                    return -2; // ERR
                }
                if addr_cnt == 0 {
                    self.main_loop.second_addr = self.last_addr();
                }
                let fnp = self.get_filename(ibufpp, false);
                if fnp.is_none() {
                    return -2; // ERR
                }
                if self.main_loop.def_filename.is_empty() && fnp.as_deref().unwrap().first().copied().unwrap_or(0) != b'!' && !self.set_def_filename(fnp.as_deref().unwrap()) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                addr = self.read_file(&(if !fnp.as_deref().unwrap().is_empty() { fnp.as_deref().unwrap().to_vec() } else { self.main_loop.def_filename.clone() }), self.main_loop.second_addr, &mut false);
                if addr < 0 {
                    return -2; // ERR
                }
                if addr != 0 {
                    self.set_modified(true);
                }
            }
            b's' => {
                if !self.command_s(ibufpp, &mut pflags, addr_cnt, isglobal) {
                    return -2; // ERR
                }
            }
            b't' => {
                if !self.set_addr_range2(addr_cnt) || !self.get_third_addr(ibufpp, &mut addr) || !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.copy_lines(self.main_loop.first_addr, self.main_loop.second_addr, addr) {
                    return -2; // ERR
                }
            }
            b'u' => {
                if self.unexpected_address(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) || !self.undo(isglobal) {
                    return -2; // ERR
                }
            }
            b'w' | b'W' => {
                let n = ibufpp.peek();
                if n == b'q' || n == b'Q' {
                    ibufpp.bump();
                }
                if self.unexpected_command_suffix(ibufpp.peek()) {
                    return -2; // ERR
                }
                let fnp = self.get_filename(ibufpp, false);
                if fnp.is_none() {
                    return -2; // ERR
                }
                if addr_cnt == 0 && self.last_addr() == 0 {
                    self.main_loop.first_addr = 0;
                    self.main_loop.second_addr = 0;
                } else if !self.set_addr_range(1, self.last_addr(), addr_cnt) {
                    return -2; // ERR
                }
                if self.main_loop.def_filename.is_empty() && fnp.as_deref().unwrap().first().copied().unwrap_or(0) != b'!' && !self.set_def_filename(fnp.as_deref().unwrap()) {
                    return -2; // ERR
                }
                addr = self.write_file(&(if !fnp.as_deref().unwrap().is_empty() { fnp.as_deref().unwrap().to_vec() } else { self.main_loop.def_filename.clone() }), if c == b'W' { b"a" } else { b"w" }, self.main_loop.first_addr, self.main_loop.second_addr);
                if addr < 0 {
                    return -2; // ERR
                }
                if addr == self.last_addr() && fnp.as_deref().unwrap().first().copied().unwrap_or(0) != b'!' {
                    self.set_modified(false);
                } else if n == b'q' && self.modified() && !self.warned() {
                    return -3; // EMOD
                }
                if n == b'q' || n == b'Q' {
                    return -1; // QUIT
                }
            }
            b'x' => {
                if self.main_loop.second_addr < 0 || self.main_loop.second_addr > self.last_addr() {
                    self.invalid_address();
                    return -2; // ERR
                }
                if !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                if !isglobal {
                    self.clear_undo_stack();
                }
                if !self.put_lines(self.main_loop.second_addr) {
                    return -2; // ERR
                }
            }
            b'y' => {
                if !self.set_addr_range2(addr_cnt) || !self.get_command_suffix(ibufpp, &mut pflags) || !self.yank_lines(self.main_loop.first_addr, self.main_loop.second_addr) {
                    return -2; // ERR
                }
            }
            b'z' => {
                if !self.set_second_addr(self.current_addr() + if !isglobal { 1 } else { 0 }, addr_cnt) {
                    return -2; // ERR
                }
                if ibufpp.peek() > b'0' && ibufpp.peek() <= b'9' {
                    let mut n = 0;
                    if self.parse_int(&mut n, ibufpp) {
                        self.set_window_lines(n);
                    } else {
                        return -2; // ERR
                    }
                }
                if !self.get_command_suffix(ibufpp, &mut pflags) || { let wl = self.window_lines(); let to = self.last_addr().min(self.main_loop.second_addr + wl - 1); !self.print_lines(self.main_loop.second_addr, to, pflags) } {
                    return -2; // ERR
                }
                pflags = 0;
            }
            b'=' => {
                if !self.get_command_suffix(ibufpp, &mut pflags) {
                    return -2; // ERR
                }
                println!("{}", if addr_cnt != 0 { self.main_loop.second_addr } else { self.last_addr() });
            }
            b'!' => {
                if !self.command_shell(ibufpp, addr_cnt, isglobal) {
                    return -2; // ERR
                }
            }
            b'\n' => {
                if !self.set_second_addr(self.current_addr() + if self.traditional() || !isglobal { 1 } else { 0 }, addr_cnt) || !self.print_lines(self.main_loop.second_addr, self.main_loop.second_addr, 0) {
                    return -2; // ERR
                }
            }
            b'#' => {
                while ibufpp.bump() != b'\n' {}
            }
            _ => {
                self.set_error_msg("Unknown command");
                return -2; // ERR
            }
        }

        if pflags != 0 && !self.print_lines(self.current_addr(), self.current_addr(), pflags) {
            return -2; // ERR
        }
        0
    }
}
