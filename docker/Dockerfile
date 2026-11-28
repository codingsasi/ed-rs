# Pinned toolchain for ed-rs (NFR1). Two targets:
#   docker build -f docker/Dockerfile --target dev    -t ed-rs-dev .
#   docker build -f docker/Dockerfile --target c2rust -t ed-rs-c2rust .
# The dev image builds GNU ed, runs the harness and builds ed-rs.
# The c2rust image adds LLVM/clang and C2Rust for the rule-based baseline.
# Generated code is built and run inside these containers, with no network
# (run them with --network none), per NFR2.

FROM debian:trixie-slim AS dev
ARG RUST_VERSION=1.99.1
ENV DEBIAN_FRONTEND=noninteractive LC_ALL=C.UTF-8 \
    RUSTUP_HOME=/opt/rustup CARGO_HOME=/opt/cargo PATH=/opt/cargo/bin:$PATH
RUN apt-get update && apt-get install -y --no-install-recommends \
        build-essential lzip ca-certificates curl git python3 python3-venv \
    && rm -rf /var/lib/apt/lists/*
RUN curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal \
        --default-toolchain ${RUST_VERSION} --component clippy,rustfmt
COPY requirements.txt /tmp/requirements.txt
RUN python3 -m venv /opt/venv && /opt/venv/bin/pip install -q -r /tmp/requirements.txt
ENV PATH=/opt/venv/bin:$PATH
WORKDIR /work

FROM dev AS c2rust
ARG LLVM_VERSION=19
ARG C2RUST_VERSION=0.22.1
RUN apt-get update && apt-get install -y --no-install-recommends \
        llvm-${LLVM_VERSION}-dev libclang-${LLVM_VERSION}-dev clang-${LLVM_VERSION} \
        cmake pkg-config libssl-dev bear \
    && rm -rf /var/lib/apt/lists/*
ENV LLVM_CONFIG_PATH=/usr/bin/llvm-config-${LLVM_VERSION}
RUN cargo install --locked c2rust --version ${C2RUST_VERSION}
# C2Rust's generated crate pins this nightly (rust-toolchain.toml) and needs
# c2rust-bitfields and libc. Fetch them at image build time so the baseline
# builds with --network none.
ARG C2RUST_NIGHTLY=nightly-2023-04-15
RUN rustup toolchain install ${C2RUST_NIGHTLY} --profile minimal --component rustfmt,clippy \
    && mkdir -p /tmp/prefetch/src && cd /tmp/prefetch \
    && printf '[package]\nname = "prefetch"\nversion = "0.0.0"\nedition = "2021"\n[dependencies]\nc2rust-bitfields = "0.22.1"\nlibc = "0.2"\n' > Cargo.toml \
    && echo 'fn main() {}' > src/main.rs \
    && cargo +${C2RUST_NIGHTLY} generate-lockfile && cargo +${C2RUST_NIGHTLY} build --release \
    && cp Cargo.lock /opt/c2rust-prefetch.lock && rm -rf /tmp/prefetch \
    && chmod -R a+rwX /opt/cargo /opt/rustup
