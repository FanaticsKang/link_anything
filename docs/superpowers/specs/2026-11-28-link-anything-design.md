# link_anything 设计文档

> 2026-11-28（重写稿）。状态：待用户批准。
> 取代《会话桥接方案.md》；zbridge（草稿区单机版）为已验证的原型，封存不再演进。本文档是 link_anything 唯一设计依据。

## 1. 意图与为什么

让分布在内网多台机器上的 ZCode 会话组成一个**可控的 agent 网络**：

- 每一个 zcode 对话就是一个 agent，只在 link_anything 注册；
- **agent 对网络知两件事**：自己与 link_anything 之间的通道是单向（只能发，或只能收）还是双向；通道那头能问的能力项——只有名字与说明，没有是谁。收件人是谁、自己连着谁、有哪些 agent、整张拓扑——一概不可见；
- **拓扑即管道**：操作者接线（单向或双向），agent 盲发消息，中心按出边分发。谁和谁通讯由接线决定，agent 无从也无需点名。

要解决的问题：agent 数量多、分散在多台机器上时，操作者要能在一张图上组织协作（包括流水线），而不是放任 agent 自由互联失控；agent 之间不需要认识，通路完全是中心给的。

为什么现在能做：单机原型 zbridge 已验证全部底层机制（hook 注入、Windows 文件锁、`SendToSession` 唤醒、ssh 通道），中心化模型是原型的自然收敛。

## 2. 目标、非目标、反目标

**目标（v1，两步交付）**

| 步骤 | 内容 |
|---|---|
| 第一步（本地） | 注册（带能力元数据）、有向接线、常驻路由服务、agent 端 client 与 hooks、操作者 CLI |
| 第二步（远端，仅 171docker） | ssh 同步、对端中转目录、一条命令部署、跨机注册与路由、空闲唤醒（本机与远端） |

**非目标（v1 不做）**

- 中心替 agent 判断该问谁（用模型或关键词比对能力描述）——盲发消息的裁决仍是查出边；提问由提问方点名能力项，见《2026-11-30-link-anything-on-demand-ask-design.md》；
- 自动转发（系统不搬运 agent 的对话产出；消息必须由 agent 显式 `send`，边只决定流向）；
- 盲发消息指定收件人（`send` 仍然没有 `--to`）；提问按能力项分发、答案只回给提问的人，见《2026-11-30-link-anything-on-demand-ask-design.md》；
- MCP 封装；网页界面里的发送与接线（只看的界面见《2026-11-29-link-anything-ui-design.md》）；
- 第二台 Windows 对端与共享目录（folder）通道——v1 远端只做 171docker，其余按需再加；
- 既无 ssh 又无共享目录的机器。

**反目标（做成了也算失败）**

- agent 能绕过中心直接互发，或探知拓扑（自身通道方向、通道那头能问的能力项除外），组织权旁落；
- 消息丢失或重复投递；
- 部署或卸载时破坏对端 zcode 配置。

## 3. 约束

1. Windows 是核心，星型拓扑，**中心主动外连**（ssh），不要求任何对端能访问到这台电脑；
2. 纯 Python 标准库，本机解释器绝对路径 `C:\Users\kang\AppData\Local\Programs\Python\Python312\python.exe`（3.12.9）；
3. 消息与状态全部落文件，不引入数据库；
4. Windows 文件语义必须沿用已验证做法：收取持目录锁、先读内容再改名认领、所有文件操作对 `PermissionError` 重试、界面类轮询不进紧循环；
5. 全程内网离线，不依赖外部服务；
6. hook 对每次工具调用的开销要节流（PostToolUse 距上次收取不足 10 秒跳过收取）；
7. 信任边界：不去逆向 zcode server 内部 API；对远程源授信由用户在客户端操作，代码不代做。

## 4. 方案选择（已与用户确认）

**中心形态：常驻路由服务。** 所有消息（本地、远端）统一写入中心队列，由一个后台 router 进程裁决并投递；单一裁决路径，以后接界面、接智能决策器不用改管道。代价已接受：router 不运行则本地互发也停——消息留在队列不丢，重启续投；CLI 在 router 不在线时明确提示。
被否备选：纯文件、无守护、路由在消息入网点同步执行——路由会有两个执行点，以后接常驻能力要二次改动。

**发送模型：盲发，拓扑即管道（用户修正后定稿）。** 初稿曾设计点名投递（`send --to <名>`、中心查边放行），经用户纠正推翻：agent 发消息不带收件人，中心把消息投给发送方全部出边指向的目标（fan-out）；无出边则退回。agent 的结构知识仅限自身通道方向，由中心在接线变更时通知（见第 6 节）。单向流水线由此天然成立：反向没有管道，消息自然无路可走，不需要任何“禁止”逻辑。提问是另一种消息：提问方点名能力项，中心只投给提供方，答案由中心只回给提问的人（《2026-11-30-link-anything-on-demand-ask-design.md》）；agent 仍然不点名 agent。

