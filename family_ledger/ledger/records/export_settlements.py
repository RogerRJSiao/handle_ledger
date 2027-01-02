"""把月結資料做成 Excel 檔(.xlsx)。"""
import re
from io import BytesIO

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

# 檔案的欄位順序和欄寬。名稱和 Google Sheet 的「結算資料」「申報資料」相同;中分類改填「中分類」分頁的完整名稱,收支和認列金額是另外加的,見 _cells
SETTLE_COLUMNS = {"月結年月": 10, "收支": 7, "認列碼": 9, "中分類": 18, "認列金額": 11, "認列說明": 20}
MAIN_COLUMNS = {"申報帳別": 10, "申報者": 10, "店名": 16, "日期": 12, "申報號碼": 11, "項次": 7, "品項或說明": 32, "數量": 7, "計價單位": 10, "折價": 8, "金額": 11,
                "申報狀態": 10, "核定狀態": 10, "核定人員": 10}
COLUMNS = {**SETTLE_COLUMNS, **MAIN_COLUMNS}
STATES = {"active": "有效", "deleted": "已刪除", "pending": "待核定", "approved": "已核定", "rejected": "已退件"}
COLORS = {"deleted": "A92A1D", "pending": "1D4ED8", "rejected": "C2570C"}  # 依核定狀態,整列的文字顏色


def build_xlsx(sheets):
    """sheets 是 {活頁名稱: 資料列},依順序各成一個活頁,沒有資料的只有標題列。回傳檔案內容(bytes)。

    所有內容都是文字、靠左對齊,Excel 才不會改掉 12E01、7-11 或當成公式。
    """
    book = Workbook()
    book.remove(book.active)
    for title, rows in sheets.items():
        _fill(book.create_sheet(title), rows)
    output = BytesIO()
    book.save(output)
    return output.getvalue()


def _cells(row):
    """一列要顯示的內容:認列狀態是 approved 時,收支是「支」、認列金額是金額的負值,其他空白;申報和核定狀態改成中文。"""
    approved = row["認列狀態"] == "approved"
    row = {**row, "收支": "支" if approved else "", "認列金額": -row["金額"] if approved and isinstance(row["金額"], int) else ""}
    for name in ("申報狀態", "核定狀態"):
        row[name] = STATES.get(row[name], row[name])
    return [re.sub(ILLEGAL_CHARACTERS_RE, "", str(row[name])) for name in COLUMNS]


def _fill(sheet, rows):
    left = Alignment(horizontal="left", vertical="center")
    sheet.append(list(COLUMNS))
    for cell in sheet[1]:
        cell.font, cell.alignment = Font(bold=True, color="FFFFFF"), left
        cell.fill = PatternFill("solid", fgColor="6F4E37" if cell.value in SETTLE_COLUMNS else "12453B")  # 咖啡色是結算資料,深綠色是申報資料
    for at, row in enumerate(rows, start=2):
        color = COLORS.get("deleted" if row["申報狀態"] == "deleted" else row["核定狀態"])
        for column, text in enumerate(_cells(row), start=1):
            cell = sheet.cell(at, column, text)
            cell.data_type, cell.number_format, cell.alignment = "s", "@", left  # 填值時會把 = 開頭的判斷成公式,所以之後再指定
            if color:
                cell.font = Font(color=color)
    for column, width in enumerate(COLUMNS.values(), start=1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
