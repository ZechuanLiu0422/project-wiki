"""Derive private, reversible leads from active, cited project content."""

import re
from collections import defaultdict
from datetime import date as day
from core import date, zone, urgency, require, due_order
from lifecycle import phase
from changes import fact_phase
from language import current_lines, alias_pairs
import directory
import commitments
import source_index

TOPICS = {
    "项目目标": r"目标|旨在|为了|规划|立项|致力于|objective|goal",
    "成功标准": r"验收标准|验收条件|成功标准|达标|acceptance criteria",
    "当前阶段": r"目前|阶段|当前|正在|本轮|下一步|交期|进展|筹备|进行中",
    "项目历史": r"此前|过去|原计划|曾经|历史|由.+改为",
    "关键约束": r"必须|前提|仅限|不得|禁止|不代表|尚无|不能|最晚|限制|上限",
    "隐性规则": r"只跟进|另行指示|主动跟进|一律|惯例|明确交办|例外|仅按",
    "决策逻辑": r"由于|因为|因此|原因|取舍|否决|考虑到",
}
KINDS = {
    "internal": "内部跟进",
    "request": "对方要求",
    "waiting": "等对方",
    "commitment": "正式承诺",
    "estimate": "估计",
}
END = {"done", "cancelled", "superseded"}
DATE = re.compile(
    r"(?<![\d./])(?:(\d{4})\s*[-/.年]\s*)?(\d{1,2})\s*[/月-]\s*(\d{1,2})\s*日?(?![\d/])"
)


def validate(data, cited, evidence_key):
    if "x-pw-milestones" not in data:
        return
    rows = data["x-pw-milestones"]
    require(
        data["type"] == "Task" and isinstance(rows, list) and rows,
        "任务节点列表不可为空",
    )
    sources = {s["id"]: s for s in data["sources"]}
    seen = set()
    for m in rows:
        require(
            isinstance(m, dict)
            and all(
                isinstance(m.get(k), str) and m[k].strip()
                for k in ("id", "label", "source_id", "state", "kind", "due")
            )
            and m["id"] not in seen
            and m["kind"] in KINDS
            and m["state"] in END | {"open"}
            and m["source_id"] in cited,
            "节点缺少唯一编号、类型、说明、状态、期限或引证",
        )
        date(m["due"])
        if m["state"] in END:
            require(
                m.get("result_source") in cited
                and evidence_key(sources[m["result_source"]])
                != evidence_key(sources[m["source_id"]]),
                "节点结束需独立结果引证",
            )
        seen.add(m["id"])


def deadlines(data):
    """Explicit nodes replace the legacy single deadline, including when all are closed."""
    if "x-pw-milestones" not in data:
        return [data["x-pw-due"]] if data.get("x-pw-due") else []
    return sorted(
        [
            m["due"]
            for m in data["x-pw-milestones"]
            if m["state"] == "open" and m["kind"] != "estimate"
        ],
        key=due_order,
    )


def first_due(data):
    return next(iter(deadlines(data)), None)


def milestones(name, d, body, stamp, sources):
    if "x-pw-milestones" in d:
        for m in d["x-pw-milestones"]:
            if m["state"] == "open":
                yield dict(
                    page=name,
                    label=m["label"],
                    kind=KINDS[m["kind"]],
                    due=m["due"],
                    refs=[m["source_id"]],
                    verified=True,
                    urgency=urgency(m["due"], stamp),
                )
        return
    # A legacy text date is a lead. Never promote a tentative year to a deadline.
    base = date(d["generated"]["at"]).astimezone(zone()).date()
    for line in body.splitlines():
        if re.match(r"^#+\s*(?:历史|原记录|进展与期限沿革|过去)", line):
            break
        if not re.match(
            r"^[-*\s]*(时间|期限|里程碑|重要日期|截止|内部节点|下一步|交付节点|Due|Deadline)",
            line,
            re.I,
        ):
            continue
        refs = re.findall(r"\[\^([^\]]+)\](?!:)", line)
        refs = [r for r in refs if r in sources]
        if not refs:
            continue
        clean = re.sub(r"\[\^[^\]]+\]|\*", "", line)
        for m in DATE.finditer(clean):
            year, month, num = m.groups()
            try:
                years = (
                    [int(year)] if year else [base.year, base.year - 1, base.year + 1]
                )
                options = []
                for y in years:
                    try:
                        options.append(day(y, int(month), int(num)))
                    except ValueError:
                        pass
                when = min(options, key=lambda v: abs((v - base).days))
                if not year and abs((when - base).days) > 183:
                    continue
            except ValueError:
                continue
            clause = (
                re.split(r"[，。；;]", clean[: m.start()])[-1]
                + clean[m.start() :].split("。")[0].split("，")[0]
            )
            kind = "待辨别"
            if re.search("待澄清|冲突|待确认|待核实", clause):
                kind = "待澄清"
            elif re.search("预计|估计|预估|预测", clause):
                kind = "估计"
            elif re.search("要求|客户|对方|外部", clause):
                kind = "对方要求待核实"
            elif (
                "内部" in clause
                or "内部" in re.split("[。；;]", clean[: m.start()])[-1]
            ):
                kind = "内部跟进"
            yield dict(
                page=name,
                label=clean.strip()[:126],
                kind=kind,
                due=m.group().strip(),
                year_estimated=not year,
                review_date=when.isoformat(),
                verified=False,
                refs=refs,
                urgency=urgency(when.isoformat(), stamp),
            )


