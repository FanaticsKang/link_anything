"""bridge：harness 无关的桥框架——身份子进程、启动时序、轮询认领、过滤、串行回信、
停止收尾，外加 ask body JSON 协议与对话同步三层。

桥是 serve 进程里的守护线程（挂载在 Task 7 接线；本模块不 import router，也不懂
CDP 与 WorkBuddy 选择器——驱动由 driver_factory 注入，一问一个新实例；自愿接日志
的驱动——暴露可设 log 属性——创建后拿到桥的日志，降级续聊这类事件也进 bridge.log）。
一切进出都走子进程调 cli（register / caps / inbox / answer），环境注入 ZCODE_SESSION_ID
（桥身份）、LINK_DATA（数据根绝对路径）、PYTHONUTF8=1（子进程 stdin 读 UTF-8 的
既有依赖）——身份零重构，serve 本体环境不受污染；答案正文经 stdin 传给 answer
子进程并用 communicate 并发写读（32k 中文约百 KB 字节，先写后等会塞死管道）。

启动三步时序（注册确认前不发 caps；抽成模块级 startup_service，Task 7 的网关
Gateway 共用同一套）：① 注册请求入队（带 --harness workbuddy：桥注册进自己的
部门）→ ② 轮询等 agents/<名>.json 出现（session_id 不是本桥＝名字
被别人占，记日志后重试①）→ ③ 才发能力项请求——早发会被 router 拒掉且不留痕，
是静默失败。轮询每 POLL_INTERVAL 秒看一眼收件箱目录，无文件零子进程；有信先
子进程 inbox 整箱认领，只答 kind=='ask' 的，其余（注册欢迎、caps 回执、bounce、
通道通知）记日志丢弃，绝不喂给驱动。失败要响：ConnectError 映射 ERR_CONNECT、
其余异常映射 ERR_SELECTORS，都以 answer 回流给提问方；cli 子进程 rc≠0 记一行
失败日志（子命令名＋stderr 尾部）后照常继续，不冒异常打断串行队列。停止事件置位后
不再认领新信，在制的那条照常答完。桥不持任何 store 锁——桥线程挂死不影响路由循环。
日志一行一条写 <数据根>/log/bridge.log。

ask body 协议（设计 §6.12）：正文是 JSON 对象且 conv/q 都是 str＝模型面新语义
{'conv': 会话 ID, 'q': 问题, 'ctx': 压缩历史（可空，非 str 按 '' 收）}；其余
（非 JSON、非对象、字段缺/类型错）一律 None＝网络面旧语义，当普通提问处理
（每问新开话题，记日志）——两个入口同一解析口，向后兼容。

对话同步三层（设计 §6.5；conv→WorkBuddy 话题的归属是桥侧私有状态）：同 conv＝
续问（ask(q, new_topic=False)，不点新建直接打字）；换 conv 且映射里有＝回切
（switch_topic(标题)，成功后照旧续问，失败降级）；新 conv 或降级＝新建话题
（ask(new_topic=True)，ctx 非空时把压缩历史前缀进首条，逐字
'先前对话：\\n<ctx>\\n\\n<q>'）。状态两份：_current_conv（实例属性，进程内存）
＋数据根 bridge-conv.json（{"<conv>": {"title": 标题, "ts": 时间}}，答完新话题读
驱动 current_topic_title()，读不到用 q 前 30 字兜底）。回切/降级都记 bridge.log。
"""
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

from link.ported import read_json, write_json
from link.store import SERVICE_SID_PREFIX
from link.wbcdp import ConnectError

BRIDGE_HARNESS = 'workbuddy'
BRIDGE_SID = SERVICE_SID_PREFIX + BRIDGE_HARNESS
GW_HARNESS = 'workbuddy-gw'          # 模型网关的 agent 名/sid（网关本体是后续任务，先钉形状）
GW_SID = SERVICE_SID_PREFIX + GW_HARNESS
AGENT_DESC = '桥接用法：WorkBuddy harness（serve 宿桥）'
CAP_NAME = 'workbuddy问答'
CAP_DESC = '把问题转给本机 WorkBuddy 的大模型作答（推理在 WorkBuddy 内完成）'
POLL_INTERVAL = 2.0
ERR_CONNECT = '桥未连上 WorkBuddy（需带调试端口启动）'
ERR_SELECTORS = '桥选择器失效，需维护'
BRIDGE_JOIN_TIMEOUT = 190.0
CONV_MAP_NAME = 'bridge-conv.json'   # conv→话题映射，落数据根


