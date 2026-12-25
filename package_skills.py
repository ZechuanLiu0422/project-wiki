"""Build a local distribution from the public skill sources only."""

from pathlib import Path
import zipfile

ROOT = Path(__file__).resolve().parent
TARGET = ROOT / "dist/project-wiki.zip"
MODULES = {
    "project-wiki": (
        (
            "service", "setup_workspace", "source_guide", "test_setup",
            "assessment",
            "benchmark", "scope_plan",
            "commitments",
            "directory", "discovery",
            "language",
            "insights",
            "factcheck",
            "preferences",
            "audit",
            "briefing",
            "catalog",
            "channels",
            "changes",
            "quality",
            "core",
            "deliverables",
            "intake",
            "intake_review",
            "layout",
            "lifecycle",
            "local_git",
            "search",
            "source_index",
            "storage",
            "outputs",
            "pw",
            "project_skills",
            "skill_flow",
            "readiness",
            "rehearsal",
            "review",
            "takeover",
            "upgrade",
            "vault",
            "test_local",
        ),
        ("setup", "maintenance", "background", "connect", "discovery", "patrol", "coverage",
         "deliverables", "operations", "practice", "review", "skills", "sources", "takeover"),
    ),
}


def files():
    yield from (ROOT / n for n in ("README.md", "install.py", "package_skills.py"))
    for name, (scripts, references) in MODULES.items():
        folder = ROOT / "skills" / name
        yield folder / "SKILL.md"
        yield folder / "agents/openai.yaml"
        yield from (folder / "scripts" / (s + ".py") for s in scripts)
        yield from (folder / "references" / (s + ".md") for s in references)
    assets = ROOT / "skills/project-wiki/assets"
    yield assets / "sources.yaml"
    for version in ("1.9", "1.31", "1.32", "1.33"):
        for name in ("agents.txt", "readme.txt"):
            yield assets / "legacy" / version / name
    for n in (
        "project-agents.txt",
        "AGENTS.md",
        "README.md",
        "knowledge/index.md",
        "knowledge/project.md",
        "knowledge/people/index.md",
        "knowledge/tasks/index.md",
        "knowledge/sources/index.md",
        "knowledge/skills/index.md",
    ):
        yield assets / "workspace" / n
    vendor = ROOT / "skills/project-wiki/scripts/vendor"
    yield vendor / "LICENSE.ruamel.yaml"
    yield from sorted((vendor / "ruamel/yaml").rglob("*.py"))
    yield vendor / "ruamel/yaml/py.typed"


if __name__ == "__main__":
    TARGET.parent.mkdir(exist_ok=True)
    if TARGET.parent.is_symlink() or TARGET.is_symlink():
        raise ValueError("输出目录不可为软链接")
    with zipfile.ZipFile(TARGET, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for f in files():
            if f.resolve() != f or not f.is_file():
                raise ValueError(str(f))
            z.write(f, "project-wiki/" + f.relative_to(ROOT).as_posix())
    print(TARGET)
