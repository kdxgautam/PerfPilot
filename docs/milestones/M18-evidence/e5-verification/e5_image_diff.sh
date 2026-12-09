#!/bin/sh
# Compare two prepared verification images: file digests of everything PerfPilot added, plus the
# repository tree. Throwaway containers, network disabled.
OLD=perfpilot-prepared:e890b66832f92328190a9b12905934c3
NEW=perfpilot-prepared:2849c7f324507325cbe9db755c1a7f49
dump() {
  docker run --rm --network none --entrypoint sh "$1" -c '
    cd / && find /opt/perfpilot /opt/perfpilot-verification -type f -print0 | sort -z | xargs -0 sha256sum
    cd /testbed && echo "HEAD $(git rev-parse HEAD)" && echo "STATUS $(git status --porcelain | wc -l)" \
      && echo "TREE $(git ls-files -s | sha256sum | cut -c1-64)" \
      && echo "FILES $(git ls-files -z | xargs -0 sha256sum | sha256sum | cut -c1-64)"'
}
dump $OLD > /tmp/m18/e5_old.txt
dump $NEW > /tmp/m18/e5_new.txt
echo "== differing lines"; diff /tmp/m18/e5_old.txt /tmp/m18/e5_new.txt
echo "== identical lines: $(comm -12 /tmp/m18/e5_old.txt /tmp/m18/e5_new.txt | wc -l) of $(wc -l < /tmp/m18/e5_new.txt)"
for img in $OLD $NEW; do
  docker run --rm --network none --entrypoint sh $img -c 'for f in $(find /opt/perfpilot /opt/perfpilot-verification -name "*.json"); do echo "-- $f"; cat $f; echo; done' > /tmp/m18/e5_json_$(echo $img | cut -c20-27).txt
done
echo "== layer history (new)"; docker history --no-trunc --format '{{.CreatedBy}}' $NEW | head -4 | cut -c1-200
echo "== base layers shared: $(docker image inspect -f '{{json .RootFS.Layers}}' $OLD | python3 -c 'import json,sys;print(len(json.load(sys.stdin)))') old, $(docker image inspect -f '{{json .RootFS.Layers}}' $NEW | python3 -c 'import json,sys;print(len(json.load(sys.stdin)))') new"
