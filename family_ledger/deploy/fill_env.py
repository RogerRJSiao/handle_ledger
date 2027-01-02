"""逐項填寫 .env。由 家庭記帳_03_填寫設定.bat 執行。

沒有 .env 時先從 .env.example 複製一份。已經有內容的項目會先詢問是否更新,空白的項目直接詢問。
第一題詢問管理者回信附的 admin_settings.txt (可以拖進視窗),裡面列出的項目直接套用,不再詢問。
資料來源沒有套用管理者的值時一律詢問,預設是 google;用 google 時,兩份試算表和金鑰路徑不能空白。
全部問完才一次存檔,中途取消不會改到內容;註解和其他設定原樣保留。
"""
import json
import os
import re
import shutil
import sys
from pathlib import Path

from ledger.config import ROOT, load_config

GUIDE = """
=== 家庭記帳平台 填寫設定 (.env) ===

會逐項詢問。已經有內容的項目,輸入 y 才會更新;空白的項目可以直接按 Enter 略過。
資料來源直接按 Enter 會設成 google,本機試用請輸入 local。
用 google 時,兩份試算表和金鑰檔路徑不能空白。
第一題先把管理者給的 admin_settings.txt 拖進視窗,裡面的項目會直接套用,不再詢問。
全部問完才會存檔,中途要離開請按 Ctrl+C。
"""


def create_env(root):
    """沒有 .env 時從 .env.example 複製一份。回傳 .env 的路徑。"""
    env = root / ".env"
    if not env.exists():
        shutil.copy(root / ".env.example", env)
        print(f"已建立設定檔 {env}\n")
    return env


# 以下檢查輸入的內容,回傳要存的值;不正確時丟出 ValueError
def _backend(text, root):
    if text.lower() not in ("local", "google"):
        raise ValueError("只能輸入 local 或 google")
    return text.lower()


def _sheet_id(text, root):
    found = re.search(r"/d/([\w-]+)", text, re.ASCII)
    value = found.group(1) if found else text
    if not re.fullmatch(r"[\w-]{20,}", value, re.ASCII):
        raise ValueError("這不是試算表的網址或 ID。ID 是網址中 /d/ 和 /edit 之間的字串")
    return value


def _key_file(text, root):
    path = Path(text.strip('"'))  # 把檔案拖進視窗時,路徑可能有引號
    if not path.is_absolute() or not path.is_file():
        raise ValueError("找不到這個檔案,請輸入完整路徑,或把金鑰檔拖進這個視窗")
    if root.resolve() in path.resolve().parents:
        raise ValueError("金鑰不能放在專案資料夾裡,請移到其他位置")
    try:
        account = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        account = None
    if not isinstance(account, dict) or account.get("type") != "service_account":
        raise ValueError("這不是服務帳號的金鑰檔 (JSON)")
    return str(path)


def _minutes(text, root):
    if not re.fullmatch(r"[0-9]{1,4}", text) or int(text) < 1:
        raise ValueError("請輸入 1 以上的整數")
    return str(int(text))


def _port(text, root):
    if not re.fullmatch(r"[0-9]{4,5}", text) or not 1024 <= int(text) <= 65535:
        raise ValueError("請輸入 1024 到 65535 的整數")
    return str(int(text))


def _host(text, root):
    value = re.sub(r"^https?://|/+$", "", text.lower())
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", value):
        raise ValueError("只填一個網址,例如 example.ngrok-free.dev")
    return value


SHEETS = ("SHEET_ID_USERS_CONFIG", "SHEET_ID_LEDGER_RAW")
GOOGLE_ONLY = (*SHEETS, "GOOGLE_APPLICATION_CREDENTIALS")
CAN_CLEAR = ("PUBLIC_HOST",)
DEFAULTS = {"BACKEND": "google"}  # 不先問要不要更新,直接按 Enter 就改成這個值
ADMIN_FILE = "admin_settings.txt"  # 管理者提供的設定,格式和 .env 相同
PERSONAL = ("GOOGLE_APPLICATION_CREDENTIALS",)  # 每個人不同,不從管理者的檔案帶入
FIELDS = {  # 依詢問順序:說明、檢查方式
    "BACKEND": ("資料來源 (google = 正式的 Google Sheet,local = 本機試用)", _backend),
    "SHEET_ID_USERS_CONFIG": ("使用者權限表的網址或 ID (向管理者取得)", _sheet_id),
    "SHEET_ID_LEDGER_RAW": ("記帳資料試算表的網址或 ID (向管理者取得)", _sheet_id),
    "GOOGLE_APPLICATION_CREDENTIALS": ("服務帳號金鑰檔的完整路徑 (可以把檔案拖進視窗)", _key_file),
    "IDLE_MINUTES": ("閒置幾分鐘後自動登出", _minutes),
    "PORT": ("網頁使用的連接埠,沒有衝突就不用改", _port),
    "PUBLIC_HOST": ("手機連線用的 ngrok 網址,不用手機連線就留空白", _host),
}


def _name(line):
    """這一行設定的名稱;註解和空白行回傳空字串。"""
    line = line.strip()
    return line.split("=", 1)[0].strip() if "=" in line and not line.startswith("#") else ""


def read_values(text):
    return {_name(line): line.split("=", 1)[1].strip().strip('"') for line in text.splitlines() if _name(line)}


def replace_values(text, changes):
    """只換掉 changes 的設定值,其他行不動;檔案裡沒有的設定加在最後。"""
    lines = [f"{_name(line)}={changes[_name(line)]}" if _name(line) in changes else line for line in text.splitlines()]
    present = {_name(line) for line in lines}
    return "\n".join(lines + [f"{name}={value}" for name, value in changes.items() if name not in present]) + "\n"


