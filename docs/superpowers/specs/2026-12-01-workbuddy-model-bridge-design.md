# WorkBuddy 模型桥设计（桥接用法的模型面）

> 2026-12-01。状态：v1 初稿，待用户 review（先过 builder check）。
> 与《2026-11-30-workbuddy-bridge-design.md》同族：那版的入口（`link ask` 命令）已随
> main 回退废弃，代码完整保留在分支 `workbuddy-bridge-w2@fdeab9b`（25 个提交、六轮真机
> 实锤）。本稿重设计**入口**：桥不再是一个命令，而是 ZCode 模型选择器里的**一个可选模型**
> ——新建对话、选中、打字即问，答案原生显示。回路仍骑 link 队列（用户定，2026-12-01「B」）。
> CDP 身体、身份时序、失败要响等全部从分支摘回继承。

## 1. 意图与为什么

**harness 的两种用法（概念基座不变，用户定 2026-11-30）**：agent 用法（harness 里的会话
自己注册）与桥接用法（serve 宿桥代表 harness）。本稿给桥接用法开**第二个面**：

- **网络面**（原有）：link 通讯录里的 agent，被接线、被 `link ask`——本稿原样保留；
- **模型面**（本稿新增）：对 ZCode 而言是一个可选模型。选中它的对话，每轮「模型调用」
  实际是桥把消息送进 WorkBuddy、答案作为模型输出回到会话。

WorkBuddy 的模型 token 只能在其客户端内使用，不给第三方 API 接入。用户要的是：在 ZCode
里像用模型一样用 WorkBuddy。全程：

- **推理 100% 在 WorkBuddy 内**（界面行为，与人工打字等价）；
- **ZCode 侧零 token**——本版连旧稿的「信使回合」都归零：网关是零 LLM 纯脚本，答案以
  模型输出原生显示，不进任何别的会话上下文；连「起标题」都是本地字符串操作；
- ZCode 不以第三方身份接触 WorkBuddy 凭证或内部接口。

**多轮同步（用户问「zcode 端多轮对话，workbuddy 同步对话」）**：一条 ZCode 对话 ↔ 一个
WorkBuddy 话题，续轮续问同一话题；WorkBuddy 话题自持上下文，端点每轮只转发最新一条。

## 2. 目标、非目标、反目标

**目标（v1）**

- 模型面入口：安装一个供应商（`workbuddy-bridge`）＋一个模型（`workbuddy:chat`）进 ZCode；
  新建对话选中它，打字即问；主回合答案以 anthropic-messages 响应（SSE 或整段）原生显示；
- **对话同步**：同一对话的续轮在同一 WorkBuddy 话题里续问；交错使用时桥点侧栏切回对应
  话题；侧栏找不到时降级新建话题并补压缩历史（不断上下文）；
- **B 形态（用户定）**：端点以 link 身份发 ask、桥线程消费、answer 回端点——单裁决、
  留痕（archive＋ui 群聊页）、复用整套已测桥代码；`link ask` 网络面原样保留，两个入口
  同一身体同一回路；
- 单进程：`link serve` 宿桥线程＋网关线程，后台仍只有一个进程；
- 失败要响：WorkBuddy 不在／选择器失效／超时，以模型回答文本回到会话；桥未启用时收到
  ask 机制既有的「没有人声明这项能力」代答；
- 停止/重启 router 不丢已认领的当条（继承旧稿 §6.14：守护线程＋停止事件＋有界 join）。

**非目标（v1 不做）**

- 真流式（DOM 增量→逐 delta）——v1 等答案完成后一次交付，等待期 SSE ping 保活；
- agent 会话的工具调用——模型只回纯文本（markdown），编码会话选它会得到无工具的纯文本
  回复；v1 定位是**聊天对话**；
- 多 harness 的模型面、第二个驱动（概念缝留着，不为它预写代码）；
- 逆向 127.0.0.1:57842 私有 API；修改 WorkBuddy 本体或其配置；
- 客户端网络层重试的去重（实测未见重试；见 §9）。

**反目标（做成了也算失败）**

- 问答任何一环烧 ZCode token（本版目标是真·零）；
- 网关绕过中心队列直连 CDP（A 形态被否的原因：丢掉留痕、ui 可见与已测代码）；
- 网关或桥线程阻塞路由循环；
- 桥读问答界面之外的任何数据（cookie、本地库、其它会话）。

