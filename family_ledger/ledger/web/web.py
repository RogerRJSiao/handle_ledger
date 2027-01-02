"""WSGI 網頁介面。只用標準函式庫,之後要換 waitress 等伺服器時可直接沿用 make_app()。"""
import json
import logging
import sys
from http.cookies import SimpleCookie
from pathlib import Path
from socketserver import ThreadingMixIn
from urllib.parse import parse_qs
from wsgiref.simple_server import WSGIRequestHandler, WSGIServer

from ..rules import validate_fields
from ..records.process_records import AppError
from ..storage.access_sheets import StoreError
from ..users.verify_users import ACTIONS

STATIC = Path(__file__).parent / "static"
FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/style.css": ("style.css", "text/css")}
REASONS = {200: "OK", 400: "Bad Request", 401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           409: "Conflict", 413: "Payload Too Large", 429: "Too Many Requests",
           500: "Internal Server Error", 502: "Bad Gateway"}
SECURITY = [("X-Content-Type-Options", "nosniff"), ("X-Frame-Options", "DENY"),
            ("Referrer-Policy", "no-referrer"), ("Cache-Control", "no-store"),
            ("Content-Security-Policy", "default-src 'self'; frame-ancestors 'none'; base-uri 'none'")]
log = logging.getLogger("ledger")


