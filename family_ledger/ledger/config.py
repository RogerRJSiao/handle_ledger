"""設定值:環境變數優先,其次是專案根目錄的 .env。"""
import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


@dataclass
class Config:
    backend: str = "local"
    sheet_id: str = ""
    users_sheet_id: str = ""
    credentials: str = ""
    idle_seconds: float = 1800
    port: int = 8765
    data_dir: Path = ROOT / "data"


def load_config(env_file=ROOT / ".env") -> Config:
    values = {}
    if Path(env_file).exists():
        for line in Path(env_file).read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                name, value = line.split("=", 1)
                values[name.strip()] = value.strip().strip('"')
    get = lambda name, default="": os.environ.get(name) or values.get(name) or default
    cfg = Config(
        backend=get("BACKEND", "local"),
        sheet_id=get("SHEET_ID_LEDGER_RAW"),
        users_sheet_id=get("SHEET_ID_USERS_CONFIG"),
        credentials=get("GOOGLE_APPLICATION_CREDENTIALS"),
        idle_seconds=float(get("IDLE_MINUTES", "30")) * 60,
        port=int(get("PORT", "8765")),
        data_dir=Path(get("DATA_DIR", str(ROOT / "data"))),
    )
    if cfg.backend not in ("local", "google"):
        raise SystemExit("BACKEND 只能是 local 或 google")
    if cfg.backend == "google" and not (cfg.sheet_id and cfg.credentials):
        raise SystemExit("BACKEND=google 時,必須設定 SHEET_ID_LEDGER_RAW 和 GOOGLE_APPLICATION_CREDENTIALS")
    return cfg
