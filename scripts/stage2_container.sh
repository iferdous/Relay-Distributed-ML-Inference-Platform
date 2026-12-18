#!/usr/bin/env bash
set -euo pipefail

image="${RELAY_WORKER_IMAGE:-relay-worker:stage2}"
bundle="$(cd "${RELAY_MODEL_DIR:-.relay/models/sentiment-v1}" && pwd -P)"
profile_requests="${RELAY_PROFILE_REQUESTS:-0}"
profile_dir="${RELAY_PROFILE_DIR:-.relay/stage2-profile}"
mkdir -p "$profile_dir"
corrupt="$(mktemp "$profile_dir/.invalid-config.XXXXXX")"
good_id=""
failed_id=""

cleanup() {
    if [[ -n "$good_id" ]]; then docker rm -f "$good_id" >/dev/null || true; fi
    if [[ -n "$failed_id" ]]; then docker rm -f "$failed_id" >/dev/null || true; fi
    rm -f "$corrupt"
}
trap cleanup EXIT

options=(--cpus 2 --memory 1536m --pids-limit 128 --read-only
    --cap-drop ALL --security-opt no-new-privileges
    --mount "type=bind,src=$bundle,dst=/model,readonly" -p 127.0.0.1::8081)

good_id="$(docker run -d "${options[@]}" "$image")"
good_host="$(docker port "$good_id" 8081/tcp)"
docker exec "$good_id" python -c 'import os; assert os.getuid() == 10001; print("Worker UID:", os.getuid())'
python3 scripts/stage2_probe.py "http://$good_host" --ready-only > "$profile_dir/ready.json"
docker exec "$good_id" cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/cpu.stat > "$profile_dir/resources-ready.txt"
python3 scripts/stage2_probe.py "http://$good_host" --profile-requests "$profile_requests" | tee "$profile_dir/worker.json"
docker logs "$good_id" > "$profile_dir/startup.log" 2>&1
docker image inspect --format '{{.Id}} {{.Os}}/{{.Architecture}}' "$image" > "$profile_dir/image.txt"
docker inspect --format '{{json .HostConfig.NanoCpus}} {{json .HostConfig.Memory}}' "$good_id" > "$profile_dir/limits.txt"
docker exec "$good_id" cat /sys/fs/cgroup/memory.peak /sys/fs/cgroup/cpu.stat > "$profile_dir/resources.txt"
docker stop --time 10 "$good_id" >/dev/null
docker logs "$good_id" > "$profile_dir/startup.log" 2>&1
grep '^draining ' "$profile_dir/startup.log"

python3 - "$bundle/config.json" "$corrupt" <<'PY'
from pathlib import Path
import sys

source, target = map(Path, sys.argv[1:])
content = source.read_bytes()
target.write_bytes(bytes((content[0] ^ 1,)) + content[1:])
target.chmod(0o644)
PY
corrupt_path="$(cd "$(dirname "$corrupt")" && pwd -P)/$(basename "$corrupt")"
failed_id="$(docker run -d "${options[@]}" --mount "type=bind,src=$corrupt_path,dst=/model/config.json,readonly" "$image")"
failed_host="$(docker port "$failed_id" 8081/tcp)"
python3 scripts/stage2_probe.py "http://$failed_host" --expect-failed | tee "$profile_dir/corrupt.json"
docker logs "$failed_id" > "$profile_dir/corrupt.log" 2>&1
grep 'SHA-256 mismatch for config.json' "$profile_dir/corrupt.log"
