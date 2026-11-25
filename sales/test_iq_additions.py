"""持参数の追加機能（#209：2面・製造の±・大盛り）のテスト。番号は要件定義の検証基準。"""
import datetime
import json
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from sales.item_quantity_import import ParsedItemQuantity, TempColumn, save_item_quantities
from sales.models import AllocationExtra, ItemQuantityUpload, Product, SalesLocation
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
