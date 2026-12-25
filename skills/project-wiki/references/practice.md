# 日常跟进与验收

以下命令沿用维护手册的 `pw` 简写。示意中的人名、事项和来源均替换为真实依据。所有详情页都按[逐条引证与写回](operations.md)维护。前台只读时只展示发现，不排队、不写回。单项目后台复核只能使用[固定入口和范围](review.md#定时任务)，仅 safe 模式可以排候选，不允许创建任务或读写通用偏好。

## 承诺跟进

普通会话先看 opening.review_needed，涉及承诺、期限或整体跟进时用 `review` 展开 followup_leads。它从带引证的现行段落和有效事实中提取线索。按页、来源和片段复查最新进展、责任、本人划定的跟进范围和已有任务。未核对的线索不能直接排队。读原件时仍要查正文和最新回复，尤其是同一段含多个动作、否定或改期的情况。

1. 阅读获准消息、邮件、会议、本人输入时，主动查谁答应谁、交什么、何时、怎样算完成。查到线程末尾和后续改期、撤回、交付或接受证据。长文本可将已获准的相关片段通过标准输入交给 `pw scan`。它只返回中英文线索、行号和片段，不存原文、不判定责任。无命中也要读原件。抄送、转发、假设、会议提议不直接算交办。用户直接指定新增任务时按已有 put 规则处理，无需再问一遍。
2. 按项目内事项、轮次、交付动作匹配已有任务和 Q。已登记的直接核实进展。新发现且尚需跟踪的写到原私人 Topic、Decision 或 Reference 页的 `x-pw-commitments`。本人承诺用 self，内部明确交办用 assigned，尚未分配的客户请求用 request，等对方履约用 waiting。owner 是承诺或执行方，未落实的请求写「待确认」。本人承诺需本人原话。区分本人承诺与本人授权建任务。
3. `pw review` 预览 commitments、gaps 和 errors。核实原件后用 `pw review --queue --commitments-only` 合并，再读 `pw questions`。完整 `review --queue` 还会排学习建议。变更沿用 item、round、key 和同一 Q，正文保留旧依据，替换该键的现状和 source_id。重复转发沿用原表述，只补引证。跨页有冲突先核实，不按读取时间选择。已忽略、暂缓未到期或已关闭的同版不重复提出。简报提示待入队、冲突或依据变化时先复核，不按旧 Q 提醒。未到期的普通事项随相关工作一起展示。
4. 只把仍有效的 Q 给本人，列出编号、责任方、交付、期限、依据和不处理的影响。允许按编号一次确认多项，逐项核对答复。暂缓、忽略按[待确认项](operations.md#待确认项)办理。本人只澄清事实时更新候选，不当作同意跟进。未获确认不得转正。
5. 确认后前台按下方转正。后续撤回或履约要有独立的新来源 ID，用 withdrawn 或 fulfilled 替代候选，前台复核排队时会关闭对应未转正 Q。历史已失效的只保留 historical 或正文。若有冲突、删除、缺原件、已建任务或未关闭旧 Q，先查 `questions` 和最新依据再处理。任务本身的完成与取消另按[任务进展](review.md#任务进展)，不能靠关闭 Q 结项。

```yaml
x-pw-commitments:
  - {item: "<事项>", round: "<轮次>", key: cost, kind: waiting, title: "<交付动作>", owner: "<对方>", when: "下周", state: candidate, source_id: s1}
```

明确期限用带引号的 due 取代 when。模糊期限保留原话及消息时间，不推断某个时刻。收件人或发件人不自动成为负责人。对方承诺的期限与本人计划催办时间分开。

转正命令为 `pw put tasks/<文件>.md --expected new --authorization u1 --question Q-编号 --revision 版本`，从标准输入提供完整 Task。本人本轮引证 u1 的 author 为 human:owner，x-pw-kind 为 session，附 `x-pw-confirm: "Q-编号@版本"`。正文引用本人确认及原承诺依据。使用 stable、private，title、x-pw-scope.item、x-pw-scope.round、x-pw-owner 和 x-pw-due 与候选一致，未分配请求由本人明确责任方。等待他人用 awaiting_other，其他用 open。注明 x-pw-next、x-pw-done-when 及必要的 x-pw-required-event。执行后回读任务、索引与 Q。若写入中断先查文件，已成功落盘则核实后补关 Q，不重复建任务。批准跟踪不授权外发。

## 期限

`review` 的 milestones 展开各项未结节点。老任务从带引证的时间、期限、下一步等行提取线索。verified 为 false 时，review_date 仅供安排复核，缺年份时按记录时间附近的日期排序。时间冲突要分别保留。核实后用 put 在原 Task 页一次写全节点，保留旧引证。示例中的时间和脚注须换成真实依据。

```yaml
x-pw-milestones:
  - {id: check, kind: internal, state: open, due: "2030-03-02", label: 内部核对, source_id: s1}
  - {id: response, kind: request, state: done, due: "2030-03-01", label: 答复请求, source_id: s2, result_source: s3}
```

kind 可选 internal 内部安排、request 对方要求、commitment 明确承诺、waiting 等对方、estimate 估计。结束节点用 done、cancelled 或 superseded，须提供独立的结果来源。节点结束不代表整项结案。启用非空节点表后，由最早的非估计 open 节点取代 x-pw-due 计算提醒，全部结束则无期限。迁入时核对旧单期限，防止遗漏。

项目配置 `.workspace/sources.yaml` 的 timezone 用 IANA 名称，缺省 Asia/Shanghai。按原文保留带偏移的时间戳，索引转到项目当地时间并注明时区。只给日期时用 YYYY-MM-DD，按项目当地自然日判定，今日到期与逾期分开，次日才算逾期。提前 48 小时按该日开始提示。精确期限按实际时刻比较，不接受无时区的时分。简报保留原始 due，按 timezone 解释。业务事实有效期继续沿用原有半开区间和 UTC 日期规则。新项目的周检和来源巡检都使用项目时区。旧共享自检仍按北京时间运行。

## 人员与术语

`--item` 同时查事项和职责，matched_via 表明命中方式。`--contacts` 下的 contact_candidates 来自人员页，contact_leads 来自私人知识页中有引证的表格。沿页、行号和脚注回到原件，核对组织、身份、角色、时效和本人更正，再用 put 维护 Person 页并回读索引。禁止直接使用候选地址发信。evidence_channels 只表示证据来源。

当前查询按 ranked 优先核对，允许重音、数字与单位间距和中文序数分词差异。现行引证中的中文名与括号内外文名可提供别名。related 是联系表域名对应的组织线索，核实后再查全名、核对简称并维护项目术语表。

在 `people/<稳定标识>.md` 用私人 Person 页维护有依据的工作信息。同名保留不同页面，可核实同一身份后再合并。角色与联系方式分别核实有效期。checked_at 填实际核实时间，首选渠道须有依据。工作手机号仅在确有必要且获准时记录。open_id 同时写 tenant。例示字段如下。

```yaml
x-pw-aliases: ["<英文名>"]
x-pw-organization: {company: "<组织>", department: "<部门>", position: "<职位>", source_id: s1}
x-pw-roles:
  - {scope: "<事项>", role: "<职责>", observed_at: "<仅该次时间>", source_id: s1}
x-pw-contacts:
  - {channel: email, value: "<已核实工作邮箱>", checked_at: "<核实时间>", preferred: true, source_id: s2}
  - {channel: open_id, value: "<标识>", tenant: "<租户>", checked_at: "<核实时间>", source_id: s3}
```

用 `pw people "姓名或别名" --org 组织 --role 职责 --item 事项`，各条件可选，角色与事项在同条分工内匹配。只有确需联系时加 `--contacts`。查看 recheck，单次观察不能当作长期授权，陈旧地址先复核。索引只显示渠道，身份不唯一先查组织和原始线程。到期联系方式不返回。用旧分工查历史时回到原页，不用旧地址直接发信。

首次有跨页术语时用 put 创建 `knowledge/glossary.md`，按普通私人 Reference 页写来源、正文解释和适用范围。不预建空页。示意如下。

```yaml
x-pw-terms:
  - {name: "<正式名称>", aliases: ["<简称>", "<另一语言名称>"], source_id: s1}
```

有时效限制时加 state、effective_from、effective_until。只将全项目内可互换的词列为别名，局部说法在相应主题解释。页面标题与 x-pw-aliases 也可组成同义组。`pw search 关键词 --locate` 按完整别名展开一层，expanded 列出扩展词。ambiguous 非空时不展开，结合事项和原件辨别。历史及指定时点查询按原词检索。命中结构化事项、轮次或人员字段时可能只有页路径，按页核实范围。

## 通用偏好

本轮要求优先于当前项目明确偏好，其次才是已允许继承的通用值。推断的做法仍按[偏好规则](review.md#知识缺口和重复做法)只在本项目建议，不能自动升级。仅前台明确要求共享时操作。所有开关默认为关，先用 `pw profile` 查看本项目状态、支持的 choices 和当前继承结果。允许语言、篇幅、结构、比较形式、语气、决策建议和提问方式七类预设值。未覆盖的需求留在项目内。

在私人 stable 项目背景里逐次引证本人对具体操作的要求，来源须是 session、human:owner，在该来源上写 x-pw-profile，其值为下表中的操作部分，正文用脚注引用。每条操作使用一个未用过的来源 ID。不能使用旧授权重放或代替用户批准。明确要求同时启用和设置时可引用同一轮中对应的两项指示。

| 本人要求 | 命令 | x-pw-profile |
| --- | --- | --- |
| 当前项目加入继承 | `pw profile enable --authorization u1` | `enable` |
| 参与共享的项目都先给结论 | `pw profile set order 结论优先 --authorization u2` | `set order 结论优先` |
| 所有参与项目取消此项 | `pw profile unset order --authorization u3` | `unset order` |
| 仅当前项目退出 | `pw profile disable --authorization u4` | `disable` |

本地共享文件为 `$PW_HOME/preferences.json`，默认位于 `~/.local/share/knowledge-maintenance/`，只写枚举键值。开关与授权回执在本项目状态库，绑定本地目录。关闭时不读共享文件。当前项目有效 Preference 的 x-pw-pattern 与通用键同名时屏蔽该键，查本地原页应用具体要求。读回 `brief.preferences`，遇 error 时先查项目规则。通用层不放联系人、项目事实、策略、权限、客户例子或对话正文。

## 认知验收

先让 Agent 根据实际资料独立回答认知清单、列出当前分工、未结任务及未处理候选，再运行 `pw assess` 取 revision 和核对范围。不能把返回清单直接照抄当作通过。检查 gaps，按实际原件核实遗漏、相互矛盾的说法和未识别的承诺。旧项目缺少结构化记录时从现行引证、有效分工和项目别名提取线索。extracted 为 true 表示暂列待核实，evidence 最多给出四条线索。没有依据的维度保留未知。先核对并在允许写入时将答案及原始来源合并进 project.md，再向本人补问关键缺口。

将 JSON 通过标准输入交给 `pw assess --check`。顶层提供 revision、answers、roles、open_tasks、candidate_reviews。answers 覆盖全部十维，按维度填 state、实际 answer 和项目背景中的 refs 列表。extracted 维度用 evidence 中去重后的 `页路径#来源ID`，只有 field 的用 `页路径#字段名`。临时定位符仅用于答题，不写入项目背景的 refs。未知、部分已知、待核实还要写 impact 和下一步查证方式。roles 为当前分工对象列表，每条含 page、scope、role、source_id。open_tasks 用任务相对路径，candidate_reviews 用候选的 identity@revision。资料发生变化时重读，不沿用旧版结果。仅在本人私密环境处理，不把策略正文放入共享材料。

matched 表示状态、引证及清单匹配且未检出关键事实矛盾。knowledge_complete 为 false 时仍有未解决项。按[真实任务验收](takeover.md#通用验收)再用 handoff 试做一件真实工作，检查目标与取舍、反例、是否误认决策人、是否漏掉对方承诺、是否按本轮及项目风格交付、未知是否明确。发现问题回到原件纠正并重测受影响内容。没有可用原件时列明无法验证的部分，不编造任务，不把未知项当作失败或成功。
