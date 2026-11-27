"""#210：日計表の送信済み売り場の上書き防止のテスト（要件定義の検証基準1〜8）。"""
import datetime
from unittest import mock

from django.contrib.auth.models import User
from django.test import TestCase

from sales.models import DailyReport, DailyReportOverwrite, ItemQuantity, PriceRank, Product, SalesLocation

DAY = datetime.date(2026, 10, 7)
LOC = "サクラステージ25F"


class DailyReportGuardTest(TestCase):
    def setUp(self):
        self.iida = User.objects.create_user(username="iida", password="pass", last_name="飯田", first_name="花子")
        self.other = User.objects.create_user(username="yamada", password="pass", last_name="山田", first_name="太郎")
        ranks = {r.name: r for r in PriceRank.objects.all()}
        self.menu = [
            Product.objects.create(no=1, week="2026-10-07", name="唐揚げ", rank=ranks["通常"]),
            Product.objects.create(no=11, week="2026-10-07", name="大盛りごはん", rank=ranks["大盛り"]),
        ]
        loc = SalesLocation.objects.create(no=1, name=LOC, type="移動販売", price_type="A",
                                           service_name="なし", service_price=0, service_style="なし")
        for p in self.menu:
            ItemQuantity.objects.create(target_date=DAY.isoformat(), target_week="2026-10-07",
                                        product=p, sales_location=loc, quantity=10)

    def post(self, user, action="send", person=None, **extra):
        self.client.force_login(user)
        data = {"action": action, "date": DAY.isoformat(), "location": LOC,
                "担当者": person or f"{user.last_name} {user.first_name}",
                "paypay": "0", "digital_payment": "0", "cash": "0", "discount_signature": "new-form",
                "quantity_1": "10", "remaining_1": "3", "quantity_11": "10", "remaining_11": "10"}
        data.update(extra)
        return self.client.post("/daily_report/", data)

    def report(self):
        return DailyReport.objects.get(date=DAY, location=LOC)

    # 1
    def test_first_send_records_sender_and_time(self):
        res = self.post(self.iida)
        self.assertRedirects(res, "/submission_complete/", fetch_redirect_response=False)
        r = self.report()
        self.assertEqual(r.submitted_by, self.iida)
        self.assertIsNotNone(r.first_submitted_at)
        self.assertEqual(r.first_submitted_at, r.last_submitted_at)
        self.assertFalse(DailyReportOverwrite.objects.exists())

    # 2
    def test_same_account_overwrites_and_keeps_copy(self):
        self.post(self.iida, remaining_1="3")
        first_at = self.report().first_submitted_at
        self.post(self.iida, remaining_1="1")
        r = self.report()
        self.assertEqual(r.entries.get(product_no=1).remaining_number, 1)
        self.assertEqual(r.first_submitted_at, first_at)
        self.assertGreater(r.last_submitted_at, first_at)
        copy = DailyReportOverwrite.objects.get()
        self.assertEqual(copy.report, r)
        self.assertEqual(copy.overwritten_by, self.iida)
        self.assertEqual(copy.location, LOC)
        self.assertEqual(copy.header["submitted_by"], self.iida.id)
        self.assertEqual([e["remaining_number"] for e in copy.entries if e["product_no"] == 1], [3])

    # 3
    def test_other_account_is_refused_and_form_kept(self):
        self.post(self.other, remaining_1="3")
        res = self.post(self.iida, remaining_1="0")
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "この日付・販売所は山田 太郎さんが送信済み")
        self.assertContains(res, "のため送信不可。販売所を確認")
        self.assertContains(res, 'data-restore-draft="1"')
        self.assertEqual(res.context["selected_location"], LOC)
        r = self.report()
        self.assertEqual(r.submitted_by, self.other)
        self.assertEqual(r.entries.get(product_no=1).remaining_number, 3)
        self.assertFalse(DailyReportOverwrite.objects.exists())

    # 4
    def test_display_shows_red_for_other_and_yellow_for_self(self):
        self.post(self.other)
        res = self.post(self.iida, action="display")
        self.assertContains(res, "alert-danger dr-sent-status")
        self.assertContains(res, "山田 太郎さんが送信済み（")
        self.assertContains(res, 'id="submit-button" disabled')
        self.assertNotContains(res, 'value="send"')

        res = self.post(self.other, action="display")
        self.assertContains(res, "alert-warning dr-sent-status")
        self.assertContains(res, "送信すると上書き")
        self.assertContains(res, 'value="send"')

    def test_display_without_report_has_no_banner(self):
        res = self.post(self.iida, action="display")
        self.assertNotContains(res, 'id="sent-status"')

    # 5
    def test_judged_by_login_account_not_person_field(self):
        self.post(self.other)
        res = self.post(self.iida, person="山田 太郎")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(self.report().person_in_charge, "山田 太郎")
        self.assertEqual(self.report().submitted_by, self.other)
        # 代理入力で担当者名を変えても、本人のアカウントなら上書きできる
        self.post(self.other, person="飯田 花子")
        self.assertEqual(self.report().person_in_charge, "飯田 花子")

    # 6
    def test_confirmed_still_refused(self):
        self.post(self.iida)
        DailyReport.objects.filter(pk=self.report().pk).update(confirmed=True)
        res = self.post(self.iida, remaining_1="0")
        self.assertRedirects(res, "/daily_report/", fetch_redirect_response=False)
        self.assertEqual(self.report().entries.get(product_no=1).remaining_number, 3)

    # 7
    def hide_report_from_first_checks(self, checks):
        """表示〜送信のチェックの時点では、まだ別の人の行が見えていなかった状態を作る。"""
        real_filter = DailyReport.objects.filter
        calls = {"n": 0}

        def filter_(*args, **kwargs):
            if kwargs.get("location") == LOC:
                calls["n"] += 1
                if calls["n"] <= checks:
                    return DailyReport.objects.none()
            return real_filter(*args, **kwargs)
        return mock.patch.object(DailyReport.objects, "filter", side_effect=filter_)

    def test_simultaneous_first_send_only_one_saved(self):
        # 2人が同時に初めて送信：先に保存された行は後の人の行ロックでは見えず、一意制約で止める
        DailyReport.objects.create(date=DAY, location=LOC, total_revenue=0, submitted_by=self.other)
        with self.hide_report_from_first_checks(2):
            res = self.post(self.iida)
        self.assertEqual(res.status_code, 200)
        self.assertContains(res, "山田 太郎さんが送信済み")
        self.assertEqual(DailyReport.objects.filter(date=DAY, location=LOC).count(), 1)
        self.assertEqual(self.report().submitted_by, self.other)
        self.assertFalse(self.report().entries.exists())

    def test_other_sent_between_display_and_lock(self):
        DailyReport.objects.create(date=DAY, location=LOC, total_revenue=0, submitted_by=self.other)
        with self.hide_report_from_first_checks(1):
            res = self.post(self.iida)
        self.assertContains(res, "山田 太郎さんが送信済み")
        self.assertFalse(self.report().entries.exists())

    def test_simultaneous_double_tap_by_self_overwrites(self):
        DailyReport.objects.create(date=DAY, location=LOC, total_revenue=0, submitted_by=self.iida)
        with self.hide_report_from_first_checks(2):
            res = self.post(self.iida)
        self.assertEqual(res.status_code, 302)
        self.assertEqual(self.report().entries.get(product_no=1).remaining_number, 3)

    # 8
    def test_legacy_report_owner_by_name(self):
        # 名前が登録ユーザーと一致しない担当者はクエストの保存後処理が落ちる（既存の不具合・別件）ので、シグナルを通さず作る
        DailyReport.objects.bulk_create([DailyReport(date=DAY, location=LOC, total_revenue=0, person_in_charge="飯田　花子")])
        res = self.post(self.iida, action="display")
        self.assertContains(res, "送信すると上書き")
        self.post(self.iida)
        self.assertEqual(self.report().submitted_by, self.iida)
        self.assertEqual(DailyReportOverwrite.objects.count(), 1)

    def test_legacy_report_other_name_refused(self):
        # 名前が登録ユーザーと一致しない担当者はクエストの保存後処理が落ちる（既存の不具合・別件）ので、シグナルを通さず作る
        DailyReport.objects.bulk_create([DailyReport(date=DAY, location=LOC, total_revenue=0, person_in_charge="佐藤 一郎")])
        res = self.post(self.iida)
        self.assertContains(res, "佐藤 一郎さんが送信済み")
        self.assertIsNone(self.report().submitted_by)
