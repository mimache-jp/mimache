#!/usr/bin/env bash
# 点検の結果と件数を、渡された公開鍵（REPORT_KEY：PEM を base64 にしたもの）で暗号化してログに出す。
# 公開リポジトリのログは誰でも見られるので、平文では出さない。読めるのは秘密鍵を持つ人だけ
set -eu
d=$(mktemp -d)
echo "$REPORT_KEY" | base64 -d > "$d/pub.pem"
jq -n --slurpfile p "${PREFLIGHT_OUT:-preflight.json}" --slurpfile a "${AUDIT_OUT:-launch-audit.json}" '{preflight: $p[0], audit: ($a[0] // null)}' > "$d/r.json" 2>/dev/null \
  || jq -n --slurpfile p "${PREFLIGHT_OUT:-preflight.json}" '{preflight: $p[0], audit: null}' > "$d/r.json"
openssl rand -hex 32 > "$d/k"
openssl enc -aes-256-cbc -pbkdf2 -salt -in "$d/r.json" -pass "file:$d/k" | base64 -w0 > "$d/body"
openssl pkeyutl -encrypt -pubin -inkey "$d/pub.pem" -pkeyopt rsa_padding_mode:oaep -in "$d/k" | base64 -w0 > "$d/key"
echo "SEALED-KEY $(cat "$d/key")"
echo "SEALED-BODY $(cat "$d/body")"
rm -rf "$d"
