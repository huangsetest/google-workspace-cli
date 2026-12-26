# google-workspace-cli

用一个本地 CLI 打通 **Gmail / Drive / Calendar / Tasks**，不装 MCP、不起常驻进程、不花一分钱。

一次 OAuth 授权拿全套 scope，之后靠 `refresh_token` 长期自动续期。

## 为什么有这个东西

想从命令行/脚本里读写 Google 服务，常见做法是装 MCP。实测下来这条路过不去：

| 尝试 | 结果 |
|---|---|
| Google 官方 `gmailmcp.googleapis.com` 等 9 个端点 | 必须托管在 GCP + 走 OAuth 2.1 多用户，要维护 transaction ID |
| `uvx workspace-mcp --transport stdio` | 永远等 stdin，**不触发授权** |
| `workspace-mcp --single-user` + HTTP | 回调成功，但 token 绑在 MCP 会话上，新会话又要授权 |
| `--single-user` + `MCP_ENABLE_OAUTH21=true` | 启动直接 abort：两者互斥 |
| OAuth 2.1 多用户 + curl 模拟客户端 | `IdP callback with invalid transaction ID` |
| npm `@alanwsmith/google-tasks-mcp` | 包不存在（404） |

结论：**本地 OAuth + REST 直连**是唯一能在本地拿到长期 token 的路径。

## 30 秒上手

```bash
# 1. 项目里启用 API（一次性）
gcloud services enable gmail.googleapis.com drive.googleapis.com \
  calendar-json.googleapis.com tasks.googleapis.com --project YOUR_PROJECT

# 2. 授权（一次性）
python scripts/gws_auth.py \
  --client-secret ~/.config/workspace-mcp/client_secret.json \
  --token-out ~/.config/workspace-mcp/token.json \
  --email you@gmail.com --port 8088 --timeout 600 --scopes full

# 3. 用
python scripts/gws.py gmail list --unread
python scripts/gws.py drive list --max 10
python scripts/gws.py cal today
python scripts/gws.py tasks add "买样机" --due 2026-12-28
```

Windows 上第 2 步直接双击 `authorize.bat`（前台窗口跑，进程不会被回收）。

## 命令一览

| 服务 | 子命令 |
|---|---|
| Gmail | `list` `read` `search` `send` |
| Drive | `list` `search` `info` `upload` `download` `mkdir` `delete` |
| Calendar | `list` `today` `add` `delete` |
| Tasks | `lists` `list` `add` `done` `delete` `clear` |

```bash
python scripts/gws.py --help
python scripts/gws.py gmail --help
```

## 依赖

```bash
pip install requests google-auth google-auth-oauthlib
```

用 Python 3.9+ 验证过（3.12.9 实测）。

## 三个最要命的坑

1. **PKCE verifier 不能跨进程** —— 「收 code」和「换 token」必须在同一个进程、同一个 `Flow` 对象里。拆开必然 `invalid_grant: Missing code verifier`。
2. **`httplib2` 不读代理** —— `googleapiclient` 默认底层是 `httplib2`，无视 `HTTPS_PROXY`，国内直接 `WinError 10060`。全改 `requests`。
3. **后台进程会被回收** —— 授权脚本监听 `localhost:8088`，如果跑在会被回收的后台任务里，socket 就没了，浏览器回调打不进来。用前台窗口或拉长 timeout。

更多（12 条）见 [SKILL.md](SKILL.md#五踩过的坑按报错查)。

## 安全

- `token.json` 里的 `refresh_token` **等同账号密码**，`chmod 600`，不要提交
- 上传前扫一遍：`grep -rniE "ya29\.|1//0|GOCSPX-|refresh_token" .`
- 随时撤销：https://myaccount.google.com/permissions

## License

MIT
