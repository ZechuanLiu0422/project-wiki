"""Find possible promises. Only cited, reviewed records can enter the Q queue."""

import re
from collections import defaultdict

from core import ask, answer, date, digest, js, now, require, urgency
from lifecycle import phase

KINDS = {
    "self": "本人承诺",
    "assigned": "明确交办",
    "request": "外部请求",
    "waiting": "等待他人",
}
CUES = {
    "变更或结束": r"已(?:经)?(?:回复|答复|办理|确认完成)|撤销|取消|撤回|改到|延期|不[再用必]|无需|已(经)?(发|给|完成|提交)|cancelled|reschedul|already sent",
    "承诺": r"(?:会后|会议后|稍后|将|预计|答应|表示|承诺).{0,18}(?:回复|答复|反馈|发出|提交|提供|交付)|(?:will|shall) (?:reply|respond|send|deliver|provide)|我(们)?(会|将|来|负责|.{0,16}(给|提供|发|交))|(?:明天|后天|下周|本周|周[一二三四五六日天]|月底).{0,6}(?:给你|给您|发你|发您|回复你|交给)|承诺|答应|(?:I|we)(?:'ll| will)\b",
    "请求或交办": r"要求.{0,20}(?:提供|回复|提交|发出|下单|发起)|麻烦|(?:你|您|我|请.{1,10})负责|请.{0,24}(交|给|发|跟|更新|提供|确认|回复)|please|action item|could you",
    "期限": r"(?<!\d)(?:0?[1-9]|1[0-2])\s*[/月]\s*(?:0?[1-9]|[12]\d|3[01])(?!\d)|明天|后天|下周|周[一二三四五六日天]|本周|月底|截止|\d+月\d+日|\d{4}-\d\d-\d\d|tomorrow|next week|due by|by (?:mon|tue|wed|thu|fri|sat|sun)",
}


def signals(line):
    return [tag for tag, pattern in CUES.items() if re.search(pattern, line, re.I)]


def scan(raw):
    hits = []
    for i, line in enumerate(raw.splitlines(), 1):
        tags = signals(line)
        if tags:
            hits.append(dict(line=i, signals=tags, text=line.strip()[:240]))
    return dict(leads=hits, requires_source_review=True)


def validate(data, cited):
    if "x-pw-commitments" not in data:
        return
    rows = data["x-pw-commitments"]
    require(
        data["type"] in ("Topic", "Decision", "Reference")
        and data["x-pw-audience"] == "private"
        and isinstance(rows, list),
        "承诺仅记入私人主题、决定或参考页",
    )
    sources = {s["id"]: s for s in data["sources"]}
    seen = set()
    for row in rows:
        require(
            isinstance(row, dict)
            and set(row)
            <= {
                "key",
                "item",
                "round",
                "kind",
                "title",
                "owner",
                "due",
                "state",
                "source_id",
                "when",
            }
            and all(
                isinstance(row.get(k), str) and row[k].strip()
                for k in ("key", "item", "round", "title", "owner", "source_id")
            ),
            "承诺缺少事项、轮次、键、动作、责任人或依据",
        )
        sid = row["source_id"]
        require(
            sid in cited
            and sources[sid]["x-pw-kind"] != "agent-output"
            and sources[sid].get("author") != "agent",
            "承诺需要原始引证",
        )
        require(
            row.get("kind") in KINDS
            and row.get("state")
            in ("candidate", "withdrawn", "fulfilled", "historical"),
            "承诺类型或状态无效",
        )
        require(
            row["kind"] != "self"
            or (
                sources[sid].get("author") == "human:owner"
                and row["owner"] == "human:owner"
            ),
            "本人承诺须有本人原话",
        )
        require(
            row["kind"] != "waiting" or row["owner"] not in ("human:owner", "待确认"),
            "等待他人须写明等待对象",
        )
        if "due" in row:
            date(row["due"])
        if "when" in row:
            require(
                isinstance(row["when"], str)
                and row["when"].strip()
                and "due" not in row,
                "模糊期限仅保留原话",
            )
        key = identity(row)
        require(key not in seen, "同一承诺只保留一条现状，历史留在正文")
        seen.add(key)


def identity(row):
    return (
        "commitment/"
        + digest(
            js([row[k].strip().casefold() for k in ("item", "round", "key")]).encode()
        )[:24]
    )


