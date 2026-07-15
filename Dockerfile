FROM python:3.12-slim

WORKDIR /app
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1

COPY pyproject.toml ./
RUN pip install --upgrade pip && pip install .

COPY src ./src
COPY metrics ./metrics

# api service overrides command; default is a no-op shell.
CMD ["python", "-c", "print('findata image ready')"]
