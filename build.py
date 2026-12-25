"""タスクのYAMLから、人と共有する1枚のHTMLのページを作る。

    python build.py <タスクのYAML> [--out out/index.html]
    python build.py <タスクのYAML> --serve [--port 8793]

ページは静的で、タスクをボード(状態の列)とロードマップ(日付の軸の帯)の2通りでHTMLに書き込む。
見方の切り替え・担当での絞り込み・残りの日数の計算は、ページの中のスクリプトでする。

--serveは、同じボードを手元(127.0.0.1)のサーバーで出し、検討中とToDoのカードを
ドラッグで並べ替えられるようにする。並べ替えた順は、YAMLのorderの行だけを書き換えて保存する。
"""

from __future__ import annotations

import argparse
import hashlib
import os
import re
import socket
import base64
import datetime as dt
import html
import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import yaml

WEEKDAYS = "月火水木金土日"

STATUS = {
    "consider": "検討中",
    "waiting": "待ち",
    "todo": "ToDo",
    "check": "要確認",
    "doing": "作業中",
}

#: How a task ended, for the `ended:` list (shown folded under the board).
ENDED = {
    "done": "完了",
    "skipped": "見送り",
}
#: The name of an ended task's `reason`, after its mark.
ENDED_REASON = {
    "done": "完了のメモ",
    "skipped": "見送りの理由",
}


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


def range_text(start: dt.date, end: dt.date) -> str:
    """A date range, short: the second month is left out within one month
    (12/1〜13); a range across months names both (12/28〜1/3)."""
    if start == end:
        return f"{start.month}/{start.day}"
    if (start.year, start.month) == (end.year, end.month):
        return f"{start.month}/{start.day}〜{end.day}"
    return f"{start.month}/{start.day}〜{end.month}/{end.day}"


#: The roadmap's section for tasks joined by blocked_by (not a group id in the YAML).
CHAIN = "__chain"


def linked_bundles(tasks: list[dict], start_of) -> list[list[dict]]:
    """The tasks joined by blocked_by, in bundles (each a connected set),
    each bundle in an order that puts a task after what it waits on (ties:
    earlier start first), the bundles by their first task's start."""
    by_title = {t["title"]: t for t in tasks}
    parent = {t["title"]: t["title"] for t in tasks}

    def find(x: str) -> str:
        while parent[x] != x:
            x = parent[x]
        return x

    edges = [(b, t["title"]) for t in tasks for b in t.get("blocked_by") or []]
    for a, b in edges:
        parent[find(a)] = find(b)
    groups: dict[str, list[str]] = {}
    for title in {x for e in edges for x in e}:
        groups.setdefault(find(title), []).append(title)
    bundles = []
    for members in groups.values():
        inside = set(members)
        need = {m: sum(1 for b in by_title[m].get("blocked_by") or [] if b in inside) for m in members}
        ready = [m for m in members if need[m] == 0]
        out = []
        while ready:
            ready.sort(key=lambda m: start_of(by_title[m]))
            m = ready.pop(0)
            out.append(by_title[m])
            for a, b in edges:
                if a == m and b in inside:
                    need[b] -= 1
                    if need[b] == 0:
                        ready.append(b)
        bundles.append(out)
    return sorted(bundles, key=lambda b: start_of(b[0]))


def gantt(data: dict, ordered: list[dict], groups: dict[str, str]) -> str:
    updated = as_date(data["updated"])
    event = as_date(dt.datetime.fromisoformat(str(data["event"])))
    periods = periods_of(data)
    spans = [span_of(t, periods)[:2] for t in ordered]
    stones = [as_date(s["date"]) for s in data.get("milestones", [])]
    # 軸はupdatedから。それより前に終わった作業と、過ぎた節目があれば、見えるようにそこから始める。
    first = min([updated, *stones, *(start for start, end in spans if end < updated)])
    # 当日の節目の日付が右端で切れないよう、軸を当日(後の節目があればその日)の2日後まで延ばす。
    last = max([max([event, *stones]) + dt.timedelta(days=3),
                *(day + dt.timedelta(days=1) for day in [updated, *(end for _, end in spans)])])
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

    def row(task: dict, gid: str, origin: str = "", first_of_bundle: bool = False) -> str:
        """One task's row and its note. The owners sit by the title (the bar's
        right end is where the links to later tasks leave); on a phone the
        title column is hidden and the title is shown above the bar."""
        start, end, tent = span_of(task, periods)
        left, width = pct(start), pct(end + dt.timedelta(days=1)) - pct(start)
        text = "".join(line.strip() for line in str(task.get("note", "")).splitlines())
        src = f'<span class="g-src">{esc(task["source"])}</span>' if task.get("source") else ""
        span_text = range_text(start, end)
        tag = f'<span class="g-origin">{esc(origin)}</span>' if origin else ""
        faces = who(task["owner"])
        return (
            f'<div class="g-row{" bundle-start" if first_of_bundle else ""}" id="r-{TASK_INDEX[task["title"]]}"'
            f' tabindex="0" role="button" aria-expanded="false" data-group="{esc(gid)}"'
            f' data-blocked="{esc(json.dumps([TASK_INDEX[b] for b in task.get("blocked_by") or []]))}"'
            f' data-owners="{esc(json.dumps(task["owner"], ensure_ascii=False))}">'
            f'<div class="g-label"><span class="st s-{task["status"]}" title="{STATUS[task["status"]]}"></span>'
            f'<span class="g-title">{esc(task["title"])}'
            f'{wait_mark(task)}{tag}{after_mark(task)}{faces}</span></div>'
            f'<div class="g-track"><span class="g-bar s-{task["status"]}{" tent" if tent else ""}"'
            f' style="left:{left}%;width:{width}%" title="{esc(span_text)}"></span>'
            f'<span class="g-side-title" aria-hidden="true" style="left:{max(0.0, left)}%">{faces}{esc(task["title"])}{after_mark(task)}</span>'
            f'</div></div>'
            f'<div class="g-note" hidden><p><span class="st s-{task["status"]}">{STATUS[task["status"]]}</span>'
            f'<span class="g-span">{esc(span_text)}{"(案)" if tent else ""}</span>'
            f'{effort_span(task, "g-span") if task.get("effort") else ""}{src}'
            # In the opened note, not the label: the label column is narrow on a phone.
            f'{copy_button(task["title"])}</p>'
            f'{blocked_line(task, "r")}'
            f'{f"<p>{note_html(text)}</p>" if text else ""}</div>'
        )

    # Tasks joined by blocked_by come first, each bundle together, a task
    # after what it waits on; the page draws the links between their bars.
    rows = []
    bundles = linked_bundles(ordered, lambda t: span_of(t, periods)[0])
    if bundles:
        rows.append(f'<div class="g-group" data-group="{CHAIN}">順番のある作業</div>')
        for bundle in bundles:
            for k, task in enumerate(bundle):
                rows.append(row(task, CHAIN, groups[task["group"]], k == 0))
    bundled = {t["title"] for b in bundles for t in b}
    for gid, title in groups.items():
        items = [t for t in ordered if t["group"] == gid and t["title"] not in bundled]
        if not items:
            continue
        items.sort(key=lambda t: span_of(t, periods)[0])
        rows.append(f'<div class="g-group" data-group="{esc(gid)}">{esc(title)}</div>')
        rows.extend(row(task, gid) for task in items)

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
    efforts = data.get("efforts")
    effort_ids: list = []  # a list: an id written as a list or map must not break the check
    if efforts is not None and not isinstance(efforts, list):
        problems.append("effortsはid・labelの組の配列にする")
    else:
        for e in efforts or []:
            if not (isinstance(e, dict) and e.get("id") and e.get("label")):
                problems.append(f"effortsの{e!r}: id・labelが要る")
            elif e["id"] in effort_ids:
                problems.append(f"effortsにid「{e['id']}」が2回ある")
            else:
                effort_ids.append(e["id"])
    stone_ids: list = []  # the milestones' ids
    after_ids: list = []  # those with an after_label (tasks can wait until after them)
    for s in data.get("milestones") or []:
        if not isinstance(s, dict) or s.get("id") is None:
            continue
        if s["id"] in stone_ids:
            problems.append(f"milestonesにid「{s['id']}」が2回ある")
            continue
        stone_ids.append(s["id"])
        if s.get("after_label"):
            after_ids.append(s["id"])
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
        effort = task.get("effort")
        if effort is not None and effort not in effort_ids:
            problems.append(f"{where}: effortの「{effort}」がeffortsに無い(effortsのidを書く)")
        after = task.get("after")
        if after is not None and after not in stone_ids:
            problems.append(f"{where}: afterの「{after}」がmilestonesのidに無い(待てる先の節目のidを書く)")
        elif after is not None and after not in after_ids:
            problems.append(f"{where}: afterの節目「{after}」にafter_labelが無い(milestonesのその節目にafter_labelを書く)")
        blockers = task.get("blocked_by", [])
        if not isinstance(blockers, list):
            problems.append(f"{where}: blocked_byは配列にする")
            continue
        titles = [t.get("title") for t in data.get("tasks", [])]
        for b in blockers:
            if b == task.get("title"):
                problems.append(f"{where}: blocked_byに自分の題がある")
            elif b not in titles:
                problems.append(f"{where}: blocked_byの「{b}」がtasksに無い(済んで消したなら、ここからも消す)")
    # A loop (A waits on B, B on A) has no order to draw in.
    waits = {t.get("title"): [b for b in t.get("blocked_by") or [] if isinstance(t.get("blocked_by"), list)]
             for t in data.get("tasks", [])}
    state: dict[str, int] = {}

    def loops(x: str) -> bool:
        state[x] = 1
        for b in waits.get(x, []):
            if state.get(b) == 1 or (b in waits and state.get(b) is None and loops(b)):
                return True
        state[x] = 2
        return False

    for title in waits:
        if state.get(title) is None and loops(title):
            problems.append(f"blocked_byが輪になっている(「{title}」から)")
            break
    ended = data.get("ended")
    if ended is not None and not isinstance(ended, list):
        problems.append("endedはtitle・result・dateの組の配列にする")
    else:
        for i, e in enumerate(ended or [], 1):
            where = f"endedの{i}番目({e.get('title', '?') if isinstance(e, dict) else e!r})"
            if not isinstance(e, dict) or not e.get("title"):
                problems.append(f"{where}: titleが要る")
                continue
            if e.get("result") not in ENDED:
                problems.append(f"{where}: resultは{'・'.join(ENDED)}のどれか")
            if not as_date(e.get("date")):
                problems.append(f"{where}: dateが要る(終わった日)")
    order = data.get("order")
    if order is not None and not isinstance(order, list):
        problems.append("orderは題の配列にする")
    elif order:
        titles = {t.get("title") for t in data.get("tasks", [])}
        seen: set[str] = set()
        for entry in order:
            if not isinstance(entry, str):
                problems.append(f"orderの{entry!r}: 題(文字列)にする")
            elif entry in seen:
                problems.append(f"orderに「{entry}」が2回ある")
            elif entry not in titles:
                problems.append(f"orderの「{entry}」がtasksに無い(題を変えたなら、orderの題も直す。済んで消したなら、orderからも消す)")
            else:
                seen.add(entry)
    return problems


