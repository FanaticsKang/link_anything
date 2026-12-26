// 本文件既是 dsh 的进程级插件，也是启动前只读的配置解析入口。
import {createHash} from 'node:crypto'
import {existsSync, readFileSync, renameSync, unlinkSync, writeFileSync} from 'node:fs'
import {createRequire} from 'node:module'
import {homedir} from 'node:os'
import {join, resolve} from 'node:path'
import {fileURLToPath} from 'node:url'
import {parseEnv} from 'node:util'

export const name = 'link-dsh-provider'
export const inject = ['llm']
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i

function catalog(script, profile, balance) {
  const require = createRequire(script)
  const boot = require('@deepseek-ai/dsh-app-boot')
  const home = resolve(process.env.DSH_HOME || join(homedir(), '.dsh'))
  const folder = join(home, 'profiles', profile)
  // 直接组合补丁，绕过初始化、旧配置迁移和配置表达式求值。
  const manifest = boot.readProfileManifest('dsh', folder)
  const files = (manifest.dsh?.profile?.bundles ?? []).flatMap(bundle => {
    const dir = boot.resolveBundleDir('dsh', bundle, script, folder)
    return boot.bundlePatchPaths(dir, boot.readProfileManifest('dsh', dir).dsh.bundle)
  })
  files.push(join(folder, 'cordis.patch.yml'), join(home, 'cordis.patch.yml'))
  const layers = files.map(file => boot.loadOptionalPatches('dsh', file) ?? [])
  const entries = boot.composeEntries(layers).filter(row => !row.disabled)
  const credentials = require('@deepseek-ai/dsh-credentials-local')
  const store = entries.find(row => row.name === '@deepseek-ai/dsh-credentials-local')
  const path = credentials.resolveSpec(store?.config ?? {}).filename
  const doc = credentials.parseCredentialsDocument(
    store && existsSync(path) ? readFileSync(path, 'utf8') : '', path)
  const env_path = join(home, '.env')
  const env = existsSync(env_path) ? parseEnv(readFileSync(env_path, 'utf8')) : {}
  const available = key => !key || Boolean((doc.refs.get(key) ?? process.env[key] ?? env[key])?.trim())
  const rows = []
  function add(row, provider, label, config, models) {
    if (!provider || !models?.length) return
    const ids = models.map(item => item.id).filter(id => typeof id === 'string' && id)
    if (!ids.length) return
    const identity = [files, row.id, row.name, provider, config.api, config.baseURL, config.apiKeyEnv, path]
    const stamp = createHash('sha256').update(JSON.stringify(identity)).digest('hex')
    rows.push({id: provider, label: label || provider, provider, model: ids[0], models: ids, stamp})
  }
  for (const row of entries) {
    const config = row.config ?? {}
    if (row.name === '@deepseek-ai/dsh-llm-pi-ai' || row.name === '@deepseek-ai/dsh-llm-pi-ai/provider') {
      const providers = config.provider ? {[config.provider]: config} : config.providers
      for (const [provider, spec] of Object.entries(providers ?? {})) {
        if (available(spec.apiKeyEnv)) add(row, provider, spec.displayName, spec, spec.models)
      }
      continue
    }
    const account = row.name === '@deepseek-ai/dsh-llm-deepseek-account'
    if (!account && row.name !== '@deepseek-ai/dsh-llm-deepseek-api-key') continue
    const key = config.apiKeyEnv ?? 'DEEPSEEK_API_KEY'
    if (account ? !doc.records.has('deepseek-account-platform/default') : !available(key)) continue
    const endpoint = config.baseURL?.__jsExpr === 'process.env.DEEPSEEK_BASE_URL'
      ? process.env.DEEPSEEK_BASE_URL : config.baseURL
    const options = require('@deepseek-ai/dsh-llm-deepseek').resolveAdapterOptions({
      ...config, baseURL: endpoint ?? process.env.DEEPSEEK_BASE_URL ?? env.DEEPSEEK_BASE_URL,
    })
    if (balance && !account && key === 'DEEPSEEK_API_KEY' &&
        /^https:\/\/api\.deepseek\.com(?:\/v1|\/anthropic)?\/?$/.test(options.baseURL)) {
      return read_balance(doc.refs.get(key) ?? process.env[key] ?? env[key])
    }
    add(row, account ? 'deepseek-account' : 'deepseek-official',
      account ? 'DeepSeek Account' : 'DeepSeek API', {...config, baseURL: options.baseURL}, options.models)
  }
  return balance ? '' : {rows, files:[...files, path, env_path, join(folder,'package.json')]}
}

