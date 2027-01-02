"""審核作業:列出可核定的資料、建議認列碼、核定和退件,核定後寫入結算資料。

Approvals 由 process_records.Ledger 繼承,共用它的 store、lock,寫入和異動紀錄用它的 _write。
"""
import base64
import re
from collections import Counter

from ..rules.validate_fields import ACCOUNTS, APPROVAL_FIELDS, DECISIONS, SEARCH_FIELDS, clean, compact, valid_date
from . import common
from .common import AppError, check_range, digest
from .export_settlements import build_xlsx

NOT_SETTLED = dict.fromkeys(("月結年月", "認列碼", "中分類", "認列說明", "認列狀態"), "")  # 還沒有結算資料的紀錄,這些欄位是空白


def can_approve(user, row):
    """修改和刪除的範圍都包含這個帳別,就能核定;自己申報的也可以。不受消費日期的天數限制。"""
    return user.can("mod", row["申報帳別"]) and user.can("del", row["申報帳別"])


def approval_state(row):
    """不是已核定、已退件的都當成待核定,包含空白。只用在有效的列。"""
    return row["核定狀態"] if row["核定狀態"] in DECISIONS else "pending"


def usable(category, month):
    """中分類在月結年月(yyyymm)是否有效:開始和結束的當月都算有效。"""
    return category["開始日期"][:7].replace("-", "") <= month <= (category["結束日期"][:7].replace("-", "") or "999999")


