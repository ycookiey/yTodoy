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
python build.py <タスクのYAML> --out out/index.html && ./publish.sh <プロジェクト> out
```

- `<プロジェクト>`は、公開するページごとに自分で付ける名前。URLには出ない
- 2つのコマンドは`&&`でつなぐ。ページを作れなかったときに公開へ進むと、前に作った別のプロジェクトのページを公開することがある。`build.py`も、ページを作れなかったときは、`--out`の場所にある前のページを消す
- `publish.sh`は、`out`フォルダの中の全ファイルをバケットにアップロードする。`out/index.html`が`https://<自分のドメイン>/<秘密のパス>/`になる。アップロードするのはそのプロジェクトのファイルだけで、ほかのプロジェクトのページは変わらない
- 秘密のパスは24文字の16進数で、プロジェクトごとに1つ。初めて公開するときに`publish.sh`が作成し、`~/.config/ytodoy/<プロジェクト>`に保存する。共有するURLは次のコマンドで出す

  ```
  echo "https://<自分のドメイン>/$(cat ~/.config/ytodoy/<プロジェクト>)/"
  ```

## 重要な順に並べ替える

ボードの検討中とToDoの列は、YAMLの`order`(タスクの題の配列。重要なものが先)の順に、区分をまたいで並ぶ。`order`に無いタスクは、書いたタスクの後に、区分の順・終わりの日の順で並ぶ。待ちの列とロードマップは`order`に関係なく区分ごと。

`order`は手で書かず、手元の並べ替えのページで、カードをドラッグして決める。

```
python build.py <タスクのYAML> --serve
```

- `http://127.0.0.1:8793/`(yLocalhostyを動かしていれば`http://tasks.localhost/`)を開く。ポートは`--port <番号>`で変えられる
- 検討中とToDoのカードを上下にドラッグするか、カードを選んで`Alt+↑`・`Alt+↓`を押す。動かせるのは同じ列の中(ToDoの列では作業中・要確認・それ以外の区切りの中、`after`の線がある列では線の上と下のそれぞれの中)だけ
- 動かすたびに、YAMLの`order`の行だけを書き換えて保存する。ほかの行・コメント・改行の形は変えない。`order`が無ければ`groups:`の前に足す。`order`の中に書いたコメントは消える
- 並べ替えのページは、YAMLをエディタで書き換えると、開いたまま新しい内容に替わる
- 止めるにはCtrl+C。公開は前と同じく、`build.py`でページを作ってから`publish.sh`を実行する
- サーバーは127.0.0.1だけで受け、`127.0.0.1`・`localhost`・`*.localhost`の名前で開いたページからの書き換えだけを受け付ける

タスクの題を変えたら、`order`の同じ題も書き換える。済んで消したタスクは、`order`からも消す。`order`にあってタスクに無い題があると、ページを作らずに止まる。

## 終わったタスクを残す

済んだタスクと、しないことにしたタスクは、`tasks`から消して`ended`に移す。ページの下の「終わったタスク」に、新しい順に畳んで出る(押すと開く)。ボード・ロードマップ・`order`・`blocked_by`には関係しない。

```yaml
ended:
  - title: 〇〇に問い合わせる
    result: skipped   # done(完了)か skipped(見送り)
    date: 2026-12-06  # 終わった日
    reason: 問い合わせなくても足りると分かったため   # 任意
    # 振り返り用に、タスクだったときの group・owner・note・source をそのまま残せる(任意)。
    # カードに、note は「補足」として、ほかはカードの下の行に出る
    note: 〇〇を決めるため
```

`title`・`date`が無い、`result`が`done`・`skipped`でないと、ページを作らずに止まる。`tasks`から消すときは、`order`とほかのタスクの`blocked_by`からも消す。

## 作業の重さを出す

すぐ済む作業を見つけやすくするため、タスクに重さを書ける。カードの日付のすぐ後ろに、高さの違う棒の印で出る。棒は`efforts`の段の数だけ並び、軽いほうから数えてその段までが濃くなる。`label`は画面には書かず、印を指したときと読み上げで出る。並びの順には関係しない。

```yaml
efforts:          # 重さの段。軽いものから順に書く
  - id: quick
    label: すぐ
  - id: half
    label: 半日
  - id: days
    label: 数日

tasks:
  - title: ...
    effort: quick   # effortsのid
```

## 節目の後でよい作業を分ける

締切などの節目の後に回せる作業は、`after`で示す。ボードの検討中とToDoの列では、`after`の無い作業の下に、節目の`after_label`の線を挟んで並ぶ。

```yaml
milestones:
  - id: entry_close        # afterで指す名前
    date: 2027-04-10
    label: エントリー締切
    after_label: 締切の後  # 線と印に出る短い言葉

tasks:
  - title: ...
    after: entry_close     # この節目の後でよい
```

- 節目が複数あれば、節目の日付の順に分かれて並ぶ。それぞれの中は`order`の順
- ToDoの列の作業中・要確認は分けない
- 待ちの列とロードマップの並びは変わらない。`after`のあるタスクには、どこでも`after_label`の小さな印が付く
- 並べ替えのページでは、カードは自分のいる側(線の上か、同じ線の下)の中でだけ動かせる。保存する`order`は、ボードに見える順と同じ1つの並び

## タスクのYAML

例と各項目の説明: `example/tasks.yaml`

知らない`group`・`status`・`when`・`effort`や、日付も`when`も無いタスク、`blocked_by`・`order`の無い題・輪になったつながり、`people`の画像が無い名前、`milestones`に無い`after`・`after_label`の無い節目を指す`after`があると、ページを作らずに止まる。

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

`python test_build.py`は`build.py`の検査、`scripts/test-publish.sh`は`publish.sh`の検査。どちらも一時フォルダだけを使い、`publish.sh`の検査は偽の`npx`で動かすので、Cloudflareには接続しない。

## ライセンス

MIT
