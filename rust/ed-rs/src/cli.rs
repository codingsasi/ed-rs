//! from main.c
//! STUB: replaced by the translation of the C file named below.
#![allow(unused_variables, dead_code)]
use crate::ed::*;
use crate::carg_parser::{ArgParser, ApOption, HasArg};
use std::io::Write;

#[derive(Default)]
pub struct CliState {
    pub invocation_name: Vec<u8>,
    pub extended_regexp_: bool,
    pub quiet: bool,
    pub restricted_: bool,
    pub safe_names: bool,
    pub scripted_: bool,
    pub strip_cr_: bool,
    pub traditional_: bool,
}

/// The C main(): args[0] is the program name. Returns the exit status.
/// It must flush stdout before returning.
pub fn ed_main(args: Vec<Vec<u8>>) -> i32 {
    let mut ed = Ed::default();
    ed.cli.invocation_name = b"ed".to_vec();
    ed.cli.extended_regexp_ = false;
    ed.cli.quiet = false;
    ed.cli.restricted_ = false;
    ed.cli.safe_names = true;
    ed.cli.scripted_ = false;
    ed.cli.strip_cr_ = false;
    ed.cli.traditional_ = false;
    
    let mut initial_error = false;		/* fatal error reading file */
    let mut loose = false;
    let options = [
        ApOption { code: 'E' as i32, long_name: Some("extended-regexp"), has_arg: HasArg::No },
        ApOption { code: 'G' as i32, long_name: Some("traditional"), has_arg: HasArg::No },
        ApOption { code: 'h' as i32, long_name: Some("help"), has_arg: HasArg::No },
        ApOption { code: 'l' as i32, long_name: Some("loose-exit-status"), has_arg: HasArg::No },
        ApOption { code: 'p' as i32, long_name: Some("prompt"), has_arg: HasArg::Yes },
        ApOption { code: 'q' as i32, long_name: Some("quiet"), has_arg: HasArg::No },
        ApOption { code: 'q' as i32, long_name: Some("silent"), has_arg: HasArg::No },
        ApOption { code: 'r' as i32, long_name: Some("restricted"), has_arg: HasArg::No },
        ApOption { code: 's' as i32, long_name: Some("script"), has_arg: HasArg::No },
        ApOption { code: 'v' as i32, long_name: Some("verbose"), has_arg: HasArg::No },
        ApOption { code: 'V' as i32, long_name: Some("version"), has_arg: HasArg::No },
        ApOption { code: 256, long_name: Some("strip-trailing-cr"), has_arg: HasArg::No },
        ApOption { code: 257, long_name: Some("unsafe-names"), has_arg: HasArg::No },
        ApOption { code: 0, long_name: None, has_arg: HasArg::No },
    ];

    let parser = ArgParser::new(&args, &options, false);
    if parser.error().is_some() { /* bad option */
        let msg = parser.error().unwrap();
        eprint!("{}: ", std::str::from_utf8(&ed.cli.invocation_name).unwrap());
        eprint!("{}", std::str::from_utf8(msg).unwrap());
        eprintln!("\nTry '{} --help' for more information.", 
                 std::str::from_utf8(&ed.cli.invocation_name).unwrap());
        return 1;
    }

    let mut argind = 0;
    while argind < parser.arguments() {
        let code = parser.code(argind);
        if code == 0 { break; } /* no more options */
        let arg = parser.argument(argind);
        match code {
            c if c == 'E' as i32 => ed.cli.extended_regexp_ = true,
            c if c == 'G' as i32 => ed.cli.traditional_ = true, /* backward compatibility */
            c if c == 'h' as i32 => {
                show_help(&mut ed);
                return 0;
            },
            c if c == 'l' as i32 => loose = true,
            c if c == 'p' as i32 => {
                if !ed.set_prompt(arg) {
                    return 1;
                }
            },
            c if c == 'q' as i32 => ed.cli.quiet = true,
            c if c == 'r' as i32 => ed.cli.restricted_ = true,
            c if c == 's' as i32 => ed.cli.scripted_ = true,
            c if c == 'v' as i32 => ed.set_verbose(),
            c if c == 'V' as i32 => {
                show_version(&mut ed);
                return 0;
            },
            c if c == 256 => ed.cli.strip_cr_ = true,
            c if c == 257 => ed.cli.safe_names = false,
            _ => {
                eprintln!("{}: internal error: uncaught option.", 
                         std::str::from_utf8(&ed.cli.invocation_name).unwrap());
                return 3;
            }
        }
        argind += 1;
    } /* end process options */

    // setlocale(LC_ALL, "");
    if !ed.init_buffers() {
        return 1;
    }

    let mut start_re_arg: Option<Vec<u8>> = None;		/* '+/RE' or '+?RE' */
    let mut start_addr = 0;				/* '+line' */
    while argind < parser.arguments() {
        let arg = parser.argument(argind);
        // a hyphen operand '-' is equivalent to the option '-s'
        if arg == b"-" {
            ed.cli.scripted_ = true;
            argind += 1;
            continue;
        }
        if arg.first() == Some(&b'+') {
            let ch = *arg.get(1).unwrap_or(&0);
            if ch == b'/' || ch == b'?' {
                start_re_arg = Some(arg.to_vec());
            } else if ch.is_ascii_digit() {
                start_addr = parse_addr(&arg[1..], ed.cli.quiet);
            } else {
                if !ed.cli.quiet {
                    eprintln!("{}: {}: Invalid line number or regular expression.",
                             std::str::from_utf8(&ed.cli.invocation_name).unwrap(),
                             std::str::from_utf8(arg).unwrap());
                }
                return 1;
            }
            argind += 1;
            continue;
        }
        if ed.may_access_filename(arg) {
            if arg.first() != Some(&b'!') && !ed.set_def_filename(arg) {
                return 1;
            }
            // first e can't be undone because u_current_addr = u_last_addr = -1
            let ret = ed.first_e_command(arg);	/* line count, < 0 if error */
            if ret < 0 && !ed.interactive() {
                return 2;
            }
            if ret == -2 {
                initial_error = true;
            }
            if ret > 0 && start_addr > 0 {
                if start_addr <= ed.last_addr() {
                    ed.set_current_addr(start_addr);
                }
            } else if ret > 0 && start_re_arg.is_some() {
                ed.set_current_addr(0);		/* start searching from address 0 */
                let start_re_arg_ref = start_re_arg.as_ref().unwrap();
                let mut p = &start_re_arg_ref[1..];
                let addr = ed.next_matching_node_addr(&mut Cursor::new(p.to_vec()));
                if addr > 0 && addr <= ed.last_addr() {
                    ed.set_current_addr(addr);
                } else {
                    let addr = if start_re_arg_ref[1] == b'/' { 1 } else { ed.last_addr() };
                    ed.set_current_addr(addr);
                    if !ed.cli.quiet {
                        eprintln!("{}: {}: No match found.",
                                 std::str::from_utf8(start_re_arg_ref).unwrap(),
                                 std::str::from_utf8(arg).unwrap());
                    }
                    if !ed.interactive() {
                        return 1;
                    }
                }
            }
        } else {
            initial_error = true;
            if !ed.interactive() {
                return 2;
            }
        }
        if initial_error {
            ed.show_warning(Some(arg), ed.error_msg().as_str());
        }
        break;		/* extra arguments after file are ignored */
    }
    // ap_free(&parser);
    let exit_status = ed.main_loop(initial_error, loose);
    // flush stdout before returning
    crate::out::flush();
    exit_status
}

