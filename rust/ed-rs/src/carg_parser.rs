//! from carg_parser.c / carg_parser.h (standalone; does not use Ed)
#![allow(unused_variables, dead_code)]

use std::ffi::CStr;
use std::ptr;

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
pub struct ArgParser {
    data: Vec<ApRecord>,
    error: Option<Vec<u8>>,
}

#[derive(Clone, Debug)]
struct ApRecord {
    code: i32,
    parsed_name: Option<Vec<u8>>,
    argument: Option<Vec<u8>>,
}

impl ArgParser {
    /// ap_init. args[0] is the program name. Never fails (no out-of-memory case).
    pub fn new(args: &[Vec<u8>], options: &[ApOption], in_order: bool) -> ArgParser {
        let mut parser = ArgParser {
            data: Vec::new(),
            error: None,
        };
        
        if args.len() < 2 || args.is_empty() || options.is_empty() {
            return parser;
        }
        
        let mut non_options: Vec<&[u8]> = Vec::new();
        let mut argind = 1;
        let mut done = false;
        
        while argind < args.len() {
            let opt = &args[argind];
            if opt.is_empty() {
                argind += 1;
                continue;
            }
            
            let ch1 = opt[0];
            let ch2 = if opt.len() > 1 { opt[1] } else { 0 };
            
            if ch1 == b'-' && ch2 != 0 {
                // we found an option
                let opt_str = &args[argind];
                let arg = if argind + 1 < args.len() { Some(&args[argind + 1]) } else { None };
                
                if ch2 == b'-' {
                    // long option
                    if opt_str.len() == 2 {
                        // we found "--"
                        argind += 1;
                        break;
                    } else if !parse_long_option(&mut parser, opt_str, arg.map(|v| &**v), options, &mut argind) {
                        return parser;
                    }
                } else {
                    // short option
                    if !parse_short_option(&mut parser, opt_str, arg.map(|v| &**v), options, &mut argind) {
                        return parser;
                    }
                }
                
                if parser.error.is_some() {
                    break;
                }
            } else if in_order {
                // in order mode: treat as argument
                if !push_back_argument(&mut parser, &args[argind]) {
                    return parser;
                }
                argind += 1;
            } else {
                // not in order mode: collect non-options
                non_options.push(&args[argind]);
                argind += 1;
            }
        }
        
        if parser.error.is_none() {
            // add collected non-options
            for &non_opt in &non_options {
                if !push_back_argument(&mut parser, non_opt) {
                    return parser;
                }
            }
            
            // add remaining arguments
            while argind < args.len() {
                if !push_back_argument(&mut parser, &args[argind]) {
                    return parser;
                }
                argind += 1;
            }
        } else {
            // clear data on error
            parser.data.clear();
        }
        
        done = true;
        parser
    }
    
    pub fn error(&self) -> Option<&[u8]> {
        self.error.as_ref().map(|v| v.as_slice())
    }
    
    pub fn arguments(&self) -> usize {
        self.data.len()
    }
    
    pub fn code(&self, i: usize) -> i32 {
        if i >= self.data.len() {
            0
        } else {
            self.data[i].code
        }
    }
    
    pub fn parsed_name(&self, i: usize) -> &[u8] {
        if i >= self.data.len() {
            &[]
        } else if let Some(ref name) = self.data[i].parsed_name {
            name
        } else {
            &[]
        }
    }
    
    pub fn argument(&self, i: usize) -> &[u8] {
        if i >= self.data.len() {
            &[]
        } else if let Some(ref arg) = self.data[i].argument {
            arg
        } else {
            &[]
        }
    }
}

fn push_back_record(parser: &mut ArgParser, code: i32, long_name: Option<&str>) -> bool {
    let mut record = ApRecord {
        code,
        parsed_name: None,
        argument: None,
    };
    
    if let Some(name) = long_name {
        let mut name_bytes = Vec::with_capacity(name.len() + 2 + 1);
        name_bytes.push(b'-');
        name_bytes.push(b'-');
        name_bytes.extend_from_slice(name.as_bytes());
        record.parsed_name = Some(name_bytes);
    } else {
        let mut name_bytes = vec![b'-', code as u8];
        record.parsed_name = Some(name_bytes);
    }
    
    parser.data.push(record);
    true
}

fn push_back_argument(parser: &mut ArgParser, argument: &[u8]) -> bool {
    let mut record = ApRecord {
        code: 0,
        parsed_name: None,
        argument: None,
    };
    
    let mut arg_bytes = Vec::with_capacity(argument.len() + 1);
    arg_bytes.extend_from_slice(argument);
    record.argument = Some(arg_bytes);
    
    parser.data.push(record);
    true
}