def ranked(data: dict, ordered: list[dict]) -> list[dict]:
    """The tasks by importance: those in `order` first, in its order, then
    the rest in `ordered` (group, then end date)."""
    rank = {title: i for i, title in enumerate(data.get("order") or [])}
    listed = sorted((t for t in ordered if t["title"] in rank), key=lambda t: rank[t["title"]])
    return listed + [t for t in ordered if t["title"] not in rank]


COPY_ICON = (
    '<svg class="idle" viewBox="0 0 16 16" aria-hidden="true"><rect x="5" y="5" width="8" height="9" rx="1.5"'
    ' fill="none" stroke="currentColor" stroke-width="1.4"/><path d="M3 10.5V3.5A1.5 1.5 0 0 1 4.5 2H10"'
    ' fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"/></svg>'
    '<svg class="done" viewBox="0 0 16 16" aria-hidden="true"><path d="M3 8.5l3.2 3L13 4.5" fill="none"'
    ' stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>'
)


#: Each owner's icon as a data URI, from the YAML's `people` (name: image
#: file, relative to the YAML). Owners without one are shown by name.
PEOPLE: dict[str, str] = {}

IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


def load_people(data: dict, base: Path) -> list[str]:
    """Reads the YAML's `people` into PEOPLE; returns what is wrong with it."""
    PEOPLE.clear()
    problems = []
    for name, file in (data.get("people") or {}).items():
        image = base / str(file)
        kind = IMAGE_TYPES.get(image.suffix.lower())
        if kind is None or not image.is_file():
            problems.append(f"peopleの{name}: 画像が無いか、種類が分からない({image})")
            continue
        PEOPLE[str(name)] = f"data:{kind};base64,{base64.b64encode(image.read_bytes()).decode()}"
    return problems


def icon_of(name: str) -> str:
    """The owner's icon before the name (the name says who; the icon is extra)."""
    return f'<img class="av" src="{PEOPLE[name]}" alt="">' if name in PEOPLE else ""


def who(owners: list[str]) -> str:
    """The owners: an icon each where `people` gives one, else the name."""
    parts = [
        f'<img class="av" src="{PEOPLE[name]}" alt="{esc(name)}" title="{esc(name)}">'
        if name in PEOPLE
        else f'<span class="who-name">{esc(name)}</span>'
        for name in owners
    ]
    return f'<span class="who">{"".join(parts)}</span>'


def note_html(text: str) -> str:
    """A note, escaped, with each person in `people` as a chip: the icon
    before the name. The name stays (the note is read as sentences)."""
    html = esc(text)
    if not PEOPLE:
        return html
    names = sorted((esc(n) for n in PEOPLE), key=len, reverse=True)
    by_escaped = {esc(n): n for n in PEOPLE}

    def chip(m: re.Match) -> str:
        pre, name = m.group(1), m.group(2)
        mention = f'<span class="mention">{icon_of(by_escaped[name])}{name}</span>'
        # An opening bracket just before stays on the chip's line, not
        # alone at the end of the line above (the chip does not break).
        return f'<span class="nb">{pre}{mention}</span>' if pre else mention

    return re.sub(f"([(（「]?)({'|'.join(re.escape(n) for n in names)})", chip, html)


def copy_button(title: str) -> str:
    """The button that copies a task's title, to name the task to someone."""
    return (
        f'<button type="button" class="copy" data-copy="{esc(title)}" title="題をコピー"'
        f' aria-label="「{esc(title)}」の題をコピー">{COPY_ICON}</button>'
    )


#: Each task's place on the page (its index in the YAML), for the links
#: from a blocked task to the tasks it waits on. Set by render().
TASK_INDEX: dict[str, int] = {}
TASK_STATUS: dict[str, str] = {}
#: For each task, the tasks that list it in their `blocked_by`. Set by render().
FOLLOWERS: dict[str, list[str]] = {}
#: The YAML's `efforts`: each id's label (how long a task takes). Set by render().
EFFORTS: dict[str, str] = {}
#: What the efforts measure, shown before the legend and in each card's read-out name
#: (`page.effort_name`). Set by render().
EFFORT_NAME: list[str] = ["かかる時間"]
#: Whether the YAML has `order` (the 検討中 and ToDo columns are then in order of
#: priority, and their headings say so). Set by render().
HAS_ORDER: list[bool] = [False]
#: The milestones a task can wait past (`after`): id -> {"label": the
#: after_label, "of": the milestone's label, "part": 1, 2, ... by date}. Set by render().
AFTER: dict[str, dict] = {}

#: The statuses whose cards are split on the board: those with `after` below the
#: rest, in a part of their own per milestone. 作業中 and 要確認 (on top of the
#: ToDo column) are already being done, so they are not split.
AFTER_SPLIT = ("consider", "todo")


def after_part(task: dict) -> int:
    """The task's part on the board: 0 for the tasks needed first, else the
    place (by date) of the milestone it can wait past."""
    if task["status"] in AFTER_SPLIT and task.get("after"):
        return AFTER[task["after"]]["part"]
    return 0


def wait_mark(task: dict) -> str:
    """The small mark of a task whose 先行タスク are not done yet. A finished task is
    deleted from the YAML (and from blocked_by), so any blocked_by left still waits."""
    if not task.get("blocked_by"):
        return ""
    n = len(task["blocked_by"])
    return f'<span class="wait-mark" title="先に済ませる作業(先行タスク)が{n}件残っている">先行待ち{n}</span>'


def after_mark(task: dict) -> str:
    """The small mark of a task that can wait until after a milestone."""
    if not task.get("after"):
        return ""
    a = AFTER[task["after"]]
    return f'<span class="after-mark" title="{esc(a["of"])}の後でよい">{esc(a["label"])}</span>'


def link_line(titles: list[str], prefix: str, label: str, cls: str) -> str:
    """Tasks as links that jump to them (`prefix` is "c" for the board's
    cards, "r" for the roadmap's rows), after a label. The words are those
    of common planning tools (先行タスク / 後続タスク)."""
    if not titles:
        return ""
    links = "".join(
        f'<a class="jump" href="#{prefix}-{TASK_INDEX[b]}" data-to="{TASK_INDEX[b]}">'
        f'<span class="st s-{TASK_STATUS[b]}" title="{STATUS[TASK_STATUS[b]]}"></span>{esc(b)}</a>'
        for b in titles
    )
    return f'<p class="blocked {cls}"><span class="blocked-tag">{label}</span><span class="jumps">{links}</span></p>'


def blocked_line(task: dict, prefix: str) -> str:
    """The tasks this one waits on (shown even on a closed card: that a task
    waits is what the reader needs first), then the tasks that wait on it
    (shown when opened)."""
    return (link_line(task.get("blocked_by") or [], prefix, "先行タスク", "before")
            + link_line(FOLLOWERS.get(task["title"], []), prefix, "後続タスク", "after"))


def effort_span(task: dict, cls: str) -> str:
    """How long the task takes, as bars of rising height: one bar per entry of
    `efforts`, filled up to this task's effort (light to heavy). The label is only
    the name read out and shown on hover, so the meta line stays short."""
    name = esc(f"{EFFORT_NAME[0]}: {EFFORTS[task['effort']]}")
    return f'<span class="{cls} effort" role="img" aria-label="{name}" title="{name}">{effort_bars(task["effort"])}</span>'


def effort_bars(effort: str) -> str:
    """The bars of one effort: one per entry of `efforts`, filled up to this one."""
    ids = list(EFFORTS)
    level = ids.index(effort) + 1
    return "".join(f'<i{" class=on" if i < level else ""}></i>' for i in range(len(ids)))