class Approvals:
    """每個方法的 user 都是 verify_users.User。"""
    def approvals(self, user, state="pending", text="", start="", end="", month="", account="", limit=200):
        """列出自己能核定的有效資料。state 是 pending、approved、rejected 或 all(全部)。

        text 比對店名、號碼、品項或說明、認列碼;start、end 是消費日期;month 是月結年月;account 是申報帳別。各狀態的筆數也依條件計算。
        """
        if state not in ("all", "pending", *DECISIONS):
            raise AppError(400, "核定狀態不正確")
        with self.lock:
            rows = [r for r in self.store.records() if r["申報狀態"] == "active" and can_approve(user, r)]
            settled = self._settled()
            names = {c["中分類"]: f"{c['中分類']} {c['名稱']}" for c in self.store.categories()} if settled else {}
        check_range(start, end)
        of = lambda r, column: settled.get(r["record_id"], {}).get(column, "")
        # 快選按鈕和日期起訖不受條件影響,才不會隨查詢結果變動
        months = sorted({of(r, "月結年月") for r in rows} - {""}, reverse=True)
        dates = [r["日期"] for r in rows if valid_date(r["日期"])]
        if start or end:  # 日期填錯的列無法判斷,只在不限日期時顯示
            rows = [r for r in rows if valid_date(r["日期"]) and (start or r["日期"]) <= r["日期"] <= (end or r["日期"])]
        if month:
            rows = [r for r in rows if of(r, "月結年月") == month]
        if account:
            rows = [r for r in rows if r["申報帳別"] == account]
        for word in clean(text).split():
            rows = [r for r in rows if any(compact(word) in compact(v) for v in (*(r[c] for c in SEARCH_FIELDS), of(r, "認列碼")))]
        counts = Counter(map(approval_state, rows))
        rows = [r for r in rows if state in ("all", approval_state(r))]
        rows.sort(key=lambda r: (r["日期"], r["建檔時戳"]), reverse=True)
        return {"counts": {s: counts[s] for s in ("pending", *DECISIONS)}, "months": months,
                "first_date": min(dates, default=""), "last_date": max(dates, default=""),
                "rows": [{**r, "version": digest(r), **(
                    {"code": of(r, "認列碼"), "month": of(r, "月結年月"), "category": names.get(of(r, "中分類"), of(r, "中分類"))} if r["核定狀態"] == "approved"
                    else {"code": "", "month": "", "category": ""})} for r in rows[:limit]]}

    def settlement_file(self, start="", end="", accounts=(), valid_only=False):
        """下載用的月結資料。登入的人都可以下載全部帳別,不受權限表的帳別範圍限制。

        申報資料和結算資料用 record_id 合併成一張大表,檔名最後是讀取資料的時間。
        活頁「結算_valid」是月結年月在 start 到 end 之間、已核定的資料。「結算_all」另外加上待核定、已退件、已刪除的,這些還沒有有效的月結年月,
        所以不限月份。valid_only 是 True 時只有「結算_valid」。
        兩個月份都空白時用最新的月結年月;accounts 空白時是全部帳別。total 只計算已核定的。counts 是條件內各狀態的筆數。file 是 base64 的 .xlsx,沒有資料時是空的。
        """
        picked = sorted(set(accounts) or ACCOUNTS)
        if not set(picked) <= set(ACCOUNTS):
            raise AppError(400, "帳別不正確")
        if any(month and not re.fullmatch("20[0-9]{2}(0[1-9]|1[0-2])", month) for month in (start, end)):
            raise AppError(400, "月結年月不正確")
        with self.lock:
            records, settled = self.store.records(), self._settled()
            names, stamp = {c["中分類"]: c["完整名稱"] for c in self.store.categories()}, common.now()
        state_of = lambda r: "deleted" if r["申報狀態"] == "deleted" else approval_state(r)
        rows = [{**NOT_SETTLED, **settled.get(r["record_id"], {}), **r} for r in records if r["申報狀態"] in ("active", "deleted")]
        months = sorted({r["月結年月"] for r in rows} - {""}, reverse=True) or [stamp[:7].replace("-", "")]  # 都還沒核定過時用當月
        start = start or end or months[0]
        end = end or start
        if start > end:
            raise AppError(400, "開始月結年月不能晚於結束月結年月")
        rows = [r for r in rows if r["申報帳別"] in picked and (state_of(r) != "approved" or start <= r["月結年月"] <= end)]
        # 兩個活頁都依月結年月、申報帳別、認列碼、日期遞增;從未核定過、沒有月結年月的排最後,和 Excel 的遞增排序相同
        rows.sort(key=lambda r: (not r["月結年月"], r["月結年月"], r["申報帳別"], r["認列碼"], r["日期"], r["建檔時戳"]))
        listed = [{**r, "中分類": names.get(r["中分類"]) or r["中分類"]} for r in rows]
        valid = [r for r in listed if state_of(r) == "approved"]
        sheets = {"結算_valid": valid} if valid_only else {"結算_valid": valid, "結算_all": listed}
        counts = Counter(map(state_of, rows))
        name = f"家庭申報結算_{start}-{end}_{''.join(picked)}_{re.sub('[-:]', '', stamp).replace(' ', '_')}.xlsx"
        return {"months": months, "start": start, "end": end, "name": name,
                "counts": {state: counts[state] for state in (*DECISIONS, "pending", "deleted")},
                "total": sum(r["金額"] for r in valid if isinstance(r["金額"], int)),
                "file": base64.b64encode(build_xlsx(sheets)).decode() if any(sheets.values()) else ""}

    def settle_options(self, user, ids, month=""):
        """核定視窗要顯示的內容:這一批的建議認列碼、可選的中分類,以及先前認列過的內容。

        month 空白時,先前都認列在同一個月就沿用,否則用當月。沒有號碼可建議時 codes 是空的,error 是原因。
        """
        if not isinstance(ids, list) or not 0 < len(ids) <= 200:
            raise AppError(400, "請選擇 1–200 筆資料")
        with self.lock:
            records = {r["record_id"]: r for r in self.store.records()}
            rows = [self._approvable(user, records, i) for i in ids]
            self._one_account(rows)
            categories, settled = self.store.categories(), self._settled()
        past = [settled[r["record_id"]] for r in rows if r["record_id"] in settled]
        if not month:
            months = {r["月結年月"] for r in past}
            month = months.pop() if len(months) == 1 and len(past) == len(rows) else common.now()[:7].replace("-", "")
        codes, error = {}, ""
        try:
            codes = self._batch_codes(rows, month, settled)
        except AppError as problem:
            error = problem.message
        accounts = {r["申報帳別"] for r in rows}
        return {"month": month, "codes": codes, "error": error,
                "categories": [{"code": c["中分類"], "name": c["名稱"], "start": c["開始日期"][:7].replace("-", ""),
                                "end": c["結束日期"][:7].replace("-", "")} for c in categories if c["中分類"][0] in accounts],
                "settled": {r["record_id"]: {"category": r["中分類"], "note": r["認列說明"]} for r in past}}

    def _approvable(self, user, records, record_id):
        row = records.get(str(record_id))
        if not row or not user.can("read", row["申報帳別"]):  # 不透露範圍以外的列是否存在
            raise AppError(404, "找不到其中一筆資料。沒有做任何變更")
        if not can_approve(user, row):
            raise AppError(403, f"你沒有帳別 {row['申報帳別']} 的核定權限。沒有做任何變更")
        return row

    def _one_account(self, rows):
        """認列碼包含帳別,所以一次只能核定同一個帳別。退件不受限制。"""
        accounts = sorted({r["申報帳別"] for r in rows})
        if len(accounts) > 1:
            raise AppError(400, f"一次只能核定同一個帳別的資料,目前選了帳別 {'、'.join(accounts)}。沒有做任何變更")

    def _batch_codes(self, rows, month, settled):
        """同一次核定共用的建議認列碼 {帳別: 認列碼}。格式是月別 2 碼、帳別、流水號 2 碼,所以不同帳別各用一個。

        重新核定時,同一月結年月和帳別先前有認列碼就沿用(有好幾個時用最小的),否則取最小的空號:有跳號先補,沒有才往下取。
        退件或刪除的資料仍留著認列碼,算已使用。
        """
        if not re.fullmatch("20[0-9]{2}(0[1-9]|1[0-2])", month):
            raise AppError(400, "月結年月要填 6 碼,例如 202701。沒有做任何變更")
        codes = {}
        for account in sorted({r["申報帳別"] for r in rows}):
            used = {key: r["認列碼"] for key, r in settled.items()
                    if r["月結年月"] == month and re.fullmatch(f"{month[4:]}{account}[0-9]+", r["認列碼"])}
            previous = [used[r["record_id"]] for r in rows if r["申報帳別"] == account and r["record_id"] in used]
            taken = {int(code[3:]) for code in used.values()}
            number = next((n for n in range(1, 100) if n not in taken), None)
            if not previous and number is None:
                raise AppError(409, f"{month} 帳別 {account} 的認列碼 01–99 號都用完了,無法建議取號,請自行輸入或改用其他月結年月。沒有做任何變更")
            codes[account] = min(previous) if previous else f"{month[4:]}{account}{number:02d}"
        return codes

    def _chosen_codes(self, rows, month, settled, codes, suggested):
        """畫面送來的認列碼 {帳別: 認列碼}。自行輸入的只檢查格式,可以和已經用過的相同(併入同一個認列碼)。

        沒有改過、和 suggested 相同的,不能是別人剛用掉的,要停止才不會意外共用。等待時多出更小的空號則不影響。
        """
        accounts = {r["申報帳別"] for r in rows}
        if not re.fullmatch("20[0-9]{2}(0[1-9]|1[0-2])", month):
            raise AppError(400, "月結年月要填 6 碼,例如 202701。沒有做任何變更")
        if not isinstance(codes, dict) or set(codes) != accounts:
            raise AppError(400, "每個帳別都要填認列碼。沒有做任何變更")
        chosen = {account: clean(codes[account]).upper() for account in sorted(accounts)}
        for account, code in chosen.items():
            if not re.fullmatch(f"{month[4:]}{account}(0[1-9]|[1-9][0-9])", code):
                raise AppError(400, f"帳別 {account} 的認列碼要是 {month[4:]}{account} 加流水號 2 碼,例如 {month[4:]}{account}01。沒有做任何變更")
        kept = {a for a, code in chosen.items() if not isinstance(suggested, dict) or code == suggested.get(a)}
        latest = self._batch_codes([r for r in rows if r["申報帳別"] in kept], month, settled)
        taken = {r["認列碼"] for r in settled.values() if r["月結年月"] == month}
        if any(chosen[a] != latest[a] and chosen[a] in taken for a in kept):
            raise AppError(409, "建議的認列碼剛被別人使用,請按「返回」再核定一次。沒有做任何變更")
        return chosen

    def _settle(self, changes, items, month, codes):
        """核定時要寫入的結算資料 {record_id: 列}。中分類和認列說明每筆各自填寫。"""
        usable_codes = {c["中分類"] for c in self.store.categories() if usable(c, month)}
        after = {}
        for (old, _), item in zip(changes, items):
            account, name = old["申報帳別"], old["品項或說明"]
            category, note = clean(item.get("category")), clean(item.get("note")) or "無"
            if category not in usable_codes or category[0] != account:
                raise AppError(400, f"「{name}」請選擇帳別 {account} 在 {month} 可用的中分類。沒有做任何變更")
            if len(note) > 100:
                raise AppError(400, f"「{name}」的認列說明最多 100 字。沒有做任何變更")
            after[old["record_id"]] = {"record_id": old["record_id"], "doc_id": old["doc_id"], "月結年月": month, "中分類": category,
                                       "認列碼": codes[account], "認列說明": note, "認列狀態": "approved"}
        return after

    def commit_approvals(self, user, decision, items, month="", codes=None, suggested=None):
        """核定或退件。items 是 [{record_id, version}],核定時另有 category、note。有任何一筆不能處理,全部都不寫入。

        codes 是畫面上填的認列碼 {帳別: 認列碼},沒有給就用建議取號;suggested 是畫面上顯示的建議取號,見 _chosen_codes。
        """
        if decision not in DECISIONS:
            raise AppError(400, "作業只能是核定或退件")
        if not isinstance(items, list) or not 0 < len(items) <= 200 or not all(isinstance(i, dict) for i in items) \
                or len({str(i.get("record_id")) for i in items}) != len(items):
            raise AppError(400, "請選擇 1–200 筆資料")
        verb = DECISIONS[decision]
        with self.lock:
            records = {r["record_id"]: r for r in self.store.records()}
            stamp, changes = common.now(), []
            for item in items:
                old = self._approvable(user, records, item.get("record_id"))
                if old["申報狀態"] != "active" or item.get("version") != digest(old):
                    raise AppError(409, f"「{old['品項或說明']}」剛被別人改過,請重新確認。沒有做任何變更")
                if approval_state(old) == decision:
                    raise AppError(409, f"「{old['品項或說明']}」已經{verb}。沒有做任何變更")
                changes.append((old, {**old, **dict(zip(APPROVAL_FIELDS, (decision, user.id, stamp)))}))
            message = f"已{verb} {len(changes)} 筆"
            if decision != "approved":
                return {"message": message + self._write(stamp, user, verb, changes)}
            before = self._settled()
            month = clean(month)
            rows = [old for old, _ in changes]
            self._one_account(rows)
            actual = self._batch_codes(rows, month, before) if codes is None else self._chosen_codes(rows, month, before, codes, suggested)
            after = self._settle(changes, items, month, actual)
            message += f",已寫入結算資料,認列碼 {'、'.join(actual.values())}"
            return {"message": message + self._write(stamp, user, verb, changes, before, after)}
