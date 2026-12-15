"""新建与删除 harness 的流程：ops.request_harness 写下的建 harness 请求由 start_create
起的守护线程执行——本机确认装了 link 就停在「贴话」；对面的按 连接→探明与命名→部署→
等同步→贴话 走，那一步没走过去就把 failed＝那一步、note＝原因写回请求（请求留在原地：
对话框显示原因，关掉对话框即取消，点「重试」从断点接上——机器已就绪的直接从等同步
开始）。确认删除（ops.harness_delete）写下的 kind=harness-delete 请求由 start_delete_watch
起的守护线程监视——每两秒看一眼「登记与请求都没了」才算删完（对面部门再卸钩子、把
机器记录放回 idle）；界面进程退出时线程跟着没了，下次启动由 resume 续做。贴出去的两段
话在 opening_text／leave_text：对面的新 ZCode 会话照着跑 doorkeeper-join 凭令牌登记，
守护会话照着跑 doorkeeper-leave 凭令牌注销。flow_views 把在途的两类请求整成快照的
harness_flows 段（界面的流程列表用，Task 12）。

线程里只做编排：ssh 一律经 link.remote 的函数（deps 注入假件，测试不碰真机），机器记录
只写界面进程的那组字段（machines.update_machine）。顶部只 import 标准库与 link.dept、
link.machines——link.ops、link.remote、link.wake 在函数内 import（ops 要 import flows 做
harness_retry，顶层互 import 会成环），与 remote.py 模块头写明的纪律一致。
"""
import sys
import threading
import time
import traceback
from pathlib import Path

from link import machines
from link.dept import LOCAL, dept_id, dept_of_record, dept_split, norm_machine

# 新建流程的五步（请求的 step 字段取值）：贴话是本机与对面共同的停留点，就位由对面的
# doorkeeper-join 完成（请求在那里销账，step 不再往前走）
CREATE_STEPS = ('key', 'deploy', 'sync', 'paste', 'join')
# 删 harness 请求的三步（界面上显示用；监视线程不看它——登记与请求的消失才是完成）
DELETE_STEPS = ('leave', 'uninstall', 'stop')
# 界面上显示的步骤名
STEP_LABELS = {'key': '连接', 'deploy': '部署', 'sync': '同步', 'paste': '贴话', 'join': '就位'}
# 弹出部署公钥的窗口之后，最多等这么久免密登录变通，每这么久测一次
KEY_WAIT = 600.0
KEY_POLL = 2.0
# 删除监视线程每这么久看一眼登记与请求
WATCH_POLL = 2.0
# 对面卸钩子失败后的重试间隔：机器不在线时每次 ssh 先等 ConnectTimeout（10 秒）超时，
# WATCH_POLL 两秒一轮没有意义
UNINSTALL_RETRY = 30.0


def _deps(override=None) -> dict:
    """run_create／cancel 的依赖字典：键与缺省值在这里一栏——测试注入假件（不跑真的
    ssh），函数体内一律经 deps 取用。"""
    from link import remote   # 函数内 import（模块头注明的纪律）
    d = {'test_login': remote.test_login,
         'pop_key_deploy': remote.pop_key_deploy,
         'probe': remote.probe,
         'install_remote': remote.install_remote,
         'posix_probe': remote.posix_probe,
         'install_remote_posix': remote.install_remote_posix,
         'uninstall_remote': remote.uninstall_remote,
         'new_key': remote.new_key,
         'key_has_passphrase': remote.key_has_passphrase,
         'sleep': time.sleep,
         'now': time.time}
    if override:
        d.update(override)
    return d


def machine_label(machine) -> str:
    """机器的显示名：'local'（或缺省）给这台机器自己的名字，别的原样。"""
    from link import ops   # 函数内 import（模块头注明的纪律）
    machine = norm_machine(machine)
    return ops.this_machine() if machine == LOCAL else machine


def hook_paths_for(store, machine) -> tuple:
    """贴出去的命令要用的一对路径 (python, cli)：本机取安装记录（没装过 link 抛
    RuntimeError——先在仓库里运行 install），对面取机器记录里部署时探到的（部署之前
    还没有——同样抛 RuntimeError：硬给 (None, None) 会把 "None" 拼进贴出去的命令）。"""
    if norm_machine(machine) == LOCAL:
        from link import remote   # 函数内 import（模块头注明的纪律）
        paths = remote.hook_paths()
        if paths is None:
            raise RuntimeError('本机还没安装 link：在仓库里运行 install')
        return paths
    rec = machines.get_machine(store, machine) or {}
    py, cli = rec.get('python'), rec.get('cli')
    if not py or not cli:
        raise RuntimeError('机器记录里没有对面的安装信息：%s' % machine)
    return py, cli


