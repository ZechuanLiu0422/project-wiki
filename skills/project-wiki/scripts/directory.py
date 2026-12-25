"""Current roles and private contact routes. Never infer authority from an address."""

import re
from language import matches, current_lines
from html import escape
from core import date, now, require, within, timedelta
from lifecycle import phase


def validate(data, cited):
    if "x-pw-contacts" not in data and "x-pw-organization" not in data:
        return
    require(
        data["type"] == "Person" and data["x-pw-audience"] == "private",
        "通讯资料仅用于私人 Person 页",
    )
    org = data.get("x-pw-organization")
    if org is not None:
        require(
            isinstance(org, dict)
            and set(org) <= {"company", "department", "position", "source_id"}
            and len(org) > 1
            and org.get("source_id") in cited
            and all(isinstance(v, str) and v.strip() for v in org.values()),
            "组织信息须引用依据",
        )
    contacts = data.get("x-pw-contacts", [])
    require(isinstance(contacts, list), "联系方式须为列表")
    for item in contacts:
        require(
            isinstance(item, dict)
            and set(item)
            <= {
                "channel",
                "value",
                "source_id",
                "checked_at",
                "valid_until",
                "preferred",
                "tenant",
            }
            and item.get("source_id") in cited
            and isinstance(item.get("value"), str)
            and item["value"].strip()
            and isinstance(item.get("channel"), str)
            and item["channel"].strip()
            and type(item.get("preferred", False)) is bool
            and item.get("checked_at"),
            "渠道、地址、核实日期和依据缺失或无效",
        )
        date(item["checked_at"])
        if item.get("valid_until"):
            require(
                date(item["valid_until"]) > date(item["checked_at"]),
                "联系方式有效期无效",
            )
        if item["channel"] == "email":
            require(
                re.fullmatch(r"[^\s@,;<>]+@[^\s@,;<>]+", item["value"]),
                "工作邮箱格式有误",
            )
        if item["channel"] == "open_id":
            require(
                isinstance(item.get("tenant"), str) and item["tenant"].strip(),
                "open_id 缺租户",
            )


def active(row, stamp):
    return (not row.get("valid_until") or date(row["valid_until"]) > stamp) and all(
        not row.get(field) or date(row[field]) <= stamp
        for field in ("valid_from", "observed_at", "checked_at")
    )


def roles(d, stamp):
    if phase(d, stamp) != "active":
        return []
    return [r for r in d.get("x-pw-roles", []) if active(r, stamp)]


def contacts(d, stamp):
    return [r for r in d.get("x-pw-contacts", []) if active(r, stamp)]


def index_rows(name, d, stamp, link):
    def cell(s):
        return escape(" ".join(str(s).split())).replace("|", "&#124;")

    routes = "、".join(
        sorted(
            {
                cell(i["channel"]) + ("（首选）" if i.get("preferred") else "")
                for i in contacts(d, stamp)
            }
        )
    )
    for r in roles(d, stamp):
        period = f'{r.get("valid_from","未注明")} 至 {r.get("valid_until","未注明")}'
        if not r.get("valid_from") and r.get("observed_at"):
            period = "仅该次记录 " + str(r["observed_at"])[:10]
        yield "| " + " | ".join(
            [
                link(name[7:], d["title"]).replace("|", "&#124;"),
                cell(r["role"]),
                cell(r["scope"]),
                cell(period),
                routes or "—",
            ]
        ) + " |"


def fields(d, stamp):
    values = [v for k, v in d.get("x-pw-scope", {}).items() if k in ("item", "round")]
    if d["type"] == "Person":
        values.extend(r[k] for r in roles(d, stamp) for k in ("role", "scope"))
        values.extend(
            v for k, v in d.get("x-pw-organization", {}).items() if k != "source_id"
        )
    return [str(v) for v in values if v]


