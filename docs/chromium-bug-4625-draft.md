# Draft: Chromium bug report — blank-password LogonUserW probe at startup generates 4625 audit events and can trigger Windows account lockouts

> 提交前请先在 https://issues.chromium.org 搜 “LogonUser blank password 4625” / “account lockout LogonUser” 确认没有重复；本网络环境检索受限，未能穷尽。
> 组件建议：UI>Browser>Passwords（或 Security）。附件可补：调试器抓的调用栈截图、4625 事件 XML。

---

**Title:** Chrome calls LogonUserW with an empty password on every launch of a fresh profile, generating Windows 4625 failed-logon audit events (can trigger account lockout)

**Summary**

On Windows, Chrome's device-reauth availability check calls `LogonUserW(currentUser, L".", L"", LOGON32_LOGON_INTERACTIVE, LOGON32_PROVIDER_DEFAULT)` to test whether the current Windows account has a blank password. On accounts that DO have a password this always fails with `STATUS_WRONG_PASSWORD` (0xC000006A), and every failure is audited by Windows as a failed logon (Event ID 4625, logon type 2, logon process "Advapi") and **counts toward the interactive account lockout policy**. The result is cached in Local State, so this happens **once per brand-new profile** — which makes every automation that launches Chrome with a temporary profile (tests, CI, screenshot tools, headless drivers) silently consume the machine's failed-logon budget. On a workstation with a typical lockout policy (10 bad attempts / 10 min), ~10 fresh-profile launches lock the user's desktop for 10 minutes. There is no UI and no visible prompt; the user only sees their session get locked.

**Affected version / platform**

- Chrome 158.0.8127.108 (stable, Windows x64), Windows 11 Pro (build 26300), local (non-domain) account with a password.
- The code dates back to at least 2013 (`chrome/browser/password_manager/password_manager_util_win.cc`); the startup trigger path (`chrome/browser/device_reauth/win/device_auth_availability_checker_win.cc`) is newer. Not a recent regression, but increasingly hit by automation.

**Repro**

1. Windows account with a password; account lockout policy configured (e.g. `net accounts`: threshold 10, window/duration 10 min); "Audit logon events: Failure" on (default on workstations).
2. Launch Chrome headless with a brand-new profile dir:
   `chrome.exe --headless=new --user-data-dir=%TEMP%\fresh1 --no-first-run about:blank`
3. Within ~1 s, the browser process generates Security event 4625 for the current user: status 0xC000006D, substatus 0xC000006A (wrong password), logon type 2, logon process Advapi, authentication package Negotiate.
4. Re-launching with the *same* `--user-data-dir` does NOT reproduce (result cached in Local State). Every *new* profile dir reproduces once.
5. Attach a debugger and break on `advapi32!LogonUserW`: arguments are `user="<current user>"`, `domain="."`, `password=""` (zero-length), `logonType=2`, `provider=0`.

**Root cause**

Call chain (Chrome 158.0.8127.108):

`DeviceAuthAvailabilityCheckerWin::CanAuthenticateWithBiometricOrScreenLock()` → `AuthenticatorWin::CanAuthenticateWithScreenLock()` → `password_manager_util_win::CanAuthenticateWithScreenLock(g_browser_process->local_state())` → `DeviceAuthenticationPresent()` → `CheckBlankPassword()` → `CheckBlankPasswordWithPrefs()` in `chrome/browser/password_manager/password_manager_util_win.cc`:

```cpp
// Attempt to login using blank password.
DWORD logon_result =
    LogonUser(username_view.data(), L".", L"", LOGON32_LOGON_INTERACTIVE,
              LOGON32_PROVIDER_DEFAULT, &handle);
...
blank_password = (logon_result || last_error == ERROR_ACCOUNT_RESTRICTION);
```

The intent is to detect "no password configured" (blank passwords log on but with `ERROR_ACCOUNT_RESTRICTION`). For accounts WITH a password the call fails with `ERROR_LOGON_FAILURE`, and Windows audits it as 4625 — there is no way to suppress that from the caller. Confirmed against the shipped binary: a whole-tree debugger capture shows exactly one hit per fresh profile, in the browser process only (children never call), from `chrome.dll+0x2625c63` in `GetPasswordLastChanged`/`CheckBlankPasswordWithPrefs` (line ~198 / the `LogonUser` call site); UMA strings `password_manager.os_password_blank` / `password_manager.os_password_last_changed` are referenced by the enclosing function.

The cache lives in **Local State** (not profile Preferences): `password_manager.os_password_blank` (bool) and `password_manager.os_password_last_changed` (int64, serialized as a decimal **string**, nested under a `"password_manager"` dictionary). Recheck is skipped only when `pref_last_changed > 0 && last_changed <= pref_last_changed` (`last_changed` = now − `NetUserGetInfo` password age). So the very first launch of each new user-data-dir always probes.

**Impact**

- Any tool that launches Chrome with throwaway profiles consumes the account's failed-logon budget invisibly; with standard lockout policies the user's interactive session gets locked repeatedly. This hit us through browser-automation fixtures and headless screenshot tooling (each test class = one fresh profile = one 4625; two test-suite runs ≈ 10 events = 10-minute desktop lockout).
- Enterprises running Chrome automation (testing, PDF/screenshot pipelines, data pipelines) on machines with lockout policies will see unexplained account lockouts correlated with Chrome automation.

**Suggested directions** (non-prescriptive)

1. Defer the probe: don't run the availability check at startup for fresh profiles; probe lazily only when device re-auth is actually about to be needed (the UI that requires it doesn't exist in headless anyway).
2. Detect "blank password" without a logon attempt (e.g., SAM/`NetUser*` query of account flags, or Windows APIs that don't produce failed-logon audits).
3. At minimum, document/gate the behavior: e.g., skip the probe under `--headless` or automation flags, and expose the cached state via enterprise policy.

**Workaround for affected tooling** (verified)

Before first launch of a throwaway profile, pre-seed Local State with the values Chrome itself would cache after a successful (non-blank) check — the recheck condition then never fires. Shape matters: nested dictionary + int64 serialized as a decimal string:

```json
{"password_manager": {"os_password_blank": false, "os_password_last_changed": "13443868687180225"}}
```

(µs since 1601; a JSON *number* does not work — large integers parse as double and `base::ValueToInt64` rejects them.)

Python snippet we ship in our fixtures:

```python
import json, time
from pathlib import Path

def seed_os_password_cache(user_data_dir):
    path = Path(user_data_dir) / 'Local State'
    if path.exists():
        return
    future = int((time.time() + 30 * 86400) * 1_000_000) + 11644473600000000
    path.write_text(json.dumps({
        'password_manager': {
            'os_password_blank': False,
            'os_password_last_changed': str(future),
        },
    }), encoding='utf-8')
```

Verified on 158.0.8127.108: with the seed, a whole-tree debugger run (browser + all child processes, breakpoints on `advapi32!LogonUserW/LogonUserExW/LogonUserExExW` and `sspicli!LsaLogonUser`) shows **zero** hits across three consecutive fresh-profile launches; without the seed, exactly one hit in the browser process per fresh profile.