## 3. 已验证事实

**（a）ZCode 供应商/模型面——2026-12-01 spike 实测**（echo 端点＋临时供应商＋测试会话
三轮往返，配置已还原、脚本与日志在会话草稿区）：

| # | 事实 | 验证方式 |
|---|---|---|
| 1 | 自定义供应商可指本机回环（现役 `changan-intranet` 即 `anthropic-messages`＋`http://127.0.0.1:8712/api`） | 读 v2/provider_config.json |
| 2 | 请求路径＝`POST {baseUrl}/v1/messages` | echo 日志 |
| 3 | 头：`anthropic-version: 2023-06-01`；`x-api-key` 与 `Authorization: Bearer` 同值；**`x-session-id`＝ZCode 会话 ID**（body 的 `metadata.user_id` 里还有一份）——**对话身份免内容指纹** | echo 日志 |
| 4 | `x-zcode-query-source` 实测三种：`main_turn`（主回合，SSE）；`session_title`（**首回合完成后**触发的起标题请求，system＝"Generate a concise title…"、非流式、max_tokens 5000——首轮 spike 里与主回合"同秒并行"是 echo 即答造成的假象，170s 延迟测试把它拆开了）；**`project_memory_extract`（每回合完成后都触发**，带全量历史跑「记忆提取子代理」，非流式——没有允许清单的话，WorkBuddy 话题每轮都会被塞进一段提取提示词的垃圾）。后台调用不止一种、频率不低，允许清单（§6.16）是必需品不是保险 | echo 日志两轮 spike 交叉验证 |
| 5 | 主回合 `stream: true`（SSE）；起标题非流式。**两种响应形态均被接受并原生显示**（实测 3 轮往返全通） | 测试会话回读 |
| 6 | 每轮**全量历史重发**（实测第 2 轮：user＋assistant＋user，body 201KB）；用户消息内混 `<system-reminder>` 块（首条 user 消息含 23,692 字环境注入）——转发前必须剥 | echo 日志 |
| 7 | 请求带 `tools`/`tool_choice`（忽略之）；`max_tokens` 128000；`thinking` adaptive | echo 日志 |
| 8 | 客户端静等 ≥40 秒（延迟 40s 的回答照常显示；未测更久，保险起见 ping 保活照做） | 延迟测试 |
| 9 | **v2/provider_config.json 热加载**：文件改完 `ListModels` 立即可见，无需重启应用——供应商可由命令幂等安装 | spike 全程 |
| 10 | 配置形状（schemaVersion=1）：`providerRules[{providerId, providerName, templateId, config{group, access{type,apiKey}, api{type,baseUrl}, personalModelIds, modelOrder}}]`＋`providerOrder`＋`providerModelRules[{modelId, providerId, config{enabled}}]`；spike 按 此形插入并精确摘除成功 | patch＋回滚实测 |
| 11 | **直接 patch 进配置的字面量 apiKey 被原样传输**（实证：写入 `spike-no-key` → 请求头 `x-api-key: spike-no-key`）；UI 录入的密钥才会被应用脱敏进 credentials.json（配置里留 `[已脱敏:…]` 占位）；**应用会周期性重写该文件**（对已有条目重脱敏），spike 窗口（约 40 分钟）内未动外部插入的条目（移除时与备份逐字段一致） | echo 日志＋builder check 实测 |
| 12 | **起标题响应的纯文本也被直接用作标题**（实测：测试会话标题＝echo 固定回答原文，未按 JSON 解析失败处理）——本地起标题按请求自带契约回 `{"title": "…"}`，即使形状不合也有兜底 | 归档会话标题回查 |
| 13 | **生产形态超时定谳（通过）**：先发 SSE 头＋每 10 秒 `event: ping`、**170 秒后一次交付——回答照常显示、无断连**（请求 14:54:06→交付 14:56:56；覆盖桥 180 秒硬超时全程；纯静默〔无头无 ping〕已另验 40 秒）——「等答案一次交付」模型成立，真流式稳留 v2 | 第二轮 spike（170s 延迟＋ping） |

**（b）link 侧——代码审读（main@de861bb）**：

