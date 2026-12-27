#!/bin/sh
# Checks the running demo stack through nginx, the way a browser uses it. Start it first:
#   docker compose --env-file tests/demo.env up -d --build --wait
# For another way of running it, set WEB_PORT, and API_EXEC to a command that runs others in the API's
# container.
set -eu
web=http://127.0.0.1:${WEB_PORT:-8088}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

fail() { echo "FAILED: $1" >&2; exit 1; }
request() { curl --silent --show-error --fail-with-body --max-time 60 "$@"; }
upload() { request -X POST -T "$1" "$web/api/files?name=$2" | sed 's/.*"id":"\([0-9a-f]*\)".*/\1/'; }

request "$web/" | grep -q '<div id="root">' || fail "the web interface is not served"
request "$web/api/health" | grep -q '"status":"ok"' || fail "the API is not healthy"

head -c 7000000 /dev/urandom > "$work/file"
id=$(upload "$work/file" "file.bin&replicas=2&encrypt=true")
request -o "$work/copy" "$web/api/files/$id/download"
cmp "$work/file" "$work/copy" || fail "the download differs from the upload"
request -r 3000000-3000999 -o "$work/part" "$web/api/files/$id/view"
tail -c +3000001 "$work/file" | head -c 1000 | cmp - "$work/part" || fail "wrong range"

${API_EXEC:-docker compose --env-file tests/demo.env exec -T api} ffmpeg -v error -f lavfi \
    -i testsrc=duration=2 -movflags frag_keyframe+empty_moov -f mp4 pipe:1 > "$work/video.mp4"
video=$(upload "$work/video.mp4" "video.mp4&replicas=1")
request -o "$work/thumb" "$web/api/files/$video/thumb"
head -c 12 "$work/thumb" | grep -q WEBP || fail "the video has no preview"

for file in "$id" "$video"; do request -X DELETE "$web/api/files/$file"; done
echo "The stack works."
