FROM python:3.13-slim

WORKDIR /app
COPY pyproject.toml README.md ./
COPY factorio_companion ./factorio_companion

RUN pip install --no-cache-dir .

CMD ["factorio-companion"]
