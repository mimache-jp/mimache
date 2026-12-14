#!/usr/bin/env bash
# 点検の結果（preflight.json）と、公開の瞬間に送られるものの件数（launch-audit.json）を、ダッシュボードの「運営者への知らせ」に記録する（急ぎでないので LINE には送らない）。ログには件数を出さない
set -u
title="$1"
url=$(jq -r .worker_url config/public.json)
p="${PREFLIGHT_OUT:-preflight.json}"; a="${AUDIT_OUT:-launch-audit.json}"
if [ -f "$p" ]; then
  res=$(jq -r 'if all(.[]; .pass) then "すべて通りました（\(length)項目）" else "通らなかった点検：\n" + ([.[] | select(.pass | not) | "・\(.name)" + (if .detail != "" then "（\(.detail)）" else "" end)] | join("\n")) end' "$p")
else
  res="点検の結果がありません（途中で止まりました）"
fi
aud=""
if [ -f "$a" ]; then
  aud=$(jq -r '"\nDRY_RUN を 0 にしたとき：\n・みまもりプランの開始のお知らせ：\(.waitlist_to_send)人に1通（公開後10分以内・1回だけ）\n・送らない：公開前の事案 \(.incidents_before_launch)件、あとで送る待ち \(.outbox_queued)件\n・友だち \(.friends)人（登録済み \(.registered)人）／本番の有料 \(.paid_live)人\n・LINE の今月の通数：\(.line_used_this_month // "不明")／上限 \(.line_quota // "不明")"' "$a")
fi
msg="【みまチェ】${title}：${res}${aud}"
curl -sS -f -X POST "$url/api/notify-operator" -H "authorization: Bearer $DELIVER_TOKEN" -H "content-type: application/json" \
  --data "$(jq -n --arg t "$msg" '{text: $t, quiet: true}')" > /dev/null || echo "運営者への知らせを記録できませんでした"
