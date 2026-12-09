# 无头 Chrome 触发 Windows 4625 锁屏——根因与修复（2026-12-09）

## 背景

本机（ZHUANZ，账户 kang，本地账户、有密码）自 2026-12-01/02 起反复被 Windows 账户锁定策略锁屏（10 次失败／10 分钟→锁 10 分钟）。安全日志显示每次拉起无头 Chrome 后 chrome.exe 进程以 kang／本机＋一个错误密码调 `LogonUser`（4625：0xC000006A、类型 2、Advapi）。link 的测试夹具（`tests/uichrome.py`，原 wbchrome 同理）每跑一个用例类就开一个全新临时 profile，因此一跑测试就被锁。

## 根因（2026-12-09 自写调试器探针实锤＋Chrome 158.0.8127.108 源码核对）

- Chrome 的密码管理器在**每个全新 profile 首次启动**时做一次"设备再认证可用性自检"（`chrome/browser/device_reauth/win/device_auth_availability_checker_win.cc`），落到 `chrome/browser/password_manager/password_manager_util_win.cc` 的 `CheckBlankPasswordWithPrefs`：用**空密码**调 `LogonUserW(用户名, L".", L"", LOGON32_LOGON_INTERACTIVE, LOGON32_PROVIDER_DEFAULT)` 判断"Windows 密码是否为空"。密码非空→必失败→4625。
- 结果缓存进 **Local State**（`password_manager.os_password_blank` bool、`password_manager.os_password_last_changed` int64 µs-since-1601）；`pref_last_changed > 0 且 last_changed <= pref_last_changed` 时**跳过探测**。故：老 profile（缓存已写）从不触发；新 profile 必触发一次。
- 探针证据：浏览器主进程启动后约 0.6 s 命中 `advapi32!LogonUserW`，参数 user='kang' domain='.' **password_len=0**；调用方返回地址 `chrome.dll+0x2625c63`，反汇编见到直方图名 `password_manager.os_password_blank`／`os_password_last_changed` 与源文件路径 `..\..\chrome\browser\password_manager\password_manager_util_win.cc`（CHECK 行 198=GetPasswordLastChanged）。浏览器进程内无任何第三方注入模块；chrome.dll 不经导入表调 LogonUser（运行时解析）。
- 该路径**无功能开关**（无 BASE_FEATURE），`--disable-features` 不可用。这是 Chromium 的设计缺陷（用会产生失败审计的 LogonUser 探空密码，撞上账户锁定策略就锁人）——另附上游报告草稿。

## 目标

- link 仓库内：拉起无头 Chrome 的测试夹具不再触发 4625。
- 可防复发的回归检查。
- （附加）link 仓库外同类工具同修；Chromium 上游报告草稿。

## 非目标

- 不改锁定策略（`net accounts`）——用户裁定保持 10/10/10。
- 不在 link 里改 Chromium 行为本身（无开关可关）；上游修复另走报告。
- 不动界面／夹具其它行为。

## 方案取舍

- **A（选定）：夹具播种 Local State。** 新 profile 落地前写入 Chrome 自己查完会存的两个值（`os_password_blank=false`、`os_password_last_changed=现在+30 天`）→ `need_recheck` 判假 → 永不探测。数学上对新 profile 恒成立（种子写于启动当刻，永远新于"密码上次修改时间"），改密码也不影响。合并后全仓库只剩 `tests/uichrome.py` 一个 Chrome 拉起点，帮手本就在该文件，故 helper 与调用点都放这里，不开新模块。
- B（弃）：seed 内联无函数——回归检查没有可测对象。
- C（弃）：等 rm-workbuddy-bridge 合并再修——已合并，前提消失。
- 曾考虑 `--disable-features`：不存在对应开关。曾考虑改锁定阈值：用户裁定不动。

## 决策点

- seed 只在 `Local State` **不存在**时写（非新 profile 不覆盖 Chrome 自己的缓存）；重复调用幂等。
- 时间戳 +30 天、`blank=false`：与"查过且密码非空"的诚实缓存一致。
- 回归测试放新文件 `tests/test_uichrome.py`（对齐 test_cdp.py 惯例），纯文件操作、不拉 Chrome。

## 验收标准

1. `tests/test_uichrome.py` 三条用例绿；全量套件绿。
2. 探针（升级为 DEBUG_PROCESS 全树调试，断点覆盖 advapi32 LogonUser*／sspicli LsaLogonUser）带 seed 连跑 3 批：**0 命中**；live 4625 采集日志 0 条新增 kang 事件（采集器有漏采，只作旁证，探针命中数为准）。
3. 真实夹具路径（全量套件里的 test_ui_page 会真拉 Chrome）在上述验证中同样无事件。

## 验收记录（2026-12-09 回填）

- **形状修正（关键一课）**：首版 seed 写"平铺点号键＋JSON 数字"，批次 A 全树仍 1 命中（root 进程、`chrome.dll+0x2625c63`、空密码 len=0）。让 Chrome 干净退出（CDP `Browser.close`）后读它重写的 Local State 才发现：这两个 pref **嵌套在 `"password_manager"` 字典下，且 int64 时间戳被存成十进制字符串**——JSON 数字超过 32 位整型会被解析成 double，`base::ValueToInt64` 拒收 → `GetInt64` 得 0 → `need_recheck` 恒真。改成"嵌套字典＋字符串"后通过。该实验成本 1 次失败计数（live 日志 15:58:08）。
- **探针验收（判据＝全树 DEBUG_PROCESS 断点命中数，live 采集器只作旁证）**：
  - 批次 B（嵌套＋字符串 seed）：**全树 0 命中**；
  - 批次 C：0 命中，live 无新增；
  - 批次 D：0 命中，live 无新增（全程 live 最后一条仍为 15:58:08）。
- **回归测试**：`tests/test_uichrome.py` 3 条（形状／未来时间戳／已存在不覆盖）全绿。
- **全量套件**：`python -m unittest discover -s tests -t .` → **Ran 902 tests in 322.335s，OK（skipped=1）**；期间 test_ui_page 经夹具真拉 Chrome，live 采集日志零新增。
- **外部工具**：`~/.agents/skills/draw-figures/scripts/html2png.py` 补同款 seed，真机截图成功（saved 403x92）且 live 无新增。
- **上游报告草稿**：`docs/chromium-bug-4625-draft.md`（提交前需在 issues.chromium.org 查重）。
- 探针与运行日志保留在 `%TEMP%\link4625_probe`（dbgprobe.py＋probe_report_*＋run_chrome_*.log＋password_manager_util_win.cc），其余临时脚本已删；Chrome 后续升级如重引入探测可用同一探针复验。
