"""End-to-end onboarding checks, isolated from the user's accounts and scheduler."""

import json, os, plistlib, shutil, subprocess, sys, tempfile, unittest
from pathlib import Path
from unittest.mock import patch

BASE = Path(__file__).resolve().parents[3]
import channels
import upgrade
from test_local import record


class Setup(unittest.TestCase):
    def setUp(self):
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base = Path(td.name).resolve()
        self.proj = self.base / "new 工作区"
        self.proj.mkdir()
        self.env = dict(
            os.environ,
            PW_HOME=str(self.base / "store"),
            CODEX_HOME=str(self.base / "codex"),
        )
        self.path = Path(self.env["CODEX_HOME"]) / "skills"
        self.helper = self.path / "project-wiki/scripts/setup_workspace.py"
        self.worker = self.path / "project-wiki/scripts/pw.py"
        self.call(BASE / "install.py")

    def call(self, script, *args, code=0, data=None):
        p = subprocess.run(
            [sys.executable, "-B", script, *args],
            env=self.env,
            cwd=self.proj,
            input=data,
            capture_output=True,
            text=True,
        )
        self.assertEqual(p.returncode, code, p.stderr + p.stdout)
        if not code and script.name != "install.py":
            return json.loads(p.stdout)

    def start(self, *args, code=0):
        result = self.call(self.helper, "init", "--id", "test-a", *args, code=code)
        if result and result["applied"]:
            self.proj = Path(result["root"])
        return result

    def flat(self, *args, code=0):
        """Create a pre-1.32 fixture without adding a legacy CLI switch."""
        import core
        import setup_workspace
        from types import SimpleNamespace
        opts = SimpleNamespace(id="test-a", apply="--apply" in args, resume=False,
                               merge_docs="--merge-docs" in args, no_git=False,
                               no_maintenance="--no-maintenance" in args)
        store = Path(self.env["PW_HOME"])
        with patch.multiple(core, HOME=store, REG=store / "projects.json"):
            if code == 2:
                with self.assertRaises(ValueError):
                    setup_workspace.prepare(self.proj, opts)
                return
            result = setup_workspace.prepare(self.proj, opts)
            self.assertEqual(bool(result.get("preview", {}).get("errors")), code == 1)
            return result

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_git_existing_and_parent(self):
        for nested in (False, True):
            with self.subTest(nested=nested):
                self.proj = self.base / ("child" if nested else "existing")
                self.proj.mkdir()
                repo = self.proj.parent if nested else self.proj
                def git(*args):
                    return subprocess.check_output(["git", *args], cwd=repo, env=self.env)
                git("init", "-q")
                (repo / "manual.txt").write_text("手工暂存")
                git("add", "manual.txt")
                index = repo / ".git/index"
                original = index.read_bytes()
                before = git("symbolic-ref", "HEAD")
                self.assertTrue(self.start("--no-maintenance")["local_git"])
                self.assertFalse((self.proj / ".workspace").exists())
                result = self.start("--no-maintenance", "--apply")
                self.assertEqual(result["git"]["directory"], ".workspace/history/.git")
                self.assertTrue(result["initial_snapshot"]["committed"])
                self.assertEqual(index.read_bytes(), original)
                self.assertEqual(git("symbolic-ref", "HEAD"), before)
                self.assertEqual(git("show", ":manual.txt").decode(), "手工暂存")

    def test_git_unavailable(self):
        self.env["PATH"] = str(self.base / "no-git")
        result = self.start("--no-maintenance", "--apply")
        self.assertIn("error", result["initial_snapshot"])
        self.assertFalse(result["git"]["available"])
        self.assertTrue(result["applied"])
        self.assertFalse((self.proj / ".git").exists())
        self.assertEqual(self.call(self.worker, "status")["project"], "test-a")

    @unittest.skipUnless(shutil.which("git"), "需要 Git")
    def test_git_template_history(self):
        self.legacy_project()
        result = self.call(self.worker, "status", "--upgrade")
        upgrade_result = result["upgrade"]
        self.assertTrue(upgrade_result["git_before"]["committed"])
        self.assertTrue(upgrade_result["git"]["committed"])
        previous = upgrade_result["git_before"]["head"]
        self.assertEqual(upgrade_result["git"]["head"], result["git"]["head"])
        plan = self.call(self.worker, "versions", "restore", previous)
        self.assertIn("AGENTS.md", plan["skipped"])
        self.assertNotIn("AGENTS.md", plan["diff"])
        self.assertFalse(self.call(self.worker, "versions", "status")["changed"])

    def test_git_opt_out(self):
        self.start("--no-maintenance", "--no-git", "--apply")
        self.assertFalse(self.start("--no-maintenance", "--apply")["git"]["enabled"])
        self.assertFalse((self.proj / ".git").exists())
        self.assertFalse((self.proj / ".workspace/history").exists())

    def legacy_project(self, early=False):
        self.flat("--no-maintenance", "--apply")
        (self.proj / upgrade.STATE).unlink()
        for name in upgrade.DOCS:
            base = upgrade.ASSETS / "legacy/1.9" / (name[:-3].lower() + ".txt")
            raw = base.read_text()
            if early:
                raw = upgrade.legacy(name, raw.splitlines()[0])
            (self.proj / name).write_text(raw)

    def test_auto_upgrade(self):
        self.legacy_project(early=True)
        doc = self.proj / "README.md"
        custom = "此处只手动检查。"
        doc.write_text(doc.read_text().replace("## 定期自检", "## 定期自检\n\n" + custom))
        rules = self.proj / "AGENTS.md"
        rules.write_text("项目优先规则\n\n<!-- ai-native-workspace -->\n" + rules.read_text() + "\n私有补充\n")
        (self.proj / "knowledge/preferences").rmdir()
        files = ["knowledge/project.md", ".workspace/sources.yaml", ".workspace/state.sqlite"]
        saved = {n: (self.proj / n).read_bytes() for n in files}
        before = rules.read_bytes()
        plan = self.call(self.worker, "status")["upgrade"]
        self.assertIn("AGENTS.md", plan["write"])
        self.assertFalse((self.proj / upgrade.STATE).exists())
        self.assertEqual(before, rules.read_bytes())
        result = self.call(self.worker, "status", "--upgrade")["upgrade"]
        self.assertTrue(result["applied"], result)
        self.assertIn("status --upgrade", rules.read_text())
        self.assertTrue(rules.read_text().startswith("项目优先规则"))
        self.assertTrue(rules.read_text().endswith("私有补充\n"))
        self.assertIn(custom, doc.read_text())
        self.assertIn("继续梳理已有资料", doc.read_text())
        self.assertTrue((self.proj / "knowledge/preferences").is_dir())
        backup = json.loads((self.proj / result["backup"] / "before.json").read_text())
        self.assertEqual(backup["files"]["AGENTS.md"].encode(), before)
        self.assertFalse(self.call(self.worker, "status", "--upgrade")["upgrade"]["write"])
        self.assertEqual(saved, {n: (self.proj / n).read_bytes() for n in files})

    def test_upgrade_conflict_and_rerun(self):
        self.legacy_project()
        rules = self.proj / "AGENTS.md"
        original = rules.read_text()
        rules.write_text(original.replace("默认只在用户", "本项目只在用户"))
        before = {n: (self.proj / n).read_bytes() for n in upgrade.DOCS}
        result = self.call(self.worker, "status", "--upgrade")["upgrade"]
        self.assertIn("AGENTS.md", result["conflicts"])
        self.assertEqual(before, {n: (self.proj / n).read_bytes() for n in upgrade.DOCS})
        self.assertFalse((self.proj / upgrade.STATE).exists())
        self.start("--apply", code=2)
        rules.write_text(original)
        cfg = self.proj / upgrade.CFG
        raw = cfg.read_text()
        cfg.write_text("# local\n" + raw[:raw.index("review:")] + raw[raw.index("notify:"):])
        self.assertTrue(self.start("--apply")["upgrade"]["applied"])
        self.assertTrue(cfg.read_text().startswith("# local"))
        self.assertFalse(upgrade.config(self.proj)["review"]["enabled"])
        self.assertFalse(self.start("--apply")["write"])

    def test_skill_directory_upgrade(self):
        self.start("--no-maintenance", "--apply")
        index = self.proj / "knowledge/skills/index.md"
        self.assertIn("项目技能", index.read_text())
        index.unlink()
        index.parent.rmdir()
        state = self.proj / upgrade.STATE
        saved = json.loads(state.read_text())
        saved["version"] = "1.20"
        template = saved["templates"]["AGENTS.md"]
        old = (
            template[: template.index("## 项目技能")]
            + template[template.index("## 现状与历史") :]
        ).replace(upgrade.VERSION, "1.20", 1)
        saved["templates"]["AGENTS.md"] = old
        rules = self.proj / "AGENTS.md"
        rules.write_text(old + "\n保留自定义规则。\n")
        state.write_text(json.dumps(saved))
        path = self.proj / ".agents/skills/sample/SKILL.md"
        path.parent.mkdir()
        original = "---\nname: sample\ndescription: 模拟输入\n---\n核对来源。"
        path.write_text(original)
        preview = self.call(self.worker, "status", "--brief")
        self.assertEqual(preview["skills"]["unverified"], 1)
        self.assertFalse(index.exists())
        upgraded = self.call(self.worker, "status", "--upgrade", "--brief")
        self.assertTrue(upgraded["upgrade"]["applied"])
        self.assertTrue(upgraded["skills"]["index_needs_refresh"])
        self.assertIn("保留自定义规则", rules.read_text())
        self.assertIn("## 项目技能", rules.read_text())
        self.assertFalse(upgraded["maintenance"]["enabled"])
        self.assertFalse(self.call(self.worker, "skills", "--refresh")["errors"])
        self.assertIn("模拟输入", index.read_text())
        self.assertEqual(path.read_text(), original)
        self.assertFalse(self.call(self.worker, "status", "--upgrade")["upgrade"]["write"])

    def test_followup_upgrade(self):
        self.start("--apply", "--no-maintenance")
        rules = self.proj / "AGENTS.md"
        state = self.proj / upgrade.STATE
        saved = json.loads(state.read_text())
        saved["version"] = "1.23"
        text = rules.read_text()
        old = text[:text.index("## 承诺、联系人与偏好")] + text[text.index("## 项目技能"):]
        saved["templates"]["AGENTS.md"] = old.replace(upgrade.VERSION, "1.23", 1)
        rules.write_text(saved["templates"]["AGENTS.md"] + "\n手工约定\n")
        state.write_text(json.dumps(saved))
        project = self.proj / "knowledge/project.md"
        project.write_text(record("Project", "已有目标"))
        before = project.read_bytes()
        config = self.proj / upgrade.CFG
        original = config.read_bytes()
        result = self.call(self.worker, "status", "--upgrade", "--brief")
        self.assertTrue(result["upgrade"]["applied"])
        self.assertIn("手工约定", rules.read_text())
        self.assertIn("--commitments-only", rules.read_text())
        self.assertFalse(result["opening"]["preferences"]["enabled"])
        self.assertEqual(len(self.call(self.worker,"assess")["dimensions"]),10)
        self.assertEqual(original, config.read_bytes())
        self.assertEqual(before, project.read_bytes())
        self.assertFalse(self.call(self.worker, "status", "--upgrade")["upgrade"]["write"])

    def test_session_opening(self):
        self.start("--apply", "--no-maintenance")
        config = self.proj / upgrade.CFG
        before = config.read_bytes()
        rules = self.proj / "AGENTS.md"
        self.assertIn("opening", rules.read_text())
        state = self.proj / upgrade.STATE
        saved = json.loads(state.read_text())
        saved["version"] = "1.22"
        old = "\n".join(line for line in rules.read_text().split("\n") if "opening" not in line)
        saved["templates"]["AGENTS.md"] = old.replace(upgrade.VERSION, "1.22", 1)
        rules.write_text(saved["templates"]["AGENTS.md"] + "\n项目补充\n")
        state.write_text(json.dumps(saved))
        self.assertNotIn("opening", self.call(self.worker, "status", "--brief"))
        result = self.call(self.worker, "status", "--upgrade", "--brief")
        self.assertTrue(result["upgrade"]["applied"])
        self.assertIn("opening", rules.read_text())
        self.assertIn("项目补充", rules.read_text())
        self.assertFalse(result["review"]["enabled"])
        self.assertEqual(result["opening"]["alerts"]["total"], 0)
        self.assertIsNone(result["opening"]["goal_and_stage"])
        self.call(self.worker, "ask", "deadline", "核实交期", "--priority", "urgent",
                  "--revision", "1", "--ref", "demo")
        second = self.call(self.worker, "status", "--upgrade", "--brief")
        self.assertFalse(second["upgrade"]["write"])
        self.assertEqual(second["opening"]["alerts"]["items"][0]["id"], "Q-1")
        self.assertEqual(second["opening"]["alerts"], self.call(self.worker, "brief")["alerts"])
        self.assertEqual(before, config.read_bytes())

    def test_opening_file_coverage(self):
        self.start("--no-maintenance", "--apply")
        loose = self.proj / "散放资料.txt"
        loose.write_text("新决定")
        (self.proj / "credentials.json").write_text("不可读")
        (self.proj / "work/原件.txt").write_text("原件")
        for i in range(5):
            (self.proj / f"other-{i}.txt").write_text("无关历史")
        first = self.call(self.worker, "status", "--upgrade", "--brief")
        summary = first["opening"]["files"]
        self.assertEqual(summary["unread"], 7)
        self.assertEqual(len(summary["items"]), 5)
        self.assertEqual(summary["excluded"], 1)
        self.assertEqual(first["work"]["scan"]["added"], 1)
        self.assertEqual(summary, self.call(self.worker, "brief")["files"])
        queued = self.call(self.worker, "takeover")
        self.assertEqual(queued["counts"]["unread"], summary["unread"])
        source = next(r for r in queued["batch"] if r["path"] == loose.name)
        event = dict(path=loose.name, sha256=source["sha256"], item="决定",
                     stage="reference", evidence="第一行", summary="新决定",
                     change="初版", why="核实决定")
        self.call(self.worker, "work", "--record", data=json.dumps([event]))
        self.assertEqual(self.call(self.worker, "brief")["files"]["unread"], 6)
        loose.write_text("撤回此前决定")
        new = self.call(self.worker, "status", "--upgrade", "--brief")
        self.assertEqual(new["opening"]["files"]["unread"], 7)
        self.assertEqual(self.call(self.worker, "readiness")["remaining"]["unread"], 7)

    def test_source_directory_upgrade(self):
        self.start("--no-maintenance", "--apply")
        state = self.proj / upgrade.STATE
        saved = json.loads(state.read_text())
        saved["version"] = "1.18"
        state.write_text(json.dumps(saved))
        index = self.proj / "knowledge/sources/index.md"
        index.unlink()
        index.parent.rmdir()
        page = self.proj / "knowledge/topics/order.md"
        original = record("Topic", "交货").replace(
            "turn: u1", "mailbox: demo, conversation_id: thread01, message_id: msg01")
        page.write_text(original)
        result = self.call(self.worker, "status", "--upgrade", "--brief")
        self.assertEqual(result["upgrade"]["current"], "1.18")
        self.assertTrue(result["upgrade"]["applied"])
        self.assertFalse(result["sync"]["enabled"] or result["review"]["enabled"])
        opts = ("sources", "--page", "topics/order.md")
        before = self.call(self.worker, *opts)
        self.assertEqual(before["matches"][0]["kind"], "mail")
        self.assertFalse(self.call(self.worker, "sources", "--refresh")["errors"])
        self.assertIn("交货", index.read_text())
        self.assertEqual(before, self.call(self.worker, *opts))
        self.assertEqual(page.read_text(), original)
        self.assertFalse(self.call(self.worker, "status", "--upgrade")["upgrade"]["write"])

    def test_lifecycle_upgrade(self):
        self.start("--no-maintenance", "--apply")
        state = self.proj / upgrade.STATE
        saved = json.loads(state.read_text())
        rules = self.proj / "AGENTS.md"
        base = rules.read_text().replace(upgrade.VERSION, "1.10", 1)
        base = base[: base.index("## 现状与历史")] + base[base.index("## 成果与知识") :]
        saved["templates"]["AGENTS.md"] = base
        saved["version"] = "1.10"
        state.write_text(json.dumps(saved))
        rules.write_text(base + "\n保留项目约定\n")
        page = self.proj / "knowledge/topics/order.md"
        original = record("Topic", "旧记录", body="旧数量。[^e1]")
        page.write_text(original)
        result = self.call(self.worker, "status", "--upgrade")
        self.assertEqual(result["upgrade"]["current"], "1.10")
        self.assertTrue(result["upgrade"]["applied"])
        self.assertFalse(result["maintenance"]["enabled"])
        self.assertIn("## 现状与历史", rules.read_text())
        self.assertTrue(rules.read_text().endswith("保留项目约定\n"))
        self.assertEqual(page.read_text(), original)
        hit = self.call(self.worker, "search", "旧数量")
        self.assertFalse(hit["current"])
        self.assertIn("topics/order.md", hit["context"])
        plan = self.call(self.worker, "takeover")
        self.assertEqual(plan["total"], 0)
        self.assertEqual(plan["unclassified_topics"], ["topics/order.md"])
        import hashlib

        updated = original.replace(
            "旧数量。[^e1]", "## 当前有效\n新数量。[^e1]\n## 历史沿革\n旧数量。[^e1]"
        )
        self.call(
            self.worker,
            "put",
            "topics/order.md",
            "--expected",
            hashlib.sha256(original.encode()).hexdigest(),
            data=updated,
        )
        self.assertFalse(self.call(self.worker, "takeover")["unclassified_topics"])
        self.assertIn(
            "topics/order.md", self.call(self.worker, "search", "新数量")["current"]
        )
        self.assertFalse(self.call(self.worker, "search", "旧数量")["hits"])
        self.assertIn(
            "topics/order.md",
            self.call(self.worker, "search", "旧数量", "--history")["hits"],
        )

    def test_upgrade_rollback(self):
        self.legacy_project()
        before = {n: (self.proj / n).read_bytes() for n in upgrade.DOCS}
        original = upgrade.atomic

        def interrupted(path, data, expected):
            original(path, data, expected)
            if path.name == "version.json":
                raise OSError("模拟回读失败")

        with patch.object(upgrade, "atomic", interrupted), patch.object(upgrade, "registry", return_value={}):
            with self.assertRaisesRegex(ValueError, "升级失败"):
                upgrade.migrate(self.proj, upgrade.config(self.proj), True)
        self.assertEqual(before, {n: (self.proj / n).read_bytes() for n in upgrade.DOCS})
        self.assertFalse((self.proj / upgrade.STATE).exists())

    def test_upgrade_snapshot(self):
        self.start("--no-maintenance", "--apply")
        state = self.proj / upgrade.STATE
        saved = json.loads(state.read_text())
        name = "README.md"
        base = saved["templates"][name].replace("## 定期自检", "## 旧版自检")
        saved["templates"][name] = base
        state.write_text(json.dumps(saved))
        doc = self.proj / name
        doc.write_text(base + "\n业务补充\n")
        self.assertTrue(self.call(self.worker, "status", "--upgrade")["upgrade"]["applied"])
        self.assertIn("## 定期自检", doc.read_text())
        self.assertTrue(doc.read_text().endswith("业务补充\n"))
        saved["version"] = "99.0"
        state.write_text(json.dumps(saved))
        self.call(self.worker, "status", "--upgrade", code=2)
        self.assertEqual(json.loads(state.read_text()), saved)
        state.unlink()
        state.symlink_to(doc)
        self.call(self.worker, "status", "--upgrade", code=2)

    def test_work_upgrade_existing_records(self):
        import hashlib
        self.start("--no-maintenance","--apply")
        state=self.proj/upgrade.STATE
        config=self.proj/".workspace/sources.yaml"
        before=config.read_bytes()
        saved=json.loads(state.read_text())
        saved["version"]="1.13"
        base=saved["templates"]["AGENTS.md"].replace(upgrade.VERSION,"1.13",1)
        saved["templates"]["AGENTS.md"]=base
        state.write_text(json.dumps(saved))
        (self.proj/"AGENTS.md").write_text(base+"\n项目自有规则\n")
        original=self.proj/"work/旧目录/报价.txt"
        original.parent.mkdir()
        original.write_text("原件")
        h=hashlib.sha256(original.read_bytes()).hexdigest()
        item=dict(path="work/旧目录/报价.txt",sha256=h,stage="working",item="报价",summary="原价",change="初版",why="沟通",evidence="第一行")
        self.call(self.worker,"work","--record",data=json.dumps([item]))
        obj=self.proj/".workspace/objects"/h[:2]/h
        obj.unlink() # simulate old project with records but no archived bytes
        page=next((self.proj/"knowledge/deliverables").glob("*.md"))
        old=page.read_bytes()
        report=self.call(self.worker,"status","--upgrade")
        self.assertTrue(report["upgrade"]["applied"])
        self.assertEqual(report["work"]["archive"]["pending"],[h])
        self.assertFalse(obj.exists())
        self.assertIn("项目自有规则",(self.proj/"AGENTS.md").read_text())
        ids=self.call(self.worker,"catalog","报价")["matches"][0]
        self.call(self.worker,"work","--apply")
        self.assertEqual(obj.read_bytes(),original.read_bytes())
        self.assertEqual(page.read_bytes(),old)
        self.assertEqual(config.read_bytes(),before)
        latest=self.call(self.worker,"catalog",ids["version_id"])["matches"][0]
        self.assertEqual(ids["artifact_id"],latest["artifact_id"])
        self.assertTrue(latest["archived"])
        self.assertFalse(self.call(self.worker,"status","--upgrade")["upgrade"]["write"])

    def test_one_setup_and_next_sessions(self):
        from hashlib import sha256

        result = self.start("--apply", "--no-maintenance")
        self.assertIn("background", result["readiness"]["remaining"])
        self.assertFalse(result["readiness"]["local_ready"])
        initial = self.call(self.worker, "review", "--brief")
        self.assertEqual(len(initial["understanding"]["by_state"]["未知"]), 10)
        self.assertEqual(initial["questions"], 0)

        def ready():
            return self.call(self.worker, "readiness", "--full")

        def put(name, data):
            p = self.proj / "knowledge" / name
            expected = sha256(p.read_bytes()).hexdigest() if p.exists() else "new"
            self.call(self.worker, "put", name, "--expected", expected, data=data)

        project = record(
            "Project", "试验", "x-pw-aliases: [试验]\n"
            "x-pw-understanding: {关键约束: {state: 已知, refs: [e1]}}",
            body="只核白天场景。[^e1]"
        )
        from core import now

        project = project.replace("2026-12-13T08:00:00+08:00", now())
        put("project.md", project)
        first = ready()
        self.assertTrue(first["local_ready"])
        self.assertIn("当前阶段", first["interview"]["review_first"])
        self.assertNotIn("关键约束", first["interview"]["review_first"])
        self.assertTrue(first["interview"]["check_source_coverage"])
        intake = self.call(self.helper, "discover")["intake"]
        self.assertEqual(intake["action"], "confirm_project")
        self.assertIn("knowledge/project.md", intake["read_first"])
        self.assertEqual(first["understanding"]["by_state"]["已知"], ["关键约束"])
        self.assertEqual(len(first["understanding"]["by_state"]["未知"]), 9)
        # Each call runs a fresh process. No re-init or scheduler.
        old = self.proj / "work/测试/需求.txt"
        old.parent.mkdir(exist_ok=True)
        old.write_text("仅白天。")
        self.assertIn("unread", self.call(self.worker, "readiness")["remaining"])
        (row,) = self.call(self.worker, "takeover")["batch"]
        event = dict(
            path=row["path"],
            sha256=row["sha256"],
            item="场景",
            stage="reference",
            summary="白天",
            change="首版",
            why="限制试验范围",
            evidence="需求首行",
        )
        self.call(self.worker, "work", "--record", data=json.dumps([event]))
        versions = self.call(self.worker, "vault", "--verify")["versions"]
        self.assertTrue(versions[row["sha256"]]["present"])
        self.assertIn("uncited", ready()["remaining"])
        topic = record(
            "Topic", "试验范围", body="## 当前有效\n只测白天。[^e1]"
        ).replace(
            "    x-pw-kind: session",
            '    x-pw-kind: file\n    x-pw-sha256: "'
            + row["sha256"]
            + '"\n    x-pw-captured-at: "2026-12-12"',
        )
        put("topics/test.md", topic)
        self.assertIn("topics/test.md", ready()["remaining"]["timeline"])
        scope = "x-pw-timeline: {kind: static, source_id: e1, reason: 仅有一份范围说明，无版本变更}"
        put(
            "topics/test.md",
            topic.replace("status: stable", "status: stable\n" + scope),
        )
        self.assertTrue(ready()["local_ready"])
        # Static evidence needs no handoff quiz.
        report = ready()["business"]
        self.assertNotIn("topics/test.md", report["gaps"])
        self.assertFalse(report["to_test"])
        brief = self.call(self.worker, "read", "topics/test.md")
        self.assertIn("只测白天", brief["parts"]["当前有效"])
        questions = self.call(self.worker, "quiz", "topics/test.md")
        self.assertEqual(questions["questions"], {})
        self.assertIn("skipped", questions)
        rules = (self.proj / "AGENTS.md").read_text()
        self.assertIn("--locate", rules)
        self.assertIn("quiz", rules)
        self.assertIn("handoff", rules)
        self.assertIn("quality", rules)
        self.assertNotIn("按变化类型选题", rules)
        self.assertIn("applicability", ready()["quality"]["topics/test.md"]["dimensions"])
        old.write_text("新增夜间。")
        self.assertIn("unread", ready()["remaining"])
        self.assertFalse(self.call(self.worker, "status")["registered"])

    def test_unified_entry_and_legacy_dispatch(self):
        import service

        skill = self.path / "project-wiki"
        old = self.path / "knowledge-maintenance"
        previous = self.path / "ai-native-workspace"
        self.assertFalse(previous.is_symlink())
        self.assertFalse(old.is_symlink())
        previous.symlink_to(skill.resolve().with_name(previous.name), target_is_directory=True)
        self.assertEqual(list(skill.rglob("SKILL.md")), [skill / "SKILL.md"])
        # Simulate the old installer link after replacing the source tree.
        old.symlink_to(skill.resolve().with_name(old.name), target_is_directory=True)
        self.call(BASE / "install.py")
        self.call(BASE / "install.py")
        self.assertTrue((old / "SKILL.md").samefile(skill / "SKILL.md"))
        self.assertTrue((previous / "scripts/pw.py").samefile(self.worker))
        self.start("--apply")
        rules = (self.proj / "AGENTS.md").read_text()
        self.assertIn("$project-wiki", rules)
        self.assertIn("references/maintenance.md", rules)
        self.assertNotIn("skills/knowledge-maintenance/", rules)
        legacy_worker = old / "scripts/pw.py"
        self.assertFalse(self.call(legacy_worker, "dispatch", "--due"))
        self.assertEqual(self.call(legacy_worker, "check", "--automatic", "--due")["mode"], "full")
        self.assertEqual(self.call(self.worker, "check", "--automatic", "--due", "--project", "test-a")["mode"], "covered")
        spec = self.call(self.helper, "service", "plan")
        self.assertEqual(spec["ProgramArguments"][2], str(self.worker))
        agent = self.base / "old.plist"
        original = plistlib.loads(plistlib.dumps(spec))
        original["ProgramArguments"][2] = str(legacy_worker)
        agent.write_bytes(plistlib.dumps(original))
        self.assertTrue(service.matches(agent, spec))
        original["ProgramArguments"][-1] = "dispatch"
        agent.write_bytes(plistlib.dumps(original))
        self.assertFalse(service.matches(agent, spec))

    def test_legacy_link_conflict(self):
        old = self.path / "knowledge-maintenance"
        old.symlink_to(self.proj)
        self.call(BASE / "install.py", "--backup-existing", code=1)
        self.assertTrue(old.samefile(self.proj))

    def test_project_boundary(self):
        parent = self.proj
        rules = parent / "AGENTS.md"
        rules.write_bytes("自定义规则\r\n".encode())
        originals = {"README.md": "飞书项目", "work/报价.txt": "样件报价",
                     "knowledge/文件.md": "普通资料", "合同/2026/合同.txt": "合同内容"}
        for name, body in originals.items():
            path = parent / name
            path.parent.mkdir(exist_ok=True, parents=True)
            path.write_text(body)
        def inventory():
            return {p.relative_to(parent): p.read_bytes() for p in parent.rglob("*")
                    if p.is_file() and "agent" not in p.relative_to(parent).parts}
        rules.chmod(0o640)
        before = inventory()
        plan = self.start()
        self.assertEqual(plan["parent_rules"], "append")
        self.assertEqual(plan["takeover"]["outside_work"], 4)
        self.assertEqual(before, inventory())
        self.assertFalse((parent / "agent").exists())
        result = self.start("--apply")
        self.assertEqual(self.proj, parent / "agent")
        self.assertEqual(result["layout"], "agent")
        self.assertTrue(rules.read_bytes().startswith(before[Path("AGENTS.md")]))
        self.assertEqual(rules.stat().st_mode & 0o777, 0o640)
        self.assertIn("agent/AGENTS.md", rules.read_text())
        self.assertIn("../AGENTS.md", (self.proj / "AGENTS.md").read_text())
        self.assertIn("$project-wiki", rules.read_text())
        self.assertNotIn("ai-native-workspace", rules.read_text())
        before[Path("AGENTS.md")] = rules.read_bytes()
        self.assertEqual(set(self.call(self.helper, "discover")["hints"]), {"飞书"})
        self.assertEqual(self.call(self.worker, "brief")["files"]["unread"], 4)
        self.assertFalse(self.start("--apply")["write"])
        self.assertFalse((self.proj / "agent").exists())
        reg = json.loads((Path(self.env["PW_HOME"]) / "projects.json").read_text())
        self.assertEqual(reg["test-a"]["path"], str(self.proj))
        self.proj = parent
        self.assertFalse(self.start()["write"])
        self.assertEqual(self.call(self.worker, "status", "--upgrade", "--brief")["layout"], "agent")
        rows = self.call(self.worker, "takeover")["batch"]
        self.assertEqual({r["path"] for r in rows}, {"@project/" + n for n in originals})
        self.assertFalse(self.call(self.worker.with_name("layout.py")))
        self.assertNotIn("layout", self.call(self.worker, "readiness", "--full")["remaining"])
        self.call(self.worker, "put", "topics/case.md", "--expected", "new",
                  data=record("Topic", "样件", body="第一版。[^e1]"))
        self.assertTrue((parent / "agent/knowledge/topics/case.md").is_file())
        for mode in ("full", "covered"):
            self.assertEqual(self.call(self.worker, "check", "--automatic", "--due", "--project", "test-a")["mode"], mode)
        self.assertEqual(before, inventory())
        self.assertEqual({p.name for p in parent.iterdir()},
                         {"agent", "AGENTS.md", "work", "knowledge", "合同", "README.md"})

    def test_project_source_lifecycle(self):
        parent = self.proj
        src = parent / "报价.txt"
        src.write_text("初版")
        self.start("--no-maintenance", "--apply")
        workspace = self.proj
        self.proj = parent
        row, = self.call(self.worker, "takeover")["batch"]
        event = dict(path=row["path"], sha256=row["sha256"], item="报价", stage="reference",
                     evidence="第一行", summary="样件报价", why="确定样件", change="初版")
        report = self.call(self.worker, "work", "--record", data=json.dumps([event]))
        self.assertFalse(report["errors"])
        self.assertEqual(report["archive"]["excluded"], ["@project/报价.txt"])
        self.assertFalse((workspace / ".workspace/objects").exists())
        self.assertFalse(self.call(self.worker, "brief")["files"]["unread"])
        version = self.call(self.worker, "catalog", "报价")["matches"][0]
        dest = parent / "样件/改名.txt"
        dest.parent.mkdir()
        src.rename(dest)
        self.assertEqual(self.call(self.worker, "brief")["files"]["missing"], 1)
        new, = self.call(self.worker, "takeover")["batch"]
        self.assertEqual(new["analysis_candidates"][0]["path"], row["path"])
        args = ["relink", row["path"], new["path"], "--item", "报价", "--expected", row["sha256"]]
        self.assertFalse(self.call(self.worker, *args)["applied"])
        self.assertTrue(self.call(self.worker, *args, "--apply")["applied"])
        self.assertFalse(self.call(self.worker, "takeover")["missing"])
        current, = self.call(self.worker, "catalog", "报价")["matches"]
        self.assertEqual(current["version_id"], version["version_id"])
        self.assertEqual(current["live"], ["@project/样件/改名.txt"])
        self.assertEqual(dest.read_text(), "初版")
        dest.write_text("变更")
        self.assertEqual(self.call(self.worker, "brief")["files"]["unread"], 1)
        latest, = self.call(self.worker, "takeover")["batch"]
        self.assertNotEqual(latest["sha256"], row["sha256"])
        self.assertFalse(src.exists())
        self.assertFalse(list((workspace / "work").iterdir()))

    def test_project_exclusions(self):
        parent = self.proj
        outside = self.base / "other.txt"
        outside.write_text("飞书")
        (parent / "外链.txt").symlink_to(outside)
        for name in [".隐藏.txt", "secrets.json", "密码.txt", "api-key.txt", "邮箱/credentials.yaml",
                     "密钥/资料.txt", "旧项目/.workspace/sources.yaml", "旧项目/内容.txt",
                     "其他/agent/.workspace/sources.yaml", "其他/内容.txt", "代码/.git/info",
                     "代码/内容.txt", "测试.pem"]:
            path = parent / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("飞书")
        self.assertFalse(self.call(self.helper, "discover")["hints"])
        self.start("--no-maintenance", "--apply")
        self.assertFalse(self.call(self.helper, "discover")["hints"])
        self.assertFalse(self.call(self.worker, "takeover")["total"])
        from deliverables import original
        for name in ("../other.txt", "agent/README.md", "AGENTS.md", "外链.txt",
                     ".隐藏.txt", "其他/内容.txt", "密码.txt", "/etc/hosts"):
            with self.assertRaises(ValueError):
                original(self.proj, "@project/" + name)
        self.call(self.worker, "put", "../outside.md", "--expected", "new",
                  data=record("Topic", "不写入"), code=2)
        self.assertFalse((parent / "outside.md").exists())
        self.assertEqual(outside.read_text(), "飞书")

    def test_occupied_or_broken_entry(self):
        parent = self.proj
        child = parent / "agent"
        child.mkdir()
        user_file = child / "笔记.txt"
        user_file.write_text("保留")
        self.start("--apply", code=2)
        self.assertEqual(list(child.iterdir()), [user_file])
        self.assertFalse((parent / "AGENTS.md").exists())
        child.rename(parent / "备份")
        self.start("--no-maintenance", "--apply")
        rules = parent / "AGENTS.md"
        rules.write_text("入口已删除")
        self.call(self.worker, "brief", code=2)
        self.proj = parent
        self.start("--apply", code=2)
        self.assertEqual(rules.read_text(), "入口已删除")
        self.assertFalse((child / "agent").exists())

    def test_flat_keeps_identity(self):
        self.flat("--apply")
        names = [*upgrade.DOCS, upgrade.CFG, upgrade.STATE]
        before = [(self.proj / name).read_bytes() for name in names]
        self.assertFalse(self.start("--apply")["write"])
        status = self.call(self.worker, "status", "--upgrade")
        self.assertEqual(status["layout"], "flat")
        self.assertEqual(status["upgrade"]["target"], "1.31")
        self.assertEqual(before, [(self.proj / name).read_bytes() for name in names])
        self.assertFalse((self.proj / "agent").exists())
        self.assertTrue(status["registered"])

    def discovery_sample(self, kind="chat", **extra):
        item = dict(kind=kind, account="团队/甲", scope="room-7", label="协调会",
                    locator="post-1", state="confirmed", topics=["投产"],
                    signal="identifier", reason="原件出现唯一订单编号",
                    terms=["K-713"], version="r1")
        return dict(item, **extra)

    def patrol_sample(self, **extra):
        area = dict(name="项目讨论", kind="chat", account="团队/甲", boundary="限工作群",
                    since="2024-01-01T00:00:00+08:00", terms=["星河"], learn=True)
        return json.dumps(dict(basis="模拟本人同意每日与历史查源", areas=[dict(area, **extra)]))

    def test_discovery_before_knowledge(self):
        self.start("--no-git", "--no-maintenance", "--apply")
        def find(*items, code=0):
            return self.call(self.worker, "discover", "--record",
                             data=json.dumps(dict(items=items)), code=code)
        def listing(*args):
            return self.call(self.worker, "discover", *args)
        baseline = self.call(self.worker, "coverage")["revision"]
        first = self.discovery_sample()
        find(dict(first, signal="weak"), code=2)
        find(first, dict(first, kind="doc", account="团队/乙"), self.discovery_sample("minutes"))
        self.assertEqual(listing()["total"], 3)
        item = listing("--query", "K-713", "--limit", "1")
        self.assertEqual(item["next_offset"], 1)
        self.assertEqual(self.call(self.worker, "brief")["discovery"]["total"], 3)
        before = self.call(self.worker, "sources", "投产")
        self.assertEqual(before["total"], 0)
        self.assertEqual(before["discovered"]["total"], 3)
        self.assertEqual(self.call(self.worker, "coverage")["revision"], baseline)
        self.assertFalse(self.call(self.worker, "readiness", "--full")["takeover_ready"])
        self.assertFalse(list((self.proj / "knowledge/topics").iterdir()))
        row = next(r for r in listing()["items"] if r["kind"] == "chat")
        update = dict(first, expected=row["revision"], reading="read")
        find(update)
        find(dict(update, version="r2"), code=2)
        row = next(r for r in listing()["items"] if r["kind"] == "chat")
        find(dict(first, expected=row["revision"], version="r2"))
        self.assertEqual(next(r for r in listing()["items"] if r["kind"] == "chat")["reading"], "unread")
        history = listing("--history", row["id"])
        self.assertEqual(history["previous"][0]["version"], "r1")
        self.assertEqual(history["current"]["version"], "r2")
        page = record("Topic", "生产日程", body="投产安排已核实。[^e1]").replace(
            "    author:", '    x-pw-stream: {kind: chat, account: 团队/甲, scope: room-7}\n    author:')
        self.call(self.worker, "put", "topics/date.md", "--expected", "new", data=page)
        data = json.dumps([dict(page="topics/date.md", focus="投产")])
        plan = self.call(self.worker, "sources", "--plan", data=data)
        self.assertEqual(plan["discovered"]["投产"]["total"], 3)
        self.assertEqual({r["id"] for r in plan["streams"]}, {row["id"]})
        self.assertFalse(self.call(self.worker, "sources", "--refresh")["errors"])
        self.assertEqual(listing()["total"], 3)

    def test_patrol_auto_update(self):
        self.start("--no-git", "--apply")
        cli = self.worker
        prefix = ("--discovery-project", "test-a", "discover")
        review = ("--review-project", "test-a")
        self.call(self.helper, "set", "review", "on", "--mode", "safe")
        self.call(cli, "discover", "--configure", "--apply", data=self.patrol_sample(auto_update=True))

        def send(*items):
            job = self.call(cli, *prefix, "--due")["jobs"][0]
            data = dict(expected=job["expected"], result="complete", next=None, items=items,
                        methods=job["methods"], count=len(items), detail="模拟命中")
            return self.call(cli, *prefix, "--record", data=json.dumps(data))

        entry = self.discovery_sample(in_scope="已核对工作群和订单号")
        result = send(entry, self.discovery_sample(scope="unknown", state="candidate",
                      terms=[], signal="weak"), self.discovery_sample(scope="outside"))
        self.assertEqual(len(result["questions"]), 2)
        packet = self.call(cli, *review, "review", "--delta")
        self.assertEqual(len(packet["batches"]), 1)
        batch = packet["batches"][0]
        self.assertEqual(packet["scopes"][batch["source"]]["scope"], "room-7")
        page = record("Topic", "投产").replace('    author: "human:owner"',
              f'    x-pw-batch: "{batch["id"]}"\n    x-pw-revision: "r1"')
        put = (*review, "put", "topics/new.md", "--expected", "new")
        self.call(cli, *put, data=page.replace('"r1"', '"r2"'), code=2)
        self.call(cli, *put, data=page)
        self.call(cli, *review, "apply-batch", batch["id"], "topics/new.md", "e1")
        jobs = self.call(cli, *prefix, "--due")["jobs"]
        self.assertEqual(jobs[0]["tracked"], ["room-7"])
        send(entry, dict(entry, scope="room-8/post-1"), dict(entry, scope="room-8/post-2"))
        pending = self.call(cli, *review, "review", "--delta")["batches"]
        self.assertEqual(len(pending), 2)
        self.call(cli, "discover", "--pause", "--apply")
        self.assertFalse(self.call(cli, *review, "review", "--delta")["batches"])
        self.call(cli, *review, "dismiss-batch", pending[0]["id"], "--receipt", "旧权限", code=2)

    def test_discovery_scheduled_bounds(self):
        self.start("--no-git", "--apply")
        cli = self.worker
        prefix = ("--discovery-project", "test-a", "discover")
        payload = self.patrol_sample()
        self.assertFalse(self.call(cli, "discover", "--configure", data=payload)["applied"])
        self.call(cli, *prefix, "--due", code=2)
        self.call(cli, "discover", "--configure", "--apply", data=payload)
        self.assertTrue(self.call(cli, "status")["target"])
        plan = self.call(cli, "discover", "--schedule")
        self.assertIn("--discovery-project test-a", plan["prompt"])
        self.assertIn("FREQ=DAILY;BYHOUR=11;", plan["rrule"])
        self.assertIn("$project-wiki", plan["prompt"])
        self.call(cli, "--discovery-project", "other", "discover", "--due", code=2)
        self.call(cli, "--discovery-project", "test-a", "dispatch", "--due", code=2)
        self.call(cli, *prefix, "--pause", "--apply", code=2)
        self.call(cli, "discover", "--due", code=2)
        def jobs():
            return self.call(cli, *prefix, "--due")["jobs"]
        def send(job, result, items, nxt=None, code=0, methods=None):
            data = dict(expected=job["expected"], result=result, next=nxt, items=items,
                        methods=methods or job["methods"], count=len(items), detail="模拟原始检索页")
            return self.call(cli, *prefix, "--record", data=json.dumps(data), code=code)
        daily, weekly = jobs()
        self.assertEqual([daily["mode"], weekly["mode"]], ["daily", "weekly"])
        entry = self.discovery_sample()
        send(daily, "complete", [entry, self.discovery_sample("private")], code=2)
        self.assertEqual(self.call(cli, "discover")["total"], 0)
        send(daily, "complete", [dict(entry, account="团队/乙")], code=2)
        send(daily, "complete", [entry], methods=["terms"], code=2)
        send(daily, "more", [entry], "page2")
        send(daily, "complete", [], code=2)
        daily, weekly = jobs()
        self.assertEqual(daily["cursor"], "page2")
        self.assertIn("K-713", weekly["terms"])
        send(daily, "more", [], "page2", code=2)
        send(daily, "blocked", [])
        daily, weekly = jobs()
        self.assertTrue(daily["error"])
        self.assertEqual(daily["cursor"], "page2")
        send(daily, "complete", [entry])
        weekly, = jobs()
        send(weekly, "complete", [dict(entry, scope="room-8", label="历史会议")])
        older, = jobs()
        self.assertEqual(older["end"], weekly["start"])
        self.assertEqual(self.call(cli, "discover")["total"], 2)
        self.assertFalse(list((self.proj / "knowledge/topics").iterdir()))
        self.assertEqual(self.call(cli, "check", "--automatic", "--due")["mode"], "full")
        self.assertEqual(jobs(), [older])
        self.call(cli, "discover", "--pause", "--apply")
        send(older, "complete", [], code=2)
        self.call(cli, *prefix, "--due", code=2)
        self.assertTrue(self.call(cli, "status")["target"])
        self.assertEqual(self.call(cli, "discover")["total"], 2)

    def test_discovery_clock(self):
        import discovery
        import sqlite3
        from core import SCHEMA
        with sqlite3.connect(":memory:") as db:
            db.executescript(SCHEMA)
            area = json.loads(self.patrol_sample(since="2026-02-01T08:00:00+08:00"))["areas"][0]
            policy = dict(areas={area["name"]: area}, generation="test")
            stamp = "2026-02-05T09:01:00+08:00"
            for job in discovery.jobs(db, policy, stamp):
                discovery.receipt(db, policy, stamp, dict(expected=job["expected"], result="complete",
                    items=[], methods=job["methods"], count=0, next=None, detail="已查至末页"))
            self.assertFalse(discovery.jobs(db, policy, stamp))
            tomorrow, = discovery.jobs(db, policy, "2026-02-06T09:00:00+08:00")
            self.assertEqual(tomorrow["mode"], "daily")
            self.assertLess(tomorrow["start"], stamp)
            self.assertEqual(len(discovery.jobs(db, policy, "2026-02-12T09:00:00+08:00")), 2)
            discovery.upsert(db, "demo", self.discovery_sample("private"), stamp)
            discovery.upsert(db, "demo", self.discovery_sample(account="团队/乙"), stamp)
            self.assertNotIn("K-713", discovery.jobs(db, policy, "2026-02-13T09:00:00+08:00")[0]["terms"])

    def test_discovery_cross_channel(self):
        self.start("--no-git", "--no-maintenance", "--apply")
        data = json.loads(self.patrol_sample())
        group = data["areas"][0]
        mail = dict(group, kind="mail", name="工作邮件", account="邮箱/乙", boundary="限项目往来")
        data["areas"].append(mail)
        cmd = (self.worker, "discover", "--configure", "--apply")
        self.call(*cmd, data=json.dumps(data))
        source = self.discovery_sample("mail", account="邮箱/乙", scope="thread-1")
        self.call(self.worker, "discover", "--record", data=json.dumps({"items": [source]}))
        def terms():
            jobs = self.call(self.worker, "--discovery-project", "test-a", "discover", "--due")["jobs"]
            return next(j["terms"] for j in jobs if j["kind"] == "chat" and j["mode"] == "weekly")
        self.assertNotIn("K-713", terms())
        group["learn_from"] = ["工作邮件"]
        self.call(*cmd, data=json.dumps(data))
        self.assertIn("K-713", terms())
        mail.update(kind="private", learn=False)
        self.call(*cmd, data=json.dumps(data), code=2)
        self.assertFalse(self.call(self.worker, "status")["target"])

    def test_weekly_project_and_daily_discovery(self):
        from core import wiki_slot
        import discovery
        import sqlite3

        self.start("--apply")
        plan = self.call(self.worker, "check", "--schedule")
        self.assertIn("FREQ=WEEKLY;BYDAY=MO;BYHOUR=11;", plan["rrule"])
        self.assertIn("check --automatic --due --project test-a", plan["prompt"])
        self.assertFalse(plan["schedule_created"])
        self.assertEqual(plan["timezone"], "Asia/Shanghai")
        check = ("check", "--automatic", "--due", "--project")
        self.call(self.worker, *check, "other", code=2)
        self.assertEqual(self.call(self.worker, *check, "test-a")["mode"], "full")
        self.assertEqual(self.call(self.worker, *check, "test-a")["mode"], "covered")
        prior = "2026-02-02T11:00:02+08:00"
        before = "2026-02-09T10:59:59+08:00"
        after = "2026-02-09T11:00:00+08:00"
        self.assertEqual(wiki_slot(before, True).isoformat(), "2026-02-02T11:00:00+08:00")
        self.assertEqual(wiki_slot(after, True).isoformat(), after)
        with sqlite3.connect(self.proj / ".workspace/state.sqlite") as db:
            area = json.loads(self.patrol_sample(since="2026-02-01T08:00:00+08:00"))["areas"][0]
            policy = dict(areas={area["name"]: area}, generation="test", weekly_calendar=True)
            for stamp in (prior, "2026-02-08T11:00:01+08:00"):
                for job in discovery.jobs(db, policy, stamp):
                    discovery.receipt(db, policy, stamp, dict(expected=job["expected"], result="complete",
                        items=[], methods=job["methods"], count=0, next=None, detail="已查至末页"))
            self.assertFalse(discovery.jobs(db, policy, before))
            jobs = discovery.jobs(db, policy, after)
            self.assertEqual([j["mode"] for j in jobs], ["daily", "weekly"])
            self.assertEqual([j["end"] for j in jobs], [after, after])
            db.execute("update meta set v=? where k in ('daily','full')", (json.dumps(prior),))
        import core, pw
        store = Path(self.env["PW_HOME"])
        with patch.multiple(core, HOME=store, REG=store / "projects.json"):
            for stamp, expected in [(before, "covered"), (after, "full")]:
                with patch.object(pw, "now", return_value=stamp):
                    result = pw.check(self.proj, core.config(self.proj), auto=True, due=True, report=True)
                    self.assertEqual(result["mode"], expected)
        self.call(self.helper, "set", "maintenance", "off")
        self.call(self.worker, *check, "test-a", code=2)

    def test_previous_directory_schedule_preserved(self):
        self.start("--no-git", "--apply")
        cfg = self.proj / upgrade.CFG
        cfg.write_text(cfg.read_text().replace("  cadence: weekly\n", ""))
        outer = self.proj.parent / "AGENTS.md"
        outer.write_text(outer.read_text().replace("project-wiki", "ai-native-workspace"))
        docs = upgrade.templates("1.33")
        for name, body in docs.items():
            (self.proj / name).write_text(body)
        (self.proj / upgrade.STATE).write_text(upgrade.snapshot("test-a", docs, "1.33"))
        before = cfg.read_bytes()
        self.assertEqual(self.call(self.worker, "status", "--upgrade")["upgrade"]["write"], [])
        self.assertEqual(before, cfg.read_bytes())
        self.call(self.worker, "check", "--schedule", code=2)
        self.assertEqual(self.call(self.path / "project-wiki/scripts/pw.py", "dispatch", "--due")[0]["mode"], "full")
        self.call(self.worker, "discover", "--configure", "--apply", data=self.patrol_sample())
        self.assertIn("BYHOUR=9;", self.call(self.worker, "discover", "--schedule")["rrule"])

    def test_discovery_old_workspace_unchanged(self):
        self.start("--no-git", "--no-maintenance", "--apply")
        cfg = self.proj / upgrade.CFG
        cfg.write_text(cfg.read_text().replace("  directory: true\n", ""))
        docs = upgrade.templates("1.32")
        for name, body in docs.items():
            (self.proj / name).write_text(body)
        state = self.proj / upgrade.STATE
        state.write_text(upgrade.snapshot("test-a", docs, "1.32"))
        names = [*upgrade.DOCS, upgrade.CFG, upgrade.STATE]
        before = [(self.proj / n).read_bytes() for n in names]
        self.assertEqual(self.call(self.worker, "status", "--upgrade")["upgrade"]["write"], [])
        self.call(self.worker, "discover", "--configure", "--apply", data=self.patrol_sample(), code=2)
        self.assertEqual(before, [(self.proj / n).read_bytes() for n in names])

    def test_empty(self):
        self.assertTrue(
            self.call(self.helper, "doctor")["linked"]["project-wiki"]
        )
        self.call(BASE / "install.py")
        self.assertTrue(
            self.helper.samefile(
                BASE / "skills/project-wiki/scripts/setup_workspace.py"
            )
        )
        plan = self.start()
        self.assertFalse(plan["applied"])
        self.assertTrue(plan["enroll_maintenance"])
        self.assertFalse(Path(self.env["PW_HOME"]).exists())
        self.assertFalse(list(self.proj.iterdir()))
        self.assertFalse(self.start("--apply")["preview"]["errors"])
        self.assertFalse(self.start("--apply")["write"])
        self.assertTrue((self.proj / "knowledge/sources/index.md").is_file())
        self.assertEqual(self.call(self.worker, "sources", "交期")["total"], 0)
        status = self.call(self.worker, "status")
        self.assertTrue(status["registered"] and status["target"])
        self.assertTrue(status["maintenance"]["enabled"])
        self.assertEqual(status["maintenance"]["full_interval_days"], 7)
        self.assertFalse(status["sync"]["enabled"] or status["review"]["enabled"])
        self.assertIsNone(status["daily"])
        self.assertEqual(self.call(self.worker, "check", "--automatic", "--due", "--project", "test-a")["mode"], "full")
        self.assertEqual(
            self.call(self.worker, "check", "--automatic", "--due", "--project", "test-a")["mode"], "covered"
        )
        self.call(self.helper, "set", "sync", "on", code=2)
        spec = self.call(self.helper, "service", "plan")
        self.assertEqual(
            plistlib.loads(plistlib.dumps(spec))["ProgramArguments"][-1], "sync-all"
        )
        self.assertFalse(self.call(self.worker, "sync-all"))
        self.call(self.worker, "--review-project", "test-a", "review", code=2)
        self.call(self.helper, "set", "maintenance", "off")
        self.assertFalse(self.start("--apply")["enroll_maintenance"])
        self.assertFalse(self.call(self.worker, "dispatch", "--due"))
        self.assertFalse(self.call(self.worker, "status")["maintenance"]["enabled"])

    def test_conversation_without_background(self):
        self.start("--no-maintenance", "--apply")
        status = self.call(self.worker, "status")
        for feature in ("sync", "maintenance", "review"):
            self.assertFalse(status[feature]["enabled"])
        self.assertFalse(status["registered"])
        self.assertFalse(self.call(self.worker, "review")["scopes"])

        # Simulate the Agent citing a directly read message without an intake batch.
        page = record("Topic", "交期", body="交期更新。[^e1]").replace(
            '    author: "human:owner"\n    x-pw-kind: session',
            "    x-pw-kind: email",
        ).replace("{turn: u1}", "{mailbox: test, message_id: sample-1}")
        write = ("put", "topics/date.md", "--expected", "new")
        self.assertFalse(self.call(self.worker, *write, data=page)["errors"])
        self.assertIn("topics/date.md", self.call(self.worker, "search", "交期")["hits"])
        self.call(self.worker, "review", "--receipt", "核对邮件 sample-1")
        status = self.call(self.worker, "status")
        self.assertFalse(status["last_review"]["automatic"])
        self.assertFalse(status["coverage"])
        self.assertFalse(status["backlog"])
        self.assertFalse(self.call(self.worker, "sync-all"))
        self.assertFalse(self.call(self.worker, "dispatch", "--due"))
        self.assertFalse(Path(self.env["PW_HOME"]).exists())

        # A later local-only scheduled review cannot reuse the foreground access.
        self.call(self.helper, "set", "review", "on", "--mode", "safe")
        auto = ("--review-project", "test-a")
        self.assertFalse(self.call(self.worker, *auto, "review")["scopes"])
        self.call(
            self.worker, *auto, "put", "topics/other.md", "--expected", "new",
            data=page, code=2,
        )
        self.assertFalse((self.proj / "knowledge/topics/other.md").exists())

    def test_failed_preview_skips_enrollment(self):
        topics = self.proj / "knowledge/topics"
        topics.mkdir(parents=True)
        (topics / "broken.md").write_text("invalid")
        self.flat("--apply", code=1)
        status = self.call(self.worker, "status")
        self.assertFalse(status["registered"] or status["maintenance"]["enabled"])
        self.assertFalse(self.call(self.worker, "dispatch", "--due"))

    def test_daily_and_weekly_checks_without_polling(self):
        import sqlite3
        from datetime import datetime, timedelta, timezone

        self.flat("--apply")
        self.call(self.worker, "dispatch", "--due")
        # Match the second precision of timestamps stored by core.now().
        now = datetime.now(timezone.utc).replace(microsecond=0)
        for days, expected in [(2, "daily"), (7, "full")]:
            with sqlite3.connect(self.proj / ".workspace/state.sqlite") as db:
                db.execute(
                    "update meta set v=? where k in ('daily','full')",
                    (json.dumps((now - timedelta(days=days)).isoformat()),),
                )
            result = self.call(self.worker, "dispatch", "--due")
            self.assertEqual(result[0]["mode"], expected)
            self.assertFalse(self.call(self.worker, "sync-all"))
        status = self.call(self.worker, "status")
        self.assertFalse(status["coverage"])
        self.assertIsNone(status["last_review"])

    def test_first_people_and_task(self):
        for folder, page in [
            (
                "people",
                record(
                    "Person",
                    "样本",
                    "x-pw-roles: [{scope: 报价, role: 审核, source_id: e1}]",
                ),
            ),
            (
                "tasks",
                record(
                    "Task",
                    "样本",
                    "x-pw-owner: human:owner\nx-pw-done-when: sent\nx-pw-state: doing",
                ),
            ),
        ]:
            self.proj = self.base / folder
            self.proj.mkdir()
            self.call(self.helper, "init", "--id", folder, "--apply")
            self.proj = self.proj / "agent"
            addr = folder + "/first.md"
            result = self.call(
                self.worker,
                "put",
                addr,
                "--expected",
                "new",
                "--authorization",
                "e1",
                data=page,
            )
            self.assertFalse(result["issues"])
            idx = self.proj / "knowledge" / folder / "index.md"
            self.assertIn("first.md", idx.read_text())
            self.assertFalse(self.call(self.worker, "questions"))

    def test_intake_from_owner_only(self):
        self.start("--no-maintenance", "--no-git", "--apply")
        from core import now, fp

        page = self.proj / "knowledge/project.md"
        def write(body):
            raw = record("Project", "读书会", "x-pw-aliases: [读书会]\n"
                         "x-pw-understanding: {项目目标: {state: 已知, refs: [e1]}}",
                         body=body + "[^e1]")
            self.call(self.worker, "put", "project.md", "--expected", fp(page),
                      data=raw.replace("2026-12-13T08:00:00+08:00", now()))

        def ready():
            return self.call(self.worker, "readiness", "--full")

        write("首期读两章。")
        initial = ready()
        self.assertTrue(initial["local_ready"])
        self.assertFalse(initial["takeover_ready"])
        self.assertIn("inventory", initial["coverage"]["gaps"])
        resource = "urn:uuid:1689ce45-ff48-41f3-94c4-e0ad4541986b"
        point = dict(topic="首期", page="project.md", source="e1", terms=["两章"])
        payload = dict(revision=0, streams={"本人": dict(query="仅本轮说明", start="full")},
                       batches=[dict(stream="本人", cursor="full", has_more=False,
                                     next=None, count=1, ids=[resource])],
                       reviews={resource: dict(state="read", through="第1轮", points=[point])},
                       questions={"首期": "第一期阅读范围是什么？"})
        result = self.call(self.worker, "coverage", "--record", data=json.dumps(payload))
        self.assertEqual(result["gaps"], {"untested": ["首期"]})
        answer = dict(topic="首期", version=result["topics"]["首期"]["version"],
                      answers=[dict(item=resource, point=0, answer="首期读两章。")],
                      limits="尚未指定日期")
        self.call(self.worker, "coverage", "--test", data=json.dumps(answer))
        result = ready()
        self.assertTrue(result["coverage"]["passed"])
        self.assertFalse(result["takeover_ready"])
        plan = self.call(self.worker, "rehearsal")
        self.assertFalse(plan["gaps"])
        self.assertEqual(plan["version"], result["rehearsal"]["version"])
        submission = {
            k: plan[k] for k in ("brief", "version", "actions", "roles", "outputs")
        }
        basis = dict(ref="project.md#e1", quote="首期读两章")
        submission.update(
            exceptions={
                k: dict(basis, reason=reason)
                for k, reason in (
                    ("actions", "本轮只界定范围，未交办"),
                    ("roles", "本人说明未涉及分工"),
                    ("outputs", "没有既有成果"),
                )
            },
            resume=dict(basis, next="按首期范围整理阅读问题", limit="未约定日期"),
        )
        self.call(
            self.worker,
            "rehearsal",
            "--check",
            code=2,
            data=json.dumps(dict(submission, exceptions={})),
        )
        self.call(self.worker, "rehearsal", "--check", data=json.dumps(submission))
        # Legacy coverage and rehearsal alone cannot establish the authorized scope.
        self.assertFalse(ready()["takeover_ready"])
        revision = self.call(self.worker, "coverage")["revision"]
        change = dict(revision=revision,
                      plan=dict(basis="本人指定只用本轮说明", as_of=now(), areas={"口述": ["本人"]}),
                      cases={"范围": dict(question="我先读多少？", avoid=["全书"],
                          checks=[dict(topic="首期", items=[resource], terms=["首期", "两章"])])})
        self.call(self.worker, "coverage", "--record", data=json.dumps(change))
        self.assertFalse(ready()["takeover_ready"])
        quiz = self.call(self.worker, "benchmark")
        response = dict(version=quiz["version"], mode="simulation",
                        answers={"范围": [dict(answer="首期读两章", refs=["project.md#e1"])]})
        self.call(self.worker, "benchmark", "--check", data=json.dumps(response))
        self.assertTrue(ready()["takeover_ready"])
        write("第二期读两章。")
        self.assertFalse(ready()["rehearsal"]["passed"])
        self.assertFalse(ready()["benchmark"]["passed"])
        self.call(
            self.worker, "rehearsal", "--check", data=json.dumps(submission), code=2
        )
        self.assertFalse(ready()["takeover_ready"])
        self.call(self.worker, "coverage", "--test", data=json.dumps(answer), code=2)
        self.assertFalse(self.call(self.worker, "status")["registered"])

    def test_discover_before_init(self):
        empty = self.call(self.helper, "discover")
        self.assertEqual(empty["intake"]["action"], "ask_project")
        self.assertTrue(empty["intake"]["confirm_sources"])
        self.assertIsNone(empty["project"])
        self.assertFalse(list(self.proj.iterdir()))
        self.assertTrue(all(k in str(empty["intake"]["ask_if_missing"])
                            for k in ("飞书", "钉钉", "邮箱", "本地文件夹")))
        (self.proj / ".env").write_text("微信")
        (self.proj / "secrets.json").write_text("企业微信")
        (self.proj / "link.txt").symlink_to(self.proj / ".env")
        incomplete = self.call(self.helper, "discover")
        self.assertEqual(incomplete["intake"]["action"], "check_scope")
        self.assertFalse(incomplete["hints"])
        originals = {
            "README.md": "示例甲，见飞书群聊",
            "knowledge/旧纪要.md": "钉钉闪记",
            "work/往来.eml": "邮件正文",
        }
        for name, body in originals.items():
            path = self.proj / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(body)
        report = self.call(self.helper, "discover")
        self.assertEqual(report["intake"]["action"], "confirm_project")
        self.assertEqual(set(report["intake"]["read_first"]), set(originals))
        self.assertEqual(set(report["hints"]), {"飞书", "群聊", "钉钉", "会议记录", "邮件"})
        self.assertEqual(report["external_queries"], 0)
        self.assertFalse((self.proj / ".workspace").exists())
        self.assertNotIn("邮件正文", str(report))
        (self.proj / ".workspace").mkdir()
        (self.proj / ".workspace/state.sqlite").touch()
        self.call(self.helper, "discover", code=2)

    def test_wecom_teams_discovery(self):
        (self.proj / "记录.txt").write_text(
            "企微、企业微信、WeCom、Teams频道、会议笔记、https://teams.microsoft.com/l/message/sample"
        )
        report = self.call(self.helper, "discover")
        self.assertEqual(set(report["hints"]), {"企业微信", "Teams", "会议记录"})
        self.assertEqual(report["external_queries"], 0)
        self.assertNotIn("sample", str(report))
        question = str(report["intake"]["ask_if_missing"])
        for name in ("企业微信", "Teams", "聊天", "会议纪要"):
            self.assertIn(name, question)
        (self.proj / "记录.txt").write_text("steamship teamstore")
        self.assertFalse(self.call(self.helper, "discover")["hints"])
        self.env["PATH"] = str(self.base)
        for name in ("wecom-cli", "pwsh"):
            stub = self.base / name
            stub.write_text("#!/bin/sh\necho invoked > invoked\n")
            stub.chmod(0o700)
        result = self.call(self.helper, "doctor")
        self.assertTrue(result["wecom-cli"] and result["pwsh"])
        self.assertFalse((self.proj / "invoked").exists())

    def test_source_guide(self):
        self.start("--no-maintenance", "--apply")
        empty = self.call(self.helper, "discover")
        self.assertEqual(empty["hints"], {})
        self.assertEqual(empty["intake"]["action"], "ask_project")
        self.assertTrue(empty["intake"]["confirm_sources"])
        self.assertIn("私聊", empty["check_separately"])
        self.assertIn("Agent 产物", empty["check_separately"])
        original = (self.proj / ".workspace/sources.yaml").read_bytes()
        for name in (
            "说明.pdf",
            "历史.xls",
            "work/原表.xlsx",
            "计划.pptx",
            "附件.docx",
        ):
            (self.proj / name).write_bytes(b"placeholder")
        (self.proj / "来信.eml").write_text(
            "项目群：企业微信，钉钉私聊，https://example.feishu.cn/minutes/secret123 和 https://example.feishu.cn/docx/secret456"
        )
        (self.proj / ".env").write_text("微信")
        outside = self.base / "outside.txt"
        outside.write_text("微信")
        (self.proj / "link.txt").symlink_to(outside)
        report = self.call(self.helper, "discover")
        hints = report["hints"]
        self.assertEqual(report["intake"]["action"], "confirm_project")
        self.assertTrue(
            {"飞书", "钉钉", "企业微信", "私聊", "群聊", "在线文档", "会议记录", "邮件"}
            <= set(hints)
        )
        self.assertNotIn("微信", hints)
        self.assertEqual(hints["本地文档"]["count"], 5)
        self.assertNotIn("secret", str(report))
        self.assertEqual(report["external_queries"], 0)
        self.assertEqual(report["inventory"]["work"], 1)
        self.assertEqual(original, (self.proj / ".workspace/sources.yaml").read_bytes())
        self.assertFalse(self.call(self.worker, "status")["registered"])
        self.assertFalse((self.proj / "knowledge/deliverables").exists())
        (self.proj / "微信记录.txt").write_text("a" * 70000)
        latest = self.call(self.helper, "discover")
        self.assertIn("微信", latest["hints"])
        self.assertEqual(latest["inventory"]["truncated_text"], 1)

    def test_source_guide_session_and_output(self):
        (self.proj / "README.md").write_text("交付清单在钉钉群聊。")
        self.start("--no-maintenance", "--merge-docs", "--apply")
        self.assertEqual(
            set(self.call(self.helper, "discover")["hints"]), {"钉钉", "群聊"}
        )
        source = record("Topic", "范围", body="本人只要求草稿。[^e1]")
        output = (
            record("Topic", "草稿", body="仅完成草稿。[^e1]")
            .replace('author: "human:owner"', 'author: "agent"')
            .replace("x-pw-kind: session", "x-pw-kind: agent-output")
        )
        for name, page in (("input", source), ("draft", output)):
            self.call(
                self.worker,
                "put",
                "topics/" + name + ".md",
                "--expected",
                "new",
                data=page,
            )
        result = self.call(self.helper, "discover")["hints"]
        self.assertEqual(
            result["本人输入"]["examples"], ["knowledge/topics/input.md#e1"]
        )
        self.assertEqual(
            result["Agent 产物"]["examples"], ["knowledge/topics/draft.md#e1"]
        )
        self.assertFalse(self.call(self.worker, "review")["tasks"])

    def test_agent_result_is_not_authorization(self):
        self.start("--no-maintenance", "--apply")
        task = record(
            "Task",
            "模拟草稿",
            "x-pw-owner: human:owner\nx-pw-done-when: sent\nx-pw-state: doing",
        ).replace("x-pw-kind: session", "x-pw-kind: agent-output")
        self.call(
            self.worker,
            "put",
            "tasks/proposed.md",
            "--expected",
            "new",
            "--authorization",
            "e1",
            data=task,
            code=2,
        )
        self.assertFalse((self.proj / "knowledge/tasks/proposed.md").exists())

    def test_takeover_existing_directory(self):
        f = self.proj / "旧项目" / "需求.txt"
        f.parent.mkdir()
        f.write_text("试验期只验收白天。")
        (self.proj / "README.md").write_text("旧工作区说明")
        args = ("--no-maintenance", "--merge-docs")
        self.assertEqual(self.flat(*args)["takeover"]["outside_work"], 1)
        self.assertFalse((self.proj / ".workspace").exists())
        result = self.flat(*args, "--apply")
        self.assertEqual(result["readiness"]["remaining"]["unread"], 1)
        self.assertIn("readiness --full", (self.proj / "AGENTS.md").read_text())
        (row,) = self.call(self.worker, "takeover")["batch"]
        self.assertEqual(row["path"], "旧项目/需求.txt")
        event = dict(
            path=row["path"],
            sha256=row["sha256"],
            stage="reference",
            item="试验范围",
            summary="白天验收",
            change="初始要求",
            why="试验期限定",
            evidence="需求.txt 第 1 行",
        )
        self.call(self.worker, "work", "--record", data=json.dumps([event]))
        self.assertEqual(
            self.call(self.worker, "takeover", "--uncited")["batch"], [row]
        )
        topic = record(
            "Topic",
            "试验范围",
            body="试验期仅验收白天。[^e1] [原件记录](../" + row["page"] + ")",
        )
        topic = topic.replace(
            '    author: "human:owner"\n    x-pw-kind: session',
            '    x-pw-kind: file\n    x-pw-sha256: "'
            + row["sha256"]
            + '"\n    x-pw-captured-at: "2026-12-12T12:00:00+08:00"',
        ).replace("{turn: u1}", "旧项目/需求.txt 第1行")
        self.call(
            self.worker, "put", "topics/scope.md", "--expected", "new", data=topic
        )
        self.assertFalse(self.call(self.worker, "takeover")["uncited"])
        self.assertIn(
            "topics/scope.md", self.call(self.worker, "search", "白天")["hits"]
        )
        self.assertIn(row["page"], (self.proj / "knowledge/index.md").read_text())
        from hashlib import sha256
        from core import now

        def update(name, text):
            text = text.replace("2026-12-13T08:00:00+08:00", now())
            old = (self.proj / "knowledge" / name).read_bytes()
            self.call(
                self.worker,
                "put",
                name,
                "--expected",
                sha256(old).hexdigest(),
                data=text,
            )

        self.assertIn("timeline", self.call(self.worker, "readiness")["remaining"])
        update(
            "project.md",
            record(
                "Project", "试验", "x-pw-aliases: [试验]\nx-pw-understanding: {}",
                body="验收试验范围。[^e1]"
            ),
        )
        scope = "x-pw-timeline: {kind: static, source_id: e1, reason: 唯一的试验范围说明，未发生变更}"
        update(
            "topics/scope.md",
            topic.replace(
                "status: stable",
                "status: stable\nx-pw-business-state: current\n" + scope,
            ),
        )
        report = self.call(self.worker, "readiness", "--full")
        self.assertFalse(report["local_ready"])
        layout = report["remaining"]["layout"]
        self.assertEqual(layout["outside"], ["旧项目"])
        (pending,) = layout["pending"]
        source = self.proj / pending
        self.assertEqual(source.read_text(), "旧工作区说明")
        script = self.worker.with_name("layout.py")
        stage = self.base / "candidate"
        spec = {"sha256": row["sha256"], "to": "work/试验/需求.txt"}
        plan = {"retire": {pending: sha256(source.read_bytes()).hexdigest()},
                "paths": {row["path"]: spec}}
        def build(code=0):
            return self.call(script, "--stage", str(stage), data=json.dumps(plan), code=code)
        spec["to"] = "../越界"
        build(1)
        spec["to"] = "knowledge/project.md"
        build(1)
        spec["to"] = "work/试验/需求.txt"
        (self.proj / "旧项目/.遗漏").write_text("保留")
        build(1)
        (self.proj / "旧项目/.遗漏").unlink()
        self.assertFalse(build()["layout"])
        self.assertEqual((stage / spec["to"]).read_bytes(), f.read_bytes())
        self.assertFalse((stage / "旧项目").exists())
        self.assertFalse((stage / pending).exists())
        previous, self.proj = self.proj, stage
        try:
            from deliverables import page
            topic_path = stage / "knowledge/topics/scope.md"
            topic_path.write_text(topic_path.read_text().replace(
                row["page"], page("work/试验")).replace(row["path"], spec["to"]))
            self.call(self.worker, "work", "--apply")
            ready = self.call(self.worker, "readiness", "--full")
            self.assertTrue(ready["local_ready"], ready)
            self.assertFalse(self.call(self.worker, "vault", "--verify")["errors"])
            rules = stage / "AGENTS.md"
            rules.write_text("旧约定\n<!-- ai-native-workspace -->\n" + rules.read_text())
            self.assertEqual(self.call(script)["merged"], ["AGENTS.md"])
        finally:
            self.proj = previous
        self.assertFalse(self.flat(*args, "--apply")["write"])
        self.assertEqual(self.call(self.worker, "takeover")["counts"], {"reviewed": 1})
        self.assertFalse(
            self.call(self.worker, "check", "--full", "--report")["issues"]
        )
        self.assertFalse(self.call(self.worker, "status")["registered"])
        self.assertEqual(f.read_text(), "试验期只验收白天。")
        self.assertFalse(list((self.proj / "work").iterdir()))

    def test_first_deliverable(self):
        self.start("--apply")
        f = self.proj / "work/初审/示意图.svg"
        f.parent.mkdir()
        f.write_text("<svg/>")
        key = f.relative_to(self.proj).as_posix()
        self.assertIn(key, self.call(self.worker, "check", "--report")["work"]["pending"])
        self.assertFalse((self.proj / "knowledge/deliverables").exists())
        self.assertFalse(self.call(self.worker, "work", "--apply")["errors"])
        self.assertIn(
            "工作成果 · work/初审", (self.proj / "knowledge/index.md").read_text()
        )
        self.assertFalse(self.call(self.worker, "status")["daily"])
        self.assertIn("work --record", (self.proj / "AGENTS.md").read_text())

    def test_collision(self):
        doc = self.proj / "README.md"
        doc.write_text("previous")
        self.flat("--apply", code=2)
        self.assertEqual(list(self.proj.iterdir()), [doc])
        self.flat("--merge-docs", "--apply")
        self.assertEqual(doc.read_text(), upgrade.templates(upgrade.FLAT_VERSION)["README.md"])
        self.assertEqual((self.proj / ".workspace/pending-README.md.txt").read_text(), "previous")
        self.assertFalse(self.flat("--apply")["write"])

    def test_escape(self):
        (self.proj / "agent").symlink_to(self.base)
        self.start("--apply", code=2)
        self.assertFalse((self.base / "project.md").exists())

    def test_files(self):
        self.start("--apply")
        drop = self.base / "样本"
        drop.mkdir()
        (drop / "ok.txt").write_text("file")
        inputs = [
            "bind",
            "files",
            "--directory",
            str(drop),
            "--alias",
            "files",
            "--sample",
            "ok.txt",
        ]
        self.assertFalse(self.call(self.helper, *inputs)["bound"])
        self.call(self.helper, *inputs, "--apply")
        self.call(self.helper, "set", "sync", "on")
        self.assertEqual(self.call(self.worker, "sync")["pending"], 1)
        entry = self.call(self.worker, "batches")[0]
        self.call(
            self.worker, "dismiss-batch", entry["id"], "--receipt", "fixture only"
        )
        self.assertEqual(self.call(self.worker, "sync")["pending"], 0)
        self.call(self.helper, "set", "sync", "off")
        self.assertFalse(self.call(self.worker, "sync-all"))

    def test_feishu(self):
        self.start("--no-maintenance", "--apply")
        tool = self.base / "lark-cli"
        tool.write_text(
            """#!/usr/bin/env python3
import sys,json
if 'status' in sys.argv: print(json.dumps({'identities':{'user':{'openId':'ou_test'}},'verified':True}))
else:
 assert '--as' in sys.argv and 'user' in sys.argv and '--chat-id' in sys.argv
 final='--page-token' in sys.argv
 print(json.dumps({'identity':'user','ok':True,'data':{'has_more':not final,'page_token':'next','messages':[{'message_id':'om_2' if final else 'om_1','content':'fixture-body-abc'}]}}))
"""
        )
        tool.chmod(0o700)
        self.env["PATH"] = str(self.base) + os.pathsep + self.env["PATH"]
        args = [
            "bind",
            "feishu",
            "--alias",
            "test",
            "--scope",
            "oc_123",
            "--sample",
            "om_2",
            "--apply",
            "--account",
        ]
        self.call(self.helper, *args, "ou_wrong", code=2)
        self.assertFalse(self.call(self.worker, "status")["registered"])
        self.call(self.helper, *args, "ou_test")
        self.call(self.helper, "set", "sync", "on")
        for _ in range(2):
            self.assertEqual(self.call(self.worker, "sync")["pending"], 2)
        self.assertNotIn(
            b"fixture-body-abc", (self.proj / ".workspace/state.sqlite").read_bytes()
        )
        tool.write_text("#!/bin/sh\nexit 1\n")
        self.call(self.worker, "sync", code=1)
        self.assertEqual(self.call(self.worker, "status")["backlog"], 2)
        review = self.call(self.worker, "review")
        self.assertEqual(review["blocked_batches"], 2)
        self.assertEqual(review["pending_batches"], 2)
        self.assertFalse(review["batches"])

    def test_graph(self):
        row = dict(id="a", conversationId="thread", lastModifiedDateTime="1")
        pages = iter(
            [
                {"value": [row], "@odata.nextLink": "next"},
                {"value": [dict(row, id="b")]},
            ]
        )
        self.assertEqual(
            len(channels.graph_inventory("url", lambda url: next(pages), "thread")), 2
        )
        with self.assertRaises(ValueError):
            channels.graph_inventory("url", lambda url: {"value": [row]}, "other")
        with self.assertRaises(ValueError):
            channels.graph_inventory(
                "url", lambda url: {"value": [], "@odata.nextLink": "loop"}, "thread"
            )

    def test_discovery(self):
        rows = [
            dict(
                id=i,
                conversationId="new-" + i,
                parentFolderId="folder",
                lastModifiedDateTime="1",
            )
            for i in ["a", "b"]
        ]

        def get(url):
            self.assertIn("/mailFolders/folder/messages?", url)
            self.assertNotIn("filter", url)
            return {"value": rows}

        self.assertEqual(
            set(channels.graph_inventory("url", get, "folder", folder=True)), {"a", "b"}
        )
        with self.assertRaises(ValueError):
            channels.graph_inventory(
                "url", lambda url: {"value": rows}, "other", folder=True
            )
        auth = dict(account="ou_test", scope="fld")
        user = {"identities": {"user": {"openId": "ou_test"}}}
        doc = dict(
            token="doc",
            type="docx",
            name="secret",
            modified_time="1",
            parent_token="fld",
        )
        page = {
            "identity": "user",
            "data": {
                "files": [doc, {"type": "shortcut"}, {"type": "folder"}],
                "has_more": True,
                "next_page_token": "p2",
            },
        }
        final = {
            "identity": "user",
            "data": {
                "files": [dict(doc, token="sheet", type="sheet")],
                "has_more": False,
            },
        }
        with patch.object(channels, "lark", side_effect=[user, page, final]) as api:
            data = channels.drive_inventory(auth)
            self.assertEqual(set(data), {"doc", "sheet"})
            self.assertNotIn("secret", str(data))
            self.assertIn("p2", str(api.call_args))
        with patch.object(channels, "lark", side_effect=[user, page, page]):
            with self.assertRaises(ValueError):
                channels.drive_inventory(auth)

    def test_review(self):
        self.start("--apply")
        auto = ["--review-project", "test-a"]

        def run(*args, **kw):
            return self.call(self.worker, *auto, *args, **kw)

        run("review", code=2)
        for name in ("allowed", "other"):
            drop = self.base / name
            drop.mkdir()
            (drop / "test.txt").write_text(name)
            self.call(
                self.helper,
                "bind",
                "files",
                "--alias",
                name,
                "--directory",
                str(drop),
                "--sample",
                "test.txt",
                "--apply",
            )
        self.call(self.helper, "set", "sync", "on")
        self.call(self.worker, "sync")
        self.call(self.helper, "set", "review", "on", "--source", "allowed")
        self.call(self.worker, "--review-project", "wrong", "review", code=2)
        self.assertEqual(run("review")["mode"], "report_only")
        run("review", "--queue", code=2)
        run("review", "--receipt", "fake", code=2)
        self.call(
            self.helper, "set", "review", "on", "--source", "allowed", "--mode", "safe"
        )
        packet = run("review", "--delta")
        self.assertTrue(packet["has_work"])
        self.assertNotIn("work", packet)
        self.assertEqual(len(packet["batches"]), 1)
        batch = packet["batches"][0]
        self.assertEqual(batch["locator"]["root_ref"], "allowed")
        bad = next(
            b for b in self.call(self.worker, "batches") if b["id"] != batch["id"]
        )
        run("dismiss-batch", bad["id"], "--receipt", "no", code=2)
        run("dispatch", code=2)
        run("put", "tasks/t.md", "--authorization", "e1", "--expected", "new", code=2)

        def fact(b):
            return (
                record("Topic", "变化")
                .replace(
                    '    author: "human:owner"',
                    f"""    x-pw-batch: "{b['id']}"
    x-pw-sha256: "{b['hash']}"
    x-pw-captured-at: "2026-12-13T08:00:00+08:00" """,
                )
                .replace("kind: session", "kind: file")
            )

        put = ("put", "topics/file.md", "--expected", "new")
        run(*put, data=fact(bad), code=2)
        src = self.base / "allowed/test.txt"
        src.write_text("change")
        run(*put, data=fact(batch), code=2)
        src.write_text("allowed")
        run(*put, data=fact(batch))
        run("apply-batch", batch["id"], "topics/file.md", "e1")
        result = run("review", "--receipt", "checked file, other excluded")
        self.assertEqual(result["last_review"]["pending"], 0)
        self.assertEqual(self.call(self.worker, "status")["backlog"], 1)
        self.assertFalse(run("review", "--delta")["has_work"])
        src.write_text("new deadline")
        self.call(self.worker, "sync")
        changed = run("review", "--delta")["batches"][0]
        self.assertEqual(changed["related_pages"], ["topics/file.md"])
        task = record(
            "Task",
            "交付",
            "x-pw-owner: human:owner\nx-pw-state: doing\nx-pw-done-when: sent",
        )
        self.call(
            self.worker,
            "put",
            "tasks/t.md",
            "--authorization",
            "e1",
            "--expected",
            "new",
            data=task,
        )
        from hashlib import sha256

        self.assertEqual(run("review", "--delta")["tasks"], [])
        from datetime import datetime, timedelta, timezone
        deadline = (datetime.now(timezone.utc) + timedelta(hours=12)).isoformat(timespec="seconds")
        update = ("put", "tasks/t.md", "--expected", sha256(task.encode()).hexdigest())
        revised = task.replace(
            "state: doing", f'state: doing\nx-pw-due: "{deadline}"'
        )
        run(*update, data=revised, code=2)
        evidence = (
            fact(changed)
            .split("sources:\n")[1]
            .split("---")[0]
            .replace("id: e1", "id: e2")
        )
        revised = revised.replace(
            "sources:\n", "x-pw-progress-source: e2\nsources:\n" + evidence
        )
        run(*update, data=revised + "\n改期。[^e2]\n[^e2]: 测试文件\n")
        run("apply-batch", changed["id"], "tasks/t.md", "e2")
        self.assertEqual(run("review")["tasks"][0]["due"], deadline)
        self.assertEqual(run("review", "--delta")["tasks"][0]["urgency"], "48小时内")
        self.call(self.helper, "set", "sync", "off")
        self.assertFalse(run("review")["scopes"])
        self.call(self.helper, "set", "review", "off")
        run("review", code=2)

    def test_incomplete(self):
        with patch.object(
            channels,
            "lark",
            side_effect=[
                {"identities": {"user": {"openId": "ou_1"}}},
                {
                    "identity": "user",
                    "data": {
                        "messages": [{"thread_has_more": True}],
                        "has_more": False,
                    },
                },
            ],
        ):
            with self.assertRaises(ValueError):
                channels.feishu(dict(account="ou_1", scope="oc_1"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
