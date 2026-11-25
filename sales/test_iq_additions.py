"""持参数の追加機能（#209：2面・製造の±・大盛り）のテスト。番号は要件定義の検証基準。"""
import datetime
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from sales.item_quantity_import import ParsedItemQuantity, TempColumn, save_item_quantities
from sales.models import (
    AllocationExtra, ItemQuantity, ItemQuantityUpload, PrintJob, Product, ProductionAdjustment, SalesLocation,
    UserMenuPermission,
)
from sales.test_item_quantity_api import XLSX, build_xlsx
from sales.permissions_testing import grant

TODAY = datetime.date(2026, 11, 26)     # 木曜
TOMORROW = datetime.date(2026, 11, 27)  # 金曜
PAST = datetime.date(2026, 11, 25)
WEEK = datetime.date(2026, 11, 23)


def col(x):
    return f"X{x.id}" if isinstance(x, AllocationExtra) else f"L{x.id}"


class _Base(TestCase):
    def setUp(self):
        AllocationExtra.objects.all().delete()  # 移行で入る初期の項目（なだや等）は使わない
        patcher = mock.patch("sales.item_quantity_edit.call_command")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.user = get_user_model().objects.create_user("furiwake", password="pw-furiwake-123456",
                                                         last_name="振分", first_name="担当")
        grant(self.user, "can_view_item_quantity")
        self.client.force_login(self.user)
        w = WEEK.isoformat()
        self.kaki = Product.objects.create(no=1, week=w, name="カキフライ")
        self.buta = Product.objects.create(no=2, week=w, name="豚の黒煮")
        self.yan = Product.objects.create(no=8, week=w, name="ヤンギョンチキン")
        self.pilaf = Product.objects.create(no=10, week=w, name="アジアンピラフ")
        self.omori = Product.objects.create(no=11, week=w, name="大盛りごはん")
        self.shinkiba = SalesLocation.objects.create(no=1, name="新木場", type="", price_type="A", service_name="")
        self.shinkawa = SalesLocation.objects.create(no=2, name="新川", type="", price_type="A", service_name="")
        self.nadaya = AllocationExtra.objects.create(name="なだや", allocation_order=9)
        self.base = {
            (self.kaki, self.shinkiba): 10, (self.kaki, self.shinkawa): 10,   # 20
            (self.buta, self.shinkiba): 8, (self.buta, self.shinkawa): 7,      # 15
            (self.yan, self.shinkiba): 9, (self.yan, self.shinkawa): 8,        # 17
            (self.pilaf, self.shinkiba): 2, (self.pilaf, self.shinkawa): 3,    # 5
            (self.omori, self.shinkiba): 30, (self.omori, self.shinkawa): 30,  # 合計外
        }
        self.extras = {(self.buta, self.nadaya): 4}  # 豚 15+4=19
        self.upload = self.receive()

    def receive(self, d=TODAY, base=None, extras=None, big=None):
        """振分表からの受信（API・画面アップロードと同じ保存処理＋受信記録）。"""
        base = self.base if base is None else base
        extras = self.extras if extras is None else extras
        parsed = ParsedItemQuantity(
            target_date=d, target_week=WEEK,
            entries=[(p, loc, q) for (p, loc), q in base.items()],
            extra_entries=[(p, x, q) for (p, x), q in extras.items()],
        )
        if big is not None:
            parsed.big = dict(big)
        save_item_quantities(parsed)
        return ItemQuantityUpload.objects.create(target_date=d, source="api", ok=True, two_men=parsed.two_men)

    def grid(self, d=TODAY):
        return self.client.get(reverse("item_quantity_edit", args=[d.isoformat()])).context["grid_data"]

    def two(self, d=TODAY):
        return [p["name"] for p in self.grid(d)["products"] if p["two"]]

    def save(self, changes, d=TODAY):
        upload = ItemQuantityUpload.objects.filter(target_date=d, ok=True).first()
        body = {"upload_id": upload.id, "changes": [
            {"product_id": p.id, "location_id": col(loc), "value": v, "base": b} for p, loc, v, b in changes]}
        return self.client.post(reverse("item_quantity_edit_save", args=[d.isoformat()]),
                                json.dumps(body), content_type="application/json")


