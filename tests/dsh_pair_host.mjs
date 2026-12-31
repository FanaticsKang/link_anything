import {apply} from '../link/dsh_plugin/index.js';
import {EventEmitter} from 'node:events';
// 用临时目录中的两个原端替身走完整插件，所有收发通过真正的本机服务。
const events = new EventEmitter();
const agents = new Map();
for (const sid of process.argv.slice(2)) {
  const session = { id: sid, header: { cwd: process.cwd() } };
  const emit = (type, data) => events.emit('session/event', session, { type, data });
  const agent = {
    session, status: 'idle', inbox: {}, whenIdle: async () => {},
    followup(message) {
      const text = message.content[0].text;
      const answer = JSON.parse(text.split('\n').at(-1));
      emit('user/message', message);
      answer.answer = 'from ' + sid;
      answer.question = text.includes('probe') ? 'where?' : '';
      emit('assistant/message', { message: { content: [{ type: 'text', text: JSON.stringify(answer) }] } });
      emit('turn/end', { reason: { kind: 'completed' } });
    },
  };
  agents.set(sid, agent);
}
apply({
  agents,
  on(name, fn) {
    events.on(name, fn);
    return () => events.off(name, fn);
  },
  effect(fn) {
    const off = fn();
    process.once('SIGTERM', off);
  },
  logger: { warn: console.warn },
});
