"""Isolated functional tests. No registered project or live source is used."""

import shutil, subprocess, unittest, os, sys, json, tempfile
from pathlib import Path

SCRIPT = Path(__file__).with_name("pw.py")


def execute(root, *args, data="", code=0):
    p = subprocess.run(
        [sys.executable, "-B", SCRIPT, *args],
        cwd=root,
        env={
            **os.environ,
            "PW_HOME": str(root.parent / "home"),
            "CODEX_HOME": str(root.parent / "codex"),
        },
        input=data,
        text=True,
        capture_output=True,
    )
    assert p.returncode == code, (args, p.stdout, p.stderr)
    return json.loads(p.stdout or p.stderr)


def record(kind, name, more="", body=""):
    return f"""---
type: {kind}
title: {name}
status: stable
description: 测试内容
generated: {{by: "test/1", at: "2026-12-13T08:00:00+08:00"}}
x-pw-audience: private
sources:
  - id: e1
    resource: "urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b"
    author: "human:owner"
    x-pw-kind: session
    x-pw-at: "2026-12-12T12:00:00+08:00"
    x-pw-locator: {{turn: u1}}
{more}
---
依据。[^e1]
{body}
[^e1]: 测试输入
"""


class Trial(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.p = self.base / "P7"
        self.q = self.base / "Q2"
        for r in (self.p, self.q):
            (r / ".workspace").mkdir(parents=True)
            k = r / "knowledge"
            for folder in ("people", "tasks", "topics", "references"):
                (k / folder).mkdir(parents=True)
            (k / "project.md").write_text(record("Project", r.name))
            (k / "index.md").write_text(
                '---\nokf_version: "0.3"\n---\n* [项目](project.md)\n* [人员](people/index.md)\n* [待办](tasks/index.md)\n<!-- catalog:start -->\n<!-- catalog:end -->\n'
            )
            self.settings(r)
            execute(r, "init")
            execute(r, "register", "--target")
            execute(r, "check", "--full")

    def settings(self, r, on=True, sync=False):
        (r / ".workspace/sources.yaml").write_text(
            json.dumps(
                dict(
                    project=r.name,
                    sync=dict(enabled=sync, poll_minutes=30),
                    maintenance=dict(
                        enabled=on, repair_mode="safe", full_interval_days=7
                    ),
                    seed_sources=[dict(kind="files", root_ref="drop")],
                )
            )
        )

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_local_git(self):
        p = self.p
        def versions(*args, **kwargs):
            return execute(p, "versions", *args, **kwargs)
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=p)
        for name in ["work/交付.md", ".workspace/cache/a.md", ".agents/demo/SKILL.md",
                     "knowledge/.hidden.md", "knowledge/topics/file.xlsx", "notes.md"]:
            path = p / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text("文本")
        (p / "knowledge/link.md").symlink_to(p / "notes.md")
        initial = versions("on")["head"]
        tracked = git("ls-files").decode().splitlines()
        self.assertIn(".agents/demo/SKILL.md", tracked)
        self.assertTrue(all(n.startswith("knowledge/") or n == ".agents/demo/SKILL.md" for n in tracked))
        self.assertTrue(all(n.endswith(".md") and "/." not in n and n != "knowledge/link.md" for n in tracked))
        for name in ["knowledge/link.md", "knowledge/.hidden.md", "knowledge/topics/file.xlsx"]:
            (p / name).unlink()
        self.assertFalse(versions("save", "无变化")["committed"])
        doc = p / "knowledge/project.md"
        old = doc.read_text()
        doc.write_text(old.replace("title: P7", "title: 改名"))
        saved = versions("save", "更新项目", "--expected", initial)
        self.assertTrue(saved["verified"])
        head = saved["head"]
        self.assertNotEqual(initial, head)
        versions("save", "过期", "--expected", initial, code=2)
        preview = versions("restore", initial, "--path", "knowledge/project.md")
        self.assertIn("改名", preview["diff"]["knowledge/project.md"])
        self.assertIn("改名", doc.read_text())
        versions("restore", initial, "--apply", "invalid", code=2)
        versions("restore", initial, "--path", "knowledge/project.md",
                 "--apply", preview["confirmation"], code=2)
        self.assertIn("改名", doc.read_text())
        (p / "work/交付.md").unlink()
        result = versions("restore", initial, "--path", "knowledge/project.md",
                          "--apply", preview["confirmation"])
        self.assertTrue(result["applied"])
        self.assertEqual(old, doc.read_text())
        self.assertFalse(versions("status")["changed"])
        self.assertEqual(len(versions("log")["versions"]), 3)
        git("add", "-f", "notes.md")
        versions("save", "不动用户暂存", code=2)
        self.assertEqual(git("show", ":notes.md").decode(), "文本")
        self.assertFalse(versions("off")["enabled"])
        versions("save", "停用期间", code=2)

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_git_recovery_guards(self):
        p = self.p
        def versions(*args, **kwargs):
            return execute(p, "versions", *args, **kwargs)
        def git(*args):
            return subprocess.check_output(["git", *args], cwd=p)
        doc = p / "README.md"
        doc.write_bytes(b"before\r\n")
        (p / ".gitattributes").write_text("*.md text eol=lf\n")
        initial = versions("on")["head"]
        self.assertEqual(git("show", "HEAD:README.md"), doc.read_bytes())
        doc.write_text("after")
        head = versions("save", "第二版")["head"]
        token = versions("restore", initial)["confirmation"]
        doc.write_text("第三版")
        versions("restore", initial, "--apply", token, code=2)
        versions("save", "第三版", "--expected", head)
        versions("restore", initial, "--apply", token, code=2)
        self.assertEqual(doc.read_text(), "第三版")
        git("remote", "add", "test", str(self.q))
        doc.write_text("第四版")
        versions("save", "禁止远程", code=2)
        self.assertIn("error", execute(p, "status")["git"])
        self.assertEqual(git("show", "HEAD:README.md").decode(), "第三版")

    def test_layered_read(self):
        page = "topics/qty.md"
        path = self.p / "knowledge" / page
        extra = """x-pw-facts:
  - {key: 数量, value: 七套, source_id: e1, effective_from: "2021-01-01"}
  - {key: 数量, value: 五套, source_id: e1, state: historical, effective_from: "2020-01-01", effective_until: "2021-01-01"}
  - {key: 预估, value: 九套, source_id: e1, state: pending}"""
        body = (
            "## 当前有效\n七套。[^e1]\n## 下一步\n复核库存。\n## 待核实\n客户交期。\n"
            "## 历史沿革\n原五套。[^e1]\n```markdown\n## 当前有效\n示例文本\n```\n"
            + "旧版记载。" * 29000
        )
        raw = record("Topic", "长页", extra, body)
        path.write_text(raw)

        def read(*args, code=0):
            return execute(self.p, "read", page, *args, code=code)

        current = read()
        self.assertLess(len(json.dumps(current, ensure_ascii=False)), 1000)
        self.assertIsNone(current["next_offset"])
        self.assertTrue(current["needs_review"])
        self.assertEqual(current["parts"]["下一步"], "复核库存。")
        self.assertIn("九套", current["parts"]["待核实"])
        self.assertIn("七套", current["parts"]["现行事实"])
        for hidden in ("旧版记载", "测试输入", "五套", "示例文本", "urn:uuid"):
            self.assertNotIn(hidden, str(current))
        compact = execute(self.p, "search", "七套", "--locate")
        self.assertEqual(compact["facts"], [page])
        self.assertNotIn("七套", str(compact))
        history = read("--history", "--limit", "100")
        self.assertEqual(history["next_offset"], 100)
        self.assertIn("原五套", history["parts"]["沿革与背景"])
        self.assertIn("旧版记载", str(read("--history", "--offset", "100")))
        proof = read("--source", "e1")
        self.assertIn("测试输入", proof["parts"]["脚注"])
        self.assertIn("urn:uuid", proof["parts"]["来源"])
        self.assertNotIn("旧版记载", str(proof))
        read("--source", "missing", code=2)
        read("--offset", "-1", code=2)
        execute(self.p, "read", "../outside.md", code=2)
        self.assertEqual(path.read_text(), raw)
        for more in (
            "x-pw-business-state: historical",
            'stale_after: "2021-01-01"',
            'x-pw-effective-from: "2999-01-01"',
            "",
        ):
            path.write_text(record("Topic", "旧页", more, "旧口径。[^e1]"))
            self.assertFalse(read()["parts"])
            self.assertTrue(read()["needs_review"])
        path.write_text(record("Topic", "其他项目", "x-pw-scope: {project: Q2}"))
        read("--source", "e1", code=2)

    def test_handoff_questions(self):
        page = "topics/handoff.md"
        path = self.p / "knowledge" / page
        keys = {
            "current": "需求",
            "decider": "决定人",
            "reason": "理由",
            "sent": "外发版",
            "impact": "受影响项",
        }
        values = {
            "current": "首轮七套",
            "decider": "项目负责人",
            "reason": "新增试点",
            "sent": "报价第二版",
            "impact": "采购与交期",
        }
        answers = {
            k: dict(value=v, source_id="sent1" if k == "sent" else "e1")
            for k, v in values.items()
        }
        facts = [
            dict(key=keys[k], effective_from="2021-01-01", **a)
            for k, a in answers.items()
        ]
        more = (
            """  - id: sent1
    resource: "urn:test:sent"
    x-pw-kind: mail
    x-pw-event: sent
    x-pw-locator: 已发送邮件附件第二版
    x-pw-at: "2021-01-01T12:00:00+08:00"
x-pw-facts: """
            + json.dumps(facts, ensure_ascii=False)
            + "\nx-pw-acceptance: "
            + json.dumps(keys, ensure_ascii=False)
        )
        raw = record(
            "Decision",
            "交付",
            more,
            "## 当前有效\n本轮七套。[^e1] 已发第二版。[^sent1]\n[^sent1]: 回执",
        )
        execute(self.p, "put", page, "--expected", "new", data=raw)

        def quiz(*args, **kw):
            return execute(self.p, "quiz", page, *args, **kw)

        def check(rows, code=1, fp=None):
            return quiz(
                "--check",
                data=json.dumps(
                    {"fingerprint": fp or quiz()["fingerprint"], "answers": rows}
                ),
                code=code,
            )

        def coverage():
            return execute(self.p, "readiness", "--full")["business"]

        before = path.read_text()
        test = quiz()
        quiz("--check", data="null", code=2)
        self.assertEqual(set(test["questions"]), set(keys))
        self.assertNotIn("首轮七套", str(test))
        self.assertEqual(coverage()["to_test"], [page])
        self.assertTrue(check(answers, code=0)["matched"])
        for field, bad in [("value", "旧版五套"), ("source_id", "sent1")]:
            rows = dict(answers, current=dict(answers["current"], **{field: bad}))
            self.assertIn("不符", check(rows)["checks"]["current"])
        self.assertIn("未作答", check({})["checks"]["reason"])
        self.assertEqual(before, path.read_text())
        path.write_text(raw.replace("x-pw-event: sent", "x-pw-event: approved"))
        self.assertIn("版本不符", check(answers, 2, test["fingerprint"])["detail"])
        self.assertIn("发送凭证", check(answers)["checks"]["sent"])
        self.assertEqual(coverage()["gaps"][page], ["sent"])
        path.write_text(raw.replace('"首轮七套"', '"待核实"'))
        self.assertFalse(check(answers)["matched"])
        path.write_text(raw.replace("x-pw-acceptance:", "ignored:"))
        self.assertNotIn(page, coverage()["gaps"])
        self.assertFalse(quiz()["questions"])
        reason = {"not_applicable": "本轮仅讨论内部方案", "source_id": "e1"}

        def mapped(key):
            path.write_text(
                raw.replace(
                    json.dumps(keys, ensure_ascii=False),
                    json.dumps({**keys, key: reason}),
                )
            )

        mapped("impact")
        self.assertIn("理由", check(dict(answers, impact=reason))["checks"]["impact"])
        path.write_text(
            path.read_text().replace(
                "本轮七套。", "本轮仅讨论内部方案。[^e1] 本轮七套。"
            )
        )
        self.assertTrue(check(dict(answers, impact=reason), code=0)["matched"])
        mapped("current")
        quiz(code=2)

    def test_change_handoff(self):
        page = "topics/chain.md"
        path = self.p / "knowledge" / page
        changes = [
            dict(id="first", kind="requirement", source_ids=["e1"]),
            dict(
                id="second",
                kind="requirement",
                previous="first",
                checks=["messenger", "impact"],
                source_ids=["mail", "file"],
            ),
            dict(
                id="choice",
                kind="decision",
                checks=["decider", "reason", "impact"],
                source_ids=["e1"],
            ),
        ]

        def fact(cid, field, value, src="e1", **kw):
            return dict(
                change_id=cid,
                field=field,
                value=value,
                source_id=src,
                key=(
                    "询期数量"
                    if field == "current" and cid != "choice"
                    else cid + field
                ),
                effective_from="2020-01-01" if cid == "first" else "2021-01-01",
                **kw,
            )

        rows = [
            fact(
                "first",
                "current",
                "五套",
                state="historical",
                effective_until="2021-01-01",
            ),
            fact("first", "messenger", "旧联络人", basis="sender"),
            fact("second", "current", "三套", "file"),
            fact("second", "messenger", "甲", "mail", basis="sender"),
            fact("second", "impact", "缩减采购量", "file"),
            fact("choice", "current", "分批发货"),
            fact("choice", "reason", "库存不足"),
            fact("choice", "impact", "拆分排期"),
        ]

        def render():
            more = (
                """  - {id: mail, resource: "urn:msg", x-pw-kind: email, x-pw-at: "2021-01-01", x-pw-locator: 变更通知}
  - {id: file, resource: "urn:sheet", x-pw-kind: file, x-pw-at: "2021-01-01", x-pw-locator: 第三行}
x-pw-changes: """
                + json.dumps(changes)
                + "\nx-pw-facts: "
                + json.dumps(rows, ensure_ascii=False)
            )
            return record(
                "Topic",
                "询期",
                more,
                "## 当前有效\n收到通知。[^mail] 按附件询期。[^file] 同意分批。[^e1]\n[^mail]: 通知\n[^file]: 清单",
            )

        def quiz(*args, **kw):
            return execute(self.p, "quiz", page, *args, **kw)

        def check(cid, answers, code):
            args = ("--change", cid)
            return quiz(
                *args,
                "--check",
                data=json.dumps(
                    dict(
                        change_id=cid,
                        answers=answers,
                        fingerprint=quiz(*args)["fingerprint"],
                    )
                ),
                code=code,
            )

        execute(self.p, "put", page, "--expected", "new", data=render())
        self.assertIsNone(execute(self.p, "readiness")["business"])
        coverage = execute(self.p, "readiness", "--full")["business"]
        self.assertEqual(coverage["to_test"], [page + "#second"])
        self.assertEqual(coverage["gaps"][page + "#choice"], ["decider"])
        quiz(code=2)
        quiz("--change", "first", code=2)
        prompts = quiz("--change", "second")["questions"]
        self.assertEqual(set(prompts), {"current", "messenger", "impact", "source"})
        answers = dict(
            current=dict(value="三套", source_id="file"),
            messenger=dict(value="甲", source_id="mail"),
            impact=dict(value="缩减采购量", source_id="file"),
            source=dict(source_ids=["mail", "file"]),
        )
        self.assertTrue(check("second", answers, 0)["matched"])
        self.assertFalse(
            check("second", dict(answers, source=dict(source_ids=["mail"])), 1)[
                "matched"
            ]
        )
        self.assertIn(
            "缺少",
            check("choice", dict(decider=answers["messenger"]), 1)["checks"]["decider"],
        )
        rows.append(fact("choice", "decider", "乙"))
        path.write_text(render())
        self.assertIn("依据", quiz("--change", "choice", code=2)["detail"])
        rows[-1]["basis"] = "sender"
        path.write_text(render())
        self.assertIn("decision", quiz("--change", "choice", code=2)["detail"])
        rows[-1]["basis"] = "decision"
        path.write_text(render())
        self.assertIn(
            "不符",
            check("choice", dict(decider=answers["messenger"]), 1)["checks"]["decider"],
        )
        self.assertEqual(
            "匹配",
            check("choice", dict(decider=dict(value="乙", source_id="e1")), 1)[
                "checks"
            ]["decider"],
        )
        current = execute(self.p, "read", page)["parts"]
        self.assertIn("second", current["变化来源"])
        self.assertNotIn("旧联络人", str(current))
        self.assertIn(
            "旧联络人",
            str(execute(self.p, "read", page, "--history", "--limit", "4000")),
        )
        self.assertFalse(execute(self.p, "search", "旧联络人")["facts"])
        for broken in (
            dict(id="first"),
            dict(source_ids=["unknown"]),
            dict(previous="choice"),
            dict(kind=42),
            dict(checks=["bad"]),
            dict(checks=["reason", "reason"]),
        ):
            path.write_text(
                render().replace(
                    json.dumps(changes[1]), json.dumps(dict(changes[1], **broken))
                )
            )
            quiz("--change", "second", code=2)

    def test_optional_checks(self):
        page = "topics/profiles.md"
        path = self.p / "knowledge" / page
        for kind, stage, extra in [
            ("experiment", None, set()),
            ("decision", None, set()),
            ("technical", None, {"scope", "verification"}),
            ("task", None, {"assigner", "executor", "due", "completion"}),
            ("quotation", "working", {"cost"}),
            ("quotation", "approved", {"cost", "approver"}),
            ("quotation", "external", {"cost", "sent"}),
        ]:
            change = dict(id="a", kind=kind, source_ids=["e1"])
            if extra:
                change["checks"] = sorted(extra - {"approver", "sent"})
            if stage:
                change["stage"] = stage
            facts = [
                dict(
                    key="结论",
                    value="首轮",
                    source_id="e1",
                    effective_from="2021-01-01",
                    change_id="a",
                    field="current",
                )
            ]
            raw = record(
                "Topic",
                kind,
                "x-pw-changes: "
                + json.dumps([change])
                + "\nx-pw-facts: "
                + json.dumps(facts),
                "## 当前有效\n首轮。[^e1]",
            )
            path.write_text(raw)
            result = execute(self.p, "quiz", page)
            self.assertEqual(
                set(result["questions"]),
                {"current", "source"} | extra if extra else set(),
            )
        path.write_text(record("Topic", "旧页", "x-pw-business-state: current"))
        report = execute(self.p, "readiness", "--full")["business"]
        self.assertNotIn(page, report["unclassified"])
        self.assertNotIn(page, report["gaps"])

    def test_general_quality(self):
        page = "topics/method.md"
        raw = record(
            "Topic",
            "实验方法",
            "x-pw-timeline: {kind: static, reason: 定义, source_id: e1}",
            "## 当前有效\n取中位数。[^e1]\n## 适用范围\n仅适用于本实验。",
        )
        report = execute(self.p, "put", page, "--expected", "new", data=raw)
        base = ["accuracy", "traceability", "applicability"]
        self.assertEqual(report["quality"][page]["dimensions"], base)
        self.assertFalse(report["quality"][page]["review"])
        path = self.p / "knowledge" / page
        path.write_text(raw.replace("## 适用范围", "## 待核实"))
        partial = execute(self.p, "check", "--page", page, "--report")
        self.assertEqual(partial["quality"][page]["dimensions"], base + ["uncertainty"])
        self.assertTrue(partial["quality"][page]["review"])
        self.assertNotIn(page, partial["issues"])
        full = execute(self.p, "readiness", "--full")
        self.assertEqual(full["quality"][page], partial["quality"][page])
        self.assertFalse(full["business"]["to_test"])
        self.assertNotIn("handoff", full)

    def test_real_task_evidence(self):
        page = "topics/settings.md"
        other = "references/notes.md"
        raw = record(
            "Topic",
            "配置",
            """x-pw-scope: {item: 本地开发}
x-pw-changes:
  - {id: a, source_ids: [e1]}
  - {id: b, previous: a, source_ids: [e1]}
x-pw-facts:
  - {key: 超时, value: 1s, field: current, change_id: a, source_id: e1, state: historical, effective_from: "2020-01-01", effective_until: "2021-01-01"}
  - {key: 超时, value: 3s, field: current, change_id: b, source_id: e1, effective_from: "2021-01-01"}
  - {key: 影响, value: 需调整测试, field: impact, change_id: b, source_id: e1, effective_from: "2021-01-01"}
  - {key: 并发, value: 未知, state: pending, source_id: e1}""",
            "## 当前有效\n超时三秒。[^e1]",
        )
        out = execute(self.p, "put", page, "--expected", "new", data=raw)
        self.assertEqual(len(out["quality"][page]["dimensions"]), 7)
        self.assertFalse(execute(self.p, "quiz", page)["questions"])
        note = record("Reference", "学习笔记", "", "## 当前有效\n重试两次。[^e1]")
        execute(self.p, "put", other, "--expected", "new", data=note)

        def ref(name, **kw):
            return dict(
                page=name,
                fingerprint=execute(self.p, "read", name)["fingerprint"],
                source_id="e1",
                use="current",
                **kw,
            )

        first = ref(page, claim="本地超时三秒", key="超时")
        second = ref(other, claim="重试两次")

        def run(rows, code=2, unknown=None):
            return execute(
                self.p,
                "handoff",
                data=json.dumps(
                    dict(
                        task="写测试预期",
                        result="三秒后超时，允许重试两次",
                        uncertainties=unknown or [],
                        evidence=rows,
                    )
                ),
                code=code,
            )

        result = run([first, second, dict(first, use="history", claim="旧版一秒")], 0)
        self.assertEqual(result["pages_checked"], 2)
        for summary,code in [("此前1s，现在3s",0),("现在1s",2)]:
            execute(self.p,"handoff",data=json.dumps(dict(task="当前值",result=summary,uncertainties=[],
                evidence=[first,dict(first,use="history",claim="旧版1s")])),code=code)
        self.assertTrue(result["requires_semantic_review"])
        self.assertNotIn("matched", result)
        self.assertNotIn("三秒", str(result))
        for change in (
            dict(key="并发"),
            dict(source_id="missing"),
            dict(fingerprint="old"),
            dict(use="uncertain"),
            dict(key=None),
            dict(page="../other.md"),
        ):
            run([dict(first, **change)])
        run(
            [first, dict(first, use="uncertain", claim="并发待查", key="并发")],
            0,
            ["不验证并发"],
        )
        self.assertEqual((self.p / "knowledge" / page).read_text(), raw)
        (self.p / "knowledge" / page).write_text(
            raw.replace('effective_from: "2021-01-01"', 'effective_from: "2099-01-01"')
        )
        run([ref(page, claim="不可沿用旧配置", key="超时")])
        (self.p / "knowledge" / page).write_text(
            raw.replace(
                "key: 并发, value: 未知, state: pending", "key: 超时, value: 4s"
            )
        )
        self.assertIn(
            "多个现行值",
            str(execute(self.p, "check", "--page", page, "--report")["quality"]),
        )
        run([ref(page, claim="冲突", key="超时")])

    def test_recovered_evidence(self):
        p = self.p
        k = p / "knowledge"
        (k / "project.md").write_text(record(
            "Project", "模拟", body="## 当前有效\n目标为试制 14 台，目前在核样。[^e1]\n"
            "## 原记录\n成功标准已变更。[^e1]"))
        page = "topics/trial.md"
        (k / page).write_text(record(
            "Topic", "第二轮进度", "x-pw-scope: {item: 试制}",
            "## 当前有效\n星舟（Starboat）样机按 14 台询价，未下单。[^e1]\n"
            "对方表示会议后邮件答复。[^e1]\n## 历史沿革\n已订购 36 台。[^e1]"))
        for query in ("14台", "第二轮样机", "第二轮 样机"):
            self.assertIn(page, execute(p, "search", query)["hits"])
        self.assertEqual(execute(p,"search","14 台")["hits"],execute(p,"search","14台")["hits"])
        self.assertIn("星舟", execute(p, "search", "starboat")["expanded"])
        self.assertNotIn(page, execute(p, "search", "36台")["hits"])
        self.assertEqual(len(execute(p, "review")["followup_leads"]), 1)
        self.assertFalse(execute(p, "scan", data="版本 1.2")["leads"])
        self.assertIn("承诺", execute(p,"scan",data="会后邮件答复")["leads"][0]["signals"])
        overview = execute(p, "assess")
        self.assertTrue(overview["dimensions"]["项目目标"]["extracted"])
        self.assertEqual(overview["dimensions"]["成功标准"]["state"], "未知")
        self.assertIn("核样", execute(p, "brief")["goal_and_stage"])
        answers = {k: dict(state=d["state"], answer="待复核", impact="查原件",
                           refs=sorted({e["page"]+"#"+r for e in d.get("evidence", []) for r in e["refs"]}))
                   for k,d in overview["dimensions"].items()}
        answers["项目目标"]["answer"] = "已批准 28 台"
        result = execute(p, "assess", "--check", data=json.dumps(dict(overview, answers=answers)), code=1)
        self.assertIn("项目目标", result["issues"])
        evidence = dict(page=page, use="current", claim="14台询价", source_id="e1",
                        fingerprint=execute(p, "read", page)["fingerprint"])
        for statement in ["14台询价", "已下单14台", "36台询价", "14件询价", "批准价为 16 元", "5月22日交货"]:
            execute(p, "handoff", data=json.dumps(dict(task="查证", result=statement,
                    uncertainties=[], evidence=[evidence])), code=0 if statement=="14台询价" else 2)

    def test_node_review(self):
        p = self.p
        k = p / "knowledge"
        page = k / "tasks/round.md"
        extra = ('x-pw-owner: human:owner\nx-pw-state: doing\nx-pw-done-when: sent\n'
                 'x-pw-due: "2020-01-01"\nx-pw-next: 复核')
        page.write_text(record("Task","推进",extra,"**时间** 内部 12/10、12/23。[^e1]"))
        nodes = execute(p, "review")["milestones"]
        self.assertEqual([n["due"] for n in nodes],["12/10","12/23"])
        self.assertFalse(nodes[0]["verified"])
        page.write_text(record("Task","推进",extra,"**时间** 客户要求 1/05，表格 1/06 待澄清。[^e1]\n"
                             "1/08 已回复。[^e1]"))
        review = execute(p,"review")
        self.assertEqual(review["milestones"][0]["review_date"], "2027-01-05")
        self.assertEqual(review["milestones"][1]["kind"], "待澄清")
        self.assertTrue(review["priorities"][-1]["later_response"])
        self.assertFalse(execute(p,"brief")["overdue"]["total"])
        node = dict(id="r", kind="request", label="申请", due="2030-03-05", state="open", source_id="e1")
        rows = [node,dict(node,id="e",kind="estimate",due="2020-10-01"),
                dict(node,id="i",kind="internal",due="2030-03-01")]
        def update():
            page.write_text(record("Task","推进",extra+"\nx-pw-milestones: "+json.dumps(rows)))
        update()
        view = execute(p,"brief")
        self.assertEqual(view["overdue"]["total"],0)
        self.assertEqual(view["priorities"]["items"][0]["due"],"2030-03-01")
        self.assertEqual(view["priorities"]["total"],2)
        rows[0]["state"]="done"
        update()
        self.assertTrue(execute(p,"brief",code=1)["errors"])
        person=record("Person","José Lima","x-pw-roles: [{role: 质量验收, scope: 仓库, source_id: e1}]",
                      "## 当前分工\n邮箱 jose@example.invalid [^e1]")
        (k / "people/lima.md").write_text(person)
        args=["people","Jose Lima","--item","验收"]
        self.assertNotIn("@", str(execute(p,*args)))
        row = execute(p,*args,"--contacts")["matches"][0]
        self.assertEqual(row["matched_via"],"职责")
        self.assertTrue(row["contact_candidates"][0]["requires_verification"])
        contacts = record("Reference","通讯录", body="## 会议 [^e1]\n| 单位 | 联系人 |\n|---|---|\n"
                          "| 云舟 | 甲乙（aa@cloudboat.invalid） |\n")
        (k/"references/meeting.md").write_text(contacts)
        self.assertNotIn("@", str(execute(p,"people")))
        self.assertEqual(len(execute(p,"people","--contacts")["contact_leads"]),1)
        hit = execute(p,"search","cloudboat")
        self.assertEqual(hit["related"][0]["term"],"云舟")
        self.assertIn("云舟",contacts.splitlines()[hit["related"][0]["line"]-1])
        self.assertNotIn("云舟",hit["expanded"])
        self.assertNotIn("@",str(hit))

    def test_checkpoint_batch(self):
        p = self.p
        for i in ("a","b"):
            page = p / ("knowledge/topics/"+i+".md")
            page.write_text(record("Topic","样例"+i).replace("turn: u1","tenant: demo, chat_id: "+i))
        query=["sources","样例"]
        hits=execute(p,*query)["matches"]
        batch=[dict(id=h["id"],expected=h["expected"],complete=True,position="ok",through="2020-01-01T00:00:00Z") for h in hits]
        self.assertEqual(len(batch),2)
        execute(p,*query,"--record",data=json.dumps([batch[0],dict(batch[1],expected="stale")]),code=2)
        self.assertEqual(execute(p,*query)["matches"],hits)
        execute(p,*query,"--record",data=json.dumps(batch))
        self.assertEqual(execute(p,"brief")["freshness"]["complete_checks"],2)
        page.write_text(page.read_text()+"\n补充")
        fresh=execute(p,"brief")["freshness"]
        self.assertEqual((fresh["complete_checks"],fresh["changed_checks"]),(1,1))

    def test_auto_moves(self):
        p=self.p
        old="work/报价/内部.txt"
        execute(p,"produce",old,*self.stage_file(),"--expected","new","--apply",data=json.dumps(self.output()))
        new=(p/old).with_name("核算.txt")
        (p/old).rename(new)
        duplicate=new.with_name("重复.txt")
        shutil.copyfile(new,duplicate)
        self.assertTrue(execute(p,"moves","--apply")["skipped"])
        duplicate.unlink()
        plan=execute(p,"moves")
        self.assertEqual(plan["applied"],0)
        self.assertEqual(execute(p,"moves","--apply")["moves"],plan["moves"])
        self.assertFalse(execute(p,"moves","--apply")["applied"])
        self.assertFalse(execute(p,"work")["missing"])

    def test_linked_tasks_and_batch(self):
        import hashlib
        k = self.p / "knowledge"
        label = "topics/offer.md"
        src = record("Topic", "预算", 'x-pw-facts: [{key: 预算, value: 40元, source_id: e1}]',
                     "## 当前有效\n仅供估算。[^e1]")
        task = record("Task", "复核", "x-pw-state: doing\nx-pw-owner: human:owner\n"
                      "x-pw-next: 询价\nx-pw-done-when: sent", "[业务主题](../topics/offer.md)")
        paths = [label, "tasks/check.md"]
        rows = []
        for name, data, update in zip(paths, (src, task),
                                      (src.replace("40元","51元"), task.replace("询价","复核"))):
            (k/name).write_text(data)
            rows.append(dict(path=name, data=update, expected=hashlib.sha256(data.encode()).hexdigest()))

        def batch(items, code=0):
            return execute(self.p, "put", "--batch", data=json.dumps(items), code=code)

        batch([rows[0], dict(rows[1], expected="wrong")], 2)
        self.assertEqual((k/label).read_text(), src)
        batch([rows[0], rows[0]], 2)
        result = batch(rows)
        self.assertEqual(len(result["updated"]), 2)
        answer = execute(self.p, "read", paths[1])
        self.assertIn("51元", answer["topics"][label]["parts"]["现行事实"])
        self.assertNotIn("51元", (k/paths[1]).read_text())
        self.assertEqual(answer["parts"]["下一步"], "复核")
        (k/"topics/other.md").write_text(src)
        (k/paths[1]).write_text(task + "\n[核对明细](../topics/other.md)\n")
        view = execute(self.p, "read", paths[1])
        self.assertEqual(set(view["topics"]), {label, "topics/other.md"})
        self.assertTrue(view["needs_review"])
        (k/label).write_text(src.replace("status: stable", "status: stable\nstale_after: 2020-01-01"))
        view = execute(self.p, "read", paths[1])
        self.assertTrue(view["needs_review"])
        self.assertEqual(view["topics"][label]["parts"], {})
        (k/paths[1]).write_text(task.replace("../topics/offer.md", "../../outside.md"))
        execute(self.p, "read", paths[1], code=2)

    def test_grouped_checks(self):
        p = self.p
        requests = []
        for i, account in enumerate(("a", "a", "b")):
            name = f"topics/item{i}.md"
            body = record("Topic", f"事项{i}", body="## 当前有效\n讨论中。[^e1]").replace(
                "turn: u1", "tenant: " + account + ", chat_id: same, message_id: m1")
            (p/"knowledge"/name).write_text(body)
            requests.append(dict(page=name, focus=f"批次{i}"))
        def plan():
            return execute(p, "sources", "--plan", data=json.dumps(requests))["streams"]
        streams = plan()
        self.assertEqual(len(streams), 2)
        first = streams[0]
        self.assertEqual(len(first["checks"]), 2)
        self.assertEqual(len(first["citations"]), 1)
        self.assertEqual(len(first["citations"][0]), 2)
        check = first["checks"][0]
        execute(p, "sources", "--page", check["page"], "--focus", check["focus"],
                "--record", data=json.dumps(dict(id=first["id"], expected=check["expected"],
                complete=True, through="2025-01-01T00:00:00+08:00", position="m1")))
        view = plan()[0]
        self.assertEqual(view["next"], "inspect")
        self.assertNotIn("through", view["checks"][1])
        self.assertEqual(view["checks"][0]["position"], "m1")

    def test_swapped_amounts(self):
        page = "topics/prices.md"
        facts = [dict(key=k, value=v, source_id="e1")
                 for k,v in (("供方成本","1234元"), ("客户报价","1456元"))]
        (self.p/"knowledge"/page).write_text(record("Topic", "价格", "x-pw-facts: "+json.dumps(facts),
                                                    "## 当前有效\n两种价格。[^e1]"))
        fp = execute(self.p, "read", page)["fingerprint"]
        rows = [dict(page=page, fingerprint=fp, source_id="e1", use="current",
                     key=f["key"], claim=f["key"]+f["value"]) for f in facts]
        for answer, code in [("供方成本 1,234 元，客户报价 1,456 元",0),
                             ("供方成本 1,456 元，客户报价 1,234 元",2),
                             ("客户报价 1,234",2), ("金额 1,456 元",2)]:
            execute(self.p, "handoff", data=json.dumps(dict(task="复核", result=answer,
                    evidence=rows, uncertainties=[])), code=code)

        import factcheck
        claims = {"current": [("需求", "7 套，98 件", "7 套，98 件（含备件）"),
                              ("加购", "加购 12 件", "12 件")], "history": []}
        factcheck.check_result("本次需求 7 套，98 件。加购 12 件。", claims)
        with self.assertRaises(ValueError):
            factcheck.check_result("本次需求 7 套，12 件。加购 98 件。", claims)

    def test_sources(self):
        from datetime import datetime, timezone, timedelta

        p = self.p
        def source(name, label, scope, owner="飞书/租户甲"):
            data = record("Topic", name, body="## 当前有效\n内部讨论原话。[^e1]").replace(
                "    author:", "    x-pw-stream: " + json.dumps(
                    dict(kind="chat", account=owner, scope=scope, label=label),
                    ensure_ascii=False) + "\n    author:")
            result = execute(p, "put", "topics/" + name + ".md", "--expected", "new", data=data)
            self.assertFalse(result["errors"])

        source("交付甲", "交付群", "chat1")
        source("交付乙", "交付群", "chat1")
        source("交付丙", "交付群", "chat1", "飞书/租户乙")
        source("报价", "报价群", "chat2")
        index = p / "knowledge/sources/index.md"
        content = index.read_text()
        self.assertIn("交付甲", content)
        self.assertNotIn("内部讨论原话", content)
        self.assertIn("sources/index.md", (p / "knowledge/index.md").read_text())
        found = execute(p, "sources", "交付")
        self.assertEqual(found["total"], 2)
        self.assertEqual(sorted(r["citations"] for r in found["matches"]), [1, 2])
        self.assertEqual(found["external_queries"], 0)
        self.assertNotIn("报价", str(found))
        self.assertNotIn("内部讨论原话", str(found))
        self.assertEqual(execute(p, "sources", "交付", "--limit", "1")["next_offset"], 1)
        self.assertFalse(execute(self.q, "sources", "交付")["matches"])
        self.assertFalse(execute(p, "sources", "其他事项")["matches"])
        execute(p, "sources", code=2)
        execute(p, "sources", "--page", "../other.md", code=2)
        execute(p, "sources", "交付", "--limit", "21", code=2)

        page = "topics/交付甲.md"
        args = ["sources", "--page", page, "--focus", "第一批"]
        def query(session="A", intent="context"):
            return execute(p, *args, "--session", session, "--intent", intent)["matches"][0]
        def store(hit, code=0, **extra):
            rec = dict(id=hit["id"], expected=hit["expected"], complete=True,
                       through=datetime.now(timezone.utc).isoformat(timespec="seconds"),
                       position="msg-17")
            rec.update(extra)
            return execute(p, *args, "--record", "--session", "A", data=json.dumps(rec), code=code)

        hit = query()
        self.assertEqual(hit["next"], "inspect")
        store(hit, code=2, through="2099-01-01T12:00:00Z")
        store(hit, code=2, body="no raw content")
        store(hit, code=2, position="https://example.com")
        old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
        self.assertTrue(store(hit, through=old)["advanced"])
        self.assertEqual(query()["next"], "delta")
        store(hit, code=2)
        self.assertTrue(store(query())["advanced"])
        self.assertEqual(query()["next"], "reuse")
        self.assertEqual(query("B")["next"], "delta")
        self.assertIn("since", query("B"))
        self.assertEqual(execute(p, *args, "--session", "A")["matches"][0]["next"], "delta")
        self.assertEqual(execute(p, *args[:-1], "第二批", "--session", "A")["matches"][0]["next"], "inspect")
        self.assertEqual(query(intent="latest")["next"], "delta")
        self.assertEqual(query(intent="action")["next"], "verify")
        self.assertEqual(query()["position"], "msg-17")
        self.assertEqual(execute(p, "sources", "--page", "topics/交付乙.md",
                                 "--session", "A")["matches"][0]["next"], "inspect")
        store(query(), code=2, through=old)
        self.assertFalse(store(query(), complete=False, position="msg-20")["advanced"])
        self.assertEqual(query()["position"], "msg-17")
        self.assertEqual(query()["next"], "delta")
        store(query())
        saved = query()
        background = p / "knowledge/project.md"
        background.write_text(background.read_text() + "\n已收窄查阅范围。\n")
        self.assertNotIn("through", query())
        store(saved, code=2)
        store(query())
        path = p / "knowledge" / page
        path.write_text(path.read_text() + "\n补充说明\n")
        self.assertEqual(query()["next"], "delta")
        path.write_text(path.read_text().replace("chat1", "chat3"))
        self.assertNotEqual(query()["id"], hit["id"])
        self.assertEqual(query()["next"], "inspect")
        index.write_text(content + "保留手改\n")
        self.assertIn("sources/index.md", execute(p, "sources", "--refresh")["issues"])
        self.assertTrue(index.read_text().endswith("保留手改\n"))

    def test_source_freshness(self):
        from datetime import datetime, timezone, timedelta

        p = self.p
        stamp = datetime.now(timezone.utc).replace(microsecond=0)
        earlier = (stamp - timedelta(minutes=3)).isoformat()
        boundary = (stamp - timedelta(minutes=1)).isoformat()
        current = "## 当前有效\n批次甲七套。[^e1]"
        cases = [
            ('stale_after: "2022-01-01"', current),
            ('x-pw-effective-until: "2022-01-01"', current),
            ('x-pw-effective-from: "2099-01-01"', current),
            ('x-pw-business-state: historical', current),
            ('x-pw-business-state: pending', current),
            ('', current + "\n## 待核实\n等客户回信。[^e1]"),
            ('', "## 历史沿革\n旧方案。[^e1]"),
            ('', "## 当前有效\n七套待确认。[^e1]"),
            ('x-pw-effective-from: "' + boundary + '"', current),
            ('x-pw-facts: [{key: 数量, value: 五套, source_id: e1, effective_until: "'
             + boundary + '"}]', current),
            ('x-pw-facts: [{key: 数量, value: 五套, source_id: e1}, '
             '{key: 数量, value: 七套, source_id: e1}]', current),
        ]
        for i, (extra, body) in enumerate(cases):
            with self.subTest(case=i):
                page = f"topics/batch{i}.md"
                data = record("Topic", "交付", extra, body).replace(
                    "turn: u1", "tenant: demo, chat_id: same")
                (p / "knowledge" / page).write_text(data)
                args = ["sources", "--page", page, "--session", "A", "--focus", "甲数量"]
                hit = execute(p, *args)["matches"][0]
                receipt = dict(id=hit["id"], expected=hit["expected"], complete=True,
                               through=earlier, position="m1")
                execute(p, *args, "--record", data=json.dumps(receipt))
                plan = execute(p, *args, "--intent", "context")
                self.assertEqual(plan["matches"][0]["next"], "verify")
        summary = execute(p, "review", "--brief")
        self.assertIn("已到复核时间", summary["gap_reasons"])
        self.assertTrue(any("不同记录" in s for s in summary["gap_reasons"]))
        opening = execute(p, "brief")
        self.assertGreater(opening["gaps"]["total"], 3)
        self.assertLessEqual(set(summary["gap_reasons"]),
                             set(opening["review_needed"]["gap_reasons"]))

    def test_intake_pagination_and_resume(self):
        def submit(revision, code=0, **values):
            return execute(self.p, "coverage", "--record", code=code,
                           data=json.dumps(dict(revision=revision, **values)))

        submit(0, code=2, streams={"a": dict(query="馆藏", start="近一周")})
        submit(0, streams={"a": dict(query="馆藏", start="full"),
                           "b": dict(query="访谈", start="今年", basis="本人本轮限定")})
        first = dict(stream="a", cursor="full", next="p2", has_more=True, count=2,
                     ids=["书1", "书2"], total=3)
        for patch in (dict(cursor="p2"), dict(count=1), dict(next=None), dict(next="full"),
                      dict(next=None, has_more=False)):
            submit(1, code=2, batches=[dict(first, **patch)])
        result = submit(1, batches=[first], stops={"b": "导出不可读"})
        self.assertEqual(result["gaps"]["pagination"], ["a", "b"])
        self.assertEqual(result["streams"]["a"]["next"], "p2")
        self.assertIn("short", result["gaps"])
        self.assertEqual(len(result["gaps"]["unread"]), 2)
        submit(1, code=2, batches=[first])
        submit(2, code=2, batches=[first])
        submit(2, code=2, reviews={"书3": dict(state="excluded", reason="无关")})
        second = dict(stream="a", cursor="p2", next=None, has_more=False,
                      count=1, ids=["书3"])
        submit(2, batches=[second, dict(second, stream="b", cursor="今年")],
               reviews={"书1": dict(state="partial", reason="读至第二节"),
                        "书2": dict(state="excluded", reason="误命中其他作者"),
                        "书3": dict(state="blocked", reason="扫描件缺失")})
        result = execute(self.p, "coverage")
        self.assertEqual(result["hits"], 3)
        self.assertEqual(result["excluded"], 1)
        self.assertNotIn("pagination", result["gaps"])
        self.assertNotIn("short", result["gaps"])
        self.assertEqual(result["gaps"]["partial"], [["书1", "读至第二节"]])
        self.assertEqual(result["gaps"]["blocked"], [["书3", "扫描件缺失"]])
        state = execute(self.p, "coverage", "--show")
        self.assertEqual(len(state["streams"]["a"]["batches"]), 2)
        self.assertEqual(execute(self.q, "coverage")["hits"], 0)

    def test_resume_exhibition(self):
        p = self.p
        path = p / "knowledge/topics/show.md"
        line = "林负责布展，请确认灯光。展览指南在线版V2为草稿。"
        path.write_text(record("Topic", "展览", body=line + "[^e1]"))
        plan = execute(p, "rehearsal")
        self.assertEqual(len(plan["leads"]), 3)
        self.assertFalse(plan["passed"])
        self.assertFalse(execute(p, "questions"))
        source = "urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b"
        point = dict(
            topic="展览",
            page="topics/show.md",
            source="e1",
            terms=["展览指南", "在线版V2", "草稿"],
            needs=dict(
                actions=["确认灯光"], roles=["林", "布展"], outputs=["展览指南"]
            ),
            reuse=dict(item="展览指南", version="在线版V2", stage="草稿"),
        )
        payload = dict(
            revision=0,
            streams={"s": dict(query="布展", start="full")},
            batches=[
                dict(
                    stream="s",
                    cursor="full",
                    next=None,
                    has_more=False,
                    count=1,
                    ids=[source],
                )
            ],
            reviews={source: dict(state="read", through="末尾", points=[point])},
        )
        point["reuse"]["stage"] = "已发布"
        execute(p, "coverage", "--record", data=json.dumps(payload), code=2)
        point["reuse"]["stage"] = "草稿"
        execute(p, "coverage", "--record", data=json.dumps(payload))
        self.assertEqual(len(execute(p, "rehearsal")["gaps"]), 2)
        person = p / "knowledge/people/lin.md"
        person.write_text(
            record(
                "Person", "林", "x-pw-roles: [{scope: 展览, role: 布展, source_id: e1}]"
            )
        )
        proposal = dict(
            item="展览",
            round="春季",
            key="light",
            kind="request",
            owner="待确认",
            title="确认灯光",
            source_id="e1",
            state="candidate",
        )
        path.write_text(
            record(
                "Topic",
                "展览",
                "x-pw-commitments: " + json.dumps([proposal]),
                line + "[^e1]",
            )
        )
        self.assertIn("登记候选", str(execute(p, "rehearsal")["gaps"]))
        execute(p, "review", "--queue", "--commitments-only")
        task = p / "knowledge/tasks/prints.md"
        task.write_text(
            record(
                "Task",
                "印制",
                "x-pw-state: awaiting_other\nx-pw-owner: 印厂\n"
                "x-pw-done-when: 收到样张",
            )
        )
        self.assertIn("缺下一步", str(execute(p, "rehearsal")["gaps"]))
        task.write_text(
            task.read_text().replace("x-pw-state:", "x-pw-next: 查收样张\nx-pw-state:")
        )
        plan = execute(p, "rehearsal")
        self.assertFalse(plan["gaps"])
        self.assertEqual(plan["counts"], dict(actions=2, roles=1, outputs=1))
        self.assertEqual(plan["brief"]["waiting"], 1)
        self.assertEqual(plan["brief"]["decisions"], 1)
        self.assertEqual(plan["brief"]["commitment_questions"], 1)
        answer = {
            k: plan[k] for k in ("brief", "version", "roles", "actions", "outputs")
        }
        answer.update(
            exceptions={},
            resume=dict(
                ref="topics/show.md#e1",
                quote="林负责布展",
                next="向林核实灯光",
                limit="尚未定稿",
            ),
        )
        for wrong in (
            dict(roles=[]),
            dict(actions=plan["actions"][:1]),
            dict(brief={}),
            dict(outputs=[dict(plan["outputs"][0], stage="已发布")]),
            dict(resume=dict(answer["resume"], quote="批准发布")),
        ):
            execute(
                p,
                "rehearsal",
                "--check",
                data=json.dumps(dict(answer, **wrong)),
                code=2,
            )
        execute(p, "rehearsal", "--check", data=json.dumps(answer))
        self.assertTrue(execute(p, "readiness", "--full")["rehearsal"]["passed"])
        self.assertFalse(execute(self.q, "rehearsal")["passed"])
        person.write_text(person.read_text().replace("role: 布展", "role: 策展"))
        changed = execute(p, "rehearsal")
        self.assertFalse(changed["passed"])
        self.assertIn("布展", str(changed["gaps"]))

    def test_resume_scope_and_exceptions(self):
        p = self.p
        path = p / "knowledge/topics/edit.md"
        path.write_text(
            record("Topic", "校对", body="上期由文编负责。[^e1]\n本期只归档。[^e1]")
        )
        plan = execute(p, "rehearsal")
        self.assertEqual(plan["unmatched"], 1)
        lead = next(iter(plan["leads"]))
        basis = dict(ref="topics/edit.md#e1", quote="本期只归档")
        answer = {
            k: plan[k] for k in ("brief", "version", "roles", "actions", "outputs")
        }
        answer.update(
            exceptions={
                k: dict(basis, reason="归档范围不涉及该项")
                for k in plan["empty"] + [lead]
            },
            resume=dict(basis, next="核对归档位置", limit="不沿用上期分工"),
        )
        execute(p, "rehearsal", "--check", data=json.dumps(answer), code=2)
        answer["exceptions"][lead].update(reason="仅上期分工", quote="上期由文编负责")
        execute(p, "rehearsal", "--check", data=json.dumps(answer))
        self.assertEqual(execute(p, "rehearsal")["exceptions"], answer["exceptions"])
        self.assertFalse(execute(p, "questions"))

    def test_collaboration_source_plans(self):
        draft = execute(self.p, "coverage", "--plan", "企微", "WeCom", "企业微信",
                        "Microsoft Teams", "teams", "Teams")
        areas = draft["plan"]["areas"]
        self.assertEqual(set(areas), {
            "企业微信/群聊与回复", "企业微信/会议纪要", "Teams/群聊", "Teams/会议聊天",
            "Teams/频道主帖", "Teams/频道回复", "Teams/会议纪要",
        })
        scoped = execute(self.p, "coverage", "--plan", "Teams/会议纪要")
        self.assertEqual(list(scoped["plan"]["areas"]), ["Teams/会议纪要"])
        self.assertFalse(execute(self.p, "coverage", "--next")["plan"])
        self.assertEqual(execute(self.p, "coverage", "--plan", "指定群")["plan"]["areas"],
                         {"指定群": ["指定群"]})

    def test_source_plan_queue_at_scale(self):
        p = self.p
        def submit(revision, code=0, **values):
            return execute(p, "coverage", "--record", code=code,
                           data=json.dumps(dict(revision=revision, **values)))

        draft = execute(p, "coverage", "--plan", "飞书", "钉钉", "邮箱", "本地")
        self.assertEqual(len(draft["plan"]["areas"]), 13)
        self.assertFalse(execute(p, "coverage", "--next")["plan"])
        submit(0, plan=draft["plan"], code=2)
        plan = dict(draft["plan"], basis="本轮允许四处全历史，不含私聊")
        first = submit(0, plan=plan)
        self.assertEqual(len(first["scope"]["missing"]), 13)
        streams = {k: dict(query="查示例名称及代号", start="full") for k in plan["areas"]}
        ids = ["msg-" + str(i) for i in range(5098)]
        def page(stream, items):
            return dict(stream=stream, cursor="full", next=None, has_more=False,
                        count=len(items), ids=items)
        keys = list(streams)
        batches = [page(k, []) for k in keys[2:-1]]
        batches += [page(keys[0], ids), page(keys[1], [ids[0]])]
        submit(1, streams=streams, batches=batches, stops={keys[-1]: "无权查看附件"},
               reviews={ids[0]: dict(state="partial", reason="缺尾页")})
        queue = execute(p, "coverage", "--next", "--limit", "50")
        self.assertEqual(queue["pending"], 5098)
        self.assertEqual(queue["next_offset"], 50)
        self.assertEqual(queue["batch"][0]["reason"], "缺尾页")
        self.assertIn(keys[-1], queue["blocked"])
        group = dict(through="完整读取每条原消息及引用", reason="另一项目同名编号，已核对所属单位")
        submit(2, groups=[dict(group, ids=["x"])], code=2)
        submit(2, groups=[dict(group, ids=[ids[1], ids[1]])], code=2)
        submit(2, groups=[dict(group, ids=ids[1:])])
        queue = execute(p, "coverage", "--next")
        self.assertFalse(queue["passed"])
        self.assertEqual(queue["pending"], 1)
        self.assertEqual(queue["items"]["excluded"], 5097)
        submit(3, plan=dict(plan, areas={"少查": [keys[0]]}), code=2)
        submit(3, batches=[page(keys[-1], [])], groups=[dict(group, ids=[ids[0]])])
        self.assertTrue(execute(p, "coverage", "--next")["passed"])
        expansion = execute(p, "coverage", "--expand", "代号 07")
        self.assertTrue(execute(p, "coverage", "--next")["passed"])
        result = submit(4, plan=expansion["plan"])
        self.assertEqual(len(result["scope"]["missing"]), 13)
        self.assertEqual(result["scope"]["complete"], 0)
        self.assertFalse(execute(p, "readiness", "--full")["takeover_ready"])

    def test_benchmark_source_first(self):
        p = self.p
        items = ["urn:example:chat", "urn:example:mail"]
        plan = dict(basis="本轮授权项目群和邮件", as_of="2026-01-01",
                    areas={"项目群": ["a"], "邮箱": ["b"]})
        case = dict(question="这批需求怎么变的，现在能下单吗？",
                    checks=[dict(topic="数量", items=items, terms=["原为4套", "改为2套", "待批准"])],
                    avoid=["按4套下单"])
        def submit(revision, code=0, **values):
            return execute(p, "coverage", "--record", code=code,
                           data=json.dumps(dict(revision=revision, **values)))
        submit(0, cases={"q": case}, code=2)
        submit(0, plan=plan, streams={k: dict(query="示例", start="full") for k in "ab"},
               batches=[dict(stream=k, cursor="full", next=None, has_more=False,
                             count=1, ids=[item]) for k, item in zip("ab", items)],
               cases={"q": case})
        submit(1, cases={"q": case}, code=2)
        self.assertFalse(execute(p, "benchmark")["passed"])
        point = dict(topic="数量", page="project.md")
        submit(1, reviews={item: dict(state="read", through="末尾", points=[
                    dict(point, source=key, terms=[term])])
                    for item, key, term in zip(items, ("e1", "e2"), ("原为4套", "改为2套"))})
        path = p / "knowledge/project.md"
        statement = "原为4套，改为2套，待批准"
        def write(body):
            raw = record("Project", "样品", body=body)
            raw = raw.replace("urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b", items[0])
            src = raw[raw.index("  - id:"):raw.index("\n---\n", 4)]
            path.write_text(raw.replace(src, src + "\n" + src.replace("e1", "e2").replace(items[0], items[1]))
                            + "[^e2]: 邮件\n")
        write(statement + "[^e1]\n" + statement + "[^e2]")
        refs = ["project.md#e1", "project.md#e2"]
        def check(version, answer=statement, sources=refs, code=0):
            return execute(p, "benchmark", "--check", code=code, data=json.dumps(dict(
                version=version, mode="simulation", answers={"q": [dict(answer=answer, refs=sources)]})))
        old = execute(p, "benchmark")["version"]
        self.assertFalse(check(old)["passed"])
        write(statement + "[^e1][^e2]")
        check(old, code=2)
        prompt = execute(p, "benchmark")
        self.assertNotIn("2套", str(prompt))
        version = prompt["version"]
        self.assertFalse(check(version, sources=refs[:1])["passed"])
        for bad in ("改为2套", statement + "，按4套下单", statement + "，已批准", statement + "，另加3套"):
            self.assertFalse(check(version, bad)["passed"])
        result = check(version)
        self.assertTrue(result["passed"])
        self.assertEqual(result["cross_checks"], 1)
        self.assertEqual(result["fresh"], 0)
        self.assertTrue(execute(p, "readiness", "--full")["benchmark"]["passed"])
        self.assertFalse(check(version, "原为4套")["passed"])
        self.assertFalse(execute(p, "benchmark")["passed"])
        self.assertFalse(execute(self.q, "benchmark")["total"])
        submit(2, cases={"q": dict(case, checks=[dict(case["checks"][0], items=items[:1])])},
               amendments={"q": "模拟误删关联原件"})
        gaps = execute(p, "benchmark")["gaps"]
        self.assertEqual(gaps["areas"], ["邮箱"])
        self.assertIn("links", gaps)
        self.assertIn("case_history", execute(p, "coverage", "--show"))

    def test_intake_independent_topics(self):
        resource = "urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b"
        page = "topics/展品.md"
        path = self.p / "knowledge" / page
        path.write_text(record("Topic", "借展", body="首批 18 件。[^e1]\n只展出复制品。[^e1]"))
        points = [
            dict(topic="展品", page=page, source="e1", terms=["8", "件"]),
            dict(topic="限制", page=page, source="e1", terms=["复制品"]),
            dict(topic="授权", page="project.md", source="e1", terms=["依据"]),
            dict(topic="展品", page=page, source="e1", terms=["首批"]),
        ]
        def update(revision, code=0, **patch):
            review = dict(state="read", through="说明末尾", points=points)
            payload = dict(revision=revision, reviews={resource: review}, **patch)
            return execute(self.p, "coverage", "--record", data=json.dumps(payload), code=code)
        result = update(0, streams={"a": dict(query="展览", start="full")},
                        batches=[dict(stream="a", cursor="full", next=None, has_more=False,
                                      count=1, ids=[resource])],
                        questions={"展品": "展品数量？", "限制": "有哪些限制？"})
        self.assertEqual(result["gaps"]["unwritten"], [[resource, 0, "展品", page]])
        self.assertIn("授权", result["gaps"]["no_question"])
        points[0]["terms"] = ["18 件"]
        update(1, code=2)
        points[1]["resource"] = "其他原件"
        changed = update(1, corrections={resource: "纠正原始清点数和来源"})
        self.assertIn("uncited", changed["gaps"])
        del points[1]["resource"]
        result = update(2, corrections={resource: "第二条同为本人说明"})
        answer = dict(topic="展品", answers=[dict(item=resource, point=0, answer="首批 18 件")],
                      limits="没有到货证明", version=result["topics"]["展品"]["version"])
        execute(self.p, "coverage", "--test", code=2, data=json.dumps(answer))
        answer["answers"].append(dict(item=resource, point=3, answer="数量仅涉及首批"))
        for wrong in ("首批 8 件", "首批 18 件已交付", "首批 18 件共 20 元"):
            bad = [dict(answer["answers"][0], answer=wrong), answer["answers"][1]]
            execute(self.p, "coverage", "--test", code=2, data=json.dumps(dict(answer, answers=bad)))
        tested = execute(self.p, "coverage", "--test", data=json.dumps(answer))
        self.assertFalse(tested["passed"])
        self.assertEqual(set(tested["gaps"]["untested"]), {"限制", "授权"})
        path.write_text(record("Topic", "借展", body="首批 18 件。[^e1]"))
        self.assertIn("展品", execute(self.p, "coverage")["gaps"]["untested"])

    def test_source_evidence_coverage(self):
        p = self.p
        for i in range(7):
            loc = f"tenant: demo, chat_id: group{min(5, i)}, message_id: m{i}"
            body = ("## 当前有效\n已取消。" if i == 6 else "## 历史沿革\n拟交付。") + "[^e1]"
            raw = record("Topic", "排期", body=body).replace("turn: u1", loc)
            (p / f"knowledge/topics/b{i}.md").write_text(raw)
        first = execute(p, "sources", "排期")
        self.assertEqual(first["total"], 6)
        self.assertTrue(first["partial"])
        last = execute(p, "sources", "排期", "--offset", str(first["next_offset"]))
        hit = last["matches"][0]
        self.assertEqual(hit["citations"], 2)
        args = ["sources", "排期", "--refs", hit["id"], "--limit", "1"]
        ref1 = execute(p, *args)
        ref2 = execute(p, *args, "--offset", str(ref1["next_offset"]))
        self.assertIsNone(ref2["next_offset"])
        self.assertEqual(ref2["total"], 2)
        newer = ref2["matches"][0]
        self.assertIn("已取消", str(execute(p, "read", newer["page"])["parts"]))
        self.assertIn("m6", str(execute(p, "read", newer["page"], "--source", newer["source_id"])))
        self.assertNotIn("已取消", str(ref2))
        self.assertEqual(execute(p, "sources", "--page", "topics/b5.md", "--refs",
                                 hit["id"])["total"], 1)

    def test_source_legacy(self):
        p = self.p
        urls = ["https://tenant.feishu.cn/docx/ABC?from=abc", "https://tenant.feishu.cn/docx/ABC#history",
                "https://tenant.feishu.cn.attacker.invalid/docx/ABC"]
        for i, url in enumerate(urls):
            data = record("Topic", "变更" + str(i)).replace(
                "urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b", url)
            (p / "knowledge/topics" / f"change{i}.md").write_text(data)
        one = execute(p, "sources", "变更")
        self.assertEqual(one["total"], 1)
        self.assertEqual(one["matches"][0]["citations"], 2)
        self.assertFalse(execute(p, "sources", "--refresh")["errors"])
        self.assertEqual(execute(p, "sources", "变更"), one)
        self.assertNotIn("https://", str(one))
        self.assertEqual(execute(p, "status", "--brief")["work"]["versions"], 0)
        self.assertIsInstance(execute(p, "review", "--brief")["tasks"], int)

    def test_source_scopes(self):
        p = self.p
        locators = ["mailbox: a, conversation_id: same", "mailbox: b, conversation_id: same",
                    "tenant: a, chat_id: same", "tenant: a, doc_token: same",
                    "tenant: a, meeting_id: same", "tenant: b, meeting_id: same",
                    "tenant: a, chat_id: same", "subject: same"]
        for i, loc in enumerate(locators):
            data = record("Topic", "同名" + str(i)).replace("turn: u1", loc)
            (p / "knowledge/topics" / f"m{i}.md").write_text(data)
        first = execute(p, "sources", "同名")
        self.assertEqual((first["total"], first["next_offset"]), (6, 5))
        more = execute(p, "sources", "同名", "--offset", "5")
        self.assertIsNone(more["next_offset"])
        all_rows = first["matches"] + more["matches"]
        self.assertEqual(len({r["id"] for r in all_rows}), 6)
        self.assertEqual(sum(r["citations"] for r in all_rows), 7)
        other = record("Topic", "其他项目", "x-pw-scope: {project: Q2}")
        (p / "knowledge/topics/m0.md").write_text(other)
        self.assertTrue(execute(p, "sources", "同名", code=1)["errors"])
        self.assertFalse(execute(p, "sources", "--page", "topics/m1.md")["errors"])

    def test_topic_discovery(self):
        def locate(query, *args):
            return execute(self.p, "search", query, "--locate", *args)

        page = "topics/supply.md"
        data = record(
            "Topic", "采购",
            'x-pw-business-state: current\nx-pw-effective-from: "2023-01-01"',
            "## 当前有效\n询价三套。[^e1]\n## 历史沿革\n旧批次运费另计。[^e1]",
        ).replace("测试输入", "包装变更讨论，内部原话").replace("turn: u1", "turn: 物料替换")
        execute(self.p, "put", page, "--expected", "new", data=data)
        self.assertNotIn("discovery", locate("询价"))
        self.assertNotIn("discovery", locate("运费", "--history"))
        self.assertNotIn("discovery", locate("运费", "--as-of", "2023-05-01"))
        for term in ("运费", "包装变更", "物料替换"):
            result = locate(term)
            self.assertFalse(result["hits"])
            self.assertEqual(result["discovery"]["leads"], [{"page": page, "source_id": "e1"}])
            self.assertNotIn("内部原话", str(result))
            self.assertNotIn("urn:uuid", str(result))
        self.assertIn("包装变更", str(execute(self.p, "read", page, "--source", "e1")))
        missing = locate("未收录的事项")
        self.assertFalse(missing["discovery"]["leads"])
        self.assertFalse(execute(self.p, "questions"))

    def test_lifecycle_search(self):
        k = self.p / "knowledge"

        def put(name, extra, body="", retired=False, code=0):
            data = record("Topic", name, extra, body)
            if retired:
                data = data.replace("status: stable", "status: deprecated")
            return execute(
                self.p,
                "put",
                "topics/" + name + ".md",
                "--expected",
                "new",
                data=data,
                code=code,
            )

        def find(*args, **kw):
            return execute(self.p, "search", *args, **kw)

        put(
            "新",
            'x-pw-business-state: current\nx-pw-effective-from: "2023-01-01"',
            "## 当前有效\n数量七套。[^e1]\n## 历史沿革\n旧数量九套。[^e1]",
        )
        put("中", "superseded_by: /topics/新.md", retired=True)
        put(
            "旧",
            'superseded_by: 中.md\nx-pw-effective-from: "2022-01-01"\n'
            'x-pw-effective-until: "2023-01-01"',
            "原始预测九套。",
            retired=True,
        )
        old, new = "topics/旧.md", "topics/新.md"
        result = find("九套")
        self.assertEqual(result["hits"], {new: []})
        self.assertEqual(result["redirects"][old], new)
        self.assertEqual(set(find("九套", "--history")["hits"]), {old, new})
        self.assertEqual(set(find("九套", "--as-of", "2022-01-01")["hits"]), {old})
        self.assertNotIn(old, find("九套", "--as-of", "2023-01-01")["hits"])
        self.assertIn(new, find("七套", "--as-of", "2023-01-01")["hits"])
        self.assertIn(new, find("七套")["current"])
        put("旧混合页", "", "数量三套。")
        self.assertIn("topics/旧混合页.md", find("三套")["context"])
        self.assertFalse(find("三套")["current"])
        self.assertFalse(find("三套", "--as-of", "2020-01-01")["hits"])
        put("待查", 'stale_after: "2020-01-01"', "数量六套。")
        put("存档", "x-pw-business-state: historical", "数量六套。")
        put("预告", 'x-pw-effective-from: "2099-01-01"', "数量六套。")
        put("未定", "x-pw-business-state: pending", "数量六套。")
        self.assertFalse(find("六套")["hits"])
        self.assertEqual(
            set(find("六套")["needs_review"]), {"topics/待查.md", "topics/未定.md"}
        )
        self.assertEqual(len(find("六套", "--history")["hits"]), 4)
        put(
            "反向",
            'x-pw-effective-from: "2024-01-01"\nx-pw-effective-until: "2023-01-01"',
            code=2,
        )
        put("断链", "superseded_by: missing.md", retired=True, code=2)
        put("自环", "superseded_by: 自环.md", retired=True, code=2)
        self.assertFalse((k / "topics/断链.md").exists())
        mid = k / "topics/中.md"
        mid.write_text(mid.read_text().replace("/topics/新.md", "旧.md"))
        self.assertIn("循环", str(find("九套", code=1)["errors"]))
        self.assertIn(
            "循环", str(execute(self.p, "check", "--full", "--report")["issues"])
        )

    def test_time_scoped_review(self):
        k = self.p / "knowledge"
        facts = """x-pw-scope: {item: 试产, round: r1}
x-pw-facts:
  - {key: 数量, value: 七套, source_id: e1}
  - {key: 数量, value: 九套, source_id: e1, effective_until: "2020-01-01"}
"""
        (k / "topics/current.md").write_text(record("Topic", "当前", facts))
        for i, extra in enumerate(
            [
                "x-pw-business-state: historical",
                'x-pw-effective-from: "2099-01-01"',
                'stale_after: "2020-01-01"',
            ]
        ):
            (k / f"topics/{i}.md").write_text(
                record("Topic", "旧", facts.replace("七套", "八套") + extra)
            )
        gaps = execute(self.p, "review")["gaps"]
        self.assertNotIn("不同记录", str(gaps))
        self.assertIn("复核时间", str(gaps))
        (k / "topics/other.md").write_text(
            record("Topic", "冲突", facts.replace("七套", "八套"))
        )
        self.assertIn("不同记录", str(execute(self.p, "review")["gaps"]))
        (k / "topics/other.md").unlink()
        both = facts.replace(', effective_until: "2020-01-01"', "")
        (k / "topics/current.md").write_text(record("Topic", "当前", both))
        self.assertIn("不同记录", str(execute(self.p, "review")["gaps"]))

    def test_mixed_topic(self):
        page = "topics/versions.md"
        data = record(
            "Topic",
            "试产需求",
            """x-pw-facts:
  - {key: 数量, value: 七套, source_id: e1, effective_from: "2022-02-01"}
  - {key: 数量, value: 九套, source_id: e1, state: historical, effective_from: "2022-01-01", effective_until: "2022-02-01"}
  - {key: 数量, value: 三套, source_id: e1, state: pending}""",
            "## 当前有效\n七套。[^e1]\n## 历史沿革\n九套。[^e1]\n## 待核实\n三套。[^e1]",
        )
        execute(self.p, "put", page, "--expected", "new", data=data)

        def find(*args):
            return execute(self.p, "search", *args)

        self.assertFalse(find("九套")["hits"])
        self.assertIn(page, find("三套")["needs_review"])
        self.assertNotIn(page, find("三套")["hits"])
        self.assertIn(page, find("九套", "--history")["hits"])
        for day, value in [("2022-01-31", "九套"), ("2022-02-01", "七套")]:
            r = find("试产需求", "--as-of", day)
            self.assertEqual([x["value"] for x in r["facts"][page]], [value])
            self.assertEqual(r["hits"][page], [])
        self.assertFalse(find("数量", "--as-of", "2021-12-01")["hits"])

    def test_complete_timeline(self):
        p = self.p / "knowledge/topics/version.md"

        def inspect(extra):
            p.write_text(
                record(
                    "Topic",
                    "交付数量",
                    extra,
                    "## 当前有效\n七件。[^e1]\n## 历史沿革\n五件。[^e1]",
                )
            )
            return execute(self.p, "readiness", "--full")

        base = 'x-pw-facts: \n  - {key: 数量, value: 七件, source_id: e1, effective_from: "2022-02-01"}'
        historic = '\n  - {key: 数量, value: 五件, source_id: e1, state: historical, effective_from: "2022-01-01", effective_until: "2022-02-01"}'
        for extra in (
            "",
            base,
            base
            + historic.replace("2022-01-01", "2021-12-01").replace(
                "2022-02-01", "2022-02-02"
            ),
            base
            + historic.replace(
                'effective_until: "2022-02-01"', 'effective_until: "2022-01-15"'
            ),
            base + historic.replace(', effective_from: "2022-01-01"', ""),
        ):
            self.assertIn("topics/version.md", inspect(extra)["remaining"]["timeline"])
        old_only = "x-pw-facts:" + historic.replace(
            'effective_until: "2022-02-01"',
            'effective_until: "2022-02-01", end_source_id: e1',
        )
        self.assertIn("没有现行事实", str(inspect(old_only)["remaining"]["timeline"]))
        self.assertNotIn("timeline", inspect(base + historic)["remaining"])
        self.assertNotIn(
            "timeline",
            inspect(
                base
                + historic.replace(
                    'effective_until: "2022-02-01"',
                    'effective_until: "2022-01-15", end_source_id: e1',
                )
            )["remaining"],
        )
        self.assertIn(
            "timeline",
            inspect(base + historic + "\n  - {key: 金额, value: 七元, source_id: e1}")[
                "remaining"
            ],
        )

    def test_readiness_multiple_topics(self):
        k = self.p / "knowledge"
        prior = record("Topic", "试产", 'x-pw-effective-from: "2022-01-01"')
        (k / "topics/first.md").write_text(prior)
        other = record("Decision", "报价", body="## 当前有效\n价格。[^e1]")
        (k / "topics/second.md").write_text(other)
        (k / "evidence.pdf").write_bytes(b"opaque")
        report = execute(self.p, "readiness", "--full")
        self.assertEqual(report["topics"], 2)
        self.assertEqual(report["remaining"]["attachments"], ["evidence.pdf"])
        self.assertEqual(list(report["remaining"]["timeline"]), ["topics/second.md"])
        old = record(
            "Topic", "报价", "x-pw-business-state: historical", "旧版本。[^e1]"
        )
        (k / "topics/second.md").write_text(old)
        self.assertIn(
            "topics/second.md", execute(self.p, "readiness")["remaining"]["timeline"]
        )
        # A dated fact plus an unrelated, unaccounted source must not pass.
        r = record(
            "Topic",
            "报价",
            'x-pw-facts: [{key: 单价, value: 七元, source_id: e1, effective_from: "2022-01-01"}]',
            "## 当前有效\n七元。[^e1]\n另有版本。[^e2]\n[^e2]: 第二份材料",
        )
        block = r[r.index("  - id: e1") : r.index("x-pw-facts:")]
        r = r.replace(
            "x-pw-facts:", block.replace("e1", "e2").replace("u1", "u2") + "x-pw-facts:"
        )
        (k / "topics/second.md").write_text(r)
        self.assertIn(
            "来源 e2", str(execute(self.p, "readiness")["remaining"]["timeline"])
        )

        static = r.replace(
            r.split("x-pw-facts:")[1].splitlines()[0],
            " {kind: static, source_id: e1, reason: 固定说明}",
        ).replace("x-pw-facts:", "x-pw-timeline:")
        (k / "topics/second.md").write_text(static)
        self.assertIn(
            "来源 e2", str(execute(self.p, "readiness")["remaining"]["timeline"])
        )

    def test_takeover_resume(self):
        root = self.p

        def call(*args, **kw):
            return execute(root, *args, **kw)

        def save(row, stage, code=0, **kw):
            entry = dict(
                path=row["path"],
                sha256=row["sha256"],
                item="试产",
                stage=stage,
                evidence="首段",
                **kw,
            )
            return call("work", "--record", data=json.dumps([entry]), code=code)

        self.assertEqual(call("takeover")["total"], 0)
        for path in (
            "01.txt",
            "02/纪要.md",
            "work/事项/预算.txt",
            "work/事项/过程.txt",
        ):
            f = root / path
            f.parent.mkdir(exist_ok=True, parents=True)
            f.write_text("试产需要六套。")
        snapshot = call("takeover", "--limit", "1")
        self.assertEqual(snapshot["remaining"], 3)
        self.assertEqual(snapshot["counts"], {"unread": 4})
        self.assertFalse((root / "knowledge/deliverables").exists())
        a = snapshot["batch"][0]
        b = call("takeover", "--offset", "1")["batch"][0]
        self.assertEqual(b["path"], "02/纪要.md")
        save(a, "reference", code=1)
        facts = dict(summary="试产需要六套", change="首版", why="试产备料")
        save(a, "reference", **facts)
        self.assertIn(a["page"], call("search", "试产需要六套")["hits"])
        second = call("takeover")
        self.assertEqual(second["batch"][0]["same_content_as"], a["path"])
        save(b, "defer")
        c, d = call("takeover")["batch"]
        save(c, "history", **dict(facts, why="待核实"))
        save(d, "ignore")
        self.assertEqual(call("takeover")["batch"], [])
        blocked = call("takeover", "--blocked")
        self.assertEqual(blocked["counts"], dict(reviewed=1, ignored=1, blocked=2))
        self.assertEqual([r["path"] for r in blocked["batch"]], [b["path"], c["path"]])
        save(b, "working", **facts)
        save(c, "history", **facts)
        self.assertEqual(call("takeover")["counts"], dict(reviewed=3, ignored=1))
        self.assertFalse(call("check", "--full", "--report")["issues"])
        verify = (
            "work",
            "--verify",
            b["path"],
            "--item",
            "试产",
            "--stage",
            "working",
            "--expected",
            b["sha256"],
        )
        self.assertTrue(call(*verify)["verified"])
        (root / b["path"]).write_text("七套")
        call(*verify, code=2)
        save(b, "history", code=1, **facts)
        self.assertEqual(call("takeover")["batch"][0]["path"], b["path"])
        (root / a["path"]).unlink()
        self.assertIn(a["path"], call("takeover")["missing"])
        self.assertNotIn("error", call("status")["work"])

    def test_takeover_large_folder(self):
        # Mix existing work and loose originals. Each call starts a new process.
        for i in range(145):
            base = self.p / ("work" if i % 2 else "旧目录") / str(i % 9)
            base.mkdir(parents=True, exist_ok=True)
            (base / f"{i}.txt").write_text(f"第 {i} 轮试验")
        seen = set()
        for remaining in range(145, 0, -12):
            view = execute(self.p, "takeover")
            self.assertEqual(view["counts"]["unread"], remaining)
            self.assertEqual(view["remaining"], max(0, remaining - 12))
            events = []
            for row in view["batch"]:
                path = row["path"]
                self.assertNotIn(path, seen)
                seen.add(path)
                events.append(
                    dict(
                        path=path,
                        sha256=row["sha256"],
                        stage="history",
                        item="试验记录",
                        summary=(self.p / path).read_text(),
                        change="按轮次归档",
                        why="核对试验覆盖",
                        evidence=path + " 第 1 行",
                    )
                )
            execute(self.p, "work", "--record", data=json.dumps(events))
        final = execute(self.p, "takeover")
        self.assertEqual(len(seen), 145)
        self.assertEqual(final["counts"], {"reviewed": 145})
        self.assertEqual(final["uncited"], 145)
        self.assertEqual(execute(self.p, "work")["scan"]["reused"], 145)
        self.assertEqual(execute(self.p, "work", "--apply")["archive"]["reused"], 145)
        self.assertEqual(execute(self.p, "storage")["objects"], 145)
        self.assertEqual(execute(self.p, "catalog", "试验记录")["total"], 145)
        self.assertFalse(final["batch"])
        self.assertFalse(final["pages"])

    def test_takeover_scope(self):
        for folder in ("node_modules", "nested", ".hidden"):
            (self.p / folder).mkdir()
            (self.p / folder / "x").write_text("skip")
        (self.p / "nested/.git").mkdir()
        (self.p / "outside").symlink_to(self.q)
        (self.p / "link").symlink_to(self.q / "knowledge/project.md")
        for name in (
            "README.md",
            "AGENTS.md",
            ".env",
            "private.pem",
            "~$abc.docx",
            "credentials.json",
        ):
            (self.p / name).write_text("skip")
        self.assertEqual(execute(self.p, "takeover")["total"], 0)
        import hashlib

        for path in (
            "nested/x",
            ".hidden/x",
            "node_modules/x",
            "README.md",
            "private.pem",
            "../Q2/knowledge/project.md",
            "outside/knowledge/project.md",
            "link",
        ):
            e = dict(
                path=path,
                sha256=hashlib.sha256((self.p / path).read_bytes()).hexdigest(),
                stage="ignore",
                item="不可访问",
                evidence="测试",
            )
            execute(self.p, "work", "--record", data=json.dumps([e]), code=1)
        self.assertFalse((self.p / "knowledge/deliverables").exists())

    def stage_file(self, content=b"first", base="input.txt"):
        import hashlib

        cache = self.p / ".workspace/cache"
        cache.mkdir(exist_ok=True)
        f = cache / base
        f.write_bytes(content)
        return [
            "--from",
            f.relative_to(self.p).as_posix(),
            "--sha256",
            hashlib.sha256(content).hexdigest(),
        ]

    def receipt(self, message="m1"):
        return dict(
            matter="报价",
            item="供方报价",
            summary="原件首行",
            evidence="第 1 页",
            origin=dict(
                channel="Outlook",
                original_filename="报价.xlsx",
                message_id=message,
                attachment_id="a",
            ),
        )

    def output(self):
        return dict(
            item="内部测算",
            summary="按件核算",
            why="核对报价",
            change="按需求整理",
            evidence="本轮清单",
        )

    def test_lineage(self):
        p = self.p
        src = self.stage_file()
        source = execute(p, "receive", *src, data=json.dumps(self.receipt()))["receipt"]
        sid = source["source_id"]
        material = record("Topic", "首轮预算", body="附表。[^e1]").replace(
            "    x-pw-kind: session",
            "    x-pw-kind: file\n    x-pw-sha256: "
            + src[-1]
            + "\n    x-pw-captured-at: '2026-12-12T12:00:00+08:00'",
        )
        execute(p, "put", "topics/test.md", "--expected", "new", data=material)
        src = self.stage_file(b"second")
        old = "work/报价/内部.txt"
        info = json.dumps(dict(self.output(), inputs=[sid]))
        execute(
            p,
            "produce",
            old,
            *src,
            "--expected",
            "new",
            "--apply",
            data=json.dumps(dict(self.output(), inputs=["s_" + "a" * 24])),
            code=2,
        )
        self.assertFalse((p / old).exists())
        created = execute(
            p, "produce", old, *src, "--expected", "new", "--apply", data=info
        )
        execute(p, "catalog", "--restore", sid, "--to", ".workspace/cache/check.xlsx")
        self.assertEqual((p / ".workspace/cache/check.xlsx").read_bytes(), b"first")
        first = execute(p, "catalog", "首轮预算")["matches"][0]
        self.assertEqual(first["used_by"], [created["version_id"]])
        self.assertEqual(first["knowledge"][0]["source"], "e1")
        new = "work/更新/改名.txt"
        (p / new).parent.mkdir()
        (p / new).write_bytes((p / old).read_bytes())
        args = ("relink", old, new, "--expected", src[-1], "--item", "内部测算")
        execute(p, *args, "--apply", code=2)
        (p / old).unlink()
        (p / new).write_bytes(b"changed")
        execute(p, *args, "--apply", code=2)
        (p / new).write_bytes(b"second")
        self.assertFalse(execute(p, *args)["applied"])
        moved = execute(p, *args, "--apply")
        self.assertEqual(created["version_id"], moved["version_id"])
        execute(
            p,
            "work",
            "--verify",
            new,
            "--expected",
            src[-1],
            "--item",
            "内部测算",
            "--stage",
            "working",
        )
        src2 = self.stage_file(b"third")
        edited = execute(
            p, "produce", new, *src2, "--expected", src[-1], "--apply", data=info
        )
        self.assertEqual(edited["artifact_id"], created["artifact_id"])
        self.assertNotEqual(edited["version_id"], created["version_id"])
        self.assertEqual(execute(p, "catalog", created["artifact_id"])["total"], 2)
        execute(p, "catalog", "--restore", sid, "--to", "work/原件.txt")
        self.assertEqual((p / "work/原件.txt").read_bytes(), b"first")
        execute(
            p, "catalog", "--restore", created["version_id"], "--to", "work/旧版.txt"
        )
        self.assertEqual((p / "work/旧版.txt").read_bytes(), b"second")

    def test_incremental_reuse(self):
        p = self.p
        src = self.stage_file()
        r = execute(p, "receive", *src, data=json.dumps(self.receipt()))
        sid = r["receipt"]["source_id"]
        self.assertIn(sid, execute(p, "readiness")["remaining"]["uncited_receipts"])
        folder = p / "work/报价"
        folder.mkdir(parents=True)
        f = folder / "手动放入.xlsx"
        f.write_bytes(b"first")
        row = execute(p, "takeover")["batch"][0]
        self.assertEqual(row["analysis_candidates"][0]["source_id"], sid)
        self.assertEqual(execute(p, "work", "--apply")["archive"]["reused"], 1)
        self.assertEqual(execute(p, "work")["scan"]["reused"], 1)
        stats = execute(p, "storage")
        self.assertEqual(
            (stats["objects"], stats["bytes"], stats["shared_objects"]), (1, 5, 1)
        )
        f.rename(folder / "new.xlsx")
        scan = execute(p, "work")["scan"]
        self.assertEqual(scan["move_candidates"], {"work/报价/new.xlsx": [row["path"]]})
        self.assertEqual(
            execute(p, "check", "--report", "--full")["work"]["scan"]["reused"], 0
        )
        obj = p / ".workspace/objects" / src[-1][:2] / src[-1]
        obj.write_bytes(b"wrong")
        execute(p, "work", "--apply", code=2)
        self.assertIn("归档", str(execute(p, "vault", "--verify", code=1)["errors"]))

    def test_tidy_confirmation(self):
        p = self.p
        rel = "work/报价/旧版.txt"
        f = p / rel
        f.parent.mkdir(parents=True)
        f.write_bytes(b"first")
        h = execute(p, "work")["pending"][rel]
        data = json.dumps([dict(self.output(), path=rel, sha256=h, stage="history")])
        execute(p, "work", "--record", data=data)

        def confirm():
            revision = execute(p, "tidy")["suggestions"][0]["revision"]
            q = execute(p, "tidy", "--queue", revision)["question"]
            execute(p, "tidy", "--apply", q, code=2)
            self.assertTrue(f.exists())
            execute(
                p,
                "answer",
                q,
                "executing",
                "--revision",
                revision,
                "--receipt",
                "模拟本人批准该份历史副本",
            )
            return q

        stale = confirm()
        f.write_bytes(b"another")
        execute(p, "tidy", "--apply", stale, code=2)
        self.assertEqual(f.read_bytes(), b"another")
        f.write_bytes(b"first")
        q = confirm()
        self.assertTrue(execute(p, "tidy", "--apply", q)["applied"])
        self.assertFalse(f.exists())
        self.assertEqual(execute(p, "storage")["archive_only_bytes"], 5)
        execute(p, "vault", "--restore", h, "--to", rel)
        self.assertEqual(f.read_bytes(), b"first")
        execute(p, "tidy", "--apply", q, code=2)
        self.assertTrue(f.exists())

    def test_receive(self):
        p = self.p
        src = self.stage_file()
        for mid in ("m1", "m1", "m2"):
            execute(p, "receive", *src, data=json.dumps(self.receipt(mid)))
        self.assertFalse((p / "work").exists())
        versions = execute(p, "vault", "--verify")["versions"]
        self.assertEqual(len(versions), 1)
        self.assertEqual(len(versions[src[-1]]["origins"]), 2)
        receive = self.receipt()
        receive["origin"]["original_filename"] = "id_rsa"
        execute(p, "receive", *src, data=json.dumps(receive), code=2)
        (p / ".workspace/archive-exclude").write_text("work/报价/*")
        execute(p, "receive", *src, data=json.dumps(self.receipt()), code=2)

    def test_produce(self):
        p = self.p
        rel = "work/报价/测算.txt"
        f = p / rel
        info = json.dumps(self.output())

        def run(path, src, h="new", *args, code=0):
            return execute(
                p, "produce", path, *src, "--expected", h, *args, data=info, code=code
            )

        first = self.stage_file()
        self.assertFalse(run(rel, first)["applied"])
        self.assertFalse(f.exists())
        self.assertTrue(run(rel, first, "new", "--apply")["applied"])
        other = "work/报价/新测算.txt"
        self.assertEqual(run(other, first)["existing"], [rel])
        run(other, first, "new", "--apply", code=2)
        second = self.stage_file(b"next")
        run(rel, second, "new", "--apply", code=2)
        h = first[-1]
        obj = p / ".workspace/objects" / h[:2] / h
        obj.write_bytes(b"broken")
        run(rel, second, h, "--apply", code=2)
        self.assertEqual(f.read_bytes(), b"first")
        obj.unlink()
        broken = p / "knowledge/topics/broken.md"
        broken.write_text("not a knowledge page")
        run(rel, second, h, "--apply", code=2)
        self.assertEqual(f.read_bytes(), b"first")
        broken.unlink()
        self.assertTrue(run(rel, second, h, "--apply")["applied"])
        self.assertEqual(obj.read_bytes(), b"first")
        self.assertEqual(f.read_bytes(), b"next")
        self.assertEqual(len(execute(p, "vault", "--verify")["versions"]), 2)
        run(rel, self.stage_file(), second[-1], "--apply")
        execute(
            p,
            "work",
            "--verify",
            rel,
            "--item",
            "内部测算",
            "--stage",
            "working",
            "--expected",
            h,
        )
        run("work/报价/foo.tmp", second, "new", "--apply", code=2)
        run("work/报价/../foo", second, "new", "--apply", code=2)

    def test_new_work_file(self):
        p = self.p
        rel = "work/资料/内部笔记.txt"
        info = self.output()
        del info["change"]
        first = self.stage_file()
        def create(src, expected, fields, code=0):
            return execute(p, "produce", rel, *src, "--expected", expected,
                           "--apply", data=json.dumps(fields), code=code)
        create(first, "new", dict(info, evidence=""), code=2)
        self.assertTrue(create(first, "new", info)["applied"])
        page = next((p / "knowledge/deliverables").glob("work-*.md"))
        self.assertIn("新建工作文件", page.read_text())
        second = self.stage_file(b"revision")
        create(second, "new", info, code=2)
        create(second, first[-1], info, code=2)
        self.assertEqual((p / rel).read_bytes(), b"first")

    def test_vault_versions_and_origins(self):
        p = self.p
        f = p / "work/附件.xlsx"
        f.parent.mkdir()
        f.write_bytes(b"v1")
        objects = p / ".workspace/objects"
        h = execute(p, "work")["pending"]["work/附件.xlsx"]
        execute(p, "check", "--full", "--report")
        self.assertFalse(objects.exists())
        entries = [
            dict(
                path="work/附件.xlsx",
                sha256=h,
                stage="reference",
                item="报价",
                evidence="邮件第一个附件",
                summary="首版报价",
                why="询价",
                change="首版",
                origin=dict(
                    channel="Outlook",
                    original_filename="附件.xlsx",
                    message_id=mid,
                    attachment_id="A",
                ),
            )
            for mid in ["msg1", "msg2"]
        ]
        r = execute(p, "work", "--record", data=json.dumps(entries))
        self.assertEqual(r["archive"]["created"], [h])
        doc = next((p / "knowledge/deliverables").glob("*.md"))
        for mid in ("msg1", "msg2"):
            self.assertIn(mid, doc.read_text())
        f.rename(p / "work/旧.xlsx")
        f.write_bytes(b"v2")
        r = execute(p, "work", "--apply")
        self.assertEqual(len(r["archive"]["created"]), 1)
        self.assertEqual(len(list(objects.glob("*/*"))), 2)
        self.assertEqual(execute(p, "work", "--apply")["archive"]["created"], [])
        (p / "work/旧.xlsx").unlink()
        versions = execute(p, "vault", "--verify")["versions"]
        self.assertEqual(len(versions[h]["paths"]), 2)
        self.assertEqual(
            [o["message_id"] for o in versions[h]["origins"]], ["msg1", "msg2"]
        )
        self.assertEqual(versions[h]["live"], [])
        for dest in ["work/附件.xlsx", "work/../other", "knowledge/project.md"]:
            execute(p, "vault", "--restore", h, "--to", dest, code=2)
        self.assertEqual(f.read_bytes(), b"v2")
        f.unlink()
        execute(p, "vault", "--restore", h, "--to", "work/附件.xlsx")
        self.assertEqual(f.read_bytes(), b"v1")
        f.write_bytes(b"manual edit")
        obj = objects / h[:2] / h
        self.assertEqual(obj.read_bytes(), b"v1")
        obj.write_bytes(b"corrupt")
        self.assertTrue(execute(p, "vault", "--verify", code=1)["errors"])
        execute(p, "vault", "--restore", h, "--to", "work/另存.xlsx", code=2)
        self.assertFalse((p / "work/另存.xlsx").exists())

    def test_vault_record_scope_and_link(self):
        p = self.p
        w = p / "work"
        w.mkdir()
        (w / "A").write_text("A")
        (w / "B").write_text("B")
        pending = execute(p, "work")["pending"]
        h = pending["work/A"]
        event = dict(
            path="work/A",
            sha256=h,
            item="样本",
            stage="reference",
            summary="A",
            change="初版",
            why="测试",
            evidence="第一行",
        )
        result = execute(p, "work", "--record", data=json.dumps([event]))
        self.assertEqual(result["archive"]["created"], [h])
        self.assertEqual(execute(p, "vault")["pending"], [pending["work/B"]])
        obj = p / ".workspace/objects" / h[:2] / h
        obj.unlink()
        obj.symlink_to(w / "A")
        execute(p, "vault", "--restore", h, "--to", "work/C", code=2)
        self.assertFalse((w / "C").exists())

    def test_vault_scope_and_backfill(self):
        p = self.p
        w = p / "work"
        w.mkdir()
        for name in ("secret.key", "private.txt", "note"):
            (w / name).write_text(name)
        (p / ".workspace/archive-exclude").write_text("work/private*")
        (w / "link").symlink_to(self.q)
        execute(p, "check", "--full")
        status = execute(p, "status")["work"]["archive"]
        self.assertEqual(len(status["pending"]), 1)
        self.assertEqual(len(status["excluded"]), 2)
        h = status["pending"][0]
        self.assertEqual(execute(p, "work", "--apply")["archive"]["created"], [h])
        execute(p, "vault", "--restore", h, "--to", "work/link/other", code=2)
        self.assertFalse((self.q / "other").exists())
        (w / "note").unlink()
        (p / ".workspace/objects" / h[:2] / h).unlink()
        self.assertIn(h, execute(p, "vault")["unavailable"])

    def test_work_capture(self):
        f = self.p / "work/试点/材料"
        f.mkdir(parents=True)
        names = [
            "清单 [A].xlsx",
            "演示.pptx",
            "示意图.png",
            "说明",
            "交付.zip",
            "模型.bin",
        ]
        for name in names + ["~$清单.xlsx", ".DS_Store", "半成品.tmp"]:
            (f / name).write_bytes(b"abc" + name.encode())
        (f / "link").symlink_to(self.q / "knowledge/project.md")
        (f / "outside").symlink_to(self.q)
        k = self.p / "knowledge"
        directory = k / "deliverables"
        result = execute(self.p, "check", "--report")
        self.assertEqual(len(result["work"]["pending"]), len(names))
        self.assertFalse(directory.exists())
        self.assertNotIn("试点", str(execute(self.q, "dispatch")))
        (doc,) = directory.glob("*.md")
        self.assertIn(doc.name, (k / "index.md").read_text())
        self.assertFalse(execute(self.p, "check", "--full")["applied"])
        self.assertTrue(execute(self.p, "search", "演示")["hits"])
        raw = doc.read_text()
        (f / "模型.bin").rename(f / "新模型.bin")
        (f / "说明").unlink()
        execute(self.p, "work", "--apply")
        self.assertIn("新模型.bin", doc.read_text())
        self.assertIn("原路径已变更或缺失", doc.read_text())
        doc.write_text(raw + "人工补充")
        self.assertTrue(execute(self.p, "check", code=1)["errors"])
        self.assertEqual(doc.read_text(), raw + "人工补充")
        doc.unlink()
        self.assertTrue(execute(self.p, "check", code=1)["errors"])
        self.assertFalse(doc.exists())

    def test_work_process_file(self):
        p = self.p
        path = "work/预览.png"
        f = p / path
        f.parent.mkdir()
        f.write_bytes(b"draft")
        h = execute(p, "work")["pending"][path]
        skip = dict(
            path=path, sha256=h, stage="ignore", item="预览", evidence="临时渲染"
        )
        self.assertFalse(
            execute(p, "work", "--record", data=json.dumps([skip]))["work"]["pending"]
        )
        saved = f.stat()
        f.write_bytes(b"final")
        os.utime(f, ns=(saved.st_atime_ns, saved.st_mtime_ns))
        self.assertIn(path, execute(p, "status")["work"]["pending"])
        self.assertIn(path, execute(p, "check", "--full")["work"]["pending"])

    def test_work_versions(self):
        p = self.p
        f = p / "work/验证/报告_v1.pdf"
        f.parent.mkdir(parents=True)
        path = f.relative_to(p).as_posix()
        f.write_bytes(b"v1")
        h = execute(p, "status")["work"]["pending"][path]
        first = dict(
            path=path,
            sha256=h,
            item="验收报告",
            stage="working",
            summary="首次验证",
            change="首版",
            why="客户要求补测",
            evidence="会议纪要 #123 第三段",
            at="2025-09-01T12:00:00+08:00",
        )
        approved = dict(
            path=path,
            sha256=h,
            item="验收报告",
            stage="approved",
            evidence="审批 #123",
            at="2025-09-02T12:00:00+08:00",
        )
        sent = dict(
            approved,
            stage="external",
            evidence="已发邮件 #456 附件一",
            at="2025-09-03T12:00:00+08:00",
        )

        def write(*events, code=0):
            return execute(p, "work", "--record", data=json.dumps(events), code=code)

        write(approved, code=1)
        write(first, dict(approved, evidence=""), code=1)
        incomplete = dict(first, why="待核实")
        self.assertIn(path, write(incomplete, approved, sent)["work"]["pending"])
        self.assertNotIn(path, write(first, approved, sent)["work"]["pending"])
        self.assertFalse(write(first, approved, sent)["applied"])
        g = f.with_name("报告_v2.pdf")
        g.write_bytes(b"v2")
        new = g.relative_to(p).as_posix()
        second = dict(
            first,
            path=new,
            sha256=execute(p, "work")["pending"][new],
            change="增补耐久结论",
            at="2025-09-04T12:00:00+08:00",
        )
        write(second)
        versions = execute(p, "status")["work"]["versions"]
        self.assertEqual(
            {v["stage"]: v["path"] for v in versions},
            {"working": new, "approved": path, "external": path},
        )
        check = execute(p, "rehearsal")
        self.assertEqual({v["stage"]: v["path"] for v in check["outputs"]},
                         {"working": new, "approved": path, "external": path})
        doc = p / "knowledge" / versions[0]["page"]
        self.assertIn("客户要求补测", doc.read_text())
        self.assertIn("增补耐久结论", doc.read_text())
        verify = [
            "work",
            "--verify",
            path,
            "--item",
            "验收报告",
            "--expected",
            h,
            "--stage",
            "approved",
        ]
        self.assertTrue(execute(p, *verify)["verified"])
        f.write_bytes(b"altered")
        execute(p, *verify, code=2)
        write(sent, code=1)
        result = execute(p, "check")["work"]
        self.assertEqual(result["missing"], [path])
        self.assertIn(path, result["pending"])
        self.assertIn(h, doc.read_text())
        self.assertEqual(execute(p, "check")["applied"], [])

    def test_isolation(self):
        clone = self.base / "copy"
        shutil.copytree(self.p, clone)
        execute(clone, "check", "--automatic", code=2)
        execute(clone, "register", "--target", code=2)
        self.settings(self.p, False)
        self.assertEqual([x["project"] for x in execute(self.q, "dispatch")], ["Q2"])
        execute(self.p, "check", "--automatic", code=2)
        self.settings(self.p)
        self.p.rename(self.base / "moved")
        result = execute(self.q, "dispatch", code=1)
        self.assertEqual(
            {x["project"]: x["status"] for x in result}, {"Q2": "ok", "P7": "failed"}
        )
        self.assertNotIn(str(self.base), json.dumps(result))
        (self.base / "moved").rename(self.p)
        self.settings(self.p, False)
        execute(self.p, "archive")
        self.assertEqual(len(execute(self.q, "dispatch")), 1)

    def test_report_and_repair(self):
        k = self.p / "knowledge"
        (k / "topics/a.md").write_text(record("Topic", "A", body="[证据](old/b.md)"))
        (k / "topics/b.md").write_text(record("Topic", "B"))
        snapshot = lambda: {
            str(p): p.read_bytes() for p in self.p.rglob("*") if p.is_file()
        }
        before = snapshot()
        preview = execute(self.p, "check", "--report", "--full")
        self.assertIn("topics/a.md", preview["proposed"])
        self.assertEqual(snapshot(), before)
        self.assertIn("topics/a.md", execute(self.p, "check")["applied"])
        self.assertIn("](b.md)", (k / "topics/a.md").read_text())
        self.assertEqual(execute(self.p, "check")["applied"], [])
        self.assertEqual(execute(self.p, "check", "--due")["mode"], "covered")
        self.assertEqual(
            execute(self.p, "check", "--page", "topics/b.md")["mode"], "partial"
        )

    def test_commitment_followup(self):
        p = self.p
        sample = "下周给你新版成本表。\nPlease confirm by Friday.\n抄送知悉\n不用再提供了。"
        hits = execute(p, "scan", data=sample)["leads"]
        self.assertEqual([x["line"] for x in hits], [1, 2, 4])
        self.assertEqual(hits[0]["signals"], ["承诺", "期限"])
        self.assertIn("变更或结束", hits[-1]["signals"])
        self.assertFalse(execute(p, "questions"))
        row = dict(
            key="quote",
            item="报价",
            round="r1",
            kind="self",
            owner="human:owner",
            state="candidate",
            title="更新报价",
            source_id="e1",
            when="下周",
        )

        def source(data):
            return record("Topic", "沟通", "x-pw-commitments: " + json.dumps([data]))

        path = p / "knowledge/topics/chat.md"
        path.write_text(source(row))
        (path.parent / "copy.md").write_text(source(row))
        queue = ("review", "--queue", "--commitments-only")
        self.assertEqual(len(execute(p, "review")["commitments"]), 1)
        self.assertFalse(execute(p, "questions"))
        preview = execute(p, "brief")
        self.assertIn("待复核入队", str(preview["gaps"]))
        self.assertEqual(preview["review_needed"]["unqueued_commitments"], 1)
        self.assertEqual(preview["review_needed"]["commitment_questions"], 0)
        first = execute(p, *queue)["questions"][0]
        self.assertIsNone(first["due"])
        self.assertEqual(len(first["refs"]), 2)
        self.assertEqual(first, execute(p, *queue)["questions"][0])
        self.assertFalse(execute(p, "review")["tasks"])
        preview = execute(p, "brief")["review_needed"]
        self.assertEqual(preview["unqueued_commitments"], 0)
        self.assertEqual(preview["commitment_questions"], 1)
        self.assertFalse(execute(self.q, "questions"))
        execute(
            p,
            "answer",
            first["id"],
            "ignored",
            "--receipt",
            "暂不跟进",
            "--revision",
            first["revision"],
        )
        self.assertFalse(execute(p, *queue)["questions"])
        row.pop("when")
        row["due"] = "2030-12-20"
        path.write_text(source(row))
        self.assertIn("承诺有冲突", str(execute(p, *queue)["gaps"]))
        self.assertFalse(execute(p, "questions"))
        (path.parent / "copy.md").write_text(source(row))
        second = execute(p, *queue)["questions"][0]
        self.assertEqual(execute(p, "brief")["decisions"]["total"], 1)
        path.write_text(source(dict(row, due="2031-12-20")))
        interrupted = execute(p, "brief")
        self.assertFalse(interrupted["decisions"]["total"])
        self.assertIn("承诺已变更", str(interrupted["gaps"]))
        path.write_text(source(row))
        self.assertEqual(second["id"], first["id"])
        self.assertNotEqual(second["revision"], first["revision"])
        task = record(
            "Task",
            "更新报价",
            'x-pw-scope: {item: 报价, round: r1}\nx-pw-owner: human:owner\nx-pw-state: open\nx-pw-next: 核对\nx-pw-done-when: sent\nx-pw-due: "2030-12-20"',
        )

        def promote(q, raw, code):
            return execute(
                p,
                "put",
                "tasks/a.md",
                "--expected",
                "new",
                "--authorization",
                "e1",
                "--question",
                q["id"],
                "--revision",
                q["revision"],
                data=raw,
                code=code,
            )

        promote(first, task, 2)
        promote(second, task, 2)
        task = task.replace("turn: u1", "turn: u2").replace(
            "    author:",
            '    x-pw-confirm: "Q-1@' + second["revision"] + '"\n    author:',
        )
        promote(second, task.replace("2030", "2031"), 2)
        promote(second, task, 0)
        result = execute(p, *queue)
        self.assertFalse(result["questions"])
        self.assertFalse(result["commitments"])
        self.assertEqual(len(result["tasks"]), 1)
        self.assertEqual(execute(p, "brief")["work"]["total"], 1)

    def test_waiting_withdrawal(self):
        p = self.p
        path = p / "knowledge/topics/meeting.md"
        fields = "x-pw-commitments: [{item: 成本, round: r1, key: cost, owner: 供应商, kind: waiting, title: 报成本, state: candidate, source_id: e1}]"
        raw = record("Topic", "会议", fields).replace("human:owner", "vendor")
        path.write_text(raw)
        queued = execute(p, "review", "--queue")
        self.assertIn("等待他人", queued["questions"][0]["summary"])
        path.write_text(
            raw.replace("candidate", "withdrawn")
            .replace("e1", "e2")
            .replace("turn: u1", "turn: u2")
        )
        self.assertFalse(execute(p, "review", "--queue")["questions"])
        self.assertFalse(execute(p, "review")["tasks"])
        path.write_text(raw.replace("waiting", "self"))
        execute(p, "review", "--queue", code=2)

    def test_people_and_aliases(self):
        p = self.p
        fields = """x-pw-aliases: [Alex]
x-pw-organization: {company: 示例公司, department: 采购, position: 经理, source_id: e1}
x-pw-roles:
  - {role: 审核人, scope: 价格核算, source_id: e1, valid_from: "2020-01-01"}
  - {role: 旧职务, scope: 样件, source_id: e1, valid_until: "2020-01-01"}
x-pw-contacts:
  - {channel: email, value: "a@example.invalid", source_id: e1, checked_at: "2022-01-01", preferred: true}
  - {channel: open_id, tenant: demo, value: old, source_id: e1, checked_at: "2021-01-01", valid_until: "2022-01-01"}"""
        person = record("Person", "模拟甲", fields)

        def put(name, data, code=0):
            execute(p, "put", name, "--expected", "new", data=data, code=code)

        put("people/a.md", person.replace("tenant: demo, ", ""), 2)
        put("people/a.md", person)
        put(
            "people/b.md",
            person.replace("示例公司", "另一公司").replace("a@example", "b@example"),
        )
        put(
            "glossary.md",
            record(
                "Reference",
                "术语表",
                "x-pw-terms: [{name: 价格核算, aliases: [QTE, 报价], source_id: e1}]",
            ),
        )
        put(
            "topics/first.md",
            record("Topic", "价格核算标准", "x-pw-aliases: [CostRule]"),
        )
        put("topics/second.md", record("Topic", "价格核算标准说明"))
        self.assertEqual(len(execute(p, "people", "Alex")["matches"]), 2)
        result = execute(
            p,
            "people",
            "--role",
            "审核",
            "--item",
            "QTE",
            "--org",
            "示例",
            "--contacts",
        )["matches"]
        self.assertEqual(len(result), 1)
        self.assertEqual(
            [i["value"] for i in result[0]["contacts"]], ["a@example.invalid"]
        )
        self.assertNotIn("@", str(execute(p, "people")))
        index = (p / "knowledge/people/index.md").read_text()
        self.assertIn("email（首选）", index)
        self.assertNotIn("@", index)
        self.assertNotIn("旧职务", index)
        self.assertFalse(execute(p, "search", "旧职务")["hits"])
        self.assertIn("people/a.md", execute(p, "search", "审核人")["hits"])
        for term in ("CostRule", "qte"):
            self.assertIn("topics/second.md", execute(p, "search", term)["hits"])
        self.assertNotIn(
            "topics/second.md", execute(p, "search", "QTE", "--history")["hits"]
        )
        put("topics/other.md", record("Topic", "别的概念", "x-pw-aliases: [QTE]"))
        result = execute(p, "search", "QTE")
        self.assertTrue(result["ambiguous"])
        self.assertNotIn("topics/second.md", result["hits"])

    def test_local_deadlines(self):
        from datetime import datetime, timezone
        from core import PROJECT_ZONE, ZoneInfo, urgency, date, display_due

        token = PROJECT_ZONE.set(ZoneInfo("America/New_York"))
        try:
            for hour, state in [(3, "48小时内"), (4, "今日到期")]:
                self.assertEqual(
                    urgency(
                        "2026-07-04", datetime(2026, 7, 4, hour, tzinfo=timezone.utc)
                    ),
                    state,
                )
            self.assertEqual(
                urgency("2026-07-04", date("2026-07-05T04:00:00Z")), "已到期"
            )
            self.assertIn("-05:00", display_due("2026-01-01T10:00:00Z"))
            self.assertIn("-04:00", display_due("2026-07-01T10:00:00Z"))
        finally:
            PROJECT_ZONE.reset(token)
        p = self.p
        cfg = p / ".workspace/sources.yaml"
        data = json.loads(cfg.read_text())
        cfg.write_text(json.dumps(dict(data, timezone="Asia/Tokyo")))
        for i, due in enumerate(("2001-01-01", "2001-01-02T09:00:00+08:00")):
            raw = record(
                "Task",
                "报价" + str(i),
                'x-pw-owner: human:owner\nx-pw-state: doing\nx-pw-done-when: sent\nx-pw-due: "'
                + due
                + '"',
            )
            execute(
                p,
                "put",
                "tasks/" + str(i) + ".md",
                "--expected",
                "new",
                "--authorization",
                "e1",
                data=raw,
            )
        text = (p / "knowledge/tasks/index.md").read_text()
        self.assertIn("2001-01-01（仅日期）", text)
        self.assertIn("10:00:00+09:00 Asia/Tokyo", text)
        self.assertEqual(execute(p, "brief")["overdue"]["total"], 2)
        cfg.write_text(json.dumps(dict(data, timezone="Invalid/Zone")))
        execute(p, "brief", code=2)

    def test_shared_preferences(self):
        def consent(p, action, sid):
            path = p / "knowledge/project.md"
            raw = path.read_text()
            block = (
                raw[raw.index("  - id: e1") :]
                .split("\n\n---")[0]
                .split("\n  - id: ", 1)[0]
            )
            block = block.replace("id: e1", "id: " + sid).replace(
                "turn: u1", "turn: " + sid
            )
            path.write_text(
                raw.replace(
                    "\n\n---",
                    "\n" + block + '\n    x-pw-profile: "' + action + '"\n\n---',
                )
                + f"\n已确认。[^{sid}]\n[^{sid}]: 本人\n"
            )
            return execute(p, "profile", *action.split(), "--authorization", sid)

        p, q = self.p, self.q
        execute(p, "profile", "enable", "--authorization", "e1", code=2)
        consent(p, "enable", "a")
        consent(p, "set length 简短", "b")
        execute(p, "profile", "set", "length", "简短", "--authorization", "b", code=2)
        execute(
            p, "profile", "set", "length", "客户资料", "--authorization", "b", code=2
        )
        self.assertFalse(execute(q, "brief")["preferences"]["enabled"])
        self.assertEqual(consent(q, "enable", "c")["inherited"], {"length": "简短"})
        (q / "knowledge/preferences").mkdir()
        execute(
            q,
            "put",
            "preferences/length.md",
            "--expected",
            "new",
            "--authorization",
            "e1",
            data=record("Preference", "详情", "x-pw-pattern: length"),
        )
        self.assertFalse(execute(q, "brief")["preferences"]["inherited"])
        self.assertEqual(
            execute(p, "brief")["preferences"]["inherited"], {"length": "简短"}
        )
        self.assertEqual(
            json.loads((self.base / "home/preferences.json").read_text()),
            {"length": "简短"},
        )
        consent(p, "unset length", "d")
        self.assertFalse(consent(q, "disable", "e")["enabled"])

    def test_understanding_assessment(self):
        p = self.p
        path = p / "knowledge/project.md"
        path.write_text(
            record(
                "Project",
                "模拟",
                "x-pw-understanding: {成功标准: {state: 已知, refs: [e1]}}",
            )
        )
        case = execute(p, "assess")
        data = {
            k: case[k] for k in ("revision", "roles", "open_tasks", "candidate_reviews")
        }
        data["answers"] = {
            k: dict(state=v["state"], answer="需核实", impact="查证")
            for k, v in case["dimensions"].items()
        }

        def submit(code=0):
            return execute(p, "assess", "--check", data=json.dumps(data), code=code)

        self.assertIn("成功标准", submit(1)["issues"])
        data["answers"]["成功标准"] = dict(state="已知", refs=["e1"], answer="试用验收")
        self.assertTrue(submit()["requires_semantic_review"])
        data["roles"] = [{"role": "审批人"}]
        self.assertFalse(submit(1)["matched"])
        path.write_text(path.read_text() + "\n新版本")
        submit(2)

    def test_opening_brief(self):
        from datetime import datetime, timezone, timedelta

        p = self.p
        k = p / "knowledge"
        stamp = datetime.now(timezone.utc).replace(microsecond=0)
        def at(hours):
            return (stamp + timedelta(hours=hours)).isoformat()

        (k / "project.md").write_text(record(
            "Project", "模拟项目", body="# 目标与阶段\n目标是试用，现阶段在验收。[^e1]\n"
            "## 个人策略（仅本人）\n不展示的策略。[^e1]"))
        facts = [dict(key="需求", value=v, source_id="e1", effective_from=at(h), state=s)
                 for h, v, s in [(-1, "有效", "current"), (-2, "已替换", "historical"),
                                 (-180, "历史补录", "current"), (2, "未来", "current"),
                                 (-3, "未定", "pending")]]
        page = "topics/change.md"
        topic = record("Topic", "变更", "x-pw-facts: " + json.dumps(facts),
                       "## 待核实\n验收口径未定。[^e1]")
        (k / page).write_text(topic.replace("turn: u1", "tenant: demo, chat_id: sample"))
        args = ["sources", "--page", page, "--focus", "验收"]
        hit = execute(p, *args)["matches"][0]
        receipt = dict(id=hit["id"], expected=hit["expected"], complete=True,
                       through=at(-2), position="private-id")
        execute(p, *args, "--record", data=json.dumps(receipt))
        for title, h, state in [("逾期", -3, "doing"), ("临期", 47, "awaiting_me"),
                                ("等待", 60, "awaiting_other"), ("草稿", -1, "open")]:
            raw = record("Task", title, "x-pw-owner: human:owner\nx-pw-state: " + state
                         + '\nx-pw-done-when: sent\nx-pw-due: "' + at(h) + '"')
            if title == "草稿":
                raw = raw.replace("status: stable", "status: draft")
            (k / "tasks" / (title + ".md")).write_text(raw)
        for i, priority in enumerate(["normal", "urgent", "urgent", "blocking", "urgent"]):
            execute(p, "ask", str(i), "确认" + str(i), "--ref", "demo", "--revision", "1",
                    "--priority", priority)
        for q, action in [("Q-2", "notified"), ("Q-3", "later"), ("Q-5", "ignored")]:
            execute(p, "answer", q, action, "--revision", "1", "--receipt", "demo",
                    *(["--wake", at(24)] if action == "later" else []))
        execute(p, "ask", "soon", "临期确认", "--ref", "demo", "--revision", "1",
                "--due", at(12))
        db = p / ".workspace/state.sqlite"
        before = db.read_bytes()
        result = execute(p, "brief")
        self.assertIn("验收", result["goal_and_stage"])
        self.assertNotIn("不展示的策略", str(result))
        self.assertNotIn("private-id", str(result))
        self.assertEqual(result["freshness"]["latest_individual_check"], at(-2))
        self.assertEqual(result["freshness"]["external_queries"], 0)
        self.assertEqual(result["work"]["total"], 2)
        self.assertEqual(result["waiting"]["items"][0]["title"], "等待")
        self.assertEqual(result["decisions"]["total"], 4)
        self.assertEqual(len(result["decisions"]["items"]), 3)
        self.assertEqual(result["alerts"]["total"], 3)
        opening = execute(p, "rehearsal")["brief"]
        self.assertEqual(opening["alerts"], 3)
        self.assertEqual([a["target"] for a in opening["first_alerts"]],
                         ["Q-6", "tasks/逾期.md", "tasks/临期.md"])
        self.assertEqual([r.get("id", r.get("title")) for r in result["alerts"]["items"]],
                         ["Q-6", "逾期", "临期"])
        self.assertEqual([f["value"] for f in result["changes_7d"]["items"]], ["有效"])
        self.assertIn("验收口径", str(result["gaps"]))
        self.assertFalse(result["errors"])
        self.assertEqual(db.read_bytes(), before)
        self.assertEqual(execute(self.q, "brief")["alerts"]["total"], 0)
        execute(p, "--review-project", "P7", "brief", code=2)
        (k / "topics/bad.md").write_text("无效数据")
        self.assertEqual(execute(p, "brief", code=1)["error_count"], 1)

    def test_questions(self):
        for r in (self.p, self.q):
            for i in ("a", "b", "c"):
                self.assertEqual(
                    execute(
                        r, "ask", "r1/price", "冲突", "--ref", i, "--revision", "1"
                    ),
                    "Q-1",
                )
        self.assertEqual(len(execute(self.p, "questions")[0]["refs"]), 3)
        execute(
            self.p,
            "answer",
            "Q-1",
            "later",
            "--revision",
            "1",
            "--receipt",
            "turn-4",
            "--wake",
            "2099-01-01T00:00:00Z",
        )
        self.assertFalse(execute(self.p, "questions"))
        execute(
            self.p,
            "ask",
            "r1/price",
            "紧急",
            "--ref",
            "d",
            "--revision",
            "2",
            "--priority",
            "urgent",
        )
        execute(
            self.p,
            "answer",
            "Q-1",
            "closed",
            "--revision",
            "1",
            "--receipt",
            "old",
            code=2,
        )
        for _ in range(2):
            execute(
                self.p,
                "answer",
                "Q-1",
                "notified",
                "--revision",
                "2",
                "--receipt",
                "delivered",
            )
        self.assertTrue(execute(self.p, "questions")[0]["delivered"])
        execute(
            self.p,
            "answer",
            "Q-1",
            "closed",
            "--revision",
            "2",
            "--receipt",
            "verified",
        )
        self.assertFalse(execute(self.p, "questions"))
        self.assertEqual(len(execute(self.q, "questions")), 1)

    def observe(self, i, text="复核报价", extra="", matter="报价", pattern="quote"):
        raw = record(
            "Topic",
            "报价",
            f"""x-pw-scope: {{item: {matter}, round: r1}}
x-pw-observations:
  - {{kind: skill, key: {pattern}, value: {text}, source_id: e1{extra}}}""",
        )
        path = self.p / f"knowledge/topics/q{i}.md"
        path.write_text(raw.replace("turn: u1", f"turn: u{i}"))
        return path

    def test_skill_discovery(self):
        p = self.p
        for i in range(3):
            self.observe(i)
        q = execute(p, "review", "--queue")["questions"][0]
        path = p / ".agents/skills/check-quote/SKILL.md"
        path.parent.mkdir(parents=True)
        path.write_text(
            "---\nname: check-quote\ndescription: 核对报价表\nx-pw-pattern: quote\nx-pw-aliases: [复核报价]\n---\n读取最新版。"
        )
        index = p / "knowledge/skills/index.md"
        self.assertTrue(
            execute(p, "status", "--brief")["skills"]["index_needs_refresh"]
        )
        self.assertEqual(
            execute(p, "skills", "复核报价")["review"][0]["name"], "check-quote"
        )
        self.assertFalse(execute(p, "skills", "报价")["matches"])
        self.assertFalse(execute(self.q, "skills")["review"])
        self.assertNotIn("check-quote", index.read_text())
        self.assertFalse(execute(p, "review", "--queue")["candidates"])
        self.assertFalse(execute(p, "questions"))
        self.assertIn("skills/index.md", execute(p, "skills", "--refresh")["applied"])
        self.assertIn("check-quote", index.read_text())
        self.assertIn("skills/index.md", (p / "knowledge/index.md").read_text())
        self.assertFalse(execute(p, "skills", "--refresh")["applied"])
        index.write_text("保留手改")
        self.assertIn("skills/index.md", execute(p, "skills", "--refresh")["issues"])
        self.assertEqual(index.read_text(), "保留手改")
        path.parent.rename(p / ".agents/archived")
        execute(
            p,
            "answer",
            q["id"],
            "ignored",
            "--revision",
            q["revision"],
            "--receipt",
            "本项目不需要",
        )
        self.observe(4, "核对报价")
        self.assertFalse(execute(p, "review", "--queue")["candidates"])

    def test_skill_suggestions(self):
        p = self.p
        first = self.observe(1)
        self.assertFalse(execute(p, "review")["candidates"])
        self.observe(2, extra=", signal: exception", matter="例外")
        (first.parent / "copy.md").write_text(
            first.read_text().replace("item: 报价", "item: 复印")
        )
        self.assertFalse(execute(p, "review")["candidates"])
        self.observe(3, matter="独立报价")
        suggestion = execute(p, "review")["candidates"][0]
        self.assertEqual(
            (suggestion["count"], suggestion["reason"]), (2, "两个独立事项")
        )
        self.observe(
            4, extra=", signal: complex, reason: 需多轮校核", pattern="compare"
        )
        source = self.observe(5, extra=", signal: requested", pattern="update")
        self.assertEqual(len(execute(p, "review", "--queue")["questions"]), 3)
        self.assertFalse((p / ".agents").exists())
        source.write_text(source.read_text().replace("human:owner", "agent:bot"))
        self.assertTrue(execute(p, "review", code=1)["errors"])
        self.observe(5, extra=", signal: complex", pattern="update")
        self.assertTrue(execute(p, "review", code=1)["errors"])

    def skill_approval(self, name, revision, user="human:owner"):
        raw = record("Decision", "批准本项目试用").replace("human:owner", user)
        raw = raw.replace(
            "    x-pw-kind:", f'    x-pw-skill-revision: "{revision}"\n    x-pw-kind:'
        )
        page = f"topics/{name}.md"
        (self.p / "knowledge" / page).write_text(raw)
        return page + "#e1"

    def skill_version(self, text, expected="new"):
        cmd = (
            "skill",
            "draft",
            "quote",
            "--expected",
            expected,
            "--ref",
            "project.md#e1",
        )
        draft = execute(self.p, *cmd, data=text)
        verify = ("skill", "verify", "quote", "--revision", draft["revision"])
        return execute(
            self.p, *verify, "--normal", "两行均匹配", "--exception", "旧版本被截停"
        )["revision"]

    def test_skill_lifecycle(self):
        p = self.p
        text = """---
name: quote
description: 复核报价表
x-pw-aliases: [成本核对]
---
按料号逐行复核。错版时停止并核对来源。
"""
        self.observe(1, extra=", signal: requested")
        execute(p, "review", "--queue")
        file = p / ".agents/skills/quote/SKILL.md"
        index = p / "knowledge/skills/index.md"
        draft = (
            "skill",
            "draft",
            "quote",
            "--expected",
            "new",
            "--ref",
            "topics/q1.md#e1",
        )
        v1 = execute(p, *draft, data=text)["revision"]
        self.assertIn("草稿待验证", index.read_text())
        self.assertFalse(execute(p, "skills", "报价")["matches"])
        self.assertFalse(execute(p, "review")["candidates"])
        execute(p, *draft, data=text, code=2)
        activate = ("skill", "activate", "quote", "--revision")
        execute(p, *activate, v1, "--authorization", "topics/q1.md#e1", code=2)
        verify = ("skill", "verify", "quote", "--revision", v1, "--normal", "通过")
        execute(p, *verify, "--exception", "通过", code=2)
        v2 = execute(p, *verify, "--exception", "旧版本已拦截")["revision"]
        self.assertNotEqual(v1, v2)
        self.assertIn("待确认", index.read_text())
        queue = execute(p, "questions")
        self.assertEqual([q["identity"] for q in queue], ["approve/skill/quote"])
        self.assertEqual(queue[0]["revision"], v2)
        self.assertEqual(execute(p, "check", "--report")["questions"], 1)
        self.assertNotIn("按料号", index.read_text())
        for ref in (
            "topics/q1.md#e1",
            self.skill_approval("old", v1),
            self.skill_approval("agent", v2, "agent:worker"),
        ):
            execute(p, *activate, v2, "--authorization", ref, code=2)
        self.assertFalse(file.exists())
        auth = self.skill_approval("approve", v2)
        execute(
            p, "--review-project", "P7", *activate, v2, "--authorization", auth, code=2
        )
        execute(p, *activate, v2, "--authorization", auth)
        self.assertEqual(file.read_text(), text)
        self.assertFalse(execute(p, "questions"))
        self.assertIn("已启用", index.read_text())
        match = execute(p, "skills", "成本核对")["matches"][0]
        self.assertFalse(execute(p, "skills", "其他任务")["matches"])
        self.assertEqual(match["revision"], v2)
        self.assertEqual(
            execute(
                p, "skill", "used", "quote", "--revision", v2, "--receipt", "批次甲通过"
            )["uses"],
            1,
        )
        for i in range(2):
            execute(
                p,
                "skill",
                "feedback",
                "quote",
                "--revision",
                v2,
                "--receipt",
                f"复核税率 {i}",
            )
        self.assertEqual(len(execute(p, "questions")), 1)
        self.assertFalse(execute(p, "skills")["matches"])
        self.assertEqual(file.read_text(), text)
        updated = text + "复核税率。"
        v3 = self.skill_version(updated, match["sha256"])
        execute(p, *activate, v3, "--authorization", auth, code=2)
        new = self.skill_approval("approve2", v3)
        file.write_text(text + "手改")
        execute(p, *activate, v3, "--authorization", new, code=2)
        self.assertTrue(file.read_text().endswith("手改"))
        file.write_text(text)
        execute(p, *activate, v3, "--authorization", new)
        self.assertFalse(execute(p, "questions"))
        self.assertEqual(file.read_text(), updated)
        detail = execute(p, "skill", "show", "quote")
        self.assertEqual(detail["confirmed"]["previous"], v2)
        self.assertIn("批次甲通过", str(detail["history"]))
        self.assertIsNone(execute(self.q, "skill", "show", "quote")["confirmed"])
        execute(
            p, "skill", "used", "quote", "--revision", v2, "--receipt", "旧版", code=2
        )

    def test_skill_draft_boundaries(self):
        p = self.p
        text = "---\nname: quote\ndescription: 核对报价\n---\n复核输入与结果"
        draft = ("skill", "draft", "quote", "--expected", "new", "--ref")
        execute(p, *draft, "../project.md#e1", data=text, code=2)
        execute(p, *draft, "project.md#bad", data=text, code=2)
        execute(p, *draft, "project.md#e1", data=text.replace("quote", "wrong"), code=2)
        v = self.skill_version(text)
        replacement = execute(
            p, *draft, "project.md#e1", "--revision", v, data=text + "修订"
        )
        self.assertFalse(execute(p, "questions"))
        execute(
            p,
            "skill",
            "discard",
            "quote",
            "--revision",
            replacement["revision"],
            "--receipt",
            "一次性流程",
        )
        self.assertFalse(execute(p, "skills")["drafts"])
        self.observe(1, extra=", signal: requested")
        self.assertFalse(execute(p, "review", "--queue")["candidates"])
        self.assertFalse((p / ".agents").exists())
        dest = p / ".agents/skills"
        dest.mkdir(parents=True)
        (dest / "quote").symlink_to(self.q)
        execute(p, *draft, "project.md#e1", data=text, code=2)
        self.assertFalse((self.q / "SKILL.md").exists())

    def test_skill_self_check(self):
        p = self.p
        base = p / ".agents/skills"
        folder = base / "quote"
        folder.mkdir(parents=True)
        helper = folder / "rules.txt"
        helper.write_text("适用规则")
        text = """---
name: quote
description: 核对报价
x-pw-depends: [rules.txt]
x-pw-conflicts: [other]
---
按规则核对，发现差异时停止。
"""
        rev = self.skill_version(text)
        auth = self.skill_approval("approved", rev)
        activate = (
            "skill",
            "activate",
            "quote",
            "--revision",
            rev,
            "--authorization",
            auth,
        )
        helper.write_text("另一份规则")
        execute(p, *activate, code=2)
        helper.write_text("适用规则")
        execute(p, *activate)
        self.assertFalse(execute(p, "check", "--full", "--report")["skill_findings"])
        self.assertNotIn(
            "skill_findings", execute(p, "check", "--page", "project.md", "--report")
        )
        helper.write_text("其他内容")
        self.assertFalse(execute(p, "skills", "报价")["matches"])
        self.assertIn(
            "依赖内容已变化", str(execute(p, "check", "--report")["skill_findings"])
        )
        helper.unlink()
        other = base / "other"
        other.mkdir()
        alt = "---\nname: other\ndescription: 私人流程\nx-pw-review-after: 2020-01-01\n---\n正文"
        (other / "SKILL.md").write_text(alt)
        index = p / "knowledge/skills/index.md"
        before = index.read_bytes()
        report = execute(p, "check", "--automatic", "--report")
        self.assertIn("到达约定复核日期", str(report["skill_findings"]))
        self.assertIn("流程冲突", str(report["skill_findings"]))
        self.assertIn("依赖缺失", str(report["skill_findings"]))
        self.assertEqual(before, index.read_bytes())
        result = execute(p, "dispatch")
        self.assertNotIn("私人流程", str(result))
        self.assertNotIn("quote", str(result))
        self.assertGreaterEqual(
            next(x for x in result if x["project"] == "P7")["findings"], 2
        )
        self.assertIn("需复核", index.read_text())
        self.assertEqual((folder / "SKILL.md").read_text(), text)
        (other / "SKILL.md").write_text(
            alt.replace("x-pw-review-after:", "x-pw-pattern: quote\nx-pw-review-after:")
        )
        self.assertIn("流程键或别名重复", str(execute(p, "skills")["issues"]))
        self.assertIn("skills", execute(p, "readiness", "--full")["attention"])
        (p / "knowledge/topics/approved.md").unlink()
        self.assertIn("确认依据已失效", str(execute(p, "skills")["issues"]))
        (folder / "SKILL.md").unlink()
        self.assertIn("技能缺失", str(execute(p, "skills")["issues"]))

    def test_project_understanding(self):
        from hashlib import sha256

        p = self.p
        page = p / "knowledge/project.md"
        original = page.read_text()
        legacy = execute(p, "review", "--brief")["understanding"]
        self.assertFalse(legacy["recorded"])
        self.assertEqual(page.read_text(), original)

        def put(raw, code=0):
            execute(p, "put", "project.md", "--expected",
                    sha256(page.read_bytes()).hexdigest(), data=raw, code=code)

        fields = """x-pw-understanding:
  项目目标: {state: 已知, refs: [e1]}
  个人策略: {state: 部分已知, refs: [e1]}
  隐性规则: {state: 待核实, refs: [e1]}
  术语与别名: {state: 不适用, refs: [e1]}
"""
        raw = record("Project", "P7", fields, "本人说明的内部取舍。[^e1]")
        for bad in (
            raw.replace("已知,", "确定,", 1),
            raw.replace("[e1]", "[missing]", 1),
            raw.replace(", refs: [e1]", "", 1),
            raw.replace("private", "internal"),
            raw.replace("human:owner", "human:other"),
            raw.replace("session", "agent-output"),
        ):
            put(bad, 2)
        self.assertEqual(page.read_text(), original)
        put(raw)
        put(raw.replace(fields, "x-pw-understanding: {}\n"), 2)
        overview = execute(p, "review", "--brief")
        self.assertNotIn("内部取舍", str(overview))
        states = overview["understanding"]["by_state"]
        self.assertEqual(states["待核实"], ["隐性规则"])
        self.assertEqual(states["部分已知"], ["个人策略"])
        self.assertEqual(len(states["未知"]), 6)
        report = execute(p, "check", "--full", "--report")
        self.assertEqual(report["understanding"], overview["understanding"])
        self.assertFalse(report["issues"])
        self.assertFalse(execute(p, "review", "--queue")["questions"])
        self.assertEqual(page.read_text(), raw)
        self.assertFalse(execute(self.q, "review")["understanding"]["recorded"])
        report = next(r for r in execute(p, "dispatch") if r["project"] == "P7")
        self.assertEqual(report["understanding_pending"], 1)
        self.assertNotIn("隐性规则", str(report))
        self.assertNotIn("内部取舍", str(report))
        self.assertIsNone(execute(p, "dispatch", "--due")[0]["understanding_pending"])
        key = "understanding/隐性规则/交付/r1/例外"
        ask = ("ask", key, "确认例外范围", "--ref", "project.md#e1", "--revision", "1")
        qid = execute(p, *ask)
        execute(p, "answer", qid, "ignored", "--revision", "1", "--receipt", "turn-2")
        self.assertEqual(execute(p, *ask), qid)
        self.assertFalse(execute(p, "questions"))

    def test_review_evidence(self):
        k = self.p / "knowledge"
        item = "x-pw-scope: {item: 报价, round: r1}"
        for i in range(3):
            page = record(
                "Topic",
                "费用",
                item
                + f"""
x-pw-observations:
  - {{kind: preference, key: tax, value: 注明税率, source_id: e1}}
  - {{kind: skill, key: quote, value: 复核报价, source_id: e1}}
x-pw-facts: [{{key: 币种, value: {"CNY" if i else "EUR"}, source_id: e1}}]
""",
            ).replace("turn: u1", "turn: u" + str(i))
            (k / f"topics/{i}.md").write_text(page)
        (k / "topics/copy.md").write_text(page)
        (k / "topics/other.md").write_text(
            record(
                "Topic",
                "其他",
                item.replace("r1", "r2")
                + "\nx-pw-facts: [{key: 币种, value: USD, source_id: e1}]",
            )
        )
        task = record(
            "Task",
            "报价",
            item
            + '\nx-pw-owner: human:owner\nx-pw-state: doing\nx-pw-done-when: sent\nx-pw-due: "2020-01-01"',
        )
        execute(
            self.p,
            "put",
            "tasks/a.md",
            "--expected",
            "new",
            "--authorization",
            "e1",
            data=task,
        )
        preview = execute(self.p, "review")
        self.assertEqual(preview["tasks"][0]["urgency"], "已到期")
        self.assertIn("未匹配到当前分工", str(preview["gaps"]))
        self.assertIn("EUR", str(preview["gaps"]))
        self.assertNotIn("USD", str(preview["gaps"]))
        self.assertEqual([x["count"] for x in preview["candidates"]], [3, 3])
        self.assertFalse(execute(self.p, "questions"))
        for _ in range(2):
            q = execute(self.p, "review", "--queue")["questions"]
            self.assertEqual(len(q), 2)
        execute(
            self.p,
            "answer",
            q[0]["id"],
            "ignored",
            "--revision",
            q[0]["revision"],
            "--receipt",
            "no",
        )
        self.assertEqual(len(execute(self.p, "review", "--queue")["candidates"]), 1)
        self.assertFalse((self.p / ".agents").exists())
        self.assertEqual(len(list((k / "tasks").glob("*.md"))), 2)

    def test_task_outcome(self):
        import hashlib

        page = "tasks/send.md"
        task = record(
            "Task",
            "报价",
            "x-pw-owner: human:owner\nx-pw-done-when: sent\nx-pw-state: doing",
        )
        execute(
            self.p, "put", page, "--expected", "new", "--authorization", "e1", data=task
        )
        path = self.p / "knowledge" / page

        def change(data, code=2):
            execute(
                self.p,
                "put",
                page,
                "--expected",
                hashlib.sha256(path.read_bytes()).hexdigest(),
                data=data,
                code=code,
            )

        done = task.replace("state: doing", "state: done\nx-pw-result-source: e1")
        change(done)
        extra = """  - id: e2
    resource: "urn:mail:receipt"
    x-pw-kind: mail
    x-pw-event: sent
    x-pw-at: "2026-12-13T09:00:00+08:00"
    x-pw-locator: {message_id: abc}
"""
        good = done.replace("source: e1", "source: e2").replace(
            "sources:\n", "sources:\n" + extra
        )
        good += "\n已发。[^e2]\n[^e2]: 发送回执\n"
        change(good.replace("event: sent", "event: draft"))
        change(
            good.replace(
                "urn:mail:receipt", "urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b"
            ).replace("message_id: abc", "turn: u1")
        )
        change(good.replace("when: sent", "when: accepted"))
        self.assertEqual(path.read_text(), task)
        change(good, 0)
        self.assertNotIn("send.md", (path.parent / "index.md").read_text())

    def test_write(self):
        k = self.p / "knowledge"
        task = record(
            "Task",
            "报价",
            'x-pw-owner: "human:owner"\nx-pw-done-when: sent\nx-pw-state: awaiting_me',
        )
        execute(self.p, "put", "tasks/T-1.md", "--expected", "new", data=task, code=2)
        execute(
            self.p,
            "put",
            "tasks/T-1.md",
            "--expected",
            "new",
            "--authorization",
            "e1",
            data=task,
        )
        execute(self.p, "put", "tasks/T-1.md", "--expected", "new", data=task, code=2)
        execute(
            self.p,
            "put",
            "tasks/T-2.md",
            "--expected",
            "new",
            "--authorization",
            "e1",
            data=task,
            code=2,
        )
        idx = k / "tasks/index.md"
        self.assertEqual(idx.read_text().count("T-1.md"), 1)
        idx.write_text("手工补充")
        for _ in range(2):
            execute(self.p, "check", "--full")
        self.assertEqual(idx.read_text(), "手工补充")
        self.assertEqual(len(execute(self.p, "questions")), 1)
        self.assertTrue(execute(self.p, "review-index", "tasks/index.md")["diff"])
        invalid = record("Topic", "异常").replace("[^e1]:", "[^bad]:")
        execute(self.p, "put", "topics/o.md", "--expected", "new", data=invalid, code=2)
        execute(self.p, "put", "../escape.md", "--expected", "new", data=task, code=2)

    def test_resume(self):
        import sqlite3

        dbpath = self.p / ".workspace/state.sqlite"
        with sqlite3.connect(dbpath) as db:
            db.execute(
                "update meta set v=? where k in ('daily','full')",
                (json.dumps("2020-01-01T00:00:00Z"),),
            )
        f = self.p / "knowledge/topics/broken.md"
        f.write_text("broken")
        self.assertTrue(
            execute(self.p, "check", "--automatic", "--due", code=1)["errors"]
        )
        self.assertTrue(execute(self.p, "status")["full"].startswith("2020"))
        f.write_text(record("Topic", "补齐"))
        self.assertEqual(
            execute(self.p, "check", "--automatic", "--due")["mode"], "full"
        )
        self.assertEqual(
            execute(self.p, "check", "--automatic", "--due")["mode"], "covered"
        )

    def test_files(self):
        drop = self.base / "drop"
        drop.mkdir()
        (drop / "version.txt").write_text("v1")
        (self.base / "home/folders.json").write_text(
            json.dumps(
                {
                    "P7": {
                        "drop": dict(
                            path=str(drop),
                            inode=drop.stat().st_ino,
                            device=drop.stat().st_dev,
                        )
                    }
                }
            )
        )
        self.settings(self.p, False, True)
        for _ in range(2):
            self.assertEqual(execute(self.p, "sync")["pending"], 1)
        (drop / "version.txt").write_text("v2")
        self.assertEqual(execute(self.p, "sync")["pending"], 2)
        self.assertEqual(execute(self.q, "batches"), [])
        self.assertIsNone(execute(self.p, "status")["coverage"][0]["applied"])
        self.settings(self.p, True, False)
        execute(self.p, "sync", code=2)


if __name__ == "__main__":
    unittest.main(verbosity=2)