def lookup(root, c, a):
    from audit import collect, validate as page, RESERVED
    from search import alternatives

    files, errors = collect(within(root, "knowledge"))
    stamp = date(now())
    result = []
    candidates = []

    def terms(v):
        return (
            alternatives(files, c["project"], v.casefold(), stamp, errors)[0]
            if v
            else ()
        )

    query, role, scope, company = map(terms, (a.query, a.role, a.item, a.org))

    def match(keys, strings):
        return not keys or matches(keys, strings)

    for name, p in sorted(files.items()):
        if p.suffix != ".md" or p.name in RESERVED or name.startswith("deliverables/"):
            continue
        person = name.startswith("people/")
        if not person and (not a.contacts or role):
            continue
        try:
            raw = p.read_text()
            if not person and "@" not in raw:
                continue
            d, body = page(name, raw)
            require(
                d.get("x-pw-scope", {}).get("project", c["project"]) == c["project"],
                "项目不符",
            )
            if phase(d, stamp) != "active":
                continue
            if not person:
                for lead in table_hints(name, d, body, raw):
                    if (
                        match(query, [lead["name"], lead["organization"]])
                        and match(company, [lead["organization"]])
                        and match(scope, [lead["scope"]])
                    ):
                        candidates.append(lead)
                continue
            org = d.get("x-pw-organization", {})
            if not match(company, [v for k, v in org.items() if k != "source_id"]):
                continue
            current = [
                r
                for r in roles(d, stamp)
                if match(role, [r["role"]]) and match(scope, [r["scope"], r["role"]])
            ]
            if (role or scope) and not current:
                continue
            aliases = d.get("x-pw-aliases", [])
            if not match(query, [d["title"], *aliases, *fields(d, stamp)]):
                continue
            routes = contacts(d, stamp)
            result.append(
                dict(
                    page=name,
                    name=d["title"],
                    aliases=aliases,
                    organization=org,
                    roles=current,
                    contacts=routes if a.contacts else [r["channel"] for r in routes],
                    contact_candidates=(
                        contact_hints(d, body) if a.contacts and not routes else []
                    ),
                    evidence_channels=sorted(
                        {
                            s["x-pw-kind"]
                            for s in d["sources"]
                            if any(s["id"] == r["source_id"] for r in current)
                        }
                    ),
                    matched_via=(
                        "职责"
                        if scope
                        and not any(match(scope, [r["scope"]]) for r in current)
                        else "直接匹配"
                    ),
                    last_observed=max(
                        (r["observed_at"] for r in current if r.get("observed_at")),
                        key=date,
                        default=None,
                    ),
                    recheck=not routes
                    or not current
                    or any(not r.get("valid_from") for r in current)
                    or any(
                        stamp - date(r["checked_at"]) >= timedelta(days=60)
                        for r in routes
                    ),
                )
            )
        except (ValueError, TypeError, KeyError, AttributeError, OSError) as exc:
            errors.append(name + " " + str(exc)[:100])
    return dict(matches=result, errors=errors, contact_leads=candidates)


def contact_hints(data, body):
    """Only named or labelled contact evidence. Never parse an account from a locator."""
    if data["x-pw-audience"] != "private" or data.get("x-pw-contacts"):
        return []
    found = []
    for _, line, refs in current_lines(body):
        if line.lstrip().startswith("[^") or not re.search(
            r"邮箱|e-?mail|工作邮件", line, re.I
        ):
            continue
        refs = [
            r
            for r in refs
            if any(
                s["id"] == r and s["x-pw-kind"] != "agent-output"
                for s in data["sources"]
            )
        ]
        emails = re.findall(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", line)
        if refs and len(emails) == 1:
            found.append(
                dict(
                    channel="email",
                    value=emails[0],
                    refs=refs,
                    requires_verification=True,
                )
            )
    return found


def table_hints(page, d, body, raw=None):
    """Explicitly labelled contact columns are discovery leads, not identity proof."""
    if (
        d["type"] not in ("Topic", "Reference", "Decision")
        or d["x-pw-audience"] != "private"
    ):
        return
    valid = {
        s["id"]
        for s in d["sources"]
        if s.get("author") != "agent" and s["x-pw-kind"] != "agent-output"
    }
    section, columns = [], {}
    fenced = False
    offset = raw.count("\n") - body.count("\n") if raw else 0
    for number, line in enumerate(body.splitlines(), offset + 1):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        if fenced:
            continue
        refs = [r for r in re.findall(r"\[\^([^\]]+)\](?!:)", line) if r in valid]
        if re.match(r"^#{1,2}\s", line):
            section = refs if not re.search("历史|失效|作废|旧版", line) else []
        if not line.startswith("|"):
            columns = {}
            continue
        cells = [s.strip().replace("`", "") for s in line.strip("| ").split("|")]
        if not columns:
            for i, cell in enumerate(cells):
                for key, pattern in (
                    ("organization", r"公司|单位|供应商|组织|company|vendor"),
                    ("person", r"联系人|对接人|姓名|contact|name"),
                    ("email", r"邮箱|e-?mail"),
                    ("scope", r"事项|范围|分工|scope"),
                ):
                    if re.search(pattern, cell, re.I):
                        columns[key] = i
            continue
        if (
            "person" not in columns
            or max(columns.values()) >= len(cells)
            or not (refs or section)
        ):
            continue
        person = cells[columns["person"]]
        route = cells[columns.get("email", columns["person"])]
        addresses = re.findall(r"[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}", route)
        if len(addresses) != 1:
            continue
        name = person.replace(addresses[0], "").strip(" （）()<>")
        if not re.fullmatch(r"[\w .’'-]{2,60}", name):
            continue
        yield dict(
            page=page,
            line=number,
            name=name,
            refs=refs or section,
            organization=(
                cells[columns["organization"]] if "organization" in columns else ""
            ),
            scope=cells[columns["scope"]][:100] if "scope" in columns else "",
            channel="email",
            value=addresses[0],
            requires_verification=True,
        )