def _is_source(store, machine) -> bool:
    """那台机器是不是 ssh 项目源（机器记录 kind='source'）：贴话用 source 版模板。
    本机（'local' 或缺省）永远不是。"""
    if norm_machine(machine) == LOCAL:
        return False
    return (machines.get_machine(store, machine) or {}).get('kind') == 'source'


def opening_text(store, machine, harness, token) -> str:
    """贴给那台机器上新 ZCode 会话的开场白（对话框里的一段话）：首句点明是哪台机器
    哪个部门的守护会话，第 1 步的 doorkeeper-join 带 machine、harness 与登记令牌。
    source 机器用没有 CronCreate 的 source 版模板（后台挂等 doorkeeper-wait）。"""
    from link import wake   # 函数内 import（模块头注明的纪律）
    py, cli = hook_paths_for(store, machine)
    if _is_source(store, machine):
        return wake.opening_prompt_harness_source(machine_label(machine), machine, harness,
                                                  token, py, cli)
    return wake.opening_prompt_harness(machine_label(machine), machine, harness, token, py, cli)


def set_step(store, rid, step, note=''):
    """把流程推进到 step（顺带清掉上一次的 failed 与原因）。"""
    store.update_request(rid, step=step, note=note, failed=None)


def fail(store, rid, step, note):
    """那一步没走过去：failed＝step、note＝原因写回请求；请求不删，给对话框显示原因。"""
    store.update_request(rid, step=step, note=note, failed=step)


def start_create(store, rid, deps=None) -> threading.Thread:
    """起守护线程跑 run_create（界面进程不等它）：线程名带请求编号，好认。"""
    t = threading.Thread(target=_create_main, args=(store, rid, deps),
                         name='link-harness-create-%s' % rid, daemon=True)
    t.start()
    return t


def _create_main(store, rid, deps):
    """流程线程的兜底：run_create 没接住的异常（多半是 bug）打到界面进程的 stderr，并
    尽量把异常首行写进请求；fail 自己再抛就只剩打印。线程绝不能带崩界面进程。"""
    try:
        run_create(store, rid, deps)
    except Exception as e:   # noqa: BLE001  兜底就是要接住一切
        traceback.print_exc()
        try:
            rec = store.request_any(rid)
            step = rec.get('step') if isinstance(rec, dict) else None
            first = traceback.format_exception_only(type(e), e)
            fail(store, rid, step if step in CREATE_STEPS else CREATE_STEPS[0],
                 '内部错误：' + (first[0].strip() if first else '原因不明'))
        except Exception:   # noqa: BLE001
            traceback.print_exc()


def _pick_key(store, rid, d) -> str:
    """没指定密钥时挑一把：~/.ssh 里现成的第一把（id_ed25519 优先），一把都没有就
    现建 link_ed25519；选定的私钥路径记回请求，重试不再重挑。"""
    from link import remote   # 函数内 import（模块头注明的纪律）
    names = remote.pubkey_choices()
    name = ('id_ed25519' if 'id_ed25519' in names
            else names[0] if names else d['new_key']())
    key = str(remote.ssh_dir() / name)
    store.update_request(rid, key=key)
    return key


def _wait_for_sync(store, rid, machine, d):
    """对面③等同步——机器记录的 last_sync 不早于 deployed_at 才算对面上拿到了中心的全量。
    router 不在线时把原因写在请求上（只写一次），一直等、不超时。请求中途没了返回
    'gone'，同步到了返回 None。"""
    while True:
        rec = store.request_any(rid)
        if rec is None:
            return 'gone'
        mrec = machines.get_machine(store, machine) or {}
        deployed = mrec.get('deployed_at') or 0.0
        last = mrec.get('last_sync')
        if isinstance(last, (int, float)) and last >= deployed:
            return None
        if not store.router_alive() and rec.get('note') != 'router 不在线':
            # 同一个原因只写一次：这一秒一轮的等待整晚会把请求文件反复落盘几千次
            store.update_request(rid, note='router 不在线')
        d['sleep'](1.0)


