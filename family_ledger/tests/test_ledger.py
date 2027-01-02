import http.client
import json
import logging
import tempfile
import threading
import time
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from ledger.users.auth import MAX_PUBLIC_FAILURES, Auth
from ledger.config import Config, load_config
from ledger.rules.parse_speech import CLAIMANT_SPOKEN, number, parse_header, parse_lines
from ledger.rules.validate_fields import ACCOUNTS, APPROVAL_FIELDS, CHANGE_DAYS, CLAIMANTS, COLUMNS, COMMON_ITEMS, PINNED_STORES, check_header, check_line, store_name_error
from ledger.records.process_records import AppError, Ledger
from ledger.storage.access_sheets import LOG,MAIN, GoogleStore, LocalStore, StoreError
from ledger.users.verify_users import (ALL, USER_COLUMNS, Directory, User, csv_source, google_source, hash_password, open_users, parse_users,
                                       verify_password)
from ledger.web.web import make_app, make_server

HEADER = {"store": "7-11", "receipt": "0372", "date": "2026-12-26", "claimant": "brown"}
LINE = {"item": "牛奶", "qty": "2", "unit": "瓶", "discount": "", "amount": "180", "account": "A"}
STORES = {"小七": "小七", "7-11": "小七"}
PWD = hash_password("correct-horse")
logging.getLogger("ledger").disabled = True  # 測試會故意製造錯誤


def setUpModule():  # 固定今天的日期,測試結果才不會隨時間改變
    clock = mock.patch("ledger.records.process_records.now", return_value="2026-12-27 12:00:00")
    clock.start()
    unittest.addModuleCleanup(clock.stop)


def full(name):
    return User(name, "", ALL, ALL, ALL, ALL)


def limited(name, read, add, mod=None, delete=None):
    """mod、delete 沒寫時和 add 相同。"""
    scopes = [read, add, add if mod is None else mod, add if delete is None else delete]
    return User(name, "", *map(frozenset, scopes))


def person(login_id="tester", **kw):
    row = {"id": login_id, "pwd": PWD, "status": "active"}
    for action in ("read", "add", "mod", "del"):
        row |= {action: "Y", action + "_scope": "ABCDE"}
    row |= kw
    return [row.get(c, "") for c in USER_COLUMNS]


class FakeSheet:
    """模仿 gspread 的分頁,只提供系統用到的方法。"""
    def __init__(self, title, rows=()):
        self.title, self.rows = title, [list(r) for r in rows]

    def get_all_values(self, value_render_option=None):
        return [list(r) for r in self.rows]

    def append_rows(self, rows, value_input_option, insert_data_option, table_range):
        assert value_input_option == "RAW"
        self.rows += [list(r) for r in rows]

    def update(self, values, range_name, value_input_option):
        assert value_input_option == "RAW"
        start = int(range_name[1:]) - 1
        for row, v in enumerate(values, start):  # 只覆寫有給的欄位,和 Google 相同
            self.rows += [[] for _ in range(row + 1 - len(self.rows))]
            self.rows[row][:len(v)] = v

    def batch_update(self, data, value_input_option):
        for part in data:
            self.update(part["values"], part["range"], value_input_option)


class FakeBook:
    def __init__(self):
        self.sheets = []

    def worksheets(self): return self.sheets

    def worksheet(self, title): return next(s for s in self.sheets if s.title == title)

    def add_worksheet(self, title, rows, cols):
        self.sheets.append(FakeSheet(title))
        return self.sheets[-1]


class RulesTest(unittest.TestCase):
    def test_receipt_numbers(self):
        number = lambda **kw: check_header({**HEADER, **kw}, STORES)[0]["申報號碼"]
        self.assertEqual(number(), "Y0372")
        self.assertEqual(number(receipt="ab12"), "YAB12")
        self.assertEqual(number(receipt="", date="2026-01-05"), "N0105")  # 用消費日期,不是今天

    def test_store_name_length(self):
        self.assertEqual([store_name_error("店" * n) is None for n in (1, 2, 10, 11)], [False, True, True, False])
        self.assertEqual(check_header({**HEADER, "store": "店"}, {"店": "小七"})[1:], (["店名至少要輸入 2 個字"], None))
        name = "一二三四五六七八九十"
        self.assertEqual(check_header({**HEADER, "store": name}, {name: name})[1:], ([], None))

    def test_header_errors(self):
        for bad in ({"receipt": "372"}, {"date": "2026-02-30"}, {"date": "2026/12/26"},
                    {"claimant": "bob"}, {"store": ""}, {"store": "沒看過的店"}):
            self.assertTrue(check_header({**HEADER, **bad}, STORES)[1], bad)
        self.assertEqual(check_header(HEADER, STORES)[1], [])

    def test_line_rules(self):
        row, errors = check_line({"item": " 鮮 奶 ", "qty": "2", "amount": "1,180", "account": "A"})
        self.assertEqual((errors, row["計價單位"], row["折價"], row["金額"]), ([], "件", 0, 1180))
        self.assertEqual(check_line({**LINE, "unit": "其他"})[1], [])
        self.assertEqual(list(COMMON_ITEMS), ACCOUNTS + ["不分帳別"])
        for name in PINNED_STORES:
            self.assertIsNone(store_name_error(name), name)
        for name in (n for names in COMMON_ITEMS.values() for n in names):  # 選了就能直接使用,內容不會被改掉
            row, errors = check_line({**LINE, "item": name})
            self.assertEqual((row["品項或說明"], errors), (name, []))
        for bad in ({"discount": "-1"}, {"discount": "1.5"}, {"qty": "0"}, {"amount": ""},
                    {"unit": "箱"}, {"account": "F"}, {"item": " "}):
            self.assertTrue(check_line({**LINE, **bad})[1], bad)