def effort_legend(tasks: list) -> str:
    """Next to the view switch: each effort's bars and label, so the cards' bars
    can be read. Empty when no task has an effort (the page is as before)."""
    if not any(t.get("effort") for t in tasks):
        return ""
    items = "".join(f'<span><span class="effort" aria-hidden="true">{effort_bars(e)}</span>{esc(label)}</span>'
                    for e, label in EFFORTS.items())
    # The name first, so the labels read as what they measure ("1時間以内" alone says nothing).
    return f'<p class="effort-legend"><b>{esc(EFFORT_NAME[0])}</b>{items}</p>'


#: On a card of the reorder page (--serve): says the card can be dragged.
GRIP = (
    '<svg class="grip" viewBox="0 0 10 18" aria-hidden="true">'
    + "".join(f'<circle cx="{x}" cy="{y}" r="1.4"/>' for y in (3, 9, 15) for x in (2.5, 7.5))
    + "</svg>"
)


def card(task: dict, periods: dict[str, dict], group: str = "", sortable: bool = False) -> str:
    """A card of the board. `group` is the group's title, put in the meta line
    where the column is not under group headings."""
    text = "".join(line.strip() for line in str(task.get("note", "")).splitlines())
    meta = [who(task["owner"])]
    start, end = as_date(task.get("start")), as_date(task.get("end"))
    # Whether a date is a plan is said once for the board (most are); the
    # end date lets the page mark a card whose end has passed.
    if start and end:
        when = range_text(start, end) if start != end else short_date(start)
    else:
        when = periods[task["when"]]["label"]
        end = periods[task["when"]]["end"]
    meta.append(f'<span class="when" data-end="{end.isoformat()}">{esc(when)}</span>')
    if task.get("effort"):
        # Next to the date, apart from the group's name: both say when and how long.
        meta.append(effort_span(task, "c-effort"))
    if task.get("blocked_by"):
        meta.append(wait_mark(task))
    if task.get("after"):
        meta.append(after_mark(task))
    if group:
        meta.append(f'<span class="grp">{esc(group)}</span>')
    if task.get("source"):
        meta.append(f'<span class="src">{esc(task["source"])}</span>')
    note = f'<p class="note">{note_html(text)}</p>' if text else ""
    keys = ' aria-keyshortcuts="Alt+ArrowUp Alt+ArrowDown"' if sortable else ""
    return (
        f'<article class="card" id="c-{TASK_INDEX[task["title"]]}" data-status="{task["status"]}" tabindex="0" role="button" aria-expanded="false"'
        f' data-owners="{esc(json.dumps(task["owner"], ensure_ascii=False))}"{keys}>'
        f'{GRIP if sortable else ""}'
        f'<div class="card-head"><h3>{esc(task["title"])}<span class="more" aria-hidden="true">›</span></h3>'
        f'{copy_button(task["title"])}</div>'
        f'{blocked_line(task, "c")}{note}<p class="meta">{"".join(meta)}</p></article>'
    )


#: The board's columns: (column key, the statuses in it). Work in progress and work to check
#: are few at a time, so they share the ToDo column, on top under their own heading, instead
#: of columns that are mostly empty.
BOARD_COLUMNS = [("consider", ["consider"]), ("waiting", ["waiting"]), ("todo", ["doing", "check", "todo"])]

#: The columns whose cards follow the YAML's `order` (most important first)
#: across groups; the others stay under their groups' names.
RANKED_COLUMNS = ("consider", "todo")


def columns(cols: list[tuple[str, str, list[dict]]], periods: dict[str, dict], groups: dict[str, str],
            sortable: bool = False) -> str:
    """The board. In RANKED_COLUMNS each card says its group; on the reorder
    page (`sortable`) each run of cards that can be reordered among itself
    is marked with data-sort."""
    out = []
    for key, title, items in cols:
        blocks: list[str] = []
        ranked_col = key in RANKED_COLUMNS
        sort_attr = " data-sort" if sortable and ranked_col else ""

        def cards_of(tasks: list[dict]) -> str:
            return "".join(card(x, periods, groups[x["group"]] if ranked_col else "", bool(sort_attr)) for x in tasks)

        # In-progress and to-check work first, each under its status as the heading.
        for status in ("doing", "check"):
            mine = [t for t in items if t["status"] == status and key != status]
            if mine:
                blocks.append(
                    f'<div class="area area-{status}"{sort_attr}><h3 class="area-name">{STATUS[status]}</h3>'
                    f'{cards_of(mine)}</div>'
                )
        rest = [t for t in items if t["status"] not in ("doing", "check") or key in ("doing", "check")]
        if ranked_col:
            # The tasks needed first, then each part of tasks that can wait past a milestone
            # under a line with the milestone's after_label. Each part is a run of its own:
            # a card is reordered within its part.
            parts: dict[int, list[dict]] = {}
            for t in rest:
                parts.setdefault(after_part(t), []).append(t)
            for part, mine in sorted(parts.items(), key=lambda p: p[0]):
                if part == 0:
                    blocks.append(f'<div class="area"{sort_attr}>{cards_of(mine)}</div>')
                else:
                    label = AFTER[mine[0]["after"]]["label"]
                    blocks.append(
                        f'<div class="area area-after"{sort_attr}>'
                        f'<p class="after-line"><span>{esc(label)}</span></p>{cards_of(mine)}</div>'
                    )
        else:
            # The cards under their group's name, said once per run of the group.
            run: list[dict] = []
            for i, t in enumerate(rest):
                run.append(t)
                if i + 1 == len(rest) or rest[i + 1]["group"] != t["group"]:
                    blocks.append(
                        f'<div class="area"><h3 class="area-name">{esc(groups[t["group"]])}</h3>'
                        f'{cards_of(run)}</div>'
                    )
                    run = []
        cards = "".join(blocks)
        out.append(
            f'<section class="col col-{key}"><h2><span class="st s-{key}" aria-hidden="true"></span><span class="t">{esc(title)}</span>'
            f'<span class="n" data-count>{len(items)}</span>'
            f'{"<span class=order-hint>優先度順</span>" if HAS_ORDER[0] and key in RANKED_COLUMNS else ""}</h2>'
            f'<div class="cards">{cards}</div><p class="none" hidden>なし</p></section>'
        )
    return "".join(out)


def ended_list(data: dict) -> str:
    """The tasks that ended (`ended:`), newest first, folded: each with how it
    ended (完了・見送り), the day, the reason, and what it said while open
    (its note as 補足, its group, owner and source) when kept."""
    groups = {g["id"]: g["title"] for g in data.get("groups", [])}
    rows = sorted(data.get("ended") or [], key=lambda e: as_date(e["date"]), reverse=True)

    def kept(e: dict) -> str:
        text = "".join(line.strip() for line in str(e.get("note", "")).splitlines())
        return f'<p class="end-note"><span class="end-label">補足</span>{note_html(text)}</p>' if text else ""

    def meta(e: dict) -> str:
        parts = []
        if isinstance(e.get("owner"), list) and e["owner"]:
            parts.append(who(e["owner"]))
        if e.get("group") in groups:
            parts.append(f'<span class="grp">{esc(groups[e["group"]])}</span>')
        if e.get("source"):
            parts.append(f'<span class="src">{esc(e["source"])}</span>')
        return "".join(parts)

    if not rows:
        return ""
    # Cards as the board's (its look, not its press: nothing is folded in them).
    items = "".join(
        f'<article class="end-card end-{esc(e["result"])}" data-ended="{esc(e["result"])}">'
        f'<p class="end-head"><span class="end-st">{ENDED[e["result"]]}</span>'
        f'<time datetime="{as_date(e["date"]).isoformat()}">{esc(short_date(as_date(e["date"])))}</time></p>'
        f'<h3>{esc(e["title"])}</h3>'
        # The reason in a band of the mark's colour, named after the mark.
        + (f'<div class="end-reason"><p class="end-label">{ENDED_REASON[e["result"]]}</p><p>{esc(e["reason"])}</p></div>'
           if e.get("reason") else "")
        + kept(e)
        + (f'<p class="meta">{meta(e)}</p>' if meta(e) else "")
        + "</article>"
        for e in rows
    )
    return (f'<details class="ended"><summary>終わったタスク<span class="n">{len(rows)}</span></summary>'
            f'<div class="end-cards">{items}</div></details>')