def run_create(store, rid, deps=None) -> str:
    """新建 harness 的流程，返回停在的那一步（'paste' 或 'failed'；请求中途没了给
    'gone'）。machine_kind == 'source' 时交给 _run_create_source（ssh 项目源：连接→
    POSIX 探环境→stdin 送代码包部署→等同步→贴话）。deps 注入远端依赖（见 _deps）。
    其余步骤：①本机确认装了 link，停在贴话；
    ②对面①连接：挑定密钥、免密不通就弹部署公钥的窗口；③探环境：新机器按对面的
    计算机名现取名字、落机器记录；④那台机器上已有这种 harness 就拦下；⑤对面②部署；
    ⑥对面③等同步：机器记录的 last_sync 不早于 deployed_at 才算对面拿到了正本；
    ⑦停在贴话。SshError／ValueError／OSError 落到那一步的 fail；其余异常往上抛
    （流程线程的兜底接，不吞）。每个会写机器记录的步骤（落记录、部署）之前再查一次
    请求，被取消了就返回 'gone'——cancel 打不断在跑的线程，只把窗口缩到一步之内。"""
    d = _deps(deps)
    from link import ops, remote   # 函数内 import（模块头注明的纪律）
    rec = store.request_any(rid)
    if rec is None:
        return 'gone'                      # 请求中途没了（已登记或已取消）：无事可做

    # 第 1 步：本机——确认本机装了 link（贴出去的命令要它的 python 与 cli），停在贴话。
    # 注意 machine 为 None（新电脑，还没探到名字）不是本机：走下面的对面流程
    machine = rec.get('machine')
    if rec.get('machine_kind') == 'source':
        return _run_create_source(store, rid, d)
    if isinstance(machine, str) and norm_machine(machine) == LOCAL:
        try:
            hook_paths_for(store, LOCAL)
        except RuntimeError as e:
            fail(store, rid, 'paste', str(e))
            return 'failed'
        set_step(store, rid, 'paste')
        return 'paste'

    # 第 2 步起：对面机器。重试时机器已就绪且钩子已装的，直接从第 6 步（等同步）接上
    step = 'key'
    try:
        mrec = machines.get_machine(store, machine) if machine else None
        if not (isinstance(mrec, dict) and mrec.get('phase') == 'ready'
                and mrec.get('hooks_installed')):
            host, port, key = rec.get('host'), rec.get('port'), rec.get('key')
            problem = ops._ssh_target_problem(host, port, key)
            if problem:
                # 手改坏的记录（host 以 - 开头会被 ssh 当选项之类）：在用之前再拦一道，
                # 不让它走到 ssh
                fail(store, rid, 'key', problem)
                return 'failed'
            if not key:
                key = _pick_key(store, rid, d)
            if not d['test_login'](host, port, key):
                if not Path(key).is_file():
                    # 半套密钥（~/.ssh 里只剩 .pub，私钥没了）：不查的话 ssh-keygen 解不开
                    # 会被 key_has_passphrase 误报成「有口令」——先把真话写上去
                    fail(store, rid, 'key', '只有公钥没有私钥：%s' % Path(key).name)
                    return 'failed'
                if d['key_has_passphrase'](key):
                    fail(store, rid, 'key', '这把密钥有口令，换一把或去掉口令')
                    return 'failed'
                # 免密不通又没有口令：弹窗口让操作者亲手在对面上部署公钥（密码只过
                # 操作者的手），窗口开着这边每隔 KEY_POLL 秒测一次，KEY_WAIT 秒仍不通
                # 才算失败。标题是固定的「link：部署公钥」——host 曾被拼进标题、随后进
                # cmd 的命令行，& 一类元字符会把命令行撕开（ops._ssh_target_problem 已把
                # 白名单外的 host 拦在门外，这里不再拼它是第二道）
                d['pop_key_deploy'](host, port, remote.read_pubkey(Path(key).name),
                                    title='link：部署公钥')
                deadline = d['now']() + KEY_WAIT
                while not d['test_login'](host, port, key):
                    if d['now']() >= deadline:
                        fail(store, rid, 'key', '窗口被关掉或密码没输对：点「再弹一次」')
                        return 'failed'
                    d['sleep'](KEY_POLL)
            # 第 3 步：探环境。新机器现取名字（对面的计算机名规范化）并落机器记录；
            # 连过的机器同样探一次（部署要用）
            info = d['probe'](host, port, key)
            if machine is None:
                if store.request_any(rid) is None:
                    return 'gone'      # 探环境花的时间里被取消：收手，机器记录不落
                slug = machines.machine_slug(info.get('computer') or '')
                problem = machines.slug_problem(slug, host, ops.this_machine(), store)
                if problem:
                    fail(store, rid, 'deploy', problem)
                    return 'failed'
                if machines.get_machine(store, slug) is None:
                    machines.new_machine_record(store, slug, host, port, key)
                store.update_request(rid, machine=slug)
                machine = slug
            # 第 4 步：那台机器上已有这种 harness 就拦下（正在建的这条自己不算）
            if ops.harness_taken(store, machine, rec.get('harness'), skip=rid):
                fail(store, rid, 'deploy', '那台电脑上已经有 zcode 了')
                return 'failed'
            # 第 5 步：对面②部署（install_remote 里面会送便携版 Python、装钩子、自检）
            step = 'deploy'
            if store.request_any(rid) is None:
                return 'gone'          # 部署最花时间、也最不该在取消之后照样做完：先查一次
            set_step(store, rid, 'deploy')
            d['install_remote'](store, machine, info=info)
        # 第 6 步：对面③等同步
        step = 'sync'
        set_step(store, rid, 'sync')
        gone = _wait_for_sync(store, rid, machine, d)
        if gone:
            return gone
        # 第 7 步：停在贴话——贴出去的那段话由界面对话框经 opening_text 显示
        set_step(store, rid, 'paste')
        return 'paste'
    except remote.SshError as e:
        fail(store, rid, step, e.reason)
        return 'failed'
    except (ValueError, OSError) as e:
        fail(store, rid, step, str(e))
        return 'failed'


