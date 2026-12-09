# 计划：无头 Chrome 4625 锁屏修复（2026-12-09）

spec：`docs/superpowers/specs/2026-12-09-headless-chrome-4625-fix-design.md`。小改动，四个任务。

## Task 1：seed 函数与夹具接入（tests/uichrome.py）

- 新增模块级 `seed_os_password_cache(user_data_dir)`：`Local State` 不存在时写入
  `{"password_manager.os_password_blank": false, "password_manager.os_password_last_changed": <now+30d µs1601>}`；
  已存在直接返回。json／time／Path 该文件均已 import。
- `UiChromeCase.setUpClass` 在 `mkdtemp` 之后、`Popen` 之前调用一行。
- 50% 重写规则不适用：本任务是新增函数＋一行调用。

## Task 2：回归测试（tests/test_uichrome.py，新文件）

三条用例（纯文件操作，不拉 Chrome）：
1. `test_seeds_future_cache_in_fresh_dir`——新目录播种后 Local State 含两键、blank 为 False、
   时间戳 > 现在 µs1601＋29 天（need_recheck 恒假）。
2. `test_leaves_existing_local_state_alone`——目录里已有 Local State（预置带标记的 JSON）时
   seed 后逐字节不变。
3. `test_reseed_after_chrome_writes_is_noop`——播种后模拟 Chrome 重写缓存（换值），再 seed，
   文件仍逐字节不变（幂等／不覆盖）。

Run: `python -m unittest tests.test_uichrome -v`

## Task 3：探针验证（仓库外，Temp\link4625_probe\dbgprobe.py）

- 升级 chrome 模式为 DEBUG_PROCESS 全树调试：每个子进程的 CREATE_PROCESS／LOAD_DLL 事件同样
  在 advapi32!LogonUserW/ExW/ExExW＋sspicli!LsaLogonUser 下 INT3，退出时清钩子。
- chrome 模式启动前 import 仓库的 `tests.uichrome.seed_os_password_cache` 对临时 profile 播种
  （用生产代码本身验证）。
- 连跑 3 批：每批断言 0 命中；批间读 live 采集日志确认无新增 kang 事件。临时 profile 用完即删。

## Task 4：全量套件＋收尾

- `python -m unittest discover -s tests -t .` 全绿。
- 附加交付：draw-figures／agent-anything 的无头截图 helper 补同款 seed；Chromium 上游报告草稿。
- 验收记录回填 spec；Temp 探针目录清理（报告要点先抄进 spec）。