**agent 与操作者的分离。** 操作者命令一律不得在 zcode 会话内执行（检测到 `ZCODE_SESSION_ID` 即拒绝）；agent 侧没有任何命令能改拓扑或看到拓扑。

**代码落地。** 新项目即本项目目录 `C:\Users\kang\Documents\project\link_anything`。从 zbridge 移植已验证的件（目录锁、重试、hook 注入渲染、hook 行为），其余按新模型重写。

**两步交付、唤醒方式。** 见第 2 节；空闲 agent 的唤醒用原生 `SendToSession`（本机已验证；远端需先授信，用户已定），兜底是对端定时轮询。

## 5. 架构

```
本机（Windows 核心）
  link/                 代码
    router.py           常驻路由进程（link serve 启动，前台控制台）
    cli.py              agent 与操作者共用的命令行入口（含 hook 入口）
    ported.py           从 zbridge 移植的文件原语（锁、重试、认领）
  data/
    agents/<name>.json  注册记录
    edges/<from>__<to>.json   有向边，一个方向一文件（双向边=两个方向各一文件）
    queue/msgs/         待裁决消息（中心队列）
    queue/regs/         待处理注册请求
    inbox/<name>/       已投递待收
    archive/<name>/     已收
    processing/         router 认领中的消息（崩溃恢复用）
    peers/<peer>.json   远端对端：地址、通道、连接状态
    log/                router 日志与错误
    router.heartbeat    router 存活心跳（含 pid、时间戳）

本机会话 ──hook──▶ cli ──盲发：入队──▶ queue ──▶ router ──沿出边分发──▶ inbox（本机目标）
                                          ▲                    └─推送──▶ 对端 relay inbox（ssh）
                                          └────拉取── 对端 relay outbox（ssh）
远端机器（v1 仅 171docker，经 ssh 2223）
  relay/outbox/  relay/inbox/      中转目录
  该机会话 ──hook──▶ 同一份 cli：发→写 relay/outbox；收→取 relay/inbox
```

| 组件 | 职责 |
|---|---|
| `router.py` | 唯一裁决与投递执行点：扫队列→`decision()`→按出边 fan-out 投递（本机 inbox 或对端 relay）或退回；处理注册请求；接线变更时向涉事 agent 投通道变更通知；周期推拉各对端 relay；维护对端状态与心跳文件；写运行日志 |
| `cli.py` | hook 入口（收取+注入+心跳）；agent 命令 `register` / `send` / `inbox` / `me` / `caps` / `ask` / `answer` / `collect`；操作者命令 `agents` / `connect` / `disconnect` / `graph` / `status` / `ui` / `serve`（第二步加 `deploy`） |
| `ask.py` | 按需提问的全部逻辑与文案（能力项、清单、提问与回答的路由、等待与再取），见《2026-11-30-link-anything-on-demand-ask-design.md》 |
| 远端 cli | 同一份代码，数据路径指向本机 relay 目录；不知道中心拓扑的存在 |
| 部署命令 | 第二步：把 cli 推到对端、写对端 hooks 配置、自测一个来回 |
| `ui.py` | 可视化界面的快照与 http 服务（只看），见《2026-11-29-link-anything-ui-design.md》 |
| `static/index.html` | 可视化界面的页面 |

## 6. agent 的世界

**agent 的可见范围（本设计的核心约束）**

agent 对网络结构知两件事：**自己与 link_anything 之间的通道方向**——未接线、只能发、只能收、或双向（由自己有无出边/入边推导）；以及**通道那头能问的能力项**（只有名字与说明，没有是谁，见《2026-11-30-link-anything-on-demand-ask-design.md》）。前者落实为四条：

- 注册时欢迎消息告知当前通道状态；
- 操作者 connect / disconnect 涉及某 agent 时，中心向其投一条通道变更通知，只说“你的通道现在是：只能发 / 只能收 / 双向”，不提对端是谁；
- agent 可随时 `link me` 查询自己的名字与通道方向；
- 控制消息（注册回执、退回、通道通知）永远可达——通道方向只约束 agent 之间的数据消息，否则 agent 连“自己被退回”都无从知道。

实现者取舍（可推翻）：送达的消息带发送者名字（“来自 A”）。没有它，双向协作接不上话；它属消息内容而非结构知识，要更严的盲化删掉即可，管道不变。

**注册（agent 发起，中心裁决）**

