"""記帳資料:讀寫第二份 Google Sheet(或本機 JSON),兩者由 GoogleStore、LocalStore 提供相同介面。

分頁的標題列與系統不符時一律停止作業,不猜測欄位。
"""
import json
import os
from datetime import date, datetime, timedelta
from pathlib import Path

from ..rules.validate_fields import COLUMNS, INT_FIELDS

# 第二份 Google Sheet(記帳資料,.env 的 SHEET_ID_LEDGER_RAW)的分頁名稱
MAIN, DICT, LOG = "申報資料", "店名字典", "異動紀錄"
SETTLE, CATEGORY = "結算資料", "中分類"  # 核定時寫入結算資料;中分類由人工維護,程式只讀取
ANY_ORDER = (MAIN, SETTLE)  # 讀寫時依欄位名稱對應
# 各分頁第一列的標題。讀取時必須完全相符(含順序;ANY_ORDER 的分頁可以調換順序),否則停止作業
HEADERS = {
    MAIN: COLUMNS,  # 記帳明細;欄位定義在 rules/validate_fields.py
    DICT: ["別名", "標準店名", "建檔人員", "建檔時戳"],  # 輸入的店名對應到標準店名
    LOG: ["時戳", "人員", "動作", "record_id", "修改前", "修改後"],  # 每次修改、刪除、核定、退件的紀錄
    SETTLE: ["record_id", "doc_id", "中分類", "月結年月", "認列碼", "認列說明", "認列狀態"],
    CATEGORY: ["主分類", "中分類", "名稱", "完整名稱", "開始日期", "結束日期", "備註"],  # 右邊可以有其他欄位
}
SEED = [["小七", "小七"], ["7-ELEVEN", "小七"], ["7-11", "小七"], ["統一超商", "小七"],
        ["全聯", "全聯"], ["全聯福利中心", "全聯"], ["PX Mart", "全聯"]]

# 只給本機模擬資料使用;Google Sheet 的中分類由管理者自行填寫
SEED_CATEGORIES = [[group, code, name, code + name, "2025-01-01", end, ""] for group, code, name, end in (
    ("A飲食餐水", "A10", "食物品水", ""), ("A飲食餐水", "A20", "零食飲料", "2025-01-01"), ("A飲食餐水", "A30", "外買餐食", ""),
    ("B日常用品", "B10", "乾衛紙品", ""), ("B日常用品", "B20", "身體清潔", ""), ("C居家物業", "C20", "電力能源", ""),
    ("D住屋管理", "D30", "修屋物料", ""), ("E家電用器", "E30", "新購汰舊", ""))]


class StoreError(Exception):
    pass


def write_json(path, data):
    """先寫暫存檔再置換,中途斷電也不會留下半個檔案。"""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(temp, path)


def _to_dict(header, values):
    row = dict(zip(header, list(values) + [""] * (len(header) - len(values))))
    for name, value in row.items():
        if name in INT_FIELDS:
            try:
                row[name] = int(value)
            except (TypeError, ValueError):
                row[name] = value
        elif name in ("日期", "開始日期", "結束日期") and isinstance(value, (int, float)) and not isinstance(value, bool):
            # 有人在 Sheet 手動輸入日期時,Google 會回傳序號
            row[name] = (date(1899, 12, 30) + timedelta(days=int(value))).isoformat()
        elif name == "核定時戳" and isinstance(value, (int, float)) and not isinstance(value, bool):
            row[name] = str(datetime(1899, 12, 30) + timedelta(seconds=round(value * 86400)))
        else:
            row[name] = str(value)
    return row


