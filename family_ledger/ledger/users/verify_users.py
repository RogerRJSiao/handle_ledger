"""使用者權限表:讀取第一份 Google Sheet(或本機 CSV),判斷誰能登入、能讀寫哪些帳別。

任何看不懂的內容都當成沒有權限,不猜測。
"""
import base64
import csv
import hashlib
import hmac
import logging
import re
import secrets
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ..rules.validate_fields import ACCOUNTS, clean
from ..storage.access_sheets import StoreError

USER_COLUMNS = ["id", "gmail", "service_account", "pwd", "read", "read_scope", "add", "add_scope", "mod", "mod_scope",
                "del", "del_scope", "status", "remark", "modified_at", "modified_by"]
REQUIRED = [c for c in USER_COLUMNS if c not in ("gmail", "service_account", "remark", "modified_at", "modified_by")]
ACTIONS = {"read": "查詢", "add": "新增", "mod": "修改", "del": "刪除"}
PWD_FORMAT = r"scrypt\$[A-Za-z0-9_-]{22}\$[A-Za-z0-9_-]{43}"
ALL = frozenset(ACCOUNTS)
log = logging.getLogger("ledger")


# ---- 密碼 ----
def _b64(raw):
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _derive(password, salt):
    return _b64(hashlib.scrypt(password.encode(), salt=salt.encode(), n=2 ** 14, r=8, p=1, dklen=32))


def hash_password(password):
    """產生要貼到 pwd 欄的字串,無法還原成原本的密碼。"""
    if len(password) < 8:
        raise ValueError("密碼至少 8 碼")
    salt = _b64(secrets.token_bytes(16))
    return f"scrypt${salt}${_derive(password, salt)}"


def verify_password(password, stored):
    # 帳號不存在時 stored 是空字串,也計算一次,回應時間才不會洩漏帳號是否存在
    _, salt, expected = stored.split("$") if stored else ("", "A" * 22, "")
    return hmac.compare_digest(_derive(password, salt), expected)


# ---- 權限 ----
@dataclass(frozen=True)
class User:
    id: str
    pwd: str = ""
    read: frozenset = frozenset()
    add: frozenset = frozenset()
    mod: frozenset = frozenset()
    delete: frozenset = frozenset()  # 權限表的 del 欄;del 是 Python 保留字

    def scope(self, action):
        return self.delete if action == "del" else getattr(self, action)

    def can(self, action, account):
        scope = self.scope(action)
        # 手動加入而帳別填錯的列,只有擁有全部帳別的人能處理,才有人能修正
        return account in scope or (account not in ALL and scope == ALL)


def _scope(row, name, problems):
    flag, text = clean(row[name]).upper(), re.sub(r"[\s,、]", "", clean(row[name + "_scope"]).upper())
    if flag not in ("Y", "N", ""):
        problems.append(f"{name} 只能填 Y 或 N")
    if set(text) - ALL:
        problems.append(f"{name}_scope 只能填 {''.join(ACCOUNTS)}")
    elif flag == "Y" and not text:
        problems.append(f"{name} 是 Y,但 {name}_scope 空白")
    elif flag == "Y":
        return frozenset(text)
    return frozenset()


def parse_users(values):
    """回傳 ({小寫 id: User}, [(id, User 或 None, 問題清單)])。欄位依名稱對應,順序不拘。"""
    header = [clean(v).lower() for v in values[0]] if values else []
    missing = [c for c in REQUIRED if header.count(c) != 1]
    if missing:
        raise StoreError(f"權限表的標題列不正確,這些欄位必須剛好各有一欄:{'、'.join(missing)}")
    rows = []
    for number, line in enumerate(values[1:], start=2):
        row = dict(zip(header, [str(v) for v in line] + [""] * (len(header) - len(line))))
        if any(clean(v) for v in row.values()):
            rows.append((number, row))
    ids = [clean(row["id"]).casefold() for _, row in rows]
    users, report = {}, []
    for (number, row), key in zip(rows, ids):
        name, pwd, blocked, notes = clean(row["id"]), re.sub(r"\s", "", row["pwd"]), [], []
        if not re.fullmatch(r"[A-Za-z0-9_.-]{2,30}", name):
            blocked.append("id 必須是 2–30 個英數字(可含 _ . -)")
        elif ids.count(key) > 1:
            blocked.append("id 重複,重複的帳號全部停用")
        if clean(row["status"]).lower() != "active":
            blocked.append("status 不是 active")
        if not re.fullmatch(PWD_FORMAT, pwd):
            blocked.append("pwd 空白" if not pwd else "pwd 不是 hashpw 產生的字串(不接受明碼)")
        read, *others = [_scope(row, action, notes) for action in ACTIONS]
        for (action, label), scope in zip(list(ACTIONS.items())[1:], others):
            if scope - read:
                notes.append(f"{''.join(sorted(scope - read))} 可{label}但不可查詢,已取消這些帳別的{label}權")
        user = None if blocked else User(name, pwd, read, *(scope & read for scope in others))
        if user:
            users[key] = user
        report.append((name or f"第 {number} 列", user, blocked + notes))
    return users, report


class Directory:
    """短暫快取權限表,避免每個動作都用掉 Google 的讀取配額。讀不到時一律拒絕,不沿用舊權限。"""
    MAX_AGE, LOGIN_MAX_AGE = 60, 5

    def __init__(self, source, clock=time.monotonic):
        self.source, self.clock = source, clock
        self.lock = threading.Lock()
        self.cached, self.read_at = None, 0

    def load(self, max_age=None):
        max_age = self.MAX_AGE if max_age is None else max_age
        with self.lock:
            if self.cached is None or self.clock() - self.read_at >= max_age:
                self.cached = None
                try:
                    values = self.source()
                except Exception:
                    log.exception("讀取權限表失敗")
                    raise StoreError("讀不到使用者權限表,暫時不能登入或操作,請稍後再試") from None
                self.cached, self.read_at = parse_users(values), self.clock()
            return self.cached

    def find(self, login_id, max_age=None):
        return self.load(max_age)[0].get(clean(login_id).casefold())


def google_source(sheet_id, credentials):
    tab = None

    def open_tab():
        import gspread
        scopes = ["https://www.googleapis.com/auth/spreadsheets.readonly"]
        return gspread.service_account(filename=credentials, scopes=scopes).open_by_key(sheet_id).get_worksheet(0)

    def read():
        nonlocal tab
        if tab is not None:
            try:
                return tab.get_all_values()
            except Exception:  # gspread 記住的是分頁名稱,改名後會讀不到,所以重新開啟再讀一次
                log.warning("權限表讀取失敗,重新開啟試算表再試一次")
        tab = None
        fresh = open_tab()
        values = fresh.get_all_values()
        tab = fresh
        return values
    return read


def csv_source(path):
    path = Path(path)

    def read():
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(",".join(USER_COLUMNS) + "\n", encoding="utf-8-sig")
        with path.open(encoding="utf-8-sig", newline="") as file:
            return list(csv.reader(file))
    return read


def open_users(cfg):
    if cfg.backend != "google":
        return Directory(csv_source(cfg.data_dir / "local_users.csv"))
    if not cfg.users_sheet_id:
        raise SystemExit("請在 .env 設定 SHEET_ID_USERS_CONFIG(第一份 Google Sheet:使用者權限表)")
    if cfg.users_sheet_id == cfg.sheet_id:
        raise SystemExit("SHEET_ID_USERS_CONFIG 和 SHEET_ID_LEDGER_RAW 不能是同一份試算表,否則看得到帳務的人也看得到密碼欄")
    return Directory(google_source(cfg.users_sheet_id, cfg.credentials))