| # | 事实 | 验证方式 |
|---|---|---|
| 14 | answer 通道仍截在 `MAX_BODY=8000`（store.py:32；test_ask.py:462–464 钉死）——分支 d27b1af 的放宽需重做：**只做 `MAX_ANSWER_BODY=32000` 上限，显示层截断不再需要**（答案原生显示，无上下文成本） | 代码审读＋分支对照 |
| 15 | ask/answer 按 `asks/<编号>.json` 登记路由，answer 只投提问者；等待/超时/collect/心跳语义白拿（旧稿事实 9 沿用） | 代码审读 |
| 16 | 注册→caps 时序坑：早发 caps 被拒走 spool 静默失败（旧稿事实 14 沿用；分支 §6.15 时序照搬） | 代码审读 |
| 17 | `wake.sweep` 会盯有信且无 hook 心跳的固定 sid——服务 sid 前缀排除沿用（旧稿 §6.12）；**`SERVICE_SID_PREFIX` 与 `link bridge` 命令在 main 上不存在，需随摘回重做** | 代码审读（builder check 复核） |
| 18 | ui 群聊页读 inbox＋archive（ui.py:169）——网关发的 ask（JSON body）天然出现在群聊页＝诚实留痕 | 代码审读 |
| 19 | serve 单进程、停止标记、界面/终端两条拉起路径读同一 bridge.json（旧稿事实 10 沿用） | 代码审读 |

**（c）WorkBuddy/CDP 侧——W2 六轮实锤（全部在分支 `workbuddy-bridge-w2@fdeab9b`）**：

| # | 事实 | 出处 |
|---|---|---|
| 20 | 选择器全套已定谳：input=`[data-slate-editor="true"]`、send=`button.cr-send-button`（disabled⇔空，React 启用延迟）、new_chat=`button.workspace-new-task-button`（点击换装编辑器）、replies=`.cr-frame--left`、正文=`.cr-agent__content > :last-child`（与状态行/页脚分离）、busy=`.cr-collapse:not(.cr-collapse--completed)`（真信号；data-status 出生即 complete 不可用）；打字要清残留（execCommand 打断 Slate，改 CDP 键盘事件）、空正文不判完、零宽水印 `&#8203;` 要洗 | wbcdp.py＋wbmark.py（fdeab9b 等 6 提交） |
| 21 | **侧栏任务列表选择器未勘察**（回切依赖，W1' 待办）；WorkBuddy 侧边栏每个话题一个任务条目 | 未验 |
| 22 | **分支与 main 的分叉比 w2 时代大**：ui-3 并入后 store.py +286 行、wake.py +201 行、cli.py +180 行、router.py ±72 行，桥挂载点（bridge.json 读取、serve 挂线程、`link bridge` 命令）被并掉——摘回是重新对接，不是纯 cherry-pick | git diff --stat（builder check 复核） |

## 4. 方案选择（已与用户确认）

**入口＝模型面（用户提，2026-12-01「设置一个桥接模型」）。** 选中即用、原生流式/整段
显示、多轮天然成立、问答零 token。被否备选：钩子拦截（UserPromptSubmit 拦输入转发——
技术可行但当轮评估即被更原生的模型面取代）；`link ask` 命令（保留为网络面，不再当主
入口）；A 形态端点直连驱动（用户定 B 时否掉——丢留痕、ui 可见与已测代码）。

**回路＝骑 link 队列（用户定，2026-12-01「B」）。** 端点发 ask、桥 answer：留痕、ui 群聊
页可见、整套已测桥代码复用；代价＝一跳队列延迟（秒级）与网关的 link 身份机械（注册＋
接线），唤醒链一半用不上。

**多轮同步（用户问，裁定为 v1 需求）。** 三层：续聊（不点新建直接打字）→ 侧栏回切
（点对应话题条目，选择器 W1' 勘察）→ 降级（新建话题＋压缩历史补进去）。四层全响亮。

**进程形态：`link serve` 单进程宿桥线程＋网关线程（沿用用户裁定）。** bridge.json 持久
配置（旧稿事实 16），新增 port/token 字段。

**身体＝CDP 驱动（不变）。** 分支 wbws/wbmark/wbcdp 摘回，六轮实锤全数生效。

## 5. 架构

