"""Link the workspace skill into Codex without copying project data."""

import argparse, os, tempfile
from pathlib import Path

BASE = Path(__file__).resolve().parent
NAME = "project-wiki"
LEGACY = ("ai-native-workspace", "knowledge-maintenance")


def install(home, replace):
    folder = home / "skills"
    src = BASE / "skills" / NAME
    for item in ("SKILL.md", "references/setup.md", "references/maintenance.md",
                 "scripts/setup_workspace.py", "scripts/pw.py"):
        if not (src / item).is_file():
            raise ValueError("技能包不完整 " + item)

    # Upgrade only links from the same distribution. A clean install has one name.
    names = [NAME]
    known = {src, *(src.with_name(name) for name in LEGACY)}
    for name in LEGACY:
        old = folder / name
        if not old.is_symlink() and not old.exists():
            continue
        origin = old.resolve()
        if not old.is_symlink():
            raise ValueError("请先核实独立的旧安装，未改动 " + str(old))
        if origin not in known:
            manifest = origin / "SKILL.md"
            if not (replace and origin.name in (*LEGACY, NAME)
                    and manifest.is_file() and ("name: " + origin.name) in manifest.read_text().splitlines()
                    and (origin / "scripts/pw.py").is_file()):
                raise ValueError("请核实旧链接来源后再使用 --backup-existing " + str(old))
        names.append(name)
    targets = []
    for name in names:
        dst = folder / name
        if dst.resolve() == src:
            continue
        if name == NAME and (dst.exists() or dst.is_symlink()) and not replace:
            raise ValueError("已有不同安装，请核实后再使用 --backup-existing " + str(dst))
        targets.append((src, dst))
    if not targets:
        print("已指向当前源仓库")
        return
    folder.mkdir(parents=True, exist_ok=True)
    backup = None
    completed = []
    try:
        with tempfile.TemporaryDirectory(dir=folder) as temp:
            for src, dst in targets:
                link = Path(temp) / dst.name
                link.symlink_to(src, target_is_directory=True)
                if not (link / "SKILL.md").samefile(src / "SKILL.md"):
                    raise ValueError("入口校验失败")
                old = None
                if dst.exists() or dst.is_symlink():
                    if not backup:
                        backup = Path(
                            tempfile.mkdtemp(
                                prefix="workspace-skills-backup-", dir=home
                            )
                        )
                        print("旧入口备份", backup)
                    old = backup / dst.name
                    dst.rename(old)
                completed.append((dst, old))
                link.rename(dst)
                print(dst, "->", src)
    except BaseException:
        for dst, old in reversed(completed):
            if dst.is_symlink():
                dst.unlink()
            if old:
                old.rename(dst)
        raise


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--backup-existing", action="store_true")
    args = parser.parse_args()
    install(
        Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
        .expanduser()
        .resolve(),
        args.backup_existing,
    )
