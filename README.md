# Link Anything (LA)

**English** · [简体中文](README.zh-CN.md)

Link Anything is a Windows desktop workspace for following Codex and DSH sessions across projects. You can see which agents are working, read their recent replies, and authorize a Codex session to ask another agent for help.

If DSH already has an SSH connection to a server, Codex can ask that session which Python version the server runs. DSH can ask which environment to check, and Codex can use the answer to continue its task.

## Choose a workflow

| What you want to do | Where to start | What you need |
| --- | --- | --- |
| Follow sessions on this computer | [Import sessions](#quick-start) | Local Codex or DSH records |
| Ask a DSH session on this computer | [Local pairing](#local-pairing) | An active Codex task, an open DSH session and the LA plugin for DSH |
| Ask a colleague’s Codex session on another computer | [Online Q&A](#online-qa) | Two LA clients, two accounts and a shared HTTPS LA Center |

Monitoring and local pairing work without LA Center. The desktop interface currently uses Chinese labels.

## Quick start

On Windows, install Python 3.12 and open PowerShell in the repository root. Run these commands once.

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-terminal.txt
```

1. Exit any older LA tray, hosting or delivery processes. Double-click [start.cmd](start.cmd), then choose **打开监控页** (Open workspace) from the LA tray menu.
2. Click **导入会话** (Import sessions). Choose Codex or DSH, search by title, project path or session ID, and check the full ID before clicking **确认导入** (Confirm import). Repeat for each session you want to monitor.
3. Expand a project in the sidebar and select a session. The workspace shows recent inputs, public progress and replies. Use **会话详情** (Session details) to check its ID and working directory or give it a local name.

LA follows imported sessions while the tray is running, even after you close the browser tab. On restart it reads new entries from the original records. You can import archived sessions that still have local records. Ordinary cloud-only chats are outside the supported sources.

## Local pairing

On the same PC, a Codex session can ask several DSH sessions for help. Multiple Codex sessions can share a DSH session. **A shared DSH session keeps its original context and tool permissions.** Choose sessions whose information can be shared.

1. [Install or update the DSH desktop plugin](docs/local_pairing.md) and open the original DSH session. Import both sides into LA.
2. Go to **本机配对 → 新建配对** (Local pairing → New pairing). Select one Codex session, check one or more DSH sessions, and click **确认配对** (Confirm).
3. To ask a question, give the paired Codex the target DSH session ID from Session details. Ask it to run the following command in the original Codex project directory with LA available in its Python environment. Replace the placeholder with the full ID.

```text
python -m link.cli consult local <DSH_SESSION_ID> --body "Which Python version is active in this workspace?"
```

Each question goes to one target. Different DSH sessions can work in parallel. Requests to the same DSH run one at a time. DSH can ask a follow-up while the originating Codex task is active. If the session is closed, open it yourself and ask again. Requests expire after ten minutes.

Click a Codex card to see the group’s connections and forwarded messages in time order. Click a DSH card to filter the conversation to that connection. **断开** (Disconnect) revokes that connection and clears its LA history. A task already accepted by DSH remains under DSH control.

## Online Q&A

Two Windows computers can connect to the same LA Center using different accounts. Under **在线问答** (Online Q&A), configure the Center address and credentials. The answering side chooses **问答设置 → 开放答疑**, describes its capabilities and authorizes specific accounts. The asking side chooses **仅提问**.

The answering side currently requires a compatible Codex App Server (0.180.0) and managed permissions. Answers use existing context and may consume model quota. This channel cannot run remote tools or deliver offline messages. **The Center operator can read questions and answers.** Only use a Center you trust.

See the [Center setup and verification guide](docs/public_consultation.md) for the required policies, agent discovery, questions and follow-ups.

## Data and privacy

- **Monitoring** reads the local records you import. It stores metadata and counters in the local index and renders the original text in memory. Removing a session from monitoring also removes its local pairings. The original application keeps its own records.
- **Local pairing** stores the latest 200 forwarded messages per connection on this PC. It uses the approvals and permissions of the original DSH session.
- **Quota display** uses existing local credentials, when available, to query supported providers for plan usage or balance. Monitoring works without model credentials.
- **Workspace access** is limited to the loopback interface. Keep the token-bearing URL private. The default index is `%USERPROFILE%\.link_anything\data\desktop_observer\desktop_monitor.sqlite3`. Set `LINK_DATA` to change the data directory.

[Record sources and migration](docs/native_cli.md) · [Local pairing guide](docs/local_pairing.md) · [Online Q&A guide](docs/public_consultation.md) (Chinese)

## License and commercial use

LA’s original client code is licensed under the [Apache License 2.0](LICENSE). You may use it commercially, modify it and redistribute it, including in proprietary products, subject to the license terms. Section 4 covers redistribution, including notices and marking modified files.

**Apache-2.0 does not require you to own or apply for a patent.** Section 3 covers only the patent claims a contributor can license that their contribution necessarily infringes, alone or together with the work they contributed to. It offers no guarantee against third-party patent claims. If you plan to file a patent application, check how publishing the technical details could affect it first.

LA Center is a separate, proprietary server product. Its server implementation, private deployments, hosting and support are covered by separate commercial agreements. The client license also allows others to build compatible services.

See [licensing and enterprise deployment (Chinese)](docs/licensing.md) and the [bundled third-party notices](link/static/vendor/README.md).