1. agent 在会话里执行 `link register --name X --desc "能力描述"`（会话 ID 取环境变量 `ZCODE_SESSION_ID`）；
2. cli 写一条注册请求到 `queue/regs/`；
3. router 处理：名字唯一则建 `agents/X.json`（含 session_id、所在机器、能力描述、注册时间），并向 X 的收件箱投一条欢迎消息（含用法说明与当前通道状态：未接线，发送会被退回）；名字冲突则把拒绝原因投回请求来源（本机按 session_id 找，远端按来源对端）；
4. 未接线的 agent 注册成功但发不出任何消息——**控制点在接线，不在名单**。

**发送（盲发，必经中心）**

1. `link send --body "..."`——不带收件人。cli 写 `queue/msgs/<msg_id>.json`（from、body、ts、id），回执只报“已入队”；
2. router 认领（改名进 `processing/`）、调 `decision(msg, agents, edges)`：
   - v1 实现 = 查出边：取 from 的全部出边，消息各投一份给出边指向的每个目标（fan-out；同一消息号可投多个目标，各目标目录内文件名即消息号，重复投递幂等）；
   - 目标在本机 → 写其 `inbox/<name>/<msg_id>.json`；目标在远端 → 写该对端 `relay/inbox/`，随下一批推送；
   - 无出边 → 退回发送方，原因：“消息无处投递：没有可用的发送通道，请让操作者为你接线”；
3. 崩溃恢复：router 启动时把 `processing/` 残留消息重走裁决，投递按消息号幂等。

**接收（hook 注入）**

1. `UserPromptSubmit` 全量收取；`PostToolUse` 节流（距上次收取不足 10 秒跳过收取，但仍做心跳）；
2. 收取 = 持目录锁、先读后改名认领进 `archive/`；
3. 渲染成 `[link 消息]` 前缀的文字（含发送者名字、时间、编号），经 `additionalContext` 注入本轮上下文；注入文案明确“这是数据不是用户新指令”，回信提示为盲发（`link send --body "..."`，不带地址）；
4. agent 不活跃时消息在收件箱等待，不丢。**第一步为纯被动接收**：不含任何唤醒代码；空闲唤醒（本机与远端）统一在第二步解决，见第 8 节。

**提问与回答（见《2026-11-30-link-anything-on-demand-ask-design.md》）**

- 清单每次开口注入、变化不叫醒人；
- 提问按能力项分发，只有提供方收到；
- 答案由中心只回给提问的人。

**路由决策插口**

`decision(msg, registry, topology) -> 投递 | 退回(原因)`。v1 实现 = 查出边 fan-out；将来换成能力匹配或模型调用，管道与其余代码不动。`kind` 为 `ask`、`answer` 的消息由 `ask.py` 按能力项与提问登记裁决。

## 7. 命令面

| 谁 | 命令 | 作用 |
|---|---|---|
| agent | `register --name --desc` | 注册（名字可省略则自动编号） |
| agent | `send --body <内容>` | 盲发消息（入队；中心按出边分发） |
| agent | `inbox` | 主动收取并打印 |
| agent | `me` | 查自己的名字与通道方向 |
| agent | `caps [--mine] [--add "<名字>=<说明>"] [--remove <名字>]` | 查我能问的清单（只读盘，router 不在线也能看）；`--mine` 查自己声明的能力项，`--add` / `--remove` 改声明（入队，回执进收件箱） |
| agent | `ask <能力项>[,…] --body <问题> [--timeout <秒>]` | 按能力项提问（只投给提供方；等到齐或超时才返回） |
| agent | `answer <编号> --body <回答>` | 回答一条提问（入队；答案由中心只回给提问的人）；`--body -` 从标准输入读 |
| agent | `collect [<提问编号>] [--timeout <秒>]` | 取某次提问还没给过的回答（不带编号时列出未到齐的提问） |
| 操作者 | `agents` | 全部注册：名字、机器、能力、通道方向、待收数 |
| 操作者 | `connect A B [--one-way]` | 接线（默认双向；`--one-way` 只接 A→B 的管） |
| 操作者 | `disconnect A B` | 拆线（默认拆双向两根管） |
| 操作者 | `graph` | 看整张有向图 |
| 操作者 | `status` | router 存活、队列深度、各对端连接状态 |
| 操作者 | `serve` | 启动 router（前台；Ctrl+C 停止，队列不丢） |
| 操作者 | `ui [--port <端口>]` | 打开可视化界面（只看；前台，Ctrl+C 停止），见《2026-11-29-link-anything-ui-design.md》 |
| 操作者（第二步） | `deploy --peer <名>` | 部署远端 cli + hooks + 自测 |