def render(data: dict, serve: dict | None = None) -> str:
    """The page. With `serve` ({"version": the YAML's version}), the reorder
    page of --serve: the same page with the cards of RANKED_COLUMNS draggable."""
    updated = as_date(data["updated"])
    event = dt.datetime.fromisoformat(str(data["event"]))
    tasks = data["tasks"]
    groups = {g["id"]: g["title"] for g in data["groups"]}
    group_order = [g["id"] for g in data["groups"]]
    periods = periods_of(data)
    ordered = sorted(tasks, key=lambda t: (group_order.index(t["group"]), span_of(t, periods)[1]))
    by_rank = ranked(data, ordered)
    # Filled afresh each time: --serve renders the page again on each change.
    for table in (TASK_INDEX, TASK_STATUS, FOLLOWERS, EFFORTS, AFTER):
        table.clear()
    EFFORTS.update({e["id"]: e["label"] for e in data.get("efforts") or []})
    EFFORT_NAME[0] = data.get("page", {}).get("effort_name", "かかる時間")
    HAS_ORDER[0] = bool(data.get("order"))
    waits = [s for s in data.get("milestones") or [] if s.get("id") is not None and s.get("after_label")]
    for part, s in enumerate(sorted(waits, key=lambda s: as_date(s["date"])), 1):
        AFTER[s["id"]] = {"label": s["after_label"], "of": s["label"], "part": part}
    # The board's order: the tasks that can wait past a milestone after the rest (by the
    # milestone's date), each part in the order of `order`. The reorder page saves this
    # same sequence, so the YAML's order reads as the board does.
    shown = sorted(by_rank, key=after_part)
    TASK_INDEX.update({t["title"]: i for i, t in enumerate(tasks)})
    TASK_STATUS.update({t["title"]: t["status"] for t in tasks})
    for t in tasks:
        for b in t.get("blocked_by") or []:
            FOLLOWERS.setdefault(b, []).append(t["title"])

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
            f'{icon_of(name)}{esc(name)}<span class="n">{count}</span></button>'
        )

    # ボードの列はBOARD_COLUMNSの順。検討中とToDoはorderの順、待ちは区分ごと。
    board_cols = [
        (key, STATUS[key], [t for t in (shown if key in RANKED_COLUMNS else ordered) if t["status"] in statuses])
        for key, statuses in BOARD_COLUMNS
    ]
    serve_state, serve_head, serve_body = "", "", ""
    board_note = "日付の多くはまだ案です。カードを押すと説明が開きます。"
    if serve is not None:
        state = {
            "version": serve["version"],
            "titles": [t["title"] for t in tasks],
            "sequence": [TASK_INDEX[t["title"]] for t in shown],
        }
        state_json = json.dumps(state, ensure_ascii=False).replace("</", "<\\/")
        serve_state = f'<script id="serve-state" type="application/json">{state_json}</script>'
        serve_head, serve_body = SERVE_CSS, SERVE_JS
        # Said only where the board has such a line (the page is otherwise as before).
        lines = list(dict.fromkeys(AFTER[t["after"]]["label"] for t in shown if after_part(t)))
        split_note = "・".join(f"「{esc(x)}」" for x in lines) + "の線を越えては動かせない。" if lines else ""
        board_note = (
            "ドラッグかAlt+↑↓で並べ替え。"
            + split_note
            + '<span class="saved" role="status" aria-live="polite" hidden></span>'
            '<span class="sr-only" aria-live="polite" data-moved></span>'
        )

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
        "{{BOARD}}": columns(board_cols, periods_of(data), groups, sortable=serve is not None),
        "{{ROADMAP}}": gantt(data, ordered, groups),
        "{{BOARD_NOTE}}": board_note,
        # The roadmap's dots and bars are colored by state: say which color is which,
        # for the states the list uses, then what a pale bar and a press do.
        "{{ROADMAP_NOTE}}": '<span class="state-legend">'
        + "".join(f'<span class="st s-{k}">{v}</span>' for k, v in STATUS.items() if any(t["status"] == k for t in tasks))
        + "</span>横棒が薄いのは、日付がまだ案の作業。行を押すと説明が出る。",
        "{{EFFORT_LEGEND}}": effort_legend(tasks),
        "{{SERVE_STATE}}": serve_state,
        # The marks' style only where a task has `after`, so a YAML without it makes the same page as before.
        "{{SERVE_HEAD}}": (AFTER_CSS if any(t.get("after") for t in tasks) else "")
        + (EFFORT_CSS if any(t.get("effort") for t in tasks) else "") + serve_head,
        "{{SERVE_BODY}}": serve_body,
        "{{ENDED}}": ended_list(data),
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
  --late: #b3261e; --s-consider: #a5760a; --s-waiting: #2f66b8; --s-todo: #687080; --s-check: #b9541a; --s-doing: #23845a;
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

.board { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 16px; align-items: start; }
/* Work in progress (and to check) on top of the ToDo column: the heading in the status's
   colour, and the card tinted with it (if it looks heavy with many cards, a ring in the
   colour instead: box-shadow: 0 0 0 2px var(--s-doing)). */