class LedgerTests:
    """同一組流程測試,分別對本機模擬和 Google 介面各跑一次。"""
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.store = self.make_store()
        self.ledger = Ledger(self.store, self.dir / "drafts")

    def save(self, header=None, lines=None, user="tester"):
        return self.ledger.save_draft(full(user), {"header": {**HEADER, **(header or {})}, "lines": lines or [LINE]})["id"]

    def add(self, *args, user="tester", **kw):
        draft = self.save(*args, user=user, **kw)
        preview = self.ledger.preview_draft(full(user), draft)
        return self.ledger.commit_draft(full(user), draft, preview["token"])

    def fails(self, status, call, *args):
        with self.assertRaises(AppError) as caught:
            call(*args)
        self.assertEqual(caught.exception.status, status, caught.exception.message)
        return caught.exception

    def change(self, row, action, fields=None, user="editor", whole=False):
        args = (row["record_id"], action, fields or {}, row["version"])
        return self.ledger.commit_change(full(user), *args, self.ledger.preview_change(full("editor"), *args, whole)["token"], whole)

    def fields(self, **kw):
        return {**HEADER, **LINE, **kw}

    def test_every_row_is_complete(self):
        self.add(lines=[LINE, {**LINE, "item": "麵包"}])
        rows = self.store.records()
        self.assertEqual([r["項次"] for r in rows], [1, 2])
        for r in rows:
            self.assertEqual((r["店名"], r["申報號碼"], r["日期"], r["申報者"]), ("小七", "Y0372", "2026-12-26", "brown"))
            self.assertEqual((r["申報狀態"], r["建檔人員"], r["異動人員"], r["異動時戳"]), ("active", "tester", "", ""))
            self.assertTrue(r["建檔時戳"])
        self.assertEqual(rows[0]["doc_id"], rows[1]["doc_id"])
        self.assertEqual(self.ledger.drafts(full("tester")), [])

    def test_one_duplicate_rejects_whole_receipt(self):
        self.add()
        draft = self.save(lines=[{**LINE, "item": "麵包"}, {**LINE, "item": "牛 奶"}])
        preview = self.ledger.preview_draft(full("tester"), draft)
        self.assertEqual([bool(r["errors"]) for r in preview["rows"]], [False, True])
        self.assertIn("重複登錄", preview["rows"][1]["errors"][0])
        self.fails(409, self.ledger.commit_draft, full("tester"), draft, preview["token"])
        self.assertEqual(len(self.store.records()), 1)
        self.assertEqual(len(self.ledger.drafts(full("tester"))), 1)

    def test_duplicate_inside_receipt(self):
        preview = self.ledger.preview_draft(full("tester"), self.save(lines=[LINE, LINE]))
        self.assertIn("第 1 筆", preview["rows"][1]["errors"][0])

    def test_data_added_after_preview_is_caught(self):
        draft = self.save()
        token = self.ledger.preview_draft(full("tester"), draft)["token"]
        self.add(user="other")
        self.fails(409, self.ledger.commit_draft, full("tester"), draft, token)
        self.assertEqual(len(self.store.records()), 1)

    def test_simultaneous_commits_write_once(self):
        jobs = []
        for user in ("u1", "u2", "u3", "u4"):
            draft = self.save(user=user)
            jobs.append((full(user), draft, self.ledger.preview_draft(full(user), draft)["token"]))
        results = []
        def run(job):
            try:
                results.append(self.ledger.commit_draft(*job)["count"])
            except AppError as error:
                results.append(error.status)
        threads = [threading.Thread(target=run, args=(j,)) for j in jobs]
        [t.start() for t in threads]; [t.join() for t in threads]
        self.assertEqual(sorted(results), [1, 409, 409, 409])
        self.assertEqual(len(self.store.records()), 1)

    def test_retry_after_lost_response(self):
        draft = self.save()
        token = self.ledger.preview_draft(full("tester"), draft)["token"]
        real = self.store.append_records
        def write_then_fail(rows):
            real(rows)
            raise ConnectionError
        self.store.append_records = write_then_fail
        with self.assertRaises(ConnectionError):
            self.ledger.commit_draft(full("tester"), draft, token)
        self.store.append_records = real
        self.assertEqual(self.ledger.commit_draft(full("tester"), draft, token)["count"], 1)
        self.assertEqual(len(self.store.records()), 1)

    def test_changed_draft_needs_new_preview(self):
        draft = self.save()
        token = self.ledger.preview_draft(full("tester"), draft)["token"]
        self.ledger.save_draft(full("tester"), {"id": draft, "header": HEADER, "lines": [{**LINE, "amount": "999"}]})
        self.fails(409, self.ledger.commit_draft, full("tester"), draft, token)
        self.assertEqual(self.store.records(), [])

    def test_drafts_are_private(self):
        draft = self.save()
        self.fails(404, self.ledger.preview_draft, full("other"), draft)
        self.fails(404, self.ledger.preview_draft, full("tester"), "../users")

    def test_listing_drafts_while_another_user_discards(self):
        mine, other = self.save(), self.save(user="other")
        discard = threading.Thread(target=self.ledger.discard_draft, args=(full("other"), other))
        real = Path.glob
        def glob_then_discard(path, pattern):  # 找到檔案之後、讀取之前,別人剛好捨棄草稿
            found = list(real(path, pattern))
            discard.start()
            discard.join(0.2)
            return found
        with mock.patch.object(Path, "glob", glob_then_discard):
            drafts = self.ledger.drafts(full("tester"))
        discard.join()
        self.assertEqual([d["id"] for d in drafts], [mine])
        self.assertEqual(self.ledger.drafts(full("other")), [])

    def test_update_one_row(self):
        self.add(lines=[LINE, {**LINE, "item": "麵包"}])
        target = next(r for r in self.ledger.search(full("tester"), "牛奶")["rows"])
        self.change(target, "update", self.fields(amount="200"))
        rows = {r["品項或說明"]: r for r in self.store.records()}
        self.assertEqual((rows["牛奶"]["金額"], rows["牛奶"]["異動人員"], rows["牛奶"]["建檔人員"]), (200, "editor", "tester"))
        self.assertTrue(rows["牛奶"]["異動時戳"])
        self.assertEqual((rows["麵包"]["金額"], rows["麵包"]["異動人員"]), (180, ""))
        log = self.store._table(LOG)
        self.assertEqual(json.loads(log[0]["修改前"])["金額"], 180)
        self.assertEqual(json.loads(log[0]["修改後"])["金額"], 200)

    def test_update_checks(self):
        self.add(lines=[LINE, {**LINE, "item": "麵包"}])
        milk = self.ledger.search(full("tester"), "牛奶")["rows"][0]
        preview = lambda **kw: self.ledger.preview_change(full("editor"), milk["record_id"], "update", self.fields(**kw), milk["version"])
        self.assertIn("重複登錄", preview(item="麵包")["errors"][0])
        self.assertIn("沒有任何欄位", preview()["errors"][0])
        self.assertIn("其他 1 筆", preview(receipt="")["notice"])
        self.assertEqual(preview(amount="1")["notice"], "")

    def receipt(self):
        """一張三列的單,外加另一張不相關的單。回傳牛奶那一列。"""
        self.add(lines=[LINE, {**LINE, "item": "麵包"}, {**LINE, "item": "雞蛋"}])
        self.add({"receipt": "9999"}, [{**LINE, "item": "鹽"}])
        return self.ledger.search(full("tester"), "牛奶")["rows"][0]

    def test_header_applied_to_whole_receipt(self):
        milk = self.receipt()
        self.assertEqual(milk["siblings"], 2)
        fields = self.fields(receipt="1234", claimant="dina", amount="200")
        preview = self.ledger.preview_change(full("editor"), milk["record_id"], "update", fields, milk["version"], True)
        self.assertEqual((preview["ok"], preview["count"], preview["notice"]), (True, 3, ""))
        self.assertEqual([o["item"] for o in preview["others"]], ["麵包", "雞蛋"])
        self.assertEqual([f["name"] for f in preview["others"][0]["fields"]], ["申報號碼", "申報者"])
        self.assertIn("3 筆", self.change(milk, "update", fields, whole=True)["message"])
        rows = {r["品項或說明"]: r for r in self.store.records()}
        for item, amount in (("牛奶", 200), ("麵包", 180), ("雞蛋", 180)):  # 單身欄位只改自己這一列
            r = rows[item]
            self.assertEqual((r["申報號碼"], r["申報者"], r["金額"], r["異動人員"]), ("Y1234", "dina", amount, "editor"))
        self.assertEqual((rows["鹽"]["申報號碼"], rows["鹽"]["異動人員"]), ("Y9999", ""))
        self.assertEqual(len(self.store._table(LOG)), 3)

    def test_whole_receipt_is_all_or_nothing(self):
        milk = self.receipt()
        self.add({"receipt": "1234"}, [{**LINE, "item": "雞蛋"}])
        before = self.store.records()
        args = (milk["record_id"], "update", self.fields(receipt="1234"), milk["version"])
        preview = self.ledger.preview_change(full("editor"), *args, True)
        self.assertEqual(len(preview["errors"]), 1)
        self.assertIn("同一張單的「雞蛋」重複登錄", preview["errors"][0])
        self.fails(409, self.ledger.commit_change, full("editor"), *args, preview["token"], True)
        self.assertEqual(self.store.records(), before)
        self.assertTrue(self.ledger.preview_change(full("editor"), *args)["ok"])  # 只改這一列則沒有衝突

    def test_whole_receipt_rejects_sibling_changed_after_preview(self):
        milk = self.receipt()
        args = (milk["record_id"], "update", self.fields(receipt="1234"), milk["version"])
        token = self.ledger.preview_change(full("editor"), *args, True)["token"]
        self.change(self.ledger.search(full("tester"), "麵包")["rows"][0], "update", self.fields(item="麵包", amount="50"))
        self.fails(409, self.ledger.commit_change, full("editor"), *args, token, True)
        self.assertEqual({r["申報號碼"] for r in self.store.records()}, {"Y0372", "Y9999"})

    def test_whole_receipt_repairs_split_header(self):
        milk = self.receipt()
        self.change(milk, "update", self.fields(receipt="1234"))
        self.change(self.ledger.search(full("tester"), "雞蛋")["rows"][0], "delete")
        milk = self.ledger.search(full("tester"), "牛奶")["rows"][0]
        self.assertEqual(milk["siblings"], 1)
        self.change(milk, "update", self.fields(receipt="1234"), user="fixer", whole=True)  # 自己沒變,只補其他列
        rows = {r["品項或說明"]: (r["申報號碼"], r["異動人員"]) for r in self.store.records()}
        self.assertEqual(rows, {"牛奶": ("Y1234", "editor"), "麵包": ("Y1234", "fixer"),
                                "雞蛋": ("Y0372", "editor"), "鹽": ("Y9999", "")})  # 已刪除的列不動

    def test_blank_doc_id_is_not_a_receipt(self):
        milk = self.receipt()
        self.store.replace_records([{**r, "doc_id": ""} for r in self.store.records()])
        milk = self.ledger.search(full("tester"), "牛奶")["rows"][0]
        self.assertEqual(milk["siblings"], 0)
        self.change(milk, "update", self.fields(receipt="1234"), whole=True)
        self.assertEqual([r["申報號碼"] for r in self.store.records()], ["Y1234", "Y0372", "Y0372", "Y9999"])

    def test_stale_version_rejected(self):
        self.add()
        row = self.ledger.search(full("tester"))["rows"][0]
        self.change(row, "update", self.fields(amount="200"))
        self.fails(409, self.ledger.preview_change, full("editor"), row["record_id"], "delete", {}, row["version"])

    def test_soft_delete(self):
        self.add()
        row = self.ledger.search(full("tester"))["rows"][0]
        self.change(row, "delete")
        saved = self.store.records()[0]
        self.assertEqual((saved["申報狀態"], saved["異動人員"], saved["金額"]), ("deleted", "editor", 180))
        found = self.ledger.search(full("tester"))
        self.assertEqual((found["total"], found["deleted"]), (1, 1))  # 仍然看得到,但不能再操作
        self.assertEqual([found["rows"][0][k] for k in ("deleted", "can_mod", "can_del", "siblings")], [True, False, False, 0])
        self.assertEqual(self.ledger.search(limited("bc", "BC", "BC"))["total"], 0)  # 查詢範圍仍然有效
        self.fails(409, self.ledger.preview_change, full("editor"), row["record_id"], "delete", {}, row["version"])
        self.add()  # 刪除後可以重新登錄
        self.assertEqual([r["申報狀態"] for r in self.store.records()], ["deleted", "active"])

    def test_approval_fields(self):
        approval = lambda: [[r[c] for c in APPROVAL_FIELDS] for r in self.store.records()]
        at = lambda stamp: mock.patch("ledger.records.process_records.now", return_value=stamp)
        row = lambda: next(r for r in self.ledger.search(full("tester"))["rows"] if r["項次"] == 1)
        with at("2026-12-27 08:00:00"):
            self.add(lines=[LINE, {**LINE, "item": "麵包"}])
        self.assertEqual(approval(), [["pending", "pending", "2026-12-27 08:00:00"]] * 2)
        approved = {**self.store.records()[0], **dict(zip(APPROVAL_FIELDS, ["approved", "brown", "2026-12-27 08:30:00"]))}
        self.store.replace_records([approved])
        with at("2026-12-27 09:00:00"):  # 只改一筆,同一張單的另一筆不變;已核定的要重新核定
            self.change(row(), "update", self.fields(amount="200"))
        self.assertEqual(approval(), [["pending", "pending", "2026-12-27 09:00:00"], ["pending", "pending", "2026-12-27 08:00:00"]])
        with at("2026-12-27 10:00:00"):  # 整張單一起改
            self.change(row(), "update", self.fields(amount="200", receipt="0999"), whole=True)
        self.assertEqual(approval(), [["pending", "pending", "2026-12-27 10:00:00"]] * 2)
        with at("2026-12-27 11:00:00"):
            self.change(row(), "delete")
        self.assertEqual(approval(), [["deleted", "editor", "2026-12-27 11:00:00"], ["pending", "pending", "2026-12-27 10:00:00"]])
        self.assertEqual([r["異動時戳"] for r in self.store.records()], ["2026-12-27 11:00:00", "2026-12-27 10:00:00"])

    def test_date_range(self):
        for n, day in enumerate(("2026-11-26", "2026-11-27", "2026-12-26", "2027-01-01")):
            self.add({"receipt": f"000{n}", "date": day})
        days = lambda **kw: [r["日期"] for r in self.ledger.search(full("tester"), **kw)["rows"]]
        self.assertEqual(days(start="2026-11-27", end="2026-12-26"), ["2026-12-26", "2026-11-27"])  # 含頭尾
        self.assertEqual(days(start="2026-12-26"), ["2027-01-01", "2026-12-26"])
        self.assertEqual(days(end="2026-11-26"), ["2026-11-26"])
        self.assertEqual(len(days()), 4)
        self.assertEqual(days(text="0002", start="2026-01-01"), ["2026-12-26"])  # 可和文字搜尋併用
        self.assertEqual(days(text="小七 0003"), ["2027-01-01"])
        self.assertEqual(days(text="小七 0009"), [])
        # 最大年月不受查詢條件影響,但受查詢範圍影響;已刪除的不算
        self.assertEqual(self.ledger.search(full("tester"), "0000", end="2026-11-26")["latest_month"], "2027-01")
        self.assertEqual(self.ledger.search(limited("b", "B", "B"))["latest_month"], "")
        self.change(self.ledger.search(full("tester"), "0003")["rows"][0], "delete")
        self.assertEqual(self.ledger.search(full("tester"))["latest_month"], "2026-12")
        found = self.ledger.search(full("tester"), "0001", start="2026-11-27")  # 起訖含已刪除的列
        self.assertEqual((found["first_date"], found["last_date"]), ("2026-11-26", "2027-01-01"))
        self.assertEqual(self.ledger.search(limited("b", "B", "B"))["first_date"], "")
        for kw in ({"start": "2026-02-30"}, {"end": "abc"}, {"start": "2026-12-02", "end": "2026-12-01"}):
            with self.assertRaises(AppError) as caught:
                days(**kw)
            self.assertEqual(caught.exception.status, 400)

    def test_search_fields(self):
        self.add({"store": "全聯", "receipt": "0372"}, [{**LINE, "item": "鮮奶", "amount": "777"}])
        count = lambda text: self.ledger.search(full("tester"), text)["total"]
        for text in ("全聯", "0372", "y0372", "鮮奶", "全聯 鮮奶"):
            self.assertEqual(count(text), 1, text)
        for text in ("2026-12", HEADER["claimant"], "瓶", "777", "tester", "全聯 777"):  # 其他欄位不比對
            self.assertEqual(count(text), 0, text)

    def test_hide_states(self):
        lines = [{**LINE, "item": name, "account": account} for name, account in (("可改", "B"), ("唯讀", "A"), ("刪掉", "A"))]
        self.add(lines=lines)
        self.change(self.ledger.search(full("tester"), "刪掉")["rows"][0], "delete")
        user = User("someone", "", frozenset("ABCDE"), frozenset(), frozenset("B"), frozenset())
        names = lambda *hide: sorted(r["品項或說明"] for r in self.ledger.search(user, hide=hide)["rows"])
        self.assertEqual(names(), sorted(["可改", "唯讀", "刪掉"]))
        self.assertEqual(names("deleted"), sorted(["可改", "唯讀"]))
        self.assertEqual(names("readonly"), sorted(["可改", "刪掉"]))
        self.assertEqual(names("deleted", "readonly"), ["可改"])
        found = self.ledger.search(user, hide=("deleted",))
        self.assertEqual((found["total"], found["deleted"]), (2, 0))

    def test_reason_text_matches_rule(self):  # 網頁說明的天數必須和規則相同
        page = (Path(__file__).parents[1] / "ledger/web/static/index.html").read_text(encoding="utf-8")
        self.assertIn(f"消費日期已超過 {CHANGE_DAYS} 日", page)

    def test_new_receipt_warns_when_expired(self):
        user = full("tester")
        previews = [self.ledger.preview_draft(user, self.save({"date": day})) for day in ("2026-11-11", "2026-11-12", "2026-02-30")]
        self.assertEqual([(p["ok"], bool(p["notice"])) for p in previews], [(True, True), (True, False), (False, False)])

    def test_expired_rows(self):
        user = full("tester")
        for n, day in enumerate(("2026-11-11", "2026-11-12", "2026-12-26")):  # 46、45、1 日前
            self.add({"receipt": f"000{n}", "date": day})
        rows = {r["日期"]: r for r in self.ledger.search(user)["rows"]}
        self.assertEqual({d: (r["expired"], r["can_mod"], r["can_del"]) for d, r in rows.items()},
                         {"2026-11-11": (True, False, False), "2026-11-12": (False, True, True), "2026-12-26": (False, True, True)})
        old = rows["2026-11-11"]
        for action, fields in (("delete", {}), ("update", {**HEADER, **LINE})):  # 直接呼叫也不行
            with self.assertRaises(AppError) as caught:
                self.ledger.preview_change(user, old["record_id"], action, fields, old["version"])
            self.assertEqual(caught.exception.status, 409)
            self.assertIn("45 日", caught.exception.message)
        self.assertEqual(self.ledger.search(user, hide=("readonly",))["total"], 2)
        # 日期改到 45 日以前是允許的,但會先提醒之後不能再改
        recent = rows["2026-12-26"]
        moved = self.ledger.preview_change(user, recent["record_id"], "update", {**HEADER, **LINE, "date": "2026-11-01"}, recent["version"])
        self.assertTrue(moved["ok"])
        self.assertIn("不能再修改", moved["notice"])

    def test_pick_accounts(self):
        self.add(lines=[{**LINE, "item": "品項" + a, "account": a} for a in "ABC"])
        names = lambda user, *accounts: sorted(r["申報帳別"] for r in self.ledger.search(user, accounts=accounts)["rows"])
        self.assertEqual(names(full("tester")), ["A", "B", "C"])
        self.assertEqual(names(full("tester"), "A"), ["A"])
        self.assertEqual(names(full("tester"), "A", "C"), ["A", "C"])
        self.assertEqual(names(limited("bc", "BC", "BC"), "A", "B"), ["B"])  # 選了也不能超出查詢範圍

    def test_top_stores(self):
        names = ["甲店", "乙店", "丙店", "丁店", "戊店", "己店", "庚店", "辛店", "壬店"]
        for n, name in enumerate(names):
            self.ledger.add_alias(full("tester"), name, name)
            self.add({"store": name, "receipt": "", "date": f"2026-12-{10 + n}"})
        self.add({"store": "甲店", "receipt": "0001"}, [{**LINE, "account": "B"}])
        self.add({"store": "乙店", "receipt": "0002"}, [{**LINE, "item": f"品項{i}"} for i in range(5)])
        # 甲、乙各兩張單,多列不加權;其餘依最近日期,固定店名永遠在前,後面最多 5 個
        self.assertEqual(self.ledger.top_stores(full("tester")),
                         PINNED_STORES + ["甲店", "乙店", "壬店", "辛店", "庚店"])
        self.assertEqual(self.ledger.top_stores(limited("b", "B", "B")), PINNED_STORES + ["甲店"])
        for row in self.ledger.search(full("tester"), "庚店")["rows"]:
            self.change(row, "delete")
        self.assertNotIn("庚店", self.ledger.top_stores(full("tester")))
        self.add({"store": "金喜美", "receipt": "0003"})  # 不用先建字典,也不會重複列出
        self.assertEqual(self.ledger.top_stores(full("tester")).count("金喜美"), 1)

    def test_dictionary_learns(self):
        draft = self.save({"store": "全家便利商店"})
        self.assertEqual(self.ledger.preview_draft(full("tester"), draft)["unknown_store"], "全家便利商店")
        self.ledger.add_alias(full("tester"), "全家便利商店", "全家")
        preview = self.ledger.preview_draft(full("tester"), draft)
        self.assertEqual((preview["ok"], preview["rows"][0]["row"]["店名"]), (True, "全家"))
        self.fails(409, self.ledger.add_alias, full("tester"), "全家便利商店", "小七")
        self.fails(409, self.ledger.add_alias, full("tester"), "某店", "統一超商")
        self.fails(400, self.ledger.add_alias, full("tester"), "某店", "這是超過十個字的長店名")


    def mixed(self):
        """同一張單跨兩個帳別:牛奶 A、麵包 B。"""
        self.add(lines=[LINE, {**LINE, "item": "麵包", "account": "B"}])
        return {r["品項或說明"]: r for r in self.ledger.search(full("tester"))["rows"]}

    def test_read_scope_hides_rows(self):
        rows, bc = self.mixed(), limited("bc", "BC", "BC")
        found = self.ledger.search(bc)
        self.assertEqual((found["total"], [r["品項或說明"] for r in found["rows"]]), (1, ["麵包"]))
        self.assertEqual(self.ledger.search(bc, "牛奶")["total"], 0)
        self.assertEqual(self.ledger.search(limited("none", "", ""))["total"], 0)
        milk = rows["牛奶"]
        for action in ("update", "delete"):  # 知道 record_id 也不能操作,而且不透露是否存在
            self.fails(404, self.ledger.preview_change, bc, milk["record_id"], action, self.fields(), milk["version"])

    def test_add_scope_on_new_receipt(self):
        bc = limited("tester", "BC", "BC")
        draft = self.save(lines=[{**LINE, "account": "B"}, {**LINE, "item": "麵包"}])
        preview = self.ledger.preview_draft(bc, draft)
        self.assertEqual([bool(r["errors"]) for r in preview["rows"]], [False, True])
        self.assertIn("帳別 A", preview["rows"][1]["errors"][0])
        self.fails(409, self.ledger.commit_draft, bc, draft, preview["token"])
        self.assertEqual(self.store.records(), [])

    def test_scope_lost_after_preview(self):
        draft = self.save()
        token = self.ledger.preview_draft(full("tester"), draft)["token"]
        self.fails(409, self.ledger.commit_draft, limited("tester", "BC", "BC"), draft, token)
        self.assertEqual(self.store.records(), [])

    def test_read_only_user(self):
        bread = self.mixed()["麵包"]
        viewer = limited("viewer", "ABCDE", "")
        self.assertEqual([(r["can_mod"], r["can_del"]) for r in self.ledger.search(viewer)["rows"]], [(False, False)] * 2)
        self.fails(403, self.ledger.preview_change, viewer, bread["record_id"], "delete", {}, bread["version"])
        self.fails(403, self.ledger.commit_change, viewer, bread["record_id"], "delete", {}, bread["version"], "")
        self.fails(403, self.ledger.save_draft, viewer, {"header": HEADER, "lines": [LINE]})
        self.fails(403, self.ledger.add_alias, viewer, "某店", "某店")

    def test_add_mod_del_are_separate(self):
        user = limited("roger", "ABCDE", "ABCDE", "BC", "C")
        draft = self.save(lines=[LINE, {**LINE, "item": "麵包", "account": "B"}, {**LINE, "item": "鹽", "account": "C"}],
                          user="tester")
        self.ledger.commit_draft(full("tester"), draft, self.ledger.preview_draft(full("tester"), draft)["token"])
        rows = {r["申報帳別"]: r for r in self.ledger.search(user)["rows"]}
        self.assertEqual({a: (r["can_mod"], r["can_del"]) for a, r in rows.items()},
                         {"A": (False, False), "B": (True, False), "C": (True, True)})
        def attempt(account, action):
            r = rows[account]
            fields = self.fields(item=r["品項或說明"], account=account, amount="999")
            return self.ledger.preview_change(user, r["record_id"], action, fields, r["version"])
        self.assertIn("修改權限", self.fails(403, attempt, "A", "update").message)
        self.assertIn("刪除權限", self.fails(403, attempt, "A", "delete").message)
        self.assertIn("刪除權限", self.fails(403, attempt, "B", "delete").message)
        for account, action in (("B", "update"), ("C", "update"), ("C", "delete")):
            self.assertTrue(attempt(account, action)["ok"], (account, action))

    def test_move_row_to_addable_account(self):
        bread, user = self.mixed()["麵包"], limited("roger", "ABCDE", "ABCDE", "BC", "BC")
        args = (bread["record_id"], "update", self.fields(item="麵包", account="A"), bread["version"])
        preview = self.ledger.preview_change(user, *args)
        self.assertTrue(preview["ok"])
        self.assertIn("你就不能再修改這一筆", preview["notice"])
        self.ledger.commit_change(user, *args, preview["token"])
        moved = self.ledger.search(user, "麵包")["rows"][0]
        self.assertEqual((moved["申報帳別"], moved["can_mod"], moved["異動人員"]), ("A", False, "roger"))
        self.fails(403, self.ledger.preview_change, user, moved["record_id"], "update", self.fields(), moved["version"])

    def test_modify_without_add_keeps_account(self):
        bread, user = self.mixed()["麵包"], limited("fixer", "ABCDE", "", "BC", "")
        preview = lambda **kw: self.ledger.preview_change(user, bread["record_id"], "update",
                                                          self.fields(item="麵包", **kw), bread["version"])
        self.assertTrue(preview(account="B", amount="1")["ok"])
        self.assertIn("不能改成這個帳別", preview(account="C")["errors"][0])

    def test_add_only_user(self):
        user = limited("brown", "ABCDE", "ABCDE", "", "")
        self.assertEqual(self.add(user="brown")["count"], 1)
        row = self.ledger.search(user)["rows"][0]
        self.assertEqual((row["can_mod"], row["can_del"]), (True, True))  # 自己的列可以改和刪
        self.change(row, "delete")

    def test_claimant_and_creator_can_delete(self):
        self.add(user="dina")  # 申報者 brown、建檔人員 dina、帳別 A
        row = self.ledger.search(full("tester"))["rows"][0]
        args = (row["record_id"], "delete", {}, row["version"])
        other = limited("roger", "ABCDE", "ABCDE", "BC", "BC")
        self.assertFalse(self.ledger.search(other)["rows"][0]["can_del"])
        self.assertIn("也不是這一筆的申報者或建檔人員", self.fails(403, self.ledger.preview_change, other, *args).message)
        self.fails(403, self.ledger.commit_change, other, *args, "")
        self.fails(404, self.ledger.preview_change, limited("brown", "BC", "BC"), *args)  # 查不到就不能刪
        for name in ("brown", "dina"):
            user = limited(name, "ABCDE", "ABCDE", "", "")
            self.assertTrue(self.ledger.search(user)["rows"][0]["can_del"])
            token = self.ledger.preview_change(user, *args)["token"]
        self.ledger.commit_change(user, *args, token)
        saved = self.store.records()[0]
        self.assertEqual((saved["申報狀態"], saved["異動人員"]), ("deleted", "dina"))

    def test_claimant_and_creator_can_modify(self):
        self.add(user="dina")  # 申報者 brown、建檔人員 dina、帳別 A
        for name in ("brown", "dina", "Dina"):
            user = limited(name, "ABCDE", "ABCDE", "", "")
            row = self.ledger.search(user)["rows"][0]
            self.assertTrue(row["can_mod"], name)
            args = (row["record_id"], "update", self.fields(amount=str(row["金額"] + 1)), row["version"])
            preview = self.ledger.preview_change(user, *args)
            self.assertEqual((preview["ok"], preview["notice"]), (True, ""))
            self.ledger.commit_change(user, *args, preview["token"])
            self.assertEqual(self.store.records()[0]["異動人員"], name)
        row = self.ledger.search(full("tester"))["rows"][0]
        for user in (limited("roger", "ABCDE", "ABCDE", "BC", "BC"), limited("brow", "ABCDE", "", "", "")):
            self.assertFalse(self.ledger.search(user)["rows"][0]["can_mod"])
            error = self.fails(403, self.ledger.preview_change, user, row["record_id"], "update", self.fields(), row["version"])
            self.assertIn("也不是這一筆的申報者或建檔人員", error.message)
        # 查不到的帳別,本人也不能改
        self.fails(404, self.ledger.preview_change, limited("brown", "BC", "BC"), row["record_id"], "update",
                   self.fields(), row["version"])

    def test_warns_when_giving_up_own_row(self):
        self.add(user="tester")
        brown = limited("brown", "ABCDE", "ABCDE", "", "")
        row = self.ledger.search(brown)["rows"][0]
        args = (brown, row["record_id"], "update", self.fields(claimant="dina"), row["version"])
        self.assertIn("你就不能再修改這一筆", self.ledger.preview_change(*args)["notice"])

    def test_whole_receipt_for_claimant(self):
        self.mixed()
        brown = limited("brown", "ABCDE", "ABCDE", "", "")
        row = self.ledger.search(brown, "麵包")["rows"][0]
        self.assertEqual(row["siblings"], 1)
        args = (brown, row["record_id"], "update", self.fields(item="麵包", account="B", receipt="1234"), row["version"])
        self.ledger.commit_change(*args, self.ledger.preview_change(*args, True)["token"], True)
        self.assertEqual({r["申報號碼"] for r in self.store.records()}, {"Y1234"})

    def test_cannot_move_row_outside_add_scope(self):
        bread, bc = self.mixed()["麵包"], limited("bc", "ABC", "BC")
        args = (bc, bread["record_id"], "update", self.fields(item="麵包", account="A"), bread["version"])
        preview = self.ledger.preview_change(*args)
        self.assertIn("帳別 A", preview["errors"][0])
        self.fails(409, self.ledger.commit_change, *args, preview["token"])
        self.assertEqual({r["申報帳別"] for r in self.store.records()}, {"A", "B"})

    def test_whole_receipt_needs_every_account(self):
        bread, bc = self.mixed()["麵包"], limited("bc", "BC", "BC")
        self.assertEqual(self.ledger.search(bc)["rows"][0]["siblings"], 0)
        args = (bc, bread["record_id"], "update", self.fields(item="麵包", account="B", receipt="1234"), bread["version"])
        self.fails(403, self.ledger.preview_change, *args, True)
        self.assertIn("不能修改的資料", self.ledger.preview_change(*args)["notice"])
        self.assertEqual({r["申報號碼"] for r in self.store.records()}, {"Y0372"})

    def test_hidden_duplicate_shows_no_details(self):
        self.add(user="owner")
        draft = self.save(lines=[{**LINE, "account": "B"}])
        error = self.ledger.preview_draft(limited("tester", "BC", "BC"), draft)["rows"][0]["errors"][0]
        self.assertIn("重複登錄", error)
        self.assertNotIn("owner", error)
        self.assertNotIn("180", error)
        self.assertIn("owner", self.ledger.preview_draft(full("tester"), draft)["rows"][0]["errors"][0])

    def test_bad_account_only_visible_to_full_scope(self):
        self.add()
        self.store.replace_records([{**r, "申報帳別": "X"} for r in self.store.records()])
        self.assertEqual(self.ledger.search(limited("bc", "BC", "BC"))["total"], 0)
        row = self.ledger.search(full("admin"))["rows"][0]
        self.change(row, "update", self.fields())
        self.assertEqual(self.store.records()[0]["申報帳別"], "A")


