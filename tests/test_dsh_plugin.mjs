import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { deliver } from '../link/dsh_plugin/index.js';

const pair = { codex: 'a', dsh: 'b', root: 'local' };
const item = { id: 'x', body: 'host?' };

function harness() {
  const events = new EventEmitter();
  const log = [];
  const session = { id: 'b', header: { cwd: 'local' } };
  const agent = { session, status: 'idle', inbox: {}, whenIdle: async () => {} };
  const ctx = {
    agents: { get: id => id === 'b' ? agent : undefined },
    on: (name, fn) => {
      events.on(name, fn);
      return () => events.off(name, fn);
    },
  };
  const post = async data => {
    log.push(data);
    return data.state === 'idle' ? item : {};
  };
  const emit = (type, data, source = session) => events.emit('session/event', source, { type, data });
  return { agent, ctx, log, post, emit, events };
}

test('关闭、忙碌、错配工作区都不能投递', async () => {
  const { agent, ctx, post, log } = harness();
  await deliver(ctx, { ...pair, dsh: 'other' }, post);
  agent.status = 'running';
  await deliver(ctx, pair, post);
  agent.status = 'idle';
  agent.session.header.cwd = 'other';
  await deliver(ctx, pair, post);
  assert.deepEqual(log.map(entry => entry.state), ['closed', 'busy', 'closed']);
});

test('领取与发送之间关闭，不恢复、不重投', async () => {
  const { agent, ctx, post, log } = harness();
  await deliver(ctx, pair, async data => {
    ctx.agents.get = () => undefined;
    return post(data);
  });
  assert.equal(log[1].error, 'closed');
  assert.equal(agent.status, 'idle');
});

test('只取配对会话对应问题的最后一条助手回复', async () => {
  const { agent, ctx, post, log, emit, events } = harness();
  agent.followup = message => {
    assert.match(message.content[0].text, /host\?/);
    emit('user/message', message);
    emit('assistant/message', { message: { content: [{ type: 'text', text: 'progress' }] } });
    emit('assistant/message', { message: { content: [
      { type: 'thinking', text: 'private' },
      { type: 'text', text: '{"id":"x","answer":"yes","question":"commit?"}' },
    ] } });
    emit('assistant/message', { message: { content: [{ type: 'text', text: 'other' }] } }, { id: 'z' });
    emit('turn/end', { reason: { kind: 'completed' } });
  };
  await deliver(ctx, pair, post);
  assert.deepEqual(log[1], { op: 'result', id: 'x', answer: 'yes', question: 'commit?' });
  assert.equal(events.listenerCount('session/event'), 0);
});

test('错误问题号或中断均不返回答案', async () => {
  for (const [id, kind] of [['other', 'completed'], ['x', 'aborted']]) {
    const { agent, ctx, post, log, emit } = harness();
    agent.followup = message => {
      emit('user/message', message);
      const text = JSON.stringify({ id, answer: 'unrelated' });
      emit('assistant/message', { message: { content: [{ type: 'text', text }] } });
      emit('turn/end', { reason: { kind } });
    };
    await deliver(ctx, pair, post);
    assert.equal(log[1].error, 'failed');
    assert.equal(log[1].answer, undefined);
  }
});