.area-doing .area-name { color: var(--s-doing); }
.area-check .area-name { color: var(--s-check); }
.card[data-status="doing"] { background: color-mix(in srgb, var(--s-doing) 12%, var(--surface)); }
.card[data-status="check"] { background: color-mix(in srgb, var(--s-check) 12%, var(--surface)); }
.col { display: grid; gap: 10px; min-width: 0; background: var(--lane); border-radius: 10px; }
.col h2 { margin: 0; font-size: 15px; display: flex; flex-wrap: wrap; align-items: baseline; gap: 4px 8px; padding-bottom: 8px; border-bottom: 2px solid var(--accent); }
.order-hint { margin-left: auto; font-size: 12px; font-weight: 400; color: var(--muted); }
.col h2 .sub { flex-basis: 100%; font-size: 12px; font-weight: 400; color: var(--muted); display: flex; gap: 8px; }
.cards { display: grid; gap: 14px; }
.area { display: grid; gap: 6px; }
.area-name { margin: 0; font-size: 12px; font-weight: 500; color: var(--muted); letter-spacing: .04em; }
.when.late { color: var(--late); font-weight: 700; }
.late-tag { margin-left: 6px; }
.none { margin: 0; color: var(--muted); font-size: 13px; }
.ended { margin-top: 28px; border-top: 1px solid var(--line, #ddd); padding-top: 14px; }
.ended summary { cursor: pointer; font-weight: 700; font-size: 15px; }
.ended summary .n { margin-left: 6px; color: var(--muted); font-weight: 400; }
.end-cards { margin-top: 12px; display: grid; gap: 14px; grid-template-columns: repeat(auto-fill, minmax(min(100%, 280px), 1fr)); }
.end-card { display: grid; gap: 6px; align-content: start; background: var(--surface); border-radius: 8px; padding: 12px 14px; box-shadow: 0 1px 2px rgba(20, 30, 50, .12); }
.end-card h3 { margin: 0; font-size: 14px; line-height: 1.55; font-weight: 700; }
.end-card { --end: var(--muted); }
.end-card.end-done { --end: #23845a; }
.end-card.end-skipped { --end: #8a6d1d; }
.end-head { margin: 0; display: flex; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); }
.end-card .meta { margin: 0; display: flex; flex-wrap: wrap; align-items: center; gap: 8px; font-size: 13px; color: var(--muted); }
.end-st { font-size: 12px; font-weight: 700; padding: 1px 8px; border-radius: 999px; color: var(--end); border: 1px solid var(--end); background: color-mix(in srgb, var(--end) 10%, transparent); }
.end-reason { border-left: 3px solid var(--end); background: color-mix(in srgb, var(--end) 8%, transparent); border-radius: 0 6px 6px 0; padding: 6px 10px; font-size: 13px; line-height: 1.6; }
.end-reason p { margin: 0; }
.end-reason .end-label { color: var(--end); font-weight: 700; font-size: 12px; }
.end-note { margin: 0; color: var(--muted); font-size: 13px; line-height: 1.6; }
.end-note .end-label { display: inline-block; margin-right: 6px; font-size: 12px; font-weight: 700; color: var(--muted); }
.end-card .src { display: block; }

.card { display: grid; gap: 4px; min-width: 0; background: var(--surface); border: 1px solid var(--line); border-radius: 8px; padding: 12px 14px; cursor: pointer; }
.st { display: inline-flex; align-items: center; gap: 5px; font-weight: 700; white-space: nowrap; }
.st::before { content: ""; width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
.card h3 { margin: 0; font-size: 14px; line-height: 1.55; font-weight: 700; }
.card-head { display: flex; align-items: flex-start; gap: 6px; }
.card-head h3 { flex: 1; min-width: 0; }
.copy { flex: none; display: inline-grid; place-items: center; width: 28px; height: 28px; margin: -3px -6px 0 0; padding: 0; border: 0; border-radius: 6px; background: transparent; color: var(--muted); cursor: pointer; }
.copy:hover { background: var(--accent-soft); color: var(--fg); }
.copy:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
.copy svg { width: 16px; height: 16px; }
.copy .done, .copy.copied .idle { display: none; }
.copy.copied .done { display: block; color: var(--accent); }
.more { display: none; margin-left: 4px; color: var(--muted); font-weight: 400; transition: transform .2s; }
.note { margin: 0; font-size: 13px; line-height: 1.7; opacity: .88; }
.meta { margin: 2px 0 0; display: flex; flex-wrap: wrap; gap: 2px 12px; font-size: 12px; color: var(--muted); }
.src { flex-basis: 100%; }
.s-consider { color: var(--s-consider); } .s-waiting { color: var(--s-waiting); }
.s-todo { color: var(--s-todo); } .s-check { color: var(--s-check); } .s-doing { color: var(--s-doing); }

/* ボードの列は灰色の帯にする。カードには題・担当・時期を出し、説明と出典はカードを押して開いたときだけ出す。 */
.col { padding: 12px; }
.col h2 { border-bottom: 0; padding-bottom: 2px; }
.card { border-color: transparent; box-shadow: 0 1px 2px rgba(20, 30, 50, .12); }
.note, .src { display: none; }
.card.open .note, .card.open .src { display: block; }
.more { display: inline-block; }
.card.open .more { transform: rotate(90deg); }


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
.g-row { cursor: pointer; min-height: 34px; align-items: stretch; }
.g-row:hover { background: var(--accent-soft); }
.g-label { display: flex; align-items: center; gap: 8px; padding: 6px 12px 6px 2px; min-width: 0; position: sticky; left: 0; background: var(--bg); z-index: 1; }
.g-row:hover .g-label { background: transparent; }
.g-label .st::before { width: 8px; height: 8px; }
.state-legend { display: inline-flex; flex-wrap: wrap; gap: 4px 14px; margin-right: 16px; }
.state-legend .st { font-weight: 500; }
.g-title { font-size: 13px; line-height: 1.45; }
.g-note .copy { margin: -4px 0 0; }
.g-track { position: relative; overflow: clip; }
.g-bar { position: absolute; top: 50%; height: 12px; transform: translateY(-50%); border-radius: 3px; background: currentColor; min-width: 8px; }
/* A date still a plan: a pale bar; a fixed date: the full colour (most are plans, so the fixed ones stand out). */
.g-bar.tent { background: color-mix(in srgb, currentColor 32%, var(--bg)); }
.g-who { position: absolute; top: 50%; transform: translateY(-50%); display: flex; align-items: center; padding-left: 6px; font-size: 11px; color: var(--muted); white-space: nowrap; }
.who { display: inline-flex; align-items: center; gap: 3px; }
.who + .when { margin-left: -4px; }
.av { width: 20px; height: 20px; border-radius: 50%; object-fit: cover; flex: none; background: var(--lane); }
.g-who .av { width: 18px; height: 18px; }
/* Inline, not flex: the name keeps the sentence's baseline; the icon is
   centred on the letters with vertical-align (measured at 13px). */
.mention { padding: 2px 5px 2px 2px; margin: 0 1px; border-radius: 999px; background: var(--lane); white-space: nowrap; }
.mention .av { display: inline-block; width: 15px; height: 15px; margin-right: 3px; vertical-align: -2px; }
.nb { white-space: nowrap; }
/* A task that waits on others: the line stays on the closed card. */
/* The label above, each task as a button across the full width below it
   (status dot, the title on one line cut with …, › to say it can be pressed). */
.blocked, .g-note p.blocked { margin: 2px 0 0; display: flex; flex-direction: column; align-items: stretch; gap: 4px; min-width: 0; font-size: 12px; line-height: 1.5; }
/* On a card, both lists show only when it is opened; the 先行待ち tag says how many wait. */
.card .blocked { display: none; }
.card.open .blocked { display: flex; }
.blocked-tag { align-self: flex-start; padding: 0 6px; border-radius: 4px; background: var(--lane); color: var(--muted); font-weight: 700; }
.jumps { display: flex; flex-direction: column; gap: 4px; min-width: 0; }
.jump { display: block; position: relative; padding: 2px 20px 2px 7px; border: 1px solid var(--line); border-radius: 6px; background: var(--bg); color: var(--fg); text-decoration: none; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.jump::after { content: "›"; position: absolute; right: 7px; top: 50%; transform: translateY(-52%); color: var(--muted); }
.jump:hover { border-color: var(--accent); }
/* The dot alone, inline: the flex .st would set its baseline at the dot's foot. */
.jump .st { display: inline-block; width: 7px; height: 7px; border-radius: 50%; background: currentColor; margin-right: 5px; vertical-align: 2px; }
.jump .st::before { content: none; }
.jump:focus-visible { outline: 2px solid var(--accent); outline-offset: 1px; }
/* One-line buttons are cut, not widening the card. */
.card { grid-template-columns: minmax(0, 1fr); }
.g-note p.blocked { margin: 2px 0 8px; max-width: 520px; }
/* A task whose 先行タスク are not done: a small solid tag (the after mark is a dashed box). */
.wait-mark { display: inline-block; align-self: center; padding: 0 5px; border-radius: 4px; font-size: 11px; line-height: 1.6; color: var(--fg); background: color-mix(in srgb, var(--muted) 18%, transparent); white-space: nowrap; }
.g-title .wait-mark { margin-left: 6px; }

/* Roadmap: the links between bars (drawn by the page), the owners and the
   group's name by the title; no lines in the title column. */
.links { position: absolute; top: 0; left: 0; pointer-events: none; overflow: visible; z-index: 0; }
.links path { fill: none; stroke: var(--muted); stroke-width: 1.5; stroke-linejoin: round; }
.links.focus path { opacity: .15; }
.links.focus path.hot { opacity: 1; stroke: var(--accent); stroke-width: 2; }
.g-row.linked { background: color-mix(in srgb, var(--accent) 5%, transparent); }
.g-row.linked .g-label { background: transparent; }
.g-row.linked .g-bar { box-shadow: 0 0 0 2px var(--accent); }
.links path.late { stroke: var(--late); }
.g-bar { z-index: 1; }
.g-label { z-index: 2; }
.g-row.bundle-start { margin-top: 18px; }
.g-group[data-group="__chain"] + .g-row.bundle-start { margin-top: 0; }
.g-origin { margin-left: 8px; font-size: 11px; color: var(--muted); white-space: nowrap; }
.g-title .who { margin-left: 6px; vertical-align: -3px; gap: 2px; }
.g-title .av, .g-side-title .av { width: 16px; height: 16px; }
.g-side-title { display: none; position: absolute; top: 5px; z-index: 1; padding: 0 4px 0 1px; font-size: 12px; line-height: 1.3; white-space: nowrap; color: var(--fg); background: var(--bg); }
.g-side-title .who { margin-right: 4px; vertical-align: -3px; gap: 2px; }
.flash { animation: flash 1.6s ease-out; }
@keyframes flash { 0%, 30% { box-shadow: 0 0 0 3px var(--accent); } 100% { box-shadow: 0 0 0 3px transparent; } }
@media (prefers-reduced-motion: reduce) { .flash { animation: none; outline: 2px solid var(--accent); } }
.owners .av { width: 18px; height: 18px; margin: -2px 0 -2px -4px; }
/* A row's note floats in a box under the row, over the chart, so the chart's lines
   do not break around it. Placed by the script; one open at a time. */
.g-note { position: absolute; z-index: 5; width: min(480px, calc(100vw - 48px)); box-sizing: border-box; padding: 10px 14px; font-size: 13px; background: var(--surface); border: 1px solid var(--line); border-radius: 10px; box-shadow: 0 8px 24px rgba(20, 30, 50, .14); }
.g-note p { margin: 0 0 4px; display: flex; flex-wrap: wrap; gap: 4px 12px; }
.g-note p + p { display: block; }
.g-span, .g-src { color: var(--muted); font-size: 12px; }
.g-label { background: var(--bg); }
@media (max-width: 560px) {
  /* No title column on a phone: the title above the bar, the bar and links below. */
  .gantt { --label: 0px; }
  .g-head, .g-row { grid-template-columns: minmax(0, 1fr); }
  .g-label, .g-label-h { display: none; }
  .g-side-title { display: block; }
  .g-row { min-height: 52px; }
  .g-bar { top: 35px; }
  .g-inner { min-width: 760px; }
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
</style>{{SERVE_HEAD}}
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
    </div>{{EFFORT_LEGEND}}
    <div class="owners" role="group" aria-label="担当で絞り込む">{{OWNER_BUTTONS}}</div>
  </div>

  <p class="note-tent" data-for="board">{{BOARD_NOTE}}</p>
  <p class="note-tent" data-for="roadmap" hidden>{{ROADMAP_NOTE}}</p>
  <main>
    <div class="board" data-for="board">{{BOARD}}</div>
    <div data-for="roadmap" hidden>{{ROADMAP}}</div>
  </main>
  {{ENDED}}
  {{SERVE_STATE}}
</div>


<script>
// A function, so the reorder page (--serve) can run it again after it replaces the page's contents.
function boot() {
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
  // A card whose end date has passed: its date in the warning colour, and said so for the screen reader.
  document.querySelectorAll(".when[data-end]").forEach(el => {
    if (daysTo(el.dataset.end) < 0) {
      el.classList.add("late");
      const tag = document.createElement("span");
      tag.className = "late-tag";
      tag.textContent = "過ぎた";
      el.append(tag);
    }
  });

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
      col.querySelectorAll(".area").forEach(a => { a.hidden = !a.querySelector(".card:not([hidden])"); });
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
  // Links from a task's bar to the bars of the tasks that wait on it: out
  // of the right end, into the start with an arrow; red when the later
  // task starts before the earlier one ends. Each task that others wait on
  // gets its own vertical lane, so lines from different tasks do not overlap.
  if (inner) {
    const NS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(NS, "svg");
    svg.classList.add("links");
    svg.setAttribute("aria-hidden", "true");
    inner.append(svg);
    const links = [];
    document.querySelectorAll(".g-row").forEach(r => {
      for (const id of JSON.parse(r.dataset.blocked || "[]")) {
        const from = document.getElementById("r-" + id);
        if (from) links.push([from.querySelector(".g-bar"), r.querySelector(".g-bar")]);
      }
    });
    const rounded = pts => {
      let d = `M${pts[0][0]} ${pts[0][1]}`;
      for (let k = 1; k < pts.length - 1; k++) {
        const [px, py] = pts[k - 1], [x, y] = pts[k], [nx, ny] = pts[k + 1];
        const l1 = Math.hypot(x - px, y - py), l2 = Math.hypot(nx - x, ny - y);
        const c = Math.min(5, l1 / 2, l2 / 2);
        if (!l1 || !l2) continue;
        d += ` L${x - (x - px) / l1 * c} ${y - (y - py) / l1 * c} Q${x} ${y} ${x + (nx - x) / l2 * c} ${y + (ny - y) / l2 * c}`;
      }
      const [lx, ly] = pts[pts.length - 1];
      return d + ` L${lx} ${ly}`;
    };
    const draw = () => {
      svg.replaceChildren();
      if (inner.closest("[hidden]")) return;
      const box = inner.getBoundingClientRect();
      svg.setAttribute("width", inner.scrollWidth);
      svg.setAttribute("height", inner.scrollHeight);
      const shown = links.filter(([a, b]) => a.getClientRects().length && b.getClientRects().length);
      const lane = new Map(), taken = [];
      [...new Set(shown.map(([a]) => a))]
        .map(a => [a, a.getBoundingClientRect().right - box.left])
        .sort((p, q) => p[1] - q[1])
        .forEach(([a, x0]) => {
          let x = x0 + 8;
          while (taken.some(t => Math.abs(t - x) < 6)) x += 6;
          taken.push(x);
          lane.set(a, x);
        });
      const turned = new Map();
      for (const [a, b] of shown) {
        const ra = a.getBoundingClientRect(), rb = b.getBoundingClientRect();
        const x1 = ra.right - box.left, y1 = ra.top + ra.height / 2 - box.top;
        const x2 = rb.left - box.left, y2 = rb.top + rb.height / 2 - box.top;
        const late = x2 < x1 - 1;  // the day after the end starts exactly at x1; allow rounding
        // Straight in where the later bar starts after the earlier one ends, even if the lane is further right.
        const xl = !late && x2 - x1 >= 6 ? Math.max(x1 + 3, Math.min(lane.get(a), x2 - 6)) : lane.get(a);
        let pts;
        if (x2 - xl >= 5) pts = [[x1, y1], [xl, y1], [xl, y2], [x2 - 1, y2]];
        else {
          const j = turned.get(b) || 0;
          turned.set(b, j + 1);
          const row = b.closest(".g-row").getBoundingClientRect();
          const ym = (y2 > y1 ? row.top + 4 + j * 5 : row.bottom - 4 - j * 5) - box.top;
          const xe = x2 - 8 - j * 5;
          pts = [[x1, y1], [xl, y1], [xl, ym], [xe, ym], [xe, y2], [x2 - 1, y2]];
        }
        const p = document.createElementNS(NS, "path");
        p.setAttribute("d", rounded(pts));
        const head = document.createElementNS(NS, "path");
        head.setAttribute("d", `M${x2 - 6} ${y2 - 4} L${x2 - 1} ${y2} L${x2 - 6} ${y2 + 4}`);
        if (late) { p.classList.add("late"); head.classList.add("late"); }
        p.dataset.from = head.dataset.from = a.closest(".g-row").id;
        p.dataset.to = head.dataset.to = b.closest(".g-row").id;
        svg.append(p, head);
      }
      mark();
    };
    // Pointing at a row (or moving the keyboard focus onto it) colors the arrows
    // into and out of that row and fades the others, so its links can be followed.
    let hot = null;
    const mark = () => {
      svg.classList.toggle("focus", hot !== null && svg.querySelector(`[data-from="${hot}"], [data-to="${hot}"]`) !== null);
      const linked = new Set();
      svg.querySelectorAll("path").forEach(p => {
        const on = p.dataset.from === hot || p.dataset.to === hot;
        p.classList.toggle("hot", on);
        if (on) linked.add(p.dataset.from === hot ? p.dataset.to : p.dataset.from);
      });
      // The rows at the other ends of those arrows stand out too.
      document.querySelectorAll(".g-row.linked").forEach(r => r.classList.remove("linked"));
      linked.forEach(id => document.getElementById(id)?.classList.add("linked"));
    };
    document.querySelectorAll(".g-row").forEach(r => {
      const on = () => { hot = r.id; mark(); };
      const off = () => { if (hot === r.id) { hot = null; mark(); } };
      r.addEventListener("mouseenter", on);
      r.addEventListener("mouseleave", off);
      r.addEventListener("focusin", on);
      r.addEventListener("focusout", off);
    });
    new ResizeObserver(draw).observe(inner);
    document.querySelectorAll(".views button, .owners button").forEach(b => b.addEventListener("click", () => requestAnimationFrame(draw)));
  }
  // A row's note opens as a box floating just under the row (one at a time), so the
  // chart is not pushed apart. It closes on a second press, a press elsewhere, Esc,
  // or following one of its links.
  const gantt = document.querySelector(".gantt");
  let openRow = null;
  const place = r => {
    const n = r.nextElementSibling;
    n.style.top = `${r.offsetTop + r.offsetHeight + 2}px`;
    n.style.left = `${(gantt ? gantt.scrollLeft : 0) + 12}px`;
  };
  const closeNote = focus => {
    if (!openRow) return;
    const r = openRow;
    openRow = null;
    r.setAttribute("aria-expanded", "false");
    r.nextElementSibling.hidden = true;
    if (focus) r.focus();
  };
  const openNote = r => {
    closeNote(false);
    openRow = r;
    r.setAttribute("aria-expanded", "true");
    r.nextElementSibling.hidden = false;
    place(r);
  };
  document.querySelectorAll(".g-row").forEach(r => {
    const flip = () => (openRow === r ? closeNote(false) : openNote(r));
    r.addEventListener("click", e => { if (!e.target.closest(".copy, .jump")) flip(); });
    r.addEventListener("keydown", e => { if (e.target === r && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); flip(); } });
    r.nextElementSibling.addEventListener("click", e => { if (openRow === r && e.target.closest(".jump")) closeNote(false); });
  });
  document.addEventListener("click", e => { if (openRow && !e.target.closest(".g-note, .g-row")) closeNote(false); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && openRow) closeNote(true); });
  window.addEventListener("resize", () => { if (openRow) place(openRow); });
  if (gantt) gantt.addEventListener("scroll", () => { if (openRow) place(openRow); });
  document.querySelectorAll(".views button").forEach(b => b.addEventListener("click", () => { state.view = b.dataset.view; apply(); save(); }));
  document.querySelectorAll(".owners button").forEach(b => b.addEventListener("click", () => { state.owner = b.dataset.owner; apply(); }));
  const toggle = c => { const open = !c.classList.contains("open"); c.classList.toggle("open", open); c.setAttribute("aria-expanded", String(open)); };
  document.querySelectorAll(".card").forEach(c => {
    c.addEventListener("click", e => { if (!e.target.closest(".copy, .jump")) toggle(c); });
    c.addEventListener("keydown", e => { if (e.target === c && (e.key === "Enter" || e.key === " ")) { e.preventDefault(); toggle(c); } });
  });
  // A link to a task to finish first: show it (clearing an owner filter
  // that hides it), open it, bring it to the middle and mark it briefly.
  document.querySelectorAll(".jump").forEach(a => a.addEventListener("click", e => {
    e.preventDefault();
    const id = a.dataset.to;
    const board = state.view === "board";
    const target = document.getElementById((board ? "c-" : "r-") + id);
    if (!target) return;
    if (target.hidden) { state.owner = ""; apply(); }
    if (board) { if (!target.classList.contains("open")) toggle(target); }
    else if (target.getAttribute("aria-expanded") !== "true") target.click();
    const still = matchMedia("(prefers-reduced-motion: reduce)").matches;
    target.scrollIntoView({ block: "center", behavior: still ? "auto" : "smooth" });
    target.focus({ preventScroll: true });
    target.classList.remove("flash");
    void target.offsetWidth;
    target.classList.add("flash");
    setTimeout(() => target.classList.remove("flash"), 1600);
  }));
  // The title to the clipboard; the icon shows a check for a moment.
  document.querySelectorAll(".copy").forEach(b => b.addEventListener("click", () => {
    const done = () => {
      b.classList.add("copied");
      setTimeout(() => b.classList.remove("copied"), 1200);
    };
    if (navigator.clipboard) navigator.clipboard.writeText(b.dataset.copy).then(done, () => {});
  }));
  apply();
}
boot();
</script>{{SERVE_BODY}}
</body>
</html>
"""


#: The style of the marks of tasks that can wait until after a milestone (`after`); only
#: in a page with such tasks.
EFFORT_CSS = """<style>
/* The effort: bars of rising height, the filled ones in the text color. The empty ones
   are mixed from the text color too, so they stay visible on the tinted 作業中/要確認 cards. */
.effort { display: inline-flex; align-self: center; align-items: flex-end; gap: 2px; height: 11px; }
.effort i { width: 4px; border-radius: 1px; background: color-mix(in srgb, currentColor 30%, transparent); }
.effort i:nth-child(1) { height: 5px; } .effort i:nth-child(2) { height: 8px; } .effort i:nth-child(n+3) { height: 11px; }
.effort i.on { background: currentColor; }
.g-note .effort { margin-right: 10px; vertical-align: -1px; }
/* The legend sits right after the view switch; the owners stay at the right end. */
.effort-legend { margin: 0 auto 0 4px; display: flex; gap: 14px; font-size: 12px; color: var(--muted); }
.effort-legend > span { display: inline-flex; align-items: center; gap: 5px; }
.effort-legend b { font-weight: 500; }
</style>"""

AFTER_CSS = """<style>
/* The mark on the card and the roadmap's row: the milestone's after_label in a small dashed box.
   On the board, a line with the after_label above the cards of the tasks that can wait. */
.after-mark { display: inline-block; align-self: center; padding: 0 5px; border: 1px dashed currentColor; border-radius: 4px; font-size: 11px; line-height: 1.5; color: var(--muted); white-space: nowrap; }
.g-title .after-mark { margin-left: 6px; }
.g-side-title .after-mark { margin-left: 4px; }
.after-line { margin: 4px 0 0; display: flex; align-items: center; gap: 8px; font-size: 12px; font-weight: 500; color: var(--muted); letter-spacing: .04em; }
.after-line::after { content: ""; flex: 1; border-top: 1px solid color-mix(in srgb, var(--muted) 45%, transparent); }
</style>"""

#: The reorder page's additions (--serve only; the published page has none).
SERVE_CSS = """<style>
/* The columns that can be reordered on a tint of the accent, so the page reads as the one that edits. */
.col-consider, .col-todo { background: color-mix(in srgb, var(--accent) 9%, var(--lane)); }
/* The grip in a slightly wider left padding (the title moves 6px right), level with the title's first line. */
[data-sort] > .card { position: relative; cursor: grab; padding-left: 20px; }
.grip { position: absolute; left: 6px; top: 15px; width: 8px; height: 16px; fill: var(--muted); touch-action: none; }
.card.dragging { z-index: 5; cursor: grabbing; box-shadow: 0 10px 28px rgba(20, 30, 50, .28); }
body.sorting, body.sorting * { cursor: grabbing !important; user-select: none; }
.saved { margin-left: 10px; color: var(--fg); font-weight: 700; }
.saved.error { color: var(--late); }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); white-space: nowrap; }
</style>"""

SERVE_JS = """<script>
// The reorder page (--serve). A card is dragged (or moved with Alt+Up/Down) within its run of
// cards; each move posts the whole order to the server, which writes it to the YAML's `order`.
// The page also follows changes of the YAML on disk, keeping the scroll and the opened cards.
(() => {
  let st = JSON.parse(document.getElementById("serve-state").textContent);
  let broken = false;  // the YAML on disk has problems: no reordering until it is fixed
  let saving = 0, saves = 0, gen = 0, refreshing = false, queue = Promise.resolve();
  let drag = null, suppress = false, hideTimer = 0;
  const say = (text, error = false) => {
    const el = document.querySelector(".saved");
    if (!el) return;
    clearTimeout(hideTimer);
    el.textContent = text;
    el.classList.toggle("error", error);
    el.hidden = false;
    if (!error) hideTimer = setTimeout(() => { el.hidden = true; }, 4000);
  };
  const idOf = card => Number(card.id.slice(2));
  const cardsIn = list => [...list.children].filter(el => el.classList.contains("card"));
  const sortable = card => !!(card && card.parentElement && card.parentElement.hasAttribute("data-sort"));

  const refresh = async () => {
    if (refreshing) return;
    refreshing = true;
    try {
      let res;
      try { res = await fetch("/", { cache: "no-store" }); }
      catch (e) { say("サーバーにつながらない", true); return; }
      const doc = new DOMParser().parseFromString(await res.text(), "text/html");
      const fresh = doc.querySelector(".page");
      if (!res.ok || !fresh || !doc.getElementById("serve-state")) {
        broken = true;
        st.version = res.headers.get("X-Version") || st.version;
        say("YAMLに誤りがある: " + [...doc.querySelectorAll("li")].map(li => li.textContent).join(" / "), true);
        return;
      }
      broken = false;
      const titleOf = el => st.titles[Number(el.id.slice(2))];
      const keep = {
        y: scrollY,
        open: [...document.querySelectorAll(".card.open")].map(titleOf),
        rows: [...document.querySelectorAll('.g-row[aria-expanded="true"]')].map(titleOf),
        owner: document.querySelector('.owners button[aria-pressed="true"]')?.dataset.owner || "",
        focus: document.activeElement?.classList.contains("card") ? titleOf(document.activeElement) : null,
      };
      document.querySelector(".page").innerHTML = fresh.innerHTML;
      st = JSON.parse(document.getElementById("serve-state").textContent);
      boot();
      const at = new Map(st.titles.map((t, i) => [t, i]));
      const find = (prefix, title) => at.has(title) ? document.getElementById(prefix + at.get(title)) : null;
      if (keep.owner) document.querySelector(`.owners button[data-owner="${CSS.escape(keep.owner)}"]`)?.click();
      keep.open.forEach(t => find("c-", t)?.click());
      keep.rows.forEach(t => find("r-", t)?.click());
      if (keep.focus) find("c-", keep.focus)?.focus({ preventScroll: true });
      scrollTo(0, keep.y);
    } finally { refreshing = false; }
  };

  const save = async () => {
    saving++;
    try {
      const res = await fetch("/api/order", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ version: st.version, order: st.sequence.map(i => st.titles[i]) }),
      });
      const body = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(body.error || `HTTP ${res.status}`);
      st.version = body.version;
      say("保存した");
    } catch (e) {
      // Back to the order the YAML holds; the moves queued after this one are dropped.
      gen++;
      await refresh();
      say(`保存できなかった: ${e.message}`, true);
    } finally { saving--; }
  };

  // The moved card goes just before the card now after it in its run (at the end of the
  // run: just after the card before it); every other task keeps its place in the order.
  const commit = card => {
    const id = idOf(card), run = cardsIn(card.parentElement).map(idOf), at = run.indexOf(id);
    if (run.length < 2) return;
    const seq = st.sequence.filter(x => x !== id);
    if (at < run.length - 1) seq.splice(seq.indexOf(run[at + 1]), 0, id);
    else seq.splice(seq.indexOf(run[at - 1]) + 1, 0, id);
    if (seq.every((x, i) => x === st.sequence[i])) return;
    st.sequence = seq;
    saves++;
    const g = gen;
    queue = queue.then(() => g === gen ? save() : undefined);
  };

  // Dragging: the card follows the pointer and the other cards of its run make room.
  const place = () => {
    const { card, list } = drag;
    card.style.transform = "";
    const top = drag.y - drag.grab, mid = top + card.offsetHeight / 2;
    const others = cardsIn(list).filter(c => c !== card && !c.hidden);
    const next = others.find(o => { const r = o.getBoundingClientRect(); return mid < r.top + r.height / 2; });
    if (next) { if (card.nextElementSibling !== next) next.before(card); }
    else if (others.length && card.previousElementSibling !== others[others.length - 1]) others[others.length - 1].after(card);
    card.style.transform = `translateY(${top - card.getBoundingClientRect().top}px)`;
  };
  // Near the window's top or bottom edge, the page scrolls, faster closer to the edge.
  const scrollLoop = () => {
    if (!drag || !drag.on) return;
    const edge = 56, y = drag.y;
    const v = y < edge ? -Math.ceil((edge - y) / 4) : y > innerHeight - edge ? Math.ceil((y - innerHeight + edge) / 4) : 0;
    if (v) { scrollBy(0, v); place(); }
    requestAnimationFrame(scrollLoop);
  };
  document.addEventListener("pointerdown", e => {
    if (e.button !== 0 || broken || drag) return;
    const card = e.target.closest(".card");
    if (!sortable(card) || e.target.closest(".copy, .jump, a, button")) return;
    // A finger on the card scrolls the page; it drags only from the grip.
    if (e.pointerType !== "mouse" && !e.target.closest(".grip")) return;
    drag = { card, list: card.parentElement, id: e.pointerId, x0: e.clientX, y0: e.clientY, y: e.clientY, on: false };
  });
  document.addEventListener("pointermove", e => {
    if (!drag || e.pointerId !== drag.id) return;
    drag.y = e.clientY;
    if (!drag.on) {
      if (Math.hypot(e.clientX - drag.x0, e.clientY - drag.y0) < 5) return;
      drag.on = true;
      drag.grab = drag.y0 - drag.card.getBoundingClientRect().top;
      drag.next = drag.card.nextElementSibling;
      drag.card.classList.add("dragging");
      document.body.classList.add("sorting");
      getSelection()?.removeAllRanges();
      try { drag.card.setPointerCapture(e.pointerId); } catch (_) {}
      requestAnimationFrame(scrollLoop);
    }
    e.preventDefault();
    place();
  });
  const end = (e, cancel) => {
    if (!drag || e.pointerId !== drag.id) return;
    const d = drag;
    drag = null;
    if (!d.on) return;
    d.card.classList.remove("dragging");
    d.card.style.transform = "";
    document.body.classList.remove("sorting");
    // The release is not a press: the card does not open.
    suppress = true;
    setTimeout(() => { suppress = false; }, 0);
    if (cancel) { if (d.next) d.next.before(d.card); else d.list.append(d.card); return; }
    commit(d.card);
  };
  document.addEventListener("pointerup", e => end(e, false));
  document.addEventListener("pointercancel", e => end(e, true));
  addEventListener("click", e => { if (suppress) { suppress = false; e.stopPropagation(); e.preventDefault(); } }, true);

  // Keyboard: Alt+Up/Down on a card moves it past the card above or below.
  document.addEventListener("keydown", e => {
    if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown") || broken || drag) return;
    const card = e.target;
    if (!(card instanceof Element) || !card.classList.contains("card") || !sortable(card)) return;
    e.preventDefault();
    const shown = () => cardsIn(card.parentElement).filter(c => !c.hidden);
    const others = shown(), to = others[others.indexOf(card) + (e.key === "ArrowUp" ? -1 : 1)];
    if (!to) return;
    if (e.key === "ArrowUp") to.before(card); else to.after(card);
    card.focus({ preventScroll: true });
    card.scrollIntoView({ block: "nearest" });
    const moved = document.querySelector("[data-moved]");
    if (moved) moved.textContent = `${shown().indexOf(card) + 1}番目に移した`;
    commit(card);
  });

  // The YAML changed on disk (edited, or saved by another tab): show it.
  const poll = async () => {
    if (saving || drag || refreshing || document.hidden) return;
    const before = saves;
    try {
      const res = await fetch("/api/version", { cache: "no-store" });
      const { version } = await res.json();
      if (saving || drag || saves !== before) return;
      if (version !== st.version) await refresh();
    } catch (e) {}
  };
  setInterval(poll, 1000);
  document.addEventListener("visibilitychange", poll);
})();
</script>"""


def file_version(raw: bytes) -> str:
    """The YAML's version for the reorder page: changes whenever a byte does."""
    return hashlib.sha256(raw).hexdigest()[:16]


