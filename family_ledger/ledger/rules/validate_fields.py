"""欄位規則:標準化、格式檢查、鍵值。不碰檔案也不碰網路。"""
import re
import unicodedata
from datetime import date

UNITS = ["件", "袋", "盒", "瓶", "次", "其他"]
CLAIMANTS = ["brown", "dina", "roger", "ailice", "A", "B", "C", "D", "E"]
ACCOUNTS = ["A", "B", "C", "D", "E"]
PINNED_STORES = ["菜市場", "全聯", "金喜美", "中華電信", "大東煤氣", "台灣電力"]  # 常用店名按鈕固定排在最前面
COMMON_ITEMS = {  # 常用品項視窗,依申報帳別分組;<…> 的部分選取後由使用者改成實際內容
    "A": ["蔬果", "肉品", "其他食物"],
    "B": ["環保袋", "香皂", "得意廚房紙巾", "可立雅衛生紙", "優活衛生紙", "食用塑膠袋", "文具"],
    "C": ["電信費_計費期間<期間>", "自來水費_計費期間<期間>", "電費_計費期間<期間>", "瓦斯20KG"],
    "D": ["金紙", "供品_<供品名>", "維修工資_<委託者>", "慶祝_<活動名>"],
    "E": ["家電_<電器名>", "維修材料_<材料名>"],
    "不分帳別": ["影印"],  # 選取時不改申報帳別
}

APPROVAL_FIELDS = ["核定狀態", "核定人員", "核定時戳"]  # 新增、修改後是待核定,刪除後是 deleted
DECISIONS = {"approved": "核定", "rejected": "退件"}  # 審核作業能寫入的核定狀態
COLUMNS = ["record_id", "doc_id", "店名", "申報號碼", "日期", "申報者", "項次", "品項或說明",
           "數量", "計價單位", "折價", "金額", "申報帳別", "申報狀態",
           "建檔人員", "建檔時戳", "異動人員", "異動時戳", *APPROVAL_FIELDS]
HEADER_FIELDS = ["店名", "申報號碼", "日期", "申報者"]
LINE_FIELDS = ["品項或說明", "數量", "計價單位", "折價", "金額", "申報帳別"]
SEARCH_FIELDS = ["店名", "申報號碼", "品項或說明"]  # 搜尋框比對的欄位
KEY_FIELDS = ["店名", "申報號碼", "日期", "品項或說明"]
CHANGE_DAYS = 45  # 消費日期超過這個天數的列,不能再修改或刪除
INT_FIELDS = ["項次", "數量", "折價", "金額"]


def clean(value) -> str:
    """全形轉半形、去頭尾空白、連續空白併成一個。"""
    return " ".join(unicodedata.normalize("NFKC", str(value if value is not None else "")).split())


def compact(value) -> str:
    """比對用:再去掉所有空白並忽略大小寫。"""
    return clean(value).replace(" ", "").casefold()


def key_of(row) -> tuple:
    return tuple(compact(row[f]) for f in KEY_FIELDS)


def store_name_error(name):
    return None if 2 <= len(name) <= 10 else "標準店名必須是 2–10 個字"


def _integer(value, label, minimum, errors):
    text = clean(value).replace(",", "")
    if not re.fullmatch(r"[0-9]{1,9}", text) or int(text) < minimum:
        errors.append(f"{label}必須是{'正整數' if minimum else ' 0 或正整數'}")
        return None
    return int(text)


def _choice(value, label, options, errors):
    text = clean(value)
    if text not in options:
        errors.append(f"請選擇{label}")
    return text


def valid_date(text):
    if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", text):
        return False
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False


def check_header(header, dictionary):
    """回傳 (標準化欄位, 錯誤清單, 查不到的店名)。dictionary 是 {比對用別名: 標準店名}。"""
    errors, unknown = [], None
    raw_store = clean(header.get("store"))
    store = dictionary.get(compact(raw_store), "")
    if not raw_store:
        errors.append("請輸入店名")
    elif len(compact(raw_store)) < 2:
        errors.append("店名至少要輸入 2 個字")
    elif not store:
        unknown = raw_store
        errors.append(f"店名「{raw_store}」不在店名字典")
    elif store_name_error(store):
        errors.append(f"字典中的「{store}」不符規則:{store_name_error(store)}")

    day = clean(header.get("date"))
    valid_day = valid_date(day)
    if not valid_day:
        errors.append("日期必須是有效的 yyyy-mm-dd")

    tail = clean(header.get("receipt")).upper()
    if tail:
        number = "Y" + tail
        if not re.fullmatch(r"[A-Z0-9]{4}", tail):
            errors.append("單據末四碼必須剛好是 4 碼英數字")
    else:  # 沒有單據:用消費日期,隔天補登同一筆時才比對得到
        number = "N" + day[5:7] + day[8:10] if valid_day else ""

    row = {"店名": store or raw_store, "申報號碼": number, "日期": day,
           "申報者": _choice(header.get("claimant"), "申報者", CLAIMANTS, errors)}
    return row, errors, unknown


def check_line(line):
    errors = []
    item = clean(line.get("item"))
    if not item:
        errors.append("請輸入品項或說明")
    elif len(item) > 100:
        errors.append("品項或說明最多 100 字")
    row = {
        "品項或說明": item,
        "數量": _integer(line.get("qty"), "數量", 1, errors),
        "計價單位": _choice(line.get("unit") or "件", "計價單位", UNITS, errors),
        "折價": _integer(line.get("discount") if line.get("discount") not in (None, "") else 0,
                       "折價", 0, errors),
        "金額": _integer(line.get("amount"), "金額", 0, errors),
        "申報帳別": _choice(line.get("account"), "帳別", ACCOUNTS, errors),
    }
    return row, errors
