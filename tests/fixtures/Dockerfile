FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*
WORKDIR /testbed
COPY repo/ /testbed/
RUN git init -q && git -c user.name=Fixture -c user.email=fixture@example.invalid add . && git -c user.name=Fixture -c user.email=fixture@example.invalid commit -qm baseline
RUN ln -s /etc /testbed/src/escape && printf 'fixture evaluation resource\n' > /tmp/patch.diff && printf 'fixture evaluation script\n' > /perf.sh
