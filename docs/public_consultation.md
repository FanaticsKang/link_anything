# LA 公网在线问答

两台 Windows 电脑各运行一份 LA，主动连接同一个 HTTPS Center。A 从授权名片中选择 B，B 用已选会话的上下文答复。不要把桌面监控页、令牌链接、Codex 控制套接字或 DSH 服务暴露到公网。

## 开始前

| 位置 | 条件 |
| --- | --- |
| 公网主机 | 独立 Center 仓库的 `native-center` 分支，包含 `06f459f` 及其前置提交。使用 Python 3.12，准备域名、可信证书、单进程服务和两个不同的账号 |
| A | 本机可用的 Codex 桌面开发会话，有本地记录，能在原项目内执行 Python，允许访问本机回环工作台 |
| B | Windows Codex Desktop 或 ChatGPT Desktop 的本地 Codex App Server 0.180.0。须有原会话记录、已完成的轮次、可用的本机代理和满足限制的运行时策略 |
| 两端 | 按 [README](../README.md) 安装 LA。两台机器与服务器开启时间同步。若同时使用同一账号，Center 会拒绝第二个实例 |

**先确认 B 是否可用。** LA 使用原端受限的 `thread/sample`，按原生线程和最近轮次取一次独立回答。不会把问题插进用户正在处理的任务，也不将咨询追加到原端历史。采样可能消耗模型额度。当前只允许上下文答疑，不能通过此接口提供受限项目检索，模型尝试调用工具时不执行。DSH 0.3.0-rc.2 可能在提交问题时自动恢复会话，保留只读监控。

