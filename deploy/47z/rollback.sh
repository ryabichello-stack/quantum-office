#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ${1:-} != locked ]]; then
    exec 9<>/opt/delno/release/.codex-release.lock
    flock -n 9
fi
mux=/etc/nginx/stream.d/sni-mux-443.conf
if [[ -f mux.after ]] && cmp -s mux.after "$mux"; then
    cp -p mux.before "$mux"
elif ! cmp -s mux.before "$mux"; then
    echo 'Shared routing changed, review before rollback' >&2
    exit 1
fi
for type in http https; do
    file=/etc/nginx/sites-enabled/zz-47z.ru-$type.conf
    if cmp -s "$file" "deploy/47z/$type.conf"; then mv "$file" "$type.disabled"; fi
done
nginx -t && systemctl reload nginx
