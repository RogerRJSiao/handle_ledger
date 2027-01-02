"""管理指令:
  python manage.py hashpw         輸入密碼,產生要貼到權限表 pwd 欄的字串
  python manage.py check-users    檢查權限表,列出每個帳號能否登入和讀寫範圍
  python manage.py init-sheet     在記帳用的 Google Sheet 建立缺少的分頁
  python manage.py run            啟動網頁
"""
import getpass
import sys

from ledger.users.auth import Auth
from ledger.config import load_config
from ledger.records.process_records import Ledger
from ledger.storage.access_sheets import GoogleStore, StoreError, open_store
from ledger.users.verify_users import ACTIONS, hash_password, open_users
from ledger.web.web import make_app, make_server


def hashpw():
    first = getpass.getpass("設定密碼(至少 8 碼,輸入時不會顯示):")
    if first != getpass.getpass("再輸入一次:"):
        sys.exit("兩次輸入不同")
    try:
        text = hash_password(first)
    except ValueError as error:
        sys.exit(str(error))
    print("把下一行完整貼到權限表的 pwd 欄:")
    print(text)


def check_users(cfg):
    report = open_users(cfg).load()[1]
    if not report:
        print("權限表還沒有任何帳號" + ("" if cfg.backend == "google" else f":{cfg.data_dir / 'local_users.csv'}"))
    for name, user, problems in report:
        scope = lambda letters: "".join(sorted(letters)) or "無"
        state = "  ".join(["可登入"] + [f"{label} {scope(user.scope(action))}" for action, label in ACTIONS.items()]
                          ) if user else "不可登入"
        print(f"{name}  {state}" + "".join(f"\n  - {p}" for p in problems))


def run(cfg):
    users = open_users(cfg)
    if not users.load()[0]:
        sys.exit("權限表沒有可以登入的帳號,請執行 .venv\\Scripts\\python manage.py check-users 查看原因")
    app = make_app(cfg, Auth(users, cfg.idle_seconds), Ledger(open_store(cfg), cfg.data_dir / "drafts"))
    server = make_server(cfg, app)
    print(f"已啟動:http://localhost:{cfg.port}  資料來源:{cfg.backend}  (Ctrl+C 結束)", flush=True)
    if cfg.public_host:
        print(f"手機網址:https://{cfg.public_host}  (需要另外執行 ngrok http 127.0.0.1:{cfg.port} --url https://{cfg.public_host})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


def main(args):
    if args == ["hashpw"]:  # 不需要任何設定就能使用
        return hashpw()
    if args not in (["check-users"], ["init-sheet"], ["run"]):
        sys.exit(__doc__)
    cfg = load_config()
    try:
        if args == ["check-users"]:
            check_users(cfg)
        elif args == ["run"]:
            run(cfg)
        elif cfg.backend != "google":
            sys.exit("請先在 .env 設定 BACKEND=google")
        else:
            GoogleStore(cfg.sheet_id, cfg.credentials).setup()
            print("Google Sheet 分頁已就緒")
    except StoreError as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main(sys.argv[1:])
