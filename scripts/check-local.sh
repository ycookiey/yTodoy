#!/usr/bin/env bash
# 動いているwrangler devのWorkerに要求を送り、応答を確かめる。
#
#   npm run dev                     # 別の端末で
#   scripts/check-local.sh [WorkerのURL。既定はhttp://localhost:8791]
#
# 2つの見本のプロジェクトをpublish.sh --localでアップロードしてから確かめ、最後に片方だけをアップロードし直して、
# そのプロジェクトだけが変わることを確かめる。失敗が1つでもあれば終了コードは1。
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd)
B=${1:-http://localhost:8791}
curl -s -o /dev/null "$B/robots.txt" || { echo "${B}に応答がない(先にnpm run devを動かす)" >&2; exit 2; }

WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
mkdir -p "$WORK/home" "$WORK/site-a/sub" "$WORK/site-b"
printf '<!doctype html><title>A</title><p>project A v1</p>\n' >"$WORK/site-a/index.html"
printf 'body{color:red}\n' >"$WORK/site-a/sub/style.css"
printf 'hello\n' >"$WORK/site-a/sub/日本語 file.txt"
printf '<!doctype html><title>B</title><p>project B v1</p>\n' >"$WORK/site-b/index.html"
# HOMEを一時フォルダにして、本物の~/.configに秘密のパスを作らない。
publish() { HOME="$WORK/home" "$HERE/publish.sh" --local "$@" >/dev/null || { echo "公開に失敗した: $*" >&2; exit 2; }; }
publish check-a "$WORK/site-a"
publish check-b "$WORK/site-b"
SA=$(head -n1 "$WORK/home/.config/ytodoy/check-a" | tr -d '[:space:]')
SB=$(head -n1 "$WORK/home/.config/ytodoy/check-b" | tr -d '[:space:]')
: "${SA:?}" "${SB:?}"
pass=0 fail=0
ok() { pass=$((pass + 1)); echo "成功: $*"; }
ng() { fail=$((fail + 1)); echo "失敗: $*"; }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
hdrs() { curl -s -D - -o /dev/null "$@" | tr -d '\r'; }
expect() { local want=$1 name=$2; shift 2; local got; got=$(status "$@"); [ "$got" = "$want" ] && ok "$name ($got)" || ng "$name: ${want}のはずが${got}"; }
has_sec_headers() {
  local name=$1; shift
  local h; h=$(hdrs "$@")
  for want in 'x-robots-tag: noindex, nofollow' 'referrer-policy: no-referrer' 'x-content-type-options: nosniff' 'cache-control: no-cache'; do
    printf '%s\n' "$h" | tr 'A-Z' 'a-z' | grep -qF -- "$want" || { ng "$name: '$want'がない"; return; }
  done
  ok "$name: 共通のヘッダー"
}

# ページ
body=$(curl -s "$B/$SA/"); [[ $body == *"project A v1"* ]] && ok "Aのページ" || ng "Aのページ: $body"
body=$(curl -s "$B/$SB/"); [[ $body == *"project B v1"* ]] && ok "Bのページ" || ng "Bのページ: $body"
body=$(curl -s "$B/$SA/index.html"); [[ $body == *"project A v1"* ]] && ok "Aの/index.html" || ng "Aの/index.html"
ct=$(hdrs "$B/$SA/sub/style.css" | grep -i '^content-type:'); [[ $ct == *"text/css"* ]] && ok "cssの種類: $ct" || ng "cssの種類: $ct"
body=$(curl -s "$B/$SA/sub/%E6%97%A5%E6%9C%AC%E8%AA%9E%20file.txt"); [ "$body" = hello ] && ok "日本語のファイル名" || ng "日本語のファイル名: $body"
ct=$(hdrs "$B/$SA/" | grep -i '^content-type:'); [[ $ct == *"text/html; charset=utf-8"* ]] && ok "htmlの種類: $ct" || ng "htmlの種類: $ct"

# 404と、ほかのプロジェクトへの抜け道
expect 404 "/" "$B/"
expect 404 "無い秘密のパス" "$B/000000000000000000000000/"
expect 404 "16進数でない秘密のパス" "$B/zzzzzzzzzzzzzzzzzzzzzzzz/"
expect 404 "無いファイル" "$B/$SA/nope.html"
expect 404 "Bの秘密のパスでAのファイル" "$B/$SB/sub/style.css"
# 「.」「..」(「%2e%2e」も)は、Workerが受け取る前にURLとして解決されるので、ふつうのURLと同じ検査になる。
expect 404 "../" --path-as-is "$B/$SA/../"
expect 404 "../../etc/passwd" --path-as-is "$B/$SA/../../etc/passwd"
expect 404 "%2e%2e" --path-as-is "$B/$SA/%2e%2e/"
expect 404 ".%2e" --path-as-is "$B/$SA/.%2e/x"
a_via_b=$(curl -s --path-as-is "$B/$SA/../$SB/"); b=$(curl -s "$B/$SB/")
[ "$a_via_b" = "$b" ] && ok "/<A>/../<B>/は/<B>/と同じ" || ng "/<A>/../<B>/が/<B>/と違う"
expect 200 "/<A>/sub/../index.htmlはAの中" --path-as-is "$B/$SA/sub/../index.html"
expect 404 "%2Fで書いた/" --path-as-is "$B/$SA/sub%2Fstyle.css"
expect 404 "%5Cで書いた\\" --path-as-is "$B/$SA/sub%5Cstyle.css"
expect 404 "壊れた%" --path-as-is "$B/$SA/%E0%A4%A"
expect 404 "//" --path-as-is "$B/$SA//index.html"
expect 404 "index.htmlの無いフォルダ" "$B/$SA/sub/"
has_sec_headers "404" "$B/"

# 末尾の/への転送
h=$(hdrs "$B/$SA")
[[ $h == *" 301"* && $(printf '%s' "$h" | grep -i '^location:') == *"/$SA/"* ]] && ok "転送: $(printf '%s' "$h" | grep -i '^location:')" || ng "転送: $h"
has_sec_headers "301" "$B/$SA"

# ページのヘッダー
has_sec_headers "Aのページ" "$B/$SA/"
has_sec_headers "Bのページ" "$B/$SB/"

# ETagと304
ea=$(hdrs "$B/$SA/" | grep -i '^etag:' | cut -d' ' -f2-); eb=$(hdrs "$B/$SB/" | grep -i '^etag:' | cut -d' ' -f2-)
[ -n "$ea" ] && ok "AのETag: $ea" || ng "AのETagがない"
expect 304 "If-None-MatchにAのETag" -H "If-None-Match: $ea" "$B/$SA/"
expect 304 "If-None-MatchにW/付きと一覧" -H "If-None-Match: \"x\", W/$ea" "$B/$SA/"
expect 200 "If-None-Matchに別のETag" -H 'If-None-Match: "nope"' "$B/$SA/"
has_sec_headers "304" -H "If-None-Match: $ea" "$B/$SA/"
h=$(hdrs -H "If-None-Match: $ea" "$B/$SA/"); [[ $(printf '%s' "$h" | grep -i '^etag:') == *"$ea"* ]] && ok "304にETagが付く" || ng "304のETag: $h"

# HEAD
# macOSのwc -cは数の前に空白を付けるので、trで消してから比べる。
h=$(curl -s -I "$B/$SA/" | tr -d '\r'); n=$(curl -s -X HEAD --max-time 5 "$B/$SA/" | wc -c | tr -d ' ')
[[ $h == *" 200"* && $n = 0 ]] && ok "HEADは200で本文なし、$(printf '%s' "$h" | grep -i '^content-length:')" || ng "HEAD: $h / 本文${n}バイト"
expect 404 "HEADの404" -I "$B/nope"

# robots.txt
body=$(curl -s "$B/robots.txt"); [ "$body" = $'User-agent: *\nDisallow: /' ] && ok "robots.txt" || ng "robots.txt: $body"
has_sec_headers "robots.txt" "$B/robots.txt"

# GETとHEAD以外
expect 405 "POST" -X POST "$B/$SA/"
expect 405 "PUT" -X PUT "$B/$SA/"
h=$(hdrs -X POST "$B/$SA/"); [[ $(printf '%s' "$h" | grep -i '^allow:') == *"GET, HEAD"* ]] && ok "405のAllow" || ng "405のAllow: $h"
has_sec_headers "405" -X POST "$B/$SA/"

# Aだけをアップロードし直す: devを止めずにAが変わり、Bは変わらない。
printf '<!doctype html><title>A</title><p>project A v2</p>\n' >"$WORK/site-a/index.html"
rm "$WORK/site-a/sub/style.css"
publish check-a "$WORK/site-a"
body=$(curl -s "$B/$SA/"); [[ $body == *"project A v2"* ]] && ok "Aのアップロードし直し" || ng "Aのアップロードし直し: $body"
ea2=$(hdrs "$B/$SA/" | grep -i '^etag:' | cut -d' ' -f2-); eb2=$(hdrs "$B/$SB/" | grep -i '^etag:' | cut -d' ' -f2-)
[ -n "$ea2" ] && [ "$ea2" != "$ea" ] && ok "AのETagが変わった" || ng "AのETag: $ea -> $ea2"
expect 200 "Aの古いETag" -H "If-None-Match: $ea" "$B/$SA/"
[ -n "$eb2" ] && [ "$eb2" = "$eb" ] && ok "BのETagは同じ" || ng "BのETag: $eb -> $eb2"
expect 304 "Bの古いETag" -H "If-None-Match: $eb" "$B/$SB/"
# publish.shはファイルを消さないので、フォルダから消したファイルも出続ける。
expect 200 "消したファイルも出る" "$B/$SA/sub/style.css"

echo "成功=$pass 失敗=$fail"
[ "$fail" -eq 0 ]
