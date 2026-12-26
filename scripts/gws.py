#!/usr/bin/env python3
"""Google Workspace 命令行：Gmail / Drive / Calendar / Tasks 四合一。

全部走 requests + google.auth.transport.requests —— 因为 httplib2 / googleapiclient
不读 HTTP(S)_PROXY 环境变量，在国内环境必然 WinError 10060。

用法总览:
    python gws.py gmail  list [--q QUERY] [--max 10] [--unread]
    python gws.py gmail  read MESSAGE_ID [--body]
    python gws.py gmail  search "from:x@y.com has:attachment"
    python gws.py gmail  send --to A --subject S --body B [--html] [--attach PATH]

    python gws.py drive  list [--q QUERY] [--max 20] [--folder FOLDER_ID]
    python gws.py drive  search NAME
    python gws.py drive  upload LOCAL_PATH [--folder FOLDER_ID] [--name NAME]
    python gws.py drive  download FILE_ID [--out PATH]
    python gws.py drive  mkdir NAME [--parent FOLDER_ID]
    python gws.py drive  delete FILE_ID [--yes] [--permanent]
    python gws.py drive  info FILE_ID

    python gws.py cal    list [--calendar primary] [--days 7] [--max 20]
    python gws.py cal    today
    python gws.py cal    add SUMMARY --start "2026-12-27 09:00" [--end ...] [--desc D] [--location L]
    python gws.py cal    delete EVENT_ID [--calendar primary]

    python gws.py tasks  lists|list|add|done|delete|clear

环境变量:
    GWS_TOKEN   token.json 路径，默认 ~/.config/workspace-mcp/token.json
"""

import argparse
import base64
import json
import mimetypes
import os
import sys
from datetime import datetime, timedelta, timezone
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials

DEFAULT_TOKEN = os.path.expanduser(os.path.join("~", ".config", "workspace-mcp", "token.json"))

GMAIL = "https://gmail.googleapis.com/gmail/v1/users/me"
DRIVE = "https://www.googleapis.com/drive/v3"
DRIVE_UP = "https://www.googleapis.com/upload/drive/v3"
CAL = "https://www.googleapis.com/calendar/v3"
TASKS = "https://tasks.googleapis.com/tasks/v1"

TZ = "+08:00"  # 深圳


# ---------------------------------------------------------------- 基础

def get_session():
    token_path = os.environ.get("GWS_TOKEN", DEFAULT_TOKEN)
    if not os.path.isfile(token_path):
        print("ERROR: token not found:", token_path, flush=True)
        print("先跑 gws_auth.py 完成授权", flush=True)
        sys.exit(2)

    creds = Credentials.from_authorized_user_file(token_path)
    if not creds.valid:
        if not creds.refresh_token:
            print("ERROR: token 无 refresh_token，需重新授权", flush=True)
            sys.exit(2)
        creds.refresh(Request())
        with open(token_path, "w", encoding="utf-8") as f:
            f.write(creds.to_json())
        try:
            os.chmod(token_path, 0o600)
        except OSError:
            pass

    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {creds.token}"})
    s.scopes = set(creds.scopes or [])
    return s


def need(session, scope, svc):
    """提前检查 scope，给出人话提示而不是 403 堆栈。

    Google scope 有层级关系：全量 drive 隐含 drive.readonly，
    全量 calendar 隐含 calendar.readonly。这里按「短名 + 父级」两种形式匹配。
    """
    if not session.scopes:
        return
    short = scope.replace("https://www.googleapis.com/auth/", "")
    base = short.split(".")[0]  # drive.readonly -> drive

    def short_of(s):
        return s.replace("https://www.googleapis.com/auth/", "")

    granted = {short_of(s) for s in session.scopes}
    ok = short in granted or base in granted
    if not ok:
        print(f"ERROR: 当前 token 缺少 {svc} 权限（{short}）", flush=True)
        print("重新授权: python gws_auth.py --scopes full ...", flush=True)
        sys.exit(6)


def fail(r, action):
    print(f"{action} FAILED {r.status_code}", flush=True)
    try:
        err = r.json().get("error", {})
        print(" message:", err.get("message"), flush=True)
        print(" status :", err.get("status"), flush=True)
    except Exception:
        print(r.text[:800], flush=True)
    sys.exit(1)


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4)).decode("utf-8", "replace")