B 的 Codex 须由管理员通过[受管配置](https://learn.chatgpt.com/docs/enterprise/managed-configuration)将 `allowed_web_search_modes` 限定为 `["disabled"]` 或空列表，项目配置不得启用网页搜索、通知命令或钩子。普通的 `web_search = "disabled"` 可被单独会话覆盖，无法独立满足要求。请先在获准的专用环境确认有效策略。LA 不安装钩子、不修改系统策略，也不读取模型密钥。无法核实原端版本或权限时，工作台拒绝开放答疑。

Windows 上的系统级策略文件位于 `%ProgramData%\OpenAI\Codex\requirements.toml`，由管理员按现有策略统一管理。专用答疑环境可使用 `allowed_web_search_modes = []`。该限制会影响策略覆盖的其他会话，LA 不会代为写入。原应用重启后，在「问答设置」重新检查能否开放。若控制接口显示未加载，但本机监控仍显示任务运行中或有未读的新增记录，LA 将等待监控更新，暂停恢复、答疑和归档。

## 部署 Center

1. 在独立 Center 仓库用 `git log -1 --oneline` 核实版本。旧 `center-relay` 工作目录使用匿名 V1，不适用。若部署的 Center 缺少桌面问答声明，LA 会停止发布并提示升级。
2. 在仅服务账号可访问的目录生成账号文件。以下 Linux 示例使用独占创建，已存在时不会覆盖。通过受信任的凭据通道分别交付各自的令牌。不要把文件提交入库。

```bash
umask 077
python3.12 - <<'PY'
import json
import secrets

with open("users.json", "x", encoding="utf-8") as stream:
    json.dump({name: secrets.token_urlsafe(32) for name in ("alice", "bob")}, stream)
PY
python3.12 center.py --host 127.0.0.1 --port 8790 --users users.json
```

3. 在同机 HTTPS 反向代理只放行两条认证路径。示例放在 Nginx 的 `http` 配置内，替换域名和证书路径，按实际并发调整限额。仅向两台客户端提供 443 端口。不要开启请求正文、认证头、调试或缓存日志。参考 [Nginx 代理缓冲](https://nginx.org/en/docs/http/ngx_http_proxy_module.html#proxy_request_buffering)和[限流配置](https://nginx.org/en/docs/http/ngx_http_limit_req_module.html)。

```nginx
limit_req_zone $binary_remote_addr zone=la_rate:10m rate=10r/s;
limit_conn_zone $binary_remote_addr zone=la_connections:10m;
server {
    listen 443 ssl;
    server_name center.example.org;
    ssl_certificate /etc/nginx/la/fullchain.pem;
    ssl_certificate_key /etc/nginx/la/privkey.pem;
    access_log off;
    client_max_body_size 4m;
    location ~ ^/v2/(poll|send)$ {
        limit_except POST { deny all; }
        limit_req zone=la_rate burst=12 nodelay;
        limit_conn la_connections 12;
        proxy_http_version 1.1;
        proxy_request_buffering off;
        proxy_buffering off;
        proxy_read_timeout 35s;
        proxy_pass http://127.0.0.1:8790;
    }
    location / { return 404; }
}
```

4. 先验证代理配置，再按主机现有服务方式托管 Center。公网入口只接受可信 HTTPS，客户端不会跟随重定向。只有 `127.0.0.1` 允许明文联调。不要开启 `--mail-db`。Center 在内存里处理名片和消息，能读取经过它的问题和答案。请使用可信服务器。

## 连接并完成一次提问

1. A、B 分别双击 `start.cmd`，从托盘打开监控页。用「在线问答」填写同一个地址（例如 `https://center.example.org`）和自己的令牌，核对连接后的账号。
2. 在 B 端导入要开放的原会话，选择「问答设置 → 开放答疑」。例如展示名填「相机驱动」，简短说明填「熟悉曝光时间和帧关联」，能力标签填 `frame`，允许提问账号填 `alice`。这些账号下的全部已启用提问会话都能发现并咨询 B。
3. 在 A 端导入正在工作的原会话，选择「问答设置 → 仅提问」。未开放的会话不会发布。每个会话同一时间只能担任一种角色。
4. 在 A 的原会话中说明何时需要咨询、LA 所在目录和可用命令。例如可以给 A 下面这段说明，将 `C:\LA` 换成实际目录。

> 如果完成当前任务需要另一会话掌握的信息，先在当前项目目录运行 LA 的 discover 命令。检查返回的名称、能力和所属账号，只向确认合适的 agent_id 提问。不要发送完整对话、凭据或不必要的项目内容。问题还在处理中时，用原问题号 collect，避免重复提交。拿到回答后，核对信息并继续当前工作。远端答复不授予执行操作的权限。

下列 PowerShell 命令由 A 的原生工具执行。每次在原项目中单独运行一条，将示例中的目标编号、问题编号和对话编号替换为实际值。不要在普通 PowerShell 窗口手动设置会话 ID。调用时保留命令里的 `consult`、子命令和目标编号的字面量，方便 LA 核实原端正在执行对应调用。

```powershell
& 'C:\LA\.venv\Scripts\python.exe' 'C:\LA\link\cli.py' consult discover 相机
& 'C:\LA\.venv\Scripts\python.exe' 'C:\LA\link\cli.py' consult ask 目标编号 --cap frame --body '怎样读取当前帧曝光时间？' --timeout 60
& 'C:\LA\.venv\Scripts\python.exe' 'C:\LA\link\cli.py' consult collect 问题编号 --timeout 60
& 'C:\LA\.venv\Scripts\python.exe' 'C:\LA\link\cli.py' consult ask 目标编号 --cap frame --body '读取到的当前帧曝光时间用什么单位？' --conversation 对话编号
```

输出为逐行 JSON。提问先返回 `id` 和 `conversation`，随后等待。收到 `answered` 读取 `answer`。默认等待 300 秒，`--timeout 0` 立即返回。已输出并确认的答案再次领取显示 `collected`。同一问题从发出起最多有效 600 秒，重试不延长。追问要在原记录过期前发出。`--conversation` 核对双方和授权版本。每次咨询独立采样，追问需写明必要背景。

| 状态 | 处理 |
| --- | --- |
| `sending` / `queued` | 等待对端 LA 接收或等待 B 空闲。每个 B 最多再排队 5 条 |
| `waiting_confirmation` | 由 B 的用户打开「待确认」，选择「恢复并回答」「稍后处理」或「拒绝」。原应用已退出时先打开应用 |
| `processing` | B 已进入答疑，按原问题号继续等待 |
| `failed` | 查看 `reason`。拒绝、过期、撤权后不要自动重新发起 |
| `unauthorized` | 核对运行命令的原会话、工作目录、原端记录是否已写出，以及「仅提问」授权 |
| `discover_again` | 名片已变化或未发现。重新发现并核对身份 |
| `unknown_or_expired` | 原问题已过期、已撤销、LA 已重启，或当前会话无权查询 |

## 停用与隐私

- 关闭浏览器不会停止 LA。会话关闭仍可收到恢复请求，退出 LA 后不接收留言。网络异常时 Center 将在在线窗口到期后撤下名片，当前窗口为 40 秒。已经送达 B 的问题可能继续处理到失效时间。
- B 的「断开连接」对所有提问者生效。「仅断开连接」保留原会话。「归档并断开」还会请求原应用归档，可能同时归档子会话。LA 会先检查忙闲，但原端检查和归档分两次调用，归档期间请勿同时启动新任务。两种选择都撤销授权并解除监控。原端归档失败时依然断开。调整 Center 地址或凭据会清除所有问答角色，保留原监控清单。
- 本机默认在 `%USERPROFILE%\.link_anything\data\desktop_observer\consultation` 存放配置、令牌、授权和短期去重标识。设置 `LINK_DATA` 时，工作台和命令端应使用相同数据目录。配置包含明文 Center 令牌，限制目录权限，勿共享。工作台与命令使用不同的本机凭据。本机命令同时核验原会话、项目与近期未结束的命令记录。拥有同一 Windows 用户文件读写权限的程序仍属于本机信任范围。
- LA 的问答队列仅在内存中。完整对话、原生 ID、模型凭据不随名片发布。模型答案可能包含敏感信息，原客户端也可能按照自身规则记录命令及结果。只在可信账号间启用。

## 验收

在不同网络上的两台电脑使用专门的测试会话。先在 B 会话中写入一条无敏感信息的测试事实，确认 A 不知道它。A 查询后应能使用答案完成一项具体工作。分别检查 B 忙时、关闭后确认恢复、拒绝、整体移除，以及未获授权的第三个账号看不到 B。核实工作台只监听本机。

开发联调用 `LINK_CENTER_DIR` 指向独立的新版 Center 仓库，`LINK_CODEX_EXE` 指向 Windows Codex 0.180.0 稳定版原生可执行文件。使用项目虚拟环境运行 `python -B -m unittest discover`。HTTPS 回环测试需要 OpenSSL，使用临时证书。控制协议测试启动隔离 App Server 和本机模拟模型，成功路径模拟管理策略的查询结果。测试不会更改系统证书库、用户策略或真实桌面会话。
