#!/bin/bash
# Run in a new private release directory containing the merged site and deploy/47z.
set -euo pipefail
exec 9<>/opt/delno/release/.codex-release.lock
flock -w 1200 9
live=/var/www/47z.ru/index.html
test ! -e index.before
cmp site-47z/fonts/manrope-cyrillic-wght-normal.woff2 /var/www/47z.ru/fonts/manrope-cyrillic-wght-normal.woff2
cp -p "$live" index.before
cat > rollback.sh <<'ROLLBACK'
#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
if [[ ${1:-} != locked ]]; then
    exec 9<>/opt/delno/release/.codex-release.lock
    flock -n 9
fi
live=/var/www/47z.ru/index.html
cmp "$live" site-47z/index.html
install -m644 index.before "$live.next"
mv -f "$live.next" "$live"
ROLLBACK
chmod 700 rollback.sh
install -m644 site-47z/index.html "$live.next"
mv -f "$live.next" "$live"
trap 'bash rollback.sh locked' ERR
curl --max-time 20 -fsS https://47z.ru/ | cmp - site-47z/index.html
trap - ERR
echo 'HTTPS content OK'