class Snapshot:
    def __init__(self, stamp):
        self.stamp = stamp
        self.hints = defaultdict(list)
        self.nodes = []
        self.leads = []
        self.contacts = []
        self.table_contacts = 0
        self.dates = {}
        self.streams = set()
        self.ungrouped = 0
        self.aliases = []
        self.context = []
        self.responses = {}
        self.evidence = defaultdict(list)
        self.seen = set()

    def add(self, key, name, text, refs):
        if refs and len(self.hints[key]) < 4:
            self.hints[key].append(dict(page=name, refs=refs, excerpt=text[:180]))

    def observe(self, name, d, body):
        active = phase(d, self.stamp) == "active"
        if not active or d.get("x-pw-work"):
            return
        kind = d["type"]
        sources = {
            s["id"]: s
            for s in d.get("sources", [])
            if s["x-pw-kind"] != "agent-output" and s.get("author") != "agent"
        }
        for sid, s in sources.items():
            if f"[^{sid}]:" not in body:
                continue
            k = s["x-pw-kind"]
            if k in ("session", "file"):
                continue
            if k not in self.dates or date(s["x-pw-at"]) > date(self.dates[k]):
                self.dates[k] = s["x-pw-at"]
            group = source_index.identity(s)
            if group:
                self.streams.add(
                    source_index.key([d.get("x-pw-scope", {}).get("project"), *group])
                )
            else:
                self.ungrouped += 1
        if kind == "Task":
            if d["x-pw-state"] not in ("done", "cancelled"):
                self.nodes.extend(milestones(name, d, body, self.stamp, sources))
                due = d.get("x-pw-due")
                if due and "x-pw-milestones" not in d:
                    for line in body.splitlines():
                        if re.match(r"^#+.*(?:历史|原记录|沿革|旧版)", line):
                            break
                        if line.startswith("[^") or not re.search(
                            "已(?:经)?(?:回复|答复|回信|反馈|发送|提交)", line
                        ):
                            continue
                        refs = [
                            r
                            for r in re.findall(r"\[\^([^\]]+)\](?!:)", line)
                            if r in sources
                            and due_order(due)
                            < date(sources[r]["x-pw-at"])
                            <= self.stamp
                        ]
                        if refs and not re.search(
                            "草稿|未发|是否已|并未|尚未|不能认定", line
                        ):
                            self.responses[name] = dict(
                                refs=refs, excerpt=line.split("。")[0][:95]
                            )
                            break
            return
        if kind == "Person":
            roles = directory.roles(d, self.stamp)
            for role in roles:
                if role["source_id"] in sources:
                    self.add(
                        "人员与关系",
                        name,
                        d["title"] + " · " + role["role"],
                        [role["source_id"]],
                    )
            if roles and not directory.contacts(d, self.stamp):
                self.contacts.append(name)
            return
        if kind not in ("Topic", "Decision", "Project", "Reference"):
            return
        self.table_contacts += sum(1 for _ in directory.table_hints(name, d, body))
        private = kind == "Project"
        for heading, text, refs in current_lines(body):
            refs = [r for r in refs if r in sources]
            if not refs or re.search("个人策略|仅本人|私密|内部取舍", text):
                continue
            for ref in refs:
                self.evidence[name + "#" + ref].append(text)
            if (
                private
                and heading
                in ("当前有效", "目标与阶段", "项目目标", "当前阶段", "目标", "阶段")
                and re.search(TOPICS["项目目标"] + "|" + TOPICS["当前阶段"], text)
                and not re.search(TOPICS["隐性规则"], text)
            ):
                self.context.append(text)
            if private or kind in ("Topic", "Decision"):
                for key, pattern in TOPICS.items():
                    if heading == key or re.search(pattern, text, re.I):
                        self.add(key, name, text, refs)
            if not private:
                self.follow(name, text, refs, d)
        if private and d.get("x-pw-aliases") and sources:
            self.hints["术语与别名"].append(
                dict(
                    page=name,
                    field="x-pw-aliases",
                    excerpt="、".join(map(str, d["x-pw-aliases"]))[:160],
                    refs=[],
                )
            )
        for left, right, refs in alias_pairs(body):
            if all(r in sources for r in refs):
                self.aliases.append(dict(page=name, name=left, alias=right, refs=refs))
                self.add("术语与别名", name, left + " · " + right, refs)
        for fact in d.get("x-pw-facts", []):
            if (
                fact_phase(d, fact, self.stamp) != "active"
                or fact["source_id"] not in sources
            ):
                continue
            text = fact["key"] + " " + fact["value"]
            if not private:
                self.follow(name, text, [fact["source_id"]], d)
            self.evidence[name + "#" + fact["source_id"]].append(text)

    def follow(self, name, text, refs, d):
        if len(text) > 800 or any(
            r.get("source_id") in refs for r in d.get("x-pw-commitments", [])
        ):
            return
        tags = commitments.signals(text)
        if not set(tags) & {"承诺", "请求或交办"} or "变更或结束" in tags:
            return
        if re.search(
            "不能.{0,16}承诺|不构成.{0,8}承诺|尚未承诺|不承诺|未承诺|无承诺|未获.*承诺|尚无.*承诺|仅为|不代表|历史|草稿|未发送",
            text,
        ):
            return
        key = (name, tuple(refs))
        if key in self.seen:
            return
        self.seen.add(key)
        self.leads.append(
            dict(
                page=name,
                refs=refs,
                signals=tags,
                excerpt=text[:180],
                requires_source_review=True,
            )
        )

    def priorities(self, tasks):
        by_name = {t["page"]: t for t in tasks}
        rows = []
        for m in self.nodes:
            if m["kind"] == "估计" or m["page"] not in by_name:
                continue
            due = m.get("review_date", m["due"])
            days = (
                due_order(due).astimezone(zone()).date()
                - self.stamp.astimezone(zone()).date()
            ).days
            if not m["verified"] and not -2 <= days <= 7:
                continue
            rows.append(
                dict(
                    **m,
                    action=(
                        "核实节点及最新结果"
                        if not m["verified"]
                        else (
                            "核实对方回复"
                            if m["kind"] == "等对方"
                            else "检查进度与结果"
                        )
                    ),
                    title=by_name[m["page"]]["title"],
                    next=(by_name[m["page"]].get("next") or "")[:110],
                )
            )
        for t in tasks:
            if t.get("due") and not any(
                r["page"] == t["page"] and r["verified"] for r in rows
            ):
                rows.append(
                    dict(
                        page=t["page"],
                        title=t["title"],
                        due=t["due"],
                        label=t.get("next"),
                        verified=True,
                        kind="任务期限",
                        later_response=self.responses.get(t["page"]),
                        urgency=t["urgency"],
                        action=(
                            "已有后续回复线索，核实是否满足原要求"
                            if t["page"] in self.responses
                            else (
                                "核实本节点是否已回复或改期"
                                if t["urgency"] == "已到期"
                                else "检查下一步"
                            )
                        ),
                    )
                )

        def rank(row):
            return (
                bool(row.get("later_response")),
                not row["verified"] and row["urgency"] == "已到期",
                {"今日到期": 0, "已到期": 1, "48小时内": 2}.get(row["urgency"], 3),
                not row["verified"],
                due_order(row.get("review_date", row["due"])),
                row["page"],
            )

        return sorted(rows, key=rank)