impl Ed {
    pub fn extended_regexp(&self) -> bool {
        self.cli.extended_regexp_
    }
    /// true if stdin is not a regular file
    pub fn interactive(&self) -> bool {
        use libc::{fstat, stat, S_IFREG};
        let mut st: stat = unsafe { std::mem::zeroed() };
        if unsafe { fstat(0, &mut st) } == 0 {
            return (st.st_mode & S_IFREG) == 0;
        }
        true
    }
    pub fn may_access_filename(&mut self, name: &[u8]) -> bool {
        let len = name.len();
        if len <= 0 || name[len-1] == b'/' {
            self.set_error_msg("Is a directory");
            return false;
        }
        if self.cli.restricted_ {
            if name.first() == Some(&b'!') {
                self.set_error_msg("Shell access restricted");
                return false;
            }
            if name == b".." || name.contains(&b'/') {
                self.set_error_msg("Directory access restricted");
                return false;
            }
        }
        if self.cli.safe_names {
            for &ch in name {
                if ch <= 31 && ch >= 1 {
                    self.set_error_msg("Control characters 1-31 not allowed in file names");
                    return false;
                }
            }
        }
        true
    }
    pub fn print_filename(&mut self, filename: &[u8], to_stdout: bool) {
        if self.cli.safe_names {
            if to_stdout {
                crate::out::write(filename);
            } else {
                std::io::stderr().write_all(filename).unwrap();
            }
        } else {
            let mut bytes: Vec<u8> = Vec::new();
            let fp: &mut Vec<u8> = &mut bytes;
            for &ch in filename {
                if ch == b'\\' {
                    fp.write_all(&[b'\\', b'\\']).unwrap();
                } else if ch >= 32 {
                    fp.write_all(&[ch]).unwrap();
                } else {
                    fp.write_all(b"\\").unwrap();
                    fp.write_all(&[((ch >> 6) & 7) as u8 + b'0']).unwrap();
                    fp.write_all(&[((ch >> 3) & 7) as u8 + b'0']).unwrap();
                    fp.write_all(&[(ch & 7) + b'0']).unwrap();
                }
            }
            if to_stdout {
                crate::out::write(&bytes);
            } else {
                let _ = std::io::stderr().write_all(&bytes);
            }
        }
    }
    pub fn restricted(&self) -> bool {
        self.cli.restricted_
    }
    pub fn scripted(&self) -> bool {
        self.cli.scripted_
    }
    pub fn show_strerror(&mut self, filename: Option<&[u8]>, errcode: i32) {
        if !self.cli.quiet {
            if let Some(name) = filename {
                if !name.is_empty() {
                    self.print_filename(name, false);
                    std::io::stderr().write_all(b": ").unwrap();
                }
            }
            std::io::stderr().write_all(
                format!("{}\n", unsafe { std::ffi::CStr::from_ptr(libc::strerror(errcode)).to_str().unwrap() }).as_bytes()
            ).unwrap();
        }
    }
    pub fn show_warning(&mut self, filename: Option<&[u8]>, msg: &str) {
        if !self.cli.quiet {
            if let Some(name) = filename {
                if !name.is_empty() {
                    self.print_filename(name, false);
                    std::io::stderr().write_all(b": ").unwrap();
                }
            }
            std::io::stderr().write_all(format!("{}\n", msg).as_bytes()).unwrap();
        }
    }
    pub fn strip_cr(&self) -> bool {
        self.cli.strip_cr_
    }
    pub fn traditional(&self) -> bool {
        self.cli.traditional_
    }
}