def human_size(n):
    try:
        n = int(n)
    except Exception:
        return "-"
    for u in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f}{u}"
        n /= 1024
    return f"{n:.1f}TB"


# ---------------------------------------------------------------- Gmail

def gmail_headers(msg, want):
    h = {x["name"].lower(): x["value"] for x in msg.get("payload", {}).get("headers", [])}
    return [h.get(w.lower(), "") for w in want]


def cmd_gmail_list(session, a):
    need(session, "https://www.googleapis.com/auth/gmail.readonly", "Gmail")
    q = a.q or ""
    if a.unread:
        q = (q + " is:unread").strip()
    params = {"maxResults": a.max}
    if q:
        params["q"] = q
    r = session.get(f"{GMAIL}/messages", params=params, timeout=30)
    if r.status_code != 200:
        fail(r, "gmail list")
    msgs = r.json().get("messages", [])
    if not msgs:
        print("(empty)")
        return
    print(f"{'ID':<20} {'DATE':<18} {'FROM':<32} SUBJECT")
    print("-" * 110)
    for m in msgs:
        d = session.get(
            f"{GMAIL}/messages/{m['id']}",
            params={"format": "metadata",
                    "metadataHeaders": ["From", "Subject", "Date"]},
            timeout=30,
        )
        if d.status_code != 200:
            continue
        frm, subj, date = gmail_headers(d.json(), ["From", "Subject", "Date"])
        print(f"{m['id']:<20} {date[:16]:<18} {frm[:31]:<32} {subj[:60]}")


def cmd_gmail_read(session, a):
    need(session, "https://www.googleapis.com/auth/gmail.readonly", "Gmail")
    r = session.get(f"{GMAIL}/messages/{a.message_id}",
                    params={"format": "full"}, timeout=30)
    if r.status_code != 200:
        fail(r, "gmail read")
    msg = r.json()
    frm, to, subj, date = gmail_headers(msg, ["From", "To", "Subject", "Date"])
    print("ID     :", msg.get("id"))
    print("Date   :", date)
    print("From   :", frm)
    print("To     :", to)
    print("Subject:", subj)
    print("Labels :", ",".join(msg.get("labelIds", [])))
    print("-" * 70)

    def walk(p, out):
        if p.get("body", {}).get("data") and p.get("mimeType", "").startswith("text/"):
            out.append((p["mimeType"], b64d(p["body"]["data"])))
        for c in p.get("parts", []) or []:
            walk(c, out)

    parts = []
    walk(msg.get("payload", {}), parts)
    if not parts:
        snip = msg.get("snippet", "")
        print(snip)
        return
    plain = [t for mt, t in parts if mt == "text/plain"]
    html = [t for mt, t in parts if mt == "text/html"]
    text = (plain or html)[0]
    print(text if a.body else msg.get("snippet", "") + "\n\n(加 --body 看全文)")


def cmd_gmail_search(session, a):
    a.q = a.query
    a.unread = False
    return cmd_gmail_list(session, a)


def cmd_gmail_send(session, a):
    need(session, "https://www.googleapis.com/auth/gmail.send", "Gmail")

    if a.attach:
        msg = MIMEMultipart()
        msg.attach(MIMEText(a.body, "html" if a.html else "plain", "utf-8"))
        for p in a.attach:
            if not os.path.isfile(p):
                print("ERROR: attachment not found:", p, flush=True)
                sys.exit(1)
            ctype, _ = mimetypes.guess_type(p)
            maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
            with open(p, "rb") as f:
                part = MIMEText(f.read(), subtype)
            part.add_header("Content-Disposition", "attachment",
                            filename=os.path.basename(p))
            msg.attach(part)
    else:
        msg = MIMEText(a.body, "html" if a.html else "plain", "utf-8")

    msg["to"] = a.to
    if a.cc:
        msg["cc"] = a.cc
    msg["subject"] = a.subject
    raw = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    r = session.post(f"{GMAIL}/messages/send", json={"raw": raw}, timeout=60)
    if r.status_code not in (200, 201):
        fail(r, "gmail send")
    d = r.json()
    print("SENT")
    print(" id     =", d.get("id"))
    print(" thread =", d.get("threadId"))
    print(" to     =", a.to)
    print(" subject=", a.subject)