def yaml_scalar(text: str) -> str:
    """A title as a YAML list item's value: as is where YAML reads it back the
    same, else double-quoted (a JSON string is a YAML double-quoted scalar)."""
    try:
        if yaml.safe_load(f"- {text}") == [text]:
            return text
    except yaml.YAMLError:
        pass
    return json.dumps(text, ensure_ascii=False)


def write_order(raw: bytes, titles: list[str]) -> bytes:
    """The YAML with its top-level `order` set to `titles`. Only the order
    block's lines change (inserted before `groups:` and the comment lines
    right above it, if there is none); every other byte, comment and line
    ending stays. Comments inside the block are not kept. Raises ValueError
    if the result would read differently apart from `order`."""
    bom = b"\xef\xbb\xbf" if raw.startswith(b"\xef\xbb\xbf") else b""
    text = raw[len(bom):].decode("utf-8")
    nl = "\r\n" if "\r\n" in text else "\n"
    lines = text.splitlines(keepends=True)
    items = [f"  - {yaml_scalar(t)}{nl}" for t in titles]
    start = next((i for i, line in enumerate(lines) if re.match(r"order:(\s|$)", line)), None)
    if start is not None:
        # The block: the key's line, then lines indented or starting with "- "; blank lines
        # count only when more of the block follows. A line at column 0 ends it.
        end = j = start + 1
        while j < len(lines):
            line = lines[j]
            if not line.strip():
                j += 1
            elif line[0] in " \t" or re.match(r"-(\s|$)", line):
                end = j = j + 1
            else:
                break
        head = lines[start]
        if re.fullmatch(r"order:[ \t]*(#.*)?", head.rstrip("\r\n")):
            # Block form: the key's line stays, with any comment on it.
            new = [head if head.endswith("\n") else head + nl] + items
        else:
            new = [f"order:{nl}"] + items
        if end == len(lines) and not lines[-1].endswith("\n"):
            new[-1] = new[-1].rstrip("\r\n")
        lines[start:end] = new
    else:
        block = [f"order:{nl}"] + items + [nl]
        g = next((i for i, line in enumerate(lines) if re.match(r"groups:(\s|$)", line)), None)
        if g is None:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += nl
            lines += [nl] + block[:-1]
        else:
            while g > 0 and lines[g - 1].startswith("#"):
                g -= 1
            lines[g:g] = block
    out = "".join(lines)
    old, new_data = yaml.safe_load(text), yaml.safe_load(out)
    rest = lambda d: {k: v for k, v in d.items() if k != "order"}  # noqa: E731
    if new_data.get("order") != titles or rest(old) != rest(new_data):
        raise ValueError("orderを書き換えると、ほかの値も変わってしまう")
    return bom + out.encode("utf-8")


