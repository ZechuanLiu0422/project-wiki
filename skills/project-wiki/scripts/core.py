"""Local identity, atomic writes, evidence and decision journal."""

import os, sys, sqlite3, json, hashlib, tempfile, re, fcntl
from pathlib import Path
from contextvars import ContextVar
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from contextlib import contextmanager
from datetime import datetime, timezone, timedelta

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).parent / "vendor"))
from ruamel.yaml import YAML

os.umask(0o077)
HOME = Path(
    os.getenv("PW_HOME", str(Path.home() / ".local/share/knowledge-maintenance"))
)
REG = HOME / "projects.json"
TZ = timezone(timedelta(hours=8))  # Shared maintenance schedule only.
PROJECT_ZONE = ContextVar("project_zone", default=ZoneInfo("Asia/Shanghai"))


def zone():
    return PROJECT_ZONE.get()


WIKI_HOUR = 11


def wiki_slot(stamp, weekly=False):
    """Last project-local 11:00 slot, Monday for the shared weekly cycle."""
    local = date(stamp).astimezone(zone())
    slot = local.replace(hour=WIKI_HOUR, minute=0, second=0, microsecond=0)
    if local < slot:
        slot -= timedelta(days=1)
    return slot - timedelta(days=slot.weekday()) if weekly else slot


def day_only(value):
    return bool(re.fullmatch(r"\d{4}-\d{2}-\d{2}", str(value)))


def due_order(value):
    """For sorting and reminders only. Date-only deadlines have no exact cutoff."""
    instant = date(value)
    if day_only(value):
        return instant.replace(tzinfo=zone()).astimezone(timezone.utc)
    return instant


def urgency(due, stamp):
    if not due:
        return "未定期"
    moment = due_order(due)
    if day_only(due):
        local = stamp.astimezone(zone()).date()
        days = (moment.astimezone(zone()).date() - local).days
        if days <= 0:
            return "今日到期" if days == 0 else "已到期"
    elif moment <= stamp:
        return "已到期"
    return "48小时内" if moment <= stamp + timedelta(hours=48) else "未到期"


def display_due(due):
    if day_only(due):
        return str(due) + "（仅日期）"
    local = date(due).astimezone(zone())
    return local.isoformat(timespec="seconds") + " " + zone().key


def now():
    return datetime.now(TZ).isoformat(timespec="seconds")


def date(s):
    d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    if not d.tzinfo and not day_only(s):
        raise ValueError("时间需要时区")
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def digest(b):
    return hashlib.sha256(b).hexdigest()


def js(o):
    return json.dumps(o, ensure_ascii=False, sort_keys=True)


def load(s):
    return YAML(typ="safe", pure=True).load(s)


def require(ok, msg):
    if not ok:
        raise ValueError(msg)


def fp(p):
    return digest(p.read_bytes()) if p.exists() else "new"


def within(base, rel):
    p = Path(rel)
    require(not p.is_absolute() and ".." not in p.parts and p.parts, "路径不在项目内")
    path = base
    for name in p.parts:
        path = path / name
        require(not path.is_symlink(), "跳过软链接 " + str(rel))
    return path


def atomic(p, data, expected, *, preserve_mode=False):
    require(not p.is_symlink() and fp(p) == expected, "文件已变化，请重读 " + p.name)
    with tempfile.NamedTemporaryFile(dir=p.parent, delete=False, prefix=".pw-") as f:
        tmp = Path(f.name)
        try:
            if preserve_mode and expected != "new":
                os.fchmod(f.fileno(), p.stat().st_mode & 0o777)
            f.write(data.encode())
            f.flush()
            os.fsync(f.fileno())
            require(fp(p) == expected, "并发修改 " + p.name)
            os.replace(tmp, p)
            require(p.read_bytes() == data.encode(), "回读失败")
        finally:
            tmp.unlink(missing_ok=True)


def rollback(root, before, written):
    """Only undo our own still-identical writes. Never overwrite a subsequent edit."""
    for name, expected in written.items():
        path = within(root, name)
        if fp(path) == expected:
            if before[name] is None:
                path.unlink()
            else:
                atomic(path, before[name], expected)


def registry():
    return json.loads(REG.read_text()) if REG.exists() else {}