class LocalLedgerTest(LedgerTests, unittest.TestCase):
    def make_store(self):
        return LocalStore(self.dir / "sheet.json")


class GoogleLedgerTest(LedgerTests, unittest.TestCase):
    def make_store(self):
        store = GoogleStore("", "", book=FakeBook())
        store.setup()
        return store

    def test_setup_keeps_existing_data(self):
        self.add()
        self.store.setup()
        self.assertEqual(len(self.store.records()), 1)

    def test_changed_columns_stop_everything(self):
        self.store.book.worksheet(MAIN).rows[0][2] = "商店"
        with self.assertRaises(StoreError):
            self.ledger.preview_draft(full("tester"), self.save())

    def test_hand_typed_date_serial(self):
        self.add()
        self.store.book.worksheet(MAIN).rows[1][COLUMNS.index("日期")] = 46382
        self.assertEqual(self.store.records()[0]["日期"], "2026-12-26")
        self.store.book.worksheet(MAIN).rows[1][COLUMNS.index("核定時戳")] = 46389.3959375  # 人工核定時輸入的時間
        self.assertEqual(self.ledger.search(full("tester"))["rows"][0]["核定時戳"], "2027-01-02 09:30:09")


class UsersTest(unittest.TestCase):
    def parse(self, *rows, header=USER_COLUMNS):
        return parse_users([header, *rows])

    def one(self, **kw):
        users, report = self.parse(person(**kw))
        return users.get("tester"), report[0][2]

    def test_password_hash(self):
        self.assertNotIn("correct-horse", PWD)
        self.assertNotEqual(PWD, hash_password("correct-horse"))  # 每次的 salt 不同
        self.assertTrue(verify_password("correct-horse", PWD))
        self.assertFalse(verify_password("wrong", PWD))
        self.assertFalse(verify_password("", ""))
        with self.assertRaises(ValueError):
            hash_password("short")

    def test_scopes(self):
        user, problems = self.one(add_scope="abcde", mod_scope="B, C", del_scope="c")
        self.assertEqual([user.scope(a) for a in ("read", "add", "mod", "del")], [ALL, ALL, frozenset("BC"), frozenset("C")])
        self.assertEqual(problems, [])
        for action in ("read", "add", "mod", "del"):
            for kw in ({action: "N"}, {action: ""}, {action + "_scope": ""}, {action: "是"}, {action + "_scope": "BCZ"}):
                self.assertEqual(self.one(**kw)[0].scope(action), frozenset(), kw)
        user, _ = self.one(read="N")  # 不能查詢就什麼都不能做
        self.assertEqual(user.add | user.mod | user.delete, frozenset())
        user, problems = self.one(mod_scope="ABC", read_scope="BC", add="N", **{"del": "N"})
        self.assertEqual(user.mod, frozenset("BC"))
        self.assertIn("A 可修改但不可查詢", problems[0])

    def test_blocked_accounts(self):
        for kw in ({"status": ""}, {"status": "inactive"}, {"pwd": ""}, {"pwd": "correct-horse"},
                   {"pwd": PWD[:-1]}):
            user, problems = self.one(**kw)
            self.assertIsNone(user, kw)
            self.assertTrue(problems)
            self.assertNotIn("correct-horse", " ".join(problems))
        self.assertEqual(self.parse(person("roger"), person("Roger"))[0], {})  # 重複時全部停用
        self.assertEqual(self.parse(person("a b"), person(""))[0], {})
        self.assertIsNotNone(self.one(pwd=PWD[:40] + "\n" + PWD[40:])[0])  # 複製時被斷行仍可用

    def test_columns_by_name(self):
        order = list(reversed(USER_COLUMNS))
        self.assertIn("tester", self.parse(list(reversed(person())), header=order)[0])
        for header in ([], [c for c in USER_COLUMNS if c != "pwd"], USER_COLUMNS + ["read"]):
            with self.assertRaises(StoreError):
                self.parse(person(), header=header)

    def test_cache_and_failure(self):
        time, calls, broken = [0.0], [], []
        def source():
            calls.append(1)
            if broken:
                raise ConnectionError("secret-url")
            return [USER_COLUMNS, person()]
        directory = Directory(source, clock=lambda: time[0])
        directory.find("tester"); directory.find("TESTER")
        self.assertEqual(len(calls), 1)
        time[0] = 60
        broken.append(1)
        for _ in range(2):  # 不沿用過期的權限
            with self.assertRaises(StoreError) as caught:
                directory.find("tester")
        self.assertNotIn("secret-url", str(caught.exception))

    def test_renamed_tab_is_reopened(self):
        class Tab:
            def __init__(self, title): self.title = title
            def get_all_values(self):
                if self.title != current[0]:
                    raise ConnectionError("Unable to parse range")
                return [USER_COLUMNS, person()]
        current, opened = ["工作表1"], []
        client = mock.Mock()
        client.open_by_key.return_value.get_worksheet.side_effect = lambda n: opened.append(n) or Tab(current[0])
        with mock.patch.dict("sys.modules", gspread=mock.Mock(service_account=mock.Mock(return_value=client))):
            read = google_source("id", "key")
            read(); read()
            self.assertEqual(opened, [0])
            current[0] = "基本"
            self.assertEqual(len(read()), 2)
            self.assertEqual(opened, [0, 0])

    def test_open_users_settings(self):
        with self.assertRaises(SystemExit):
            open_users(Config(backend="google", sheet_id="x"))
        with self.assertRaises(SystemExit):
            open_users(Config(backend="google", sheet_id="x", users_sheet_id="x"))

    def test_local_csv_created_with_header(self):
        with tempfile.TemporaryDirectory() as temp:
            read = csv_source(Path(temp) / "data" / "local_users.csv")
            self.assertEqual(read(), [USER_COLUMNS])


