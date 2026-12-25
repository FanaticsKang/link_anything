// 沿用 dsh 自带的 ACP 启动流程，仅把自动生成的配置入口放在进程独占目录。
import {existsSync} from 'node:fs'
import {createRequire} from 'node:module'
import {dirname, join} from 'node:path'
import {pathToFileURL} from 'node:url'

const [, , script, folder] = process.argv
const require = createRequire(script)
const boot = require('@deepseek-ai/dsh-app-boot')
const {INSTALL_ANCHOR} = await import(pathToFileURL(join(dirname(script), 'profile-boot.js')))
const {runCli} = await import(pathToFileURL(script))
const dir = boot.resolveProfileDir('acp')
const profile = existsSync(join(dir, 'package.json'))
  ? boot.loadProfileDirectory('dsh', dir, INSTALL_ANCHOR)
  : boot.loadProfile('dsh', 'acp', INSTALL_ANCHOR, folder)
process.argv.splice(1, 3, script)
await runCli({resolvedProfile: {profile: {...profile, dir: folder}, installAnchor: INSTALL_ANCHOR}})