@mock.patch("django.utils.timezone.localdate", return_value=TODAY)
class TwoMenTest(_Base):
    # 1 振分だけの項目（なだや）を含めた予定の合計の上位2つ。No.11は合計30×2でも対象外
    def test_top_two_include_allocation_extra(self, _):
        self.assertEqual(self.two(), ["カキフライ", "豚の黒煮"])
        self.assertEqual(sorted(self.upload.two_men), sorted([self.kaki.id, self.buta.id]))

    # 1 臨時の列（学園1等）は数えない
    def test_temp_column_not_counted(self, _):
        self.receive(extras={(self.buta, self.nadaya): 4, (self.yan, TempColumn("学園1", 40)): 10})
        self.assertEqual(self.two(), ["カキフライ", "豚の黒煮"])

    # 2 修正で順位が入れ替わっても変わらない
    def test_edit_does_not_change(self, _):
        res = self.save([(self.kaki, self.shinkiba, 0, 10), (self.kaki, self.shinkawa, 0, 10)])
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.two(), ["カキフライ", "豚の黒煮"])

    # 2 再送で決め直す
    def test_resend_recomputes(self, _):
        self.receive(base={**self.base, (self.yan, self.shinkiba): 20})
        self.assertEqual(self.two(), ["カキフライ", "ヤンギョンチキン"])

    # 3 同数はNo.の小さい方
    def test_tie_goes_to_smaller_no(self, _):
        self.receive(base={**self.base, (self.yan, self.shinkiba): 11}, extras={})  # カキ20・ヤン19・豚15
        self.assertEqual(self.two(), ["カキフライ", "ヤンギョンチキン"])
        self.receive(base={**self.base, (self.yan, self.shinkiba): 12}, extras={})  # カキ20・ヤン20
        self.assertEqual(self.two(), ["カキフライ", "ヤンギョンチキン"])
        self.receive(base={**self.base, (self.yan, self.shinkiba): 12, (self.buta, self.shinkiba): 13}, extras={})  # 20・20・20
        self.assertEqual(self.two(), ["カキフライ", "豚の黒煮"])

    # 受信記録に2面が無い（この機能より前の受信）は予定の数から出す
    def test_fallback_for_old_upload(self, _):
        ItemQuantityUpload.objects.update(two_men=None)
        self.assertEqual(self.two(), ["カキフライ", "豚の黒煮"])
        self.save([(self.kaki, self.shinkiba, 0, 10), (self.kaki, self.shinkawa, 0, 10)])
        self.assertEqual(self.two(), ["カキフライ", "豚の黒煮"])


