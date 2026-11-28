# ed-rs

COSC 3506 final project, Group 14. We translated GNU ed 1.22 from C to Rust with a local LLM, one C file at a time, and checked the Rust version (ed-rs) against the original C ed.

## What was done

1. **Characterization tests.** We recorded what the C ed does on 350 cases. 239 come from the 90 upstream tests, run the way upstream `check.sh` runs them. The other 111 are our own and cover every command and option. Each case records stdout, stderr, the exit status and every file left behind. These recordings are the golden files in `golden/`. Line coverage of the C code was measured with gcov.
2. **Translation contract.** Before any translation, we wrote the Rust interface by hand (`rust/contract/`):
   - One `Ed` struct holds all global state.
   - Lines are indices into an arena, not pointers.
   - Signal handlers set atomic flags, instead of C's `longjmp`.
   - Regular expressions use POSIX `regcomp`/`regexec` through `libc`.
   - Every function declared in `ed.h` has a stub, so each module can be compiled before the others exist.
3. **LLM pipeline** (`llm/translate.py`). A local model (qwen3-coder 30B, Q4_K_M, through Ollama) translates one C file per request.
   - **Phase 1:** compiler errors are grouped by kind and sent back to the model, with up to 6 attempts per module.
   - **Phase 1b:** functions the model left as placeholders are sent back to be completed.
   - **Phase 2:** failing golden cases, with backtraces, are sent back to the model.
   - **No-feedback baseline:** the same prompt with one attempt per file.
   - Every prompt, reply and build log was saved.
4. **Repair.** The program the pipeline produced did not pass the tests. We fixed it by hand, working from the C source and the test results:
   - Each hand edit was recorded.
   - `regex.rs` and `signal.rs` were rewritten.
   - `out.rs` was added to reproduce glibc's stdout buffering.
   - The result is `rust/ed-rs/`.
5. **Differential fuzzer** (`harness/fuzz.py`). A grammar generates random ed scripts, and each one runs on the C ed and ed-rs. Each difference is reduced to a minimal script by delta debugging.
6. **Terminal tests** (`tests/test_interactive.py`). These run both programs under a pseudo-terminal and check the prompt, Ctrl+C, hang-up and Ctrl+D.
7. **C2Rust baseline** (`baseline/c2rust/build.sh`). The C source is transpiled with C2Rust 0.22.1 in Docker, for comparison.
8. **Metrics** (`eval/metrics.py`). For each implementation, the script reports:
   - golden cases passed and fuzz differences
   - terminal tests passed
   - `unsafe` blocks and functions
   - clippy warnings, lines of code and lines changed by hand

## Layout

| Path | What |
|------|------|
| `rust/ed-rs/` | the Rust ed |
| `rust/contract/` | translation contract: shared types and per-module stubs |
| `rust/vendor/` | vendored `libc` crate, for offline builds |
| `harness/` | runner, comparator, golden recorder and checker, fuzzer |
| `tests/cases/*.toml` | our characterization cases |
| `tests/upstream/` | upstream ed testsuite |
| `tests/test_*.py` | pytest wrappers: golden check and terminal tests |
| `golden/` | recorded behaviour of the C ed, one JSON file per case |
| `llm/translate.py` | LLM translation pipeline |
| `baseline/c2rust/build.sh` | C2Rust baseline build |
| `eval/` | metrics scripts |
| `docker/Dockerfile` | pinned toolchain images (`dev`, `c2rust`) |
| `.github/workflows/ci.yml` | CI: build and test ed-rs |

## Running

```
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
make check-rs                      # build ed-rs, check it against the 350 golden files
make c                             # fetch GNU ed 1.22 (SHA-256 checked) and build it
ED_BIN=rust/ed-rs/target/release/ed .venv/bin/python -m pytest tests/test_interactive.py -o addopts=
make fuzz-rs                       # 10,000 random scripts, C ed vs ed-rs
make golden                        # re-record the golden files from the C ed
```

LLM pipeline (needs Ollama 0.12.3 and `qwen3-coder:30b`):

```
OLLAMA_HOST=127.0.0.1:11436 OLLAMA_FLASH_ATTENTION=1 OLLAMA_KV_CACHE_TYPE=q8_0 ollama serve &
.venv/bin/python -m llm.translate --run run1            # add --resume to continue a run
.venv/bin/python -m llm.translate --run nofb --no-feedback
```

## CI

On every push to `main` and every pull request, `.github/workflows/ci.yml` does the following:
- builds ed-rs with Rust 1.99.1 and runs clippy
- checks ed-rs against the 350 golden files
- builds the C ed and runs the terminal tests
- runs 2,000 differential fuzz scripts (seed 7)
