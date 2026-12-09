# 移除 WorkBuddy 桥（设计）

日期：2026-12-09
状态：待批准

## §1 背景与目的

WorkBuddy 桥是 2026-12-01/02 落地的功能：把桥装成 ZCode 可选模型 `workbuddy:chat`（本地
anthropic-messages 网关，127.0.0.1:8765），对话骑 link 队列，由 CDP 驱动 WorkBuddy 网页发问、
把答案还原成 markdown 回给 ZCode。当时做它是因为公司要求消耗 WorkBuddy 的 token。

**这个要求已经不存在了**（用户 2026-12-09 言明），桥没有继续存在的理由。本设计把桥从
link_anything 里连根移除：代码、界面、测试、生产数据、机器侧注册，全都不留。

## §2 目标 / 非目标 / 反目标

**目标**
1. main 上不再有任何桥的代码、接线、界面页签与测试；
2. 本机生产根（`~/.link_anything/data/`）不再有桥的数据残留；
3. ZCode 供应商配置里不再注册 `workbuddy-bridge`／`workbuddy:chat`；
4. 全量测试保持绿，删掉桥之后其余功能行为不变。

**非目标**
- 不动 ask／路由／多机同步／托盘等与桥无关的部分；
- 不给"将来的桥"留任何共用口子（需求源头已消失，用户已裁定彻底不用）；
- 不清理对端机器（内网机等）上可能存在的镜像残留——那是另一台机器的部署，另案处理。

**反目标（怎样算失败）**
- 删了代码却留下空壳（比如桥接页签还在但读不到数据）；
- 机器侧清理误伤同步机制状态（`sync/` 下的文件）或无关数据。

## §3 路线与取舍

只有一条成立的路：**一次性净删除**——一个分支上删净代码与测试，机器侧清理作为验收步骤
跟上。理由与被否的路线：

- **分期删（先摘接线、后删文件）**：没有收益，桥的各部分没有独立存活的价值，一次删完
  反而避免中间态测试双份维护。
- **留代码、只在配置后隐藏**：与"不需要了"矛盾，还白付每次 router 挂载与全量测试的成本。
- **删代码、留 UI 桥接页签**：页签是第五期专为本桥建的（状态条＋开关＋问答记录＋事件），
  桥没了它就是空壳，一并删，三页签变两页签（通讯录｜工作流）。

## §4 代码移除清单（main 活代码）

### 4.1 整文件删除（4 模块＋1 界面脚本）

| 文件 | 行数 | 内容 |
|---|---|---|
| `link/bridge.py` | 392 | 骑 link 队列的宿桥线程（B 形态） |
| `link/bridgegw.py` | 563 | anthropic-messages 模型网关＋ask 回路 |
| `link/wbcdp.py` | 468 | CDP 驱动 WorkBuddy 网页（发问/侧栏回切/降级塞 ctx） |
| `link/wbmark.py` | 258 | HTML→markdown 还原器 |
| `link/static/bridge.js` | 138 | 桥接页签脚本 |

### 4.2 接线点拆除

- **`link/router.py`**：挂桥与网关线程（`_mount` 懒加载 `bridge/bridgegw/wbcdp`）、serve 收尾
  的 `BRIDGE_JOIN_TIMEOUT`、`bridge.json` 读法（`_bridge_conf`/`_bridge_on`/`_bridge_port`）、
  `BRIDGE_CONF_NAME`/`BRIDGE_DEFAULT_PORT`、模块头注释里的桥描述。
- **`link/cli.py`**：`link bridge` 子命令整支（无参看状态/on/off/model[--remove]）、
  `_cmd_bridge`、`bridge_model_install`、`PROVIDER_ID`/`MODEL_ID`/`_provider_config_path`、
  从 router 的桥配置导入、`operator_cmds` 元组里的 `'bridge'`。
- **`link/ops.py`**：`set_bridge`（界面开关的处理函数）及从 router 的桥配置导入。
- **`link/store.py`**：`SERVICE_SID_PREFIX = 'link-bridge-'` 常量与注释。
- **`link/wake.py`**：服务侧适配器过滤（会话 ID 以 `SERVICE_SID_PREFIX` 开头的不叫）及
  对应导入——生产记录删净后（§5）该过滤不再有对象。
- **`link/ui.py`**：`bridge` 导入、`/api/bridge/toggle` 端点、`_bridge_section`/`_bridge_config`
  等桥接页只读数据装配、`bridge.json`/`bridge-conv.json` 的宽容读法（若确系两文件专用）、
  `STATIC_TYPES` 里的 `'bridge.js'`。
- **`link/static/index.html`**：`tab-bridge` 按钮、`pane-bridge` 整页、`bridge.js` 引用。
- **`link/static/contacts.js`**：仅注释里 "workbuddy 等别的类型" 的措辞更新（逻辑是通用的
  harness 删除断言，不动逻辑）。

### 4.3 测试

