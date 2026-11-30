"""タスクのYAMLから、人と共有する1枚のHTMLのページを作る。

    python build.py <タスクのYAML> [--out out/index.html]

ページは静的で、タスクをボード(状態の列)とロードマップ(日付の軸の帯)の2通りでHTMLに書き込む。
見方の切り替え・担当での絞り込み・残りの日数の計算は、ページの中のスクリプトでする。
"""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import sys
from pathlib import Path

import yaml

WEEKDAYS = "月火水木金土日"

STATUS = {
    "decide": "決定待ち",
    "consider": "検討中",
    "waiting": "返事待ち",
    "todo": "未着手",
    "check": "要確認",
    "doing": "作業中",
}

# ボードの列。1つの列に複数の状態をまとめ、カードには各タスクの状態をそのまま出す。
BOARD = [
    ("decide", "決めること", ["decide", "consider"]),
    ("waiting", "返事待ち", ["waiting"]),
    ("todo", "これから", ["todo", "check"]),
    ("doing", "作業中", ["doing"]),
]

def periods_of(data: dict) -> dict[str, dict]:
    """日付の無いタスクの、ロードマップの帯の範囲と、ボードに出す時期の名前。"""
    return {
        p["id"]: {"label": p["label"], "start": as_date(p["start"]), "end": as_date(p["end"])}
        for p in data.get("periods", [])
    }


def span_of(task: dict, periods: dict[str, dict]) -> tuple[dt.date, dt.date, bool]:
    """ロードマップの帯の始めと終わりの日と、日付が案か。案の帯は点線にする。"""
    start, end = as_date(task.get("start")), as_date(task.get("end"))
    if start and end:
        return start, end, bool(task.get("dates_tentative"))
    period = periods[task["when"]]
    return period["start"], period["end"], bool(task.get("when_tentative"))


def gantt(data: dict, ordered: list[dict], groups: dict[str, str]) -> str:
    updated = as_date(data["updated"])
    event = as_date(dt.datetime.fromisoformat(str(data["event"])))
    periods = periods_of(data)
    # 当日の節目の日付が右端で切れないよう、軸を当日の2日後まで延ばす。
    first, last = updated, event + dt.timedelta(days=3)
    total = (last - first).days

    def pct(day: dt.date) -> float:
        return round((day - first).days / total * 100, 3)

    head, lines = [], []
    day = first
    while day < last:
        # 次の月の名前と重ならないよう、初日の月の名前は次の月まで1週間以上あるときだけ出す。
        if ((day.day == 1 and (last - day).days > 5)
                or (day == first and (day + dt.timedelta(days=7)).month == day.month)):
            head.append(f'<span class="g-month" style="left:{pct(day)}%">{day.month}月</span>')
        if day.weekday() == 0:
            lines.append(f'<span class="g-week" style="left:{pct(day)}%"></span>')
            head.append(f'<span class="g-day" style="left:{pct(day)}%">{day.day}</span>')
        day += dt.timedelta(days=1)
    for stone in data.get("milestones", []):
        sday = as_date(stone["date"])
        mid = pct(sday) + 50 / total
        lines.append(f'<span class="g-line" style="left:{mid}%"></span>')
        head.append(
            f'<span class="g-mile" style="left:{mid}%" title="{esc(stone["label"])}">{sday.month}/{sday.day}</span>'
        )

    rows = []
    for gid, title in groups.items():
        items = [t for t in ordered if t["group"] == gid]
        if not items:
            continue
        items.sort(key=lambda t: span_of(t, periods)[0])
        rows.append(f'<div class="g-group" data-group="{esc(gid)}">{esc(title)}</div>')
        for task in items:
            start, end, tent = span_of(task, periods)
            left, width = pct(start), pct(end + dt.timedelta(days=1)) - pct(start)
            text = "".join(line.strip() for line in str(task.get("note", "")).splitlines())
            src = f'<span class="g-src">{esc(task["source"])}</span>' if task.get("source") else ""
            span_text = f"{start.month}/{start.day}〜{end.month}/{end.day}" if start != end else f"{start.month}/{start.day}"
            rows.append(
                f'<div class="g-row" tabindex="0" role="button" aria-expanded="false" data-group="{esc(gid)}"'
                f' data-owners="{esc(json.dumps(task["owner"], ensure_ascii=False))}">'
                f'<div class="g-label"><span class="st s-{task["status"]}" title="{STATUS[task["status"]]}"></span>'
                f'<span class="g-title">{esc(task["title"])}</span></div>'
                f'<div class="g-track"><span class="g-bar s-{task["status"]}{" tent" if tent else ""}"'
                f' style="left:{left}%;width:{width}%" title="{esc(span_text)}"></span>'
                f'<span class="g-who" style="left:{left + width}%">{esc("・".join(task["owner"]))}</span></div></div>'
                f'<div class="g-note" hidden><p><span class="st s-{task["status"]}">{STATUS[task["status"]]}</span>'
                f'<span class="g-span">{esc(span_text)}{"(案)" if tent else ""}</span>{src}</p>'
                f'{f"<p>{esc(text)}</p>" if text else ""}</div>'
            )

    return (
        f'<div class="gantt"><div class="g-inner" data-first="{first.isoformat()}" data-total="{total}">'
        f'<div class="g-head"><div class="g-label-h"></div><div class="g-axis">{"".join(head)}'
        f'<span class="g-today-label">今日</span></div></div>'
        f'<div class="g-lines">{"".join(lines)}<span class="g-today"></span></div>'
        f'{"".join(rows)}</div></div>'
    )