def parse_ask_body(body) -> dict | None:
    """ask 正文 → 三层协议 dict 或 None。body 是 JSON 对象且 conv/q 都是 str →
    {'conv':…, 'q':…, 'ctx':…}（ctx 非 str 按 '' 收：网关侧契约里它可空，漏了
    或类型怪不算错）；非 str 的 body、非 JSON、非对象、conv/q 缺失或类型错 →
    None＝旧语义普通提问（调用侧记日志）。判值以协议签名为准，不看内容。
    """
    if not isinstance(body, str):
        return None
    try:
        obj = json.loads(body)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    conv, q = obj.get('conv'), obj.get('q')
    if not isinstance(conv, str) or not isinstance(q, str):
        return None
    ctx = obj.get('ctx')
    return {'conv': conv, 'q': q, 'ctx': ctx if isinstance(ctx, str) else ''}


def load_conv_map(store) -> dict:
    """conv→话题映射：{"<conv>": {"title": 标题, "ts": 时间}}，存数据根
    bridge-conv.json。文件不在、读不出（坏 JSON/解不开 UTF-8）、读出来不是对象
    都返回 {}——映射丢了只丢回切（退到降级层），不该让桥答不了题。
    """
    try:
        obj = read_json(Path(store.root) / CONV_MAP_NAME)
    except (ValueError, OSError):
        return {}
    return obj if isinstance(obj, dict) else {}


def save_conv_map(store, mapping) -> None:
    """整份覆盖写 conv→话题映射（write_json：临时文件＋改名，Windows 被占重试）。
    写失败抛 OSError 由调用侧记日志——答案已在手，映射丢了下次回切退到降级层。
    """
    write_json(Path(store.root) / CONV_MAP_NAME, mapping)


def run_cli(root: Path, args: list[str], input: str | None = None,
            sid: str = BRIDGE_SID) -> tuple[int, str, str]:
    """以指定服务身份（默认桥身份 BRIDGE_SID，网关传 GW_SID）跑一次 cli 子进程，
    返回 (rc, stdout, stderr) 文本三元组。

    解释器用 sys.executable、cli 路径取 link/cli.py 的真实位置（worktree 内自洽，
    不硬编码主检出路径）。环境在 os.environ 上盖三件：ZCODE_SESSION_ID（sid，
    服务身份）、LINK_DATA（数据根绝对路径）、PYTHONUTF8=1。正文（input）编码成
    UTF-8 字节经 stdin 传，communicate 并发写读——不许先 wait 再读，32k 正文会
    先塞死管道。rc 与 stderr 原样交回调用侧：失败要响由调用侧记日志，本函数
    不判断成败、不抛——子进程失败不该让服务线程冒异常出去打断串行队列。
    """
    proc = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name('cli.py')), *args],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=dict(os.environ, ZCODE_SESSION_ID=sid,
                 LINK_DATA=str(Path(root).resolve()), PYTHONUTF8='1'))
    out, err = proc.communicate(input.encode('utf-8') if input is not None else None)
    return (proc.returncode, out.decode('utf-8', errors='replace'),
            err.decode('utf-8', errors='replace'))


