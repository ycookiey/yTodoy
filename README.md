# yTodoy

タスクの一覧をYAMLで書き、人と共有する1枚のページにする。ページはボード(状態ごとの列)とロードマップ(日付の軸の帯)を切り替えられ、担当で絞り込める。
作ったページは、Cloudflare WorkersとR2(Cloudflareのファイル置き場)で`https://<自分のドメイン>/<秘密のパス>/`に公開する。

## 必要なもの

- Cloudflareのアカウントと、同じアカウントで管理しているドメイン
- R2を有効にしてあること
- Node.js。Cloudflareには`npx wrangler@4 login`でログインしておく
- Pythonと、`pip install pyyaml`で入れたPyYAML
- `publish.sh`を動かすbash。WindowsではGit Bash

## 初期設定

1. `wrangler.jsonc`の`name`(Workerの名前)・`r2_buckets[0].bucket_name`(バケットの名前)・`routes`の`pattern`(ページを出すドメイン)を、自分の値に書き換える
2. バケットを作成する

   ```
   npx wrangler@4 r2 bucket create <バケットの名前>
   ```

3. Workerをデプロイする。`routes`の`custom_domain: true`により、ドメインのDNSのレコードと証明書もここで作成される。同じ名前のDNSのレコードが既にあると作成できない

   ```
   npx wrangler@4 deploy
   ```

もう一度デプロイするのは、Workerのコード(`src/index.ts`)か`wrangler.jsonc`を変えたときだけ。ページの公開にデプロイは不要。

## 使い方

```
python build.py <タスクのYAML> --out out/index.html
./publish.sh <プロジェクト> out
```

- `<プロジェクト>`は、公開するページごとに自分で付ける名前。URLには出ない
- `publish.sh`は、`out`フォルダの中の全ファイルをバケットにアップロードする。`out/index.html`が`https://<自分のドメイン>/<秘密のパス>/`になる。アップロードするのはそのプロジェクトのファイルだけで、ほかのプロジェクトのページは変わらない
- 秘密のパスは24文字の16進数で、プロジェクトごとに1つ。初めて公開するときに`publish.sh`が作成し、`~/.config/ytodoy/<プロジェクト>`に保存する。共有するURLは次のコマンドで出す

  ```
  echo "https://<自分のドメイン>/$(cat ~/.config/ytodoy/<プロジェクト>)/"
  ```

## タスクのYAML

例と各項目の説明: `example/tasks.yaml`

知らない`group`・`status`・`when`や、日付も`when`も無いタスク、`blocked_by`の無い題・輪になったつながり、`people`の画像が無い名前があると、ページを作らずに止まる。

## 注意

- 認証は無い。URLを知っていれば誰でもページを見られる。検索エンジンには載せないよう、全部の応答に`X-Robots-Tag: noindex, nofollow`を付け、`/robots.txt`で全体を断る。秘密のパスで始まらないURLは404で、プロジェクトの一覧も出さない
- `publish.sh`はバケットのファイルを削除しない。フォルダから消したファイルも公開されたままなので、次のコマンドで1つずつ削除する

  ```
  npx wrangler@4 r2 object delete <バケットの名前>/<秘密のパス>/<フォルダの中のパス> --remote
  ```

- 別のPCから公開するときは、前に公開したPCの`~/.config/ytodoy/<プロジェクト>`を、先に同じ場所へコピーする。コピーせずに公開すると、`publish.sh`が新しい秘密のパスを作成し、そのプロジェクトのURLがもう1つできる。古いURLは前のページを出し続ける

## 開発

```
npm install
npm run typecheck
npm run dev
```

`npm run dev`は`http://localhost:8791`でWorkerを動かし、このフォルダの`.wrangler/state`にある手元の模擬のバケットを読む。`./publish.sh --local <プロジェクト> <フォルダ>`で、そこにファイルをアップロードする。

Workerを変えたら、`npm run dev`を動かしたまま`scripts/check-local.sh`を実行する。検査用のプロジェクトを2つ一時フォルダに作ってアップロードし、応答を確かめる。失敗が1つでもあれば終了コード1で終わる。

## ライセンス

MIT
