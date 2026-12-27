"""把語音辨識出來的一句話拆成單頭或單身的欄位。不碰檔案也不碰網路。
只填聽得出來的欄位;欄位是否正確仍由 validate_fields.py 在預覽時檢查。"""
import re
from datetime import date, timedelta

from .validate_fields import ACCOUNTS, CLAIMANTS, COMMON_ITEMS, UNITS, clean, compact

# 語音辨識常把英文名字寫成中文或別的拼法,聽錯時在這裡加上寫法
CLAIMANT_SPOKEN = {"布朗": "brown", "黛娜": "dina", "蒂娜": "dina", "狄娜": "dina", "tina": "dina",
                   "羅傑": "roger", "愛麗絲": "ailice", "艾莉絲": "ailice", "alice": "ailice"}
# 只在「帳別」「申報者」後面才當成字母
LETTER_SPOKEN = {"誒": "A", "欸": "A", "ㄟ": "A", "逼": "B", "必": "B", "比": "B", "西": "C", "吸": "C",
                 "地": "D", "弟": "D", "低": "D", "一": "E", "依": "E", "伊": "E"}
OTHER_UNITS = "個包條罐支枝張本桶份組把箱杯片捲卷"  # 不在 UNITS 裡的量詞,都算「其他」

DIGIT = {c: i for i, c in enumerate("零一二三四五六七八九")} | {"〇": 0, "兩": 2}
SCALE = {"十": 10, "百": 100, "千": 1000}
_A, _U = r"(?:\d+|[一二兩三四五六七八九])", "[十百千萬]"
NUMBER = (rf"(?<![\dA-Za-z.,])(?:\d{{1,3}}(?:,\d{{3}})+|(?:{_A}?{_U}[零〇]?)+{_A}?"
          r"|\d+(?:\.\d+)?|[零〇一二兩三四五六七八九]{1,9})(?![\d.,])")
MONEY = rf"(?:NT)?\$?\s*(?P<n>{NUMBER})\s*(?:元整?|塊錢?)?"
CUT = "|"  # 已經用掉的部分換成分隔符號,前後的文字才不會黏在一起