```
ZCode 对话（新建时模型选「workbuddy:chat」；纯聊天用法）
   POST /v1/messages（anthropic-messages；全量历史；x-session-id 头）
        │ 127.0.0.1:8765（bridge.json.port）
link serve（唯一后台进程）
 ├─ 路由核心（投递路径不动；wake 排除两个服务 sid）
 ├─ 模型网关线程（新增，link/bridgegw.py；本地 HTTP，ThreadingHTTPServer）
 │    ├─ 起标题请求（query-source=session_title）→ 本地生成标题 JSON，不进队列
 │    ├─ 主回合 → 剥 <system-reminder> 块 → 取最新 user 消息文本
 │    │    以网关 agent（workbuddy-gw）身份发 ask：body=JSON{conv, q, ctx}
 │    │    挂等答案（SSE 每 10s ping 保活；挂等上限 200s）
 │    └─ answer 到 → Messages 响应（stream 请求走 SSE 一次交付；否则整段 JSON）
 └─ workbuddy 桥线程（分支摘回 link/bridge.py＋驱动 wbcdp/wbmark/wbws）
      认领 kind=ask → body 是 JSON？
        ├─ 非 JSON＝网络面旧语义（每问新开话题，兼容 link ask）
        └─ JSON{conv}：
             conv＝当前话题 → 不点新建，续问
             conv 有记录、非当前 → 点侧栏回切（W1' 选择器）
             新 conv / 回切失败 → 新建话题；非首轮先把 ctx 压缩历史打进去
      CDP：打字 → 等完成（busy 信号）→ 读答案 → wbmark 还原 → answer 回信
      conv→话题映射持久化 data/bridge-conv.json
网络面（原样保留）：接线会话 link ask "workbuddy问答" --body "<问题>"
WorkBuddy.exe --remote-debugging-port=9222（用户专用快捷方式启动）
```

| 件 | 落点 |
|---|---|
| **模型网关**（harness 无关可复用）：HTTP/SSE、起标题分流、reminder 剥离、conv 登记、ask 发起与挂等、鉴权 | link/bridgegw.py（新） |
| 桥框架（分支摘回＋改造）：JSON body 解析、续聊/回切/降级分支、conv 状态、身份时序、串行、回信、停止收尾、bridge.log | link/bridge.py |
| WorkBuddy 驱动（分支原样摘回）：选择器常量、打字/点击/等完成/读回复 | link/wbcdp.py |
| ws 客户端、HTML→markdown 还原器（分支原样摘回） | link/wbws.py、link/wbmark.py |
| answer 通道上限 32000（d27b1af 的前半；显示截断**不要**） | link/store.py＋tests/test_ask.py |
| serve 挂载点＋bridge.json（workbuddy/port/token）＋`bridge on/off`＋`bridge model` 供应商安装 | link/cli.py＋link/router.py |
| 唤醒排除（两个服务 sid 同一前缀） | link/store.py＋link/wake.py |

## 6. 关键设计规矩

1. **队列不抄近路**：网关发 ask 入队、桥 answer 入队——B 的本义。单裁决、留痕（asks/＋
   archive＋ui 群聊页可见）、answer 只回提问者（网关），全部复用既有代码。
2. **路由永不等待网关/桥**：两个线程各自独立于路由循环；CDP 单步 10 秒级/全程 180 秒硬
   超时（继承）；网关挂等 200 秒到点回错误文本；异常吞在线程内。
3. **身份零重构**：网关也是子进程注册的服务 agent——名 `workbuddy-gw`、sid
   `link-bridge-workbuddy-gw`（同一 `SERVICE_SID_PREFIX` 前缀，唤醒一并排除）、desc
   「桥接用法：WorkBuddy 模型网关（serve 宿）」；注册→等 agents 文件→caps 的时序、
   `PYTHONUTF8=1`、`LINK_DATA` 注入全部照搬分支 §6.15。
4. **串行**：桥一次驱动一个问答；网关线程按请求并发挂等（ThreadingHTTPServer），排队
   后到者只是等得久（SSE ping 保活）。
5. **对话同步三层**：续问＝不点新建直接打字；回切＝点侧栏条目（标题文本匹配，条目标题
   在建话题时记进 data/bridge-conv.json）；降级＝新建话题＋ctx。回切/降级都记
   log/bridge.log。**网关不知道话题状态**——conv id 进 ask body，话题归属是桥侧私有状态。
