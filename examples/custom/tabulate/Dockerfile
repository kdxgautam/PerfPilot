# Operator-built image for python-tabulate v0.10.0 (M15 example).
# PerfPilot never builds or pulls this image. Build it yourself from this directory:
#
#   docker build -t perfpilot-custom/tabulate:0.10.0 examples/custom/tabulate
#   docker image inspect perfpilot-custom/tabulate:0.10.0 --format '{{.Id}}'
#
# then copy the printed sha256 ID into image.id in perfpilot.toml.
#
# The source comes from the pinned upstream commit tarball, checked against its SHA-256, and is
# committed as a single baseline commit. No upstream Git history enters the image.
FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016

ARG REVISION=3b4cd509820e4c45cd2aaba833aa585ea6308b94
ARG ARCHIVE_SHA256=dca7172ee22804e8cd1ebd12d39cf07ac9a023c9a3c22cb670f25e395e4bdd6f

RUN apt-get update \
    && apt-get install -y --no-install-recommends git curl ca-certificates \
    && rm -rf /var/lib/apt/lists/*
RUN pip install --no-cache-dir pytest==8.4.1 wcwidth==0.2.13

WORKDIR /workspace/repo
RUN curl -fsSL -o /tmp/source.tar.gz \
        "https://github.com/astanin/python-tabulate/archive/${REVISION}.tar.gz" \
    && echo "${ARCHIVE_SHA256}  /tmp/source.tar.gz" | sha256sum -c - \
    && tar xzf /tmp/source.tar.gz --strip-components=1 -C /workspace/repo \
    && rm /tmp/source.tar.gz \
    && git init -q \
    && git -c user.name=PerfPilot -c user.email=perfpilot@example.invalid add . \
    && git -c user.name=PerfPilot -c user.email=perfpilot@example.invalid \
        commit -qm "python-tabulate ${REVISION} baseline"
