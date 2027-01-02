"""檢查並安裝虛擬環境和套件。由 家庭記帳_01_安裝環境.bat 用系統的 Python 執行,只能使用標準函式庫。

  python -m deploy.setup_env            建立或修復 .venv,安裝 requirements.txt 的套件
  python -m deploy.setup_env not-ready  只顯示要先安裝環境的訊息(其他 .bat 使用)

.bat 檔內容不放中文:命令提示字元讀取含中文的批次檔可能讀錯行,中文訊息都由 Python 顯示。
"""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main(args):
    if args == ["not-ready"]:
        print("虛擬環境或套件還沒準備好,請先執行 家庭記帳_01_安裝環境.bat")
        return 0
    venv = ROOT / ".venv"
    python = venv / "Scripts" / "python.exe"
    ok = python.exists() and subprocess.run([str(python), "-c", ""]).returncode == 0
    if not ok:  # 還沒建立,或原本使用的 Python 已移除
        print("建立虛擬環境 .venv …", flush=True)
        ok = subprocess.run([sys.executable, "-m", "venv", "--clear", str(venv)]).returncode == 0
    if ok:
        print("檢查並安裝套件,已安裝且版本符合的會略過 …", flush=True)
        ok = subprocess.run([str(python), "-m", "pip", "install", "-r", str(ROOT / "requirements.txt")]).returncode == 0
    if not ok:
        print("\n安裝失敗,請看上面的錯誤訊息。確認網路連線,並先關閉執行中的記帳程式,再執行一次。")
        return 1
    print("\n完成。第一次使用請接著執行 家庭記帳_02_部署指引.bat,再用 家庭記帳_03_填寫設定.bat 填寫設定,之後執行 家庭記帳_04_啟動記帳.bat 啟動。")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