6. **完成检测**（继承 W2 实锤）：busy＝`.cr-collapse:not(.cr-collapse--completed)`；空
   正文不判完；新建点击歇半秒＋落字验证；打字先清残留（CDP 键盘事件）；硬超时 180 秒
   截断＋[截断] 标注。
7. **失败要响（模型面形态）**：端口不通/选择器失效/超时 → answer 错误文本 → 网关原样
   作为模型回答返回（会话里看得见）；桥未启用/未接线 → ask 的「没有人声明这项能力」代答
   同样回到会话；端点/serve 不在 → ZCode 客户端原生连接错误。三层都响。
8. **只做问答等价操作**：桥不读问答界面之外的数据，不点问答流程之外的东西（继承）。
9. **起标题本地应答**：识别 `x-zcode-query-source: session_title`（或 system 起首特征
   兜底），取问题文本剥 reminder 后前 30 字，回 `{"title": "…"}` 纯文本——零 token、
   不进队列、不打 WorkBuddy。**兜底已实测**（事实 12）：响应即使是普通文本也会被直接
   用作标题，按 JSON 契约回只是更稳，识别不了也不出事。
10. **system-reminder 剥离**：最新 user 消息剥 `<system-reminder>…</system-reminder>` 块
    再作为 q 转发；剥完为空的按错误文本回。
11. **SSE 形状**：等待期每 10 秒发 `event: ping`；答案到后一次交付（message_start →
    content_block_start → 单个 text_delta → content_block_stop → message_delta →
    message_stop——spike 实测此形态可用）；非流式请求回整段 JSON（spike 实测同可用）。
12. **ask body 协议**：JSON `{"conv": "<ZCode 会话 ID>", "q": "<问题>", "ctx": "<压缩
    历史，可空>"}`；**非 JSON 整体视作普通提问**（网络面 `link ask` 的旧语义，每问新开
    话题）——两个入口同一解析口，向后兼容。
13. **answer 通道 32000**：`MAX_ANSWER_BODY` 仅 answer 用；send/ask 仍 8000。**不做显示
    截断**（旧稿 ANSWER_DISPLAY_MAX 随旧入口一起废弃——模型输出原生显示，无信使上下文）。
14. **markdown 还原**（继承）：答案 innerHTML→markdown，代码答案回会话可直接用；零宽
    水印照洗。
15. **唤醒排除**（继承）：两个服务 sid 都带 `link-bridge-` 前缀，sweep 一行跳过。
16. **允许清单与鉴权（v1 不校验 token）**。允许清单：只转发
    `x-zcode-query-source: main_turn`；`session_title` 本地应答（§6.9）；
    **`project_memory_extract` 与一切未知来源 → 本地最小占位应答＋记 log/bridge.log，
    绝不转发**——后台调用（记忆提取**每回合完成后都来**，事实 4；起标题在首回合完成后；
    将来可能的摘要/建议类）不得污染 WorkBuddy 话题、不得占用串行队列；桥对话的内容也
    不该经模型写进项目记忆，跳过是正确行为而非妥协。鉴权：v1 **不校验**——依赖①仅绑
    127.0.0.1；②不发 CORS 头
    （浏览器跨源 POST 被预检挡住）；③本地进程威胁与已接受的 9222 调试端口同信任级。
    不设 token 的直接原因：应用会周期性重写 provider_config.json（事实 11），双写的
    token 可能被重脱敏悄悄破坏、表现为全线 403。安装命令仍写随机占位 apiKey（配置
    schema 非空；事实 11 证明字面量会被原样传输，但不校验它）。
17. **停止收尾**（继承＋网关侧）：桥＝守护线程＋停止事件＋有界 join 190 秒，当条答完
    落队、下次投出；网关线程也守护，退出时对在途请求尽力回「桥正在停止」错误文本再
    断开，回不了的由客户端显示原生连接错误。
18. **供应商安装命令**：`link bridge model` 幂等 patch `~/.zcode/v2/provider_config.json`
    （先备份、临时文件替换、回读校验、精确摘除支持 `--remove`）；文件形状与预期不符
    （schemaVersion 变更等）就拒绝并打印手动三步（设置里加供应商：anthropic-messages、
    baseUrl、apiKey）。对 ZCode 配置的写入习惯与 `hooks on` 对 cli config 的做法同款。

