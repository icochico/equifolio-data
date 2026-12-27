# syntax=docker/dockerfile:1.7

# iex-hist-bars: streams IEX's daily TOPS file (~10 GB) into daily bars.
# Rust because the file is over a billion messages; see tools/iex-hist.
FROM rust:1.100-slim AS iex-hist
WORKDIR /build
COPY tools/iex-hist ./
RUN cargo build --release --locked && strip target/release/iex-hist-bars

FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app PIP_DISABLE_PIP_VERSION_CHECK=1

# Patched OS packages; the slim base lags Debian's security updates. Tesseract
# reads the President's trade reports, which are published as scans.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends tesseract-ocr && rm -rf /var/lib/apt/lists/*

# Dependencies from the hashed lock first, so every build installs exactly the
# set that was tested and audited — an unpinned `pip install .` once moved the
# running scheduler to a new polars major without anyone choosing to. Kept as
# its own layer so code changes do not reinstall them.
# Regenerate with: uv pip compile pyproject.toml --universal --generate-hashes -o requirements.lock
COPY requirements.lock ./
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --require-hashes -r requirements.lock

# The project itself, without letting pip resolve anything further.
COPY pyproject.toml ./
COPY src ./src
COPY metrics ./metrics
RUN pip install --no-deps .
COPY --from=iex-hist /build/target/release/iex-hist-bars /usr/local/bin/iex-hist-bars

# Run as non-root; the data lake lives at /app/data (bind-mounted in compose).
RUN useradd -m app && mkdir -p /app/data && chown -R app /app
USER app

# api/scheduler/migrate override this; default is a readiness no-op.
CMD ["python", "-c", "print('findata image ready')"]