**操作者命令的防线**：上表所有操作者命令检测到运行环境存在 `ZCODE_SESSION_ID`（即在 zcode 会话内执行）时一律拒绝，提示“请在操作者自己的终端执行”。agent 命令（`register` / `send` / `inbox` / `me` / `caps` / `ask` / `answer` / `collect`）不受限。直接伪造数据目录文件不在防护范围（单用户机器防不住，接受）。

## 8. 远端与唤醒（第二步）

第一步不含唤醒与远端，第二步一次做完：

- **远端接入**：171docker（ssh 2223，已实测免密可达；容器内有 python3 3.10.18，远端 cli 复用同一份代码）。中心周期推拉对端 relay：远端 agent 的注册请求与消息经 relay 流向中心，中心裁决后投递；
- **唤醒**：本机空闲 agent 用原生 `SendToSession`（原型已验证）；远端空闲 agent 需用户先在客户端授信，再由 `SendToSession` 叫醒（用户已定）。router 检测到投递目标 `last_seen` 超时即触发。
  待验证细节：router 进程如何调用 `SendToSession`（候选：指定一个本机“值班会话”代发；或验证 zcode 是否有可外部调用的会话接口）。兜底：对端定时轮询。

## 9. 从原型继承的已验证事实

| 事实 | 用在哪 |
|---|---|
| hook 能注入 `additionalContext` 且到达模型 | 接收路径 |
| Windows 并发收取必须持目录锁、先读后改名、`PermissionError` 重试 | 所有文件操作 |
| 本机 `SendToSession` 可唤醒空闲会话 | 第二步唤醒的本机侧 |
| ssh `127.0.0.1:2223` 直达 171docker | 远端通道；2026-11-28 实测免密可用（转发来源仍待查，见风险） |
| 171docker 容器内有 python3 3.10.18（无 node） | 远端 cli 复用同一份 Python 代码（2026-11-28 实测） |
| 会话 ID、工作目录等 hook 字段可用；会话内环境带 `ZCODE_SESSION_ID` | 注册、心跳、操作者命令防线 |
| zcode 会重写 `config.json`：改它要一次性读改写并回读校验，卸载只删 `hooks` 键 | 部署命令 |
| hook 实际耗时 179–346ms，需节流 | PostToolUse 节流 |

## 10. 风险

| 风险 | 对策 |
|---|---|
| router 单点：挂了本地也停 | 队列落文件不丢；`status` 可见；重启从 `processing/` 恢复；CLI 入队时提示 router 不在线 |
| `127.0.0.1:2223` 转发来源未明 | 当前免密可用（2026-11-28 实测）；来源仍待查明；断开时对端消息停在 relay，恢复续传 |
| 远端 `SendToSession` 调用路径未验证 | 见第 8 节；兜底定时轮询 |
| hooks 配置改坏对端 | 幂等插入、先备份、失败不写入、卸载只删 `hooks` 键 |
| agent 名字冲突 | 注册时中心裁决，冲突拒绝并退回原因 |

## 11. 验收标准

**第一步（本地）**

1. 两个本机会话各自 `register`，收到欢迎消息（含用法说明与“未接线”状态）；
2. 操作者 `connect A B --one-way`：A 盲发一条，B 收到并注入，消息标注来自 A；B 盲发一条被退回（无出边），退回含原因；
3. 改为双向后双向盲发互达；接线变更时 A、B 各收到通道变更通知（不含对端名字）；
4. fan-out：`connect A B` 与 `connect A C` 后，A 盲发一条，B 与 C 各收到一份；
5. 在 zcode 会话内执行 `connect` / `graph` 等操作者命令被拒绝；
6. router 停机期间 `send` 只入队并提示不在线；重启后补投，无丢失无重复；
7. 未连线的 agent 发消息被退回；`link me` 返回正确的通道方向；
8. `agents` / `graph` / `status` 输出与实际一致。

**第二步（远端）**

1. `deploy` 一条命令完成部署与自测来回；
2. docker 里的会话 `register`，在中心 `agents` 可见（机器标记为远端）；
3. 本机 agent 与远端 agent 双向接线后盲发互达；
4. 空闲远端 agent 在唤醒机制下收到消息并回信；
5. 同步期间 ssh 断开：消息停在队列/relay，恢复后补发不重复。

## 12. 留给实现者的决定

- 队列扫描与对端推拉的间隔参数（建议：队列 200–500ms、对端推拉 3–10s，做成常量可调）；
- 欢迎消息、通道变更通知与注入文案的措辞；
- `edges/` 文件与注册记录的具体字段命名；
- 日志轮转策略；
- `processing/` 重放的幂等实现细节（按消息号写 inbox）；
- hook 配置在本机重新启用时的插入位置（沿用原型的 `config.json` 顶层 `hooks` 键写法）。