fn set_argument(parser: &mut ArgParser, argument: &[u8]) -> bool {
    if let Some(record) = parser.data.last_mut() {
        let mut arg_bytes = Vec::with_capacity(argument.len() + 1);
        arg_bytes.extend_from_slice(argument);
        record.argument = Some(arg_bytes);
        true
    } else {
        false
    }
}

fn parse_long_option(parser: &mut ArgParser, opt: &[u8], arg: Option<&[u8]>, options: &[ApOption], argindp: &mut usize) -> bool {
    let mut len = 0;
    while len + 2 < opt.len() && opt[len + 2] != b'=' {
        len += 1;
    }
    
    let mut index = -1;
    let mut exact = false;
    let mut ambig = false;
    
    // Test all long options for either exact match or abbreviated matches.
    for (i, option) in options.iter().enumerate() {
        if let Some(name) = option.long_name {
            if opt.len() >= len + 2 && name.len() >= len {
                let opt_name = &opt[2..2 + len];
                if opt_name == &name.as_bytes()[..len] {
                    // Exact match found
                    if name.len() == len {
                        index = i as i32;
                        exact = true;
                        break;
                    } else if index < 0 {
                        // First nonexact match found
                        index = i as i32;
                    } else if options[index as usize].code != option.code ||
                              options[index as usize].has_arg != option.has_arg {
                        // Second or later nonexact match found
                        ambig = true;
                    }
                }
            }
        }
    }
    
    if ambig && !exact {
        let error_msg = format!("option '{}' is ambiguous", String::from_utf8_lossy(opt));
        parser.error = Some(error_msg.into_bytes().to_vec());
        return false;
    }
    
    if index < 0 {
        // nothing found
        let error_msg = format!("unrecognized option '{}'", String::from_utf8_lossy(opt));
        parser.error = Some(error_msg.into_bytes().to_vec());
        return false;
    }
    
    let index = index as usize;
    *argindp += 1;
    
    if !push_back_record(parser, options[index].code, options[index].long_name) {
        return false;
    }
    
    if opt.len() > len + 2 {
        // '--<long_option>=<argument>' syntax
        if options[index].has_arg == HasArg::No {
            let error_msg = format!("option '--{}' doesn't allow an argument", options[index].long_name.unwrap_or(""));
            parser.error = Some(error_msg.into_bytes().to_vec());
            return false;
        }
        if options[index].has_arg == HasArg::Yes && len + 3 >= opt.len() {
            let error_msg = format!("option '--{}' requires an argument", options[index].long_name.unwrap_or(""));
            parser.error = Some(error_msg.into_bytes().to_vec());
            return false;
        }
        return set_argument(parser, &opt[len + 3..]);
    }
    
    if options[index].has_arg == HasArg::Yes || options[index].has_arg == HasArg::YesMe {
        if arg.is_none() || (options[index].has_arg == HasArg::Yes && arg.unwrap().is_empty()) {
            let error_msg = format!("option '--{}' requires an argument", options[index].long_name.unwrap_or(""));
            parser.error = Some(error_msg.into_bytes().to_vec());
            return false;
        }
        *argindp += 1;
        return set_argument(parser, arg.unwrap());
    }
    
    true
}

fn parse_short_option(parser: &mut ArgParser, opt: &[u8], arg: Option<&[u8]>, options: &[ApOption], argindp: &mut usize) -> bool {
    let mut cind = 1; // character index in opt
    
    while cind > 0 && cind < opt.len() {
        let c = opt[cind];
        let mut index = -1;
        let mut found = false;
        
        for (i, option) in options.iter().enumerate() {
            if option.code == c as i32 {
                index = i as i32;
                found = true;
                break;
            }
        }
        
        if !found {
            let error_msg = format!("invalid option -- '{}'", c as char);
            parser.error = Some(error_msg.into_bytes().to_vec());
            return false;
        }
        
        let index = index as usize;
        
        if !push_back_record(parser, c as i32, None) {
            return false;
        }
        
        if cind + 1 >= opt.len() {
            *argindp += 1;
            cind = 0; // opt finished
        } else {
            cind += 1;
        }
        
        if options[index].has_arg != HasArg::No && cind > 0 && cind < opt.len() && opt[cind] != 0 {
            // argument follows in same option
            if !set_argument(parser, &opt[cind..]) {
                return false;
            }
            *argindp += 1;
            cind = 0;
        } else if options[index].has_arg == HasArg::Yes || options[index].has_arg == HasArg::YesMe {
            if arg.is_none() || (options[index].has_arg == HasArg::Yes && (arg.unwrap().is_empty() || arg.unwrap()[0] == 0)) {
                let error_msg = format!("option requires an argument -- '{}'", c as char);
                parser.error = Some(error_msg.into_bytes().to_vec());
                return false;
            }
            *argindp += 1;
            cind = 0;
            if !set_argument(parser, arg.unwrap()) {
                return false;
            }
        }
    }
    
    true
}
