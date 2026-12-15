"""数据层：注册表、有向边、四路队列、唤醒请求队列、收件箱、归档、spool、路由器心跳、
能力项（caps/）、提问登记（asks/）、提问方的本地记录（outbox/）与请求目录（requests/：
可视化界面写 pending，巡检闸门认领进 claimed，值守执行后消费）、值守登记（doorkeepers/
<harness>.json：每个部门一份，构造时把旧的单份 doorkeeper.json 迁给 zcode 部门）、项目
注册表（projects.json：agent 项目归属清单，add 进 projects.staging.json 暂存、commit 原子
换正本，projects.attempt.json 是同步退避标记）。数据根里有 machine.json 的是对面机器：
它的心跳写 hb/（不动 agents/）、别的机器的项目注册表在 machines/<机器>/projects.json、
sync/ 留给数据同步——这三个目录只记路径，写入方按需建。

全部落文件；写操作持目录锁；控制消息（welcome/bounce/notice）用确定性 id，
配合 deliver 的同名跳过，router 崩溃重放天然幂等（见 SDD ledger 预检裁定）。
deliver 只投 agents/<名>.json 还在的名字：未注册（删掉的 agent 留下的邮件）不写、
记 log/deliver-drops.log 一行，孤儿文件不落盘。
processing/ 按队列分子目录（msgs/regs/topo/caps），reclaim 按源队列归还。
caps/ 与 asks/ 只有 router 写；outbox/<名字>/<提问编号>.json 是提问方自己记的（问过什么、哪几项的回答
已经交还），只有提问的那个会话读写。中心代答（from='link'、ok=False 的 answer）与提供方的回答一样
经 deliver 进提问方的收件箱。agent 侧对收件箱只认领、不投递：poll_inbox 整箱收走，
claim_answers 只认领属于某次提问的回答，别的消息原地不动。
"""
import json
import os
import re
import time
from pathlib import Path

from link.dept import LOCAL, dept_id, dept_of_record, dept_split
from link.ported import (
    locked,
    new_id,
    now,
    read_json,
    read_text_retry,
    replace_retry,
    valid_key,
    write_json,
)

MAX_BODY = 8000
# answer 通道单独放宽（2026-12-01 桥接设计 §6.13 定的值，沿用）；send/ask 仍 MAX_BODY
MAX_ANSWER_BODY = 32000
RESERVED_NAME = 'link'
QUEUE_KINDS = ('msgs', 'regs', 'topo', 'caps')
STOP_FILE = 'router.stop'
# agent 记录里没有 harness 字段（或它不是非空字符串）时算这个 harness。原定义在 ops.py：
# 值守记录按部门存之后 store 也要用（旧 doorkeeper.json 迁给这个部门），于是搬到本模块，
# ops 经 import 转发导出（老引用 ops.DEFAULT_HARNESS 不动）
DEFAULT_HARNESS = 'zcode'
# 预登记标记（preagents/<会话>.json）的有效期（秒）：兜新会话从开场白到注册落库的窗口，
# 也是"这份标记还算不算数"的判据（原在 cli.py；preagent_sessions 要用，搬到这里一份）
MARKER_TTL = 600.0

# 项目注册表（projects.json）的三个时间常数与标题上限：
# 正本过期阈（超过就该重新同步）、同步退避窗（两次尝试至少隔这么久，值守失败也不空烧）、
# 暂存新鲜期（超过就是上轮 add 中断留下的残留，作废重建）
PROJECTS_STALE = 3600.0
PROJECTS_SYNC_RETRY = 600.0
PROJECTS_STAGING_FRESH = 600.0
PROJECTS_TITLE_MAX = 80
# 严格 UUID（8-4-4-4-12 布局，36 位）：projectId 用；\A\Z 而非 ^$，尾随换行过不了
_UUID_RE = re.compile(r'\A[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-'
                      r'[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\Z')
# 项目条目的来源：本机 'local' 或远端源 remote:server:<小写 UUID>（严格格式）
SOURCE_ID_RE = re.compile(
    r'\A(?:local|remote:server:[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\Z')


def source_server_ok(value):
    """项目条目的 source_server_id 是否合法：'local' 或严格格式的 remote:server:<uuid>。"""
    return isinstance(value, str) and bool(SOURCE_ID_RE.match(value))


def _edge_file(a, b):
    return '%s__%s.json' % (a, b)


def _check_project_title(title):
    """项目标题的规矩：非空、不超过 PROJECTS_TITLE_MAX、不含换行。projects_add 的解析与
    projects_commit 的暂存校验共用这一条；不是字符串（手改过的暂存条目）同样不过。"""
    if not isinstance(title, str) or not title:
        raise ValueError('项目标题为空')
    if len(title) > PROJECTS_TITLE_MAX:
        raise ValueError('项目标题超过 %d 字：%r' % (PROJECTS_TITLE_MAX, title[:50]))
    if '\n' in title or '\r' in title:
        raise ValueError('项目标题含换行')


def _check_project_entry(entry):
    """一个暂存条目的校验（commit 换正本前的把关）：必须是带合法标题、严格 UUID 的
    project_id、且 source_server_id 合法（'local' 或严格格式的 remote:server:<uuid>）
    的对象，否则抛 ValueError。
    add 写进暂存的条目天然过检；过不了的是手改坏的那类——拦在这里，不进正本。"""
    if not isinstance(entry, dict):
        raise ValueError('暂存里有不成形的项目条目：%r' % (entry,))
    _check_project_title(entry.get('title'))
    pid = entry.get('project_id')
    if not isinstance(pid, str) or not _UUID_RE.match(pid):
        raise ValueError('projectId 不是合法 UUID：%r' % (pid,))
    if not source_server_ok(entry.get('source_server_id')):
        raise ValueError('暂存里有来源不对的项目条目：%r' % (entry,))


def _request_claimable_by(rec: dict, dept: str) -> bool:
    """这条待办归哪个部门的值守认领：kind 是 agent／archive（真正的待办）且记录的部门 ID
    （dept_of_record）等于给定部门。建与删 harness 的请求不是闸门的待办（Task 10 起：创建
    走 flows 流程线程、登记走 doorkeeper-join，谁都不认领）。claim_requests（真认领）与
    claimable_requests（只读判断）共用这一条判据，两种读法不会走样。"""
    return rec.get('kind') in ('agent', 'archive') and dept_of_record(rec) == dept