def _run_create_source(store, rid, d) -> str:
    """ssh 项目源的新建流程：连接（挑密钥、免密不通直接失败——不弹公钥窗口）→ 探明
    POSIX 环境与命名 → 部署（install_remote_posix）→ 等同步 → 停在贴话。机器名由
    请求给定（来源名字的规范化），探环境后不再改。返回停在的那一步。"""
    from link import ops, remote   # 函数内 import（模块头注明的纪律）
    rec = store.request_any(rid)
    if rec is None:
        return 'gone'
    machine = rec.get('machine')
    step = 'key'
    try:
        if not isinstance(machine, str) or not machine:
            fail(store, rid, 'key', '记录里没有机器名')
            return 'failed'
        host, port, key = rec.get('host'), rec.get('port'), rec.get('key')
        problem = ops._ssh_target_problem(host, port, key)
        if problem:
            fail(store, rid, 'key', problem)
            return 'failed'
        slug = machines.machine_slug(machine)
        mrec = machines.get_machine(store, slug) if slug else None
        if mrec is not None:
            # 同一请求的重试／续做：只有自己刚落的 source 记录（同 kind、同 host）能接上；
            # 别的情况（撞名）仍按新建请求的约定拒掉
            if not (isinstance(mrec, dict) and mrec.get('kind') == 'source'
                    and mrec.get('host') == host):
                fail(store, rid, 'deploy', '已有同名机器：%s' % slug)
                return 'failed'
            if mrec.get('phase') == 'ready' and mrec.get('hooks_installed'):
                # 已就绪且钩子已装：不再登录／探测／重装，直接从等同步接上
                step = 'sync'
                set_step(store, rid, 'sync')
                gone = _wait_for_sync(store, rid, machine, d)
                if gone:
                    return gone
                set_step(store, rid, 'paste')
                return 'paste'
        if not key:
            key = _pick_key(store, rid, d)
        if not d['test_login'](host, port, key):
            fail(store, rid, 'key', 'ssh 连接不通：请先在本机终端确认能免密 ssh 到该目标')
            return 'failed'
        info = d['posix_probe'](host, port, key)
        if store.request_any(rid) is None:
            return 'gone'
        if mrec is None:
            problem = machines.slug_problem(slug, host, ops.this_machine(), store)
            if problem:
                fail(store, rid, 'deploy', problem)
                return 'failed'
            if machines.get_machine(store, slug) is not None:
                fail(store, rid, 'deploy', '已有同名机器：%s' % slug)
                return 'failed'
            # 先定下步名再落记录：两次写之间出错也记在「部署」步，重试按 source 记录接上
            step = 'deploy'
            machines.new_machine_record(store, slug, host, port, key, kind='source')
            machines.update_machine(store, slug, computer=info.get('host') or '',
                                    python=info['python'],
                                    cli=info['home'] + '/.link_anything/link/cli.py',
                                    config=info['config'], python_version=info.get('pyver') or '',
                                    phase='deploying')
        step = 'deploy'
        if store.request_any(rid) is None:
            return 'gone'
        set_step(store, rid, 'deploy')
        d['install_remote_posix'](store, slug, info=info)
        step = 'sync'
        set_step(store, rid, 'sync')
        gone = _wait_for_sync(store, rid, machine, d)
        if gone:
            return gone
        set_step(store, rid, 'paste')
        return 'paste'
    except remote.SshError as e:
        fail(store, rid, step, e.reason)
        return 'failed'
    except (ValueError, OSError) as e:
        fail(store, rid, step, str(e))
        return 'failed'


