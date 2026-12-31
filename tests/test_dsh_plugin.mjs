import test from 'node:test';
import assert from 'node:assert/strict';
import { EventEmitter } from 'node:events';
import { deliver, dispatch } from '../link/dsh_plugin/index.js';

test('不同目标并行，同一目标未结束时跳过，撤销只释放该目标', async () => {
  const live = new Map();
  const sent = [];
  const deliverOne = async (entry, signal) => {
    sent.push(entry.dsh);
    await new Promise(resolve => signal.addEventListener('abort', resolve, {once:true}));
  };
  const first = { dsh:'one', token:'a' };
  const second = { dsh:'two', token:'b' };
  dispatch(live, [first, second], deliverOne);
  dispatch(live, [first, second], deliverOne);
  assert.deepEqual(sent, ['one','two']);
  const old = live.get('one');
  dispatch(live, [second], deliverOne);
  assert.equal(old.signal.aborted, true);
  assert.equal(live.get('two').signal.aborted, false);
  dispatch(live, [first, second], deliverOne);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(live.size, 2);
  dispatch(live, [], deliverOne);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(live.size, 0);
});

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

test('已领取但尚未发送时变忙，明确告知本机队列', async () => {
  const { agent, ctx, post, log } = harness();
  await deliver(ctx, pair, async data => {
    agent.status = 'running';
    return post(data);
  });
  assert.deepEqual(log[1], { op: 'result', id: 'x', error: 'busy' });
});

test('等待时过期会解除监听，原会话可以自行继续执行', async () => {
  const { agent, ctx, post, log, events } = harness();
  const controller = new AbortController();
  agent.followup = () => {};
  let finish;
  agent.whenIdle = () => new Promise(resolve => { finish = resolve; });
  const active = deliver(ctx, pair, post, controller.signal);
  await new Promise(resolve => setImmediate(resolve));
  controller.abort();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(events.listenerCount('session/event'), 0);
  finish();
  await active;
  assert.equal(log.length, 1);
});

test('网络返回时已经过期则不投递', async () => {
  const { agent, ctx, post, log } = harness();
  let sent = false;
  agent.followup = () => { sent = true; };
  await deliver(ctx, pair, post, undefined, Date.now() - 1);
  assert.equal(sent, false);
  assert.equal(log.length, 1);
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

test('同一会话插入用户消息后不会串回其他回答', async () => {
  const { agent, ctx, post, log, emit } = harness();
  agent.followup = message => {
    emit('user/message', message);
    emit('user/message', { id: 'other', role: 'user' });
    const text = JSON.stringify({ id: 'x', answer: 'unrelated' });
    emit('assistant/message', { message: { content: [{ type: 'text', text }] } });
    emit('turn/end', { reason: { kind: 'completed' } });
  };
  await deliver(ctx, pair, post);
  assert.equal(log[1].error, 'failed');
});
