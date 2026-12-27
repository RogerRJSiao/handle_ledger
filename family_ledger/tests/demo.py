"""試用環境:python -m tests.demo
資料放在暫存資料夾,結束後就刪除,不會碰到正式資料。
測試帳號只存在於這個試用環境,密碼都是 demo-only-pass:
  tester  全部帳別可讀寫
  bc      可查詢、新增全部帳別,只能修改 B、C,只能刪除 C
  adder   可查詢、新增全部帳別,不能修改或刪除
  viewer  全部帳別,只能查詢
  onlyb   只看得到 B,可新增、修改、刪除 B
"""
import tempfile
from pathlib import Path

from ledger.users.auth import Auth
from ledger.config import Config
from ledger.records.process_records import Ledger
from ledger.storage.access_sheets import LocalStore
from ledger.users.verify_users import USER_COLUMNS, Directory, hash_password
from ledger.web.web import make_app, make_server

with tempfile.TemporaryDirectory() as temp:
    root = Path(temp)
    cfg = Config(port=8766, data_dir=root)
    pwd = hash_password("demo-only-pass")
    every = "ABCDE"
    rows = [[name, "", "", pwd, *(cell for scope in scopes for cell in ("Y" if scope else "N", scope)), "active", "", "", ""]
            for name, *scopes in (("tester", every, every, every, every), ("bc", every, every, "BC", "C"),
                                  ("adder", every, every, "", ""), ("viewer", every, "", "", ""),
                                  ("onlyb", "B", "B", "B", "B"))]
    auth = Auth(Directory(lambda: [USER_COLUMNS, *rows]), cfg.idle_seconds)
    server = make_server(cfg, make_app(cfg, auth, Ledger(LocalStore(root / "sheet.json"), root / "drafts")))
    print("http://localhost:8766", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