def esc(text: object) -> str:
    return html.escape(str(text), quote=True)


def as_date(value: object) -> dt.date | None:
    if isinstance(value, dt.datetime):
        return value.date()
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str):
        try:
            return dt.date.fromisoformat(value)
        except ValueError:
            return None
    return None


def short_date(day: dt.date, with_year: bool = False) -> str:
    text = f"{day.month}/{day.day}({WEEKDAYS[day.weekday()]})"
    return f"{day.year}/{text}" if with_year else text


def check(data: dict) -> list[str]:
    """書き間違いでページを作らずに止まるよう、YAMLの誤りを挙げる。"""
    problems = []
    groups = {g["id"] for g in data.get("groups", [])}
    periods = {p.get("id") for p in data.get("periods", [])}
    for p in data.get("periods", []):
        if not (p.get("id") and p.get("label") and as_date(p.get("start")) and as_date(p.get("end"))):
            problems.append(f"periodsの{p!r}: id・label・start・endが要る")
    for key in ("updated", "event", "groups", "tasks"):
        if not data.get(key):
            problems.append(f"{key}が無い")
    for i, task in enumerate(data.get("tasks", []), 1):
        where = f"tasksの{i}番目({task.get('title', '?')})"
        for key in ("group", "title", "owner", "status"):
            if not task.get(key):
                problems.append(f"{where}: {key}が無い")
        if task.get("group") not in groups:
            problems.append(f"{where}: groupsに無いgroup {task.get('group')!r}")
        if task.get("status") not in STATUS:
            problems.append(f"{where}: 知らないstatus {task.get('status')!r}")
        has_dates = bool(as_date(task.get("start")) and as_date(task.get("end")))
        if not has_dates and task.get("when") not in periods:
            problems.append(f"{where}: startとend、またはperiodsのidのwhenが要る")
        if task.get("when") and task.get("when") not in periods:
            problems.append(f"{where}: periodsに無いwhen {task.get('when')!r}")
        if not isinstance(task.get("owner", []), list):
            problems.append(f"{where}: ownerは配列にする")
    return problems