// 认证信息只在 dsh 解析进程内使用，不传给工作台或跟随跳转。
async function read_balance(token) {
  const result = await fetch('https://api.deepseek.com/user/balance', {
    headers:{Authorization:'Bearer ' + token}, redirect:'error', signal:AbortSignal.timeout(6000),
  })
  if (!result.ok) return ''
  const data = await result.json()
  return (data.balance_infos ?? []).filter(item =>
    ['CNY','USD'].includes(item.currency) && /^-?\d+(?:\.\d+)?$/.test(item.total_balance))
    .map(item => '余额 ' + (item.currency === 'CNY' ? '¥' : '$') + item.total_balance).join(' · ')
}

if (process.argv[1] && resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  try {
    process.stdout.write(JSON.stringify(await catalog(process.argv[2], process.argv[3], process.argv[4]==='balance')))
  } catch {
    process.exitCode = 1
  }
}

function read_request(folder) {
  try {
    return JSON.parse(readFileSync(join(folder, 'request.json'), 'utf8'))
  } catch {
    return null
  }
}

function publish(folder, file, data) {
  try {
    const path = join(folder, file)
    writeFileSync(path + '.tmp', JSON.stringify(data))
    renameSync(path + '.tmp', path)
  } catch {
    // 终端关闭时宿主可能已经删除独占目录。
  }
}