def number(text):
    """「150」「1,200」「一百五十」「一百五」「1千2」都換成整數;有小數時回傳 None。"""
    text = text.replace(",", "")
    if re.fullmatch(r"\d+", text):
        return int(text)
    if "." in text:
        return None
    if not re.search(_U, text):  # 一二三 → 123
        return int("".join(str(DIGIT.get(c, c)) for c in text))
    total = section = 0
    digit, last = None, 1
    for part in re.findall(r"\d+|.", text):
        if part in SCALE:
            section += (1 if digit is None else digit) * SCALE[part]
            digit, last = None, SCALE[part]
        elif part == "萬":
            total += ((section + (digit or 0)) or 1) * 10000
            section, digit, last = 0, None, 10000
        else:
            digit = DIGIT[part] if part in DIGIT else int(part)
            if not digit:
                last = 1
    # 「一百五」是 150、「兩千三」是 2300;「一百零五」才是 105
    return total + section + (digit or 0) * (last // 10 if last > 10 else 1)


class _Text:
    """還沒用到的文字。take 取出符合的部分,剩下的最後當成店名或品項。"""
    def __init__(self, text):
        text = re.sub(r"[。、;；!！?？|]|[,，](?!\d{3})", " ", clean(text))
        # 語音辨識會在中文字之間加空白
        self.rest = re.sub(r"(?<=[\u4e00-\u9fff]) (?=[\u4e00-\u9fff])", "", clean(text))

    def take(self, pattern, last=False):
        hits = list(re.finditer(pattern, self.rest, re.I))
        if not hits:
            return None
        hit = hits[-1 if last else 0]
        self.rest = self.rest[:hit.start()] + CUT + self.rest[hit.end():]
        return hit

    def parts(self, filler):
        """剩下的片段,去掉前後的虛詞。"""
        found = []
        for part in self.rest.split(CUT):
            part = re.sub(rf"^(?:\s|{filler})+|(?:\s|{filler})+$", "", part)
            if part:
                found.append(part)
        return found


# ---- 單頭 ----
_D = "[0-9A-Za-z零〇一二三四五六七八九]"
_MONTH = r"1[0-2]|0?[1-9]|十[一二]?|[一二三四五六七八九]"
_DAY = r"3[01]|[12]\d|0?[1-9]|三十一?|二?十[一二三四五六七八九]?|[一二三四五六七八九]"
RECEIPT_WORD = r"(?:(?:單據|發票|收據)(?:號碼)?的?(?:[末後](?:四|4)碼)?|[末後](?:四|4)碼|號碼)\s*[是為:]?\s*"


def _receipt(text):
    """回傳 (末四碼, 說明)。沒提到時兩者都是 None;說沒有單據時末四碼是空字串。"""
    if text.take(r"(?:沒有?|無)(?:單據|發票|收據)(?:號碼)?"):
        return "", None
    code = rf"(?P<c>{_D}(?:\s*{_D}){{3}})"
    # 後面緊接月份時(末四碼123412月27日),只取前四碼
    hit = (text.take(rf"{RECEIPT_WORD}{code}(?!{_D}|\s*[年月/])")
           or text.take(rf"{RECEIPT_WORD}{code}(?=(?:{_MONTH})月)"))
    if hit:
        return "".join(str(DIGIT.get(c, c)) for c in re.sub(r"\s", "", hit["c"])).upper(), None
    if text.take(RECEIPT_WORD + r"(?:[0-9A-Za-z]+(?![0-9A-Za-z]|\s*[年月/]))?"):
        return None, "單據末四碼要剛好 4 碼"
    return None, None


def _day(text, today):
    """回傳 (yyyy-mm-dd, 說明)。沒說年份時取不晚於今天、最近的那一天。"""
    hit = text.take("大前天|前天|昨[天日]|今[天日]")
    if hit:
        back = {"大": 3, "前": 2, "昨": 1, "今": 0}[hit[0][0]]
        return (today - timedelta(days=back)).isoformat(), None
    hit = (text.take(r"(?P<y>\d{4})[-/](?P<m>\d{1,2})[-/](?P<d>\d{1,2})")
           or text.take(rf"(?:(?P<y>(?:民國)?\s*(?:\d{{2,4}}|[零〇一二三四五六七八九]{{3,4}}))\s*年|(?P<w>[今去]年))?\s*"
                        rf"(?P<m>{_MONTH})\s*月\s*(?P<d>{_DAY})\s*[日號]?")
           or text.take(rf"(?<!\d)(?P<m>{_MONTH})/(?P<d>{_DAY})(?!\d)"))
    if not hit:
        return None, None
    found = hit.groupdict()
    month, day = number(found["m"]), number(found["d"])
    year = found.get("y")
    if year:
        year = number(re.sub(r"民國|\s", "", year))
        year += 1911 if year < 1000 else 0
    elif found.get("w"):
        year = today.year - (found["w"] == "去年")
    try:
        if not year:
            year = today.year if (month, day) <= (today.month, today.day) else today.year - 1
        return date(year, month, day).isoformat(), None
    except ValueError:
        return None, f"沒有 {month} 月 {day} 日這一天"


def _claimant(text):
    names = {n.casefold(): n for n in CLAIMANTS if len(n) > 1} | CLAIMANT_SPOKEN
    letters = {n: n for n in CLAIMANTS if len(n) == 1} | LETTER_SPOKEN
    word = r"(?:申報(?:者|人)|報帳人)\s*[是為:]?\s*"
    name = "|".join(rf"(?<![A-Za-z]){re.escape(n)}(?![A-Za-z])" for n in sorted(names, key=len, reverse=True))
    hit = text.take(rf"{word}(?P<c>{name})") or text.take(rf"(?P<c>{name})")
    if hit:
        text.take(word)
        return names[hit["c"].casefold()], None
    hit = text.take(rf"{word}(?P<c>[{''.join(letters)}])(?![A-Za-z])")
    if hit:
        return letters.get(hit["c"].upper()), None
    hit = text.take(rf"{word}(?P<c>[^\s|]*)")
    return None, f"聽不出申報者是誰 (聽到「{hit['c']}」)" if hit else None


def parse_header(spoken, dictionary, today):
    """回傳 {fields, notes, unused}。dictionary 是 {比對用別名: 標準店名}。"""
    text, notes, fields = _Text(spoken), [], {}
    # 先找字典裡的店名,「7-11」才不會被當成日期或號碼
    for alias in sorted((a for a in dictionary if len(a) >= 2), key=len, reverse=True):
        spaced = r"\s*".join(map(re.escape, alias))
        if text.take(rf"(?<![A-Za-z0-9]){spaced}(?![A-Za-z0-9])" if alias.isascii() else spaced):
            fields["store"] = dictionary[alias]
            break
    for name, (value, note) in (("receipt", _receipt(text)), ("date", _day(text, today)), ("claimant", _claimant(text))):
        if value is not None:
            fields[name] = value
        if note:
            notes.append(note)
    parts = text.parts("店名|商店|消費日期|日期|申報|我?[在去到]|買的?|消費|[是為的:]")
    if "receipt" not in fields:  # 沒說「末四碼」,但單獨講了四個數字
        code = next((p for p in parts if re.fullmatch(r"\d{4}", re.sub(r"\s", "", p))), None)
        tail = re.fullmatch(r"(.*\D)\s*(\d{4})", parts[0]) if parts and not code else None
        if code:
            fields["receipt"] = re.sub(r"\s", "", code)
            parts.remove(code)
        elif tail:
            fields["receipt"], parts[0] = tail[2], tail[1].strip()
    if "store" not in fields and parts:
        fields["store"] = parts.pop(0)[:50]
    return {"fields": fields, "notes": notes, "unused": parts}


# ---- 單身 ----
def _same(text):
    """比對常用品項用:二十公斤和 20KG 視為相同。"""
    text = re.sub(rf"({NUMBER})\s*(?:公斤|KG)", lambda m: f"{number(m[1])}kg", clean(text), flags=re.I)
    return compact(text)


def _common(item):
    """換成常用品項的寫法。「電費計費期間十月」→「電費_計費期間十月」。回傳 (品項, 帳別);不是常用品項時帳別是 None。"""
    for account, names in COMMON_ITEMS.items():
        account = account if account in ACCOUNTS else None
        for name in names:
            head, _, tail = name.partition("_")
            if _same(item) == _same(name):
                return name, account
            if tail and item.startswith(head):
                label = tail.partition("<")[0]
                rest = re.sub(rf"^[\s_]*(?:{re.escape(label)})?\s*", "", item[len(head):])
                return (f"{head}_{label}{rest}" if rest else item), account
    return item, None


def _parse_line(spoken):
    text, notes, fields = _Text(spoken), [], {}
    letters = {a: a for a in ACCOUNTS} | LETTER_SPOKEN
    hit = (text.take(rf"(?:申報)?[帳賬]別\s*[是為:]?\s*(?P<c>[{''.join(letters)}])(?![A-Za-z])")
           or text.take(rf"(?<![A-Za-z])(?P<c>[{''.join(ACCOUNTS)}])\s*[帳賬]")
           or text.take(rf"(?<=[元塊錢\d\s])(?P<c>[{''.join(ACCOUNTS)}])\s*$"))
    if hit:
        fields["account"] = letters[hit["c"].upper() if hit["c"].isascii() else hit["c"]]
    elif text.take(r"(?:申報)?[帳賬]別(?:\s*[A-Za-z](?![A-Za-z]))?"):
        notes.append("聽不出是哪個帳別")

    amount_word = r"(?:折[價扣]後的?(?:金額|價錢)?|金額|總共|一共|總計|合計|小計|實付|共|付了?|花了?)\s*[是為:]?\s*"
    found = {"discount": text.take(rf"(?:折[價扣抵]|優惠|便宜)了?\s*[是為:]?\s*{MONEY}"),
             "amount": text.take(amount_word + MONEY)
             or text.take(rf"(?:NT)?\$\s*(?P<n>{NUMBER})\s*(?:元整?|塊錢?)?", last=True)
             or text.take(rf"(?P<n>{NUMBER})\s*(?:元整?|塊錢?)", last=True)}
    units = "|".join([*UNITS, *OTHER_UNITS])
    hit = (text.take(rf"數量\s*[是為:]?\s*(?P<n>{NUMBER})\s*(?P<u>{units})?")
           or text.take(rf"(?P<n>{NUMBER})\s*(?P<u>{units})(?![裝性入])", last=True))
    if hit:
        found["qty"] = hit
        if hit["u"]:
            fields["unit"] = hit["u"] if hit["u"] in UNITS else "其他"
    if not found["amount"]:  # 「牛奶兩瓶一百五」:最後的數字當成金額
        found["amount"] = text.take(rf"(?P<n>{NUMBER})[\s|]*$")
    for name, hit in found.items():
        if hit:
            value = number(hit["n"])
            if value is None:
                notes.append(f"「{hit['n']}」不是整數")
            else:
                fields[name] = str(value)

    item = " ".join(text.parts("品項|品名|說明|我?買了?|數量|折[價扣]後?|金額|[是為的:]"))[:100]
    if item:
        fields["item"], account = _common(item)
        if account and "account" not in fields:
            fields["account"] = account
            notes.append(f"帳別 {account} 是依常用品項帶入")
    return {"fields": fields, "notes": notes}


def parse_lines(spoken):
    """用「下一筆」分開多筆,每筆各回傳 {fields, notes}。"""
    pieces = re.split(r"(?:下|再|另)\s*[一1]\s*[筆項]", clean(spoken))
    return [r for r in map(_parse_line, pieces) if r["fields"] or r["notes"]]