def startup_service(store, name, sid, desc, harness, caps_spec, cli, stop_event,
                    sleep, log) -> bool:
    """服务身份的启动三步时序（Bridge 与网关 Gateway 共用，身份零重构）：① 注册
    请求入队（--harness harness：服务注册进自己的部门）→ ② 轮询等 agents/<名>.json
    出现且 session_id 是本服务（名字被占＝记日志、歇一个轮询间隔后重试①——注册
    会被 router 拒掉，但不自作主张换名）→ ③ 能力项请求（caps_spec 为 None 时只
    注册不发——网关就没有能力项）。②没完成绝不发③；停止事件置位时返回 False
    （未发③），一路走通返回 True。cli 是注入的子进程通道（(args, input) ->
    (rc, stdout)，会话 ID 身份由注入方决定——Bridge 传 self._cli，网关传自己的）。"""
    while True:
        if stop_event.is_set():
            return False
        cli(['register', '--name', name, '--desc', desc, '--harness', harness])
        log('注册请求已入队：%s' % name)
        confirmed = _wait_registered(store, name, sid, stop_event, sleep, log)
        if confirmed is None:      # 停止
            return False
        if confirmed:              # 注册确认 → ③
            break
        sleep(POLL_INTERVAL)       # 名字被占（已记日志）：歇一轮再重试 ①
    if caps_spec is not None:
        cli(['caps', '--add', caps_spec])
        log('能力项请求已入队：%s' % caps_spec.split('=', 1)[0])
    return True


def _wait_registered(store, name, sid, stop_event, sleep, log):
    """② 轮询等注册确认。True＝确认（可发能力项）；False＝名字被占（外层重试①）；
    None＝停止事件置位（不再往下走）。读不出的 agent 记录当作还没出现，继续等——
    router 处理完注册之前，等就是唯一正确的事。"""
    while True:
        if stop_event.is_set():
            log('停止请求：注册等待中止（未发能力项）')
            return None
        try:
            rec = store.agent(name)
        except (ValueError, OSError):
            rec = None  # 文件手改坏或被占着：当作还没出现
        if rec is not None:
            if rec.get('session_id') == sid:
                log('注册确认：agents/%s.json' % name)
                return True
            log('名字被占：agents/%s.json 的 session_id 不是本服务，稍后重试注册' % name)
            return False
        sleep(POLL_INTERVAL)


def _parse_inbox(text: str) -> list[dict]:
    """inbox 子进程的输出 → 消息列表：先试 json.loads，失败（空箱时打印的是
    「（没有新消息）」，不是 JSON）当空表；不是列表、或混进非对象条目的取对象部分。"""
    try:
        msgs = json.loads(text)
    except ValueError:
        return []
    if not isinstance(msgs, list):
        return []
    return [m for m in msgs if isinstance(m, dict)]