class Store:

    def __init__(self, root):
        self.root = Path(root)
        self.agents_dir = self.root / 'agents'
        self.edges_dir = self.root / 'edges'
        self.queue_dir = self.root / 'queue'
        self.processing_dir = self.root / 'processing'
        self.quarantine_dir = self.root / 'quarantine'
        self.inbox_root = self.root / 'inbox'
        self.archive_root = self.root / 'archive'
        self.spool_root = self.root / 'spool'
        self.log_dir = self.root / 'log'
        self.wake_dir = self.root / 'queue' / 'wake'
        self.wake_state_dir = self.root / 'wakestate'
        self.caps_dir = self.root / 'caps'
        self.asks_dir = self.root / 'asks'
        self.outbox_root = self.root / 'outbox'
        self.requests_dir = self.root / 'requests'
        self.doorkeepers_dir = self.root / 'doorkeepers'
        # 对面身份的三个目录只记路径、不预建（预建会在中心留下空目录）：hb/ 放对面的
        # 高频心跳，machines/<机器>/ 放各机器的项目注册表，sync/ 留给数据同步——都由
        # 写入方按需建（write_json 会建父目录）
        self.hb_dir = self.root / 'hb'
        self.machines_dir = self.root / 'machines'
        self.sync_dir = self.root / 'sync'
        # 项目注册表三个根级文件：正本、暂存、同步尝试标记——都是文件不是目录，不 mkdir
        self.projects_path = self.root / 'projects.json'
        self.projects_staging_path = self.root / 'projects.staging.json'
        self.projects_attempt_path = self.root / 'projects.attempt.json'
        for d in [self.agents_dir, self.edges_dir, self.inbox_root,
                  self.archive_root, self.spool_root, self.log_dir,
                  self.quarantine_dir, self.wake_dir, self.wake_state_dir,
                  self.caps_dir, self.asks_dir, self.outbox_root,
                  self.requests_dir, self.requests_dir / 'pending',
                  self.requests_dir / 'claimed', self.doorkeepers_dir]:
            d.mkdir(parents=True, exist_ok=True)
        for kind in QUEUE_KINDS:
            (self.queue_dir / kind).mkdir(parents=True, exist_ok=True)
            (self.processing_dir / kind).mkdir(parents=True, exist_ok=True)
        # 旧的单份 doorkeeper.json 迁成 doorkeepers/zcode.json（DEFAULT_HARNESS 那个部门）：
        # 只在旧文件在而新文件不在时改一次名；两边都在就都不动——新记录是后来登记的，不能被旧
        # 格式覆盖。持 wakestate 目录锁、与登记的写同一把：迁移不得落进一次读改写的中间。
        # 由此构造是幂等的：旧文件搬走之后再构造，什么也不做
        with locked(self.wake_state_dir):
            old = self.root / 'doorkeeper.json'
            new = self.doorkeepers_dir / (DEFAULT_HARNESS + '.json')
            if old.exists() and not new.exists():
                replace_retry(old, new)

    # ---- 本机身份：数据根里有 machine.json 的那份知道自己是对面，没有的是中心 ----

    def machine_token(self):
        """本机机器名（machine.json 的 machine 字段）：文件在、是对象、machine 是非空字符串
        才给；文件不在、读不出、不成形都给 None——当中心看待，宁可少做事。每次调用都读
        文件、不缓存：钩子每几秒起一个新进程，缓存无意义，手改文件也要立刻生效。"""
        try:
            rec = read_json(self.root / 'machine.json')
        except (ValueError, OSError):
            return None
        machine = rec.get('machine') if isinstance(rec, dict) else None
        return machine if isinstance(machine, str) and machine else None

    def machine_kind(self) -> str:
        """本机机器类别（machine.json 的 kind 字段）：文件在、是对象、kind 是非空字符串
        才给；文件不在、读不出、不成形都给 ''。与 machine_token 同样每次读盘、不缓存。"""
        try:
            rec = read_json(self.root / 'machine.json')
        except (ValueError, OSError):
            return ''
        kind = rec.get('kind') if isinstance(rec, dict) else None
        return kind if isinstance(kind, str) and kind else ''

    def is_remote(self):
        """本数据根是不是对面（有 machine.json 就算）。"""
        return self.machine_token() is not None

    # ---- 注册表 ----

    def register(self, name, session_id, machine='', desc='', harness='', project=''):
        if not valid_key(name) or name == RESERVED_NAME:
            raise ValueError('invalid or reserved name: %s' % name)
        if '__' in name:
            # '__' 是边文件名的 from__to 分隔符，名字含它会让路由解析静默错乱
            raise ValueError("name may not contain '__': %s" % name)
        if not valid_key(session_id):
            # 会话 ID 会被注入值守会话的上下文：只允许 [A-Za-z0-9_-]，连尾随换行也拒
            raise ValueError('invalid session id: %r' % (session_id,))
        with locked(self.agents_dir):
            path = self.agents_dir / (name + '.json')
            if path.exists():
                raise ValueError('name unavailable: %s' % name)
            rec = {'name': name, 'session_id': session_id, 'machine': machine,
                   'desc': desc, 'enrolled_at': now()}
            if not self.is_remote():
                # 活跃字段只在中心落记录：对面的心跳写 hb/（见 _touch），记录里这两样
                # 落了也永远不会更新，反而误导
                rec['last_seen'] = now()
                rec['last_poll'] = 0.0
            if harness:
                # 部门（harness）只在非空时写进记录：没有这个字段的照旧推导成 zcode
                rec['harness'] = harness
            if project:
                # 项目归属（注册表标题）同样只在非空时写：没填就是没有
                rec['project'] = project
            write_json(path, rec)
            return dict(rec)

    def agent(self, name):
        return read_json(self.agents_dir / (name + '.json'))

    def agent_by_session(self, sid):
        for rec in self.list_agents():
            if rec['session_id'] == sid:
                return rec
        return None

    def list_agents(self):
        if not self.agents_dir.is_dir():
            return []
        return [rec for rec in (read_json(f) for f in sorted(self.agents_dir.glob('*.json'))) if rec]

    def heartbeat(self, name, tool=False):
        """钩子还活着（last_seen）与模型真出活（last_tool）分两个时刻记：last_seen 每个钩子
        事件都刷，last_tool 只在 PostToolUse 刷——拿到提示的那一刻 last_seen 就新鲜了，静默
        死亡时它恰恰是新鲜的，只认 last_tool 才判得出「钩子在报、模型没动」（见 anomaly）。
        一次读改写写两个键：这是钩子每个事件都走的热路径，来回写两遍没必要。tool=False 不碰
        已有的 last_tool，否则「最后一次工具调用」会被后续事件抹掉。"""
        stamp = now()
        if self.is_remote():
            # 对面：活跃字段写 hb/<名字>.json，不动 agent 记录（记录归中心管）；坏 JSON
            # （写一半、手改坏）按空对象处理，不抛——_touch 同款容错
            path = self.hb_dir / (name + '.json')
            try:
                hb = read_json(path)
            except (OSError, ValueError):
                hb = {}
            if not isinstance(hb, dict):
                hb = {}
            hb['last_seen'] = stamp
            if tool:
                hb['last_tool'] = stamp
            write_json(path, hb)
            return
        rec = self.agent(name)
        # 记录是合法 JSON 但不是对象（手改成 [1]）时当没有：钩子每个事件都走这里，不得被掀翻
        if isinstance(rec, dict) and rec:
            rec['last_seen'] = stamp
            if tool:
                rec['last_tool'] = stamp
            write_json(self.agents_dir / (name + '.json'), rec)

    def touch_poll(self, name):
        self._touch(name, 'last_poll')

    def _touch(self, name, field):
        if self.is_remote():
            # 对面：活跃字段写 hb/<名字>.json，不动 agent 记录（记录归中心管，高频心跳
            # 不去搅它）；先读旧文件再改这一个键，last_seen 与 last_poll 互相保留。
            # 坏 JSON（写一半、手改坏）按空对象处理，不抛——钩子每个事件都会调到这里
            path = self.hb_dir / (name + '.json')
            try:
                hb = read_json(path)
            except (OSError, ValueError):
                hb = {}
            if not isinstance(hb, dict):
                hb = {}
            hb[field] = now()
            write_json(path, hb)
            return
        rec = self.agent(name)
        if rec:
            rec[field] = now()
            write_json(self.agents_dir / (name + '.json'), rec)

    def last_poll(self, name):
        """agent 上次收信时间：中心读 agent 记录的 last_poll，对面读 hb/；两边都没有给
        0.0。cli 的 PostToolUse 节流用它：对面记录上没有这个字段，得从 hb/ 来。
        坏 JSON 的 hb 文件按没有算（钩子热路径，不抛）。"""
        if self.is_remote():
            try:
                hb = read_json(self.hb_dir / (name + '.json'))
            except (OSError, ValueError):
                hb = None
            return float(hb.get('last_poll') or 0.0) if isinstance(hb, dict) else 0.0
        rec = self.agent(name)
        return float(rec.get('last_poll') or 0.0) if rec else 0.0

    # ---- 拓扑：一个方向一个文件，双向边=两个方向各一文件 ----

    def add_edge(self, a, b, one_way=False):
        with locked(self.edges_dir):
            write_json(self.edges_dir / _edge_file(a, b), {'from': a, 'to': b, 'ts': now()})
            if not one_way:
                write_json(self.edges_dir / _edge_file(b, a), {'from': b, 'to': a, 'ts': now()})

    def remove_edge(self, a, b):
        with locked(self.edges_dir):
            for f in (_edge_file(a, b), _edge_file(b, a)):
                try:
                    (self.edges_dir / f).unlink()
                except FileNotFoundError:
                    pass

    def out_edges(self, a):
        files = self.edges_dir.glob(_edge_file(a, '*'))
        return sorted(p.name[:-5].split('__')[1] for p in files)

    def channel(self, a):
        has_out = bool(self.out_edges(a))
        has_in = any(self.edges_dir.glob(_edge_file('*', a)))
        if has_out and has_in:
            return 'both'
        if has_out:
            return 'send'
        if has_in:
            return 'recv'
        return 'none'

    # ---- 队列（msgs 数据消息 / regs 注册请求 / topo 接线变更事件 / caps 能力变更请求） ----

    def enqueue_msg(self, sender, body, files=None):
        msg = {'id': new_id(), 'from': sender, 'body': str(body)[:MAX_BODY], 'ts': now()}
        if files:
            msg['files'] = [dict(f) for f in files]   # 取件单：[{sha, name, size, type}]，不带内容
        write_json(self.queue_dir / 'msgs' / (msg['id'] + '.json'), msg)
        return msg

    def enqueue_reg(self, name, session_id, machine='', desc='', harness='', project=''):
        req = {'id': new_id(), 'kind': 'reg', 'name': name, 'session_id': session_id,
               'machine': machine, 'desc': desc, 'ts': now()}
        if harness:
            req['harness'] = harness  # 空＝不写字段：老请求不带部门
        if project:
            req['project'] = project  # 空＝不写字段：老请求不带项目归属
        write_json(self.queue_dir / 'regs' / (req['id'] + '.json'), req)
        return req

    def enqueue_topo(self, names):
        evt = {'id': new_id(), 'kind': 'topo', 'names': list(names), 'ts': now()}
        write_json(self.queue_dir / 'topo' / (evt['id'] + '.json'), evt)
        return evt

    def pending(self, subdir):
        d = self.queue_dir / subdir
        if not d.is_dir():
            return []
        return sorted(d.glob('*.json'))

    def claim(self, path):
        """先读内容，再改名进 processing/<源队列>/；已被认领返回 None。"""
        path = Path(path)
        kind = path.parent.name
        if kind not in QUEUE_KINDS:
            return None
        try:
            text = read_text_retry(path)
        except FileNotFoundError:
            return None
        dst = self.processing_dir / kind / path.name
        try:
            replace_retry(path, dst)
        except (FileNotFoundError, PermissionError):
            return None  # 另一个收取者已经取走
        return json.loads(text)

    def reclaim_processing(self):
        """崩溃恢复：把 processing/ 各子目录的残留移回源队列。"""
        count = 0
        for kind in QUEUE_KINDS:
            src = self.processing_dir / kind
            if not src.is_dir():
                continue
            for f in sorted(src.glob('*.json')):
                replace_retry(f, self.queue_dir / kind / f.name)
                count += 1
        return count

    # ---- 投递与收取 ----

    def inbox_dir(self, name):
        return self.inbox_root / name

    def archive_dir(self, name):
        return self.archive_root / name

    def spool_dir(self, sid):
        return self.spool_root / sid

    def deliver(self, name, msg):
        """写 inbox/<name>/<msg_id>.json；inbox 或 archive 已有同名文件则跳过（幂等，
        覆盖收件方已收取的情况——崩溃重放不得造成重复投递）。收件方先看注册：agents/<name>.json
        不在（含已删的 agent）就不写——孤儿文件不落盘，往 log/deliver-drops.log 记一行并返回
        False；注册了但文件读不出（坏记录）也算在。投了或幂等跳过都返回 True。"""
        if not (self.agents_dir / (name + '.json')).exists():
            self._log_drop(name, msg)
            return False
        fname = msg['id'] + '.json'
        if (self.inbox_dir(name) / fname).exists():
            return True
        if (self.archive_dir(name) / fname).exists():
            return True
        write_json(self.inbox_dir(name) / fname, msg)
        return True

    def _log_drop(self, name, msg):
        """未注册投递的丢弃记录：往 log/deliver-drops.log 追加一行（本地时间、名字、消息
        编号、kind）。写不进就算了（OSError 静默）——丢日志本身不能让投递路径出错。"""
        try:
            with open(self.log_dir / 'deliver-drops.log', 'a', encoding='utf-8') as f:
                f.write('%s %s %s %s（未注册，已丢弃）\n' % (
                    time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(now())),
                    name, msg['id'], msg.get('kind', '')))
        except OSError:
            pass

    def spool(self, sid, msg):
        write_json(self.spool_dir(sid) / (msg['id'] + '.json'), msg)

    def _drain(self, folder, archive):
        """持目录锁收取：先读内容，再改名认领进 archive。返回认领到的消息。"""
        if not folder.is_dir():
            return []
        archive.mkdir(parents=True, exist_ok=True)
        got = []
        with locked(folder):
            for f in sorted(folder.glob('*.json')):
                try:
                    text = read_text_retry(f)
                except (FileNotFoundError, PermissionError):
                    continue
                try:
                    replace_retry(f, archive / f.name)
                except (FileNotFoundError, PermissionError):
                    continue  # 另一个收取者已经取走
                got.append(json.loads(text))
        return got

    def poll_inbox(self, name):
        return self._drain(self.inbox_dir(name), self.archive_dir(name))

    def poll_spool(self, sid):
        return self._drain(self.spool_dir(sid), self.archive_root / 'spool' / sid)

    # ---- 控制消息（from='link'；确定性 id 保证重放幂等） ----

    def bounce(self, sender, reason, ref_id):
        msg = {'id': 'bounce-%s' % ref_id, 'from': 'link', 'kind': 'bounce',
               'body': '退回：%s（原消息编号 %s）' % (reason, ref_id), 'ts': now()}
        self.deliver(sender, msg)

    def welcome_msg(self, name):
        return {'id': 'welcome-%s' % name, 'from': 'link', 'kind': 'welcome',
                'body': '', 'ts': now()}

    def notice_msg(self, text, id=None):
        return {'id': id or new_id(), 'from': 'link', 'kind': 'notice',
                'body': text, 'ts': now()}

    def rejection_msg(self, reason):
        return {'id': new_id(), 'from': 'link', 'kind': 'rejection',
                'body': reason, 'ts': now()}

    # ---- 路由器心跳 ----

    def write_heartbeat(self):
        write_json(self.root / 'router.heartbeat', {'pid': os.getpid(), 'ts': now()})

    def router_alive(self, stale=None):
        # stale 缺省：中心 5 秒；对面放宽到 45 秒——router.heartbeat 从中心同步过来，
        # 路上有延迟，按中心的标准会常年误报不在线
        if stale is None:
            stale = 45.0 if self.is_remote() else 5.0
        hb = read_json(self.root / 'router.heartbeat')
        if not hb:
            return False
        return (now() - hb.get('ts', 0)) <= stale

    def stop_requested(self):
        """是否有人请求停止 router：数据根下有停止标记（STOP_FILE）就为真。"""
        return (self.root / STOP_FILE).exists()

    def clear_stop(self):
        """删掉停止标记；没有标记时静默，别的 OSError 原样抛出。"""
        try:
            (self.root / STOP_FILE).unlink()
        except FileNotFoundError:
            pass

    # ---- 唤醒（请求队列 / 重试状态） ----

    def request_wake(self, name, session_id):
        # 一个 agent 一个文件，同名覆盖；只含 agent 名、会话 ID、时间，不含任何消息内容
        write_json(self.wake_dir / (name + '.json'),
                   {'name': name, 'session_id': session_id, 'ts': now()})

    def pending_wake(self):
        """按文件名排序的待唤醒请求；读不出的文件跳过。"""
        reqs = []
        for f in sorted(self.wake_dir.glob('*.json')):
            try:
                rec = read_json(f)
            except ValueError:
                continue  # 不是 JSON
            if rec:  # None：文件刚被认领走
                reqs.append(rec)
        return reqs

    def claim_wake(self, dept=None):
        """持 wake 目录锁读走唤醒请求，改名进 archive/wake/。

        dept 为 None 时整箱搬走（老行为；gate 迁移前的过渡也靠它）；给了 dept 时逐个读：
        请求的 agent 注册记录在、且其部门 ID（dept_of_record）等于给定值才搬，其余原地不动——
        别部门的请求留给别部门的值守。部门 ID 的算法在 link.dept（store import 它，不反向）。
        读不出的请求文件、读不出或不成形的注册记录都认不出部门，同样原地不动。"""
        if dept is None:
            return self._drain(self.wake_dir, self.archive_root / 'wake')
        if not self.wake_dir.is_dir():
            return []
        archive = self.archive_root / 'wake'
        archive.mkdir(parents=True, exist_ok=True)
        got = []
        with locked(self.wake_dir):
            for f in sorted(self.wake_dir.glob('*.json')):
                try:
                    text = read_text_retry(f)
                except (FileNotFoundError, PermissionError):
                    continue
                try:
                    req = json.loads(text)
                except ValueError:
                    continue  # 读不出内容：认不出是哪个部门的，原地不动
                if not isinstance(req, dict):
                    continue
                name = req.get('name')
                if not valid_key(name):
                    continue  # 名字不合法：注册表里不可能有它的记录，认不出部门
                try:
                    rec = read_json(self.agents_dir / (name + '.json'))
                except (ValueError, OSError):
                    continue  # 注册记录读不出（坏文件）：认不出部门，原地不动
                if not isinstance(rec, dict):
                    continue  # 注册记录不成形（手改过、写一半）：同上
                if dept_of_record(rec) != dept:
                    continue  # 别部门的请求：留给它的值守
                try:
                    replace_retry(f, archive / f.name)
                except (FileNotFoundError, PermissionError):
                    continue  # 另一个收取者已经取走
                got.append(req)
        return got

    def wake_state(self, name):
        """某 agent 的唤醒重试状态；没有记录返回 {}。"""
        return read_json(self.wake_state_dir / (name + '.json'), default={}) or {}

    def set_wake_state(self, name, state):
        write_json(self.wake_state_dir / (name + '.json'), state)

    def clear_wake_state(self, name):
        try:
            (self.wake_state_dir / (name + '.json')).unlink()
        except FileNotFoundError:
            return  # 没有记录时静默
        except PermissionError:
            # Windows 上文件被别的进程打开着时删不掉。留着不动、也不重试：
            # 巡检每 5 秒一轮，下一轮自然会再清一次；抛出去反而会让整轮巡检半途出错
            return
        from link import machines   # 函数内 import：钩子链不付这份钱（与 router 同纪律）
        # 真删掉了才记待删：对面上若有一份同名正本（清单里有的话），下一轮同步删掉
        machines.note_deleted(self, 'wakestate/%s.json' % name)

    # ---- 值守登记（doorkeepers/<部门 ID>.json：每个部门一份；本机部门的 ID 就是 harness 名） ----

    def doorkeeper_of(self, dept: str) -> dict | None:
        """某部门（部门 ID）的值守会话登记；没有登记返回 None。"""
        return read_json(self.doorkeepers_dir / (dept + '.json'))

    def set_harness_doorkeeper(self, dept: str, session_id: str) -> None:
        # 新建记录：挂等预算与巡检时间都从 None 起算。部门 ID 只体现在文件名上、不进记录
        # （落盘字段与迁移前完全一样，旧 doorkeeper.json 迁过来一个字段都不用改）。
        # 与 update_harness_doorkeeper 同锁：否则登记可能落进它读改写的中间，被写回的旧记录覆盖
        with locked(self.wake_state_dir):
            write_json(self.doorkeepers_dir / (dept + '.json'),
                       {'session_id': session_id, 'ts': now(), 'wait_started': None, 'last_patrol': None})

    def update_harness_doorkeeper(self, dept: str, **fields) -> None:
        """持目录锁读改写，只改给定字段；没有记录时静默。"""
        with locked(self.wake_state_dir):
            rec = self.doorkeeper_of(dept)
            if rec is None:
                return
            rec.update(fields)
            write_json(self.doorkeepers_dir / (dept + '.json'), rec)

    def clear_harness_doorkeeper(self, dept: str) -> bool:
        """删掉某部门（部门 ID）的值守登记。返回值是「调用之后登记文件不在了」：这次删掉
        的、或本来就不在，都给 True；False 只表示「文件还在、这次没删掉」——unlink 撞上
        并发读句柄（Windows 的 PermissionError，监视线程每两秒读一次这个文件）时在锁内
        按 ops._unlink_retry 的节奏重试（50×0.002 秒；store 不 import ops，内联同节奏的
        小循环），重试完仍删不掉才 False。调用方（doorkeeper-leave／harness_delete_force）
        见 False 必须不销账：登记还在而请求先销，删除的两条恢复路径会同时失效。
        与 set_harness_doorkeeper／update_harness_doorkeeper 持同一把锁：登记的注销不得
        落进它们读改写的中间。"""
        with locked(self.wake_state_dir):
            path = self.doorkeepers_dir / (dept + '.json')
            for i in range(50):
                try:
                    path.unlink()
                    return True
                except FileNotFoundError:
                    return True  # 本来就不在：调用之后同样不在，True
                except PermissionError:
                    if i == 49:
                        return False  # 重试完仍被占：没删成，调用方不得销账
                    time.sleep(0.002)

    def list_doorkeepers(self) -> list[dict]:
        """全部部门的值守登记，按文件名（即部门 ID）排序。每条是记录本身外加 harness 与 machine
        两个键：都从文件名用 dept_split 拆出（本机 zcode.json 拆成 harness='zcode'、machine='local'）、
        不落盘。宽容读：读不出的文件（不是 JSON、解不成 UTF-8、被占着）
        跳过，读出来不是对象（手改过、写一半）的也跳过——状态页与闸门还要往下走，一个坏文件
        不该拖垮整份清单。"""
        if not self.doorkeepers_dir.is_dir():
            return []
        recs = []
        for f in sorted(self.doorkeepers_dir.glob('*.json')):
            try:
                rec = read_json(f)
            except (ValueError, OSError):
                continue  # 读不出
            if isinstance(rec, dict):
                # harness/machine 放后面：记录里手改塞进的键盖不过文件名（部门从文件名来）
                machine, harness = dept_split(f.name[:-5])
                recs.append({**rec, 'harness': harness, 'machine': machine})
        return recs

    def doorkeeper_by_session(self, sid: str) -> str | None:
        """反查一个会话是哪个部门（部门 ID）的值守：遍历 list_doorkeepers（按文件名排序），取第一个
        session_id 对得上的——同一会话登记了两个部门时按部门 ID（文件名）取最小，结果确定。
        不是任何部门的值守返回 None。"""
        for rec in self.list_doorkeepers():
            if rec.get('session_id') == sid:
                return dept_id(rec['machine'], rec['harness'])
        return None

    # ---- 能力项（caps/<名字>.json：一个 agent 一个文件，router 是唯一的写者） ----

    def set_caps(self, name: str, caps: list[dict]) -> None:
        """持 caps_dir 的目录锁写 caps/<name>.json；caps 为空时删文件（没有文件就是没有能力项）。"""
        with locked(self.caps_dir):
            path = self.caps_dir / (name + '.json')
            if not caps:
                # 读的一方不持锁：Windows 上文件正被读着时删不掉，照 replace_retry 的做法重试
                for i in range(50):
                    try:
                        path.unlink()
                        break
                    except FileNotFoundError:
                        break  # 没有文件时静默
                    except PermissionError:
                        if i == 49:
                            raise
                        time.sleep(0.002)
                return
            write_json(path, {'name': name,
                              'caps': [{'name': c['name'], 'desc': c['desc']} for c in caps],
                              'ts': now()})

    def _read_caps(self, path) -> list[dict] | None:
        """严格读一个能力项文件（router 裁决用）：没有文件返回 None；有文件却读不出，或内容不成形
        （不是对象、caps 不是列表、某一项不是带名字和说明的对象），抛 ValueError。
        “什么算读得出一份能力项”只在这里定；宽容的 caps() 与 all_caps() 建立在它上面。"""
        try:
            rec = read_json(path)
            if rec is None and not Path(path).exists():
                return None  # 没有文件（read_json 对没有文件与文件里写着 null 都返回 None）
        except (ValueError, OSError) as e:
            raise ValueError('能力项文件读不出') from e
        if not isinstance(rec, dict) or not isinstance(rec.get('caps'), list):
            raise ValueError('能力项文件不成形')
        for c in rec['caps']:
            # 说明必填（设计 6.1）：少了一项说明的文件按 --mine、排清单时都会缺键
            if (not isinstance(c, dict) or not isinstance(c.get('name'), str)
                    or not isinstance(c.get('desc'), str)):
                raise ValueError('能力项文件不成形')
        return rec['caps']

    def caps(self, name: str) -> list[dict]:
        """某 agent 的能力项（钩子与命令用的宽容读法）；没有文件或读不出返回 []。"""
        try:
            return self._read_caps(self.caps_dir / (name + '.json')) or []
        except ValueError:
            return []  # 读不出

    def all_caps(self) -> dict[str, list[dict]]:
        """全部 agent 的能力项：agent 名 → 能力项，按文件名排序（宽容读法）；读不出的文件跳过。"""
        out = {}
        for f in sorted(self.caps_dir.glob('*.json')):
            try:
                caps = self._read_caps(f)
            except ValueError:
                continue  # 读不出
            if caps is not None:
                out[f.name[:-5]] = caps
        return out

    def enqueue_caps(self, name: str, session_id: str, add: list[tuple[str, str]],
                     remove: list[str]) -> dict:
        req = {'id': new_id(), 'kind': 'caps', 'name': name, 'session_id': session_id,
               'add': [{'name': n, 'desc': d} for n, d in add], 'remove': list(remove),
               'ts': now()}
        write_json(self.queue_dir / 'caps' / (req['id'] + '.json'), req)
        return req

    # ---- 提问与回答（asks/<编号>.json 是提问登记，router 是唯一的写者） ----

    def enqueue_ask(self, sender: str, ask: str, cap: str, body: str, mid: str, files=None) -> dict:
        """一条提问进 msgs 队列：一次提问选了几项就有几条，共用提问编号 ask，各有各的消息编号 mid。
        正文超过 MAX_BODY 的部分截掉，与 send 相同。files 是取件单（每条提问各带一份，内容不在这里）。"""
        msg = {'id': mid, 'kind': 'ask', 'ask': ask, 'cap': cap, 'from': sender,
               'body': str(body)[:MAX_BODY], 'ts': now()}
        if files:
            msg['files'] = [dict(f) for f in files]
        write_json(self.queue_dir / 'msgs' / (mid + '.json'), msg)
        return msg

    def enqueue_answer(self, sender: str, reply_to: str, body: str, mid: str, files=None) -> dict:
        """一条回答进 msgs 队列：reply_to 是它回答的那条提问的编号。正文截到 MAX_ANSWER_BODY
        （answer 通道单独放宽；send/ask 的正文仍截到 MAX_BODY）。files 是取件单（内容不在这里）。"""
        msg = {'id': mid, 'kind': 'answer', 'reply_to': reply_to, 'from': sender,
               'body': str(body)[:MAX_ANSWER_BODY], 'ts': now()}
        if files:
            msg['files'] = [dict(f) for f in files]
        write_json(self.queue_dir / 'msgs' / (mid + '.json'), msg)
        return msg

    def register_ask(self, rec: dict) -> None:
        """持 asks_dir 的目录锁写 asks/<rec['id']>.json。已有登记且已回答时不覆盖：
        同一条提问被重复处理（崩溃重放）时，不能把已经答完的登记重置。
        旧登记读不出、或不是对象（手改过）时按不存在处理：照写。"""
        with locked(self.asks_dir):
            path = self.asks_dir / (rec['id'] + '.json')
            try:
                old = read_json(path)
            except (ValueError, OSError):
                old = None  # 读不出：当作没有旧登记
            if isinstance(old, dict) and old.get('answered'):
                return
            write_json(path, rec)

    def ask_record(self, sub_id: str) -> dict | None:
        """编号为 sub_id 的提问登记；没有、文件读不出（不是 JSON、解不成 UTF-8、被占着）、或读出来不是
        对象（手改过）都返回 None。读不出或不成形，当作登记不在：回答的人收到退回，等待的一方等到超时。
        编号来自回答方给的 answer 参数：不合法的（valid_key 不过）也当成没有登记，不拿去拼路径。"""
        if not valid_key(sub_id):
            return None  # 带路径的编号会读到登记目录之外的文件
        try:
            rec = read_json(self.asks_dir / (sub_id + '.json'))
        except (ValueError, OSError):
            return None  # 读不出
        return rec if isinstance(rec, dict) else None

    def mark_answered(self, sub_id: str, answer_id: str) -> None:
        """持 asks_dir 的目录锁把登记标成已回答，记下回答的编号与时间；登记不在时静默。"""
        with locked(self.asks_dir):
            path = self.asks_dir / (sub_id + '.json')
            rec = read_json(path)
            if not rec:
                return
            rec.update(answered=True, answer_id=answer_id, answered_ts=now())
            write_json(path, rec)

    # ---- 等待回答（agent 侧：只认领、不投递）与提问方的本地记录 ----

    def claim_answers(self, name: str, ask_id: str) -> list[dict]:
        """持收件箱目录锁，只认领 kind == 'answer' 且 ask == ask_id 的消息：先读内容，再改名认领进归档，
        与 poll_inbox 的收取一致；其他消息原地不动，内容不是 JSON 的文件也原地不动。
        解不成 UTF-8 的文件与 poll_inbox 一样抛出去；收件箱的锁被占满两秒时 locked 抛 OSError，由调用方降级。"""
        folder, archive = self.inbox_dir(name), self.archive_dir(name)
        if not folder.is_dir():
            return []
        archive.mkdir(parents=True, exist_ok=True)
        got = []
        with locked(folder):
            for f in sorted(folder.glob('*.json')):
                try:
                    text = read_text_retry(f)
                except (FileNotFoundError, PermissionError):
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    continue  # 读不出内容：认不出是哪次提问的回答，原地不动
                if not isinstance(msg, dict):
                    continue
                if msg.get('kind') != 'answer' or msg.get('ask') != ask_id:
                    continue  # 不是这次提问的回答：原地不动
                try:
                    replace_retry(f, archive / f.name)
                except (FileNotFoundError, PermissionError):
                    continue  # 另一个收取者已经取走
                got.append(msg)
        return got

    def _answers_in(self, folder, ask_id: str) -> list[dict]:
        """folder（收件箱或归档）里属于提问 ask_id 的回答，按文件名排序；读不出的文件、不是对象的跳过。
        inbox_answers 与 archived_answers 共用这一个读法，只有目录不同。"""
        if not folder.is_dir():
            return []
        answers = []
        for f in sorted(folder.glob('*.json')):
            try:
                msg = read_json(f)
            except (ValueError, OSError):
                continue  # 读不出
            if isinstance(msg, dict) and msg.get('kind') == 'answer' and msg.get('ask') == ask_id:
                answers.append(msg)
        return answers

    def inbox_answers(self, name: str, ask_id: str) -> list[dict]:
        """收件箱里属于提问 ask_id 的回答（只读，不认领）。"""
        return self._answers_in(self.inbox_dir(name), ask_id)

    def archived_answers(self, name: str, ask_id: str) -> list[dict]:
        """归档里属于提问 ask_id 的回答（只读）：已被本会话的钩子或上一次等待、再取认领走的那些。"""
        return self._answers_in(self.archive_dir(name), ask_id)

    def save_outbox(self, name: str, rec: dict) -> None:
        """写提问方的本地记录 outbox/<name>/<rec['ask']>.json（整份覆盖写）。"""
        write_json(self.outbox_root / name / (rec['ask'] + '.json'), rec)

    def outbox(self, name: str, ask_id: str | None = None) -> dict | list[dict] | None:
        """提问方 name 的本地记录：给了编号返回那一条（没有、读不出、不成形都返回 None），
        不给返回全部（按编号排序，读不出的跳过）。
        编号来自命令行参数：不合法的（valid_key 不过）也当成没有，不拿去拼路径。"""
        folder = self.outbox_root / name
        if ask_id is not None:
            if not valid_key(ask_id):
                return None
            try:
                rec = read_json(folder / (ask_id + '.json'))
            except (ValueError, OSError):
                return None  # 读不出：当成没有
            return rec if isinstance(rec, dict) else None
        recs = []
        for f in sorted(folder.glob('*.json')):
            try:
                rec = read_json(f)
            except (ValueError, OSError):
                continue  # 读不出
            if isinstance(rec, dict):
                recs.append(rec)
        return recs

    def delete_ask(self, sub_id: str) -> None:
        """删掉一条提问登记；没有文件时静默，编号不合法时同样静默（不拿去拼路径）。"""
        if not valid_key(sub_id):
            return
        try:
            (self.asks_dir / (sub_id + '.json')).unlink()
        except (FileNotFoundError, PermissionError):
            pass  # 没有文件时静默；被别的进程占着删不掉也不抛，留给下一次清理

    def delete_outbox(self, name: str, ask_id: str) -> None:
        """删掉一条本地记录；没有文件时静默，编号不合法时同样静默。"""
        if not valid_key(ask_id):
            return
        try:
            (self.outbox_root / name / (ask_id + '.json')).unlink()
        except (FileNotFoundError, PermissionError):
            pass

    # ---- 请求目录（requests/pending/：界面写；requests/claimed/：巡检闸门认领后） ----

    def write_request(self, rec: dict) -> dict:
        """可视化界面侧写一条请求（建 agent／建部门）：补上编号与时间后落 requests/pending/<id>.json，
        返回完整记录。没有 machine 键的补上 'local'（本机部门）；显式写了 None 的原样留着
        （新机器的建 harness 请求在探到机器名之前就是 None）。不校验 kind 与字段——写它的人
        （ops 函数）与消费它的值守各自把关，这一层只管存取。"""
        rec = dict(rec)
        if 'machine' not in rec:
            rec['machine'] = LOCAL
        rec['id'] = new_id()
        rec['ts'] = now()
        write_json(self.requests_dir / 'pending' / (rec['id'] + '.json'), rec)
        return rec

    def _requests_in(self, folder) -> list[dict]:
        """folder（pending 或 claimed）里的请求，按文件名排序；读不出（不是 JSON、解不成 UTF-8、
        被占着）、读出来不是对象（手改过、写一半）的跳过。pending_requests 与 claimed_requests
        共用这一个读法，只有目录不同；坏文件要不要报错是闸门和快照自己的事，这里只求不拖垮清单。"""
        if not folder.is_dir():
            return []
        recs = []
        for f in sorted(folder.glob('*.json')):
            try:
                rec = read_json(f)
            except (ValueError, OSError):
                continue  # 读不出
            if isinstance(rec, dict):
                recs.append(rec)
        return recs

    def pending_requests(self) -> list[dict]:
        """待值守认领的请求（requests/pending/），按文件名排序。"""
        return self._requests_in(self.requests_dir / 'pending')

    def claimed_requests(self) -> list[dict]:
        """已交值守、尚未执行的请求（requests/claimed/），按文件名排序。"""
        return self._requests_in(self.requests_dir / 'claimed')

    def claim_requests(self, dept: str) -> list[dict]:
        """持 requests 目录锁（pending 与 claimed 共用一把），把 pending 里属于本部门的请求逐个改名进
        claimed/ 并返回：kind 是 agent／archive 且记录的部门 ID（dept_of_record）等于本部门的
        （判据见 _request_claimable_by；建 harness 的请求不是待办，谁都不认领）。
        别部门的原地不动，留给它们的值守。认领与 claim 同路数：先读内容再 replace_retry 改名，
        抢不到（被取消、被别的认领者拿走）算没认领。读不出的文件（不是 JSON、解不成 UTF-8、
        被删被占——手改坏）同样原地跳过，不拖垮整轮认领。"""
        folder = self.requests_dir / 'pending'
        if not folder.is_dir():
            return []
        got = []
        with locked(self.requests_dir):
            for f in sorted(folder.glob('*.json')):
                try:
                    text = read_text_retry(f)
                except (FileNotFoundError, PermissionError, ValueError):
                    continue  # 读不出（被删、被占、解不成 UTF-8——手改坏）：认不出是哪个部门的，原地不动
                try:
                    rec = json.loads(text)
                except ValueError:
                    continue  # 读不出内容：认不出是哪个部门的，原地不动
                if not isinstance(rec, dict):
                    continue
                if not _request_claimable_by(rec, dept):
                    continue  # 别部门的：留给它的值守
                try:
                    replace_retry(f, self.requests_dir / 'claimed' / f.name)
                except (FileNotFoundError, PermissionError):
                    continue  # 已被取消或被别的认领者取走
                got.append(rec)
        return got

    def claimable_requests(self, dept: str) -> list[dict]:
        """pending 里本部门的闸门现在就会认领的请求（只读、不搬）：判据与 claim_requests 同一条
        （_request_claimable_by）。挂等用它发现「值守忙着的时候来了新待办」（create-then-wait）。
        读法同 pending_requests：读不出的坏文件跳过。"""
        return [rec for rec in self.pending_requests() if _request_claimable_by(rec, dept)]

    def request(self, rid: str) -> dict | None:
        """编号为 rid 的请求（只在 claimed 里找）：没有、读不出、读出来不是对象（手改过）都返回
        None。pending 里的读不到：请求还没交到值守手里，界面该看的是 pending_requests。
        编号来自页面与命令行参数：不合法的（valid_key 不过）也当成没有，不拿去拼路径。"""
        if not valid_key(rid):
            return None  # 带路径的编号会读到请求目录之外的文件
        try:
            rec = read_json(self.requests_dir / 'claimed' / (rid + '.json'))
        except (ValueError, OSError):
            return None  # 读不出
        return rec if isinstance(rec, dict) else None

    def consume_request(self, rid: str) -> None:
        """值守执行完删掉这条请求（claimed/<rid>.json）；没有文件时静默，编号不合法时同样静默。
        删除在 requests 目录锁内：与 update_request 的读改写、claim_requests 的改名同一把锁
        ——删与改交错会把删掉的请求重建（见 cancel_request）。"""
        if not valid_key(rid):
            return
        with locked(self.requests_dir):
            try:
                (self.requests_dir / 'claimed' / (rid + '.json')).unlink()
            except (FileNotFoundError, PermissionError):
                pass  # 没有文件时静默；被别的进程占着删不掉也不抛，留给下一次清理

    def session_alive(self, sid: str) -> bool:
        """这个会话已经有身份、或马上就要有身份——任何"把会话交给值守归档"的地方都不许动它：

        ① 注册过的 agent；② 登记过的值守会话（含它自己的开场白带来的预登记标记）；
        ③ queue/regs 里排着它的注册（register 入队了、router 还没落库）。
        三条判据只写在这一处：cli 的自归档与 ops 取消那一刻的归档共用，免得两边各长一套"活着"的定义。
        sid 不合法返回 False（不拿去拼路径）。"""
        if not isinstance(sid, str) or not valid_key(sid):
            return False
        if self.agent_by_session(sid) is not None:
            return True
        if self.doorkeeper_by_session(sid) is not None:
            return True
        for path in self.pending('regs'):
            try:
                rec = json.loads(read_text_retry(path))
            except (OSError, ValueError):
                continue                      # 读不出、手改坏的文件跳过
            if isinstance(rec, dict) and rec.get('session_id') == sid:
                return True
        return False

    def preagent_sessions(self, rid: str) -> list[str]:
        """预登记标记里指着这条请求的会话 ID（按会话 ID 排序、去重）：扫 preagents/*.json，
        取 request == rid 且新鲜的（MARKER_TTL 内）那些。读不出、手改坏、过期的跳过；rid 不合法
        给空表（不拿去拼路径）。过期的不认是有意的：既有的标记随时会被 _write_marker 懒清理删掉，
        而"会话建出来十几分钟才被取消"的窗口极窄——宁可不动作，也不据一份陈迹去归档别人的会话。"""
        if not isinstance(rid, str) or not valid_key(rid):
            return []
        d = self.root / 'preagents'
        if not d.is_dir():
            return []
        ts = now()
        sids = set()
        for f in d.glob('*.json'):
            try:
                rec = json.loads(read_text_retry(f))
            except (OSError, ValueError):
                continue                      # 读不出、手改坏
            if not isinstance(rec, dict) or rec.get('request') != rid:
                continue
            seen = rec.get('ts')
            if not isinstance(seen, (int, float)) or ts - seen > MARKER_TTL:
                continue                      # 过期（或没有可用的时间戳）
            sid = f.stem
            if valid_key(sid):
                sids.add(sid)
        return sorted(sids)

    def drop_preagent_marker(self, sid: str) -> None:
        """删掉某个会话的预登记标记（会话已被判定为死胡同、或已在取消那一刻交给值守归档）：
        没有这个文件、被别的进程占着都静默——与 _write_marker 的懒清理同一个纪律。"""
        if not isinstance(sid, str) or not valid_key(sid):
            return
        try:
            (self.root / 'preagents' / (sid + '.json')).unlink()
        except (FileNotFoundError, PermissionError):
            pass

    def request_any(self, rid: str) -> dict | None:
        """编号为 rid 的请求，pending 与 claimed 两处都找（先 pending）：两处都没有、编号
        不合法、读不出（不是 JSON、被占着）都返回 None。"""
        if not valid_key(rid):
            return None
        for folder in (self.requests_dir / 'pending', self.requests_dir / 'claimed'):
            try:
                rec = read_json(folder / (rid + '.json'))
            except (ValueError, OSError):
                continue  # 读不出
            if isinstance(rec, dict):
                return rec
        return None

    def update_request(self, rid: str, **fields) -> dict | None:
        """原地改一条建 harness 请求（pending/<rid>.json，文件名不变——页面与对账都靠这个
        编号找它）：持 requests 目录锁整份读改写、原子替换。值为 None 的字段从记录里去掉
        （set_step／harness_retry 靠它清 failed），其余并入。只看 pending：harness 请求不会
        被闸门认领，claimed 里不该有它（目录不在也按没有）。记录的 kind 不是 harness／
        harness-delete 抛 ValueError；没有这条请求（编号不合法、读不出）返回 None，改成了
        返回改后的整份记录。"""
        if not valid_key(rid):
            return None
        with locked(self.requests_dir):
            folder = self.requests_dir / 'pending'
            if not folder.is_dir():
                return None
            try:
                rec = read_json(folder / (rid + '.json'))
            except (ValueError, OSError):
                return None  # 没有这条请求（或读不出）
            if not isinstance(rec, dict) or rec.get('kind') not in ('harness', 'harness-delete'):
                raise ValueError('只有建／删 harness 的请求能原地改：%r' % (rec.get('kind') if isinstance(rec, dict) else rec,))
            for key, value in fields.items():
                if value is None:
                    rec.pop(key, None)   # None＝去掉这个键（清 failed 用）
                else:
                    rec[key] = value
            write_json(folder / (rid + '.json'), rec)
            return rec

    def cancel_request(self, rid: str) -> bool:
        """取消一条请求：pending、claimed 里各找一遍，删到哪个都算取消成功；两处都没有返回 False。
        编号不合法时也返回 False（不拿去拼路径）。删除在 requests 目录锁内（与 update_request
        的整份读改写同锁）：不然取消的 unlink 落在它的读与写之间，write_json 会在删除之后把
        文件重建——cancel 已返回 True、界面显示已取消，流程线程下一轮又读到请求、继续走完
        部署与贴话。"""
        if not valid_key(rid):
            return False
        with locked(self.requests_dir):
            for f in (self.requests_dir / 'pending' / (rid + '.json'),
                      self.requests_dir / 'claimed' / (rid + '.json')):
                try:
                    f.unlink()
                    return True
                except FileNotFoundError:
                    continue
                except PermissionError:
                    return False  # 文件被别的进程占着删不掉：没取消成，不抛
        return False

    def resend_request(self, rid: str) -> bool:
        """把已交值守的请求挑回 pending（值守迟迟不执行时用户重发）：claimed/<rid>.json 改名回
        pending/<rid>.json，内容不动。不在 claimed（还没被认领、或已被消费/取消）返回 False。
        对面部门的请求挑回时，中心 claimed 这份没了——对面上那份已认领的正本也要删，
        记进那台机器的待删名单（本机部门的请求没有对面正本，不记）。"""
        if not valid_key(rid):
            return False
        path = self.requests_dir / 'claimed' / (rid + '.json')
        try:
            rec = read_json(path)
        except (ValueError, OSError):
            rec = None
        try:
            replace_retry(path, self.requests_dir / 'pending' / (rid + '.json'))
        except (FileNotFoundError, PermissionError):
            return False  # 不在 claimed，或改名抢输了
        machine = rec.get('machine') if isinstance(rec, dict) else None
        if machine and machine not in (LOCAL, self.machine_token()):
            from link import machines   # 函数内 import：钩子链不付这份钱
            machines.queue_del(self, machine, ['requests/claimed/%s.json' % rid])
        return True

    # ---- 项目注册表（projects.json：add 进暂存、commit 原子换正本、attempt 标记退避） ----

    def _registry_path(self, machine):
        """machine 那台机器的项目注册表在哪：'local' 或本数据根自己的机器名都读根目录
        正本 projects.json——对面按自己的机器名查项目（建 agent 的项目校验走这条路），
        读的仍是自己根目录那份，对面不会给自己建 machines/<自己>/；别的机器读
        machines/<机器>/projects.json。"""
        if machine == LOCAL or machine == self.machine_token():
            return self.projects_path
        return self.machines_dir / machine / 'projects.json'

    def projects(self, machine=None) -> list[dict]:
        """machine 那台机器的正本项目清单（宽容读）：machine 缺省取本机身份（有 machine.json
        按机器名，没有按 'local'），机器取哪份文件见 _registry_path。文件缺、读不出（不是
        JSON、解不成 UTF-8、被占着）、读出来不是对象、projects 不是列表都返回 []；列表里
        不是对象的条目跳过——条目顺序＝写入序（commit 时的暂存序），没有别的稳定键。读
        不持锁：换正本是原子的，读到新旧哪份都整份。"""
        if machine is None:
            machine = self.machine_token() or LOCAL
        try:
            rec = read_json(self._registry_path(machine))
        except (ValueError, OSError):
            return []
        if not isinstance(rec, dict) or not isinstance(rec.get('projects'), list):
            return []
        return [p for p in rec['projects'] if isinstance(p, dict)]

    def project_by_title(self, title, machine=None) -> dict | None:
        """按标题找 machine 那台机器注册表里的项目（机器取法见 projects）：正本里第一个
        标题对得上且条目成形的项；没有返回 None（宽容读，见 projects）。读侧校验：标题
        得是字符串、project_id 得过 _UUID_RE、source_server_id 得合法（source_server_ok）
        ——与写侧 _check_project_entry 同一套规矩（§5.9 的受控值不能只在写时把关，读时同样把关）。
        手改坏但标题恰好对得上的条目按「查不到→跳过」走：缺键的条目若照旧命中，
        render_jobs 会 KeyError（整轮巡检 fail-closed），不成形的值更不该进值守注入。"""
        for p in self.projects(machine):
            if (isinstance(p.get('title'), str) and p.get('title') == title
                    and isinstance(p.get('project_id'), str)
                    and _UUID_RE.match(p['project_id'])
                    and source_server_ok(p.get('source_server_id'))):
                return p
        return None

    def projects_stale(self, ts=None) -> bool:
        """正本是否过期：文件缺、读不出、读出来不是对象（手改坏）都算没有正本——过期；否则
        mtime 距 ts 超过 PROJECTS_STALE 才过期。新鲜度看 mtime 不看内容里的 synced_at：
        换正本走改名（mtime 必换），内容字段手改就失真。"""
        ts = now() if ts is None else ts
        try:
            rec = read_json(self.projects_path)
        except (ValueError, OSError):
            return True  # 读不出：当作没有正本
        if not isinstance(rec, dict):
            return True  # 不是对象（手改过、写一半）：同上
        try:
            mtime = self.projects_path.stat().st_mtime
        except OSError:
            return True  # 读得出但 stat 不到（刚被换走）：当作没有正本
        return (ts - mtime) > PROJECTS_STALE

    def should_sync_projects(self, ts=None) -> bool:
        """值守该不该去同步项目清单：正本过期，且距上次尝试超过 PROJECTS_SYNC_RETRY 才 True
        ——退避窗内不再返回 True，值守失败也不空烧。返回 True 的同时把 {"ts": ts} 原子写进
        projects.attempt.json（root 锁）：标记是全局的，抢到锁先复核一遍再写，同一时刻只有
        一个部门的值守能拿到 True，别的部门在退避窗内直接让位，不会两路同步。"""
        ts = now() if ts is None else ts
        if not self.projects_stale(ts):
            return False
        age = self._attempt_age(ts)
        if age is not None and age <= PROJECTS_SYNC_RETRY:
            return False  # 退避窗内
        with locked(self.root):
            age = self._attempt_age(ts)
            if age is not None and age <= PROJECTS_SYNC_RETRY:
                return False  # 抢锁的间隙里别的部门刚写下标记：它去同步，本轮让位
            write_json(self.projects_attempt_path, {'ts': ts})
        return True

    def projects_add(self, entry: str) -> str:
        """一条 "标题=projectId=sourceServerId" 进暂存（projects.staging.json）：从右侧按 =
        切两刀（rsplit('=', 2)），标题可含 =。标题非空、不超过 PROJECTS_TITLE_MAX、不含换行，
        projectId 严格 UUID——不过抛 ValueError。source_server_id 不合格式、或不是 'local'
        但不是 source 机器（machine_kind() != 'source'）：跳过不算错，返回「已跳过远端项目 X」。
        同标题后写覆盖先写；暂存里不成形的条目
        （手改混进的非对象）顺手滤掉，不让它卡死往后的每次 commit；暂存 mtime 距今超过
        PROJECTS_STAGING_FRESH 的是上轮残留，作废重建。持 root 锁读改写暂存。"""
        parts = entry.rsplit('=', 2)
        if len(parts) != 3:
            raise ValueError('条目应为 标题=projectId=sourceServerId：%r' % (entry,))
        title, project_id, source_server_id = parts
        _check_project_title(title)
        if not _UUID_RE.match(project_id):
            raise ValueError('projectId 不是合法 UUID：%r' % (project_id,))
        if (not source_server_ok(source_server_id)
                or (source_server_id != 'local' and self.machine_kind() != 'source')):
            return '已跳过远端项目 %s' % title
        rec = {'title': title, 'project_id': project_id, 'source_server_id': source_server_id}
        with locked(self.root):
            entries = [e for e in self._load_staging()
                       if isinstance(e, dict) and e.get('title') != title]
            entries.append(rec)
            write_json(self.projects_staging_path, {'projects': entries})
        return '已暂存项目 %s' % title

    def projects_commit(self) -> str:
        """把暂存换成正本：暂存空（没有文件、读不出、上轮残留作废后空了都算）抛 ValueError，
        含非法条目（手改坏）同样抛——都不换正本。过了就组 {"synced_at": now(), "projects":
        [...]}，写 projects.json.tmp 后 replace_retry 换掉 projects.json（root 锁＋原子换：
        读的一方看到的要么整份旧正本、要么整份新正本），再删暂存（删不成也不算失败：
        正本已换好，暂存留给下一轮 add 重建）。返回提交了多少项。"""
        with locked(self.root):
            entries = self._load_staging()
            if not entries:
                raise ValueError('暂存区为空：先 add 再 commit')
            for e in entries:
                _check_project_entry(e)
            payload = {'synced_at': now(), 'projects': entries}
            tmp = self.root / 'projects.json.tmp'
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding='utf-8')
            replace_retry(tmp, self.projects_path)
            try:
                self.projects_staging_path.unlink()
            except (FileNotFoundError, PermissionError):
                # 暂存已经不在（被别的提交抢先换走），或被 AV/别的进程占着读删不掉：
                # 正本都已原子换好，同步事实上成功——不抛。删不掉的暂存持锁读改写，
                # 下一轮 add 会重建（守卫类别与 cancel_request/requeue_request 同款）。
                pass
            return '已提交 %d 个项目' % len(entries)

    def _load_staging(self, ts=None) -> list:
        """暂存区里的条目（add/commit 这些持 root 锁的写者内部用）：文件缺、读不出、读出来不是
        对象、projects 不是列表都当作空暂存；条目本身不筛——合不合法是 add 解析与 commit 校验
        的事。暂存 mtime 距 ts 超过 PROJECTS_STAGING_FRESH 的是上轮残留（add 后没 commit），
        同样当作空：下一轮从头重建，不把陈年条目提交进正本。"""
        ts = now() if ts is None else ts
        try:
            rec = read_json(self.projects_staging_path)
            mtime = self.projects_staging_path.stat().st_mtime
        except (ValueError, OSError):
            return []
        if not isinstance(rec, dict) or not isinstance(rec.get('projects'), list):
            return []
        if (ts - mtime) > PROJECTS_STAGING_FRESH:
            return []  # 上轮残留：作废
        return list(rec['projects'])

    def _attempt_age(self, ts) -> float | None:
        """同步尝试标记距 ts 多久（projects.attempt.json 的 mtime）；没有标记返回 None。
        标记的年龄看 mtime：写标记必换文件，mtime 跟着换（测试也靠 utime 拨回标记验证退避）。"""
        try:
            return ts - self.projects_attempt_path.stat().st_mtime
        except OSError:
            return None  # 没有标记（stat 不到文件）