def card(task: dict, groups: dict[str, str], periods: dict[str, dict]) -> str:
    text = "".join(line.strip() for line in str(task.get("note", "")).splitlines())
    status = task["status"]
    top = (
        f'<span class="area">{esc(groups[task["group"]])}</span>'
        f'<span class="st s-{status}">{STATUS[status]}</span>'
    )
    meta = [f'<span class="who">{esc("・".join(task["owner"]))}</span>']
    start, end = as_date(task.get("start")), as_date(task.get("end"))
    if start and end:
        when = f"{start.month}/{start.day}〜{end.month}/{end.day}" if start != end else short_date(start)
        tent = '<span class="tent">案</span>' if task.get("dates_tentative") else ""
    else:
        when = periods[task["when"]]["label"]
        tent = '<span class="tent">案</span>' if task.get("when_tentative") else ""
    meta.append(f'<span class="when">{esc(when)}{tent}</span>')
    if task.get("source"):
        meta.append(f'<span class="src">{esc(task["source"])}</span>')
    note = f'<p class="note">{esc(text)}</p>' if text else ""
    return (
        f'<article class="card" tabindex="0" role="button" aria-expanded="false"'
        f' data-owners="{esc(json.dumps(task["owner"], ensure_ascii=False))}" data-status="{status}">'
        f'<div class="top">{top}</div><h3>{esc(task["title"])}<span class="more" aria-hidden="true">›</span></h3>'
        f'{note}<p class="meta">{"".join(meta)}</p></article>'
    )


def columns(cols: list[tuple[str, str, list[dict]]], groups: dict[str, str], periods: dict[str, dict]) -> str:
    out = []
    for key, title, items in cols:
        cards = "".join(card(t, groups, periods) for t in items)
        out.append(
            f'<section class="col col-{key}"><h2><span class="t">{esc(title)}</span>'
            f'<span class="n" data-count>{len(items)}</span></h2>'
            f'<div class="cards">{cards}</div><p class="none" hidden>なし</p></section>'
        )
    return "".join(out)


def render(data: dict) -> str:
    updated = as_date(data["updated"])
    event = dt.datetime.fromisoformat(str(data["event"]))
    tasks = data["tasks"]
    groups = {g["id"]: g["title"] for g in data["groups"]}
    group_order = [g["id"] for g in data["groups"]]
    ordered = sorted(tasks, key=lambda t: group_order.index(t["group"]))

    owners: list[str] = []
    for task in tasks:
        for name in task["owner"]:
            if name not in owners:
                owners.append(name)

    stones = []
    for stone in data.get("milestones", []):
        day = as_date(stone["date"])
        tag = '<span class="tag">案</span>' if stone.get("tentative") else ""
        stones.append(
            f'<li data-date="{day.isoformat()}"><time datetime="{day.isoformat()}">'
            f"{esc(short_date(day))}</time>"
            f'<span class="stone-label">{esc(stone["label"])}{tag}</span>'
            f'<span class="stone-left">あと{(day - updated).days}日</span></li>'
        )

    owner_buttons = ['<button type="button" data-owner="" aria-pressed="true">全員</button>']
    for name in owners:
        count = sum(name in t["owner"] for t in tasks)
        owner_buttons.append(
            f'<button type="button" data-owner="{esc(name)}" aria-pressed="false">'
            f'{esc(name)}<span class="n">{count}</span></button>'
        )

    board_cols = [
        (key, title, [t for t in ordered if t["status"] in statuses])
        for key, title, statuses in BOARD
    ]

    conf = data.get("page", {})
    heading = conf.get("heading", "残りの作業")
    brand = conf.get("brand", "")
    font = conf.get("brand_font", "")
    font_param = f"family={font.replace(' ', '+')}:wght@700&" if font else ""
    page = TEMPLATE
    for key, value in {
        "{{TITLE}}": esc(conf.get("title", f"{brand} {heading}".strip())),
        "{{HEADING}}": esc(heading),
        "{{BRAND}}": f'<p class="mark">{esc(brand)}</p>' if brand else "",
        "{{FONT_PARAM}}": font_param,
        "{{BRAND_FONT}}": f'"{esc(font)}", ' if font else "",
        "{{UNTIL}}": esc(conf.get("until", "当日")),
        "{{UPDATED}}": esc(short_date(updated, with_year=True)),
        "{{EVENT_ISO}}": event.date().isoformat(),
        "{{DAYS_LEFT}}": str((event.date() - updated).days),
        "{{TOTAL}}": str(len(tasks)),
        "{{MILESTONES}}": "".join(stones),
        "{{OWNER_BUTTONS}}": "".join(owner_buttons),
        "{{BOARD}}": columns(board_cols, groups, periods_of(data)),
        "{{ROADMAP}}": gantt(data, ordered, groups),
    }.items():
        page = page.replace(key, value)
    return page