@mock.patch("django.utils.timezone.localdate", return_value=TODAY)
class AdjustmentTest(_Base):
    def adjust(self, body, d=TODAY):
        return self.client.post(reverse("item_quantity_adjust", args=[d.isoformat()]),
                                json.dumps(body), content_type="application/json")

    def record(self, n, pending=0, note="", product=None, d=TODAY):
        """pending＝画面のその行の未保存の差。起点はサーバーが保存済みの合計から出す。"""
        return self.adjust({"product_id": (product or self.yan).id, "n": n, "note": note, "pending": pending}, d=d)

    @staticmethod
    def remain(memos, now):
        """画面（JS）と同じ式：あと＝有効な記録の合計 −（現在の合計 − 取消されていない最初の記録の起点）。"""
        live = [m for m in memos if not m["voided"]]
        total = sum(m["n"] for m in live)
        return total - (now - live[0]["base"]) if live else 0

    def row_total(self, product, d=TODAY):
        data = self.grid(d)
        return sum(c["cur"] for k, c in data["cells"].items() if k.startswith(f"{product.id}:"))

    # 6・7 記録はその場で保存。記録者・時刻・起点が残り、足し算される
    def test_record_saved_with_user_and_time(self, _):
        res = self.record(-2, note="揚げ不足")
        self.assertEqual(res.status_code, 200)
        self.record(-1)
        memos = self.grid()["memos"][self.yan.id]
        self.assertEqual([(m["n"], m["note"], m["base"], m["by"]) for m in memos],
                         [(-2, "揚げ不足", 17, "振分 担当"), (-1, "", 17, "振分 担当")])
        self.assertRegex(memos[0]["at"], r"^\d{1,2}:\d{2}$")
        self.assertEqual(self.remain(memos, 17), -3)

    # 6 記録より前の修正は「あと」に入らず、記録の後に減らした分だけ減る。0で調整済み
    def test_remain_counts_only_edits_after_record(self, _):
        self.save([(self.yan, self.shinkiba, 8, 9)])  # 記録前の修正（店の都合）
        self.record(-3)     # 起点16
        memos = lambda: self.grid()["memos"][self.yan.id]
        self.assertEqual(self.remain(memos(), self.row_total(self.yan)), -3)
        self.save([(self.yan, self.shinkiba, 7, 8)])
        self.assertEqual(self.remain(memos(), self.row_total(self.yan)), -2)
        self.save([(self.yan, self.shinkawa, 6, 8)])
        self.assertEqual(self.remain(memos(), self.row_total(self.yan)), 0)

    # 起点はサーバーが「保存済みの合計＋画面の未保存の差」で出す。画面の合計は信じない
    def test_base_from_saved_total_plus_pending(self, _):
        self.assertEqual(self.record(-2, pending=-2).json()["memos"][str(self.yan.id)][0]["base"], 15)
        # 他の端末が先に −1 を保存（この画面は知らない）→ 未保存の差だけ送っても起点は保存済みの16から
        self.save([(self.yan, self.shinkiba, 8, 9)])
        self.assertEqual(self.record(-1, pending=0).json()["memos"][str(self.yan.id)][1]["base"], 16)
        self.assertEqual(self.record(-1, pending=-1).json()["memos"][str(self.yan.id)][2]["base"], 15)

    # 返事に最新の受信IDを付ける（画面は違えば再送ありとして読み直しを促す）
    def test_response_has_latest_upload_id(self, _):
        url = reverse("item_quantity_adjust", args=[TODAY.isoformat()])
        self.assertEqual(self.client.get(url).json()["uploadId"], self.upload.id)
        again = self.receive()
        self.assertEqual(self.client.get(url).json()["uploadId"], again.id)
        self.assertEqual(self.record(-1).json()["uploadId"], again.id)

    # 7 取消は消さずに印を付ける。合計から外れ、最初の記録を取り消すと次の記録の起点を使う
    def test_void_keeps_row(self, _):
        first = self.record(-2).json()["memos"][str(self.yan.id)][0]["id"]
        self.save([(self.yan, self.shinkiba, 8, 9)])
        self.record(-1)
        res = self.adjust({"void": first})
        self.assertEqual(res.status_code, 200)
        memos = res.json()["memos"][str(self.yan.id)]
        self.assertEqual(len(memos), 2)
        self.assertRegex(memos[0]["voided"], r"^\d{1,2}:\d{2}$")
        self.assertIsNone(memos[1]["voided"])
        self.assertEqual(self.remain(memos, 16), -1)
        # 2回押しても取消時刻は変わらない
        again = self.adjust({"void": first}).json()["memos"][str(self.yan.id)][0]["voided"]
        self.assertEqual(again, memos[0]["voided"])

    # 再送しても記録は残り、起点は再送の数の合計に置き直す
    def test_resend_keeps_records_and_rebases(self, _):
        self.record(-3)
        self.save([(self.yan, self.shinkiba, 8, 9)])
        self.receive(base={**self.base, (self.yan, self.shinkiba): 12})  # 12+8=20
        memos = self.grid()["memos"][self.yan.id]
        self.assertEqual((memos[0]["n"], memos[0]["base"]), (-3, 20))
        self.assertEqual(self.remain(memos, self.row_total(self.yan)), -3)

    # 8 過去日は閲覧のみ（記録・取消は403）。履歴は見える
    def test_past_day_read_only(self, _):
        self.receive(d=PAST)
        a = ProductionAdjustment.objects.create(target_date=PAST, product=self.yan, amount=-1, base=17, created_by=self.user)
        self.assertEqual(self.record(-1, d=PAST).status_code, 403)
        self.assertEqual(self.adjust({"void": a.id}, d=PAST).status_code, 403)
        page = self.client.get(reverse("item_quantity_edit", args=[PAST.isoformat()]))
        self.assertContains(page, "±履歴")
        self.assertNotContains(page, 'id="iq-mm-save"')
        self.assertEqual(page.context["grid_data"]["memos"][self.yan.id][0]["n"], -1)
        self.assertEqual(self.client.get(reverse("item_quantity_adjust", args=[PAST.isoformat()])).status_code, 200)

    def test_tomorrow_editable(self, _):
        self.receive(d=TOMORROW)
        self.assertEqual(self.record(2, d=TOMORROW).status_code, 200)
        page = self.client.get(reverse("item_quantity_edit", args=[TODAY.isoformat()]))
        self.assertContains(page, "±記録")
        self.assertContains(page, 'id="iq-mm-save"')

    def test_bad_values_rejected(self, _):
        for body in (
            {"product_id": self.yan.id, "n": 0, "pending": 0},
            {"product_id": self.yan.id, "n": 31, "pending": 0},
            {"product_id": self.yan.id, "n": "-1", "pending": 0},
            {"product_id": self.yan.id, "n": True, "pending": 0},
            {"product_id": self.yan.id, "n": -1, "pending": -18},  # 起点が0未満
            {"product_id": self.yan.id, "n": -1, "pending": "1"},
            {"product_id": self.yan.id, "n": -1, "pending": 0, "note": "あ" * 31},
            {"product_id": self.omori.id, "n": -1, "pending": 0},  # No.11は対象外
            {"product_id": 99999, "n": -1, "pending": 0},
            {"void": 99999},
            ["x"],
        ):
            self.assertEqual(self.adjust(body).status_code, 400, body)
        self.assertEqual(self.adjust({"product_id": self.yan.id, "n": -30, "pending": 0, "note": "あ" * 30}).status_code, 200)

    def test_void_other_day_rejected(self, _):
        self.receive(d=TOMORROW)
        mid = self.record(-1, d=TOMORROW).json()["memos"][str(self.yan.id)][0]["id"]
        self.assertEqual(self.adjust({"void": mid}).status_code, 400)

    def test_without_permission(self, _):
        UserMenuPermission.objects.filter(user=self.user).update(can_view_item_quantity=False)
        self.user._state.fields_cache.pop("menu_permission", None)
        self.assertEqual(self.record(-1).status_code, 403)
        self.assertEqual(self.client.get(reverse("item_quantity_adjust", args=[TODAY.isoformat()])).status_code, 403)

    def test_memo_button_in_page(self, _):
        page = self.client.get(reverse("item_quantity_edit", args=[TODAY.isoformat()]))
        self.assertContains(page, 'id="iq-memo-open"')
        self.assertContains(page, 'id="iq-memo"')
        self.assertContains(page, "/edit/adjust/")
        self.assertContains(page, "未保存の修正があるあいだは記録不可")


