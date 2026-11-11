
FROM python:3.14

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

WORKDIR /code

COPY pyproject.toml uv.lock /code/

RUN uv sync --locked --no-install-project

ENV PYTHONPATH=/code/src
ENV PATH="/code/.venv/bin:$PATH"

COPY ./src /code/src
COPY alembic.ini /code/alembic.ini
COPY migrations /code/migrations

CMD ["fastapi", "run", "src/main.py", "--port", "80"]