class _Base:
    def _values(self, tab): raise NotImplementedError
    def _append(self, tab, rows): raise NotImplementedError
    def _replace(self, tab, rows): raise NotImplementedError  # rows 是 {列號: 內容}

    def _read(self, tab):
        """回傳 (標題列, 各列內容)。"""
        values, expected = self._values(tab), HEADERS[tab]
        header = [str(v) for v in values[0]] if values else []
        if tab == CATEGORY:
            header = header[:len(expected)]
        if (sorted(header) != sorted(expected)) if tab in ANY_ORDER else (header != expected):
            raise StoreError(f"「{tab}」分頁的標題列與系統不符,已停止作業以免寫錯欄位")
        return header, [_to_dict(header, v) for v in values[1:]]

    def _table(self, tab):
        return self._read(tab)[1]

    def records(self):
        return [r for r in self._table(MAIN) if r["record_id"]]

    def append_records(self, rows):
        header = self._read(MAIN)[0]
        self._append(MAIN, [[r[c] for c in header] for r in rows])  # 依分頁目前的欄位順序

    def replace_records(self, rows):
        """一次請求取代全部列,不會只寫到一半。"""
        (header, table), targets = self._read(MAIN), {}
        for row in rows:
            hits = [i for i, r in enumerate(table, start=2) if r["record_id"] == row["record_id"]]
            if len(hits) != 1:
                raise StoreError("找不到唯一對應的那筆資料,未做任何變更")
            targets[hits[0]] = [row[c] for c in header]
        self._replace(MAIN, targets)
        saved = self.records()
        if any([r for r in saved if r["record_id"] == row["record_id"]] != [row] for row in rows):
            raise StoreError("寫入後複查不一致,請到 Google Sheet 確認這次修改的那筆資料")

    def settlements(self):
        """已認列的結算資料。沒有認列碼的列(例如人工貼上的 ID)不算,程式也不會更動。"""
        return [r for r in self._table(SETTLE) if r["record_id"] and r["認列碼"]]

    def save_settlements(self, rows):
        """一個 record_id 只有一筆:已認列過的更新原本那列,其他的新增。"""
        (header, table), targets, added = self._read(SETTLE), {}, []
        for row in rows:
            hits = [i for i, r in enumerate(table, start=2) if r["record_id"] == row["record_id"] and r["認列碼"]]
            if len(hits) > 1:
                raise StoreError(f"「結算資料」的認列碼 {table[hits[0] - 2]['認列碼']} 有重複的 record_id,請先到 Google Sheet 修正。未做任何變更")
            values = [row[c] for c in header]  # 依分頁目前的欄位順序
            if hits:
                targets[hits[0]] = values
            else:
                added.append(values)
        if targets:
            self._replace(SETTLE, targets)
        if added:
            self._append(SETTLE, added)
        saved = self.settlements()
        if any([r for r in saved if r["record_id"] == row["record_id"]] != [row] for row in rows):
            raise StoreError("寫入後複查不一致,請到 Google Sheet 確認「結算資料」")

    def categories(self):
        return [r for r in self._table(CATEGORY) if r["中分類"]]

    def aliases(self):
        return self._table(DICT)

    def append_alias(self, rows):
        self._append(DICT, rows)

    def append_logs(self, rows):
        self._append(LOG, rows)


class LocalStore(_Base):
    def __init__(self, path):
        self.path = Path(path)
        data = self._load() if self.path.exists() else {}
        missing = [tab for tab in HEADERS if tab not in data]  # 舊檔案可能沒有後來增加的分頁
        for tab in missing:
            data[tab] = [HEADERS[tab]] + {DICT: [s + ["system", ""] for s in SEED], CATEGORY: SEED_CATEGORIES}.get(tab, [])
        if missing:
            write_json(self.path, data)

    def _load(self):
        return json.loads(self.path.read_text(encoding="utf-8"))

    def _values(self, tab):
        return self._load()[tab]

    def _append(self, tab, rows):
        data = self._load()
        data[tab] += rows
        write_json(self.path, data)

    def _replace(self, tab, rows):
        data = self._load()
        for number, row in rows.items():
            data[tab][number - 1] = row
        write_json(self.path, data)


class GoogleStore(_Base):
    def __init__(self, sheet_id, credentials, book=None):
        if book is None:
            import gspread
            book = gspread.service_account(filename=credentials).open_by_key(sheet_id)
        self.book = book
        self.tabs = {}

    def _tab(self, tab):
        if tab not in self.tabs:
            self.tabs[tab] = self.book.worksheet(tab)
        return self.tabs[tab]

    def _values(self, tab):
        return self._tab(tab).get_all_values(value_render_option="UNFORMATTED_VALUE")

    def _append(self, tab, rows):
        # 一次請求寫入全部列。RAW 保留開頭的 0,也不會把 = 開頭的文字當公式
        self._tab(tab).append_rows(rows, value_input_option="RAW",
                                   insert_data_option="INSERT_ROWS", table_range="A1")

    def _replace(self, tab, rows):
        self._tab(tab).batch_update([{"range": f"A{number}", "values": [row]} for number, row in rows.items()],
                                    value_input_option="RAW")

    def setup(self):
        """建立缺少的分頁。已有內容的分頁一律不動。"""
        existing = {w.title: w for w in self.book.worksheets()}
        for tab, header in HEADERS.items():
            sheet = existing.get(tab) or self.book.add_worksheet(tab, rows=100, cols=len(header))
            if not any(any(str(v) for v in row) for row in sheet.get_all_values()):
                rows = [header] + ([s + ["system", ""] for s in SEED] if tab == DICT else [])
                sheet.update(values=rows, range_name="A1", value_input_option="RAW")
        for tab in HEADERS:
            self._table(tab)


def open_store(cfg):
    if cfg.backend == "google":
        return GoogleStore(cfg.sheet_id, cfg.credentials)
    return LocalStore(cfg.data_dir / "local_sheet.json")
