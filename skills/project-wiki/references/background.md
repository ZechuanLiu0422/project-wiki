# 定期自检与可选后台

以下命令在目标项目运行。setup 代表 `python3 -B "$S/scripts/setup_workspace.py"`，pw 代表 `python3 -B "$S/scripts/pw.py"`。新项目默认只配置每周一次的本地全检。后台查新和单项目定时复核各自独立，只有用户明确要求时才继续相应章节。

## 单项目来源巡检

需要主动找新增入口和历史遗漏时，按[配置自动巡检](patrol.md#配置自动巡检)单独开启。它可在获准类型中发现之前未登记的会话、文档、会议等，不依赖 seed_sources，不要求先开同步。每个项目使用独立计划。已获持续读取和写回授权的范围用[自动接入](patrol.md#自动接入)，先运行巡检，再由单项目增量复核写回。下文的固定范围查新适合已知会话和文件夹。

## 本地自检

新布局按 agent/ 的实际路径和目录身份登记，复核工作目录与登记一致。核验母目录 AGENTS.md 和子目录配置匹配。自检仅在工作区内维护，允许核对已登记母目录原件的变更，不搬动、整理或复制原件。旧布局保留原登记。

1. 新项目 `setup init --apply` 先做本地只读检查，通过后默认以 safe 模式登记。核对 `preview.errors` 为空，`pw status` 的 registered、target 和 maintenance.enabled 均为 true。仅在明确加入的旧项目或修复中断登记时，先 `pw check --full --report`，再 `setup set maintenance on --mode safe`。仅报告用 report_only，不推进正式时点。尊重已暂停、已退出和 `--no-maintenance` 的选择。
2. 若 `maintenance.cadence` 是 weekly，运行 `pw check --schedule`，读取固定的项目编号、cwd、rrule、timezone 和 prompt。核对 Scheduled 中的同项目任务，复用兼容计划，无计划时用 Codex 自动化工具创建「项目知识库自检 · 项目编号」。只用返回的工作目录和提示词，按项目时区每周一 11:00 全检。核对设备时区换算。暂停或冲突时不自行恢复或重复创建。
3. 外部来源巡检单独授权和排期。每天 11:00 发现新增来源，周一同时回查历史遗漏。两个计划独立执行。未授权外查、来源受阻或巡检已暂停，都不影响本地周检。自检不外查，不开同步，不复核业务结论，不批准或运行项目技能。
4. 从 Scheduled 回读实际状态、工作目录、频率和下一次运行。在本项目试跑 `pw check --automatic --due --project <ID>`，回读 status 和 history。本周已完成返回 covered，未完成的检查可重试。登记、试跑、已排期和首次计划执行分别报告。命令只生成参数，不创建任务。
5. 新项目无法排期时用 `setup set maintenance off` 撤销本次加入，报告阻塞并保留手动检查。暂停时只关闭本项目开关和对应计划。归档前分别停止查新、巡检、自检和业务复核。

旧项目没有 weekly 标记时沿用已有共享计划 `pw dispatch --due`，按原周期执行，试跑仅用本项目 `pw check --automatic --due`。不改变已有项目、计划、暂停状态或范围。共享摘要仅列编号、检查类型、状态、待确认数量和故障类别。

## 绑定后台查新来源

先按[接入手册](connect.md)核实账号和样本，另行确认允许定时读取的范围。仅绑定项目专用的会话或目录。Gmail 仅支持对话按需读取或本地导入。开查新前逐项核对 `seed_sources`，不会从项目背景自动导入。后台查新失败时保留已获准的对话读取途径。

### Outlook 后台只读

确认组织允许的桌面公共客户端应用 ID、租户 ID、工作账号 UPN、云环境和目标会话。先从已有授权工具获取指定邮件的 conversationId 和 internetMessageId，保留后者的尖括号。未开放桌面登录或管理员不同意时保留已验证的按需途径。不要绕过组织审批。

使用带 OpenSSL 的 Python 3.10+ 为 Microsoft 客户端建本机私有环境。已存在时复用并检查依赖。安装范围限本机。

```bash
V="$HOME/.local/share/knowledge-maintenance/graph-env"
python3 -m venv "$V"
"$V/bin/python" -m pip install 'msal>=1.31,<2' 'msal-extensions>=1.2,<2'
python3 -B "$S/scripts/setup_workspace.py" bind outlook --alias customer --cloud cn --tenant "$TENANT" --client "$CLIENT_ID" --account "$UPN" --scope "$CONVERSATION" --sample "$MESSAGE_ID" --login
```

中国云用 cn，全球云用 global。首次交互登录由本人完成。使用 User.Read 与 Mail.ReadBasic 委托权限，后台只获得指定会话的标识和修改时间，不取正文。登录缓存使用加密存储，未提供明文回退。试读成功后去掉 --login，加入 --apply 重跑，验证静默读取后保存。若静默方式不通，不宣称可无人值守。使用 [Microsoft 云环境说明](https://learn.microsoft.com/en-us/graph/deployments)、[桌面登录说明](https://learn.microsoft.com/en-us/entra/msal/python/getting-started/acquiring-tokens) 和 [邮件读取说明](https://learn.microsoft.com/en-us/graph/api/user-list-messages?view=graph-rest-1.0) 复核平台要求。

### 飞书会话

仅经用户授权定时读取时，才对**整段指定会话**启用后台。用 `setup bind feishu --alias core --account "$OPEN_ID" --scope "$CHAT_ID" --sample "$MESSAGE_ID"`，多配置时加 --profile 并在每次调用保持一致。核对返回后加 --apply。后台只保留消息 ID 和版本摘要，话题分页不完整时保留上次进度。飞书文档、表格和妙记另用相应授权工具按需读取并定位块、版本和时间码。

### 本地文件

用 `setup bind files --alias input --directory "$ABSOLUTE_FOLDER" --sample "$RELATIVE_FILE"` 核对授权目录与已知样本，再加 --apply。指定独立于项目的输入目录，避免同时包含无关文件和其他项目。已放在本项目内的文件可直接按需引用。首次内容读取时记录原始获取途径、指纹与具体位置。不要把系统根目录或整个用户目录作为来源。

### 绑定变更

绑定前若已启用同步，记住原有范围，先用 setup set sync off 暂停本项目。确认新来源后再恢复并验证。更换账号、缩小范围时先暂停，移除配置中的旧别名并保留历史依据，核实本机绑定后改用新别名。运行资料保存在用户私有目录 ~/.local/share/knowledge-maintenance 与项目 .workspace 中，不随技能分发。

### 主动发现新邮件串与云文档

优先使用项目专用文件夹。限制在本人明确允许的单个文件夹直属项。不能用整个邮箱、混合项目的收件箱或云盘根目录。先预览，再附加 --apply 验证并绑定。其他项目的资料、新会话和文件里的外部链接不自动纳入。

- Outlook 使用 `setup bind outlook-folder --alias projectmail --cloud cn --tenant "$TENANT" --client "$CLIENT_ID" --account "$UPN" --scope "$FOLDER_ID" --sample "$MESSAGE_ID"`。按前文完成登录，使用 [Graph 邮件列表](https://learn.microsoft.com/en-us/graph/api/user-list-messages?view=graph-rest-1.0) 返回的真实文件夹 ID，核实 parentFolderId。新会话的首封邮件也会进入待查队列。此路径仍只查元数据。
- 飞书云盘使用 `setup bind feishu-folder --alias projectdocs --account "$OPEN_ID" --scope "$FOLDER_TOKEN" --sample "$FILE_TOKEN"`。按需添加 --profile。须以本人身份有权列取该文件夹。使用 drive files list 分页，比较直属文件的 token、名称、类型和修改时间，保存标识与摘要。跳过子文件夹和快捷方式。修改时间只用于发现线索，正文由相应工具重新读取。
- 绑定后按下节核对查新。若要 Agent 定时读取正文，另在项目复核中选定来源。新绑定不会自动进入已授权的复核范围。归属含糊、分页失败或列表异常为空时先核实，不能据此撤销任务。

## 本机查新

1. 确认授权的单独来源通过 bind 校验后，用 `setup set sync on` 和 `pw sync` 试读。用 `pw status` 对照预期的来源与进度，查看 `pw batches`。错误和待核实项要区分。没有已验证样本不得启用。故障时单独修复来源，不能丢弃已获得的证据。
2. macOS 运行 `setup service plan`，核实解释器、技能路径和本机账号。展示并使用 `setup service install` 安装或复用用户级 local.ai-native-workspace.sync。用 `setup service status` 核实 loaded 与 matches。若目标路径受系统权限限制，说明具体缺口，保留手动模式。Linux 仅手动运行，不声称已自动启动。
3. LaunchAgent 每 5 分钟检查到期项目，各项目默认每 30 分钟对账一次。执行 pw sync-all，只查已登记且启用的明确来源，按已授权范围枚举并比较版本。首次只绑定小范围，每个会话上限 200 页。不完整分页、身份变化或单渠道失败不推进该来源。运行后核对私有目录的 sync-summary.log 与项目 status。刚加载但无成功运行记录时写「已加载，尚未验证自动轮询」。
4. 查新服务仅发现变化。由前台 Agent 或已授权的单项目复核计划回到原件，核实后按维护手册写入。不把取得的 ID 当成已处理的业务结论。禁止将资料发往未授权的模型。
5. `setup set sync off` 只暂停本项目。`setup service remove` 会停止整台机器这一项共享服务，只有用户明确要求且其他项目不再需要时才使用。

## 单项目定时复核

每个选择开启的项目使用独立的 Codex 本地计划。该计划让 Codex Agent 阅读本项目知识和用户允许的原件并判断业务变化。它与 LaunchAgent 查新、共享结构自检分别授权。先说明会使用 Codex 模型和对应连接器，核对可读范围、频率和是否可写。禁止在共享调度会话中读取各项目正文。

1. 先在项目内运行 `pw review`。现有项目无需覆盖模板。用户同意后，运行 `setup set review on --mode report_only` 仅复核本地项目。若另授权查阅绑定原件，对每个允许的来源附加一次 `--source 别名`，须已绑定、验证并打开查新。每次设置均完整列出本次允许的范围。只提供别名，不复制账号凭据。
2. 用 `pw --review-project "$ID" review` 核对项目、模式、来源、读取进度和样本定位。用获准的前台工具验证能否读取实际内容。只有查新权限时仍是待查。用户同意自动更新后，以原有完整范围执行 `setup set review on --mode safe` 并重验。固定同步关闭不影响单独授权的巡检批次。两者都停用后只复核本地。
3. 按用户选择用 automation_update 创建或更新「项目复核 · 项目编号」，只选该项目绝对目录作为工作目录，默认每天一次，安排在查新之后。把下方提示中的项目编号替换成实际固定 ID。核对计划状态、时区、下次运行和工作目录。失败恢复原来复核设置，保留其他计划。首次实际运行核对任务记录和复核结果，safe 模式再看 status.last_review。分别报告已配置和已实际运行。
4. 暂停时用 `setup set review off` 并暂停对应计划。查新、本地自检保持原选择。归档前也要单独暂停来源巡检并关闭其他开关。源仓库、复制项目或未登记项目均不得替代已授权目标。

> 使用 $project-wiki 对本项目做一次定时复核。固定项目编号为 <ID>。先读技能 references/review.md。只在计划指定的项目目录执行 python3 -B "${CODEX_HOME:-$HOME/.codex}/skills/project-wiki/scripts/pw.py" --review-project "<ID>" review --delta。所有后续 pw 操作保留相同前缀。首步失败立即停止。先检查覆盖和故障。无待处理变化和临期事项时直接结束。按 mode 和 scopes 只核实本轮变化和临期事项，按需回查历史。仅在 safe 模式按手册写回和记录回执。无权限或未核实则保留线索。禁止跨项目、外发、审批或启用新任务、偏好、技能。只私密报告实质影响、急需确认的事项和故障。
