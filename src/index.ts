// 各プロジェクトのページを、R2の「<秘密のパス>/<ファイルのパス>」から出す。
// 秘密のパスで始まらないURLは全部404にして、どんなプロジェクトがあるかを外から知られないようにする。

// publish.shが作る秘密のパス(12バイトの乱数を小文字の16進数にしたもの)と同じ形。
const SECRET_RE = /^[0-9a-f]{24}$/;

// 全部の応答に付ける。ページは何度も公開し直すので、ブラウザに毎回問い合わせさせる(ETagで変わっていなければ304で済む)。
const COMMON_HEADERS: Record<string, string> = {
  "X-Robots-Tag": "noindex, nofollow",
  "Referrer-Policy": "no-referrer",
  "X-Content-Type-Options": "nosniff",
  "Cache-Control": "no-cache",
};

// R2のファイルにContent-Typeが保存されていないときだけ使う。
const TYPES: Record<string, string> = {
  html: "text/html; charset=utf-8",
  htm: "text/html; charset=utf-8",
  css: "text/css; charset=utf-8",
  js: "text/javascript; charset=utf-8",
  mjs: "text/javascript; charset=utf-8",
  json: "application/json; charset=utf-8",
  map: "application/json; charset=utf-8",
  txt: "text/plain; charset=utf-8",
  md: "text/markdown; charset=utf-8",
  csv: "text/csv; charset=utf-8",
  xml: "application/xml; charset=utf-8",
  svg: "image/svg+xml",
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  gif: "image/gif",
  webp: "image/webp",
  avif: "image/avif",
  ico: "image/x-icon",
  pdf: "application/pdf",
  woff: "font/woff",
  woff2: "font/woff2",
  mp4: "video/mp4",
  webm: "video/webm",
};

const NOT_FOUND_HTML =
  '<!doctype html><meta charset="utf-8"><meta name="robots" content="noindex">' +
  "<title>Not found</title><p>Not found</p>\n";

function respond(body: BodyInit | null, status: number, extra: Record<string, string> = {}): Response {
  const headers = new Headers(extra);
  for (const [k, v] of Object.entries(COMMON_HEADERS)) headers.set(k, v);
  return new Response(body, { status, headers });
}

function notFound(method: string): Response {
  return respond(method === "HEAD" ? null : NOT_FOUND_HTML, 404, {
    "Content-Type": "text/html; charset=utf-8",
  });
}

// パスを/で分けてデコードする。デコードした後に「.」「..」になる部分や/・\を含む部分は、
// ほかのプロジェクトのファイルに届きうるのでnullを返す。デコードできない部分も同じ。
function decodeSegments(pathname: string): string[] | null {
  const out: string[] = [];
  for (const raw of pathname.split("/")) {
    let seg: string;
    try {
      seg = decodeURIComponent(raw);
    } catch {
      return null;
    }
    if (seg === "." || seg === ".." || /[\\/\0]/.test(seg)) return null;
    out.push(seg);
  }
  return out;
}

function typeFromKey(key: string): string {
  const dot = key.lastIndexOf(".");
  const ext = dot < 0 ? "" : key.slice(dot + 1).toLowerCase();
  return TYPES[ext] ?? "application/octet-stream";
}

// If-None-MatchはW/の有無を問わずに比べる(RFC 9110の弱い比較)。
function etagMatches(ifNoneMatch: string, etag: string): boolean {
  const strip = (t: string) => t.trim().replace(/^W\//, "");
  const want = strip(etag);
  return ifNoneMatch.split(",").some((t) => t.trim() === "*" || strip(t) === want);
}

// HEADで使うhead()は本文の無いオブジェクトを返す。
function isBody(object: R2Object): object is R2ObjectBody {
  return "body" in object;
}

export default {
  async fetch(request: Request, env: Env): Promise<Response> {
    const method = request.method;
    if (method !== "GET" && method !== "HEAD") {
      return respond("Method Not Allowed\n", 405, {
        Allow: "GET, HEAD",
        "Content-Type": "text/plain; charset=utf-8",
      });
    }

    const url = new URL(request.url);
    if (url.pathname === "/robots.txt") {
      return respond(method === "HEAD" ? null : "User-agent: *\nDisallow: /\n", 200, {
        "Content-Type": "text/plain; charset=utf-8",
      });
    }

    const segs = decodeSegments(url.pathname);
    if (!segs || segs.length < 2 || !SECRET_RE.test(segs[1])) return notFound(method);
    const secret = segs[1];
    if (segs.length === 2) {
      return respond(null, 301, { Location: `/${secret}/${url.search}` });
    }
    const rest = segs.slice(2);
    // 空の部分は末尾だけに許し、フォルダのindex.htmlを指すものとして読む。
    if (rest.slice(0, -1).some((s) => s === "")) return notFound(method);
    if (rest[rest.length - 1] === "") rest[rest.length - 1] = "index.html";
    const key = `${secret}/${rest.join("/")}`;

    const object = method === "HEAD" ? await env.PAGES.head(key) : await env.PAGES.get(key);
    if (!object) return notFound(method);

    const headers = new Headers();
    object.writeHttpMetadata(headers);
    if (!headers.has("Content-Type")) headers.set("Content-Type", typeFromKey(key));
    headers.set("ETag", object.httpEtag);
    // 保存されたメタデータで上書きされないよう、共通のヘッダーは最後に付ける。
    for (const [k, v] of Object.entries(COMMON_HEADERS)) headers.set(k, v);

    const inm = request.headers.get("If-None-Match");
    if (inm && etagMatches(inm, object.httpEtag)) {
      return new Response(null, { status: 304, headers });
    }
    if (isBody(object)) return new Response(object.body, { status: 200, headers });
    headers.set("Content-Length", String(object.size));
    return new Response(null, { status: 200, headers });
  },
} satisfies ExportedHandler<Env>;