TEMPLATE = """<!doctype html>
<html lang="ja" data-view="board">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>{{TITLE}}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?{{FONT_PARAM}}family=Zen+Kaku+Gothic+New:wght@400;500;700&display=swap">
<style>
/* 上に見出しと節目の日付、その下にボード(状態ごとの列)かロードマップ(日付の軸の帯)。明るい配色だけ。 */
:root {
  --font: "Zen Kaku Gothic New", "Hiragino Sans", "Yu Gothic", "Meiryo", sans-serif;
  --display: {{BRAND_FONT}}"Times New Roman", serif;
}
:root {
  --bg: #eef0f3; --surface: #ffffff; --lane: #e3e6eb; --line: #d3d8df;
  --fg: #1c2027; --muted: #5d6573; --accent: #2f5bd3; --accent-soft: rgba(47, 91, 211, .10);
  --s-decide: #a5760a; --s-consider: #7a4fb0; --s-waiting: #2f66b8; --s-todo: #687080; --s-check: #b9541a; --s-doing: #23845a;
  color-scheme: light;
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--bg); color: var(--fg);
  font: 400 14px/1.7 var(--font);
  padding-block: 32px 96px;
  padding-left: max(16px, env(safe-area-inset-left, 0px));
  padding-right: max(16px, env(safe-area-inset-right, 0px));
}
.page { max-width: 1240px; margin: 0 auto; display: grid; gap: 24px; }
header { display: grid; gap: 4px; }
.mark { font: 700 12px/1 var(--display); letter-spacing: .3em; color: var(--accent); margin: 0; }
h1 { font-size: 26px; line-height: 1.3; margin: 0; letter-spacing: .02em; }
.lead { margin: 0; color: var(--muted); font-size: 13px; }
.lead b { color: var(--fg); font-variant-numeric: tabular-nums; }

.stones { list-style: none; margin: 0; padding: 0; display: grid; grid-template-columns: repeat(5, minmax(0, 1fr)); border-top: 1px solid var(--line); border-bottom: 1px solid var(--line); }
.stones li { display: grid; gap: 1px; padding: 10px 12px 10px 0; }
.stones li + li { padding-left: 12px; border-left: 1px solid var(--line); }
.stones time { font-weight: 700; font-size: 16px; font-variant-numeric: tabular-nums; }
.stones li:last-child time { color: var(--accent); }
.stone-label { font-size: 12px; line-height: 1.5; }
.stone-left { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }
.tag, .tent { display: inline-block; margin-left: 4px; padding: 0 5px; border: 1px solid var(--line); border-radius: 4px; font-size: 11px; line-height: 1.5; color: var(--muted); font-weight: 400; }

.bar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 12px; }
.views { display: inline-flex; border: 1px solid var(--line); border-radius: 8px; padding: 3px; gap: 3px; }
.views button { font: inherit; font-size: 14px; font-weight: 500; color: var(--muted); background: transparent; border: 0; border-radius: 6px; padding: 6px 16px; cursor: pointer; }
.views button[aria-pressed="true"] { background: var(--accent-soft); color: var(--fg); }
.owners { display: flex; flex-wrap: wrap; gap: 6px; }
.owners button { font: inherit; font-size: 13px; line-height: 1; color: var(--fg); background: transparent; border: 1px solid var(--line); border-radius: 999px; padding: 7px 12px; cursor: pointer; display: inline-flex; gap: 6px; align-items: center; }
.owners button[aria-pressed="true"] { border-color: var(--accent); background: var(--accent-soft); }
button:focus-visible, .card:focus-visible { outline: 2px solid var(--accent); outline-offset: 2px; }
.n { font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; font-weight: 400; }
.note-tent { margin: 0; font-size: 12px; color: var(--muted); }

.board { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 16px; align-items: start; }
.col { display: grid; gap: 10px; min-width: 0; background: var(--lane); border-radius: 10px; }
.col h2 { margin: 0; font-size: 15px; display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; padding-bottom: 8px; border-bottom: 2px solid var(--accent); }
.col h2 .sub { flex-basis: 100%; font-size: 12px; font-weight: 400; color: var(--muted); display: flex; gap: 8px; }
.cards { display: grid; gap: 8px; }
.none { margin: 0; color: var(--muted); font-size: 13px; }

.card { display: grid; gap: 4px; min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; cursor: pointer; }
.top { display: flex; justify-content: space-between; gap: 8px; font-size: 11px; color: var(--muted); }
.st { display: inline-flex; align-items: center; gap: 5px; font-weight: 700; white-space: nowrap; }
.st::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.card h3 { margin: 0; font-size: 14px; line-height: 1.55; font-weight: 700; }
.more { display: none; margin-left: 4px; color: var(--muted); font-weight: 400; transition: transform .2s; }
.note { margin: 0; font-size: 13px; line-height: 1.7; opacity: .88; }
.meta { margin: 2px 0 0; display: flex; flex-wrap: wrap; gap: 2px 12px; font-size: 12px; color: var(--muted); }
.src { flex-basis: 100%; }
.s-decide { color: var(--s-decide); } .s-consider { color: var(--s-consider); } .s-waiting { color: var(--s-waiting); }
.s-todo { color: var(--s-todo); } .s-check { color: var(--s-check); } .s-doing { color: var(--s-doing); }
[data-view="board"] .card[data-status="decide"] { border-color: color-mix(in srgb, var(--s-decide) 50%, var(--line)); }

/* ボードの列は灰色の帯にし、カードは題だけを出す。説明と出典は、カードを押して開いたときだけ出す。 */
.col { padding: 12px; }
.col h2 { border-bottom: 0; padding-bottom: 2px; }
.card { border-color: transparent; box-shadow: 0 1px 2px rgba(20, 30, 50, .12); }
.note, .src { display: none; }
.card.open .note, .card.open .src { display: block; }
.more { display: inline-block; }
.card.open .more { transform: rotate(90deg); }
/* 区分の名前はロードマップの見出しに出るので、状態で列を分けるボードのカードでは隠す。 */
.top .area { display: none; }
.top { justify-content: flex-start; }


/* ロードマップ: 横に日付、1つのタスクに1本の帯 */
main, main > div { min-width: 0; }
.gantt { overflow-x: auto; --label: 300px; }
.g-inner { position: relative; min-width: 900px; }
.g-head, .g-row { display: grid; grid-template-columns: var(--label) minmax(0, 1fr); }
.g-axis { position: relative; height: 60px; border-bottom: 1px solid var(--fg); }
.g-month { position: absolute; top: 2px; font-size: 13px; font-weight: 700; padding-left: 4px; }
.g-day { position: absolute; top: 22px; font-size: 11px; color: var(--muted); padding-left: 3px; font-variant-numeric: tabular-nums; }
.g-mile { position: absolute; bottom: 3px; transform: translateX(-50%); font-size: 11px; font-weight: 700; color: var(--accent); background: var(--bg); padding: 0 2px; font-variant-numeric: tabular-nums; }
.g-today-label { position: absolute; bottom: 3px; padding-left: 4px; font-size: 11px; font-weight: 700; color: var(--s-check); left: var(--today, 0%); }
.g-lines { position: absolute; top: 60px; bottom: 0; left: var(--label); right: 0; pointer-events: none; }
.g-week, .g-line, .g-today { position: absolute; top: 0; bottom: 0; width: 0; }
.g-week { border-left: 1px solid var(--line); opacity: .5; }
.g-line { border-left: 1px dashed var(--accent); opacity: .7; }
.g-today { border-left: 2px solid var(--s-check); left: var(--today, 0%); }
.g-group { font-size: 13px; font-weight: 700; padding: 16px 0 4px; color: var(--muted); position: sticky; left: 0; width: max-content; }
.g-row { cursor: pointer; border-bottom: 1px solid var(--line); min-height: 34px; align-items: stretch; }
.g-row:hover { background: var(--accent-soft); }
.g-label { display: flex; align-items: center; gap: 8px; padding: 6px 12px 6px 2px; min-width: 0; position: sticky; left: 0; background: var(--bg); z-index: 1; }
.g-row:hover .g-label { background: transparent; }
.g-label .st::before { width: 8px; height: 8px; }
.g-title { font-size: 13px; line-height: 1.45; }
.g-track { position: relative; }
.g-bar { position: absolute; top: 50%; height: 12px; transform: translateY(-50%); border-radius: 3px; background: currentColor; min-width: 8px; }
.g-bar.tent { background: transparent; border: 1.5px dashed currentColor; }
.g-who { position: absolute; top: 50%; transform: translateY(-50%); padding-left: 6px; font-size: 11px; color: var(--muted); white-space: nowrap; }
.g-note { padding: 6px 0 12px calc(2px + 16px); font-size: 13px; border-bottom: 1px solid var(--line); max-width: calc(var(--label) + 560px); position: sticky; left: 0; z-index: 1; background: var(--bg); }
.g-note p { margin: 0 0 4px; display: flex; flex-wrap: wrap; gap: 4px 12px; }
.g-note p + p { display: block; }
.g-span, .g-src { color: var(--muted); font-size: 12px; }
.g-label { background: var(--bg); }
@media (max-width: 560px) {
  .gantt { --label: 150px; }
  .g-inner { min-width: 760px; }
  .g-note { max-width: calc(100vw - 32px); }
}


@media (max-width: 900px) {
  .board { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stones { grid-template-columns: repeat(3, minmax(0, 1fr)); }
  .stones li:nth-child(4) { padding-left: 0; border-left: 0; }
}
@media (max-width: 560px) {
  body { padding-block: 24px 96px; }
  h1 { font-size: 22px; }
  .board { grid-template-columns: minmax(0, 1fr); gap: 24px; }
  .stones { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .stones li:nth-child(n) { padding-left: 0; border-left: 0; }
  .stones li:nth-child(even) { padding-left: 12px; border-left: 1px solid var(--line); }
}
@media (prefers-reduced-motion: reduce) { .more { transition: none; } }
</style>
</head>
<body>
<div class="page">
  <header>
    {{BRAND}}
    <h1>{{HEADING}}</h1>
    <p class="lead">{{UPDATED}}時点・全{{TOTAL}}件・{{UNTIL}}まで<b data-event="{{EVENT_ISO}}">あと{{DAYS_LEFT}}日</b></p>
  </header>

  <ol class="stones" aria-label="今後の日程">{{MILESTONES}}</ol>

  <div class="bar">
    <div class="views" role="group" aria-label="表示">
      <button type="button" data-view="board" aria-pressed="true">ボード</button>
      <button type="button" data-view="roadmap" aria-pressed="false">ロードマップ</button>
    </div>
    <div class="owners" role="group" aria-label="担当で絞り込む">{{OWNER_BUTTONS}}</div>
  </div>

  <main>
    <div class="board" data-for="board">{{BOARD}}</div>
    <div data-for="roadmap" hidden>{{ROADMAP}}</div>
  </main>
  <p class="note-tent" data-for="roadmap" hidden>点線の帯は、日付がまだ案の作業です。行を押すと説明が開きます。</p>
</div>


<script>
(() => {
  const root = document.documentElement;
  const DAY = 86400000;
  const today = new Date(); today.setHours(0, 0, 0, 0);
  const daysTo = iso => Math.round((new Date(iso + "T00:00:00") - today) / DAY);
  const leftText = (n, past) => n > 0 ? `あと${n}日` : n === 0 ? "今日" : past;
  const ev = document.querySelector("[data-event]");
  if (ev) ev.textContent = leftText(daysTo(ev.dataset.event), "終了");
  document.querySelectorAll(".stones li").forEach(li => {
    const n = daysTo(li.dataset.date);
    li.querySelector(".stone-left").textContent = leftText(n, "済み");
    li.style.opacity = n < 0 ? ".45" : "";
  });
  document.querySelectorAll("[data-until]").forEach(el => { el.textContent = leftText(daysTo(el.dataset.until), "過ぎた"); });

  const params = new URLSearchParams(location.search);
  const state = {
    view: params.get("view") === "roadmap" ? "roadmap" : "board",
    owner: "",
  };
  const save = () => {
    const q = new URLSearchParams(location.search);
    q.set("view", state.view);
    try { history.replaceState(null, "", `${location.pathname}?${q}`); } catch (e) {}
  };
  const apply = () => {
    root.dataset.view = state.view;
    document.querySelectorAll("[data-for]").forEach(el => { el.hidden = el.dataset.for !== state.view; });
    document.querySelectorAll(".views button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === state.view)));
    document.querySelectorAll(".owners button").forEach(b => b.setAttribute("aria-pressed", String(b.dataset.owner === state.owner)));
    document.querySelectorAll(".col").forEach(col => {
      let shown = 0;
      col.querySelectorAll(".card").forEach(c => {
        const ok = !state.owner || JSON.parse(c.dataset.owners).includes(state.owner);
        c.hidden = !ok;
        if (ok) shown++;
      });
      col.querySelector("[data-count]").textContent = shown;
      col.querySelector(".none").hidden = shown > 0;
    });
    const groupsShown = new Set();
    document.querySelectorAll(".g-row").forEach(r => {
      const ok = !state.owner || JSON.parse(r.dataset.owners).includes(state.owner);
      r.hidden = !ok;
      if (!ok) r.nextElementSibling.hidden = true;
      else { r.nextElementSibling.hidden = r.getAttribute("aria-expanded") !== "true"; groupsShown.add(r.dataset.group); }
    });
    document.querySelectorAll(".g-group").forEach(g => { g.hidden = !groupsShown.has(g.dataset.group); });
  };
  const inner = document.querySelector(".g-inner");
  if (inner) {
    const pos = Math.max(0, Math.min(100, daysTo(inner.dataset.first) * -100 / Number(inner.dataset.total) + 50 / Number(inner.dataset.total)));
    inner.style.setProperty("--today", `${pos}%`);
  }
  document.querySelectorAll(".g-row").forEach(r => {
    const flip = () => { const open = r.getAttribute("aria-expanded") !== "true"; r.setAttribute("aria-expanded", String(open)); r.nextElementSibling.hidden = !open; };
    r.addEventListener("click", flip);
    r.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); flip(); } });
  });
  document.querySelectorAll(".views button").forEach(b => b.addEventListener("click", () => { state.view = b.dataset.view; apply(); save(); }));
  document.querySelectorAll(".owners button").forEach(b => b.addEventListener("click", () => { state.owner = b.dataset.owner; apply(); }));
  const toggle = c => { const open = !c.classList.contains("open"); c.classList.toggle("open", open); c.setAttribute("aria-expanded", String(open)); };
  document.querySelectorAll(".card").forEach(c => {
    c.addEventListener("click", () => toggle(c));
    c.addEventListener("keydown", e => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); toggle(c); } });
  });
  apply();
})();
</script>
</body>
</html>
"""


def main() -> int:
    parser = argparse.ArgumentParser(description="タスクのYAMLから共有用のページを作る")
    parser.add_argument("src", help="タスクのYAML")
    parser.add_argument("--out", default="out/index.html", help="書き出すHTML(既定: out/index.html)")
    args = parser.parse_args()
    data = yaml.safe_load(Path(args.src).read_text(encoding="utf-8"))
    problems = check(data)
    if problems:
        print("\n".join(problems), file=sys.stderr)
        return 1
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render(data), encoding="utf-8", newline="\n")
    print(f"{out}に書き出した({len(data['tasks'])}件のタスク)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
