#!/usr/bin/env bash
# 1つのプロジェクトのファイルを、Workerが読むR2のバケットにアップロードする。
#
#   ./publish.sh [--local] <プロジェクト> <フォルダ>
#
# - <フォルダ>の中の全部のファイルを、バケットの「<秘密のパス>/<フォルダの中のパス>」に置く。
#   書き込むのはこのプロジェクトのファイルだけで、Workerはデプロイし直さず、ほかのプロジェクトのファイルは変えない。
# - バケットのファイルは消さない。<フォルダ>から消したファイルも、バケットから手で消すまで公開されたまま。
# - 秘密のパスは~/.config/ytodoy/<プロジェクト>の1行目で、無ければここで作る。
#   ページを人に見つけられないようにする手段は秘密のパスだけなので、このrepoには書かない。
# - --localは、本物のバケットではなく、wrangler devが読む手元の模擬のバケット(.wrangler/state)に書く。
set -euo pipefail

HERE=$(cd "$(dirname "$0")" && pwd)

usage='使い方: publish.sh [--local] <プロジェクト> <フォルダ>'
target=--remote
if [ "${1:-}" = "--local" ]; then
  target=--local
  shift
fi
project=${1:?$usage}
src=${2:?$usage}
[ -d "$src" ] || { echo "フォルダがない: $src" >&2; exit 1; }
case $project in */* | *\\* | .* | "") echo "プロジェクトの名前が不正: $project" >&2; exit 1 ;; esac
src=$(cd "$src" && pwd)

# 1行目がバケット、2行目がドメイン(空のこともある)
config=$(node "$HERE/scripts/read-config.mjs" "$HERE/wrangler.jsonc" | tr -d '\r')
bucket=$(sed -n 1p <<<"$config")
host=$(sed -n 2p <<<"$config")
: "${bucket:?wrangler.jsoncにバケットの名前がない}"

secret_file="$HOME/.config/ytodoy/$project"
if [ ! -f "$secret_file" ]; then
  mkdir -p "$(dirname "$secret_file")"
  node -e "console.log(require('crypto').randomBytes(12).toString('hex'))" >"$secret_file"
  chmod 600 "$secret_file"
  # 秘密のパスを作るとURLも新しくなる。2台目のPCで作ると、前のURLと別のURLができてしまう。
  echo "注意: 秘密のパスを新しく作った: $secret_file (前に別のPCで公開したなら、そのPCのファイルをコピーしてやり直す)" >&2
fi
secret=$(head -n 1 "$secret_file" | tr -d '[:space:]')
# src/index.tsのSECRET_REと同じ形でないと、Workerがそのページを出さない。
[[ $secret =~ ^[0-9a-f]{24}$ ]] || { echo "秘密のパスが不正: $secret_file (小文字の16進数24文字にする)" >&2; exit 1; }

content_type() {
  local ext=${1##*/}
  case $ext in *.*) ext=${ext##*.} ;; *) ext= ;; esac
  # macOSのbash 3.2には${ext,,}が無いので、trで小文字にする。
  ext=$(printf '%s' "$ext" | tr '[:upper:]' '[:lower:]')
  case $ext in
    html | htm) echo "text/html; charset=utf-8" ;;
    css) echo "text/css; charset=utf-8" ;;
    js | mjs) echo "text/javascript; charset=utf-8" ;;
    json | map) echo "application/json; charset=utf-8" ;;
    txt) echo "text/plain; charset=utf-8" ;;
    md) echo "text/markdown; charset=utf-8" ;;
    csv) echo "text/csv; charset=utf-8" ;;
    xml) echo "application/xml; charset=utf-8" ;;
    svg) echo "image/svg+xml" ;;
    png) echo "image/png" ;;
    jpg | jpeg) echo "image/jpeg" ;;
    gif) echo "image/gif" ;;
    webp) echo "image/webp" ;;
    avif) echo "image/avif" ;;
    ico) echo "image/x-icon" ;;
    pdf) echo "application/pdf" ;;
    woff) echo "font/woff" ;;
    woff2) echo "font/woff2" ;;
    mp4) echo "video/mp4" ;;
    webm) echo "video/webm" ;;
    *) echo "application/octet-stream" ;;
  esac
}

# Git Bashのパス(/c/...)はnodeとwranglerに通じないので、Windowsの形に直す。
native_path() {
  if command -v cygpath >/dev/null 2>&1; then cygpath -m "$1"; else printf '%s\n' "$1"; fi
}

log=$(mktemp)
trap 'rm -f "$log"' EXIT
count=0
# wranglerは、wrangler.jsoncと手元の模擬のバケットを今いるフォルダから探す。
cd "$HERE"
while IFS= read -r -d '' file; do
  rel=${file#"$src"/}
  key="$secret/$rel"
  if ! npx --yes wrangler@4 r2 object put "$bucket/$key" "$target" \
    --content-type "$(content_type "$rel")" --file "$(native_path "$file")" >"$log" 2>&1; then
    # wranglerの出力にはキーが入る。出力を人に貼っても漏れないよう、秘密のパスを置き換える。
    LC_ALL=C sed "s/$secret/<秘密のパス>/g" "$log" >&2
    echo "アップロードできなかった: $rel (それまでに${count}個のファイルをアップロードした)" >&2
    exit 1
  fi
  echo "  アップロードした: $rel"
  count=$((count + 1))
done < <(find "$src" -type f -print0 | sort -z)
[ "$count" -gt 0 ] || { echo "ファイルがない: $src" >&2; exit 1; }

# 出力を人に貼っても秘密のパスが漏れないよう、秘密のパスはファイルの場所で示す。
shown="<~/.config/ytodoy/$project>"
if [ "$target" = --local ]; then
  echo "${project}を手元に公開した(${count}個のファイル): http://localhost:<devのポート>/$shown/"
elif [ -n "$host" ]; then
  echo "${project}を公開した(${count}個のファイル): https://$host/$shown/"
else
  echo "${project}を公開した(${count}個のファイル): https://<ドメイン: wrangler.jsoncのroutesに書く>/$shown/"
fi
