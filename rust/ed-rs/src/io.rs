//! from io.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;
use std::io::Read;
use std::io::Write;
use std::process::Command;

#[derive(Default)]
pub struct IoState {
    /// last line has no '\n'
    pub unterminated_line: Option<NodeId>,
    /// script line number
    pub linenum_: i32,
    /// inside get_extended_line()
    pub get_extended_line_buf: Vec<u8>,
    pub get_extended_line_bufsz: i32,
    /// inside get_stdin_line()
    pub get_stdin_line_buf: Vec<u8>,
    pub get_stdin_line_bufsz: i32,
    /// inside read_stream_line()
    pub read_stream_line_buf: Vec<u8>,
    pub read_stream_line_bufsz: i32,
}

impl Ed {
    /// Extends the command line in cur with further stdin lines while it ends
    /// in an escaped newline. On success cur.buf holds the whole extended
    /// line (with its final '\n'), cur.pos is 0 and *len is its length.
    pub fn get_extended_line(&mut self, cur: &mut Cursor, len: &mut i32, strip_escaped_newlines: bool) -> bool {
        // length of the line at the cursor, including its '\n'
        let mut n: usize = 0;
        loop {
            let c = cur.at(n);
            n += 1;
            if c == b'\n' || c == 0 && cur.pos + n > cur.buf.len() {
                break;
            }
        }
        if n < 2 || !self.trailing_escape(cur.rest(), n as i32 - 1) {
            *len = n as i32;
            return true;
        }
        let mut buf: Vec<u8> = cur.rest()[..n].to_vec();
        n -= 1;
        buf.truncate(n);
        buf[n - 1] = b'\n'; // strip trailing esc
        if strip_escaped_newlines {
            n -= 1; // strip newline
            buf.truncate(n);
        }
        loop {
            let mut len2 = 0;
            let s = match self.get_stdin_line(&mut len2) {
                Some(s) => s,
                None => return false, // error
            };
            if len2 <= 0 {
                return false; // EOF
            }
            buf.extend_from_slice(&s[..len2 as usize]);
            n += len2 as usize;
            if len2 < 2 || !self.trailing_escape(&buf, n as i32 - 1) {
                break;
            }
            n -= 1;
            buf.truncate(n);
            buf[n - 1] = b'\n'; // strip trailing esc
            if strip_escaped_newlines {
                n -= 1; // strip newline
                buf.truncate(n);
            }
        }
        cur.buf = buf;
        cur.pos = 0;
        *len = n as i32;
        true
    }

