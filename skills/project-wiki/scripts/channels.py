"""Read-only adapters. Store only object identifiers and revision digests."""

from core import HOME, js, digest, require, Path, json
import subprocess, sys, re
from urllib.parse import urlsplit, urlencode, quote


def lark(auth, args):
    cmd = [auth["cli"], *args]
    if auth.get("profile"):
        cmd.extend(["--profile", auth["profile"]])
    res = subprocess.run(cmd, capture_output=True, timeout=60)
    require(res.returncode == 0, "飞书授权或范围不可用，请核实用户身份及读取权限")
    raw = json.loads(res.stdout)
    require(raw.get("ok", True) is True, "飞书调用未成功")
    return raw


def check_user(auth):
    raw = lark(auth, ["auth", "status", "--json", "--verify"])
    status = raw.get("data", raw)
    user = status.get("identities", {}).get("user", {})
    require(
        user.get("openId") == auth["account"] and status.get("verified") is not False,
        "飞书账号不符或未验证",
    )


def drive_inventory(auth, sample=None):
    """One explicit Drive folder. A shortcut never authorizes its target."""
    check_user(auth)
    folder = auth["scope"]
    require(folder.strip(), "不允许默认云盘根目录")
    params = {"folder_token": folder, "page_size": 200}
    data, seen = {}, set()
    for _ in range(200):
        env = lark(
            auth,
            [
                "drive",
                "files",
                "list",
                "--params",
                js(params),
                "--as",
                "user",
                "--format",
                "json",
            ],
        )
        require(env.get("identity") == "user", "只接受用户身份")
        page = env["data"]
        for item in page["files"]:
            require(item.get("parent_token", folder) == folder, "云盘目录不符")
            if item["type"] in ("folder", "shortcut"):
                continue
            require(item["token"] and item.get("modified_time"), "缺失文档版本")
            data[item["token"]] = digest(
                js([item["type"], item["name"], item["modified_time"]]).encode()
            )
        if sample in data or page["has_more"] is False:
            return data
        token = page["next_page_token"]
        require(token and token not in seen, "云盘分页未完成")
        seen.add(token)
        params["page_token"] = token
    raise ValueError("云盘分页超过上限")


def feishu(auth, sample=None):
    check_user(auth)
    base = [
        "im",
        "+chat-messages-list",
        "--chat-id",
        auth["scope"],
        "--as",
        "user",
        "--format",
        "json",
        "--order",
        "desc",
        "--page-size",
        "50",
        "--no-reactions",
    ]
    seen = set()
    cursor = []
    data = {}

    def add(row):
        require(row.get("chat_id", auth["scope"]) == auth["scope"], "消息归属不符")
        require(
            not row.get("thread_has_more") and not row.get("thread_replies_error"),
            "话题未完整读取，暂不推进进度",
        )
        data[row["message_id"]] = digest(
            js(
                [
                    row.get(f)
                    for f in (
                        "content",
                        "create_time",
                        "update_time",
                        "deleted",
                        "msg_type",
                    )
                ]
            ).encode()
        )
        for item in row.get("thread_replies", []):
            add(item)

    for _ in range(200):
        env = lark(auth, base + cursor)
        require(env.get("identity") == "user", "只接受用户身份")
        page = env["data"]
        for row in page["messages"]:
            add(row)
        if sample in data or page["has_more"] is False:
            return data
        token = page["page_token"]
        require(token and token not in seen, "飞书分页未完成")
        seen.add(token)
        cursor = ["--page-token", token]
    raise ValueError("会话超过单轮读取上限，缩小范围后重试")


CLOUD = {
    "cn": ("login.chinacloudapi.cn", "microsoftgraph.chinacloudapi.cn"),
    "global": ("login.microsoftonline.com", "graph.microsoft.com"),
}


