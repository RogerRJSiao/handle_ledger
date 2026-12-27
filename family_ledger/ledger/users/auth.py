"""登入狀態。帳號、密碼和權限都來自權限表;登入狀態只放在記憶體,重新啟動後要再登入。"""
import secrets
import threading
import time

from ..rules.validate_fields import clean
from .verify_users import verify_password

MAX_FAILURES, LOCK_SECONDS = 5, 300


class Auth:
    def __init__(self, directory, idle_seconds, clock=time.monotonic):
        self.directory, self.idle, self.clock = directory, idle_seconds, clock
        self.sessions, self.failures = {}, {}
        self.lock = threading.Lock()

    def login(self, login_id, password):
        """成功回傳 (session token, User);失敗回傳 None;嘗試過多時丟出 PermissionError。"""
        key = clean(login_id).casefold()
        with self.lock:
            count, since = self.failures.get(key, (0, 0))
            if count >= MAX_FAILURES and self.clock() - since < LOCK_SECONDS:
                raise PermissionError
            if count >= MAX_FAILURES:
                self.failures.pop(key)
        user = self.directory.find(key, self.directory.LOGIN_MAX_AGE)
        good = verify_password(password, user.pwd if user else "")
        with self.lock:
            if not good:
                if len(self.failures) > 1000:
                    self.failures.clear()
                self.failures[key] = (self.failures.get(key, (0, 0))[0] + 1, self.clock())
                return None
            self.failures.pop(key, None)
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
