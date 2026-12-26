---
name: Google Task Drive Calendar Setup
description: 用本地 CLI 直连 Google Workspace 四个服务（Tasks / Drive / Calendar / Gmail），不装任何 MCP、不起常驻进程。一次 OAuth 授权拿全套 scope，之后靠 refresh_token 长期续期。当需要读写 Google Tasks 任务、列传下 Drive 文件、看建 Calendar 事件、读发 Gmail 邮件，或需要在国内网络环境下访问这些服务时使用。
agent_created: true
---

# Google Task Drive Calendar Setup（Tasks / Drive / Calendar / Gmail）

一条命令搞定四个服务，不用装 MCP，不用开 Google Cloud 机器，不产生任何费用。

## 核心结论

| 问题 | 答案 |
|---|---|
| 要装几个 MCP？ | **0 个**。本地 CLI 直连 REST API |
| 要授权几次？ | **1 次**，四套 scope 一起拿 |
| 授权会过期吗？ | 不会。`refresh_token` 自动续期，除非你手动撤销 |
| 国内能用吗？ | 能。走 `requests`，吃 `HTTPS_PROXY` |
| 要花钱吗？ | 不花。API 调用免费，只需在 GCP 项目里**启用**对应 API |

## 为什么不用官方 MCP

Google 官方的 `*mcp.googleapis.com` 端点有两个硬门槛：必须托管在 GCP 上，且走 OAuth 2.1 多用户流程（要维护 transaction ID）。实测：

- `workspace-mcp` stdio 模式**永远不会触发授权**（它等 stdin）
- `--single-user` 与 `MCP_ENABLE_OAUTH21=true` **互斥**，启动直接 abort
- OAuth 2.1 多用户模式下 curl 模拟 MCP 客户端 → `IdP callback with invalid transaction ID`
- npm 上的 `@alanwsmith/google-tasks-mcp` **不存在**（404）

结论：想在本地拿一份稳定 token 长期用，**本地 OAuth + REST 直连**是唯一靠谱路径。

## 一、前置：GCP 项目启用 API

OAuth 走的是 GCP 项目的 client，但**各服务的 API 要单独启用**，否则授权成功也报 403。

```bash
gcloud services enable \
  gmail.googleapis.com \
  drive.googleapis.com \
  calendar-json.googleapis.com \
  tasks.googleapis.com \
  --project <YOUR_PROJECT_ID>
```

验证：

```bash
gcloud services list --enabled --project <YOUR_PROJECT_ID> | grep -E 'gmail|drive|calendar|tasks'
```

> `gcloud` 不在 Git Bash PATH 时用完整路径：
> `C:/Users/<user>/AppData/Local/Google/Cloud SDK/google-cloud-sdk/bin/gcloud.cmd`

## 二、OAuth client（桌面应用类型）

1. GCP Console → API 和服务 → 凭据 → 创建凭据 → **OAuth 客户端 ID**
2. 应用类型必须选 **桌面应用**（`installed`），不是 Web 应用
3. 桌面应用允许 `http://localhost` 任意端口回环，不用登记 redirect URI
4. 下载 JSON，放到 `~/.config/workspace-mcp/client_secret.json`

检查格式：

```bash
python -c "import json;d=json.load(open('~/.config/workspace-mcp/client_secret.json'));print(list(d.keys()))"
# 期望输出: ['installed']   —— 如果是 ['web'] 就选错了类型
```

## 三、跑授权（关键：必须在同一个进程里）

```bash
python scripts/gws_auth.py \
  --client-secret ~/.config/workspace-mcp/client_secret.json \
  --token-out ~/.config/workspace-mcp/token.json \
  --email you@gmail.com \
  --port 8088 \
  --timeout 600 \
  --scopes full
```

浏览器里会走三步：`Google hasn't verified this app` → `Continue` → 选账号 `Continue` → 勾权限 `Continue`。

成功输出：

```
TOKEN_SAVED /home/you/.config/workspace-mcp/token.json
SCOPES 6
   https://www.googleapis.com/auth/gmail.readonly
   https://www.googleapis.com/auth/gmail.send
   https://www.googleapis.com/auth/drive
   https://www.googleapis.com/auth/calendar
   https://www.googleapis.com/auth/tasks
   https://www.googleapis.com/auth/tasks.readonly
```

### scope 预设

| `--scopes` | 内容 | 用途 |
|---|---|---|
| `full`（默认） | 四服务读写 + Gmail 发信 | 自己用 |
| `readonly` | 四服务只读 | 给别人用、降低风险 |
| `tasks` | 仅 Tasks | 只做任务管理 |

追加单项：`--extra-scope https://www.googleapis.com/auth/drive.metadata.readonly`

## 四、日常使用