class Bridge:
    """harness 无关的桥。store 给数据根；driver_factory 每问造一个驱动（协议问
    认 .ask(q, new_topic=True)->str、.switch_topic(title)->bool、
    .current_topic_title()->str；旧语义问只调 .ask(q)）；sleep 可注入（测试操舵）。"""

    def __init__(self, store, driver_factory, sleep=time.sleep):
        self.store = store
        self.root = Path(store.root)
        self.driver_factory = driver_factory
        self.sleep = sleep
        self.stop_event = threading.Event()
        self._thread = None
        self._current_conv = None    # 上一条协议问的 conv（进程内存）：同 conv＝续问

    # ---- 线程生命周期 ----

    def start(self) -> threading.Thread:
        """守护线程跑 run()，返回该线程（serve 收尾时 join 用）。"""
        self._thread = threading.Thread(target=self.run,
                                        name='link-bridge-%s' % BRIDGE_HARNESS, daemon=True)
        self._thread.start()
        return self._thread

    def stop(self) -> None:
        """置停止事件：此后不再认领新信；在制的问答照常答完。"""
        self.stop_event.set()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def run(self) -> None:
        """线程主循环：startup 之后每轮 poll_once 再睡 POLL_INTERVAL；循环体兜底
        异常（记日志、继续）——桥线程永远不因单轮异常死掉。启动也兜底：注册子进程
        起不来时记日志转入轮询（收件箱多半是空，路由照常，serve 重启即复位）。"""
        self._log('桥线程启动：%s' % BRIDGE_SID)
        try:
            try:
                self.startup()
            except Exception as exc:  # noqa: BLE001
                self._log('启动异常（转入轮询）：%s: %s' % (type(exc).__name__, exc))
            while not self.stop_event.is_set():
                try:
                    self.poll_once()
                except Exception as exc:  # noqa: BLE001
                    self._log('轮询异常（已继续）：%s: %s' % (type(exc).__name__, exc))
                if self.stop_event.is_set():
                    break
                self.sleep(POLL_INTERVAL)
        finally:
            self._log('停止收尾')

    # ---- 启动三步时序 ----

    def startup(self) -> None:
        """启动三步时序（抽成模块级 startup_service，Bridge 与网关共用；本方法只剩
        身份装配——名字/会话 ID/部门/能力项）。②没完成绝不发③；名字被占时记日志、
        歇一个轮询间隔后重试①；停止事件置位时直接返回，不发③。"""
        startup_service(self.store, BRIDGE_HARNESS, BRIDGE_SID, AGENT_DESC,
                        BRIDGE_HARNESS, CAP_NAME + '=' + CAP_DESC, self._cli,
                        self.stop_event, self.sleep, self._log)

    # ---- 轮询认领与回信 ----

    def poll_once(self) -> None:
        """认领一轮。停止事件置位直接返回（不认领新信）；收件箱无文件直接返回
        （零子进程快路径）；否则子进程 inbox 整箱认领，只答 kind=='ask' 的——其余
        （注册欢迎、caps 回执、bounce、通道通知）记一行日志丢弃，绝不喂给驱动——
        然后逐条串行 _answer_one。"""
        if self.stop_event.is_set():
            return
        if not any(self.store.inbox_dir(BRIDGE_HARNESS).glob('*.json')):
            return
        _rc, out = self._cli(['inbox'])    # 失败已记日志：当空表继续（信没被认领，下轮再试）
        msgs = _parse_inbox(out)
        for msg in msgs:
            if msg.get('kind') != 'ask':
                self._log('丢弃非 ask 消息：%s（kind=%s）：%s'
                          % (msg.get('id'), msg.get('kind'),
                             _snippet(msg.get('body'))))
                continue
            self._answer_one(msg)

    def _answer_one(self, msg) -> None:
        """答一条提问：qid＝消息编号；正文先过 parse_ask_body——None＝旧语义普通
        提问（记日志，原文照打、每问新开话题），dict＝协议问，交给 _ask_synced 走
        对话同步三层。驱动一问一实例（自愿接日志的驱动——暴露可设 log 属性——创建后
        拿到桥的日志，降级续聊这类事件由此回传 bridge.log）；ConnectError→
        ERR_CONNECT、其余异常→ERR_SELECTORS、成功→原文；一律子进程 answer 回信
        （正文经 stdin），rc＝0 才记「回信」，rc≠0 由 _cli 记失败行。异常边界只包
        驱动调用——子进程回信本身抛的异常交给外层循环兜底记日志。"""
        qid = msg['id']
        body = msg.get('body', '')
        parsed = parse_ask_body(body)
        if parsed is None:
            # 旧语义问每问新开话题：页面话题已换，清掉 conv 指针——下一条同 conv
            # 的协议问才会走回切/降级，而不是续进错话题（Task 5 复审的携带修复）
            self._current_conv = None
            self._log('认领提问：%s（来自 %s，%d 字，旧语义普通提问，每问新开话题）：%s'
                      % (qid, msg.get('from', '?'),
                         len(body) if isinstance(body, str) else 0, _snippet(body)))
        else:
            self._log('认领提问：%s（来自 %s，conv %s）'
                      % (qid, msg.get('from', '?'), parsed['conv']))
        try:
            drv = self.driver_factory()
            if hasattr(drv, 'log'):
                drv.log = self._log    # 最小缝：不暴露 log 属性的驱动不受打扰
            if parsed is None:
                answer = drv.ask(body)
            else:
                answer = self._ask_synced(drv, parsed)
        except ConnectError as exc:
            answer = ERR_CONNECT
            self._log('回答失败：%s（连接失败：%s）' % (qid, exc))
        except Exception as exc:  # noqa: BLE001  驱动侧任何失败都要响，不能石沉大海
            answer = ERR_SELECTORS
            self._log('回答失败：%s（%s: %s）' % (qid, type(exc).__name__, exc))
        rc, _out = self._cli(['answer', qid, '--body', '-'], input=answer)
        if rc == 0:                    # 失败的那条已认领进归档、无补救：失败行由 _cli 响亮记录
            self._log('回信：%s（%d 字）' % (qid, len(answer)))

    # ---- 对话同步三层 ----

    def _ask_synced(self, drv, parsed) -> str:
        """协议问的三层判定：同 conv（_current_conv）＝续问，不点新建直接打字；
        换 conv 且映射有＝回切 switch_topic(标题)，成功后照旧续问、失败降级；
        新 conv 或降级＝新建话题，ctx 非空时把压缩历史前缀进首条（_with_ctx）。
        走新建路径的答完把话题标题记进 conv 映射（_remember_topic）、更新
        _current_conv；回切/降级都记 bridge.log（新 conv 不记——那是常态不是事件）。
        """
        conv, q, ctx = parsed['conv'], parsed['q'], parsed['ctx']
        if conv == self._current_conv:
            self._log('续问（conv %s）：不点新建，直接打字' % conv)
            return drv.ask(q, new_topic=False)
        mapping = load_conv_map(self.store)
        rec = mapping.get(conv)
        title = rec.get('title') if isinstance(rec, dict) else ''
        if not isinstance(title, str):
            title = ''                 # 手改坏的条目：当没有标题，走降级
        if title and drv.switch_topic(title):
            self._log('回切话题「%s」（conv %s）' % (title, conv))
            self._current_conv = conv
            return drv.ask(q, new_topic=False)
        if rec is not None:
            # 映射有却回切不上（话题被手动清掉、标题读不出）：降级，上下文不断
            self._log('回切失败（侧栏没有话题「%s」），降级：新建话题＋压缩历史'
                      % (title or conv))
        answer = drv.ask(self._with_ctx(ctx, q), new_topic=True)
        self._remember_topic(drv, conv, q)
        self._current_conv = conv
        return answer

    @staticmethod
    def _with_ctx(ctx: str, q: str) -> str:
        """ctx 非空时把压缩历史前缀进首条（逐字 '先前对话：\\n<ctx>\\n\\n<q>'，
        降级/新 conv 共用同一个形状）；空 ctx＝原文照打。"""
        return '先前对话：\n%s\n\n%s' % (ctx, q) if ctx else q

    def _remember_topic(self, drv, conv, q) -> None:
        """答完新话题记账：读驱动 current_topic_title()（读不到用 q 前 30 字兜底）
        写进 conv 映射。记账不拖垮答案：读标题抛的异常记日志按读不到处理、写映射
        失败同样只记日志——答案已在手，不能为记账丢答案（映射丢了下次回切退到
        降级层，问答本身无损）。"""
        try:
            title = drv.current_topic_title()
        except Exception as exc:  # noqa: BLE001
            self._log('读话题标题失败（按问题前 30 字兜底）：%s: %s'
                      % (type(exc).__name__, exc))
            title = ''
        if not isinstance(title, str) or not title:
            title = q[:30]
        mapping = load_conv_map(self.store)
        mapping[conv] = {'title': title, 'ts': time.time()}
        try:
            save_conv_map(self.store, mapping)
        except OSError as exc:
            self._log('写 conv 映射失败（下次回切退到降级层）：%s' % exc)

    def _cli(self, args, input=None):
        """跑一次 cli 子进程并替调用侧看着成败：rc≠0 向 bridge.log 记一行失败
        （子命令名＋stderr 尾部 200 字），返回 (rc, stdout)。绝不抛——记日志后
        按现状继续，不冒异常打断串行队列。"""
        rc, out, err = run_cli(self.root, args, input=input)
        if rc != 0:
            self._log('cli 子进程失败（%s）：rc=%d，stderr：%s'
                      % (args[0], rc, ' '.join(err.split())[-200:]))
        return rc, out

    # ---- 日志 ----

    def _log(self, text: str) -> None:
        """一行一条写 <数据根>/log/bridge.log（时间＋事件）；正文里的换行折成空格，
        保住一行一条；写不出（磁盘满、被占死）不拖垮桥。"""
        try:
            path = self.store.log_dir / 'bridge.log'
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, 'a', encoding='utf-8') as f:
                f.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'),
                                     ' '.join(str(text).split())))
        except OSError:
            pass


def _snippet(body, limit=120) -> str:
    """丢弃日志里带的正文片段（回执的拒绝原因就在里面）：不是字符串当空串，
    超长截断，换行折成空格。"""
    text = body if isinstance(body, str) else ''
    return ' '.join(text[:limit].split())
