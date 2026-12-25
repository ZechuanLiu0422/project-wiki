# 对话中连接来源

基础版复用用户在当前对话可用的工具。先确认允许读取的项目、账号、会话或目录，以及是否可在后续对话复用。只核验选中的来源。凭据留在平台或系统钥匙串，不让用户粘贴密码、授权码、会话 cookie 或令牌。无需后台应用、静默登录、`setup bind`、`pw register` 或定时计划。

首次搭建和接手时先按[来源发现手册](discovery.md)推荐可查范围。下面是前台查阅方式，实际能力以当前环境为准。能搜索会话不代表能读取私聊、附件、会议录音和文档正文，分别核验。用户只需说清范围，具体定位由 Agent 完成。

## 邮件

1. 识别服务和账号。发现用户已有 Outlook 或 Gmail 连接器时，使用 get_profile 检查账号。分别用 search_messages 或 search_emails 用项目名、业务编号、相关人和标题在获准范围定位邮件，读取原件及会话，核对已知主题、发件人、日期、邮箱和样本。缺少授权时引导用户在应用中连接对应账号，回来后继续回读，禁止代为输入凭据。
2. 中国云与全球云分别验证，账号不符时停止该渠道。若当前平台只能用用户指定的网页入口，遵守其浏览器与交接规则。无权访问时可改用用户授权提供的 .eml 导出目录。工作邮箱是否可读只能通过已知样本判断。

## 飞书