# ---------------------------------------------------------------- Drive

FIELDS = "id,name,mimeType,size,modifiedTime,parents,webViewLink"


def cmd_drive_list(session, a):
    need(session, "https://www.googleapis.com/auth/drive.readonly", "Drive")
    conds = ["trashed=false"]
    if a.folder:
        conds.append(f"'{a.folder}' in parents")
    if a.q:
        conds.append(a.q)
    r = session.get(f"{DRIVE}/files", params={
        "q": " and ".join(conds),
        "pageSize": a.max,
        "fields": f"files({FIELDS})",
        "orderBy": "modifiedTime desc",
    }, timeout=30)
    if r.status_code != 200:
        fail(r, "drive list")
    files = r.json().get("files", [])
    if not files:
        print("(empty)")
        return
    print(f"{'ID':<36} {'SIZE':>9}  {'MODIFIED':<17} NAME")
    print("-" * 100)
    for f in files:
        name = f["name"] + ("/" if f["mimeType"].endswith("folder") else "")
        print(f"{f['id']:<36} {human_size(f.get('size')):>9}  "
              f"{(f.get('modifiedTime') or '')[:16]:<17} {name[:45]}")


def cmd_drive_search(session, a):
    a.q = f"name contains '{a.name.replace(chr(39), chr(39)*2)}'"
    a.folder = None
    return cmd_drive_list(session, a)


def cmd_drive_info(session, a):
    need(session, "https://www.googleapis.com/auth/drive.readonly", "Drive")
    r = session.get(f"{DRIVE}/files/{a.file_id}",
                    params={"fields": FIELDS + ",description,owners(displayName,emailAddress)"},
                    timeout=30)
    if r.status_code != 200:
        fail(r, "drive info")
    d = r.json()
    for k in ("id", "name", "mimeType", "size", "modifiedTime", "webViewLink"):
        print(f"{k:12}= {d.get(k)}")
    owners = d.get("owners") or []
    if owners:
        print(f"{'owners':12}= " + ", ".join(o.get("emailAddress", "") for o in owners))


def cmd_drive_delete(session, a):
    need(session, "https://www.googleapis.com/auth/drive", "Drive(写)")
    if not a.yes:
        info = session.get(f"{DRIVE}/files/{a.file_id}",
                           params={"fields": "id,name,size"}, timeout=30)
        if info.status_code != 200:
            fail(info, "drive delete (info)")
        m = info.json()
        print(f"即将删除: {m.get('name')}  ({human_size(m.get('size'))})  id={m.get('id')}")
        print("默认进回收站，可恢复。确认请加 --yes", flush=True)
        sys.exit(1)
    if a.permanent:
        r = session.delete(f"{DRIVE}/files/{a.file_id}", timeout=60)
        if r.status_code not in (200, 204):
            fail(r, "drive delete")
        print("PERMANENTLY_DELETED", a.file_id)
    else:
        # 默认只丢进回收站，留后悔药
        r = session.patch(f"{DRIVE}/files/{a.file_id}",
                          json={"trashed": True},
                          params={"fields": "id,name,trashed"}, timeout=60)
        if r.status_code != 200:
            fail(r, "drive trash")
        d = r.json()
        print("TRASHED", d.get("name"), "trashed =", d.get("trashed"))


def cmd_drive_mkdir(session, a):
    need(session, "https://www.googleapis.com/auth/drive", "Drive(写)")
    body = {"name": a.name, "mimeType": "application/vnd.google-apps.folder"}
    if a.parent:
        body["parents"] = [a.parent]
    r = session.post(f"{DRIVE}/files", json=body,
                     params={"fields": "id,name"}, timeout=30)
    if r.status_code not in (200, 201):
        fail(r, "drive mkdir")
    d = r.json()
    print("CREATED_FOLDER", d.get("id"), d.get("name"))