@contextmanager
def lock(folder):
    fd = os.open(folder, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


CFG = ".workspace/sources.yaml"
ROUTES = tuple((f"<!-- {name}:agent:", f"<!-- /{name}:agent -->")
               for name in ("project-wiki", "ai-native-workspace"))


def has_route(body):
    return any(marker in body for pair in ROUTES for marker in pair)


def valid_route(body, project):
    pairs = [(start, end) for start, end in ROUTES if start in body or end in body]
    if len(pairs) != 1:
        return False
    start, end = pairs[0]
    marker = start + project + " -->"
    return (body.count(start) == body.count(end) == 1 and marker in body
            and body.index(marker) < body.index(end))


def workspace_root(directory):
    """Resolve only a local workspace or its explicitly paired child."""
    if within(directory, CFG).exists():
        rules = within(directory, "AGENTS.md")
        if rules.is_file():
            require(not has_route(rules.read_text(errors="replace")),
                    "母目录与工作区配置冲突，请先核实项目身份")
        return directory
    child = within(directory, "agent")
    if within(child, CFG).is_file():
        require(config(child).get("layout") == "agent", "子目录已有独立工作区")
        return child
    return directory


def project_parent(root):
    if root.name == "agent" and within(root, CFG).is_file():
        if config(root).get("layout") == "agent":
            return root.parent
    return None


def config(root):
    cfg = load(within(root, ".workspace/sources.yaml").read_text())
    require(re.fullmatch("[A-Za-z0-9_-]{1,80}", cfg["project"]), "项目标识无效")
    if cfg.get("layout") == "agent":
        require(root.name == "agent", "请核实 agent/ 位置")
        rules = within(root.parent, "AGENTS.md")
        body = rules.read_text() if rules.is_file() else ""
        require(valid_route(body, cfg["project"])
                and not within(root.parent, CFG).exists(),
                "母目录入口缺失或身份冲突，请核对 AGENTS.md 和项目配置")
    require(
        cfg["maintenance"].get("repair_mode") in ("safe", "report_only"), "未知修复模式"
    )
    require(
        isinstance(cfg["maintenance"].get("full_interval_days"), int)
        and cfg["maintenance"]["full_interval_days"] > 0,
        "全检周期无效",
    )
    cadence = cfg["maintenance"].get("cadence")
    require(cadence is None or (cadence == "weekly" and cfg["maintenance"]["full_interval_days"] == 7),
            "每周自检的全检周期为 7 天")
    try:
        PROJECT_ZONE.set(ZoneInfo(cfg.get("timezone", "Asia/Shanghai")))
    except (TypeError, ValueError, ZoneInfoNotFoundError) as exc:
        raise ValueError("请使用有效的 IANA 项目时区") from exc
    return cfg


def binding(root):
    return {
        "path": str(root),
        "inode": root.stat().st_ino,
        "device": root.stat().st_dev,
    }


def registered(root, c):
    r = registry().get(c["project"], {})
    return all(r.get(k) == v for k, v in binding(root).items())


def guard(root, c, kind="maintenance"):
    current = config(root)
    require(current == c and registered(root, c), "登记位置或配置已变化")
    require(c.get(kind, {}).get("enabled") is True, "已暂停")
    if kind == "maintenance":
        require(registry()[c["project"]].get("target") is True, "不在自检目标范围")
    if kind == "review":
        require(
            registry()[c["project"]].get("review") == digest(js(c["review"]).encode()),
            "项目复核范围或写入模式未登记",
        )


def register(root, c, target, remove=False, *, review=False, patrol=None):
    HOME.mkdir(parents=True, exist_ok=True)
    with lock(HOME):
        reg = registry()
        key = c["project"]
        if remove:
            require(
                registered(root, c)
                and not reg[key].get("patrol")
                and not c.get("review", {}).get("enabled")
                and all(c[k].get("enabled") is False for k in ["sync", "maintenance"]),
                "请先停用并确认身份",
            )
            del reg[key]
        else:
            require(key not in reg or registered(root, c), "编号已被另一目录使用")
            require(
                all(k == key or v["path"] != str(root) for k, v in reg.items()),
                "目录已有其他编号",
            )
            entry = reg.setdefault(key, {**binding(root), "target": False})
            if patrol is not None:
                if patrol:
                    entry["patrol"] = patrol
                else:
                    entry.pop("patrol", None)
            elif review:
                if c["review"]["enabled"]:
                    entry["review"] = digest(js(c["review"]).encode())
                else:
                    entry.pop("review", None)
            else:
                entry["target"] = target
        atomic(REG, js(reg) + "\n", fp(REG))
    return reg.get(key, "已取消登记")


SCHEMA = """
create table meta(k text primary key,v text not null);
create table runs(id integer primary key,at text,scope text,result text);
create table questions(id integer primary key,identity text unique,revision text,priority text,summary text,due text,state text,wake text,opened text,updated text);
create table evidence(q integer,ref text,unique(q,ref));
create table events(id integer primary key,q integer,at text,action text,note text);
create table notifications(q integer,revision text,level text,at text,receipt text,unique(q,revision,level));
create table sources(id text primary key,fetched text,applied text,error text,inventory text);
create table batches(id text primary key,source text,at text,locator text,hash text,state text,receipt text);
create table bindings(urn text primary key,locator text,sha256 text);
"""


def meta(db, k, default=None):
    row = db.execute("select v from meta where k=?", (k,)).fetchone()
    return json.loads(row[0]) if row else default


def save(db, k, v):
    db.execute("insert or replace into meta values(?,?)", (k, js(v)))


def init(root, c):
    f = within(root, ".workspace/state.sqlite")
    require(not f.exists(), "状态库已存在")
    db = sqlite3.connect(f)
    try:
        db.executescript(SCHEMA)
        save(db, "project", c["project"])
        db.commit()
        require(
            db.execute("pragma integrity_check").fetchone()[0] == "ok", "初始化未通过"
        )
    finally:
        db.close()


@contextmanager
def database(root, c, write=False):
    f = within(root, ".workspace/state.sqlite")
    require(f.is_file(), "状态库缺失，禁止自动覆盖")
    db = sqlite3.connect(
        f.as_uri() + ("?mode=rw" if write else "?mode=ro"), uri=True, timeout=30
    )
    db.row_factory = sqlite3.Row
    try:
        if write:
            db.execute("begin immediate")
        require(meta(db, "project") == c["project"], "状态库项目身份不匹配")
        yield db
        if write:
            db.commit()
    finally:
        db.close()


def ask(db, key, summary, refs, rev, priority="normal", due=None):
    require(
        priority in ("normal", "blocking", "urgent") and refs and key and rev,
        "问题缺少作用域、证据或版本",
    )
    if due:
        date(due)
    old = db.execute("select * from questions where identity=?", (key,)).fetchone()
    if not old:
        q = db.execute(
            "insert into questions(identity,revision,priority,summary,due,state,opened,updated) values(?,?,?,?,?,?,?,?)",
            (key, rev, priority, summary, due, "open", now(), now()),
        ).lastrowid
    else:
        q = old["id"]
        if (
            old["revision"] != rev
            or due != old["due"]
            or (
                priority == "urgent"
                and old["priority"] != "urgent"
                and old["state"] in ("open", "later")
            )
        ):
            db.execute(
                "insert into events(q,at,action,note) values(?,?,?,?)",
                (q, now(), "changed", js(dict(old))),
            )
            db.execute(
                "update questions set revision=?, priority=?, summary=?,due=?,state='open',wake=null,updated=? where id=?",
                (rev, priority, summary, due, now(), q),
            )
    for ref in refs:
        if db.execute("insert or ignore into evidence values(?,?)", (q, ref)).rowcount:
            db.execute("update questions set updated=? where id=?", (now(), q))
    return "Q-" + str(q)


def pending(db):
    arr = []
    for row in db.execute(
        """select * from questions where state in ('open','executing') or (state='later' and julianday(wake)<=julianday(?))
 order by case priority when 'urgent' then 0 when 'blocking' then 1 else 2 end,due is null,julianday(due),id""",
        (now(),),
    ):
        item = dict(row)
        q = row["id"]
        item["id"] = "Q-" + str(q)
        item["refs"] = [
            x[0] for x in db.execute("select ref from evidence where q=?", (q,))
        ]
        item["delivered"] = bool(
            db.execute(
                "select 1 from notifications where q=? and revision=? and level=?",
                (q, row["revision"], row["priority"]),
            ).fetchone()
        )
        arr.append(item)
    arr.sort(
        key=lambda q: (
            {"urgent": 0, "blocking": 1}.get(q["priority"], 2),
            due_order(q["due"]).timestamp() if q["due"] else float("inf"),
            q["id"],
        )
    )
    return arr


def answer(db, num, rev, action, receipt, wake=None):
    q = int(num.removeprefix("Q-"))
    item = db.execute("select * from questions where id=?", (q,)).fetchone()
    require(
        item and item["revision"] == rev and receipt.strip(),
        "需核实编号、版本及答复依据",
    )
    if action == "notified":
        db.execute(
            "insert or ignore into notifications values(?,?,?,?,?)",
            (q, rev, item["priority"], now(), receipt),
        )
        return
    if item["state"] == action:
        return
    require(item["state"] not in ("closed", "ignored"), "已处理，请勿重复执行")
    if action == "later":
        require(
            wake and not day_only(wake) and date(wake) > date(now()), "需未来提醒时间"
        )
    db.execute(
        "insert into events(q,at,action,note) values(?,?,?,?)",
        (q, now(), action, receipt),
    )
    db.execute(
        "update questions set state=?,wake=?,updated=? where id=?",
        (action, wake, now(), q),
    )