def cancel(store, rid, deps=None) -> bool:
    """取消一条建 harness 请求：删请求；机器记录在且不是本机的，卸对面的钩子（失败只
    记日志——取消不因卸载失败而失败）并把记录放回 idle。那个部门已有值守登记的例外
    （R40）：这个 harness 其实已经就位（对面上 doorkeeper-join 办完了，中心这份请求
    却因「中心改过＋对账重推」还活着）——只删请求，不卸钩子、不放记录回 idle，那等于
    取消一个正在跑的 harness。不是 harness 请求返回 False。
    登记的判读在删请求**之前**（Task 14 评审）：登记文件手改坏时 doorkeeper_of 抛
    ValueError——先删再读的话，异常上抛时请求已删、取消半完成。读不出（坏 JSON、被
    占着）按「不知道有没有登记」处理：走 R40 那一支（只删请求、不卸钩子——卸一个可能
    已就位的 harness 才是危险的），往 stderr 记一行。
    已知竞态：取消只删请求、不打断在跑的流程线程——弹窗开着时点取消，线程可能恰在部署
    中途把那一步走完；run_create 在每个会写机器记录的步骤之前再查一次请求（没了返回
    'gone'），把这个窗口缩到一步之内。"""
    d = _deps(deps)
    rec = store.request_any(rid)
    if not isinstance(rec, dict) or rec.get('kind') != 'harness':
        return False
    machine = rec.get('machine')
    remote_rec = bool(machine) and norm_machine(machine) != LOCAL and isinstance(
        machines.get_machine(store, machine), dict)
    registered = False
    if remote_rec:
        try:
            registered = store.doorkeeper_of(
                dept_id(norm_machine(machine), rec.get('harness'))) is not None
        except (ValueError, OSError):
            registered = True
            print('取消 %s：值守登记读不出（%s），按已就位处理：只删请求、不卸钩子'
                  % (rid, machine), file=sys.stderr)
    store.cancel_request(rid)
    if registered:
        return True   # R40：已就位的 harness 不动（见 docstring）
    if remote_rec:
        try:
            if not d['uninstall_remote'](store, machine):
                print('对面卸钩子失败（%s），留着下次清理' % machine, file=sys.stderr)
        except Exception as e:   # noqa: BLE001  卸不掉不算取消失败
            print('对面卸钩子失败（%s）：%s' % (machine, e), file=sys.stderr)
        try:
            machines.update_machine(store, machine, phase='idle', hooks_installed=False)
        except (ValueError, OSError) as e:
            print('机器记录放不回 idle（%s）：%s' % (machine, e), file=sys.stderr)
    return True


# ---- 删 harness：监视 kind=harness-delete 的请求，登记与请求都没了才算删完（Task 11）----

def leave_text(store, machine, harness, token, sessions, doorkeeper_sid) -> str:
    """贴给那个部门守护会话的收尾话（对话框里的一段话）：归档部门里每个 agent 的会话、
    删定时任务、跑 doorkeeper-leave 注销登记、最后归档它自己。sessions 只留过了
    valid_key 的（会话 ID 是受控值）；doorkeeper_sid 不合法时模板自己换成「对你自己
    这个会话」的说法。"""
    from link import wake   # 函数内 import（模块头注明的纪律）
    from link.ported import valid_key
    py, cli = hook_paths_for(store, machine)
    sessions = [s for s in sessions if valid_key(s)]
    if _is_source(store, machine):
        return wake.leave_prompt_harness_source(machine_label(machine), machine, harness, token,
                                                py, cli, sessions, doorkeeper_sid)
    return wake.leave_prompt_harness(machine_label(machine), machine, harness, token, py, cli,
                                     sessions, doorkeeper_sid)


