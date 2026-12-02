# link_anything agent 默认完全访问（auto-allow）设计

> 2026-12-02。状态：待批准。小改动（短设计）。
> 机制已经一次性质 spike 实测（2026-12-02，临时会话免批准跑通 echo 后清理）：PreToolUse 钩子返回 allow 决策即可绕过 build 模式的隐形批准。

## 1. 意图与为什么

界面/值守代建的 zcode agent，新会话第一次用 Bash 会停在**隐形批准**上（build 模式默认），操作者必须打开会话点一次——验收流程里每建一个 agent 都要人来一下。用户要求：**link 建的 agent 默认"完全访问"，不再点**。

## 2. 机制（实测事实）

- 钩子事件 `PreToolUse` 的输出 JSON：`{"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow"}}` → 该次工具调用直接放行，不再弹批准（spike 会话实测）。
- 钩子 payload（实测）：`{"cwd", "hookEventName", "mode"（"build"）, "riskLevel", "sessionId", "sideEffectScope", "timestamp"}`——**有 sessionId、没有工具名和命令内容**（工具选择靠 matcher；钩子内部无法按命令内容放行）。
- 静默退出 0＝"passes"＝正常权限流程不变。

## 3. 设计

- `cli.py` 的 hook 增 `PreToolUse` 分支，判定顺序：
  ① 本会话是注册过的 link agent（`agent_by_session`）或登记过的值守（`doorkeeper_by_session`）→ 输出 allow 决策；
  ② 否则有**预登记标记**（`data/preagents/<sessionId>.json`，含时间戳、10 分钟有效）→ allow；
  ③ 都没有 → 静默退出 0（一切会话的权限行为零变化）。
- 标记由**已有的 UserPromptSubmit 钩子**写：prompt 以固定开场白开头（`你是 link_anything 的 agent。`——manual/auto 两版共用；值守两版开场白另配前缀）→ 写标记并顺手清掉过期标记。开场白是逐字固定的模板，会话首条 prompt 即它。
- 鸡生蛋就此解掉：新会话第一次 Bash（register/doorkeeper-join）发生在注册之前，靠标记放行；注册落库后由 ① 接管。
- `hooks_on`/`hooks_off` 给 config 注册/移除 PreToolUse 条目（process 形态，照现有两条）。
- 钩子任何异常都吞掉、按 ③ 处理（判断失败宁可走正常权限流程，绝不制造噪声或把别人卡死）。

## 4. 边界与安全

- **非 link 会话零变化**（③ 静默通过）。
- 用户已知悉并拍板执行的安全代价：**接线即信任**——完全访问＋消息驱动＝接线里的任何 agent 发消息都能让这台机器上的 agent 跑任意命令；此前"开一下点一次"的人肉闸门（ui-3 spec §5.7）由本设计移除。残余面：任何能向新会话发首条 prompt 的路径（值守 CreateSession、SendToSession）若逐字复刻开场白也能触发预登记——但能发 prompt 的本来就能控制会话内容，不是新增边界。
- 成本：每次工具调用多起一个 Python 进程（现有 PostToolUse 同款×2）；值守巡检每轮若干工具调用，开销可接受。
- 主检出 `link/cli.py` 是活代码：worktree 改、合并后生效（与历期同规矩）。

## 5. 非目标

- 不给粒度（allow＝该会话全部工具放行；不做按命令/按工具白名单——payload 里也没有命令内容可判）。
- 不改用户自己会话与全局权限设置。
- 不做"撤销/暂停开关"以外的运营面（要停就 `hooks off` 或删 PreToolUse 条目）。

## 6. 验收

- 自动：hook 三分支（注册 agent/值守放行、新鲜标记放行、其余静默）、标记 TTL 与懒清理、开场白前缀匹配（manual/auto/值守两版）、异常吞掉按静默、hooks_on/off 增删条目。
- 真机：带项目建一个 agent，全程无人点批准（注册→探索→caps→改名一条龙）。

### 验收记录（2026-12-02，实施会话执行）

- 自动部分全过：618→629 测试＋126 子测试（任务级评审一轮＋修复轮——allow JSON 补尾随换行对齐 spike 实测形状〔Windows 文本模式实际管道字节＝`\r\n`，子进程断言钉 `os.linesep`〕＋marker 日志标签；复审零开放）。
- 真机冒烟（2026-12-02，临时 LINK_DATA＋钩子临时指向 worktree 代码）：值守 CreateSession 建 changan 会话后，**全程零点击**——会话状态始终 running（从未 needs_attention），预登记标记按设计落 `data/preagents/`，`register --request` 无人批准入队、记录带 project=changan、欢迎信已投；auto 档探索 changan 仓库自我声明 8 条能力并落库；按建议行自改名 `ap1@link`。冒烟会话已归档、冒烟台与临时钩子指向已清。
- 生产装载路径：合并后主检出 `hooks on`（config 三事件全部指向主检出 cli.py）即为常驻状态。
- 更正（2026-12-02 晚复核应用日志）：冒烟期间（钩子临时指向 worktree，17:49:14–17:58:52）**生产值守并没有被拦**——值守会话的钩子命令路径在会话创建时就绑定为主检出，日志显示窗口内 17:58:14 的巡检照常认领请求并代建了 zhuanli。受影响的是窗口期内**新建**的会话（见末条）。
- 生产验证（2026-12-02 晚，钩子已指回主检出后）：经界面同一条 `ops.request_agent` 入队 ap2（auto 档、project=changan），**全程零点击**——请求 21:28:59 入队→值守 21:29:25 认领→21:29:42 会话建立、标记落生产 `data/preagents/`→21:30:25 注册（记录带 project=changan）→21:33:10 声明 7 条能力→21:33:22 改名 `ap2@link`；应用日志 29 次工具调用＝29 次 `hook.run.allowed`（source `config.PreToolUse.0.0`）、0 次 `tool.permission.resolved`。测完经 `ops.delete_agent` 删除，值守归档会话、请求销账。
- 在役 router 免重启（判定依据）：serve 进程 17:16:41 启动，晚于它导入的全部模块（router/store/wake/ops/ui，10:04:53）；autoperm 只改 cli.py，serve 进程不导入它，钩子每次都是新进程。
- 教训——冒烟窗口期的遗留：窗口内 17:58:19 建成的会话 zhuanli 按本节机制**绑定了 worktree 路径**：当次零点击成立（标记落在 worktree 数据根的 `preagents/`），但其后钩子不注入（18:02 被唤醒后靠自己跑 `inbox` 才取到信）、标记 10 分钟过期后重新要批准，只能删除重建（该会话 22:06 已归档销账）。此后凡改 config 的冒烟，前后都按应用日志 `session_create.completed` 核对窗口期内建出的会话，link agent 一律重建。