def cmd_drive_upload(session, a):
    need(session, "https://www.googleapis.com/auth/drive", "Drive(写)")
    if not os.path.isfile(a.local_path):
        print("ERROR: file not found:", a.local_path, flush=True)
        sys.exit(1)
    name = a.name or os.path.basename(a.local_path)
    size = os.path.getsize(a.local_path)
    meta = {"name": name}
    if a.folder:
        meta["parents"] = [a.folder]

    # 小文件走 multipart，大文件走 resumable
    if size < 5 * 1024 * 1024:
        ctype = mimetypes.guess_type(name)[0] or "application/octet-stream"
        with open(a.local_path, "rb") as f:
            data = f.read()
        boundary = "gwscli_boundary_7f3a"
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n"
            f"{json.dumps(meta)}\r\n--{boundary}\r\nContent-Type: {ctype}\r\n\r\n"
        ).encode() + data + f"\r\n--{boundary}--".encode()
        r = session.post(f"{DRIVE_UP}/files",
                         params={"uploadType": "multipart", "fields": FIELDS},
                         data=body,
                         headers={"Content-Type": f"multipart/related; boundary={boundary}"},
                         timeout=300)
    else:
        r0 = session.post(f"{DRIVE_UP}/files",
                          params={"uploadType": "resumable", "fields": FIELDS},
                          json=meta, timeout=60)
        if r0.status_code not in (200, 201):
            fail(r0, "drive resumable init")
        up = r0.headers.get("Location")
        with open(a.local_path, "rb") as f:
            r = session.put(up, data=f, headers={"Content-Length": str(size)}, timeout=1800)

    if r.status_code not in (200, 201):
        fail(r, "drive upload")
    d = r.json()
    print("UPLOADED")
    print(" id   =", d.get("id"))
    print(" name =", d.get("name"))
    print(" size =", human_size(d.get("size")))
    print(" link =", d.get("webViewLink"))


