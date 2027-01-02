"""登錄作業:草稿 → 預覽比對 → 寫入,以及修改(可將單頭套用到整張單)與軟性刪除。審核作業在 process_approvals.py。"""
import json
import re
import threading
import uuid
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

from ..rules.parse_speech import parse_header, parse_lines
from ..rules.validate_fields import (ACCOUNTS, APPROVAL_FIELDS, CHANGE_DAYS, COLUMNS, HEADER_FIELDS, LINE_FIELDS, PINNED_STORES, SEARCH_FIELDS, check_header, check_line, clean, compact,
                                     key_of, store_name_error, valid_date)
from ..storage.access_sheets import StoreError, write_json
from ..users.verify_users import ACTIONS
from . import common
from .common import AppError, check_range, digest
from .process_approvals import Approvals

BUSINESS = HEADER_FIELDS + LINE_FIELDS


def _duplicate_message(hit, user):
    if not user.can("read", hit["申報帳別"]):
        return "重複登錄:已有相同的店名、號碼、日期、品項(在你的查詢範圍以外,請洽管理者)"
    return (f"重複登錄:已有相同的店名、號碼、日期、品項"
            f"({hit['建檔人員']} 於 {hit['建檔時戳']} 建檔,數量 {hit['數量']}、金額 {hit['金額']})")


def _account_error(action, account):
    return f"你沒有帳別 {account or '(空白)'} 的{ACTIONS[action]}權限"


def approval(stamp, deleted_by=None):
    """核定狀態、核定人員、核定時戳。新增和修改後都是待核定,已核定的資料改過也要重新核定。"""
    return dict(zip(APPROVAL_FIELDS, ("deleted", deleted_by, stamp) if deleted_by else ("pending", "pending", stamp)))


def expired(row):
    """消費日期超過 CHANGE_DAYS 日(剛好滿的那天還可以)。日期填錯的列無法判斷,不限制,才有辦法改正。"""
    oldest = date.fromisoformat(common.now()[:10]) - timedelta(days=CHANGE_DAYS)
    return valid_date(row["日期"]) and row["日期"] < oldest.isoformat()


def can_change(user, action, row):
    return has_right(user, action, row) and not expired(row)


def has_right(user, action, row):
    """action 是 mod 或 del:帳別在該權限的範圍內,或本人是這一列的申報者、建檔人員。"""
    return user.can(action, row["申報帳別"]) or compact(user.id) in (compact(row["申報者"]), compact(row["建檔人員"]))


