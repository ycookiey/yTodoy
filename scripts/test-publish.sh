#!/usr/bin/env bash
# publish.shを、偽のnpxと一時フォルダだけで動かして確かめる。Cloudflareには接続しない。
#
#   scripts/test-publish.sh
#
# 偽のnpxが使われなかったときにも公開されないよう、公開先のバケットは存在しない名前、認証は無効な値、
# HOMEは一時フォルダにし、npmはパッケージを取得できない設定にする。失敗が1つでもあれば終了コードは1。
set -u
HERE=$(cd "$(dirname "$0")/.." && pwd) || exit 2
WORK=$(mktemp -d) || exit 2
trap 'rm -rf "$WORK"' EXIT

mkdir -p "$WORK/repo/scripts" "$WORK/home" "$WORK/bin" "$WORK/npm-cache" &&
  cp "$HERE/publish.sh" "$HERE/build.py" "$WORK/repo/" &&
  cp "$HERE/scripts/read-config.mjs" "$WORK/repo/scripts/" &&
  printf '{ "r2_buckets": [{ "bucket_name": "test-bucket-that-does-not-exist" }], "routes": [{ "pattern": "pages.example" }] }\n' \
    >"$WORK/repo/wrangler.jsonc" || exit 2

# 引数を記録し、wranglerと同じく、キー(秘密のパスを含む)を出力に書く。FAKE_FAIL=1なら失敗する。
cat >"$WORK/bin/npx" <<'EOF'
#!/usr/bin/env bash
printf '%s\n' "$*" >>"$FAKE_LOG"
echo "Creating object \"${6#*/}\" in bucket \"${6%%/*}\"."
[ -z "${FAKE_FAIL:-}" ] || { echo "[ERROR] A request to the Cloudflare API (/r2/buckets/objects/${6#*/}) failed. Authentication error [code: 10000]" >&2; exit 1; }
EOF
chmod +x "$WORK/bin/npx" || exit 2

safe=(
  HOME="$WORK/home" USERPROFILE="$WORK/home" APPDATA="$WORK/home" LOCALAPPDATA="$WORK/home" XDG_CONFIG_HOME="$WORK/home"
  CLOUDFLARE_API_TOKEN=invalid CLOUDFLARE_ACCOUNT_ID=invalid
  npm_config_offline=true npm_config_registry=http://127.0.0.1:9/ npm_config_cache="$WORK/npm-cache"
)
export PATH="$WORK/bin:$PATH" FAKE_LOG="$WORK/npx.log" PYTHONDONTWRITEBYTECODE=1
publish() {
  : >"$FAKE_LOG" && [ "$(command -v npx)" = "$WORK/bin/npx" ] && out=$(env "${safe[@]}" "$WORK/repo/publish.sh" "$@" 2>&1)
}

pass=0 fail=0
check() { if [ "$1" = 0 ]; then pass=$((pass + 1)); echo "成功: $2"; else fail=$((fail + 1)); echo "失敗: $2"; fi; }
[ "$(command -v npx)" = "$WORK/bin/npx" ] || { echo "偽のnpxが使われない: $(command -v npx)" >&2; exit 2; }

# アップロードできたとき
mkdir "$WORK/site" && echo hello >"$WORK/site/index.html"
publish site "$WORK/site"; code=$?
secret=$(head -n 1 "$WORK/home/.config/ytodoy/site")
: "${secret:?}"
[ "$code" = 0 ]; check $? "公開できると終了コード0"
grep -qF -- "test-bucket-that-does-not-exist/$secret/index.html --remote" "$FAKE_LOG"; check $? "秘密のパスの下にアップロードする"
[[ $out != *"$secret"* ]]; check $? "公開できたときの出力に秘密のパスが無い"

# アップロードに失敗したとき
FAKE_FAIL=1 publish site "$WORK/site"; code=$?
[ "$code" = 1 ]; check $? "アップロードに失敗すると終了コード1"
[[ $out == *"Authentication error [code: 10000]"* && $out == *"アップロードできなかった: index.html"* ]]; check $? "失敗の理由が出る"
[[ $out != *"$secret"* ]]; check $? "失敗したときの出力に秘密のパスが無い"

# 前のプロジェクトのページを、次のプロジェクトとして公開しない
if command -v python >/dev/null 2>&1; then py=python; else py=python3; fi
cp "$HERE/example/tasks.yaml" "$WORK/a.yaml" && sed 's/^    status: todo$/    status: nope/' "$WORK/a.yaml" >"$WORK/b.yaml" || exit 2
"$py" "$WORK/repo/build.py" "$WORK/a.yaml" --out "$WORK/out/index.html" >/dev/null; check $? "Aのページを作る"
"$py" "$WORK/repo/build.py" "$WORK/b.yaml" --out "$WORK/out/index.html" >/dev/null 2>&1; [ $? = 1 ]; check $? "誤りのあるBのページは作れない"
publish b "$WORK/out"; code=$?
[ "$code" != 0 ] && [ ! -s "$FAKE_LOG" ]; check $? "続けてBを公開しても、Aのページをアップロードしない"

echo "成功=$pass 失敗=$fail"
[ "$fail" -eq 0 ]
