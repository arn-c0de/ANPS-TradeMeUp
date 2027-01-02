# The dependencies are installed in a stage of their own: BuildKit runs it in
# parallel with the system packages, and code changes never touch either.
FROM python:3.11-slim AS dependencies

COPY --from=ghcr.io/astral-sh/uv:0.14.0 /uv /usr/local/bin/uv

# The lockfile pins every transitive dependency with its hash. Regenerate it
# after editing requirements-docker.txt; the command is at the top of that file.
# The lockfile is complete except for the GPU library it leaves out on purpose,
# hence --no-deps. Downloads stay in a cache mount, which also survives
# --no-cache builds. setuptools is not needed at runtime.
COPY requirements-docker.lock /tmp/
RUN --mount=type=cache,target=/root/.cache/uv \
    export UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never \
    && uv venv --python /usr/local/bin/python3 /opt/venv \
    && uv pip install --python /opt/venv/bin/python --no-deps --require-hashes \
        --compile-bytecode -r /tmp/requirements-docker.lock \
    && uv pip uninstall --python /opt/venv/bin/python setuptools


FROM python:3.11-slim

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PATH=/opt/venv/bin:$PATH

WORKDIR /app

# Every dependency ships as a wheel or is pure Python, so the image carries the
# runtime libraries only and no compiler. The packaging tools of the base image
# are not needed at runtime.
RUN export DEBIAN_FRONTEND=noninteractive \
    && apt-get update \
    && apt-get upgrade -y \
    && apt-get install -y --no-install-recommends curl libgomp1 libpq5 \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/local/bin/python3 -m pip uninstall -y --root-user-action=ignore setuptools wheel pip

COPY --from=dependencies /opt/venv /opt/venv

# Run as an unprivileged user. logs/ and models/ are bind-mounted from the host,
# so APP_UID must match the owner of those directories or writes will fail.
# Override with: docker compose build --build-arg APP_UID=$(id -u)
ARG APP_UID=1000
ARG APP_GID=1000
RUN groupadd --gid "${APP_GID}" trademeup \
    && useradd --create-home --uid "${APP_UID}" --gid "${APP_GID}" trademeup \
    && mkdir -p /app/logs /app/models \
    && chown -R trademeup:trademeup /app

# Code comes last, ordered by how often it changes. Setting the owner here
# avoids a chown layer that would store every file twice.
COPY --chown=${APP_UID}:${APP_GID} alembic.ini ./
COPY --chown=${APP_UID}:${APP_GID} config/ config/
COPY --chown=${APP_UID}:${APP_GID} migrations/ migrations/
COPY --chown=${APP_UID}:${APP_GID} scripts/ scripts/
COPY --chown=${APP_UID}:${APP_GID} --chmod=755 scripts/docker/entrypoint.sh scripts/docker/
COPY --chown=${APP_UID}:${APP_GID} tests/ tests/
COPY --chown=${APP_UID}:${APP_GID} src/ src/
USER trademeup

EXPOSE 8000 8050

CMD ["/app/scripts/docker/entrypoint.sh", "api"]
