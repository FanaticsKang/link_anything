# link_anything 可视化界面设计（第四期：项目归属与会话标识）

> 2026-12-01。状态：已批准（用户，2026-12-01）。评审：一位"拿着本文去排计划"的工程师（子智能体）预读过全文并核对了代码（2026-12-01）；它揪出的两个口子（安静系统里注册表永远建不起来、值守同步失败会每分钟空烧）已按裁定补进 5.2 与 11。
> 本文是《2026-11-30-link-anything-ui-3-design.md》（第三期）的增补。前三期机制（快照、令牌、请求状态机、值守代建、防注入）除本文注明外一律不变；router 的路由行为本期一处不改——接线、唤醒、投递均与项目无关。

## 1. 意图与为什么

用户 2026-12-01 提出三点：

1. agent 没有所属项目，通讯录从 部门→agent 变 **部门→项目→agent**；
2. 创建表单能选项目，不选则进默认位置（用户观察：应用里这类会话显示在「任务」下面）；
3. 界面建出的 agent，其 ZCode 会话标题是应用按首条消息自动起的，要能改成 `<name>@link` 这样的标识。

本轮对话里拍板：项目层**不是通讯录的归类装饰，而是 agent 真工作在那个项目里**——会话建在选定项目、工作目录就是那个仓库；auto 档「仓库代言人」从此代言选定的仓库（此前会话只能建在值守所在的项目，冒烟里 auto 总结的是 link_anything，因为别无选择）。纯归类的读法（只给记录加个标签）被否。

## 2. 现状（2026-12-01 查到的事实）

- agent 记录只有 name/desc/caps/harness/session_id，无项目字段；通讯录两级（部门→成员）。
- 第三期注入模板写死「project 参数传你所在的项目」；值守代建的会话实测落在 link_anything 项目（冒烟会话数据），应用侧边栏把它显示在「任务」区（用户观察）。
- CreateSession 必须带 project（第三期 spike）；**跨项目 CreateSession 实测成功**（2026-12-01：本会话在 changan 项目建会话，其工作目录即 changan 的工作区 `C:\Users\kang\Documents\agent\changan`）。
- 会话标题按首条消息自动生成（spike 会话的标题就是验证 prompt 的首行）——agent 名字永远不在标题里，改名必须显式做。
- RenameSession 是会话侧工具：本会话已把 main/timer 改成 `main@link`/`timer@link`（2026-12-01，改后验证过）；**新会话能否自己改自己**待验证（spike 会话已建，停在 build 模式的隐形批准上）。
- ListProjects 是会话工具；link 的 Python（界面/CLI/钩子）够不着项目清单——表单下拉的数据源必须经某个会话搬运。
- 不带项目的会话住 `~\.zcode\workspace\draft-xxx` 草稿区（应用「任务」区的来源）。
- main/timer 的记录已补 `project: link_anything`（2026-12-01，一次性原子写入）。

## 3. 方案选择（已与用户确认，2026-12-01）

分歧点是**项目清单从哪来**（ListProjects 是会话工具，Python 够不着）：

- **方案一（用户选定）：值守同步注册表。** 值守巡检时（注册表缺失或过期）把 ListProjects 结果经新 CLI 命令落进 `data/projects.json`；表单下拉读注册表；给值守的建会话指令带注册表换出的 project 对象。值守不用自己按标题匹配，第三期的防注入规矩原样守住。
- 方案二（否）：操作者手动维护清单。零风险，但应用里新建了项目要先手动刷一次才进下拉。
- 方案三（否）：免清单，项目名自由填、值守自己拿 ListProjects 按标题匹配。自由文本进值守上下文（松动第三期 §5.7），小模型匹配中文标题也易错。

方向另确认一处：项目层＝真工作（会话建在项目里、auto 总结该仓库），纯归类被否。

## 4. 架构（相对第三期的增量）

- 新数据面：`data/projects.json`（＋同步暂存 `data/projects.staging.json`），由值守经两条新 CLI 命令写。
- 创建链路加一维：表单下拉 → 请求记录加 `project` → 注入带项目对象 → 新会话落在选定项目 → `register --request` 把 project 写进 agent 记录 → 通讯录按项目分组。
- 注册链路加一步：新 agent 按 register 输出的建议自己把会话标题改成 `<name>@link`。
- 不动：router 路由、接线、唤醒、群聊、删除、请求状态机、令牌与全部防御链。

## 5. 关键机制

### 5.1 项目注册表

`data/projects.json`：

```json
{"synced_at": 1796107096.0,
 "projects": [{"title": "link_anything", "project_id": "9a441417-…", "source_server_id": "local"}, …]}
```

