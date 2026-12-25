"""Stage changes separately from semantic application."""

from core import (
    guard,
    database,
    require,
    digest,
    js,
    HOME,
    json,
    Path,
    binding,
    date,
    now,
    timedelta,
    pending,
    fp,
    within,
)
from audit import collect, validate
from channels import inventory
from review import check_batch, verify_revision
from subprocess import SubprocessError


def ingest(root, c, due):
    guard(root, c, "sync")
    errors = []
    with database(root, c, True) as db:
        require(c.get("seed_sources"), "未配置来源")
        for source in c["seed_sources"]:
            guard(root, c, "sync")
            key = digest(js(source).encode())
            try:
                local = source["kind"] == "files"
                alias = source["root_ref" if local else "account_ref"]
                previous = db.execute(
                    "select * from sources where id=?", (key,)
                ).fetchone()
                if (
                    due
                    and previous
                    and previous["fetched"]
                    and not previous["error"]
                    and date(now()) - date(previous["fetched"])
                    < timedelta(minutes=c["sync"]["poll_minutes"])
                ):
                    continue
                prior = (
                    json.loads(previous["inventory"])
                    if previous and previous["inventory"]
                    else {}
                )
                if local:
                    # Mapping is private to this machine and project, never accepted from the bundle.
                    binding_file = HOME / "folders.json"
                    auth = json.loads(binding_file.read_text())[c["project"]][alias]
                    base = Path(auth["path"])
                    require(
                        base.is_absolute()
                        and base.resolve() == base
                        and base.is_dir()
                        and binding(base) == auth,
                        "需复核目录",
                    )
                    require(
                        root != base
                        and root not in base.parents
                        and base not in root.parents,
                        "请独立绑定输入目录",
                    )
                    files, warnings = collect(base)
                    require(not warnings, "目录内有链接，需单独授权")
                    data = {name: fp(p) for name, p in files.items()}
                else:
                    auth = json.loads((HOME / "channels.json").read_text())[
                        c["project"]
                    ][alias]
                    require(auth["kind"] == source["kind"], "渠道不匹配")
                    data = inventory(auth)
                    require(data, "未读到已验证范围的任何消息，保留上次进度")
                stamp = now()
                guard(root, c, "sync")
                for name in sorted(set(data) | set(prior)):
                    if data.get(name) == prior.get(name):
                        continue
                    loc = js(
                        {"root_ref": alias, "file": name}
                        if local
                        else {
                            "kind": source["kind"],
                            "account_ref": alias,
                            (
                                "file_token"
                                if source["kind"] == "feishu-folder"
                                else "message_id"
                            ): name,
                        }
                    )
                    version = data.get(name, "removed")
                    event = digest(
                        js(
                            [key, loc, version, previous["fetched"] if previous else ""]
                        ).encode()
                    )
                    db.execute(
                        "insert or ignore into batches values(?,?,?,?,?,'pending',null)",
                        (event, key, stamp, loc, version),
                    )
                db.execute(
                    """insert into sources(id,fetched,inventory) values(?,?,?)
     on conflict(id) do update set fetched=excluded.fetched,inventory=excluded.inventory,error=null""",
                    (key, stamp, js(data)),
                )
                advance(db, key)
            except (OSError, KeyError, ValueError, TypeError, SubprocessError) as exc:
                guard(root, c, "sync")
                error = type(exc).__name__
                db.execute(
                    "insert into sources(id,error) values(?,?) on conflict(id) do update set error=excluded.error",
                    (key, error),
                )
                errors.append(key[:12] + " " + error)
        guard(root, c, "sync")
        return {
            "mode": "sync",
            "errors": errors,
            "questions": len(pending(db)),
            "pending": db.execute(
                "select count(*) from batches where state='pending'"
            ).fetchone()[0],
            "model_calls": 0,
        }


def advance(db, key):
    db.execute(
        """update sources set applied=fetched where id=? and not exists
 (select 1 from batches where source=? and state='pending')""",
        (key, key),
    )


def receipt(root, c, db, batch, page, i, automatic=False):
    row = check_batch(root, c, db, batch, automatic)
    d, body = validate(page, within(root, "knowledge/" + page).read_text())
    src = next(
        (s for s in d["sources"] if s["id"] == i and s.get("x-pw-batch") == batch), None
    )
    require(src and ("[^" + i + "]") in body, "需核实来源编号、批次和引用")
    verify_revision(src, row)
    check_batch(root, c, db, batch, automatic)
    db.execute(
        "update batches set state='applied',receipt=? where id=?",
        (js([page, i, now()]), batch),
    )
    if row["source"].startswith("patrol:"):
        import discovery
        slot = discovery.ROW + row["source"].split(":", 1)[1]
        entry = discovery.meta(db, slot)
        entry["reading"] = "read"
        entry.pop("revision")
        entry["revision"] = discovery.key(entry)[:24]
        discovery.save(db, slot, entry)
    else:
        advance(db, row["source"])
    return "已回读"