**整文件删除（13 个）**：`test_bridge.py`(529)、`test_bridgegw.py`(973)、`test_wb_acceptance.py`(146)、
`test_wbcdp.py`(192)、`test_wbchat.py`(124)、`test_wbmark.py`(47)、`test_wbws.py`(82)、
夹具 `wbchrome.py`(149)、`wbhelpers.py`(142)、`tests/html/mock_chat.html`。

**散布引用清理**：`test_router.py`（桥/网关的假类与 patch）、`test_cli.py`
（`bridge_model_install` 用例）、`test_ops.py`（`set_bridge` 用例）、`test_wake.py`
（服务 sid 过滤用例）、`test_ui.py`/`test_ui_page.py`（以 `harness='workbuddy'` 注册的夹具——
**测通用 harness 行为的改用别的 harness 名保留，测桥行为的随桥删**）。

### 4.4 文档

- `docs/architecture.html`（未提交）：删掉"桥接"一张图，重新生成 `architecture.png`；
- 历史文档保留不动：`2026-12-01-workbuddy-model-bridge-design.md`、对应 plan、其他 spec 里
  提到桥的段落（它们记录的是当时的事实）。

### 4.5 规模与 50% 线

净删约 4300 行（代码 1819＋测试 2374＋接线散布）。接线文件删改占比预检：
`ui.py` 67/1576≈4%、`router.py` 38/327≈12%、`cli.py` 27/1322≈2%——**没有任何单文件触及
AGENTS.md 的 50% 重构线**，全部按原文件就地删改。

## §5 生产数据与机器侧清理（本机）

顺序有讲究：**摘模型注册必须趁装好的那份还有 `--remove` 命令时做**（删净后的构建没有这条
命令了）。全部删除先备份到带日期的备份目录。

1. **备份**：下列文件与 `~/.zcode/v2/provider_config.json` 拷入备份目录（如
   `~/.link_anything/backup-2026-12-09-bridge/`）。
2. **摘模型注册**：用当前装好的那份跑 `link bridge model --remove`，核对
   `provider_config.json` 里 `workbuddy-bridge` 供应商已精确摘除（若命令报漂移拒改，按它
   给的手动三步做）。
3. **删数据根残留**（`~/.link_anything/data/`，勘察已列全 29 处命中）：
   - `bridge.json`、`log/bridge.log`；
   - `agents/workbuddy.json`、`agents/workbuddy-gw.json`（桥的两个服务身份）；
   - `archive/workbuddy/`、`archive/workbuddy-gw/` 整目录（17＋6 个归档记录）；
   - `caps/workbuddy.json`；
   - `edges/workbuddy__workbuddy-gw.json`、`edges/workbuddy-gw__workbuddy.json`；
   - `inbox/workbuddy-gw/` 整目录。
4. **明确不动**：`sync/CQCA202018948.json`（同步机制状态，误改伤同步；对端镜像残留另案）、
   `log/` 下其他日志。
5. **兜底搜索**：删后全数据根（除 `log/`）再搜 `workbuddy` 与 `link-bridge-`，应零命中。
6. **生产副本**：桥线程随下次部署＋router 重启自然消失（部署走用户既有流程，install 用
   Python312 全路径）；重启时机与用户对表。

## §6 验收

1. 全量测试绿（当前基线 1103，删后数量下降属预期，报告删后数字）；
2. 仓库内 `grep -ri "workbuddy"` 除历史文档（spec/plan）外零命中；
3. §5 兜底搜索零命中；
4. 自动验收由我执行（备份→摘注册→删文件→复查）；仅两处留用户目检：
   ZCode 模型列表里 `workbuddy:chat` 消失、界面通讯录不再出现 workbuddy 组。
5. 部署后 bridge 线程不再挂载（router 日志无桥启动行）。

## §7 裁定清单（我拍的板，可纠正）

| # | 裁定 | 理由 |
|---|---|---|
| 1 | UI 桥接页签连根删，三页签变两页签 | 页签专为本桥而建，无桥即空壳（用户未反对） |
| 2 | `SERVICE_SID_PREFIX`＋wake 过滤一并删 | 生产记录删净后过滤无对象；不给未来桥留口子 |
| 3 | 桥的历史记录（archive/edges/inbox 等）随身份一并备份后删 | "全面移除"含数据；备份保底可找回 |
| 4 | `sync/CQCA202018948.json` 不动 | 同步机制状态，误改伤同步；对端另案 |
| 5 | 测通用 harness 行为的 workbuddy 夹具改名保留 | 那些测试测的不是桥 |
| 6 | 历史 spec/plan 文档保留 | 它们是事实记录，不是活代码 |
| 7 | 摘模型注册先于一切删除 | 删净后的构建没有 `--remove` 命令 |
| 8 | CDP 通用层（wbws.py 全文＋wbcdp 的 CDPError/ConnectError/find_page/CDPPage＋wbhelpers 的 FakeWSServer）搬 `tests/cdp.py`，不陪葬 | 页面测试夹具 uichrome 用着它；桥删后生产不再驱动 Chrome，测试是唯一消费者——生产不留无消费者的代码（计划期勘察补发现） |