class Review:
    def __init__(self):
        self.items = defaultdict(dict)
        self.tasks = set()

    def collect(self, name, data, body):
        if phase(data, date(now())) != "active":
            return
        if data["type"] == "Task":
            scope = data.get("x-pw-scope", {})
            self.tasks.add((scope.get("item"), scope.get("round"), data["title"]))
        for row in data.get("x-pw-commitments", []):
            key = identity(row)
            fields = {k: v for k, v in row.items() if k != "source_id"}
            rev = digest(js(fields).encode())[:24]
            item = self.items[key].setdefault(
                rev, dict(**fields, identity=key, revision=rev, refs=[])
            )
            item["refs"].append(name + "#" + row["source_id"])

    def current(self, q):
        versions = self.items.get(q["identity"], {})
        row = versions.get(q["revision"])
        return bool(
            len(versions) == 1
            and row
            and row["state"] == "candidate"
            and (row["item"], row["round"], row["title"]) not in self.tasks
        )

    def proposals(self, db, gaps, queue=False, *, allow_close=True):
        result = []
        for key, versions in self.items.items():
            old = db.execute(
                "select * from questions where identity=?", (key,)
            ).fetchone()
            if len(versions) != 1:
                gaps.append(
                    dict(
                        reason="承诺有冲突，核实改期或撤销",
                        identity=key,
                        refs=[r for v in versions.values() for r in v["refs"]],
                    )
                )
                continue
            row = next(iter(versions.values()))
            linked = (row["item"], row["round"], row["title"]) in self.tasks
            if linked or row["state"] != "candidate":
                if old and old["state"] not in ("closed", "ignored"):
                    prior = {
                        x[0]
                        for x in db.execute(
                            "select ref from evidence where q=?", (old["id"],)
                        )
                    }
                    if (
                        queue
                        and allow_close
                        and set(row["refs"]) - prior
                        and not linked
                        and row["state"] in ("withdrawn", "fulfilled")
                    ):
                        answer(db, str(old["id"]), old["revision"], "closed", js(row))
                    else:
                        gaps.append(
                            dict(
                                reason="核对已有任务或结束依据后处理候选",
                                identity=key,
                                refs=row["refs"],
                            )
                        )
                continue
            if (
                old
                and old["revision"] == row["revision"]
                and (
                    old["state"] in ("ignored", "closed", "executing")
                    or (old["state"] == "later" and date(old["wake"]) > date(now()))
                )
            ):
                continue
            due = row.get("due")
            row["urgency"] = urgency(due, date(now()))
            if queue:
                description = f'{KINDS[row["kind"]]} · {row["item"]}/{row["round"]} · {row["title"]} · {row["owner"]} · {due or row.get("when","未定期")}'
                row["question"] = ask(
                    db, key, description, row["refs"], row["revision"], due=due
                )
            result.append(row)
        return result


def confirm(root, c, db, a, data):
    from review import analyze

    require(
        not a.review_project
        and a.question
        and a.revision
        and a.expected == "new"
        and data["type"] == "Task"
        and data["status"] == "stable"
        and data["x-pw-audience"] == "private"
        and a.path.startswith("tasks/"),
        "候选只能在前台转成新私人任务",
    )
    q = db.execute(
        "select * from questions where id=?", (int(a.question.removeprefix("Q-")),)
    ).fetchone()
    require(
        q
        and (
            q["state"] in ("open", "executing")
            or (q["state"] == "later" and date(q["wake"]) <= date(now()))
        )
        and q["revision"] == a.revision,
        "候选已变化或已处理",
    )
    check = Review()
    _, _, _, errors, _, _ = analyze(root, c, set(), on_page=check.collect)
    rows = check.items.get(q["identity"], {})
    require(
        not errors and len(rows) == 1 and a.revision in rows,
        "承诺已变化、失效或存在冲突，请复核",
    )
    row = rows[a.revision]
    scope = data.get("x-pw-scope", {})
    import insights
    require(
        row["state"] == "candidate"
        and data["title"] == row["title"]
        and insights.first_due(data) == row.get("due")
        and all(row[k] == scope.get(k) for k in ("item", "round"))
        and (row["item"], row["round"], row["title"]) not in check.tasks
        and data["x-pw-owner"] != "待确认"
        and data["x-pw-state"]
        == ("awaiting_other" if row["kind"] == "waiting" else "open")
        and (
            data["x-pw-owner"] == row["owner"]
            or (
                row["kind"] == "request"
                and row["owner"] == "待确认"
                and data["x-pw-owner"] != "待确认"
            )
        )
        and data.get("x-pw-next"),
        "新任务须与候选的范围、责任、期限一致并注明下一步",
    )
    require(
        any(
            s["id"] == a.authorization
            and s.get("x-pw-confirm") == a.question + "@" + a.revision
            and s.get("author") == "human:owner"
            and s["x-pw-kind"] == "session"
            for s in data["sources"]
        ),
        "须有本人对该编号和版本的明确确认",
    )
    answer(db, a.question, a.revision, "closed", a.path + "#" + a.authorization)