// hand edit: help and version text copied from main.c (the LLM version added
// blank lines with println! and kept the C string-concatenation quotes)
fn show_help(ed: &mut Ed) {
    print!("GNU ed is a line-oriented text editor. It is used to create, display,\nmodify and otherwise manipulate text files, both interactively and via\nshell scripts. A restricted version of ed, red, can only edit files in\nthe current directory and cannot execute shell commands. Ed is the\n'standard' text editor in the sense that it is the original editor for\nUnix, and thus widely available. For most purposes, however, it is\nsuperseded by full-screen editors such as GNU Emacs or GNU Moe.\n\nUsage: {} [options] [[+line] file]\n", std::str::from_utf8(&ed.cli.invocation_name).unwrap_or("ed"));
    print!("\nThe file name may be preceded by '+line', '+/RE', or '+?RE' to set the\ncurrent line to the line number specified or to the first or last line\nmatching the regular expression 'RE'.\n\nThe environment variable LINES can be used to set the initial window size.\n\nOptions:\n  -h, --help                 display this help and exit\n  -V, --version              output version information and exit\n  -E, --extended-regexp      use extended regular expressions\n  -G, --traditional          run in compatibility mode\n  -l, --loose-exit-status    exit with 0 status even if a command fails\n  -p, --prompt=STRING        use STRING as an interactive prompt\n  -q, --quiet, --silent      suppress diagnostics written to stderr\n  -r, --restricted           run in restricted mode\n  -s, --script               suppress byte counts and '!' prompt\n  -v, --verbose              be verbose; equivalent to the 'H' command\n      --strip-trailing-cr    strip carriage returns at end of text lines\n      --unsafe-names         allow control characters 1-31 in file names\n\nStart edit by reading in 'file' if given.\nIf 'file' begins with a '!', read output of shell command.\n\nExit status: 0 for a normal exit, 1 for environmental problems\n(invalid command-line options, memory exhausted, command failed, etc),\n2 for problems with the input file (file not found, buffer modified,\nI/O errors), 3 for an internal consistency error (e.g., bug) which caused\ned to panic.\n\nReport bugs to bug-ed@gnu.org\nEd home page: http://www.gnu.org/software/ed/ed.html\nGeneral help using GNU software: http://www.gnu.org/gethelp\n");
}
fn show_version(ed: &mut Ed) {
    print!("GNU ed 1.22\n");
    print!("Copyright (C) 1994 Andrew L. Moore.\nCopyright (C) 2025 Antonio Diaz Diaz.\n");
    print!("License GPLv2+: GNU GPL version 2 or later <http://gnu.org/licenses/gpl.html>\nThis is free software: you are free to change and redistribute it.\nThere is NO WARRANTY, to the extent permitted by law.\n");
}

// hand edit: strtol semantics (leading number, rest ignored) and the !quiet check of main.c
fn parse_addr(arg: &[u8], quiet: bool) -> i32 {
    let mut p = 0;
    while p < arg.len() && (arg[p] == b' ' || arg[p] == b'\t') {
        p += 1;
    }
    let mut neg = false;
    if p < arg.len() && (arg[p] == b'+' || arg[p] == b'-') {
        neg = arg[p] == b'-';
        p += 1;
    }
    let start = p;
    let mut v: i128 = 0;
    while p < arg.len() && arg[p].is_ascii_digit() {
        if v < i64::MAX as i128 {
            v = v * 10 + (arg[p] - b'0') as i128;
        }
        p += 1;
    }
    if neg {
        v = -v;
    }
    if p > start && v >= 1 && v <= i32::MAX as i128 {
        return v as i32;
    }
    if !quiet {
        eprintln!("ed: {}: Invalid line number; must be >= 1.", String::from_utf8_lossy(arg));
    }
    std::process::exit(1);
}