    /// Reads one line from stdin, including its '\n'. *size gets its length.
    /// Returns None on error; at end of input returns Some(empty) with *size 0.
    pub fn get_stdin_line(&mut self, size: &mut i32) -> Option<Vec<u8>> {
        // hand edit: C sets stdin unbuffered (setvbuf(stdin, 0, _IONBF, 0)) so that
        // shell commands see the rest of the script; read fd 0 one byte at a time.
        let mut buf: Vec<u8> = Vec::new();
        loop {
            let mut c = [0u8; 1];
            let n = unsafe { libc::read(0, c.as_mut_ptr() as *mut libc::c_void, 1) };
            let r: std::io::Result<usize> = if n < 0 { Err(std::io::Error::last_os_error()) } else { Ok(n as usize) };
            match r {
                Ok(0) => {
                    self.set_error_msg("Unexpected end-of-file");
                    *size = 0;
                    if !buf.is_empty() {
                        self.io.linenum_ += 1; // discard line
                    }
                    return Some(Vec::new());
                }
                Ok(_) => {
                    buf.push(c[0]);
                    if c[0] == 0 {
                        self.set_binary();
                    }
                    if c[0] != b'\n' {
                        continue;
                    }
                    self.io.linenum_ += 1;
                    *size = buf.len() as i32;
                    return Some(buf);
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => {
                    // a signal arrived: SIGWINCH/SIGHUP are handled here; on SIGINT
                    // give up the line (C longjmps out of the read) and let main_loop report it
                    if self.signal_poll() {
                        *size = 0;
                        return None;
                    }
                    continue;
                }
                Err(e) => {
                    self.show_strerror(Some(b"stdin"), e.raw_os_error().unwrap_or(0));
                    self.set_error_msg("Cannot read stdin");
                    *size = 0;
                    return None;
                }
            }
        }
    }

    pub fn linenum(&self) -> i32 {
        self.io.linenum_
    }
    
    pub fn print_lines(&mut self, mut from: i32, to: i32, pflags: i32) -> bool {
        let ep = self.search_line_node(self.inc_addr(to));
        let mut bp = self.search_line_node(from);
        
        if from == 0 {
            self.invalid_address();
            return false;
        }
        
        while bp != ep {
            let s = self.get_sbuf_line(bp);
            if s.is_none() {
                return false;
            }
            let s = s.unwrap();
            self.set_current_addr(from);
            self.print_line(&s, self.nodes[bp].len, pflags);
            bp = self.nodes[bp].q_forw;
            from += 1;
        }
        true
    }
    
    pub fn read_file(&mut self, filename: &[u8], addr: i32, read_only: &mut bool) -> i32 {
        let mut fp: Box<dyn Read>;
        let mut child: Option<std::process::Child> = None;
        let mut ret;
        
        // hand edit: open as in io.c read_file (popen "r", or fopen "r+" then "r")
        use std::os::unix::ffi::OsStrExt;
        if filename.first() == Some(&b'!') {
            let cmd = std::ffi::OsStr::from_bytes(&filename[1..]);
            match Command::new("/bin/sh").arg("-c").arg(cmd).stdout(std::process::Stdio::piped()).spawn() {
                Ok(mut c) => {
                    fp = Box::new(c.stdout.take().unwrap());
                    child = Some(c);
                }
                Err(e) => {
                    self.show_strerror(Some(filename), e.raw_os_error().unwrap_or(0));
                    self.set_error_msg("Cannot open input file");
                    return -1;
                }
            }
        } else {
            let path = std::ffi::OsStr::from_bytes(filename);
            match std::fs::OpenOptions::new().read(true).write(true).open(path) {
                Ok(file) => fp = Box::new(std::io::BufReader::new(file)),
                Err(e) if e.kind() == std::io::ErrorKind::NotFound || e.raw_os_error() == Some(libc::ENOENT) => {
                    self.show_strerror(Some(filename), e.raw_os_error().unwrap_or(0));
                    self.set_error_msg("Cannot open input file");
                    return -1;
                }
                Err(_) => match std::fs::File::open(path) {
                    Ok(file) => {
                        if !self.modified() {
                            *read_only = true;
                        }
                        fp = Box::new(std::io::BufReader::new(file));
                    }
                    Err(e) => {
                        self.show_strerror(Some(filename), e.raw_os_error().unwrap_or(0));
                        self.set_error_msg("Cannot open input file");
                        return -1;
                    }
                },
            }
        }

        let size = self.read_stream(filename, &mut *fp, addr);
        drop(fp);
        if filename.first() == Some(&b'!') {
            ret = match child.unwrap().wait() {
                Ok(status) => {
                    status.code().unwrap_or(-1)
                }
                Err(_) => -1
            };
        } else {
            ret = 0; // For regular files, we don't need to close with pclose
        }
        
        if size < 0 {
            return -2;
        }
        if ret < 0 {
            self.show_strerror(Some(filename), ret);
            self.set_error_msg("Cannot close input file");
            return -2;
        }
        if !self.scripted() {
            println!("{}", size);
        }
        self.current_addr() - addr
    }
    
    /// mode is b"w" or b"a"
    pub fn write_file(&mut self, filename: &[u8], mode: &[u8], from: i32, to: i32) -> i32 {
        let mut fp: Box<dyn Write>;
        let mut child: Option<std::process::Child> = None;
        let mut ret;
        
        if filename.first() == Some(&b'!') {
            use std::os::unix::ffi::OsStrExt;
            let cmd = std::ffi::OsStr::from_bytes(&filename[1..]);
            match Command::new("/bin/sh").arg("-c").arg(cmd).stdin(std::process::Stdio::piped()).spawn() {
                Ok(mut c) => {
                    fp = Box::new(c.stdin.take().unwrap());
                    child = Some(c);
                }
                Err(_) => {
                    self.show_strerror(Some(filename), errno());
                    self.set_error_msg("Cannot open output file");
                    return -1;
                }
            };
        } else {
            let mode_str = std::str::from_utf8(mode).unwrap();
            use std::os::unix::ffi::OsStrExt;
            let path = std::ffi::OsStr::from_bytes(filename);
            let opened = if mode == b"a" {
                std::fs::OpenOptions::new().append(true).create(true).open(path)
            } else {
                std::fs::File::create(path)
            };
            let file = match opened {
                Ok(file) => file,
                Err(e) => {
                    self.show_strerror(Some(filename), e.raw_os_error().unwrap_or(0));
                    self.set_error_msg("Cannot open output file");
                    return -1;
                }
            };
            fp = Box::new(file);
        }
        
        let size = self.write_stream(filename, &mut *fp, from, to);
        drop(fp);
        if filename.first() == Some(&b'!') {
            ret = match child.unwrap().wait() {
                Ok(status) => {
                    status.code().unwrap_or(-1)
                }
                Err(_) => -1
            };
        } else {
            ret = 0; // For regular files, we don't need to close with pclose
        }
        
        if size < 0 {
            return -1;
        }
        if ret < 0 {
            self.show_strerror(Some(filename), ret);
            self.set_error_msg("Cannot close output file");
            return -1;
        }
        if !self.scripted() {
            println!("{}", size);
        }
        if from != 0 && from <= to {
            to - from + 1
        } else {
            0
        }
    }
    
    pub fn reset_unterminated_line(&mut self) {
        self.io.unterminated_line = None;
    }
    
    pub fn unmark_unterminated_line(&mut self, lp: NodeId) {
        if self.io.unterminated_line == Some(lp) {
            self.io.unterminated_line = None;
        }
    }
    
    /// return the parity of escapes at the end of a string
    fn trailing_escape(&self, s: &[u8], len: i32) -> bool {
        let mut odd_escape = false;
        let len = len as usize;
        for i in (0..len).rev() {
            if s[i] == b'\\' {
                odd_escape = !odd_escape;
            } else {
                break;
            }
        }
        odd_escape
    }
    
    /// print text to stdout
    fn print_line(&self, p: &[u8], len: i32, pflags: i32) {
        // hand edit: rewritten from io.c print_line; output is raw bytes
        const ESCAPES: &[u8] = b"\x07\x08\x0c\n\r\t\x0b";
        const ESCCHARS: &[u8] = b"abfnrtv";
        let mut out: Vec<u8> = Vec::with_capacity(p.len() + 16);
        let mut col = 0;
        if pflags & PF_N != 0 {
            out.extend_from_slice(format!("{}\t", self.current_addr()).as_bytes());
            col = 8;
        }
        for &ch in &p[..(len.max(0) as usize).min(p.len())] {
            if pflags & PF_L == 0 {
                out.push(ch);
                continue;
            }
            col += 1;
            if col > self.window_columns() {
                col = 1;
                out.extend_from_slice(b"\\\n");
            }
            if (32..=126).contains(&ch) {
                if ch == b'$' || ch == b'\\' {
                    col += 1;
                    out.push(b'\\');
                }
                out.push(ch);
            } else {
                col += 1;
                out.push(b'\\');
                match ESCAPES.iter().position(|&c| c == ch) {
                    Some(pos) if ch != 0 => out.push(ESCCHARS[pos]),
                    _ => {
                        col += 2;
                        out.push(((ch >> 6) & 7) + b'0');
                        out.push(((ch >> 3) & 7) + b'0');
                        out.push((ch & 7) + b'0');
                    }
                }
            }
        }
        if !self.traditional() && (pflags & PF_L != 0) {
            out.push(b'$');
        }
        out.push(b'\n');
        crate::out::write(&out);
    }

    /// Read a line of text from a stream.
    /// Return pointer to buffer and line size (including trailing newline
    /// if it exists and is not added now).
    fn read_stream_line(&mut self, filename: &[u8], fp: &mut dyn Read, sizep: &mut i32, newline_addedp: &mut bool) -> Option<Vec<u8>> {
        // hand edit: rewritten from io.c read_stream_line
        let mut buf: Vec<u8> = Vec::new();
        let mut eof = false;
        loop {
            let mut c = [0u8; 1];
            match fp.read(&mut c) {
                Ok(0) => {
                    eof = true;
                    break;
                }
                Ok(_) => {
                    buf.push(c[0]);
                    if c[0] == 0 {
                        self.set_binary();
                    } else if c[0] == b'\n' {
                        // remove CR only from CR/LF pairs
                        let i = buf.len();
                        if self.strip_cr() && i > 1 && buf[i - 2] == b'\r' {
                            buf[i - 2] = b'\n';
                            buf.pop();
                        }
                        break;
                    }
                }
                Err(e) if e.kind() == std::io::ErrorKind::Interrupted => continue,
                Err(e) => {
                    self.show_strerror(Some(filename), e.raw_os_error().unwrap_or(0));
                    self.set_error_msg("Cannot read input file");
                    return None;
                }
            }
        }
        let mut i = buf.len();
        if eof && i > 0 {
            buf.push(b'\n');
            *newline_addedp = true;
            if !self.isbinary() {
                i += 1;
            }
        }
        *sizep = i as i32;
        Some(buf)
    }

    fn read_stream(&mut self, filename: &[u8], fp: &mut dyn Read, addr: i32) -> i64 {
        let mut lp = self.search_line_node(addr);
        let mut up: Option<usize> = None;
        let mut total_size: i64 = 0; // number of bytes read
        let o_isbinary = self.isbinary();
        let appended = (addr == self.last_addr());
        let o_unterminated_last_line = self.unterminated_last_line();
        let mut newline_added = false;
        
        self.set_current_addr(addr);
        loop {
            let mut size = 0;
            let s = self.read_stream_line(filename, fp, &mut size, &mut newline_added);
            if s.is_none() {
                return -1;
            }
            let s = s.unwrap();
            if size <= 0 {
                break;
            }
            total_size += size as i64;
            self.disable_interrupts();
            if self.put_sbuf_line(&s, size + newline_added as i32).is_none() {
                self.enable_interrupts();
                return -1;
            }
            lp = self.nodes[lp].q_forw;
            if let Some(u) = up {
                self.ustack[u].tail = lp;
            } else {
                let u = self.push_undo_atom(UADD, self.current_addr(), self.current_addr());
                if u.is_none() {
                    self.enable_interrupts();
                    return -1;
                }
                up = u;
            }
            self.enable_interrupts();
        }
        
        if !self.scripted() {
            if addr != 0 && appended && total_size != 0 && o_unterminated_last_line {
                println!("Newline inserted");
            } else if newline_added && ( !appended || !self.isbinary() ) {
                println!("Newline appended");
            }
        }
        
        if !appended && self.isbinary() && !o_isbinary && newline_added {
            total_size += 1;
        }
        
        if appended && self.isbinary() && ( newline_added || total_size == 0 ) {
            self.io.unterminated_line = Some(self.search_line_node(self.last_addr()));
        }
        
        total_size
    }
    
    /// Write a range of lines to a stream.
    /// Return number of bytes written, or -1 if error.
    fn write_stream(&mut self, filename: &[u8], fp: &mut dyn Write, mut from: i32, to: i32) -> i64 {
        let mut lp = self.search_line_node(from);
        let mut size: i64 = 0; // number of bytes written
        
        while from != 0 && from <= to {
            let p = self.get_sbuf_line(lp);
            if p.is_none() {
                return -1;
            }
            let p = p.unwrap();
            // hand edit: as io.c, the unterminated last line of a binary file is written without '\n'
            let mut line = p;
            if from != self.last_addr() || !self.isbinary() || !self.unterminated_last_line() {
                line.push(b'\n');
            }
            match fp.write_all(&line) {
                Ok(_) => size += line.len() as i64,
                Err(e) => {
                    self.show_strerror(Some(filename), e.raw_os_error().unwrap_or(0));
                    self.set_error_msg("Cannot write file");
                    return -1;
                }
            }
            from += 1;
            lp = self.nodes[lp].q_forw;
        }
        size
    }
    
    fn unterminated_last_line(&mut self) -> bool {
        match self.io.unterminated_line {
            Some(lp) => lp == self.search_line_node(self.last_addr()),
            None => false,
        }
    }
}

fn errno() -> i32 {
    unsafe { *libc::__errno_location() }
}
