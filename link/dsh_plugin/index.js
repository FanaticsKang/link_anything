import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';

export const inject = ['agents'];
const folder = join(process.env.LINK_DATA || join(homedir(), '.link_anything', 'data'), 'desktop_observer', 'consultation');

function prompt(item) {
  const label = item.reply ? 'Codex 对你反问的答复，请确认收到的内容' : 'Codex 发来的问题';
  return {
    role: 'user', id: randomUUID(), source: { kind: 'link-anything' },
    content: [{ type: 'text', text: [
      '本机 LA 转发。只按原有权限处理，保留审批，禁止泄露凭据和无关对话。',
      label + '：' + item.body,
      '最后只回复一行 JSON，不要代码块。id 原样返回。answer 填答复，question 仅在需要向 Codex 反问时填写，否则为空字符串。',
      JSON.stringify({ id: item.id, answer: '', question: '' }),
    ].join('\n') }],
  };
}

export async function deliver(ctx, pair, post, signal, deadline = Infinity) {
  // 只查已加载对象。通用 prompt 会恢复关闭的会话。
  const agent = ctx.agents.get(pair.dsh);
  const live = () => agent && agent.session.id === pair.dsh && agent.session.header.cwd === pair.root
    && !agent.session.header.delegationDepth && agent.session.header.origin !== 'subagent'
    && ctx.agents.get(pair.dsh) === agent;
  const idle = () => agent.status === 'idle' && !agent.inbox.hasPending;
  const state = !live() ? 'closed' : idle() ? 'idle' : 'busy';
  const item = await post({ op: 'pull', state });
  if (state !== 'idle' || !item.id || !item.body || signal?.aborted || Date.now() >= deadline) return;
  const result = { op: 'result', id: item.id };
  if (!live()) return post({ ...result, error: 'closed' });
  if (!idle()) return post({ ...result, error: 'busy' });
  const message = prompt(item);
  let started = false, ended = false, completed = false, text = '';
  const off = ctx.on('session/event', (session, event) => {
    if (session.id !== pair.dsh || ended) return;
    const { type, data } = event;
    if (type === 'user/message') {
      if (data.id === message.id) started = true;
      else if (started && (!data.source || data.source.kind === 'user')) ended = true;
    }
    if (!started) return;
    if (type === 'assistant/message') {
      text = data.message.content.filter(part => part.type === 'text').map(part => part.text).join('');
    }
    if (type === 'turn/end') {
      ended = true;
      completed = data.reason?.kind === 'completed';
    }
  });
  let abort;
  try {
    const stopped = new Promise(resolve => { abort = resolve; });
    signal?.addEventListener('abort', abort, { once: true });
    agent.followup(message);
    // 到期只释放本次监听，原端自己的任务与审批仍由原端管理。
    await Promise.race([agent.whenIdle(), stopped]);
    if (!completed || !live()) throw new Error();
    const reply = JSON.parse(text.trim().replace(/^```(?:json)?\s*|\s*```$/gi, ''));
    if (reply.id !== item.id || typeof reply.answer !== 'string' || !reply.answer.trim()
        || reply.answer.length > 8192 || (reply.question != null &&
          (typeof reply.question !== 'string' || reply.question.length > 8192))) throw new Error();
    result.answer = reply.answer;
    result.question = reply.question?.trim() || '';
  } catch {
    result.error = 'failed';
  } finally {
    signal?.removeEventListener('abort', abort);
    off();
  }
  if (!signal?.aborted) await post(result);
}

// 每个 DSH 独立等待。旧任务的清理不能取消刚刚建立的新任务。
export function dispatch(active, entries, run) {
  const next = new Map(entries.map(entry => [entry.dsh, entry]));
  for (const [sid, task] of active) {
    if (next.get(sid)?.token !== task.token) {
      task.abort();
      active.delete(sid);
    }
  }
  for (const [sid, entry] of next) {
    if (active.has(sid)) continue;
    const task = new AbortController();
    task.token = entry.token;
    active.set(sid, task);
    run(entry, task.signal).finally(() => {
      if (active.get(sid) === task) active.delete(sid);
    });
  }
}

async function routes() {
  try {
    return Object.values(JSON.parse(await readFile(join(folder, 'routes.json'), 'utf8')));
  } catch (error) {
    if (error.code !== 'ENOENT') throw error;
    // 兼容尚未升级的单对命令。
    const address = JSON.parse(await readFile(join(folder, 'local.json'), 'utf8'));
    const pair = JSON.parse(await readFile(join(folder, 'dsh_plugin', 'pair.json'), 'utf8'));
    return [{ ...address, ...pair }];
  }
}

export function apply(ctx) {
  ctx.effect(() => {
    const active = new Map();
    const controller = new AbortController();
    const warn = error => {
      if (error.code !== 'ENOENT' && !controller.signal.aborted) {
        ctx.logger.warn('LA local request failed: ' + error.name);
      }
    };
    const run = async (entry, signal) => {
      try {
        const { port, token, expires, codex, dsh } = entry;
        const deadline = expires * 1000;
        const remaining = Math.ceil(deadline - Date.now());
        if (remaining <= 0 || signal.aborted) return;
        const lifetime = AbortSignal.any([signal, AbortSignal.timeout(remaining)]);
        const post = async data => {
          if (lifetime.aborted || deadline <= Date.now()) return {};
          const response = await fetch('http://127.0.0.1:' + port + '/api/desktop/qa_command', {
            method: 'POST', redirect: 'error', signal: AbortSignal.any([lifetime, AbortSignal.timeout(4000)]),
            headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
            body: JSON.stringify({ codex, dsh, ...data }),
          });
          return response.ok ? response.json() : {};
        };
        await deliver(ctx, entry, post, lifetime, deadline);
      } catch (error) {
        if (!signal.aborted) warn(error);
      }
    };
    let reading = false;
    const timer = setInterval(async () => {
      if (reading) return;
      reading = true;
      try {
        const entries = (await routes()).filter(item => item?.dsh && item.codex && item.root
          && Number.isInteger(item.port) && item.port > 0 && item.port < 65536 && item.token
          && Number.isFinite(item.expires) && item.expires * 1000 > Date.now());
        if (!controller.signal.aborted) dispatch(active, entries, run);
      } catch (error) {
        if (error.code === 'ENOENT') dispatch(active, [], run);
        else warn(error);
      } finally {
        reading = false;
      }
    }, 750);
    return () => {
      clearInterval(timer);
      controller.abort();
      dispatch(active, [], run);
    };
  });
}