@override_settings(ITEM_QUANTITY_API_TOKEN="test-token-209")
@mock.patch("django.utils.timezone.localdate", return_value=TODAY)
class BigQuantityTest(_Base):
    """大盛り（振分表マクロ第7版：メニューの1段下の行を「10大」で送る）。"""

    def post(self, rows, headers=("新木場", "新川", "なだや", "臨時:学園1")):
        body = build_xlsx(target_date=TODAY, headers=headers, rows=rows, week=WEEK)
        with mock.patch("sales.api_views.call_command"):
            return self.client.post(reverse("api_item_quantity"), data=body, content_type=XLSX,
                                    HTTP_AUTHORIZATION="Bearer test-token-209")

    V7 = [
        [1, 10, 10, 0, 0], [2, 8, 7, 4, ""], [8, 9, 8, 0, 3],
        [10, 2, 3, 1, 2], ["10大", "大2", "", "大1", "大２"],
        [11, 30, 30, 0, 0],
    ]

    def big(self, product, d=TODAY):
        cells = self.grid(d)["cells"]
        return {k.split(":")[1]: c.get("big", 0) for k, c in cells.items() if k.startswith(f"{product.id}:")}

    # 4 1段下に「大2」があるマスだけ大盛り。空・「大」なしは0（cells に big が無い）
    def test_v7_big_rows(self, _):
        res = self.post(self.V7)
        self.assertEqual(res.status_code, 200, res.content.decode())
        temp = AllocationExtra.objects.get(name="学園1", temp_date=TODAY)
        self.assertEqual(self.big(self.pilaf), {
            f"L{self.shinkiba.id}": 2, f"L{self.shinkawa.id}": 0, f"X{self.nadaya.id}": 1, f"X{temp.id}": 2})
        self.assertNotIn("big", self.grid()["cells"][f"{self.yan.id}:L{self.shinkiba.id}"])
        # 大盛りの行は持参数の行として数えない
        iq = ItemQuantity.objects.get(target_date=TODAY.isoformat(), product=self.pilaf, sales_location=self.shinkiba)
        self.assertEqual((iq.quantity, iq.big_quantity), (2, 2))

    # 5 第6版（大盛りの行なし）も今までどおり受ける。大盛りは0で上書き
    def test_v6_without_big_rows(self, _):
        self.post(self.V7)
        rows = [r for r in self.V7 if r[0] != "10大"]
        res = self.post(rows)
        self.assertEqual(res.status_code, 200, res.content.decode())
        self.assertEqual(set(self.big(self.pilaf).values()), {0})

    # 再送で上書き
    def test_resend_overwrites_big(self, _):
        self.post(self.V7)
        rows = [r if r[0] != "10大" else ["10大", "大1", "大3", "", ""] for r in self.V7]
        self.post(rows)
        self.assertEqual(self.big(self.pilaf)[f"L{self.shinkiba.id}"], 1)
        self.assertEqual(self.big(self.pilaf)[f"L{self.shinkawa.id}"], 3)
        self.assertEqual(self.big(self.pilaf)[f"X{self.nadaya.id}"], 0)

    # 大盛りが持参数より多くても止めない（画面で赤枠）
    def test_big_over_quantity_accepted(self, _):
        rows = [r if r[0] != "10大" else ["10大", "大9", "", "", ""] for r in self.V7]
        self.assertEqual(self.post(rows).status_code, 200)
        self.assertEqual(self.big(self.pilaf)[f"L{self.shinkiba.id}"], 9)

    # アプリでの修正では大盛りは変わらない
    def test_edit_keeps_big(self, _):
        self.post(self.V7)
        self.assertEqual(self.save([(self.pilaf, self.shinkiba, 1, 2)]).status_code, 200)
        self.assertEqual(self.big(self.pilaf)[f"L{self.shinkiba.id}"], 2)

    def test_unknown_big_row_menu_rejected(self, _):
        rows = self.V7 + [["9大", "大1", "", "", ""]]
        res = self.post(rows)
        self.assertEqual(res.status_code, 422)
        self.assertIn("No.9（大盛り）", res.content.decode())

    # 1 振分表マクロからの受信でも2面が受信記録に残る（臨時の列は数えない：ヤン17+3＝20でもカキ20・豚19）
    def test_api_stores_two_men(self, _):
        self.post(self.V7)
        up = ItemQuantityUpload.objects.filter(target_date=TODAY, ok=True).first()
        self.assertEqual(sorted(up.two_men), sorted([self.kaki.id, self.buta.id]))

    # 印刷内容（#208）には大盛り・2面を出さない
    def test_print_has_no_big_or_two_men(self, _):
        self.post(self.V7)
        self.save([(self.pilaf, self.shinkiba, 1, 2)])
        lines = PrintJob.objects.get().lines
        self.assertEqual(lines, [{"location": "新木場", "product": "アジアンピラフ", "before": 2, "after": 1}])