class LocalServer(ThreadingHTTPServer):
    """127.0.0.1 only, and the port held alone (on Windows, SO_REUSEADDR
    would let a second server bind the same port)."""
    daemon_threads = True
    allow_reuse_address = False

    def server_bind(self) -> None:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def serve(src: Path, port: int) -> int:
    """The reorder page of `src` on http://127.0.0.1:<port>/ until Ctrl+C."""
    lock = threading.Lock()
    base = src.resolve().parent

    def load() -> tuple[bytes, str, dict | None, list[str]]:
        raw = src.read_bytes()
        version = file_version(raw)
        try:
            data = yaml.safe_load(raw.decode("utf-8-sig"))
            if not isinstance(data, dict):
                return raw, version, None, ["YAMLの一番上が項目の集まりでない"]
            return raw, version, data, check(data) + load_people(data, base)
        except (yaml.YAMLError, UnicodeDecodeError, AttributeError, KeyError, TypeError, ValueError) as e:
            return raw, version, None, [f"YAMLを読めない: {e}"]

    def host_ok(host: str | None) -> bool:
        """The names of 127.0.0.1 with the port: 127.0.0.1, localhost and *.localhost
        (which browsers send to this PC without asking DNS, so a page elsewhere cannot
        reach the server under a name of its own that points at 127.0.0.1)."""
        host = (host or "").lower()
        return host in (f"127.0.0.1:{port}", f"localhost:{port}") or bool(
            re.fullmatch(rf"[a-z0-9-]+(\.[a-z0-9-]+)*\.localhost:{port}", host))

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_) -> None:
            pass

        def send(self, code: int, body: bytes = b"", kind: str = "text/plain; charset=utf-8",
                 headers: dict | None = None) -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for k, v in (headers or {}).items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)

        def send_json(self, value: dict, code: int = 200) -> None:
            self.send(code, json.dumps(value, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8")

        def do_GET(self) -> None:
            if not host_ok(self.headers.get("Host")):
                return self.send(403)
            path = self.path.partition("?")[0]
            if path == "/api/version":
                return self.send_json({"version": file_version(src.read_bytes())})
            if path != "/":
                return self.send(404)
            with lock:
                raw, version, data, problems = load()
                if problems:
                    return self.send(500, problem_page(problems, version), "text/html; charset=utf-8",
                                     {"X-Version": version})
                page = render(data, {"version": version})
            self.send(200, page.encode("utf-8"), "text/html; charset=utf-8")

        def do_POST(self) -> None:
            if not host_ok(self.headers.get("Host")):
                return self.send(403)
            # Only the page's own requests: a page from elsewhere sends its own origin.
            origin = self.headers.get("Origin") or ""
            if not (origin.startswith("http://") and host_ok(origin[len("http://"):])):
                return self.send(403)
            if self.path != "/api/order":
                return self.send(404)
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self.send(415)
            length = int(self.headers.get("Content-Length") or 0)
            if length > 1_000_000:
                return self.send(413)
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                order = body["order"]
            except (ValueError, KeyError, TypeError):
                return self.send_json({"error": "送られた順を読めない"}, 400)
            with lock:
                raw, version, data, problems = load()
                if problems:
                    return self.send_json({"error": "YAMLに誤りがある"}, 409)
                if body.get("version") != version:
                    return self.send_json({"error": "YAMLがほかの所で書き換わった"}, 409)
                titles = [t["title"] for t in data["tasks"]]
                if (not isinstance(order, list) or not all(isinstance(t, str) for t in order)
                        or len(set(order)) != len(order) or sorted(order) != sorted(titles)):
                    return self.send_json({"error": "タスクの題が今のYAMLと合わない"}, 409)
                try:
                    out = write_order(raw, order)
                except ValueError as e:
                    return self.send_json({"error": str(e)}, 500)
                if out != raw:
                    tmp = src.with_name(src.name + ".ytodoy-tmp")
                    try:
                        tmp.write_bytes(out)
                        os.replace(tmp, src)
                    except OSError as e:
                        tmp.unlink(missing_ok=True)
                        return self.send_json({"error": f"YAMLに書き込めない: {e}"}, 500)
                    print(f"orderを保存した({dt.datetime.now():%H:%M:%S})", flush=True)
            self.send_json({"version": file_version(out)})

    try:
        server = LocalServer(("127.0.0.1", port), Handler)
    except OSError as e:
        print(f"ポート{port}を使えない: {e}", file=sys.stderr)
        return 1
    problems = load()[3]
    if problems:
        print("YAMLに誤りがある(直すと、ページが読み直す):\n" + "\n".join(problems), file=sys.stderr)
    print(f"並べ替えのページ: http://127.0.0.1:{port}/ (止めるにはCtrl+C)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def problem_page(problems: list[str], version: str) -> bytes:
    """The reorder page while the YAML has problems: them, and a check each
    second that loads the page again once the file changes."""
    items = "".join(f"<li>{esc(p)}</li>" for p in problems)
    return (
        '<!doctype html><html lang="ja"><meta charset="utf-8"><title>YAMLに誤りがある</title>'
        '<body style="font:14px/1.7 sans-serif;margin:32px">'
        f'<h1 style="font-size:18px">YAMLに誤りがあり、ページを作れない</h1><ul>{items}</ul>'
        '<p>直して保存すると、このページを読み直す。</p>'
        f'<script>setInterval(async () => {{ try {{ const r = await fetch("/api/version", {{ cache: "no-store" }});'
        f' if ((await r.json()).version !== "{version}") location.reload(); }} catch (e) {{}} }}, 1000);</script>'
    ).encode("utf-8")


def drop_old_page(src: Path, out: Path) -> None:
    """After a failed build: removes the page an earlier build left, which may
    be another project's, so that publish.sh does not publish it as this one's."""
    if out.is_file() and out.resolve() != src.resolve():
        out.unlink()
        print(f"ページを作れなかったため、前に書き出した{out}を消した", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="タスクのYAMLから共有用のページを作る")
    parser.add_argument("src", help="タスクのYAML")
    parser.add_argument("--out", default="out/index.html", help="書き出すHTML(既定: out/index.html)")
    parser.add_argument("--serve", action="store_true",
                        help="手元のサーバーでボードを出し、ドラッグでorderを並べ替えられるようにする")
    parser.add_argument("--port", type=int, default=8793, help="--serveのポート(既定: 8793)")
    args = parser.parse_args()
    if args.serve:
        return serve(Path(args.src), args.port)
    src, out = Path(args.src), Path(args.out)
    try:
        data = yaml.safe_load(src.read_text(encoding="utf-8"))
        problems = check(data) + load_people(data, src.resolve().parent)
        page = "" if problems else render(data)
    except Exception:
        drop_old_page(src, out)
        raise
    if problems:
        print("\n".join(problems), file=sys.stderr)
        drop_old_page(src, out)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8", newline="\n")
    print(f"{out}に書き出した({len(data['tasks'])}件のタスク)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