- 只收 source_server_id 为 `local` 的项目：远端会话的 Bash 够不着本地数据根，`register --request` 的本地路径在远端无法执行——远端项目的 agent 链路另期设计（配合第二步 171docker）。
- 读方三处：快照（表单下拉）、请求校验（标题精确匹配）、注入渲染（标题换 project 对象）。
- 写方一处：值守同步（5.2）。过期判定：正本 mtime 距今超过 `PROJECTS_STALE`（3600 秒）。

### 5.2 值守同步

- 触发（gate 渲染注入时，Python 侧判定，2026-12-01 评审后补）：注册表缺失或过期，**且距上次同步尝试超过 600 秒**（全局尝试标记 `data/projects.attempt.json`，gate 注入同步块的同時写下）→ 本轮注入的最前面多一段同步块，固定模板。两点由这个标记一并保证：①安静轮次也放行（只有同步块不拦）——否则没有待办没有名单的系统里注册表永远建不起来，表单只剩"默认"；②值守反复失败时退避（不再每分钟空烧一轮模型），且同一时刻只有一个部门在同步。

```
先做项目清单同步，三步：
第 1 步：调用 ListProjects。
第 2 步：对返回的每一个项目，用 Bash 运行一条命令（一项一条，参数照抄、整体带引号）：
"%s" "%s" projects-add "标题=projectId=sourceServerId"
第 3 步：全部运行完后，用 Bash 运行 "%s" "%s" projects-commit
```

- `projects-add "t=p=s"`：从右侧按 `=` 切两刀（标题可含 `=`，projectId/ssid 不可）；校验 title 非空、不超过 80 字、无换行，projectId 匹配 UUID 字符集，ssid 无空白；**ssid 非 local 的条目跳过并打印「已跳过远端项目 X」**（模板不筛，CLI 筛——小模型少一步判断）；追加进暂存，同标题后写覆盖先写；暂存文件超过 10 分钟视为上一轮残留，作废重建。
- `projects-commit`：暂存非空且全部合法 → 原子替换正本（目录锁＋replace_retry），写 synced_at，删暂存；否则报错、正本不动。
- 失败安全：值守抄错→校验拒→正本保持旧值→退避窗（600 秒）后重试；多个部门的值守同时同步由全局尝试标记收敛成亚秒级残余竞态（两个 gate 同秒都判到新鲜标记才撞；内容相同 last-wins 无害，最坏撞出部分注册表，1 小时内自愈）。
- 这两条命令与 register 同级开放（任何会话都能跑）：投毒的后果只是把会话建到别的项目，没有权限面损失。

### 5.3 表单与请求

- 快照增 `projects`（本地注册表的标题数组）；「添加成员」表单加「项目」下拉：第一项「默认（不选）」＋注册表标题（按注册表顺序）。
- 请求记录增可选 `project`（标题字符串）；`request_agent` 校验：给了就必须与注册表某标题精确匹配，否则 Invalid（「项目不在清单里……」）；不给＝默认档。注册表尚未建立时，下拉只有默认项，任何项目名都被拒——功能先行降级，等值守第一次同步成功。

### 5.4 注入与建会话

- render_jobs 的 agent 块：请求带 project 且注册表查得到 → 指令改为「project 参数原样传 `{"kind":"app","projectId":"…","sourceServerId":"…"}`」——**进注入的只有注册表换出的受控字面量，项目标题本身不进注入**（比 harness 更严：harness 名会进注入，项目标题连注入都不进）。
- 请求不带 project（含一切旧请求）→ 沿用现行「project 参数传你所在的项目（可用 ListProjects 查到）」。默认档因此＝值守所在的项目——CreateSession 必须带 project，建不出真「无项目」的会话；应用把这类会话显示在「任务」区（用户观察，§9 观察项不阻塞）。
- 请求带 project 但注册表已查不到（项目此后在应用里被删）→ 该块整段不渲染，请求留在 claimed；界面「进行中的操作」可见其挂起，操作者取消或等下轮同步后重发。
- harness 块与 archive 块不变：新部门的值守会话仍建在创建它的值守所在的项目，本期不动。

### 5.5 注册与 agent 记录

- `register --request` 从请求记录读 project：有则写入 agent 记录，无则不落字段。
- 记录无 project 字段的 agent 在通讯录归「默认」组。手工 `register --name` 不加 `--project`（裁定 7）。
- 存量：main/timer 已于 2026-12-01 手补 `project: link_anything`。

### 5.6 会话改名 `<name>@link`

