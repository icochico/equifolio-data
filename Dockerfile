FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PYTHONPATH=/app

# Copy the project (src must be present so setuptools finds the package) and
# install. A BuildKit pip cache keeps rebuilds fast without ordering tricks.
COPY pyproject.toml ./
COPY src ./src
COPY metrics ./metrics
RUN --mount=type=cache,target=/root/.cache/pip \
    pip install --upgrade pip && pip install .

# Run as non-root; the data lake lives at /app/data (bind-mounted in compose).
RUN useradd -m app && mkdir -p /app/data && chown -R app /app
USER app

# api/scheduler/migrate override this; default is a readiness no-op.
CMD ["python", "-c", "print('findata image ready')"]
