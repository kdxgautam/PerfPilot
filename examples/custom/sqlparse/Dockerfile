# Operator-built image for sqlparse 0.6.1 (M16 validation).
# PerfPilot never builds or pulls this image. Build it yourself from this directory:
#
#   docker build -t perfpilot-custom/sqlparse:0.6.1 examples/custom/sqlparse
#   docker image inspect perfpilot-custom/sqlparse:0.6.1 --format '{{.Id}}'
#
# then copy the printed sha256 ID into image.id in perfpilot.toml.
#
# The source comes from the pinned upstream commit tarball, checked against its SHA-256, and is
# committed as a single baseline commit. No upstream Git history enters the image.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG REVISION=09dbe1eec31ed1b3cd05366748865f11ba427d32
ARG ARCHIVE_SHA256=79939c629412a69f7328d09486b5cf7c7180fb91a22367dc9f7ba09c0c25b02d

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pytest==8.4.1

WORKDIR /workspace/repo
RUN curl -fsSL -o /tmp/source.tar.gz \
        "https://github.com/andialbrecht/sqlparse/archive/${REVISION}.tar.gz" \
    && echo "${ARCHIVE_SHA256}  /tmp/source.tar.gz" | sha256sum -c - \
    && tar xzf /tmp/source.tar.gz --strip-components=1 -C /workspace/repo \
    && rm /tmp/source.tar.gz \
    && git init -q \
    && git -c user.name=PerfPilot -c user.email=perfpilot@example.invalid add . \
    && git -c user.name=PerfPilot -c user.email=perfpilot@example.invalid \
        commit -qm "sqlparse ${REVISION} baseline"
