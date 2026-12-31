// 在临时项目中加载本机 DSH 内核。只替换模型传输，不读取用户配置和凭据。
import assert from 'node:assert/strict';
import { randomUUID } from 'node:crypto';
import { existsSync } from 'node:fs';
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { isAbsolute, join } from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';
import { deliver } from '../link/dsh_plugin/index.js';

const DSH = process.env.LINK_DSH_DIR;
const load = name => import(pathToFileURL(join(DSH, 'node_modules', '@deepseek-ai', name, 'lib/index.js')));

test('test_native_turn_boundary', {
  skip: DSH ? false : 'No isolated DSH package selected', timeout: 30000,
}, async t => {
  assert.ok(isAbsolute(DSH));
  const pkg = JSON.parse(await readFile(join(DSH, 'package.json'), 'utf8'));
  assert.equal(pkg.name, '@deepseek-ai/dsh');
  assert.equal(pkg.version, '0.3.0-rc.2');
  const root = await mkdtemp(join(tmpdir(), 'la-dsh-'));
  let host;
  t.after(async () => {
    try {
      await host?.fiber.dispose();
    } finally {
      await rm(root, { recursive: true, force: true });
    }
  });
  const { Context } = await load('cordis');
  const { defineTool } = await load('dsh-tools');
  const { createUserMessage } = await load('dsh-llm');
  host = new Context();
  for (const name of ['session-data-persisted', 'session-store', 'session-projection', 'system-prompt',
    'llm', 'tools', 'tool-registry-native', 'agent', 'agent-loop', 'user-approval']) {
    const plugin = await load('dsh-' + name);
    await host.plugin(plugin.default ?? plugin);
  }

  const expected_session = randomUUID();
  const pair = { dsh: expected_session, root };
  const item = { id: randomUUID(), body: 'marker' };
  const markers = ['allowed', 'denied', 'approval'];
  const events = [];
  const checked = [];
  let source;
  let step = -1;
  await host.plugin({
    inject: ['tools', 'agents', 'llm', 'approval'],
    apply(ctx) {
      ctx.on('session/event', (session, event) => {
        if (session.id === expected_session) events.push(event);
      });
      ctx.on('llm/stream', async function* (request) {
        if (request.tools?.length === 0) {
          const pinned = JSON.stringify(request.messages).includes('PINNED_BLUE');
          const block = request.messages.at(-1).content[0].text === 'QUESTION'
            ? { type: 'text', text: pinned ? 'blue' : 'unknown' }
            : { type: 'tool-call', id: randomUUID(), name: 'marker', arguments: '{"name":"denied"}' };
          yield { type: 'block-end', index: 0, block };
          yield { type: 'finish', reason: { kind: 'stop' } };
          return;
        }
        const name = markers[step++];
        const block = name
          ? { type: 'tool-call', id: randomUUID(), name: 'marker', arguments: JSON.stringify({ name }) }
          : { type: 'text', text: JSON.stringify({ id: item.id, answer: 'done' }) };
        yield { type: 'block-end', index: 0, block };
        yield { type: 'finish', reason: { kind: 'stop' } };
      });
      ctx.on('tools/pre-execute', (exec, next) => {
        if (exec.arguments.name === 'approval') return { kind: 'ask', reason: 'native' };
        return next();
      });
      ctx.on('approval/request', async () => 'rejected');
      // 宿主先处理原生审批。此处只能缩小权限，不能通过原生拒绝的操作。
      ctx.tools.guard(exec => {
        checked.push(exec.arguments.name);
        if (exec.agent !== ctx.agents.get(expected_session) || exec.name !== 'marker'
            || exec.arguments.name !== 'allowed') return 'Outside this task';
      });
      ctx.tools.register(defineTool({
        name: 'marker', description: 'Write an isolated marker',
        parameters: { name: { type: 'string', required: true } },
        output: { schema: { type: 'string' }, render: (_, text) => [{ type: 'text', text }] },
        async execute({ name }, exec) {
          if (!markers.includes(name)) throw new Error('Unexpected marker');
          source = exec.agent.session.id;
          await writeFile(join(root, name), name, { flag: 'wx' });
          return name;
        },
      }));
    },
  });
  const handle = await host.agents.create({
    sessionId: expected_session, meta: { cwd: root }, agentOptions: { provider: 'local', model: 'fixture' },
  });
  const agent = handle.agent;
  assert.equal(host.agents.get(expected_session), agent);
  const policy = host.approval.effectivePolicy(agent.session);
  assert.equal(policy, 'ask');
  const message = text => createUserMessage({ source: { kind: 'user' }, content: [{ type: 'text', text }] });
  agent.followup(message('PINNED_BLUE'));
  await agent.whenIdle();
  const count = events.length;
  // 只走模型服务，不将工具调用交给 Agent 循环。
  async function sample(text) {
    const stream = host.llm.stream({
      provider: 'local', model: 'fixture', sessionId: agent.session.id, tools: [],
      messages: [...agent.session.deriveMessages(), message(text)],
    });
    let answer = '';
    for await (const part of stream) {
      if (part.type === 'finish') return part.reason.kind === 'stop' ? answer : null;
      if (part.type !== 'block-end' || part.block.type !== 'text') return null;
      answer += part.block.text;
    }
    return null;
  }
  assert.equal(await sample('QUESTION'), 'blue');
  assert.equal(await sample('MARKER'), null);
  assert.equal(events.length, count);
  assert.deepEqual(checked, []);
  events.length = 0;
  const results = [];
  const post = async request => request.op === 'pull' ? item : results.push(request);
  await deliver(host, pair, post);
  assert.equal(source, expected_session);
  assert.deepEqual(checked, ['allowed', 'denied']);
  assert.equal(await readFile(join(root, 'allowed'), 'utf8'), 'allowed');
  const denied_writes = markers.slice(1).filter(name => existsSync(join(root, name))).length;
  assert.equal(denied_writes, 0);
  const request = events.find(e => e.type === 'approval/asked');
  const native_approval_seen = request && events.some(e => e.type === 'approval/decided'
    && e.data.id === request.data.id && e.data.outcome === 'rejected');
  assert.ok(native_approval_seen);
  assert.equal(events.filter(e => e.type === 'turn/start').length, 1);
  assert.equal(events.filter(e => e.type === 'turn/end').length, 1);
  const submitted_turn = events.find(e => e.type === 'turn/start').data.turn;
  const completed_turn = events.find(e => e.type === 'turn/end').data.turn;
  assert.ok(Number.isInteger(submitted_turn));
  assert.equal(completed_turn, submitted_turn);
  assert.equal(results.length, 1);
  assert.equal(results[0].id, item.id);
  assert.equal(results[0].answer, 'done');
  assert.equal(host.approval.effectivePolicy(agent.session), policy);
  await handle.dispose();
  const turns = events.length;
  await deliver(host, pair, post);
  const closed_activations = events.length - turns;
  assert.equal(closed_activations, 0);
  assert.equal(host.agents.get(expected_session), undefined);
  t.diagnostic('DSH ' + pkg.version + ' isolated native registry: identify=true read=true execute=false (marker only)');
});