## 7. 操作者与部署

- 启用：`link bridge on`（写 bridge.json：`{"workbuddy": true, "port": 8765}`，v1 不写
  token——见 §6.16）→ 重启 router（界面停止/启动按钮）；
- 装模型：`link bridge model`（把供应商 `workbuddy-bridge`＋模型 `workbuddy:chat` 写进
  ZCode，apiKey 填随机占位；`link bridge model --remove` 摘除）；漂移时按打印的手动步骤做；
- WorkBuddy 启动：专用快捷方式带 `--remote-debugging-port=9222`（沿用）；
- **使用姿势**：新建对话 → 模型选 `workbuddy:chat` → 打字。多轮直接续问；想换干净上下
  文就再开一条新对话（＝新 WorkBuddy 话题）；
- 网络面照旧：接线会话 `link ask "workbuddy问答" --body "<问题>"`（网关接的线是它自己
  的——用户需要给 `workbuddy-gw` 与 `workbuddy` 接线一次，`connect workbuddy-gw
  workbuddy`，操作者终端执行）；
- 通讯录：workbuddy 部门将出现两个 agent——`workbuddy`（桥）与 `workbuddy-gw`（模型
  网关），desc 标明身份；群聊页能看到网关发出的 JSON ask 与桥的回答（诚实留痕）。

## 8. 测试计划

**ZCode/link 侧（自动化，unittest）**

| # | 测什么 | 怎么测 |
|---|---|---|
| T1 | 网关协议分流（允许清单） | 构造 anthropic 请求：session_title→本地标题 JSON；main_turn→转发路径；**project_memory_extract 与未知 source→本地占位＋记日志、不进队列**；reminder 剥离（含首条 23k 注入形状）；剥后为空的错误文本 |
| T2 | SSE 编码与保活 | 假答案延迟到达：ping 间隔事件序列、一次交付的六事件、非流式整段 JSON（假时钟） |
| T3 | 网关身份时序 | 注册→等 agents 文件→ask（照搬分支时序测试形状），失败重试记 log |
| T4 | 全回路 e2e | 桥挂 echo 假驱动：HTTP 请求→ask 入队→run_once→桥认领→answer→run_once→网关取到→SSE 响应文本正确 |
| T5 | 对话同步 | 假驱动记动作：同 conv 第二问＝续问不点新建；换 conv＝回切调用；回切抛错＝新建＋ctx 打进首条 |
| T6 | 串行并发 | 两个并发请求 → 假驱动收到的处理顺序串行、两个响应各自正确 |
| T7 | 失败路径 | 驱动抛错→错误文本进响应；桥关→「没有人声明这项能力」代答进响应；挂等 200s 超时→错误文本 |
| T8 | answer 32000 | store 层：answer 不截在 8000、超 32000 截断；send/ask 仍 8000（更新 test_ask.py:462 钉的用例） |
| T9 | 供应商安装 | 幂等插入、精确摘除、schema 漂移拒改＋打印手动步骤、apiKey 占位写入 |
| T10 | 停止收尾 | 停止事件后网关不接新请求、在途尽力回错误；桥的当条照旧完成（沿用分支测试） |
| T11 | 唤醒排除 | 两个服务 sid 有信不触发 sweep（沿用分支测试形状） |
| T12 | 驱动与还原 | wbws/wbmark/wbcdp 的分支测试套件随文件摘回跑绿（含 mock_chat.html＋无头 Chrome 冒烟） |

**WorkBuddy 侧（真机；勘察我做，e2e 用户旁观核对）**

| # | 测什么 | 谁做 |
|---|---|---|
| W1' | **侧栏任务列表勘察**：条目选择器、标题文本形态、建话题时标题如何生成（回填驱动常量） | 我（只读 evaluate，WorkBuddy 带 9222） |
| W2' | 真机 e2e：新对话选桥模型→发问→WorkBuddy 界面输入/作答→答案原生显示→用户核对与界面一致 | 用户旁观 |
| W3' | 多轮续聊：同对话第二轮，答案接着前文 | 我发起 |
| W4' | 交错双对话回切：A 两轮→B 一轮→回 A 再问，话题不串 | 我发起 |
| W5' | 长流式（>60s）＋ping 保活下不早断、不漏尾 | 我发起 |
| W6' | 日常回归：带端口使用数日 | 用户日常 |