- 新 agent 的注入模板（manual 与 auto 两版）各加一步：注册完成后，「按 register 输出最后一行的建议，调用 RenameSession 工具把本会话标题改为建议值，然后结束本轮」。模板本身仍不含表单值；名字经 CLI 输出进新会话**自己的**上下文——与现状同级别（register 本来就打印名字）。
- `register` 输出末尾加一行：「建议：调用 RenameSession 工具把本会话（sess_xxx）标题改为 <name>@link。」（会话 ID 取 ZCODE_SESSION_ID 环境变量；手工注册路径同样打印——存量 agent 也能照做）。
- 主路径＝新会话自改（**2026-12-02 实测定谳：spike 会话自己调 RenameSession 把标题改成 `spike@link`，返回 applied**——主路径成立，备选不再需要）；备选 A＝值守建完会话后代改（名字经 CLI 输出进值守上下文，仍不进模板）；备选 B＝不做自动改名、值守建立步骤文档写明手工改名。实施第一步收 spike 结果后定。
- 改名失败是纯外观降级：注册已完成、功能无损，标题保持自动名。
- 存量已改：main@link、timer@link（2026-12-01）。

### 5.7 通讯录与快照

- 快照的 agents 项增 `project`；页面在部门块内按项目分子组：注册表顺序、「默认」殿后——记录的 project 不在注册表里（项目此后被删、或撞出部分注册表）的也归「默认」；值守行仍在部门级，不进项目组。
- 群聊页不动：连线决定分组，与项目无关。

### 5.8 auto 档

- 机制一字不改：探索当前工作目录的仓库→总结→`caps --add` 自我声明。项目选择让「当前工作目录」变成选定项目的工作区，代言人名副其实。
- 第三期冒烟遗留的「声明了 2 条 vs 模板建议 3~8」仍按第三期 §10 留给操作者验收时定。

### 5.9 防注入（延续第三期 §5.7）

- 自由文本表单值（名字/说明/能力）依旧一个字不进任何模板。
- 项目标题进数据（请求/记录/快照）但**不进注入**；进注入的只有注册表换出的对象字面量（projectId=UUID 字符集、sourceServerId、kind——全受控）。
- 注册表由值守从 ListProjects 搬运（应用数据，非表单数据），CLI 端逐条校验字符集与长度。

## 6. 数据形状

- `data/projects.json`：`{"synced_at": float, "projects": [{"title": str, "project_id": str, "source_server_id": "local"}]}`（只含本地项目）。
- `data/projects.staging.json`：同 projects 数组，无 synced_at；commit 成功即删。
- 请求记录：agent 类增可选 `project`（str，注册表标题）；harness/archive 类不变。
- agent 记录：增可选 `project`（str）；缺省＝通讯录「默认」组。
- 快照：增 `projects`（标题数组）；agents 各项增 `project`（可空）。

## 7. 边界与故障

- 同步失败（值守抄错、校验拒、commit 没跑）：暂存作废、正本保持旧值；表单继续用旧清单；下轮仍过期会重试。
- 注册表从未建立（值守一直没同步成）：下拉只有「默认」；任何项目名请求被拒；链路其余不受影响。
- 请求的项目在应用里被删：渲染跳过、请求留 claimed、界面可见挂起；操作者取消，或等同步后重发。
- 改名失败：纯外观降级，注册与投递不受影响。
- 旧数据兼容：无 project 字段的请求与记录走默认路径/默认组（快照与渲染宽容读取，与第三期同风格）。
- 远端项目：注册表不收；选不到。
- 注册表投毒：后果限「会话建到别的项目」，无权限面损失。
- MAX_BODY 维持 8192：project 至多增约 100 字节，余量足够。

## 8. 非目标与后续

- 不做：项目级权限或接线（拓扑与项目正交）；群聊的项目维度；新部门值守的项目选择；改单个 agent 项目的 CLI（`set-project`，后续迭代）；远端项目的 agent；应用侧边栏的分组规则（不可控）。
- 后续：远端项目链路（与第二步 171docker 合并设计）；一期遗留的「从界面直接和 agent 说话」等照旧。

## 9. spike 与观察项（实施第一步收口）

- 已完成（2026-12-01）：跨项目 CreateSession（changan，成功，工作目录正确）；跨会话 RenameSession（main@link/timer@link，成功）。
- **已完成（2026-12-02）：新会话自改名**——spike 会话（changan 项目、build 模式）经操作者批准后，自己调 RenameSession 把标题改为 `spike@link`，返回 applied。5.6 主路径定谳，备选作废。
- 观察项（只能用户看）：spike 会话在侧边栏归「任务」还是 changan 项目——只影响「你在哪找到它」，不影响任何机制，不改设计。

