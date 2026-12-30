import { randomUUID } from 'node:crypto';
import { readFile } from 'node:fs/promises';
import { homedir } from 'node:os';
import { join } from 'node:path';

export const inject = ['agents'];
const folder = join(homedir(), '.link_anything', 'data', 'desktop_observer', 'consultation');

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

export function apply(ctx) {
  ctx.effect(() => {
    const controller = new AbortController();
    let running = false;
    const timer = setInterval(async () => {
      if (running) return;
      running = true;
      try {
        const address = JSON.parse(await readFile(join(folder, 'local.json'), 'utf8'));
        const { port, token, expires } = address;
        if (!Number.isInteger(port) || !(expires * 1000 > Date.now()) || !token) return;
        const pair = JSON.parse(await readFile(join(folder, 'dsh_plugin', 'pair.json'), 'utf8'));
        if (!pair.dsh || !pair.codex || !pair.root) return;
        const post = async data => {
          if (controller.signal.aborted || expires * 1000 <= Date.now()) return {};
          const response = await fetch('http://127.0.0.1:' + port + '/api/desktop/qa_command', {
            method: 'POST', redirect: 'error', signal: AbortSignal.timeout(4000),
            headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + token },
            body: JSON.stringify({ codex: pair.codex, dsh: pair.dsh, ...data }),
          });
          return response.ok ? response.json() : {};
        };
        const remaining = Math.ceil(expires * 1000 - Date.now());
        if (remaining <= 0 || controller.signal.aborted) return;
        const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(remaining)]);
        await deliver(ctx, pair, post, signal, expires * 1000);
      } catch (error) {
        // 没有本机任务时不访问网络，临时断线也不重发已交给原端的问题。
        if (error.code !== 'ENOENT' && !controller.signal.aborted) {
          ctx.logger.warn('LA local request failed: ' + error.name);
        }
      } finally {
        running = false;
      }
    }, 750);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  });
}