class AuthTest(unittest.TestCase):
    def setUp(self):
        self.time, self.rows = 1000.0, [person()]
        directory = Directory(lambda: [USER_COLUMNS, *self.rows], clock=lambda: self.time)
        self.auth = Auth(directory, 600, clock=lambda: self.time)

    def test_idle_logout(self):
        token, user = self.auth.login("Tester", "correct-horse")
        self.assertEqual(user.id, "tester")  # 記錄權限表上的寫法
        self.time += 500
        self.assertEqual(self.auth.user_for(token).id, "tester")
        self.time += 500
        self.assertEqual(self.auth.user_for(token, touch=False).id, "tester")
        self.time += 100
        self.assertIsNone(self.auth.user_for(token))

    def test_lockout(self):
        for name in ("tester", "TESTER", "tester", "Tester", "tester"):
            self.assertIsNone(self.auth.login(name, "wrong"))
        with self.assertRaises(PermissionError):
            self.auth.login("tester", "correct-horse")
        self.time += 301
        self.assertTrue(self.auth.login("tester", "correct-horse"))

    def test_lockout_cannot_be_flooded(self):
        for _ in range(5):
            self.auth.login("tester", "wrong")
        with mock.patch("ledger.users.auth.verify_password", return_value=False):
            for i in range(1100):
                self.auth.login(f"fake{i}", "wrong")
        with self.assertRaises(PermissionError):
            self.auth.login("tester", "correct-horse")

    def test_parallel_guesses_are_limited(self):
        gate, calls = threading.Event(), []
        def slow(*args):
            calls.append(1)
            gate.wait(5)
            return False
        def guess():
            try:
                self.auth.login("tester", "wrong")
            except PermissionError:
                pass
        with mock.patch("ledger.users.auth.verify_password", slow):
            threads = [threading.Thread(target=guess) for _ in range(20)]
            for t in threads:
                t.start()
            time.sleep(.2)
            gate.set()
            for t in threads:
                t.join()
        self.assertEqual(len(calls), 5)

    def test_public_limit_keeps_local_login(self):
        self.assertTrue(self.auth.login("tester", "correct-horse", True))
        with mock.patch("ledger.users.auth.verify_password", return_value=False):
            for i in range(MAX_PUBLIC_FAILURES):
                self.assertIsNone(self.auth.login(f"fake{i}", "wrong", True))
        with self.assertRaises(PermissionError):
            self.auth.login("tester", "correct-horse", True)
        self.assertTrue(self.auth.login("tester", "correct-horse"))
        self.time += 301
        self.assertTrue(self.auth.login("tester", "correct-horse", True))

    def test_unreadable_table_is_not_a_failure(self):
        with mock.patch.object(self.auth.directory, "find", side_effect=ConnectionError):
            for _ in range(8):
                self.assertRaises(ConnectionError, self.auth.login, "tester", "correct-horse", True)
        self.assertTrue(self.auth.login("tester", "correct-horse", True))

    def test_changes_apply_to_open_sessions(self):
        token = self.auth.login("tester", "correct-horse")[0]
        self.rows = [person(mod_scope="B", read_scope="BC")]
        self.time += 61
        self.assertEqual(self.auth.user_for(token).mod, frozenset("B"))
        for change in ({"status": "inactive"}, {"pwd": hash_password("another-pass")}):
            self.rows = [person()]
            self.time += 61
            token = self.auth.login("tester", "correct-horse")[0]
            self.rows = [person(**change)]
            self.time += 61
            self.assertIsNone(self.auth.user_for(token), change)
            self.rows = [person()]
            self.time += 61
            self.assertIsNone(self.auth.user_for(token), change)  # 恢復後也要重新登入

    def test_unknown_or_blocked_account(self):
        self.assertIsNone(self.auth.login("nobody", "correct-horse"))
        self.rows = [person(pwd="correct-horse")]
        self.time += 61
        self.assertIsNone(self.auth.login("tester", "correct-horse"))