## 10. 验收

- 自动测试（计划逐任务 TDD）：store 的注册表读写/暂存/原子换/过期判定/projects-add 校验与远端跳过；wake 的注入渲染（带对象/默认/项目失踪跳过/同步块出现条件）；ops 的请求校验（精确匹配/不存在拒绝）；cli 的 register 写 project＋改名建议输出、projects-add/commit；ui 的快照增项与表单校验；e2e 的带项目请求→注入含对象→register 落 project。
- 真机冒烟（temp LINK_DATA）：带项目建 agent 全链——会话真落在选定项目、auto 总结选定仓库、自改名成功、通讯录按项目分组。
- 操作者步骤（连同第三期欠的五步一起走）：带项目建一个真 agent、看它在侧边栏的归属；不选项目建一个、确认走默认。

### 验收记录（2026-12-02，实施会话执行）

自动部分全过：388→431 测试＋126 子测试（八个派发任务各过任务级评审，整分支终审「With fixes」→修复波→范围复审零开放项）。

真机冒烟（2026-12-02，临时 LINK_DATA＋真值守，全链通过）：

- **同步链**：真值守按注入模板跑真实 ListProjects→逐项 `projects-add`→`projects-commit`；冒烟根的注册表落 5 个本地项目（aspice、link_anything、changan、model_surgery、专利相关），两个远端项目按设计跳过，中文标题全程无恙。
- **创建链**：curl 经 UI 服务器提交「添加成员」（smoke4、auto 档、project=changan，注册表精确匹配通过）→ 认领 → 注入渲染含 changan 真 projectId 的对象字面量 → 真值守 CreateSession 一次成功，**新会话真落在 changan 项目、工作目录＝changan 仓库**。
- **注册链**：新会话（build 模式，首 Bash 经操作者批准一次）自跑 `register --request`——agent 记录带 `project: changan`、欢迎信已投；探索 changan 仓库自我声明 **7 条能力**（落在模板建议的 3~8 区间）并经 run_once 落 caps＋回执；按 register 输出的建议行自调 RenameSession 改名 **`smoke4@link`** 成功。
- **页面数据**：快照 `projects` 与 `agents[].project` 齐备（smoke4 归 changan 组、请求全销账）。
- spike 定谳（2026-12-02）：新会话自改名可行（独立 spike 会话实测 applied，§5.6 主路径成立，备选作废）。
- 冒烟会话与 spike 会话均归档，冒烟台与临时服务器已清。
- 生产复核（2026-12-02 晚，autoperm 上线后，生产数据）：值守经生产注册表代建 ap2（auto 档、project=changan）——会话落在 changan 项目（projectId 与注册表一致、工作目录 `…\agent\changan`）、在役 router（17:16:41 启动）处理的注册记录带 `project: changan`、自改名 `ap2@link`，全程零点击（见 autoperm spec §6）；当晚早些时候在役的 zhuanli（专利相关，22:06 已删）同样经值守代建并带 project。ap2 测完已删。

留给操作者：①§9 观察项（CreateSession 建的会话在侧边栏归「任务」还是 changan）；②带项目的界面实操验收（上列操作者步骤，连同第三期 §10 欠的五步）。

## 11. 裁定清单（我的决定，可推翻）

1. 默认档＝值守所在的项目（现行注入文案不动）：CreateSession 必须带 project，建不出「无项目」会话；显示在「任务」区是应用行为，不是 link 的选择。
2. 注册表只收 local 项目；远端链路另期设计。
3. 同步节奏＝注册表缺失或超过 1 小时未更新、**且距上次尝试超过 600 秒**（全局标记 `projects.attempt.json`，注入时写下：退避＋同一时刻只有一个部门在同步，见 5.2）才注入同步块；同步＝逐项 `projects-add`＋`projects-commit`；暂存 10 分钟阈值区分轮次。
4. 项目标题不进注入；进注入的只有注册表换出的对象字面量。
5. 通讯录子组顺序＝注册表顺序、「默认」殿后。
6. 改名主路径＝新会话自改（spike 定谳；备选：值守代改或纯手工）。
7. 手工 register 不加 `--project`；要改存量 agent 的项目，等后续 `set-project`（本次 main/timer 已手补）。
8. 多部门值守并发同步＝亚秒级残余竞态（全局尝试标记收敛；内容相同 last-wins 无害，最坏部分注册表 1 小时内自愈）——原"纯无害竞态"的表述经 2026-12-01 评审修订。