- 先检查 `lark-cli --version`，缺少时按 [官方 CLI](https://github.com/larksuite/cli) 核实当前安装方式，获准后可用 `npm install -g @larksuite/cli`。优先读本机 lark-shared、lark-im 和相关命令 --help。查看 `lark-cli auth status --json --verify`。已有身份优先复用。首次配置且确实无应用时用 `lark-cli config init --new`，已有应用不重置。
- 用用户身份在指定范围读已知会话，缺权限时区分应用开通和用户授权。只申请实际需要的读取 scope。使用 `lark-cli auth login --scope "$SCOPE" --no-wait --json`。把官方 verification_url 原样展示，随后展示 `lark-cli auth qrcode "$URL" --output "auth.png"` 生成的二维码，操作在私有临时目录完成。等待用户完成后，Agent 使用本次 device_code 完成 auth login 并重新验证，不能将临时代码写入项目。若没有自动续期能力，明确提示。
- 获准按项目搜索时，用项目词独立搜索会话及消息、文档与云盘、会议及妙记。只有局部授权时限于指定对象。聊天用 openId、chat_id、message_id 追到原消息。文档、表格和妙记用相应工具核对版本、块或时间码。对指定文件夹先列出授权范围内的直属项，再读相关原件，不跟随未授权链接。

## 企业微信

1. 在获准范围内优先复用可读原件的连接器。命令行用 [WecomTeam/wecom-cli](https://github.com/WecomTeam/wecom-cli)。先查 `wecom-cli --version` 和 `wecom-cli auth show --help`。支持时用 `wecom-cli auth show --status`。缺少工具且用户要求安装时用 `npm install -g @wecom/cli`，首次授权用 `wecom-cli auth init`。已有身份不重置。按[命令参考](https://github.com/WecomTeam/wecom-cli/blob/main/docs/cli-reference.md)和当前帮助核实企业、授权人及样本。
2. **会议纪要。** 按[企微会议命令参考](https://github.com/WecomTeam/wecom-cli/blob/main/skills/wecomcli-meeting/references/meeting-list.md)和当前 `wecom-cli meeting list --help`、`wecom-cli meeting get --help` 核对参数。获准后按时间和主题定位，查创建与参加的会议，沿 next_cursor 翻页。用 `wecom-cli meeting get --json '{"meeting_ids":[{"meeting_id":"会议ID"}]}'` 核对详情，周期会议另带对应场次的 sub_meeting_id。核对 has_note_permission 和各条 notes 的 note_content、todo_content。区分无权限、尚无纪要和已有正文。会议详情或待办不能代替纪要，转写须另有授权。
3. **聊天单独验证。** 机器人近期会话或推送能力不代表可以读员工聊天历史。仅通过有权使用的会话存档查询服务、可检索的已登录客户端或用户授权的导出材料核对。区分员工群、客户群和指定私聊。检查一条已知消息及可见时间范围，缺失的历史保留缺口。禁用客户端私有数据库，不发送测试消息。

## Microsoft Teams

1. 优先使用已获准的连接器。命令行可用 [Microsoft Graph PowerShell](https://learn.microsoft.com/en-us/powershell/microsoftgraph/authentication-commands)。`setup doctor` 只检查 PATH 中的 wecom-cli 和 pwsh。在 PowerShell 用 `Get-Module -ListAvailable Microsoft.Graph.Authentication,Microsoft.Graph.Teams`、`Get-MgContext` 检查模块、账号、租户、云环境和权限。已有 Outlook 权限不能证明 Teams 可读。核对实际 Teams 组织，全球云用 Global，世纪互联用 China，来宾账号另核对目标租户。
2. 仅在用户要求连接、确认目标和实际所需范围后，用 `Connect-MgGraph -Environment $cloud -TenantId $tenantId -Scopes $scopes` 完成委托登录。读聊天用 `Chat.Read`，读频道主帖与回复用 `ChannelMessage.Read.All`。无权时说明具体接口和审批缺口，不自行扩大权限。用已知会话和消息验证，不能用空列表证明已查完。
3. 用现有链接或获准的目录查询定位 ID。以下是授权覆盖指定会话或频道全部历史时的示例。范围更窄时先限制查询范围，不可直接全量拉取。使用 REST 时跟到每个集合的 `@odata.nextLink` 结束，检查中途失败、编辑和撤回。分开核对[聊天](https://learn.microsoft.com/en-us/graph/api/chat-list-messages?view=graph-rest-1.0)、[频道主帖](https://learn.microsoft.com/en-us/graph/api/channel-list-messages?view=graph-rest-1.0)和[逐帖回复](https://learn.microsoft.com/en-us/graph/api/chatmessage-list-replies?view=graph-rest-1.0)。

```powershell
# 对获准的聊天执行
Get-MgChatMessage -ChatId $chatId -All -ErrorAction Stop

# 对获准的频道执行，逐帖核对回复
$posts = Get-MgTeamChannelMessage -TeamId $teamId -ChannelId $channelId -All -ErrorAction Stop
foreach ($post in $posts) {
    $post
    Get-MgTeamChannelMessageReply -TeamId $teamId -ChannelId $channelId -ChatMessageId $post.Id -All -ErrorAction Stop
}
```

**会议纪要。** 优先定位会议聊天中发布的纪要和对应场次的[会议笔记](https://support.microsoft.com/zh-cn/teams/meetings/take-meeting-notes-in-microsoft-teams)，按授权打开关联 Loop 笔记或指定文档，记录会议日期、版本、作者和段落。只有消息或链接时标明正文未核实。区分人工纪要与 AI 生成的回顾。全球云有相应许可、授权和数据时可用 [Meeting AI Insights](https://learn.microsoft.com/en-us/microsoftteams/platform/graph-api/meeting-transcripts/meeting-insights) 核对 meetingNotes 和 actionItems，聊天读取权限不包含该能力。[世纪互联中国云](https://learn.microsoft.com/en-us/graph/teamwork-national-cloud-differences) 不支持上述 AI 纪要和会议转写的 Graph 查询接口，优先核查可见笔记、聊天原文或导出件。不能由 API 不支持推断没有纪要。

无可用 API 时可在授权范围使用已登录客户端或导出材料。两平台均为对话按需查阅，未新增后台 bind 类型。

## 钉钉、微信与其他协作平台

- 钉钉优先检查当前可用的钉钉技能、连接器或 CLI。按本机实际能力分别搜索消息和会话、文档与云盘、会议与纪要。核对组织与账号后，按消息、文件、会议标识追到原件。机器人可见的群消息不能代表用户私聊。
- 微信核验个人账号。在有权使用的连接器或已登录客户端中，按获准群、联系人与项目关键词定位消息，核对引用链、发言时间、转发来源和附件。客户端搜索、企业通讯录和群机器人权限各不相同。无可用读取入口时说明具体缺口，优先利用已获准的转发材料、截图、文件或聊天导出，不读取客户端私有数据库。
- Slack、共享盘及其他系统按相同原则处理。会议邀请、转写、录音、纪要分开查。遵守用户指定的工具和浏览器交接要求。仅为查阅不发送消息、不加入群、不申请外部共享、不发起通知。能直接搜索时不要求用户提供内部 ID。

## 本地与离线文件

直接读本人指定的文件或项目目录，核对已知样本。记录必要的原始获取途径、指纹和页码或单元格。不要扩大到上级目录、软链接目标或其他项目。

## 保留可复用的范围

用户允许后续对话复用且样本核实成功时，按[写回说明](operations.md)用 `pw put project.md` 更新私人项目背景的「对话中可查的来源」。记录渠道、账号、范围、必要的会话或目录定位、排除项、核验时间和本人授权依据。已有项目沿用原有明确授权记录，缺少小节时按需补入。只读或仅本次查阅时不新增可复用范围。收窄或撤销时立即按最新指示执行，保留旧事实的历史依据。

下一次项目工作按[对话复核](review.md)查证。登录成功、历史引文和其他项目的授权均不能扩大范围。对话查源与本地定期自检独立。只有用户明确选择后台查新或定时复核时，才继续配置[可选后台](background.md#绑定后台查新来源)。
