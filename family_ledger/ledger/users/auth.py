"""登入狀態。帳號、密碼和權限都來自權限表;登入狀態只放在記憶體,重新啟動後要再登入。"""
import secrets
import threading
import time

from ..rules.validate_fields import clean
from .verify_users import verify_password

MAX_FAILURES, LOCK_SECONDS = 5, 300
MAX_PUBLIC_FAILURES = 30  # 從對外網址登入失敗的總次數,不分帳號;超過時只鎖對外網址,本機仍可登入
PUBLIC = object()


class Auth:
    def __init__(self, directory, idle_seconds, clock=time.monotonic):
        self.directory, self.idle, self.clock = directory, idle_seconds, clock
        self.sessions, self.failures = {}, {}
        self.lock = threading.Lock()

    def _count(self, key, change):
        count, since = self.failures.get(key, (0, 0))
        if count + change > 0:
            self.failures[key] = (count + change, self.clock() if change > 0 else since)
        else:
            self.failures.pop(key, None)

    def login(self, login_id, password, public=False):
        """成功回傳 (session token, User);失敗回傳 None;嘗試過多時丟出 PermissionError。"""
        key = clean(login_id).casefold()
        limits = {key: MAX_FAILURES} | ({PUBLIC: MAX_PUBLIC_FAILURES} if public else {})
        with self.lock:
            if len(self.failures) > 1000:  # 只清掉過期的,不能讓人用大量假帳號洗掉鎖定
                self.failures = {k: v for k, v in self.failures.items() if self.clock() - v[1] < LOCK_SECONDS}
            for name, limit in limits.items():
                count, since = self.failures.get(name, (0, 0))
                if count >= limit and self.clock() - since < LOCK_SECONDS:
                    raise PermissionError
                if count >= limit:
                    self.failures.pop(name)
            for name in limits:  # 先算一次失敗,同時送出很多次也不能超過上限
                self._count(name, 1)
        try:
            user = self.directory.find(key, self.directory.LOGIN_MAX_AGE)
        except Exception:  # 讀不到權限表,不算輸錯密碼
            with self.lock:
                for name in limits:
                    self._count(name, -1)
            raise
        good = verify_password(password, user.pwd if user else "")
        with self.lock:
            if not good:
                return None
            self.failures.pop(key, None)
            if public:
                self._count(PUBLIC, -1)
            token = secrets.token_urlsafe(32)
            self.sessions[token] = [user, self.clock()]
            return token, user

    def user_for(self, token, touch=True):
        """回傳目前權限表中的 User。帳號被停用或密碼已重設時,登入立即失效。"""
        with self.lock:
            session = self.sessions.get(token)
            if not session:
                return None
            if self.clock() - session[1] >= self.idle:
                del self.sessions[token]
                return None
            before = session[0]
        user = self.directory.find(before.id)  # 可能要連網路,不能佔著鎖
        with self.lock:
            if not user or user.pwd != before.pwd:
                self.sessions.pop(token, None)
                return None
            if touch:
                session[1] = self.clock()
            return user

    def logout(self, token):
        with self.lock:
            self.sessions.pop(token, None)