export function apply(ctx, {folder, selection}) {
  const efforts = new Map()
  const key = route => JSON.stringify([route.provider, route.model])
  let active
  let models = {}
  let startup_error
  let last_id
  let ready = false
  let auto_recap = false
  let stream
  let preview_timer

  // 只在进程独占临时目录里短暂保留公开正文，记录落盘后不再使用预览。
  function clear_preview() {
    stream = undefined
    clearTimeout(preview_timer)
    preview_timer = undefined
    for (const name of ['preview.json', 'preview.json.tmp']) {
      try { unlinkSync(join(folder, name)) } catch {}
    }
  }

  function publish_preview() {
    preview_timer = undefined
    const {turn, step, blocks} = stream
    publish(folder, 'preview.json', {session_id:active.session.id, turn, step, text:[...blocks.values()].join('\n')})
  }

  ctx.on('agent/assistant-stream', ({agent, frame}) => {
    if (!ready || agent !== active || !frame?.attemptId) return
    if (frame.type === 'start') {
      clear_preview()
      if (!Number.isSafeInteger(frame.turn) || !Number.isSafeInteger(frame.step)) return
      stream = {attempt:frame.attemptId, turn:frame.turn, step:frame.step, blocks:new Map(), index:0, size:0}
      return
    }
    if (!stream || stream.attempt !== frame.attemptId) return
    if (frame.index !== stream.index++) return clear_preview()
    if (frame.type === 'end') {
      if (frame.outcome?.kind !== 'committed' || frame.outcome.eventType !== 'assistant/message') return clear_preview()
      // 提交事件先于批量落盘，短暂保留最后一帧。同一轮次和步骤的正式记录始终优先。
      clearTimeout(preview_timer)
      publish_preview()
      stream = undefined
      preview_timer = setTimeout(clear_preview, 3000)
      preview_timer.unref()
      return
    }
    const part = frame.chunk
    if (!Number.isSafeInteger(part?.index)) return
    const final = part.type === 'block-end' && part.block?.type === 'text'
    if (!final && part.type !== 'text-delta') return
    const text = final ? part.block.text : part.text
    if (typeof text !== 'string') return clear_preview()
    const previous = stream.blocks.get(part.index) ?? ''
    stream.size += text.length - (final ? previous.length : 0)
    if (stream.size > 65536) return clear_preview()
    stream.blocks.set(part.index, final ? text : previous + text)
    if (preview_timer) return
    preview_timer = setTimeout(publish_preview, 80)
  })

  function state() {
    if (!active) return {}
    const route = active.model?.current?.()
    return {
      session_id: active.session.id, busy: active.status !== 'idle', models,
      provider: route?.provider ?? '', model: route?.model ?? '',
      reasoning_effort: route?.reasoningEffort ?? '', error: startup_error,
    }
  }

  async function select(agent, target) {
    const {provider, model, session_id} = target
    function check() {
      if (!UUID.test(session_id) || agent !== active || agent.session.id !== session_id) return 'session'
      if (agent.status !== 'idle') return 'busy'
      if (target.id && (!(Date.now() < target.expires) || read_request(folder)?.id !== target.id)) return 'expired'
    }
    const issue = check()
    if (issue) return issue
    if (!agent.model?.current || !agent.model.select || !agent.runMaintenance) return 'unsupported'
    try {
      const list = await ctx.llm.listModels(provider)
      models[provider] = list.map(item => item.id)
      if (!list.some(item => item.provider === provider && item.id === model)) return 'model'
      const info = await ctx.llm.resolveModelInfo(provider, model)
      if (info.provider !== provider || info.id !== model) return 'model'
      async function commit() {
        const error = check()
        if (error) return error
        const previous = agent.model.current()
        if (previous) efforts.set(key(previous), previous.reasoningEffort)
        const effort = efforts.get(key(target))
        if (effort && !info.reasoning?.efforts.some(item => item.id === effort)) return 'model'
        agent.model.select({provider, model, reasoningEffort: effort})
        const current = agent.model.current()
        if (current?.provider !== provider || current?.model !== model ||
            current?.reasoningEffort !== effort) return 'selection'
      }
      // 新建时 dsh 已在维护锁内派发 agent/created。运行中的请求需自行取得锁。
      return await (target.id ? agent.runMaintenance(commit) : commit())
    } catch {
      return 'selection'
    }
  }

  ctx.on('agent/created', async ({agent, source}) => {
    const header = agent.session.header
    if (!header || header.origin === 'subagent' || header.delegationDepth > 0) return
    clear_preview()
    active = agent
    auto_recap = source === 'resume'
    ready = false
    efforts.clear()
    publish(folder, 'status.json', {})
    try {
      const pairs = await Promise.all(ctx.llm.listProviders().map(async ({id}) => {
        const list = await ctx.llm.listModels(id).catch(() => [])
        return [id, list.map(item => item.id)]
      }))
      if (active !== agent) return
      models = Object.fromEntries(pairs.filter(([, ids]) => ids.length))
      const target = selection
      selection = null
      startup_error = target ? await select(agent, {...target, session_id: agent.session.id}) : undefined
    } catch {
      startup_error = 'unsupported'
    }
    if (active !== agent) return
    ready = true
    publish(folder, 'status.json', state())
  })
  ctx.on('agent/disposed', ({agent}) => {
    if (agent !== active) return
    clear_preview()
    ready = false
    active = undefined
    publish(folder, 'status.json', {})
  })
  ctx.on('agent/status', ({agent}) => {
    if (!ready || agent !== active) return
    if (agent.status === 'idle' && stream) clear_preview()
    auto_recap = false
    publish(folder, 'status.json', state())
  })
  // dsh-tui 0.21.3 恢复时会按上一轮请求头生成摘要。只拦截打开时的那一次。
  ctx.on('llm/stream', (options, next) => {
    if (!auto_recap || options.sessionId !== active?.session.id ||
        options.messages?.[0]?.source?.kind !== 'dsh-tui-recap') return next()
    auto_recap = false
    const settings = ctx.get?.('settings')?.describe({redactSecrets: true})
    if (settings?.find(row => row.ns === 'dsh-tui')?.value?.recapOnOpen === false) return next()
    return (async function* () {})()
  })
  ctx.on('session/event', (session, event) => {
    if (ready && session === active.session && event.type === 'model/selection') {
      publish(folder, 'status.json', state())
    }
  })
  const timer = setInterval(async () => {
    if (!ready) return
    const request = read_request(folder)
    if (!request?.id || request.id === last_id) return
    last_id = request.id
    const error = await select(active, request)
    if (last_id !== request.id) return
    if (!error) startup_error = undefined
    const result = state()
    publish(folder, 'status.json', result)
    publish(folder, 'reply.json', {...result, id: request.id, error})
  }, 50)
  timer.unref()
  ctx.on('dispose', () => {
    clear_preview()
    clearInterval(timer)
  })
}
