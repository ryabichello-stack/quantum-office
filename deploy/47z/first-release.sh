#!/bin/bash
# Run from a fresh release directory with git archive extracted.
set -euo pipefail
exec 9<>/opt/delno/release/.codex-release.lock
flock -n 9
mux=/etc/nginx/stream.d/sni-mux-443.conf
prefix=/etc/nginx/sites-enabled/zz-47z.ru
[[ ! -e $prefix-http.conf && ! -e $prefix-https.conf && ! -e /var/www/47z.ru ]]
[[ ! -e mux.before && -f site-47z/index.html ]]
[[ $(dig +short 47z.ru A) == 161.104.89.123 ]]
! grep -Eq '^[[:space:]]*47z[.]ru[[:space:]]' "$mux" || exit 1
cp -p "$mux" mux.before
install -m700 deploy/47z/rollback.sh rollback.sh
sed '/^map \$ssl_preread_server_name \$dlno_backend {/a\    47z.ru               127.0.0.1:14447;
' mux.before > mux.after
grep -q '47z.ru .*14447;' mux.after
install -d -m755 /var/www/47z-acme
trap 'bash rollback.sh locked' ERR
install -m644 deploy/47z/http.conf "$prefix-http.conf"
nginx -t
systemctl reload nginx
certbot certonly --non-interactive --webroot -w /var/www/47z-acme --cert-name 47z.ru -d 47z.ru --keep-until-expiring --deploy-hook 'systemctl reload nginx'
cp -r site-47z /var/www/47z.ru
install -m644 deploy/47z/https.conf "$prefix-https.conf"
cat mux.after > "$mux"
nginx -t
systemctl reload nginx
sleep 2
curl -fsS https://47z.ru/ | cmp - site-47z/index.html
curl -fsS https://47z.ru/fonts/manrope-cyrillic-wght-normal.woff2 | cmp - site-47z/fonts/manrope-cyrillic-wght-normal.woff2
test "$(curl -sS -o /dev/null -w '%{redirect_url}' http://47z.ru/)" = https://47z.ru/
trap - ERR
echo '47z.ru smoke OK'