def cmd_drive_download(session, a):
    need(session, "https://www.googleapis.com/auth/drive.readonly", "Drive")
    info = session.get(f"{DRIVE}/files/{a.file_id}",
                       params={"fields": "id,name,mimeType"}, timeout=30)
    if info.status_code != 200:
        fail(info, "drive download (info)")
    meta = info.json()
    mime = meta["mimeType"]

    out = a.out or meta["name"]

    if mime.startswith("application/vnd.google-apps"):
        # Google 原生文档要先导出
        export_map = {
            "application/vnd.google-apps.document": ("application/pdf", ".pdf"),
            "application/vnd.google-apps.spreadsheet": (
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", ".xlsx"),
            "application/vnd.google-apps.presentation": (
                "application/vnd.openxmlformats-officedocument.presentationml.presentation", ".pptx"),
        }
        if mime not in export_map:
            print("ERROR: 该 Google 原生类型不支持导出:", mime, flush=True)
            sys.exit(1)
        em, ext = export_map[mime]
        if not out.endswith(ext):
            out += ext
        r = session.get(f"{DRIVE}/files/{a.file_id}/export",
                        params={"mimeType": em}, timeout=300, stream=True)
    else:
        r = session.get(f"{DRIVE}/files/{a.file_id}",
                        params={"alt": "media"}, timeout=600, stream=True)

    if r.status_code != 200:
        fail(r, "drive download")

    d = os.path.dirname(os.path.abspath(out))
    if d:
        os.makedirs(d, exist_ok=True)
    n = 0
    with open(out, "wb") as f:
        for chunk in r.iter_content(1 << 16):
            f.write(chunk)
            n += len(chunk)
    print("DOWNLOADED", out, human_size(n))


# ------------------------------------------------------------- Calendar

def local_time(iso):
    """把任何时区的 RFC3339 转成 +08:00 显示，避免看到美东时间。"""
    if not iso:
        return "?"
    try:
        if "T" not in iso:
            return iso  # 全天事件，只有日期
        dt = datetime.fromisoformat(iso.replace("Z", "+00:00"))
        return dt.astimezone(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return iso[:19]


def cmd_cal_list(session, a):
    need(session, "https://www.googleapis.com/auth/calendar.readonly", "Calendar")
    now = datetime.now(timezone(timedelta(hours=8)))
    tmin = now.isoformat()
    tmax = (now + timedelta(days=a.days)).isoformat()
    r = session.get(f"{CAL}/calendars/{a.calendar}/events", params={
        "timeMin": tmin,
        "timeMax": tmax,
        "maxResults": a.max,
        "singleEvents": "true",
        "orderBy": "startTime",
    }, timeout=30)
    if r.status_code != 200:
        fail(r, "cal list")
    items = r.json().get("items", [])
    if not items:
        print(f"(未来 {a.days} 天无事件)")
        return
    for e in items:
        st = e.get("start", {})
        when = st.get("dateTime") or st.get("date") or "?"
        print(f"{local_time(when):<18} {e.get('summary', '(无标题)')[:48]:<50} {e.get('id')}")


def cmd_cal_today(session, a):
    a.days = 1
    a.max = 50
    if not getattr(a, "calendar", None):
        a.calendar = "primary"
    return cmd_cal_list(session, a)


def parse_dt(s):
    """把 '2026-12-27 09:00' 之类转成 RFC3339 带 +08:00。

    坑：Google Calendar 如果拿到不带时区的 dateTime，会按日历默认时区解释，
    而 API 返回值里带的是日历时区偏移——曾经出现 "10:00" 变成前一天 21:00（-05:00）。
    所以这里必须显式补上 +08:00。
    """
    s = s.strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt)
            return dt.strftime("%Y-%m-%dT%H:%M:%S") + TZ
        except ValueError:
            continue
    try:
        dt = datetime.strptime(s, "%Y-%m-%d")
        return dt.strftime("%Y-%m-%dT%H:%M:%S") + TZ
    except ValueError:
        pass
    # 已是 RFC3339（含 Z 或偏移）就原样返回
    if "T" in s and (s.endswith("Z") or "+" in s[10:] or "-" in s[10:]):
        return s
    return s


def cmd_cal_add(session, a):
    need(session, "https://www.googleapis.com/auth/calendar", "Calendar(写)")
    start = parse_dt(a.start)
    if a.end:
        end = parse_dt(a.end)
    else:
        s = datetime.strptime(start[:19], "%Y-%m-%dT%H:%M:%S") + timedelta(hours=1)
        end = s.strftime("%Y-%m-%dT%H:%M:%S") + TZ

    body = {
        "summary": a.summary,
        # timeZone 要放在 start/end 里面，放顶层不会改日历本身的默认时区
        "start": {"dateTime": start, "timeZone": "Asia/Shanghai"},
        "end": {"dateTime": end, "timeZone": "Asia/Shanghai"},
    }
    if a.desc:
        body["description"] = a.desc
    if a.location:
        body["location"] = a.location
    if a.attendees:
        body["attendees"] = [{"email": x} for x in a.attendees]

    r = session.post(f"{CAL}/calendars/{a.calendar}/events", json=body, timeout=30)
    if r.status_code not in (200, 201):
        fail(r, "cal add")
    d = r.json()
    print("CREATED_EVENT")
    print(" id    =", d.get("id"))
    print(" title =", d.get("summary"))
    print(" start =", local_time(d.get("start", {}).get("dateTime")))
    print(" end   =", local_time(d.get("end", {}).get("dateTime")))
    print(" link  =", d.get("htmlLink"))


def cmd_cal_delete(session, a):
    need(session, "https://www.googleapis.com/auth/calendar", "Calendar(写)")
    r = session.delete(f"{CAL}/calendars/{a.calendar}/events/{a.event_id}", timeout=30)
    if r.status_code not in (200, 204):
        fail(r, "cal delete")
    print("DELETED_EVENT", a.event_id)


# ---------------------------------------------------------------- Tasks

def tasks_resolve_list(session, list_id):
    if list_id:
        return list_id
    r = session.get(f"{TASKS}/users/@me/lists", timeout=30)
    if r.status_code != 200:
        fail(r, "list tasklists")
    items = r.json().get("items", [])
    if not items:
        print("ERROR: no tasklist found", flush=True)
        sys.exit(1)
    return items[0]["id"]


def cmd_tasks_lists(session, a):
    need(session, "https://www.googleapis.com/auth/tasks.readonly", "Tasks")
    r = session.get(f"{TASKS}/users/@me/lists", timeout=30)
    if r.status_code != 200:
        fail(r, "list tasklists")
    for it in r.json().get("items", []):
        print(f"{it.get('id')}  |  {it.get('title')}")


def cmd_tasks_list(session, a):
    need(session, "https://www.googleapis.com/auth/tasks.readonly", "Tasks")
    lid = tasks_resolve_list(session, a.list_id)
    params = {"maxResults": 100}
    if a.all:
        params["showCompleted"] = "true"
        params["showHidden"] = "true"
    r = session.get(f"{TASKS}/lists/{lid}/tasks", params=params, timeout=30)
    if r.status_code != 200:
        fail(r, "list tasks")
    items = r.json().get("items", [])
    if not items:
        print("(empty)")
        return
    for t in items:
        print(f"{t.get('id')}  |  {t.get('title')}  |  due={t.get('due', '-')}  |  {t.get('status')}")


def cmd_tasks_add(session, a):
    need(session, "https://www.googleapis.com/auth/tasks", "Tasks(写)")
    lid = tasks_resolve_list(session, a.list_id)
    body = {"title": a.title}
    if a.notes:
        body["notes"] = a.notes
    if a.due:
        d = a.due
        if len(d) == 10:
            d += "T00:00:00.000Z"
        body["due"] = d
    r = session.post(f"{TASKS}/lists/{lid}/tasks", json=body, timeout=30)
    if r.status_code not in (200, 201):
        fail(r, "create task")
    d = r.json()
    print("CREATED")
    print(" id     =", d.get("id"))
    print(" title  =", d.get("title"))
    print(" due    =", d.get("due", "-"))
    print(" status =", d.get("status"))


def cmd_tasks_done(session, a):
    need(session, "https://www.googleapis.com/auth/tasks", "Tasks(写)")
    lid = tasks_resolve_list(session, a.list_id)
    r = session.patch(f"{TASKS}/lists/{lid}/tasks/{a.task_id}",
                      json={"status": "completed"}, timeout=30)
    if r.status_code != 200:
        fail(r, "complete task")
    d = r.json()
    print("DONE", d.get("title"), d.get("status"))


def cmd_tasks_delete(session, a):
    need(session, "https://www.googleapis.com/auth/tasks", "Tasks(写)")
    lid = tasks_resolve_list(session, a.list_id)
    r = session.delete(f"{TASKS}/lists/{lid}/tasks/{a.task_id}", timeout=30)
    if r.status_code not in (200, 204):
        fail(r, "delete task")
    print("DELETED", a.task_id)


def cmd_tasks_clear(session, a):
    need(session, "https://www.googleapis.com/auth/tasks", "Tasks(写)")
    lid = tasks_resolve_list(session, a.list_id)
    r = session.post(f"{TASKS}/lists/{lid}/clear", timeout=30)
    if r.status_code not in (200, 204):
        fail(r, "clear completed")
    print("CLEARED completed tasks in", lid)


# --------------------------------------------------------------- parser

def build_parser():
    p = argparse.ArgumentParser(description="Google Workspace CLI (Gmail/Drive/Calendar/Tasks)")
    svc = p.add_subparsers(dest="svc", required=True)

    # --- gmail
    g = svc.add_parser("gmail").add_subparsers(dest="cmd", required=True)
    s = g.add_parser("list", help="收件箱列表")
    s.add_argument("--q", default="")
    s.add_argument("--max", type=int, default=10)
    s.add_argument("--unread", action="store_true")
    s.set_defaults(fn=cmd_gmail_list)

    s = g.add_parser("read", help="读一封邮件")
    s.add_argument("message_id")
    s.add_argument("--body", action="store_true", help="输出正文全文")
    s.set_defaults(fn=cmd_gmail_read)

    s = g.add_parser("search", help="Gmail 高级搜索语法")
    s.add_argument("query")
    s.add_argument("--max", type=int, default=10)
    s.set_defaults(fn=cmd_gmail_search)

    s = g.add_parser("send", help="发邮件")
    s.add_argument("--to", required=True)
    s.add_argument("--subject", required=True)
    s.add_argument("--body", required=True)
    s.add_argument("--cc", default="")
    s.add_argument("--html", action="store_true")
    s.add_argument("--attach", action="append", default=[], help="附件路径，可重复")
    s.set_defaults(fn=cmd_gmail_send)

    # --- drive
    d = svc.add_parser("drive").add_subparsers(dest="cmd", required=True)
    s = d.add_parser("list", help="列文件")
    s.add_argument("--q", default="")
    s.add_argument("--max", type=int, default=20)
    s.add_argument("--folder", default=None)
    s.set_defaults(fn=cmd_drive_list)

    s = d.add_parser("search", help="按文件名搜索")
    s.add_argument("name")
    s.add_argument("--max", type=int, default=20)
    s.set_defaults(fn=cmd_drive_search)

    s = d.add_parser("info", help="文件详情")
    s.add_argument("file_id")
    s.set_defaults(fn=cmd_drive_info)

    s = d.add_parser("upload", help="上传")
    s.add_argument("local_path")
    s.add_argument("--folder", default=None)
    s.add_argument("--name", default=None)
    s.set_defaults(fn=cmd_drive_upload)

    s = d.add_parser("download", help="下载 / 导出")
    s.add_argument("file_id")
    s.add_argument("--out", default=None)
    s.set_defaults(fn=cmd_drive_download)

    s = d.add_parser("delete", help="删除文件（默认进回收站）")
    s.add_argument("file_id")
    s.add_argument("--yes", action="store_true", help="确认执行")
    s.add_argument("--permanent", action="store_true", help="永久删除，不可恢复")
    s.set_defaults(fn=cmd_drive_delete)

    s = d.add_parser("mkdir", help="建文件夹")
    s.add_argument("name")
    s.add_argument("--parent", default=None)
    s.set_defaults(fn=cmd_drive_mkdir)

    # --- cal
    c = svc.add_parser("cal").add_subparsers(dest="cmd", required=True)
    s = c.add_parser("list", help="未来 N 天事件")
    s.add_argument("--calendar", default="primary")
    s.add_argument("--days", type=int, default=7)
    s.add_argument("--max", type=int, default=30)
    s.set_defaults(fn=cmd_cal_list)

    s = c.add_parser("today", help="今天的事件")
    s.add_argument("--calendar", default="primary")
    s.set_defaults(fn=cmd_cal_today)

    s = c.add_parser("add", help="建事件")
    s.add_argument("summary")
    s.add_argument("--start", required=True, help='"2026-12-27 09:00" 或 RFC3339')
    s.add_argument("--end", default=None, help="省略则默认 1 小时")
    s.add_argument("--desc", default=None)
    s.add_argument("--location", default=None)
    s.add_argument("--attendees", action="append", default=[], help="邮箱，可重复")
    s.add_argument("--calendar", default="primary")
    s.set_defaults(fn=cmd_cal_add)

    s = c.add_parser("delete", help="删事件")
    s.add_argument("event_id")
    s.add_argument("--calendar", default="primary")
    s.set_defaults(fn=cmd_cal_delete)

    # --- tasks
    t = svc.add_parser("tasks").add_subparsers(dest="cmd", required=True)
    s = t.add_parser("lists", help="所有任务清单")
    s.set_defaults(fn=cmd_tasks_lists)

    s = t.add_parser("list", help="列出任务")
    s.add_argument("--list-id", default=None)
    s.add_argument("--all", action="store_true")
    s.set_defaults(fn=cmd_tasks_list)

    s = t.add_parser("add", help="新增任务")
    s.add_argument("title")
    s.add_argument("--due", default=None)
    s.add_argument("--notes", default=None)
    s.add_argument("--list-id", default=None)
    s.set_defaults(fn=cmd_tasks_add)

    s = t.add_parser("done", help="标记完成")
    s.add_argument("task_id")
    s.add_argument("--list-id", default=None)
    s.set_defaults(fn=cmd_tasks_done)

    s = t.add_parser("delete", help="删除任务")
    s.add_argument("task_id")
    s.add_argument("--list-id", default=None)
    s.set_defaults(fn=cmd_tasks_delete)

    s = t.add_parser("clear", help="清空已完成")
    s.add_argument("--list-id", default=None)
    s.set_defaults(fn=cmd_tasks_clear)

    return p


def main():
    args = build_parser().parse_args()
    session = get_session()
    args.fn(session, args)


if __name__ == "__main__":
    main()