class Ledger(Approvals):
    """每個方法的 user 都是 verify_users.User;讀寫範圍在這一層檢查,不依賴網頁。"""
    def __init__(self, store, draft_dir):
        self.store = store
        self.draft_dir = Path(draft_dir)
        self.lock = threading.RLock()  # 同一個程式內的比對和寫入排隊,避免同時通過比對;跨電腦不會排隊

    # ---- 草稿 ----
    def _draft_path(self, draft_id):
        if not re.fullmatch(r"[0-9a-f]{32}", str(draft_id)):
            raise AppError(404, "找不到這份草稿")
        return self.draft_dir / f"{draft_id}.json"

    def load_draft(self, user, draft_id):
        path = self._draft_path(draft_id)
        draft = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
        if not draft or draft["owner"] != user.id:
            raise AppError(404, "找不到這份草稿")
        return draft

    def save_draft(self, user, body):
        if not user.add:
            raise AppError(403, "你沒有新增資料的權限")
        header, lines = body.get("header"), body.get("lines")
        if not isinstance(header, dict) or not isinstance(lines, list) or len(lines) > 100 \
                or not all(isinstance(x, dict) for x in lines):
            raise AppError(400, "草稿格式不正確")
        with self.lock:
            draft_id = body.get("id")
            if draft_id:
                self.load_draft(user, draft_id)
            else:
                draft_id = uuid.uuid4().hex
            draft = {
                "id": draft_id, "owner": user.id, "saved_at": common.now(),
                "header": {k: str(header.get(k) or "")[:200] for k in ("store", "receipt", "date", "claimant")},
                "lines": [{k: str(x.get(k) if x.get(k) is not None else "")[:200]
                           for k in ("item", "qty", "unit", "discount", "amount", "account")} for x in lines],
            }
            write_json(self._draft_path(draft_id), draft)
        return draft

    def drafts(self, user):
        found = []
        with self.lock:  # 會讀到所有人的草稿檔,不排隊時會和別人的儲存、捨棄互相干擾
            for path in self.draft_dir.glob("*.json"):
                draft = json.loads(path.read_text(encoding="utf-8"))
                if draft["owner"] == user.id:
                    found.append(draft)
        return sorted(found, key=lambda d: d["saved_at"], reverse=True)

    def discard_draft(self, user, draft_id):
        with self.lock:
            self.load_draft(user, draft_id)
            self._draft_path(draft_id).unlink()

    # ---- 店名字典 ----
    def _dictionary(self):
        mapping = {}
        for row in self.store.aliases():
            if clean(row["標準店名"]):
                mapping.setdefault(compact(row["標準店名"]), clean(row["標準店名"]))
                if compact(row["別名"]):
                    mapping.setdefault(compact(row["別名"]), clean(row["標準店名"]))
        for name in PINNED_STORES:  # 字典還沒有時也能直接使用
            mapping.setdefault(compact(name), name)
        return mapping

    def store_names(self):
        with self.lock:
            return sorted(set(self._dictionary().values()))

    def top_stores(self, user, others=5):
        """固定店名在前,其餘依單據張數排序,同一張單只算一次;張數相同時,最近用過的在前。"""
        with self.lock:
            rows = [r for r in self.store.records()
                    if r["申報狀態"] == "active" and r["店名"] and user.can("read", r["申報帳別"])]
        receipts, latest = {}, {}
        for r in rows:
            receipts.setdefault(r["店名"], set()).add(r["doc_id"] or r["record_id"])
            latest[r["店名"]] = max(latest.get(r["店名"], ""), r["日期"])
        ranked = sorted(receipts, key=lambda n: (len(receipts[n]), latest[n]), reverse=True)
        return PINNED_STORES + [n for n in ranked if n not in PINNED_STORES][:others]

    def add_alias(self, user, alias, standard):
        if not (user.add or user.mod):
            raise AppError(403, "你沒有新增或修改資料的權限")
        alias, standard = clean(alias), clean(standard).replace(" ", "")
        if len(compact(alias)) < 2 or len(alias) > 50:
            raise AppError(400, "別名必須是 2–50 個字")
        if store_name_error(standard):
            raise AppError(400, store_name_error(standard))
        with self.lock:
            known = self._dictionary()
            owner = known.get(compact(standard))
            if owner and owner != standard:
                raise AppError(409, f"「{standard}」已經是「{owner}」的別名,請直接選「{owner}」")
            current = known.get(compact(alias))
            if current and current != standard:
                raise AppError(409, f"「{alias}」已經對應到「{current}」")
            if not current:
                self.store.append_alias([[alias, standard, user.id, common.now()]])
        return standard

    # ---- 語音 ----
    def parse_speech(self, user, part, spoken):
        """只拆成欄位給網頁填入,不存檔。"""
        if not user.add:
            raise AppError(403, "你沒有新增資料的權限")
        if part not in ("header", "lines") or not clean(spoken) or len(spoken) > 1000:
            raise AppError(400, "語音內容不正確")
        if part == "lines":
            return parse_lines(spoken)
        try:
            with self.lock:
                dictionary = self._dictionary()
        except Exception:  # 讀不到字典時照聽到的店名填入,預覽時會再比對
            dictionary = {compact(name): name for name in PINNED_STORES}
        return [parse_header(spoken, dictionary, date.fromisoformat(common.now()[:10]))]

    # ---- 新增 ----
    def _check_draft(self, user, draft, records):
        header, header_errors, unknown = check_header(draft["header"], self._dictionary())
        if not draft["lines"]:
            header_errors.append("至少要有一筆單身")
        active = {key_of(r): r for r in records if r["申報狀態"] == "active"}
        seen, rows = {}, []
        for number, line in enumerate(draft["lines"], start=1):
            fields, errors = check_line(line)
            if fields["申報帳別"] in ACCOUNTS and not user.can("add", fields["申報帳別"]):
                errors.append(_account_error("add", fields["申報帳別"]))
            row = {**header, "項次": number, **fields}
            if not errors and not header_errors:
                key = key_of(row)
                if key in active:
                    errors.append(_duplicate_message(active[key], user))
                if key in seen:
                    errors.append(f"與本單第 {seen[key]} 筆的品項重複,請合併成一筆")
                seen.setdefault(key, number)
            rows.append({"row": row, "errors": errors})
        notice = f"消費日期已超過 {CHANGE_DAYS} 日,寫入後就不能再修改或刪除。請確認日期和內容都正確" if expired(header) else ""
        return {"ok": not header_errors and not any(r["errors"] for r in rows), "notice": notice,
                "header_errors": header_errors, "unknown_store": unknown, "rows": rows,
                "token": digest([r["row"] for r in rows])}

    def preview_draft(self, user, draft_id):
        with self.lock:
            return self._check_draft(user, self.load_draft(user, draft_id), self.store.records())

    def commit_draft(self, user, draft_id, token):
        with self.lock:
            draft = self.load_draft(user, draft_id)
            records = self.store.records()
            # 上次已寫入但回應中斷:doc_id 就是草稿 id,可以認出來而不會寫第二次
            written = [r for r in records if r["doc_id"] == draft_id]
            if not written:
                result = self._check_draft(user, draft, records)
                if not result["ok"]:
                    raise AppError(409, "比對未通過,整張單都沒有寫入", preview=result)
                if token != result["token"]:
                    raise AppError(409, "內容和預覽時不同,請重新預覽。沒有寫入任何資料")
                stamp = common.now()
                written = [{**r["row"], "record_id": uuid.uuid4().hex, "doc_id": draft_id, "申報狀態": "active",
                            "建檔人員": user.id, "建檔時戳": stamp, "異動人員": "", "異動時戳": "",
                            **approval(stamp)}
                           for r in result["rows"]]
                self.store.append_records(written)
            self._draft_path(draft_id).unlink(missing_ok=True)
            return {"message": f"已寫入 {len(written)} 筆", "count": len(written)}

    # ---- 查詢、修改、刪除 ----
    def search(self, user, text="", start="", end="", hide=(), accounts=(), limit=200):
        """start、end 是消費日期的範圍(包含當天),空白表示不限。hide 可含 deleted(已刪除)、readonly(僅供查詢)。
        accounts 是要顯示的申報帳別,空白表示不限。"""
        check_range(start, end)
        with self.lock:
            rows = [r for r in self.store.records() if r["申報狀態"] in ("active", "deleted")]
        active = [r for r in rows if r["申報狀態"] == "active"]
        sizes = Counter(r["doc_id"] for r in active if r["doc_id"])
        # 同一張單有任何一列不能修改,就不提供「套用到整張單」
        locked = {r["doc_id"] for r in active if not can_change(user, "mod", r)}
        rows = [r for r in rows if user.can("read", r["申報帳別"])]
        # 以下都不受日期和文字條件影響,按鈕才不會隨查詢結果變動
        dates = [r["日期"] for r in rows if valid_date(r["日期"])]  # 列表會顯示已刪除的列,所以也算在內
        latest = max((r["日期"] for r in rows if r["申報狀態"] == "active" and valid_date(r["日期"])), default="")
        if start or end:  # 日期填錯的列無法判斷,只在不限日期時顯示
            rows = [r for r in rows if valid_date(r["日期"]) and (start or r["日期"]) <= r["日期"] <= (end or r["日期"])]
        if "deleted" in hide:
            rows = [r for r in rows if r["申報狀態"] == "active"]
        if "readonly" in hide:  # 有效但不能修改也不能刪除的列;已刪除的列由上面的條件決定
            rows = [r for r in rows if r["申報狀態"] != "active" or can_change(user, "mod", r) or can_change(user, "del", r)]
        if accounts:
            rows = [r for r in rows if r["申報帳別"] in accounts]
        # 逐欄比對,避免相鄰欄位接在一起時誤中;空格隔開的詞必須全部符合
        for word in clean(text).split():
            rows = [r for r in rows if any(compact(word) in compact(r[c]) for c in SEARCH_FIELDS)]
        rows.sort(key=lambda r: (r["日期"], r["建檔時戳"]), reverse=True)
        codes = self._codes(rows[:limit])
        def shown(r):  # 已刪除的列只供查看
            live = r["申報狀態"] == "active"
            return {**r, "version": digest(r), **codes.get(r["record_id"], {"code": "", "month": ""}), "deleted": not live, "expired": live and expired(r),
                    "can_mod": live and can_change(user, "mod", r), "can_del": live and can_change(user, "del", r),
                    "siblings": max(sizes[r["doc_id"]] - 1, 0) if live and r["doc_id"] not in locked else 0}
        return {"total": len(rows), "deleted": sum(r["申報狀態"] == "deleted" for r in rows),
                "latest_month": latest[:7],
                "first_date": min(dates, default=""), "last_date": max(dates, default=""),
                "rows": [shown(r) for r in rows[:limit]]}

    def _conflicts(self, user, records, changes, record_id):
        """以全部變更完成後的樣子比對,才抓得到同一張單各列之間的重複。"""
        after = {r["record_id"]: r for r in records if r["申報狀態"] == "active"}
        after.update({new["record_id"]: new for _, new in changes})
        errors = []
        for _, new in changes:
            hit = next((r for r in after.values() if r["record_id"] != new["record_id"]
                        and key_of(r) == key_of(new)), None)
            if hit:
                name = "" if new["record_id"] == record_id else f"同一張單的「{new['品項或說明']}」"
                errors.append(name + _duplicate_message(hit, user))
        return errors

    def _plan(self, user, record_id, action, fields, version, whole):
        """回傳 ([(修改前, 修改後)], 預覽)。whole 表示單頭同時套用到同一張單的其他有效列。"""
        records = self.store.records()
        old = next((r for r in records if r["record_id"] == record_id), None)
        if not old or not user.can("read", old["申報帳別"]):  # 不透露範圍以外的列是否存在
            raise AppError(404, "找不到這一筆資料")
        needed = "del" if action == "delete" else "mod"
        if not has_right(user, needed, old):
            raise AppError(403, _account_error(needed, old["申報帳別"]) + ",也不是這一筆的申報者或建檔人員")
        if old["申報狀態"] != "active":
            raise AppError(409, "這一筆已經刪除,不能再修改或刪除")
        if expired(old):
            raise AppError(409, f"這一筆的消費日期已超過 {CHANGE_DAYS} 日,無法異動")
        if version != digest(old):
            raise AppError(409, "這一筆剛被別人改過,請重新整理後再操作。沒有做任何變更")
        errors, unknown, notices = [], None, []
        if action == "delete":
            new = {**old, "申報狀態": "deleted"}
            changes = [(old, new)]
        elif action == "update" and isinstance(fields, dict):
            header, errors, unknown = check_header(fields, self._dictionary())
            line, line_errors = check_line(fields)
            errors += line_errors
            # 能修改這一列就能換帳別,但只能換到自己有權新增的帳別
            target = line["申報帳別"]
            if target in ACCOUNTS and target != old["申報帳別"] and not user.can("add", target):
                errors.append(_account_error("add", target) + ",不能改成這個帳別")
            new = {**old, **header, **line}
            # doc_id 空白的列(例如手動加入的)不能視為同一張單
            siblings = [r for r in records if old["doc_id"] and r["doc_id"] == old["doc_id"]
                        and r["申報狀態"] == "active" and r["record_id"] != record_id]
            locked = any(not can_change(user, "mod", r) for r in siblings)
            if whole and locked:
                raise AppError(403, "同一張單有你不能修改的資料,不能整張單一起改。沒有做任何變更")
            pairs = [(old, new)] + ([(r, {**r, **header}) for r in siblings] if whole else [])
            changes = [(a, b) for a, b in pairs if any(a[f] != b[f] for f in BUSINESS)]
            lost = sum(not can_change(user, "mod", b) for _, b in changes)
            if lost and not errors:
                notices.append(f"這次修改後,你就不能再修改{'這一筆' if len(changes) == 1 else f'其中 {lost} 筆'}")
            if not errors:
                errors = self._conflicts(user, records, changes, record_id) if changes else ["沒有任何欄位被修改"]
            if siblings and not whole and any(new[f] != old[f] for f in HEADER_FIELDS):
                notices.append("你改了單頭欄位。同一張單還有你不能修改的資料,其他筆不會一起更改,請通知管理者"
                               if locked else f"你改了單頭欄位。同一張單的其他 {len(siblings)} 筆不會一起更改。"
                                              "要一起改,請返回並勾選同時套用")
        else:
            raise AppError(400, "作業只能是修改或刪除")
        shown = BUSINESS + ["申報狀態"]
        others = [{"number": a["項次"], "item": a["品項或說明"],
                   "fields": [{"name": f, "old": a[f], "new": b[f]} for f in HEADER_FIELDS if a[f] != b[f]]}
                  for a, b in changes if a["record_id"] != record_id]
        return changes, {
            "ok": not errors, "errors": errors, "unknown_store": unknown, "notice": "\n".join(notices),
            "fields": [{"name": f, "old": old[f], "new": new[f], "changed": old[f] != new[f]} for f in shown],
            "others": others, "count": len(changes),
            # 含每一列修改前的內容:預覽後任何一列被別人改過,都必須重新預覽
            "token": digest(action, [[digest(a), [b[f] for f in shown]] for a, b in changes])}

    def preview_change(self, user, record_id, action, fields, version, whole=False):
        with self.lock:
            return self._plan(user, record_id, action, fields, version, whole)[1]

    def commit_change(self, user, record_id, action, fields, version, token, whole=False):
        with self.lock:
            changes, preview = self._plan(user, record_id, action, fields, version, whole)
            if not preview["ok"]:
                raise AppError(409, "比對未通過,沒有做任何變更", preview=preview)
            if token != preview["token"]:
                raise AppError(409, "內容和預覽時不同,請重新預覽。沒有做任何變更")
            stamp = common.now()
            audit = {"異動人員": user.id, "異動時戳": stamp, **approval(stamp, user.id if action == "delete" else None)}
            changes = [(old, {**new, **audit}) for old, new in changes]
            verb = "修改" if action == "update" else "刪除"
            first = changes[0][1]
            message = f"已{verb} {first['日期']} {first['店名']}「{first['品項或說明']}」"
            if len(changes) > 1:
                message += f"等同一張單的 {len(changes)} 筆"
            return {"message": message + self._write(stamp, user, verb, changes)}

    def _settled(self):
        return {r["record_id"]: r for r in self.store.settlements()}

    def _codes(self, rows):
        """已核定的列各自的認列碼和月結年月 {record_id: {code, month}}。沒有已核定的列就不用多讀一個分頁。"""
        approved = {r["record_id"] for r in rows if r["核定狀態"] == "approved"}
        if not approved:
            return {}
        with self.lock:
            return {key: {"code": r["認列碼"], "month": r["月結年月"]} for key, r in self._settled().items() if key in approved}

    def _write(self, stamp, user, verb, changes, before=None, after=None):
        """寫入申報資料、結算資料和異動紀錄,回傳要附加在訊息後面的文字。

        before、after 是 {record_id: 結算資料}。沒有給 after 時,已認列過的資料只更新認列狀態。
        """
        if after is None:
            before = self._settled()
            after = {new["record_id"]: {**before[new["record_id"]], "認列狀態": new["核定狀態"]}
                     for _, new in changes if new["record_id"] in before}
        # 先寫結算資料:後面失敗時申報資料還沒變,再做一次同樣的作業就會補齊,不會多一筆
        if after:
            self.store.save_settlements(list(after.values()))
        try:
            self.store.replace_records([new for _, new in changes])
        except Exception as error:
            if after:
                raise StoreError(f"「結算資料」已更新,但「申報資料」沒有確認寫入,請重新整理後再{verb}一次") from error
            raise
        pack = lambda row, settled: json.dumps({**{c: row[c] for c in COLUMNS}, **({"結算資料": settled} if settled else {})}, ensure_ascii=False)
        # 資料已經寫入,所以紀錄失敗也不能當成整個作業失敗
        try:
            self.store.append_logs([[stamp, user.id, verb, old["record_id"], pack(old, before.get(old["record_id"])),
                                     pack(new, after.get(old["record_id"]))] for old, new in changes])
        except Exception:
            return "。但異動紀錄寫入失敗,請通知管理者"
        return ""
