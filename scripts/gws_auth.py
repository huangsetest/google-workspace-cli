#!/usr/bin/env python3
"""Google Workspace 全家桶 OAuth 授权（单进程，避免 PKCE code_verifier 跨进程丢失）。

一次授权覆盖 Gmail / Drive / Calendar / Tasks 四套 scope，之后不再弹窗。

用法:
    python gws_auth.py --client-secret PATH --token-out PATH [--email ADDR] [--port 8088]
    python gws_auth.py ... --scopes readonly    # 四服务只读
    python gws_auth.py ... --scopes tasks       # 仅任务

关键设计（踩过的坑，别改）:
    - 收 code 与 fetch_token 在同一个 Flow 对象、同一个进程内完成。
      拆成两个进程必然 invalid_grant: Missing code verifier，因为 PKCE verifier
      只活在发起授权的那个 Flow 实例里。
    - 回调用 HTTPServer.handle_request() 同步阻塞，不用线程，避免 shutdown 死锁。
    - access_type=offline + prompt=consent 保证每次都拿 refresh_token，
      否则第二次授权 Google 只给 access_token，跨会话就失效。
"""

import argparse
import json
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlparse

from google_auth_oauthlib.flow import Flow

# 完整权限集：一次授权，四个服务全通
SCOPE_FULL = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.send",
    "https://www.googleapis.com/auth/drive",
    "https://www.googleapis.com/auth/calendar",
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/tasks.readonly",
]

# 只读子集：给别人用 / 只想看一眼的时候，降低风险
SCOPE_READONLY = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/drive.readonly",
    "https://www.googleapis.com/auth/calendar.readonly",
    "https://www.googleapis.com/auth/tasks.readonly",
]

SCOPE_TASKS = [
    "https://www.googleapis.com/auth/tasks",
    "https://www.googleapis.com/auth/tasks.readonly",
]

PRESETS = {
    "full": SCOPE_FULL,
    "readonly": SCOPE_READONLY,
    "tasks": SCOPE_TASKS,
}


def parse_args():
    p = argparse.ArgumentParser(description="Google Workspace 一次性 OAuth 授权")
    p.add_argument("--client-secret", required=True, help="Desktop app 的 client_secret JSON")
    p.add_argument("--token-out", required=True, help="token.json 输出路径")
    p.add_argument("--email", default="", help="login_hint，可留空")
    p.add_argument("--port", type=int, default=8088)
    p.add_argument("--timeout", type=int, default=900)
    p.add_argument("--url-file", default="", help="授权 URL 落盘路径，默认写系统临时目录")
    p.add_argument(
        "--scopes",
        default="full",
        choices=sorted(PRESETS.keys()),
        help="full=四服务全权(默认) / readonly=只读 / tasks=仅任务",
    )
    p.add_argument(
        "--extra-scope",
        action="append",
        default=[],
        help="额外追加 scope，可重复；例如 --extra-scope https://www.googleapis.com/auth/drive.metadata.readonly",
    )
    p.add_argument("--open-browser", action="store_true",
                   help="生成 URL 后用系统默认浏览器自动打开（配合前台窗口运行最稳）")
    return p.parse_args()


def write_json(path, obj, mode=0o600):
    d = os.path.dirname(os.path.abspath(path))
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    os.replace(tmp, path)
    try:
        os.chmod(path, mode)
    except OSError:
        pass


def merge_existing(path, creds_json):
    """把旧 token 里的 refresh_token 补进去——万一本次 Google 没下发新的，
    不至于把能用的 refresh_token 弄丢。"""
    if not os.path.isfile(path):
        return creds_json, False
    try:
        with open(path, encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        return creds_json, False
    if not old.get("refresh_token") or creds_json.get("refresh_token"):
        return creds_json, False
    creds_json["refresh_token"] = old["refresh_token"]
    return creds_json, True


def main():
    args = parse_args()

    if not os.path.isfile(args.client_secret):
        print("ERROR: client secret not found:", args.client_secret, flush=True)
        return 2

    os.environ["OAUTHLIB_INSECURE_TRANSPORT"] = "1"
    os.environ["OAUTHLIB_RELAX_TOKEN_SCOPE"] = "1"

    scopes = list(PRESETS[args.scopes])
    for s in args.extra_scope:
        if s not in scopes:
            scopes.append(s)

    print("SCOPES_REQUESTED", len(scopes), flush=True)
    for s in scopes:
        print("  ", s, flush=True)

    flow = Flow.from_client_secrets_file(args.client_secret, scopes=scopes)
    flow.redirect_uri = f"http://localhost:{args.port}/oauth2callback"

    kwargs = {"access_type": "offline", "prompt": "consent", "include_granted_scopes": "true"}
    if args.email:
        kwargs["login_hint"] = args.email

    auth_url, _ = flow.authorization_url(**kwargs)

    url_file = args.url_file or os.path.join(
        os.environ.get("TEMP") or os.environ.get("TMPDIR") or "/tmp",
        "gws_auth_url.txt",
    )
    with open(url_file, "w", encoding="utf-8") as f:
        f.write(auth_url)
    print("URL_FILE", url_file, flush=True)
    print("URL_WRITTEN", flush=True)

    if args.open_browser:
        try:
            import webbrowser
            webbrowser.open(auth_url)
            print("BROWSER_OPENED", flush=True)
        except Exception as e:
            print("BROWSER_OPEN_FAILED", e, flush=True)
            print("请手动打开:", auth_url, flush=True)

    state = {"code": None, "error": None, "detail": ""}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            q = parse_qs(urlparse(self.path).query)
            if "code" in q:
                state["code"] = q["code"][0]
                body = b"OK - authorization complete. You may close this tab."
            elif "error" in q:
                state["error"] = q["error"][0]
                state["detail"] = (q.get("error_description") or [""])[0]
                body = b"DENIED - see terminal"
            else:
                body = b"waiting for authorization code"
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = HTTPServer(("localhost", args.port), Handler)
    srv.timeout = 1

    deadline = time.time() + args.timeout
    while time.time() < deadline and not state["code"] and not state["error"]:
        srv.handle_request()

    srv.server_close()

    if state["error"]:
        print("DENIED", state["error"], state["detail"], flush=True)
        return 3
    if not state["code"]:
        print("TIMEOUT", flush=True)
        return 4

    try:
        flow.fetch_token(code=state["code"])
    except Exception as e:
        print("EXCHANGE_FAILED", type(e).__name__, str(e)[:300], flush=True)
        return 5

    creds = flow.credentials
    cj = json.loads(creds.to_json())
    cj, kept = merge_existing(args.token_out, cj)
    if kept:
        print("NOTE: reused previous refresh_token (Google did not issue a new one)", flush=True)

    write_json(args.token_out, cj)

    print("TOKEN_SAVED", args.token_out, flush=True)
    print("SCOPES", len(creds.scopes or []), flush=True)
    for s in creds.scopes or []:
        print("  ", s, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
