"""A single per-user LaunchAgent. The poller skips unregistered/disabled projects."""

from pathlib import Path
import os, sys, plistlib, subprocess, shutil
from core import HOME, require, atomic, fp

LABEL = "local.ai-native-workspace.sync"


def definition():
    anchor = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    worker = anchor / "skills/project-wiki/scripts/pw.py"
    expected = Path(__file__).resolve().with_name("pw.py")
    require(
        worker.resolve() == expected and worker.is_file(), "请先安装 Project Wiki并核对来源"
    )
    paths = [
        "/usr/bin",
        "/bin",
        "/usr/sbin",
        "/sbin",
        "/opt/homebrew/bin",
        "/usr/local/bin",
    ]
    if shutil.which("node"):
        paths.insert(0, str(Path(shutil.which("node")).parent))
    return dict(
        Label=LABEL,
        ProgramArguments=[sys.executable, "-B", str(worker), "sync-all"],
        RunAtLoad=True,
        StartInterval=300,
        ProcessType="Background",
        WorkingDirectory=str(HOME),
        EnvironmentVariables={"PATH": ":".join(paths), "PW_HOME": str(HOME)},
        StandardOutPath=str(HOME / "sync-summary.log"),
        StandardErrorPath=str(HOME / "sync-errors.log"),
    )


def matches(agent, spec):
    current = plistlib.loads(agent.read_bytes())
    if current == spec:
        return True
    # An old LaunchAgent may use the compatibility link. Accept only this
    # path substitution, with the same resolved worker and identical options.
    args = list(spec["ProgramArguments"])
    worker = Path(args[2])
    for name in ("ai-native-workspace", "knowledge-maintenance"):
        legacy = worker.parents[2] / name / "scripts/pw.py"
        if legacy.is_file() and legacy.resolve() == worker.resolve():
            args[2] = str(legacy)
            if current == dict(spec, ProgramArguments=args):
                return True
    return False


def manage(action):
    spec = definition()
    if action == "plan":
        return spec
    require(sys.platform == "darwin", "此后台入口仅支持 macOS")
    domain = "gui/" + str(os.getuid())
    agent = Path.home() / "Library/LaunchAgents" / (LABEL + ".plist")

    def ctl(*args):
        return subprocess.run(
            ["/bin/launchctl", *args], capture_output=True, timeout=30
        )

    def loaded():
        return ctl("print", domain + "/" + LABEL).returncode == 0

    if action == "status":
        return {
            "loaded": loaded(),
            "matches": agent.is_file() and matches(agent, spec),
        }
    require(
        HOME == Path.home() / ".local/share/knowledge-maintenance",
        "非正式运行目录，禁止注册系统任务",
    )
    require(not agent.is_symlink(), "拒绝改写外部链接")
    if agent.exists():
        require(
            matches(agent, spec), "现有服务配置不同，请先比较版本"
        )
    elif loaded():
        raise ValueError("已有同名服务，请先核实")
    if action == "remove":
        if loaded():
            require(ctl("bootout", domain + "/" + LABEL).returncode == 0, "停止失败")
        require(not loaded(), "服务仍在运行")
        agent.unlink(missing_ok=True)
        return {"loaded": False}
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    agent.parent.mkdir(parents=True, exist_ok=True)
    if not agent.exists():
        atomic(agent, plistlib.dumps(spec).decode(), "new")
    if not loaded():
        require(
            ctl("bootstrap", domain, str(agent)).returncode == 0,
            "加载失败，检查登录会话和系统权限",
        )
    require(loaded(), "后台服务尚未加载")
    return {"loaded": True, "verify": "请在下一次轮询后核对项目来源进度和错误状态"}