def graph(auth, interactive=False):
    import msal, requests
    from msal_extensions import PersistedTokenCache, build_encrypted_persistence

    identity, domain = CLOUD[auth["cloud"]]
    require(
        re.fullmatch(r"[A-Za-z0-9.-]+", auth["tenant"])
        and re.fullmatch(r"[A-Fa-f0-9-]{36}", auth["client"]),
        "租户或应用 ID 格式有误",
    )
    endpoint = "https://" + domain
    name = digest(
        js([identity, auth["tenant"], auth["client"], auth["account"]]).encode()
    )
    HOME.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = PersistedTokenCache(
        build_encrypted_persistence(str(HOME / ("msal-" + name)))
    )
    app = msal.PublicClientApplication(
        auth["client"],
        authority="https://" + identity + "/" + auth["tenant"],
        token_cache=cache,
        instance_discovery=False,
    )
    scopes = [endpoint + "/User.Read", endpoint + "/Mail.ReadBasic"]
    accounts = app.get_accounts(username=auth["account"])
    result = (
        app.acquire_token_silent(scopes, account=accounts[0])
        if len(accounts) == 1
        else None
    )
    if interactive and not (result and result.get("access_token")):
        result = app.acquire_token_interactive(
            scopes=scopes, login_hint=auth["account"], timeout=240
        )
    require(result and result.get("access_token"), "需要交互登录或管理员批准只读权限")

    def get(url):
        parsed = urlsplit(url)
        require(
            parsed.scheme == "https"
            and parsed.netloc == domain
            and parsed.path.startswith("/v1.0/me"),
            "分页链接超出范围",
        )
        r = requests.get(
            url,
            headers={
                "Authorization": "Bearer " + result["access_token"],
                "Prefer": 'IdType="ImmutableId"',
            },
            timeout=30,
            allow_redirects=False,
        )
        require(r.status_code == 200, "Graph 读取失败 HTTP " + str(r.status_code))
        return r.json()

    me = get(endpoint + "/v1.0/me?$select=userPrincipalName,mail")
    require(
        (me.get("userPrincipalName") or "").lower() == auth["account"].lower(),
        "工作账号 UPN 不匹配",
    )
    return graph_inventory(
        endpoint, get, auth["scope"], folder=auth["kind"] == "outlook-folder"
    )


def graph_inventory(endpoint, get, scope, *, folder=False):
    require(scope.strip(), "请选择单个邮件会话")
    params = {
        "$filter": "conversationId eq '" + scope.replace("'", "''") + "'",
        "$select": "id,internetMessageId,conversationId,lastModifiedDateTime,receivedDateTime",
        "$top": "50",
    }
    path = "/v1.0/me/messages"
    if folder:
        require(scope not in (".", ".."), "无效文件夹")
        path = "/v1.0/me/mailFolders/" + quote(scope, safe="") + "/messages"
        del params["$filter"]
        params["$select"] += ",parentFolderId"
    url = endpoint + path + "?" + urlencode(params)
    data = {}
    seen = set()
    for _ in range(200):
        require(url not in seen, "Graph 分页重复")
        seen.add(url)
        page = get(url)
        for row in page["value"]:
            require(
                row["parentFolderId" if folder else "conversationId"] == scope,
                "邮箱返回了非指定范围",
            )
            key = row.get("internetMessageId") or row["id"]
            data[key] = digest(js([row["id"], row["lastModifiedDateTime"]]).encode())
        url = page.get("@odata.nextLink")
        if not url:
            return data
    raise ValueError("邮件分页超过上限")


def inventory(auth, interactive=False, sample=None):
    if auth["kind"] == "feishu-folder":
        return drive_inventory(auth, sample)
    if auth["kind"] == "feishu":
        return feishu(auth, sample)
    require(auth["kind"] in ("outlook", "outlook-folder"), "未知渠道")
    exe = HOME / "graph-env/bin/python"
    require(exe.exists(), "需先安装独立 Microsoft 登录环境")
    p = subprocess.run(
        [str(exe), "-B", str(Path(__file__).resolve())],
        input=js([auth, interactive]),
        capture_output=True,
        text=True,
        timeout=330,
    )
    require(not p.returncode, "Graph 读取失败，请核实依赖、云环境、租户、账号及授权")
    return json.loads(p.stdout)


def probe(auth, sample, interactive=False):
    data = inventory(auth, interactive, sample)
    require(sample in data, "未读到指定样本，请核对原始消息 ID 和查询范围")


if __name__ == "__main__":
    try:
        params, interactive = json.load(sys.stdin)
        print(js(graph(params, interactive)))
    except Exception:
        sys.exit(2)
