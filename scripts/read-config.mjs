// publish.shが使う名前を、wrangler.jsoncから1行に1つずつ出す。
//   1行目: バケットの名前
//   2行目: ドメイン(routes[0].pattern。routesが無ければ空)
//
//   node scripts/read-config.mjs [wrangler.jsoncのパス]
//
// wrangler.jsoncはコメントと末尾のカンマを許すが、JSON.parseは許さない。
// 文字列("https://..."等)の中の//を消さないよう、文字列を読み飛ばしながら取り除く。
import { readFileSync } from "node:fs";

const path = process.argv[2] ?? new URL("../wrangler.jsonc", import.meta.url);
const text = readFileSync(path, "utf8");

function stripJsonc(src) {
  let out = "";
  let i = 0;
  while (i < src.length) {
    const c = src[i];
    if (c === '"') {
      let j = i + 1;
      while (j < src.length && src[j] !== '"') j += src[j] === "\\" ? 2 : 1;
      out += src.slice(i, j + 1);
      i = j + 1;
    } else if (c === "/" && src[i + 1] === "/") {
      while (i < src.length && src[i] !== "\n") i++;
    } else if (c === "/" && src[i + 1] === "*") {
      const end = src.indexOf("*/", i + 2);
      if (end < 0) throw new Error("/*のコメントが閉じていない");
      i = end + 2;
    } else {
      out += c;
      i++;
    }
  }
  // 末尾のカンマを消す。文字列の中の「, }」のカンマも消えるが、ここで読む名前とドメインには現れない。
  return out.replace(/,(\s*[}\]])/g, "$1");
}

const config = JSON.parse(stripJsonc(text));
const bucket = config.r2_buckets?.[0]?.bucket_name;
const host = config.routes?.[0]?.pattern ?? "";
if (!bucket) throw new Error("r2_buckets[0].bucket_nameが無い");
process.stdout.write(`${bucket}\n${host}\n`);