```bash
# ---- Tasks
python scripts/gws.py tasks lists
python scripts/gws.py tasks list --all
python scripts/gws.py tasks add "买样机" --due 2026-12-28 --notes "音频产品"
python scripts/gws.py tasks done <TASK_ID>
python scripts/gws.py tasks delete <TASK_ID>
python scripts/gws.py tasks clear

# ---- Drive
python scripts/gws.py drive list --max 20
python scripts/gws.py drive search 报告
python scripts/gws.py drive info <FILE_ID>
python scripts/gws.py drive upload ./local.pdf --name 远端名.pdf
python scripts/gws.py drive download <FILE_ID> --out ./down.pdf
python scripts/gws.py drive mkdir 新文件夹
python scripts/gws.py drive delete <FILE_ID> --yes          # 进回收站
python scripts/gws.py drive delete <FILE_ID> --yes --permanent  # 永久删

# ---- Calendar
python scripts/gws.py cal today
python scripts/gws.py cal list --days 14
python scripts/gws.py cal add "客户会" --start "2026-12-28 14:00" --location 深圳 --attendees x@y.com
python scripts/gws.py cal delete <EVENT_ID>

# ---- Gmail
python scripts/gws.py gmail list --max 10
python scripts/gws.py gmail list --unread
python scripts/gws.py gmail read <MESSAGE_ID> --body
python scripts/gws.py gmail search "from:boss has:attachment"
python scripts/gws.py gmail send --to a@b.com --subject "标题" --body "正文"
python scripts/gws.py gmail send --to a@b.com --subject "报告" --body "<h1>Hi</h1>" --html --attach ./r.pdf
```

## 五、踩过的坑（按报错查）

| 报错 | 根因 | 解法 |
|---|---|---|
| `invalid_grant: Missing code verifier` | PKCE 的 `code_verifier` **只活在发起授权的那个 Flow 对象里**。把「收 code」和「换 token」拆成两个进程，必然丢 | 收 code + `fetch_token` **同一进程同一 Flow 对象**，别拆 |
| `TIMEOUT` 但浏览器明明回调了 | 用 `threading` + `srv.shutdown()` 会死锁 | 改 `HTTPServer.handle_request()` **同步阻塞循环**，不用线程 |
| `fetch_token` 在 handler 里卡死 | 在请求处理器内部发 HTTP 请求 = 重入死锁 | 先存 `code` 到局部变量，`handle_request()` 返回后再换 token |
| 端口 `connect_ex = 10061`，脚本说在跑 | 后台任务的生命周期 = 工具调用生命周期，socket 被回收 | 用**前台窗口**跑（`.bat` 双击）或拉长 `--timeout` 到 600s |
| `WinError 10060` 连 `*.googleapis.com` | `httplib2` / `googleapiclient` **不读 `HTTPS_PROXY`** | 全部改用 `requests` + `google.auth.transport.requests` |
| `403 ... API has not been used in project` | 项目只开了 Gmail，没开 Drive/Calendar/Tasks | `gcloud services enable <api>.googleapis.com`，启用后**等约 20s** 再试 |
| `redirect_uri_mismatch` | client 建成了 **Web 应用**类型 | 重建，选**桌面应用**（`installed`） |
| `invalid_scope` | scope 拼错，或该 API 未启用 | 核对 scope 字符串 + 启用 API |
| `access_denied` | 在授权页点了 Cancel，或测试账号没加白名单 | OAuth 同意屏幕 → 测试用户里加上你的邮箱 |
| 事件时间差 8 小时 / 变成前一天 | 日历默认时区是别的区，`dateTime` 没带偏移 | `dateTime` 必须显式带 `+08:00`；`timeZone` 放进 `start`/`end` **内部** |
| 第二次授权没拿到 `refresh_token` | Google 只在首次（或 `prompt=consent`）下发 | 请求里必须带 `access_type=offline` + `prompt=consent` |
| scope 检查误报「缺少 drive.readonly」 | 全量 `drive` 隐含 `drive.readonly`，字面匹配对不上 | 匹配时同时比「短名」和「父级」（`drive.readonly` → `drive`） |
| `uvx workspace-mcp` 起来后一直挂着 | stdio 模式等 stdin，永远不会触发授权 | 别走 MCP，直接 CLI |

## 六、目录与文件

```
google-workspace-cli/          # 目录名（GitHub 仓库同名）
├── SKILL.md                   # name: Google Task Drive Calendar Setup
├── README.md
├── authorize.bat              # Windows 双击授权（前台窗口，进程不被回收）
├── scripts/
│   ├── gws_auth.py            # 一次性授权，四服务 scope
│   └── gws.py                 # 主 CLI，21 子命令
└── .gitignore                 # 排除 token / client_secret
```

凭据位置（**绝不入库**）：

| 文件 | 路径 |
|---|---|
| client_secret.json | `~/.config/workspace-mcp/client_secret.json` |
| token.json | `~/.config/workspace-mcp/token.json`（`chmod 600`） |

## 七、安全

- `token.json` 含 `refresh_token`，**等同账号密码**，`chmod 600`，不进 git
- 上传前扫描：`grep -rniE "ya29\.|1//0|GOCSPX-|refresh_token" .`
- 撤销授权：https://myaccount.google.com/permissions
- `readonly` 预设适合共享给别人，避免对方能发信/删文件

## 八、运行环境（Windows 本机特别注意）

WorkBuddy 自带的 `python` 是 **3.13.12，没有 requests**。跑这些脚本必须显式指定：

```
C:\Users\Administrator\AppData\Local\Programs\Python\Python312\python.exe
```

（3.12.9，已装 requests 2.33.1 + google-auth 全套）
