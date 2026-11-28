# ed-rs: build GNU ed, record golden files, check implementations, fuzz.
# Run `make help` for targets. Inside Docker: `make docker-dev` then the same targets.

ED_VERSION := 1.22
ED_SHA256  := 7eb22c30a99dcdb50a8630ef7ff3e4642491ac4f8cd1aa9f3182264df4f4ad08
ED_SRC     := third_party/ed-$(ED_VERSION)
PY         ?= $(if $(wildcard .venv/bin/python),.venv/bin/python,python3)
C_ED       := build/c-plain/ed
COV_ED     := build/c-cov/ed
RS_ED      := rust/ed-rs/target/release/ed
C2RUST_ED  := baseline/c2rust/target/release/ed
FUZZ_N     ?= 10000
FUZZ_SEED  ?= 1
JOBS       ?= 8

.PHONY: help fetch c golden check-c coverage rs check-rs fuzz-rs c2rust check-c2rust fuzz-c2rust eval manual-pty test clean docker-dev

help:
	@echo "fetch        download and verify GNU ed $(ED_VERSION) source"
	@echo "c            build the C ed (plain and gcov builds)"
	@echo "golden       record golden files from the C ed (FR2)"
	@echo "check-c      check the C ed against golden (sanity)"
	@echo "coverage     line coverage of the C code by all cases"
	@echo "rs           build ed-rs (rust/ed-rs)"
	@echo "check-rs     check ed-rs against golden"
	@echo "fuzz-rs      $(FUZZ_N) random scripts, C ed vs ed-rs (FR4)"
	@echo "c2rust       build the C2Rust baseline (needs the c2rust Docker image)"
	@echo "eval         all metrics into eval/results.json (FR5)"
	@echo "test         pytest (ED_BIN=... to choose implementation)"

$(ED_SRC)/main.c:
	mkdir -p third_party
	cd third_party && curl -sSLO https://ftp.gnu.org/gnu/ed/ed-$(ED_VERSION).tar.lz
	echo "$(ED_SHA256)  third_party/ed-$(ED_VERSION).tar.lz" | sha256sum -c -
	cd third_party && tar --lzip -xf ed-$(ED_VERSION).tar.lz
fetch: $(ED_SRC)/main.c

$(C_ED): $(ED_SRC)/main.c
	mkdir -p build/c-plain && cd build/c-plain && ../../$(ED_SRC)/configure >/dev/null && $(MAKE) -s
$(COV_ED): $(ED_SRC)/main.c
	mkdir -p build/c-cov && cd build/c-cov && ../../$(ED_SRC)/configure CFLAGS="-O0 -g --coverage" LDFLAGS="--coverage" >/dev/null && $(MAKE) -s
c: $(C_ED) $(COV_ED)

golden: $(C_ED)
	$(PY) -m harness record --ed $(C_ED) -j $(JOBS)

check-c: $(C_ED)
	$(PY) -m harness check --ed $(C_ED) -q -j $(JOBS)

coverage: $(COV_ED)
	rm -f build/c-cov/*.gcda
	$(PY) -m harness check --ed $(COV_ED) -q -j 1
	mkdir -p eval
	cd build/c-cov && ../../$(PY) -m gcovr -r ../../$(ED_SRC) . --txt --json-summary ../../eval/coverage.json | tail -13

rs:
	cd rust/ed-rs && cargo build --release --offline

check-rs: rs
	$(PY) -m harness check --ed $(RS_ED) -j $(JOBS)

fuzz-rs: rs $(C_ED)
	$(PY) -m harness.fuzz --a $(C_ED) --b $(RS_ED) -n $(FUZZ_N) --seed $(FUZZ_SEED) -j $(JOBS) --out findings/ed-rs

c2rust:
	./baseline/c2rust/build.sh

check-c2rust:
	$(PY) -m harness check --ed $(C2RUST_ED) -q -j $(JOBS)

fuzz-c2rust: $(C_ED)
	$(PY) -m harness.fuzz --a $(C_ED) --b $(C2RUST_ED) -n $(FUZZ_N) --seed $(FUZZ_SEED) -j $(JOBS) --out findings/c2rust

eval:
	$(PY) -m eval.metrics

manual-pty:
	$(PY) -m pytest tests/test_interactive.py -v

test:
	$(PY) -m pytest -n $(JOBS)

docker-dev:
	docker build -f docker/Dockerfile --target dev -t ed-rs-dev .
	docker run --rm -it --network none -v "$$PWD":/work:z -w /work ed-rs-dev bash

clean:
	rm -rf build findings