def admin_settings(path, root):
    """讀取管理者提供的設定檔,回傳的項目不再詢問;值是空字串代表保留原本的內容。

    格式不對的項目不採用,照常詢問。
    """
    given = read_values(path.read_text(encoding="utf-8-sig", errors="replace"))
    settings = {}
    for name, (_, check) in FIELDS.items():
        if name in PERSONAL or name not in given:
            continue
        if not given[name]:
            if name in CAN_CLEAR:  # 不用手機連線時留空,不必詢問
                settings[name] = ""
            continue
        try:
            settings[name] = check(given[name], root)
        except ValueError as error:
            print(f"{path.name} 的 {name} 不採用:{error}")
    if len({settings.get(name) for name in SHEETS}) == 1 and settings.get(SHEETS[0]):
        print(f"{path.name} 的兩份試算表 ID 相同,不採用,請向管理者確認")
        for name in SHEETS:
            del settings[name]
    return settings


def _ask_admin_settings(root, ask):
    """詢問管理者設定檔的路徑。直接按 Enter 就用 deploy 資料夾裡的 admin_settings.txt,沒有的話略過。"""
    local = root / "deploy" / ADMIN_FILE
    enter = f"使用 deploy 資料夾裡的 {ADMIN_FILE}" if local.is_file() else "略過,改成逐項填寫"
    print(f"\n[{ADMIN_FILE}] 管理者回信附的設定檔 (可以把檔案拖進視窗)")
    while True:
        text = ask(f"  檔案路徑 (直接按 Enter {enter}):").strip().strip('"')
        if not text:
            return admin_settings(local, root) if local.is_file() else {}
        path = Path(text)
        if not path.is_absolute() or not path.is_file():
            print("  找不到這個檔案,請輸入完整路徑,或把檔案拖進這個視窗")
            continue
        settings = admin_settings(path, root)
        if settings:
            return settings
        print("  這個檔案裡沒有可以套用的設定,請確認是不是管理者給的設定檔")


def _shown(name, value):
    """顯示在畫面上的值;試算表 ID 只顯示頭尾。"""
    return f"{value[:4]}…{value[-4:]}" if name in SHEETS else value


def _ask_value(name, values, root, ask):
    """詢問一項設定,回傳新的值;不更新時回傳原本的值。"""
    label, check = FIELDS[name]
    old = values.get(name, "")
    default = DEFAULTS.get(name, "")
    print(f"\n[{name}] {label}")
    if old:
        print("  目前:" + _shown(name, old))
        if not default and ask("  已經有資料,要更新嗎?輸入 y 更新,直接按 Enter 保留:").strip().lower() != "y":
            return old
    clear = bool(old) and name in CAN_CLEAR
    required = name in GOOGLE_ONLY and not old
    if default:
        prompt = f"  直接按 Enter 使用 {default},本機試用請輸入 local:"
    elif required:
        prompt = "  新的內容 (不能空白):"
    else:
        prompt = "  新的內容 (直接按 Enter " + ("保留原本的" if old else "略過") + (",輸入 - 清空" if clear else "") + "):"
    while True:
        text = ask(prompt).strip() or default
        if not text:
            if required:
                print("  這一項不能空白。" + ("還沒拿到請向管理者取得;" if name in SHEETS else "") + "要中途離開請按 Ctrl+C")
                continue
            return old
        if clear and text == "-":
            return ""
        try:
            value = check(text, root)
            if name in SHEETS and value in [values.get(other) for other in SHEETS if other != name]:
                raise ValueError("和另一份試算表的 ID 相同,請確認是不是貼錯")
            return value
        except ValueError as error:
            print(f"  {error}")


def run(root=ROOT, ask=input):
    print(GUIDE)
    env = create_env(root)
    text = env.read_text(encoding="utf-8-sig")
    values = read_values(text)
    before = dict(values)
    given = _ask_admin_settings(root, ask)
    if given:
        print("\n已套用管理者的設定,下列項目不再詢問:")
        for name, value in given.items():
            print(f"  {name}={_shown(name, value)}" if value else f"  {name} (管理者留空,保留原本的內容)")
            values[name] = value or values.get(name, "")
    for name in FIELDS:
        if name in given or (name in GOOGLE_ONLY and values.get("BACKEND") != "google"):
            continue  # 管理者已提供,或本機試用不會用到
        values[name] = _ask_value(name, values, root, ask)
    changes = {name: value for name, value in values.items() if value != before.get(name, "")}
    if changes:
        temp = env.with_name(".env.tmp")  # 先寫暫存檔再取代,不會留下寫到一半的 .env
        temp.write_text(replace_values(text, changes), encoding="utf-8")
        os.replace(temp, env)
        print(f"\n已更新 {'、'.join(changes)}\n設定檔:{env}")
    else:
        print("\n沒有任何變更")
    try:
        load_config(env)
    except (SystemExit, ValueError) as error:
        print(f"\n設定還不完整:{error}\n補齊後才能啟動,請再執行一次 家庭記帳_03_填寫設定.bat。")
        return 1
    print("\n設定檢查通過。請執行 家庭記帳_04_啟動記帳.bat 啟動;如果記帳程式正在執行,要關閉後重新啟動才會生效。")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(run())
    except (KeyboardInterrupt, EOFError):
        sys.exit("\n已取消,設定內容沒有變更")
    except OSError as error:
        sys.exit(f"\n無法讀寫設定檔:{error}")