def start_delete_watch(store, rid, deps=None) -> threading.Thread:
    """起守护线程跑 run_delete_watch（界面进程不等它）：线程名带请求编号，好认。"""
    t = threading.Thread(target=_delete_main, args=(store, rid, deps),
                         name='link-harness-delete-%s' % rid, daemon=True)
    t.start()
    return t


def _delete_main(store, rid, deps):
    """监视线程的兜底：run_delete_watch 没接住的异常（多半是 bug）打到界面进程的
    stderr。线程绝不能带崩界面进程。"""
    try:
        run_delete_watch(store, rid, deps)
    except Exception:   # noqa: BLE001  兜底就是要接住一切
        traceback.print_exc()


def uninstall_and_idle(store, machine, deps=None, log_prefix='') -> bool:
    """删除收尾共用的两步（run_delete_watch 的完成段与 resume 的补做线程）：卸掉对面的
    钩子（uninstall_remote），成功才把机器记录放回 idle（phase='idle'、hooks_installed=
    False）。卸不掉（对面不在线、hooks off 退出码非 0）只往 stderr 记一行（log_prefix
    打头——删除监视线程带上「删除监视 <编号>」，启动补做不带）、机器记录不动，返回
    False：监视拿它隔 UNINSTALL_RETRY 再试，补做拿它放弃（下次启动再补）。
    update_machine 抛的（记录读不出、形状不对）同样只记一行、记录不动。"""
    d = deps if deps is not None else _deps()
    from link import remote   # 函数内 import（模块头注明的纪律）
    tag = '%s：' % log_prefix if log_prefix else ''
    try:
        if not d['uninstall_remote'](store, machine):
            print('%s对面卸钩子没成（%s）：hooks off 退出码非 0' % (tag, machine), file=sys.stderr)
            return False
    except remote.SshError as e:
        print('%s对面卸钩子没成（%s）：%s' % (tag, machine, e), file=sys.stderr)
        return False
    try:
        machines.update_machine(store, machine, phase='idle', hooks_installed=False)
    except (ValueError, OSError) as e:
        print('%s机器记录放不回 idle（%s）：%s' % (tag, machine, e), file=sys.stderr)
    return True


def run_delete_watch(store, rid, deps=None) -> str:
    """删除 harness 的监视：每 WATCH_POLL 秒看一眼该部门的值守登记与那条请求，两个都
    没了才算删完（守护会话跑 doorkeeper-leave 经同步回来，或操作者点了兜底）。只少登记
    （请求被兜底删掉、登记还在）不算：继续等用户贴话。本机部门到此为止；对面部门再经
    uninstall_and_idle 卸对面的钩子、把机器记录放回 idle（卸不掉只记一行日志，隔
    UNINSTALL_RETRY 再看——卸钩子可以推迟到界面下次打开）。不超时：用户可能隔很久才
    贴话。请求读出来缺 machine 或 harness（手工改坏——它对不上令牌、销不了账）打印
    异常返回 'gone'，别死循环；请求一进来就不在（无从知道盯哪个部门）同样 'gone'。
    deps 注入 sleep 与 uninstall_remote（见 _deps）。返回 'done' 或 'gone'。"""
    d = _deps(deps)
    watch_dept = None
    while True:
        rec = store.request_any(rid)
        if rec is None and watch_dept is None:
            print('删除监视 %s：请求不在，也没有部门可盯，退出' % rid, file=sys.stderr)
            return 'gone'
        if rec is not None:
            machine, harness = rec.get('machine'), rec.get('harness')
            if not isinstance(machine, str) or not machine or not isinstance(harness, str) or not harness:
                # 只打编号与缺的字段名：整条记录含登记令牌（贴话模板里的那把），不能进
                # 界面进程的 stderr
                bad = ', '.join(name for name, value in (('machine', machine), ('harness', harness))
                                if not isinstance(value, str) or not value)
                print('删除监视 %s：请求缺 machine 或 harness（缺 %s）' % (rid, bad), file=sys.stderr)
                return 'gone'
            watch_dept = dept_id(norm_machine(machine), harness)
        try:
            reg = store.doorkeeper_of(watch_dept)
        except (ValueError, OSError):
            reg = {}   # 登记读不出（手改坏、被占着）：当作还在，下一轮再看——坏文件不结束监视

        if rec is None and reg is None:          # 登记与请求都没了：删除完成
            machine = dept_split(watch_dept)[0]
            if machine != LOCAL:
                if not uninstall_and_idle(store, machine, d, log_prefix='删除监视 %s' % rid):
                    d['sleep'](UNINSTALL_RETRY)   # 卸不掉下一轮再看：机器不在线时 ssh 自己要等超时
                    continue
            return 'done'
        d['sleep'](WATCH_POLL)