## 9. 诚实的边界声明

- **问答回合真·零 ZCode token**：网关纯脚本、答案原生显示、起标题本地生成。值守巡检等
  link 既有设施的开销与本设计无关（不因桥增加）。
- 客户端网络层重试**不去重**：极端情形下同一问题会问 WorkBuddy 两次（spike 未见重试；
  需要时按 x-request-id 加幂等，属小改）。
- 侧栏回切依赖 W1' 勘察与标题匹配；用户手动清理 WorkBuddy 侧栏会让回切失败→走降级
  （新话题＋ctx，答案仍有上下文，但话题分叉）。
- 模型只回文本：编码 agent 会话选 `workbuddy:chat` 会得到纯文本回复、不执行工具——
  v1 定位聊天，这是设计边界不是缺陷。
- **桥对话不进项目记忆**：每回合后的记忆提取请求被网关本地跳过（§6.16）——桥对话
  的内容不该经模型写进项目记忆，这是设计选择；副作用是桥对话不会贡献任何记忆。
- 进程被硬杀丢当条（继承）；停止按钮/Ctrl+C/正常重启不丢（§6.17）。
- WorkBuddy 改版→选择器失效→响亮失败；维护＝更新 wbcdp 常量＋mock 同步改（六轮实锤
  的既有纪律）。
- 调试端口意味着本机任何进程都能驱动该 WorkBuddy 实例（用户已知悉，个人机）。
- 时延＝WorkBuddy 模型时长＋秒级桥开销；串行排队顺延（SSE 保活使其不超时）。

## 10. 留给实现者的

- 侧栏选择器真实取值（W1' 勘察回填）与条目标题的稳定匹配方式；
- ctx 压缩策略（近 N 轮/字数上限——先行值见 §11）；
- data/bridge-conv.json 结构与陈旧清理（对话久不用、话题已删时何时忘掉映射）；
- bridgegw 的 HTTP/SSE 细节（HTTP/1.1＋Content-Length；SSE 用 Connection: close——spike
  已验可用）与线程生命周期；
- 从分支摘回的清单与方式：wbws/wbmark/wbcdp/bridge＋对应测试＋mock_chat.html 原样；
  d27b1af 只取 `MAX_ANSWER_BODY=32000` 半（显示截断不要）；bridge.py 需改造（JSON body、
  同步三层、conv 状态）。**摘回是重新对接不是 cherry-pick**（事实 22：ui-3 之后
  store/wake/cli/router 分叉数百行，桥挂载点在 main 上已不存在——按当前代码重写挂载）；
- 文档同步：《link_anything设计.md》「harness 的两种用法」补模型面一段；桥设计两版
  （2026-11-30／本稿）互指。

## 11. 本稿先行的决定（批准时可推翻）

| 决定点 | 取值 | 若推翻 |
|---|---|---|
| 端口 | 8765（bridge.json 可改） | 换常量＋默认值 |
| 网关 agent 名/sid | `workbuddy-gw`／`link-bridge-workbuddy-gw` | 改名两处 |
| 供应商/模型命名 | provider `workbuddy-bridge`、model `workbuddy:chat` | 改安装命令常量 |
| 起标题 | 取问题前 30 字本地生成 | 换策略或留给 ZCode 缺省标题 |
| ctx 压缩 | 近 6 轮、每轮截 1000 字、总 ≤6000 | 调常数 |
| conv 状态 | data/bridge-conv.json 持久化（重启不丢映射） | 改内存态＝重启后全部走降级 |
| 网关挂等上限 | 200 秒（桥 180＋余量） | 调常数 |
| ping 间隔 | 10 秒 | 调常数 |
| 网关鉴权 | **不校验**（127.0.0.1＋无 CORS＋与 9222 同信任级；token 会被应用重脱敏破坏，见 §6.16） | 加回 token：装模型时生成随机值双写、403 拦截 |
| 安装命令 | 自动 patch v2/provider_config.json，漂移退手动 | 改纯手动（删命令） |
