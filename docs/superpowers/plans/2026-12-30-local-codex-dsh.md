# 本机双向联调实施计划

目标是让指定原会话经本机 LA 完成成都只读查询与反问。使用 Python、现有托盘和 DSH 原端控制接口。

按 [已确认的本机设计](../specs/2026-12-30-local-codex-dsh-design.md) 在当前工作区直接执行。已有托盘继续监控，LA 命令只读校验它的清单，在当前提问存续期间提供带随机凭据的本机接口。DSH 的 Node 插件通过热加载挂到原宿主，只查询已加载对象。重启、改写会话文件和模拟按键均不在本次范围。

- [x] 核对 DSH 进程树和 la-center 项目记录。发现两条历史会话，需确认目标。
- [x] 已核对原会话的配对确认和 DSH Desktop 0.4.0-rc.2 的只查找接口。使用原端 followup 和 session/event，跳过会自动恢复的通用 prompt。
- [x] 在 tests/test_local_consultation.py 先覆盖错配、关闭、忙碌、重复投递、过期和撤权。运行 python -m unittest tests.test_local_consultation，确认失败。
- [x] 在 link/consult_cli.py、link/consult_runtime.py 和 link/local_consultation.py 实现 consult local 与 consult reply。原会话调用通过近期未结束的工具记录核验。反问用独立问题号，十分钟到期，不持久化问答正文。复跑并提交。
- [x] 在 tests/test_dsh_plugin.mjs 验证原会话、关闭、忙碌、交错消息及最终回复。先运行 node --test tests/test_dsh_plugin.mjs 确认失败，再在 link/dsh_plugin 中实现宿主插件，复跑并提交。
- [x] 将插件复制到本机固定目录，先备份桌面配置，再通过本地组合包热加载。若必须重启则停止，加载失败时回退本次变更。核对进程、清单和会话绑定。
- [x] 核对真实托盘工作目录与数据，保留监控清单。验证 DSH 的 hostname、python3 --version 回信，以及 Codex 返回 git rev-parse --short HEAD 后 DSH 的确认，逐项记录结果。

## 原会话验收

2026-12-30，DSH Desktop 通过本机组合包热加载插件，原宿主和 SSH 进程未变。原会话第 86 条记录收到问题 56a22998，第 89、90 条记录核实在远程工作区调用 bash 执行 hostname 及 python3 --version，输出符合成都主机身份且为 Python 3.12.3。第 93 条记录包含回信和反问。Codex 查询本工作区后回答反问 4fbf2857，第 100、101 条记录确认收到当时的短提交号 11367c0。两个编号均为前八位。收发完成后临时接口已关闭。

在已配对的 Codex 原会话中直接运行 `python -m link.cli consult local <DSH会话编号> --body "<问题>"`。出现 question 时保留该命令，在同一 Codex 任务中运行 `python -m link.cli consult reply <反问编号> --body "<答复>"`，再收取第一条命令的最终输出。编号使用完整值。用户无需操作桌面窗口。处于 waiting_confirmation 时停止，用户确认并在原端打开会话后才能重新发起。撤销监控或删除本机配对文件可停止后续转发，已交给原端的操作仍由原端管理。