def resume(store, deps=None) -> list:
    """界面启动时的续做（上次界面进程退出时，流程与监视线程跟着没了），返回重新起监视
    的删 harness 请求编号（按 id 排序）。三件事：①每条在途的 harness-delete 请求重新起
    监视线程；②kind=harness、step 还卡在 key／deploy／sync 且没有 failed 的建 harness
    请求——流程线程没把它们送到位就退了——标成 failed＝那一步（对话框显示原因，点
    「重试」接着做；机器已就绪的从等同步接上）；③钩子还挂着、那台机器却已经没有任何
    link 的踪迹的（_backfill_uninstalls）——上次删除的收尾（卸钩子）没做完界面就退了
    ——每台起一个一次性线程补做。①②的 deps 不往下传：监视线程在界面进程里用默认依赖
    （真 sleep、真 ssh）；③收 deps（测试注入假 uninstall_remote）。自己不抛：单条请求
    或单台机器的异常打印后继续下一条。"""
    ids = []
    for rec in store.pending_requests():
        try:
            if rec.get('kind') == 'harness-delete':
                start_delete_watch(store, rec['id'])
                ids.append(rec['id'])
            elif (rec.get('kind') == 'harness'
                  and rec.get('step') in ('key', 'deploy', 'sync')
                  and not rec.get('failed')):
                store.update_request(rec['id'], failed=rec['step'],
                                     note='中断了，点「重试」接着做')
        except Exception:   # noqa: BLE001  一条续做失败不拖垮其余的
            traceback.print_exc()
    try:
        _backfill_uninstalls(store, deps)
    except Exception:       # noqa: BLE001  同上：一段续做失败不拖垮其余的
        traceback.print_exc()
    return sorted(ids)


def _backfill_uninstalls(store, deps) -> None:
    """resume 的第三件事：找出「钩子还挂着、机器上却什么都不剩」的机器，每台起一个
    一次性线程补卸（_cleanup_main）。「什么都不剩」＝没有值守登记（doorkeepers/ 里没有
    落在它上面的）、没有 agent（dept_of_record 落在它上面的一条没有）、也没有在途的
    建 harness 请求（norm_machine 是它的）——三样有任何一样都说明删除还在进行或还没
    开始，收尾不是这里的事。"""
    for mrec in machines.list_machines(store):
        try:
            machine = mrec.get('machine')
            if not mrec.get('hooks_installed') or not isinstance(machine, str) or not machine:
                continue   # 钩子本来就没装（或记录手改得连自己是谁都不知道）：没什么可收尾
            if any(rec.get('machine') == machine for rec in store.list_doorkeepers()):
                continue   # 值守登记还在：删除还在进行，监视线程盯着它
            if any(dept_split(dept_of_record(rec))[0] == machine for rec in store.list_agents()):
                continue   # 那台机器上还有 agent：不是删除的收尾
            if any(rec.get('kind') == 'harness' and norm_machine(rec.get('machine')) == machine
                   for rec in store.pending_requests() + store.claimed_requests()):
                continue   # 新建还在途：流程线程的事，收尾要等它做完
            threading.Thread(target=_cleanup_main, args=(store, machine, deps),
                             name='link-harness-cleanup-%s' % machine, daemon=True).start()
        except Exception:   # noqa: BLE001  一台机器的判断出错不拖垮其余的
            traceback.print_exc()


def _cleanup_main(store, machine, deps):
    """补做线程的兜底：uninstall_and_idle 没接住的异常（多半是 bug）打到界面进程的
    stderr。线程绝不能带崩界面进程。"""
    try:
        uninstall_and_idle(store, machine, deps)
    except Exception:   # noqa: BLE001  兜底就是要接住一切
        traceback.print_exc()