def make_app(cfg, auth, ledger):
    def api(method, path, env, token, public):
        secure = "; Secure" if public else ""  # 對外網址是 https,cookie 不能經由 http 送出
        body = {}
        if method == "POST":
            size = int(env.get("CONTENT_LENGTH") or 0)
            if not 0 <= size <= 200_000:
                raise AppError(413, "資料太大")
            raw = env["wsgi.input"].read(size)
            # 自訂標頭加上 SameSite cookie,擋掉其他網站代發的請求
            if env.get("HTTP_X_LEDGER") != "1":
                raise AppError(403, "請求來源不正確")
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                body = None
            if not isinstance(body, dict):
                raise AppError(400, "資料格式不正確")

        if (method, path) == ("POST", "/api/login"):
            login_id, password = str(body.get("id") or "").strip(), str(body.get("password") or "")
            if not login_id or not password:
                raise AppError(400, "帳號和密碼都要輸入")
            try:
                new = auth.login(login_id, password, public)
            except PermissionError:
                raise AppError(429, "嘗試次數過多,請 5 分鐘後再試")
            if not new:
                raise AppError(401, "帳號或密碼不正確")
            return {"user": new[1].id}, f"sid={new[0]}; Path=/; HttpOnly; SameSite=Strict{secure}"

        if (method, path) == ("POST", "/api/logout"):  # 讀不到權限表時也要能登出
            auth.logout(token)
            return {}, f"sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Strict{secure}"

        # /api/session 只查詢、不延長登入時間
        user = auth.user_for(token, touch=path != "/api/session")
        if not user:
            raise AppError(401, "尚未登入,或閒置過久已自動登出")
        parts = path.strip("/").split("/")[1:]
        text = lambda name: str(body.get(name) or "")

        if method == "GET":
            if parts == ["session"]:
                return {"user": user.id, "idle_seconds": cfg.idle_seconds, "backend": cfg.backend,
                        "units": validate_fields.UNITS, "claimants": validate_fields.CLAIMANTS,
                        "all_accounts": validate_fields.ACCOUNTS, "common_items": validate_fields.COMMON_ITEMS,
                        "scopes": {action: sorted(user.scope(action)) for action in ACTIONS},
                        "approve": sorted(user.scope("mod") & user.scope("del"))}
            if parts == ["approvals"]:
                query = parse_qs(env.get("QUERY_STRING", ""))
                return ledger.approvals(user, query.get("state", ["pending"])[0], *(query.get(name, [""])[0] for name in ("q", "start", "end", "month", "account")))
            if parts == ["approvals", "file"]:
                query = parse_qs(env.get("QUERY_STRING", ""))
                return ledger.settlement_file(*(query.get(name, [""])[0] for name in ("start", "end")),
                                              accounts=[a for a in query.get("accounts", [""])[0].split(",") if a],
                                              valid_only=query.get("valid", [""])[0] == "1")
            if parts == ["drafts"]:
                return {"drafts": ledger.drafts(user)}
            if parts == ["stores"]:
                return {"names": ledger.store_names()}
            if parts == ["stores", "top"]:
                return {"names": ledger.top_stores(user)}
            if parts == ["records"]:
                query = parse_qs(env.get("QUERY_STRING", ""))
                return ledger.search(user, *(query.get(name, [""])[0] for name in ("q", "start", "end")),
                                     hide=query.get("hide", [""])[0].split(","),
                                     accounts=[a for a in query.get("accounts", [""])[0].split(",") if a])
        elif method == "POST":
            if parts == ["drafts"]:
                return ledger.save_draft(user, body)
            if parts == ["approvals"]:
                return ledger.commit_approvals(user, text("decision"), body.get("items"), body.get("month"), body.get("codes"), body.get("suggested"))
            if parts == ["approvals", "options"]:
                return ledger.settle_options(user, body.get("ids"), text("month"))
            if parts == ["speech"]:
                return {"entries": ledger.parse_speech(user, text("part"), text("text"))}
            if parts == ["stores"]:
                return {"standard": ledger.add_alias(user, text("alias"), text("standard"))}
            if len(parts) == 3 and parts[0] == "drafts":
                if parts[2] == "preview":
                    return ledger.preview_draft(user, parts[1])
                if parts[2] == "commit":
                    return ledger.commit_draft(user, parts[1], text("token"))
                if parts[2] == "discard":
                    ledger.discard_draft(user, parts[1])
                    return {}
            if len(parts) == 3 and parts[0] == "records":
                args = (parts[1], text("action"), body.get("fields"), text("version"))
                whole = body.get("whole") is True
                if parts[2] == "preview":
                    return ledger.preview_change(user, *args, whole)
                if parts[2] == "commit":
                    return ledger.commit_change(user, *args, text("token"), whole)
        raise AppError(404, "找不到這個功能")

    def app(env, start_response):
        method, path = env["REQUEST_METHOD"], env.get("PATH_INFO", "/")
        host = env.get("HTTP_HOST", "").rsplit(":", 1)[0].lower()
        public = bool(cfg.public_host) and host == cfg.public_host
        cookie, status = None, 200
        kind = "application/json"
        try:
            if host not in ("localhost", "127.0.0.1") and not public:
                raise AppError(403, "這個網址沒有開放,請確認 .env 的 PUBLIC_HOST")
            if method == "GET" and path in FILES:
                name, kind = FILES[path]
                payload = (STATIC / name).read_bytes()
            else:
                morsel = SimpleCookie(env.get("HTTP_COOKIE", "")).get("sid")
                result = api(method, path, env, morsel.value if morsel else "", public)
                if isinstance(result, tuple):
                    result, cookie = result
                payload = json.dumps(result, ensure_ascii=False).encode()
        except Exception as error:
            kind = "application/json"
            if isinstance(error, AppError):
                status, data = error.status, {"error": error.message, **error.details}
            elif isinstance(error, StoreError):
                status, data = 502, {"error": str(error)}
            else:
                log.exception("處理 %s %s 時發生錯誤", method, path)
                status, data = 500, {"error": "系統或 Google Sheet 連線發生錯誤,結果不確定。"
                                              "請重試一次;系統會先檢查是否已寫入,不會重複新增"}
            payload = json.dumps(data, ensure_ascii=False).encode()
        headers = [("Content-Type", kind + "; charset=utf-8"), ("Content-Length", str(len(payload)))]
        if cookie:
            headers.append(("Set-Cookie", cookie))
        start_response(f"{status} {REASONS[status]}", headers + SECURITY)
        return [payload]

    return app


class Server(ThreadingMixIn, WSGIServer):
    daemon_threads = True
    # Windows 上若允許重用位址,兩個程式可同時佔用同一個埠,寫入排隊就會失效
    allow_reuse_address = sys.platform != "win32"


class QuietHandler(WSGIRequestHandler):
    def log_message(self, *args):
        pass


def make_server(cfg, app):
    server = Server(("127.0.0.1", cfg.port), QuietHandler)
    server.set_app(app)
    return server