class SpeechTest(unittest.TestCase):
    def header(self, spoken):
        return parse_header(spoken, {**STORES, "全聯": "全聯", "costco": "好市多"}, date(2026, 12, 27))

    def fields(self, spoken):
        return self.header(spoken)["fields"]

    def line(self, spoken):
        entries = parse_lines(spoken)
        self.assertEqual(len(entries), 1)
        return entries[0]["fields"]

    def test_numbers(self):
        for text, value in {"150": 150, "1,200": 1200, "一百五十": 150, "一百五": 150, "一百零五": 105, "兩千三": 2300, "十": 10,
                            "三萬五": 35000, "十萬": 100000, "一萬零五十": 10050, "1千2": 1200, "二五〇": 250, "12.5": None}.items():
            self.assertEqual(number(text), value, text)

    def test_header_any_order(self):
        want = {"store": "全聯", "receipt": "1234", "date": "2026-12-26", "claimant": "brown"}
        for spoken in ("全聯，昨天，末四碼 1234，申報者 brown", "布朗 十二月二十六號 全 聯 發票號碼一二三四", "全聯末四碼123412月26日Brown",
                       "申報人是布朗 單據末四碼是 1 2 3 4 2026/12/26 店名是全聯"):
            self.assertEqual(self.header(spoken), {"fields": want, "notes": [], "unused": []}, spoken)

    def test_header_dates(self):
        for spoken, day in {"今天": "2026-12-27", "大前天": "2026-12-24", "12月31日": "2025-12-31", "民國115年3月5日": "2026-03-05",
                            "去年12月1日": "2025-12-01", "十月十日": "2026-10-10", "2/3": "2026-02-03"}.items():
            self.assertEqual(self.fields(spoken), {"date": day}, spoken)
        self.assertEqual(self.header("2月30日")["notes"], ["沒有 2 月 30 日這一天"])

    def test_header_stores(self):
        self.assertEqual(self.fields("7-11 前天 0372"), {"store": "小七", "date": "2026-12-25", "receipt": "0372"})
        self.assertEqual(self.fields("在阿明小吃買的"), {"store": "阿明小吃"})  # 字典裡沒有的店名照填,預覽時再對應
        self.assertEqual(self.header("全聯福利中心今天")["unused"], ["福利中心"])

    def test_header_unclear_parts_are_not_filled(self):
        self.assertEqual(self.fields("沒有發票"), {"receipt": ""})
        for spoken in ("末四碼 123", "申報者小明"):
            result = self.header(spoken)
            self.assertEqual((result["fields"], len(result["notes"])), ({}, 1), spoken)
        self.assertEqual(self.fields("發票12月5日"), {"date": "2026-12-05"})
        self.assertLessEqual(set(CLAIMANT_SPOKEN.values()), set(CLAIMANTS))

    def test_line(self):
        self.assertEqual(self.line("牛奶 2 瓶 折價10元 金額 150 元 帳別 A"),
                         {"item": "牛奶", "qty": "2", "unit": "瓶", "discount": "10", "amount": "150", "account": "A"})
        self.assertEqual(self.line("高麗菜兩件五十元賬別逼"), {"item": "高麗菜", "qty": "2", "unit": "件", "amount": "50", "account": "B"})
        self.assertEqual(self.line("便當3個共270元"), {"item": "便當", "qty": "3", "unit": "其他", "amount": "270"})
        self.assertEqual(self.line("牛奶兩瓶一百五"), {"item": "牛奶", "qty": "2", "unit": "瓶", "amount": "150"})

    def test_line_keeps_numbers_in_item(self):
        for spoken, item in {"可樂六瓶裝 兩件 88 元": "可樂六瓶裝", "一次性手套兩件99元": "一次性手套", "統一一百元": "統一",
                             "三合一咖啡 $150": "三合一咖啡", "維他命B12 一瓶300元": "維他命B12"}.items():
            self.assertEqual(self.line(spoken)["item"], item, spoken)

    def test_line_common_items(self):
        for spoken, want in {"瓦斯二十公斤 850元": ("瓦斯20KG", "C"), "電費計費期間十月到十一月 900元": ("電費_計費期間十月到十一月", "C"),
                             "供品水果 300元": ("供品_水果", "D"), "蔬果 50元 帳別B": ("蔬果", "B")}.items():
            fields = self.line(spoken)
            self.assertEqual((fields["item"], fields["account"]), want, spoken)
        self.assertNotIn("account", self.line("影印 5元"))

    def test_many_lines_and_supplement(self):
        entries = parse_lines("蔬果兩袋150元，下一筆，雞蛋120元帳別A 下一筆")
        self.assertEqual([e["fields"]["item"] for e in entries], ["蔬果", "雞蛋"])
        self.assertEqual(self.line("帳別A"), {"account": "A"})
        self.assertEqual(self.line("金額 50"), {"amount": "50"})
        self.assertEqual(parse_lines("口香糖 12.5元")[0], {"fields": {"item": "口香糖"}, "notes": ["「12.5」不是整數"]})


class WebTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        cfg = Config(port=0, data_dir=root, public_host="family.ngrok-free.dev")
        self.rows = [person(), person("bc", read_scope="BC", mod_scope="B", **{"del": "N"})]
        directory = Directory(self.source)
        directory.MAX_AGE = directory.LOGIN_MAX_AGE = 0
        auth = Auth(directory, 60)
        server = make_server(cfg, make_app(cfg, auth, Ledger(LocalStore(root / "s.json"), root / "drafts")))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.port, self.cookie = server.server_port, ""

    def source(self):
        if self.rows is None:
            raise ConnectionError
        return [USER_COLUMNS, *self.rows]

    def call(self, path, body=None, **headers):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request("GET" if body is None else "POST", path, None if body is None else json.dumps(body),
                           {"Cookie": self.cookie, "X-Ledger": "1", **headers})
        response = connection.getresponse()
        data = response.read()
        if response.getheader("Set-Cookie"):
            self.set_cookie = response.getheader("Set-Cookie")
            self.cookie = self.set_cookie.split(";")[0]
        connection.close()
        return response.status, json.loads(data) if "json" in response.getheader("Content-Type") else data

    def test_flow(self):
        for path in ("/api/session", "/api/records", "/api/drafts", "/api/stores", "/api/stores/top"):
            self.assertEqual(self.call(path)[0], 401, path)
        self.assertEqual(self.call("/api/login", {"id": "tester", "password": ""})[0], 400)
        self.assertEqual(self.call("/api/login", {"id": "tester", "password": "nope-nope"})[0], 401)
        self.assertEqual(self.call("/api/login", {"id": "tester", "password": "correct-horse"})[0], 200)
        self.assertIn("HttpOnly; SameSite=Strict", self.set_cookie)
        draft = self.call("/api/drafts", {"header": HEADER, "lines": [LINE]})[1]["id"]
        token = self.call(f"/api/drafts/{draft}/preview", {})[1]["token"]
        self.assertEqual(self.call(f"/api/drafts/{draft}/commit", {"token": token})[0], 200)
        self.assertEqual(self.call("/api/stores/top")[1], {"names": PINNED_STORES + ["小七"]})
        row = self.call("/api/records?q=0372")[1]["rows"][0]
        self.assertEqual(row["建檔人員"], "tester")
        self.assertEqual(self.call("/api/records?q=&start=2026-12-26&end=2026-12-26")[1]["total"], 1)
        self.assertEqual(self.call("/api/records?start=2026-12-27")[1]["total"], 0)
        self.assertEqual(self.call("/api/records?hide=deleted,readonly")[1]["total"], 1)
        self.assertEqual([self.call("/api/records?accounts=" + a)[1]["total"] for a in ("", "A,B", "B,C")], [1, 1, 0])
        self.assertEqual(self.call("/api/records?start=x")[0], 400)
        self.assertEqual(self.call("/api/logout", {})[0], 200)
        self.assertEqual(self.call("/api/records")[0], 401)

    def test_speech(self):
        self.assertEqual(self.call("/api/speech", {"part": "lines", "text": "牛奶50元"})[0], 401)
        self.rows.append(person("viewer", **{"add": "N"}))
        self.call("/api/login", {"id": "viewer", "password": "correct-horse"})
        self.assertEqual(self.call("/api/speech", {"part": "lines", "text": "牛奶50元"})[0], 403)
        self.call("/api/login", {"id": "tester", "password": "correct-horse"})
        self.assertEqual(self.call("/api/speech", {"part": "lines", "text": "牛奶50元"}),
                         (200, {"entries": [{"fields": {"item": "牛奶", "amount": "50"}, "notes": []}]}))
        self.assertEqual(self.call("/api/speech", {"part": "header", "text": "全聯 昨天"})[1]["entries"][0]["fields"],
                         {"store": "全聯", "date": "2026-12-26"})
        for body in ({"part": "other", "text": "牛奶"}, {"part": "lines", "text": " "}, {"part": "lines", "text": "長" * 1001}):
            self.assertEqual(self.call("/api/speech", body)[0], 400)
        with mock.patch.object(LocalStore, "aliases", side_effect=ConnectionError):  # 讀不到字典時仍可使用
            self.assertEqual(self.call("/api/speech", {"part": "header", "text": "全聯"})[0], 200)
        self.assertEqual(self.call("/api/drafts")[1], {"drafts": []})  # 只拆欄位,不存檔

    def test_scopes_over_http(self):
        self.call("/api/login", {"id": "tester", "password": "correct-horse"})
        draft = self.call("/api/drafts", {"header": HEADER, "lines": [LINE]})[1]["id"]
        token = self.call(f"/api/drafts/{draft}/preview", {})[1]["token"]
        self.call(f"/api/drafts/{draft}/commit", {"token": token})
        row = self.call("/api/records")[1]["rows"][0]
        self.call("/api/login", {"id": "bc", "password": "correct-horse"})
        session = self.call("/api/session")[1]
        self.assertEqual((session["user"], session["scopes"]),
                         ("bc", {"read": ["B", "C"], "add": ["B", "C"], "mod": ["B"], "del": []}))
        self.assertNotIn("scrypt", json.dumps(session))
        self.assertEqual(session["common_items"], COMMON_ITEMS)
        self.assertEqual(self.call("/api/records")[1]["total"], 0)
        body = {"action": "delete", "version": row["version"]}
        self.assertEqual(self.call(f"/api/records/{row['record_id']}/preview", body)[0], 404)
        self.assertEqual(self.call(f"/api/records/{row['record_id']}/commit", body)[0], 404)

    def test_unreadable_permission_table(self):
        login = {"id": "tester", "password": "correct-horse"}
        self.call("/api/login", login)
        self.rows = None
        self.assertEqual(self.call("/api/records")[0], 502)
        self.assertEqual(self.call("/api/login", login)[0], 502)
        self.assertEqual(self.call("/api/logout", {})[0], 200)

    def test_foreign_requests_blocked(self):
        login = {"id": "tester", "password": "correct-horse"}
        self.assertEqual(self.call("/api/login", login, **{"X-Ledger": ""})[0], 403)
        self.assertEqual(self.call("/", Host="evil.example")[0], 403)
        self.assertEqual(self.call("/../users.json")[0], 401)

    def test_public_host(self):
        login, phone = {"id": "tester", "password": "correct-horse"}, {"Host": "Family.ngrok-free.dev"}
        self.assertEqual(self.call("/", **phone)[0], 200)
        self.assertEqual(self.call("/api/records", **phone)[0], 401)
        self.assertEqual(self.call("/api/login", login, **phone)[0], 200)
        self.assertIn("; Secure", self.set_cookie)
        self.assertEqual(self.call("/api/records", **phone)[0], 200)
        self.call("/api/login", login)
        self.assertNotIn("Secure", self.set_cookie)  # 本機是 http
        for host in ("other.ngrok-free.dev", "family.ngrok-free.dev.evil.example", ""):
            self.assertEqual(self.call("/", Host=host)[0], 403, host)

    def test_public_host_setting(self):
        with tempfile.TemporaryDirectory() as temp, mock.patch.dict("os.environ", {"PUBLIC_HOST": ""}):
            env = Path(temp) / ".env"
            for text, want in {"": "", "https://Family.ngrok-free.dev/": "family.ngrok-free.dev"}.items():
                env.write_text(f"PUBLIC_HOST={text}", encoding="utf-8")
                self.assertEqual(load_config(env).public_host, want)
            for text in ("*", "*.ngrok-free.dev", "a.dev,b.dev", "localhost"):
                env.write_text(f"PUBLIC_HOST={text}", encoding="utf-8")
                self.assertRaises(SystemExit, load_config, env)

    def test_no_accounts_before_login(self):  # 登入前就能下載的檔案不能出現真的帳號
        for path in ("/", "/app.js", "/style.css"):
            text = self.call(path)[1].decode()
            self.assertFalse([n for n in CLAIMANTS if len(n) > 1 and n in text], path)


if __name__ == "__main__":
    unittest.main()