# ---- 快照的 harness_flows 视图（Task 12：ui.snapshot 调）----

def _s(value, default=''):
    """记录里的一个文字字段钉成字符串：缺失或 None 用 default，别的类型转成字符串。
    请求文件里手改坏过什么类型都可能有（JSON 的 NaN 读成 float）——快照要一直是合法
    JSON，页面拿到的字段类型也要固定。"""
    if value is None:
        return default
    return value if isinstance(value, str) else str(value)


def flow_views(store, ts=None) -> list[dict]:
    """快照的 harness_flows 段：pending 与 claimed 里 kind 是 harness／harness-delete 的
    每条请求一块 {'id', 'kind', 'machine', 'harness', 'steps', 'text'}，按 id 排序（ts
    与 snapshot 的签名对齐，这里用不上时间）。steps 是界面上的步骤 [{'key', 'state',
    'note'}]：请求的 step 之前 done、之后 todo，当前步 failed＝请求的 failed 时是
    failed、否则 now；note 只当前步带（请求上记的原因）。新建：machine 归一是本机给
    ('paste', 'join') 两步（本机不用连、不用部署），对面给 CREATE_STEPS 五步；step 停在
    paste 且没失败时 text 是 opening_text。删除：本机只有 ('leave',)（卸钩子与停机交给
    监视线程），对面 DELETE_STEPS，text 是 leave_text。两段贴话都要读 hook_paths（本机
    的安装记录、对面的机器记录）——还没装时它抛 RuntimeError（R3）：text=None、当前步
    的 note 换成异常文字，快照不能因为一段贴话 500。没有编号的坏请求（手改掉 id）不出
    块：页面指不回它。R37 起每块多带 host（请求记录里的 ssh 目标，没有给 None——新电脑
    还在连接时机器名没探到，页面拿它显示「<host> · 连接中」），并把 machine 钉成 None
    或非空字符串（手改成数字／NaN 的按 None，快照不混进怪类型；步骤的判法不变——不是
    非空字符串就当不在本机）。"""
    views = []
    for rec in store.pending_requests() + store.claimed_requests():
        kind = rec.get('kind')
        if kind not in ('harness', 'harness-delete'):
            continue
        rid = rec.get('id')
        if not isinstance(rid, str) or not rid:
            continue
        machine = rec.get('machine')
        if not isinstance(machine, str) or not machine:
            machine = None   # R37 的钉型：缺失、空串或怪类型都按「还没探到名字」下发
        rec_host = rec.get('host')
        host = rec_host if isinstance(rec_host, str) and rec_host else None
        is_delete = kind == 'harness-delete'
        if is_delete:
            keys = ('leave',) if norm_machine(machine) == LOCAL else DELETE_STEPS
        else:
            local = isinstance(machine, str) and norm_machine(machine) == LOCAL
            keys = ('paste', 'join') if local else CREATE_STEPS
        step = rec.get('step') if rec.get('step') in keys else keys[0]
        failed, note = rec.get('failed'), _s(rec.get('note'))
        steps = []
        for i, key in enumerate(keys):
            if key == step:
                state, item_note = ('failed' if failed == step else 'now'), note
            else:
                state, item_note = ('done' if i < keys.index(step) else 'todo'), ''
            steps.append({'key': key, 'state': state, 'note': item_note})
        text = None
        if is_delete or (step == 'paste' and not failed):
            try:
                if is_delete:
                    sessions = rec.get('sessions')
                    text = leave_text(store, machine, _s(rec.get('harness')), _s(rec.get('token')),
                                      sessions if isinstance(sessions, list) else [],
                                      rec.get('doorkeeper_sid'))
                else:
                    text = opening_text(store, machine, _s(rec.get('harness')), _s(rec.get('token')))
            except RuntimeError as e:
                text = None
                for item in steps:   # 当前步的 note 给异常文字：对话框停在原因上，不算内部错误
                    if item['state'] in ('now', 'failed'):
                        item['note'] = str(e)
        views.append({'id': rid, 'kind': kind, 'machine': machine, 'harness': _s(rec.get('harness')),
                      'host': host, 'steps': steps, 'text': text})
    views.sort(key=lambda v: v['id'])
    return views
