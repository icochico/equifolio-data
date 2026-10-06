# syntax=docker/dockerfile:1.7
FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app PIP_DISABLE_PIP_VERSION_CHECK=1

# Patched OS packages; the slim base lags Debian's security updates.
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*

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

# Run as non-root; the data lake lives at /app/data (bind-mounted in compose).
RUN useradd -m app && mkdir -p /app/data && chown -R app /app
USER app

# api/scheduler/migrate override this; default is a readiness no-op.
CMD ["python", "-c", "print('findata image ready')"]
