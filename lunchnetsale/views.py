# lunchnetsale/views.py
from django.shortcuts import render, redirect, get_object_or_404
from datetime import datetime, timedelta, date
from django.contrib.auth import authenticate, login, logout
from django.contrib import messages
from django.core.management import call_command
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, HttpResponseRedirect
from .forms import UploadFileForm, UploadMenuForm, UploadItemQuantityForm, ProductForm, DailyReportForm, DailyReportEntryForm, TimeForm, ShiftRequestForm
import pandas as pd
from sales.item_quantity_edit import allocation_columns as iq_allocation_columns, editable_dates as iq_editable_dates
from sales.item_quantity_import import is_business_day, next_business_day, parse_item_quantity_workbook, save_item_quantities
from sales.models import ItemQuantityUpload
from sales.pricing import PriceBook, is_bento, known_codes, pattern_of
from sales.menu_names import names_on
from sales.price_admin import assignable_patterns
from sales import daily_report_calc as drc
from sales import daily_questions_form as dqf
from sales.discounts import SERVICE_FLAT_LABEL, legacy_lines, save_lines
from django.utils.http import url_has_allowed_host_and_scheme
from sales.models import DiscountItem
from sales.models import AllocationExtra, AllocationLayout, CarpoolRoute, SalesLocation, Product, ItemQuantity, DailyReport, DailyReportEntry, CustomUser, OthersItem, ShiftRequest, Holiday, UserMenuPermission, ReportMessage, CustomStamp
from orders.models import Order, OrderItem, OrderExtraItem
import openpyxl
from django.db.models import Sum, Max, Count, Avg, Q
from django.utils.dateparse import parse_date, parse_time
from django.utils.dateformat import format
from django.utils import timezone
from collections import defaultdict
from django.http import JsonResponse
from django.urls import reverse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_POST
import csv
import re
import calendar
from calendar import monthrange
from dateutil.relativedelta import relativedelta
from django.utils.timezone import make_aware
import logging
from django.contrib.auth import get_user_model
from datetime import datetime
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.contrib.auth.forms import UserCreationForm
from django.views.decorators.http import require_POST
import json
from django import forms
from django.db.models import OuterRef, Subquery
import calendar as django_calendar  # Pythonの標準ライブラリからインポート
import qrcode
from io import BytesIO
import base64
from .forms import ShiftSubmissionForm
from datetime import date as dt_date
from django.contrib.admin.views.decorators import staff_member_required
from django.utils.timezone import now
import urllib.parse
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from sales import daily_report_guard as drg
from .utils import is_report_owner
from sales.permissions import menu_permission_required

# モジュール共通ロガー（C8: print()を廃しログ出力に一元化）
logger = logging.getLogger(__name__)

@login_required
def my_page(request):
    user = request.user  # 現在ログインしているユーザーを取得
    submitted_shifts = ShiftRequest.objects.filter(user=user).order_by('date')  # 提出済みシフトを取得
        # 会社の休日を取得
    holidays = Holiday.objects.values_list('date', flat=True)
    holidays_json = json.dumps([str(holiday) for holiday in holidays])  # JSON形式に変換

    # 変更不可日を判定（5日と20日）
    today = dt_date.today()
    can_edit_shifts = today.day <= 5 or today.day <= 20

    # 勤怠用QRコードの生成
    qr = qrcode.make(request.user.username)
    buffer = BytesIO()
    qr.save(buffer, format="PNG")
    qr_code = base64.b64encode(buffer.getvalue()).decode()

    return render(request, 'mypage.html', {
        'shifts': submitted_shifts,
        'can_edit_shifts': can_edit_shifts,  # 変更可能かどうかをテンプレートに渡す
        'qr_code': qr_code,
        'holidays_json':holidays_json,
    })

@login_required
def submit_shift(request):
    user = request.user
    today = dt_date.today()

    # 会社の休日を取得
    holidays = Holiday.objects.values_list('date', flat=True)
    holidays_json = json.dumps([str(holiday) for holiday in holidays])  # JSON形式に変換

    if request.method == "POST":
        logger.debug("POSTデータ: %s", request.POST)
        form = ShiftSubmissionForm(request.POST)
        form.initial['user'] = user  # バリデーション用にユーザー情報をセット

        if form.is_valid():
            shift_requests = []

            for date, is_off in form.cleaned_data.items():
                logger.debug("%s の is_off: %s", date, is_off)
                if date.startswith("status_"):
                    shift_date = dt_date.fromisoformat(date.replace("status_", ""))

                    shift_requests.append(
                        ShiftRequest(
                            user=user,
                            first_name=user.first_name,
                            last_name=user.last_name,
                            date=shift_date,
                            is_off=is_off,
                            comment=request.POST.get('message', ''),
                        )
                    )

                    # 既存データのチェック
                    if ShiftRequest.objects.filter(user=user, date=shift_date).exists():
                        messages.error(request, f"{shift_date} からのシフトは既に送信されています。\nマイページのシフト編集から変更してください。")
                        return redirect('submit_shift')

            if shift_requests: 
                ShiftRequest.objects.bulk_create(shift_requests)  # まとめて保存
                messages.success(request, "シフト希望が送信されました")
                return redirect("mypage")
            else:
                messages.error(request, "エラーがあります。")
    
    else:
        form = ShiftSubmissionForm()

    return render(request, 'submit_shift.html', {
        'form': form,
        'today': today,
        'holidays_json': holidays_json,  # JavaScript に休日データを渡す
    })

@login_required
def edit_shift(request):
    today = dt_date.today()
    # 編集可能かどうかを判定
    can_edit_shifts = today.day <= 5 or (today.day > 5 and today.day <= 20)

    # 会社の休日を取得
    holidays = Holiday.objects.values_list('date', flat=True)
    holidays_json = json.dumps([str(holiday) for holiday in holidays])  # JSON形式に変換

    if request.method == 'POST':
        if not can_edit_shifts:
            messages.error(request, "シフトの締切日を過ぎているため、編集できません。")
            return redirect('mypage')
        
        holidays_json = json.dumps([str(holiday) for holiday in holidays])  # JSON形式に変換

        # ユーザーの全シフトを取得
        shifts = ShiftRequest.objects.filter(user=request.user)
        # コメントをPOSTデータから取得
        comment = request.POST.get('comment')  # 同じコメントを全シフトに適用
        for shift in shifts:
            # POSTデータから対応するシフトに関連する情報を取得
            shift_status = request.POST.get(f'shift_{shift.id}')  # チェックボックスの値を取得

            # 'shift_status' が 'on' の場合は休み希望、そうでなければ出勤に設定
            if shift_status == 'on':
                shift.is_off = True
            else:
                shift.is_off = False

            # コメントを更新
            shift.comment = comment  # すべてのシフトに同じコメントを設定

            # 変更を保存
            shift.save()
        messages.success(request, "シフト希望が編集されました")
        return redirect('mypage')  # 編集後、マイページにリダイレクト

    # GETリクエストのときは、ユーザーのシフトを表示
    shifts = ShiftRequest.objects.filter(user=request.user)  # ユーザーのシフトを取得
    return render(request, 'edit_shift.html', {
        'shifts': shifts,
        'holidays_json': holidays_json,  # JavaScript に休日データを渡す
    })

@staff_member_required
def shift_settings(request):
    today = now().date()
    
    # URLのパラメータから年月を取得（デフォルトは今月）
    year = request.GET.get("year", today.year)
    month = request.GET.get("month", today.month)
    
    try:
        year = int(year)
        month = int(month)
    except ValueError:
        year = today.year
        month = today.month

    # 表示する月の開始・終了日
    start_date = datetime(year, month, 1).date()
    if month == 12:
        end_date = datetime(year + 1, 1, 1).date() - timedelta(days=1)
    else:
        end_date = datetime(year, month + 1, 1).date() - timedelta(days=1)

    # 既存の休日を取得
    existing_holidays = {holiday.date for holiday in Holiday.objects.filter(date__range=[start_date, end_date])}

    # カレンダー用データを作成
    calendar_data = []
    current_date = start_date
    while current_date <= end_date:
        calendar_data.append({
            'date': current_date,
            'is_weekend': current_date.weekday() in [5, 6],  # 土日
            'is_holiday': current_date in existing_holidays  # 既存の休日
        })
        current_date += timedelta(days=1)

    # 前後の月
    prev_month = (year, month - 1) if month > 1 else (year - 1, 12)
    next_month = (year, month + 1) if month < 12 else (year + 1, 1)

    if request.method == "POST":
        # 選択された休日データを取得
        selected_dates = request.POST.getlist("holiday_dates")
        new_holidays = set(datetime.strptime(x, "%Y-%m-%d").date() for x in selected_dates)

        # 現在の休日を更新
        Holiday.objects.filter(date__range=[start_date, end_date]).exclude(date__in=new_holidays).delete()
        for date in new_holidays:
            Holiday.objects.get_or_create(date=date)

        messages.success(request, "カレンダーの設定を変更しました。")
        return redirect(request.path + f"?year={year}&month={month}")

    return render(request, "shift_settings.html", {
        "calendar_data": calendar_data,
        "current_month": start_date,
        "prev_month": prev_month,
        "next_month": next_month,
    })


@staff_member_required
def shift_request_list(request):
    # ユーザーごとに最新のShiftRequestを取得
    latest_shifts = ShiftRequest.objects.values('user').annotate(latest_submission=Max('submitted_at'))
    # 最新のShiftRequestの詳細情報を取得
    shifts = ShiftRequest.objects.filter(submitted_at__in=[entry['latest_submission'] for entry in latest_shifts])



    return render(request, 'shift_request_list.html', {'shifts': shifts})

@staff_member_required
def shift_request_detail(request, pk):
    shift_request = get_object_or_404(ShiftRequest, pk=pk)
    # 会社の休日を取得
    holidays = Holiday.objects.values_list('date', flat=True)
    holidays_json = json.dumps([str(holiday) for holiday in holidays])  # JSON形式に変換

    # シフトリクエストの詳細情報を取得
    user = shift_request.user
    shifts = ShiftRequest.objects.filter(user=user).order_by('date')

    return render(request, 'shift_request_detail.html', {
        'shift_request': shift_request,
        'shifts': shifts,
        'holidays_json': holidays_json,  # JavaScript に休日データを渡す
    })



@staff_member_required
def export_shift_request(request):
    shifts = ShiftRequest.objects.all()  # すべてのShiftRequestを取得
    response = HttpResponse(content_type='text/csv')
    response['Content-Disposition'] = 'attachment; filename="shift_requests.csv"'
    writer = csv.writer(response)
    
    # CSVヘッダー
    writer.writerow(['名前', '日付', '出勤状態', '伝言'])

    # CSVデータ
    for shift in shifts:
        writer.writerow([f"{shift.last_name} {shift.first_name}", shift.date, '休み' if shift.is_off else '出勤', shift.comment])

    return response


def csrf_failure_view(request, reason=""):
    """送信フォームの合言葉（CSRF）が合わなかったとき。

    原因の多くは「放置」ではなく、ログインの二度押し（1回目で合言葉が新しくなる）や、
    LINE内ブラウザで古い画面が復元されたこと。状況ごとに次にやることを出し分ける。
    """
    path = request.path
    if path == reverse('login'):
        if request.user.is_authenticated:
            # 二度押しの2回目。1回目でログインできているので、エラーを出さずにそのまま中へ
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()},
                                                            require_https=request.is_secure()):
                return redirect(next_url)
            return redirect(_post_login_destination(request.user))
        context = {
            'title': 'もう一度ログインしてください',
            'message': 'ログイン画面の有効期限が切れていました。\n3秒後にログイン画面を開き直します。',
            'refresh_url': reverse('login'), 'link_url': reverse('login'), 'link_label': 'ログイン画面を開く',
        }
    elif path.startswith('/stamp/'):
        # お客様向け。サイトのトップ（/）はLIFFの入口でページが無いので、そこへは飛ばさない
        context = {
            'title': '画面を開き直してください',
            'message': 'お手数ですが、LINEのトーク画面のメニューから\nもう一度スタンプカードを開いてください。',
        }
    elif request.user.is_authenticated:
        # 自動で移動すると入力した内容が消えるので、戻るボタンで入力を残したまま再送信してもらう
        context = {
            'title': '送信できませんでした',
            'message': '画面の有効期限が切れていたため、内容は保存されていません。\n前の画面に戻って、もう一度送信してください。',
            'back': True, 'link_url': reverse('dashboard'), 'link_label': 'トップへ',
        }
    else:
        context = {
            'title': 'ログインが切れました',
            'message': 'もう一度ログインしてから、操作をやり直してください。',
            'link_url': f"{reverse('login')}?next={urllib.parse.quote(path)}", 'link_label': 'ログイン画面を開く',
        }
    return render(request, 'csrf_failure.html', context, status=403)


def _post_login_destination(user):
    """ログイン後の遷移先URL名を返す。

    製造(LF)・食堂スタッフは勤怠マイページへ着地させ、それ以外（役員・社員・
    販売員・既存の販売システム利用者）は従来どおりダッシュボードへ。
    """
    from attendance.services import get_active_staff
    from attendance.models import COMPANY_LF

    staff = get_active_staff(user)
    if staff and (staff.company == COMPANY_LF or staff.business_unit == "cafeteria"):
        return "attendance:mypage"
    return "dashboard"


@never_cache
def login_view(request):
    User = get_user_model()

    if request.method == 'POST':
        username = request.POST['username']
        password = request.POST['password']
        logger.info(f'Trying to authenticate user: {username}')

        # ユーザーが存在するか確認
        try:
            user = User.objects.get(username=username)
            logger.info(f'User found: {user.username}')
        except User.DoesNotExist:
            logger.error(f'User not found: {username}')
            messages.error(request, 'ユーザーが存在しません')
            return render(request, 'login.html')

        # 認証を試行
        user = authenticate(request, username=username, password=password)
        if user is not None:
            login(request, user)
            # セッション有効期限をロール別に設定（最終操作からの放置時間）
            # 管理者は機微情報を扱うため短め、一般スタッフは個人スマホ前提で長め
            if user.is_staff or user.is_superuser:
                request.session.set_expiry(24 * 60 * 60)        # 管理者: 24時間
            else:
                request.session.set_expiry(30 * 24 * 60 * 60)   # 一般: 30日
            # Excelの「メニュー送信」などから確認画面を開いたとき、ログイン後にそのページへ戻す（同じサイト内だけ）
            next_url = request.POST.get('next') or request.GET.get('next')
            if next_url and url_has_allowed_host_and_scheme(next_url, allowed_hosts={request.get_host()},
                                                            require_https=request.is_secure()):
                return redirect(next_url)
            return redirect(_post_login_destination(user))
        elif not user_obj_active(username):
            messages.error(request, 'このアカウントは無効になっています。本部に連絡してください。')
        else:
            logger.error(f'Authentication failed for user: {username}')
            messages.error(request, 'ユーザー名またはパスワードが正しくありません')

    return render(request, 'login.html')

def user_obj_active(username):
    # 無効化されたスタッフに「パスワードが違う」と出すと何度も試して回線ごとロックされるので、理由を伝える
    return get_user_model().objects.filter(username=username, is_active=True).exists()


def locked_out_view(request):
    return render(request, 'axes/locked_out.html')

def logout_view(request):
    logout(request)
    messages.info(request, 'ログアウトしました。')  # メッセージを設定
    return redirect('login')  # リダイレクト先のURL名を指定

@login_required
def dashboard_view(request):

    # セッションの有効期限を確認
    if request.session.get_expiry_age() <= 0:  # セッション期限が切れている場合
        messages.warning(request, 'セッションの有効期限が切れました。再度ログインしてください。')
        request.session.flush()  # セッションデータをクリア
        return redirect('login')  # 'login' はログインページのURL名前付きルート

    today = datetime.today()#date(2025, 1, 15)

    context = {'today': today, **_build_day_dashboard(today.date())}

    return render(request, 'dashboard.html', context)


LARGE_RICE_PRODUCT_NO = 11  # 日計表の「大盛りごはん」のメニューNO
OTHER_ORDER_LABEL = 'その他(仕出し等)'


def _build_day_dashboard(target_date):
    """1日分のダッシュボード集計（サマリー/メニュー別/販売場所別）。販売(DailyReport)+受注(Order)を合算。
    受注の大盛り数は「大盛りごはん(NO11)」行にも加算する。"""
    daily_reports = DailyReport.objects.filter(date=target_date).order_by('location_no')
    daily_orders = Order.objects.filter(delivery_date=target_date)
    day_data = _aggregate_daily_performance(target_date, daily_reports, daily_orders)

    # 受注のメニュー別数量（商品NOで日計表と突合。商品未紐付けは「その他(仕出し等)」へ）
    order_items = OrderItem.objects.filter(order__in=daily_orders)
    order_menu = {}
    for row in (order_items.filter(product__isnull=False)
                .values('product__no', 'product_name')
                .annotate(qty=Sum('quantity'))):
        # 名前は受注に残したお届け日の名前（週の途中の名前変更に合わせる）
        entry = order_menu.setdefault(row['product__no'], {'name': row['product_name'], 'qty': 0})
        entry['qty'] += row['qty'] or 0
    large_qty = order_items.aggregate(v=Sum('quantity_large'))['v'] or 0
    entry = order_menu.setdefault(LARGE_RICE_PRODUCT_NO, {'name': '大盛りごはん', 'qty': 0})
    entry['qty'] += large_qty
    unlinked_order_qty = order_items.filter(product__isnull=True).aggregate(v=Sum('quantity'))['v'] or 0
    route_order_quantity = order_items.aggregate(v=Sum('quantity'))['v'] or 0

    # メニュー別の集計
    menu_summary = list(DailyReportEntry.objects.filter(report__date=target_date).values('product','product_no').annotate(
        total_quantity=Sum('quantity'),
        total_sales_quantity=Sum('sales_quantity'),
        total_remaining=Sum('remaining_number'),
        popular_count=Count('id', filter=Q(popular=True)),
        unpopular_count=Count('id', filter=Q(unpopular=True)),
    ).order_by('product_no'))
    for item in menu_summary:
        order_qty = order_menu.pop(item['product_no'], {}).get('qty', 0)
        item['total_quantity'] += order_qty
        item['total_sales_quantity'] += order_qty
    # 日計表に無いメニューの受注は新しい行として追加
    new_rows = [(no, entry['name'], entry['qty']) for no, entry in order_menu.items() if entry['qty'] > 0]
    if unlinked_order_qty > 0:
        new_rows.append(('', OTHER_ORDER_LABEL, unlinked_order_qty))
    for no, name, qty in new_rows:
        menu_summary.append({
            'product_no': no,
            'product': name,
            'total_quantity': qty,
            'total_sales_quantity': qty,
            'total_remaining': 0,
            'popular_count': 0,
            'unpopular_count': 0,
        })
    # NO昇順、「その他(仕出し等)」は最後
    menu_summary.sort(key=lambda item: (item['product_no'] == '', item['product_no'] or 0))
    for item in menu_summary:
        qty = item['total_quantity']
        item['waste_rate'] = (item['total_remaining'] / qty * 100) if qty > 0 else 0

    return {
        'total_quantity': int(day_data['total_quantity']),
        'total_revenue': int(day_data['total_revenue']),
        'total_sales_quantity': int(day_data['total_sales_quantity']),
        'total_remaining': int(day_data['total_remaining']),
        'formatted_waste_rate': f"{day_data['waste_rate']:.1f}%",
        'menu_summary': menu_summary,
        'report': daily_reports,
        'route_order_quantity': route_order_quantity,
    }

@menu_permission_required('can_view_upload')
def upload_view(request):
    if request.method == 'POST':
        location_form = UploadFileForm(request.POST, request.FILES)
        menu_form = UploadMenuForm(request.POST, request.FILES)
        item_quantity_form = UploadItemQuantityForm(request.POST, request.FILES)

        if 'location_file' in request.FILES and location_form.is_valid():
            file = request.FILES['location_file']
            wb = openpyxl.load_workbook(file)
            sheet = wb.active

            for row in sheet.iter_rows(min_row=2, values_only=True):
                no, name, type, price_type, service_name, service_price, direct_return = row
                # service_priceがNoneまたは空であればデフォルト値を設定
                if service_price is None or service_price == '':
                    service_price = 0  # デフォルト値を設定
                SalesLocation.objects.create(no=no, name=name, type=type, price_type=price_type, service_name=service_name, service_price=service_price, direct_return=direct_return)
            messages.success(request, '販売場所データがアップロードされました。')

        elif 'menu_file' in request.FILES and menu_form.is_valid():
            file = request.FILES['menu_file']
            wb = openpyxl.load_workbook(file)
            sheet = wb.active

            for row in sheet.iter_rows(min_row=2, values_only=True):
                no, week, name, price_A, price_B, price_C, container_type = row
                week = datetime.strptime(str(week), "%Y%m%d").date()

                # weekの重複チェック
                product_exists = Product.objects.filter(week=week, no=no).exists()
                if product_exists:
                    # 既存データがあれば、更新
                    product = Product.objects.get(week=week, no=no)
                    product.name = name
                    product.price_A = price_A
                    product.price_B = price_B
                    product.price_C = price_C
                    product.container_type = container_type
                    product.save()
                else:
                    # 新規作成
                    Product.objects.create(no=no, week=week, name=name, price_A=price_A, price_B=price_B, price_C=price_C, container_type=container_type)

            messages.success(request, 'メニューデータがアップロードされました。')

        elif 'item_quantity_file' in request.FILES and item_quantity_form.is_valid():
            # 自動送信APIと同じ検証。列ズレ・店名不一致があれば1件も保存しない（過去日はここからのみ可）
            parsed = parse_item_quantity_workbook(request.FILES['item_quantity_file'])
            if parsed.errors:
                ItemQuantityUpload.objects.create(
                    target_date=parsed.target_date, source="screen", ok=False, errors=parsed.errors,
                )
                for error in parsed.errors:
                    messages.error(request, error)
                return redirect('upload')
            saved = save_item_quantities(parsed)
            ItemQuantityUpload.objects.create(
                target_date=parsed.target_date, source="screen", ok=True, saved_count=saved,
                errors=parsed.warnings, two_men=parsed.two_men,
            )
            date = parsed.target_date
            messages.success(request, '持参数データがアップロードされました。')

            # 今日分の持参数なら出店状況ページへ即反映（8:00の定期更新より後に上げたケースの救済）。
            # 未来日分は翌朝8:00の Scheduler で反映されるので何もしない。
            if date == timezone.localdate():
                try:
                    call_command("publish_status_json")
                    messages.success(request, '出店状況ページへ反映を送りました（1〜2分で表示が更新されます）。')
                except Exception:
                    # 反映失敗は致命的ではない（持参数はDB保存済）。次回の publish で同期される。
                    logger.exception("持参数アップロード後の publish_status_json に失敗")
                    messages.warning(request, '出店状況ページへの反映に失敗しました。持参数は保存済みです。')

        else:
            messages.error(request, 'フォームにエラーがあります。')
    else:
        location_form = UploadFileForm()
        menu_form = UploadMenuForm()
        item_quantity_form = UploadItemQuantityForm()

    next_day = next_business_day(timezone.localdate())
    next_day_uploads = ItemQuantityUpload.objects.filter(target_date=next_day)
    return render(request, 'upload.html', {
        'location_form': location_form,
        'menu_form': menu_form,
        'item_quantity_form': item_quantity_form,
        'next_business_day': next_day,
        'next_day_last_ok': next_day_uploads.filter(ok=True).first(),
        'next_day_last_attempt': next_day_uploads.first(),
    })

# ヘルパー関数の定義
def safe_int(value, default=0, min_val=None, max_val=None):
    """POST値を安全に整数に変換する。範囲制限も可能。"""
    try:
        result = int(value)
    except (ValueError, TypeError):
        return default
    if min_val is not None and result < min_val:
        return min_val
    if max_val is not None and result > max_val:
        return max_val
    return result


def parse_value(value_str):
    """
    文字列形式の数値または割引額を数値に変換します。
    - 数値の場合、カンマを取り除いて整数に変換します。
    - 割引額の場合、'▲'、'±'、'+' の記号を処理して整数に変換します。
    """
    if not value_str:
        return 0

    # 割引額の前に付く記号を処理
    if value_str.startswith('▲'):
        # '▲'の場合、マイナス記号を追加して数値を変換
        value_str = '-' + value_str[1:]
    elif value_str[0] in '±+＋':
        # 画面の割引合計は全角の「＋」で表示している。読めずに0円で保存していた（2025年に485件）
        value_str = value_str[1:]

    # カンマを取り除く
    value_str = value_str.replace(',', '')

    # 数値に変換
    try:
        return int(value_str)
    except ValueError:
        # 数値に変換できない場合は0を返す
        return 0


@login_required
def daily_report_view(request):

    selected_person = ""
    # ログインユーザーのfirst_nameを取得
    selected_person = request.user.first_name if request.user.is_authenticated else ""
    logger.debug(f"Logged-in user's first name: {selected_person}")

    # 日付と販売場所の取得
    dates = ItemQuantity.objects.values_list('target_date', flat=True).distinct().order_by('-target_date')[:3]
    locations = SalesLocation.objects.all().order_by('no')
    others_item = OthersItem.objects.all() 
    weather_options = ["快晴", "晴れ", "くもり", "雨", "大雨", "雪"]
    temp_options = ["猛暑", "暑い", "ちょうどいい", "涼しい", "寒い",'極寒']

    # 初期化
    selected_date = None
    selected_location = None
    selected_weather = []
    selected_temp = []
    item_data = []
    service = None



    if request.method == 'POST':
        action = request.POST.get('action') # ボタンを判断する。
        logger.debug("送信されたPOSTデータ（アクション: %s）", action)
        selected_date = request.POST.get('date')
        selected_location = request.POST.get('location')
        selected_person = request.POST.get('担当者',  f"{request.user.last_name} {request.user.first_name}")
        logger.debug("送信される担当者名: %s", selected_person)
        selected_weather = request.POST.getlist('weather')
        selected_temp = request.POST.getlist('temp')

        # 売上関連のデータ（safe_intで型安全に変換）
        total_quantity = safe_int(request.POST.get('total_quantity', 0), min_val=0)
        total_sales_quantity = safe_int(request.POST.get('total_sales_quantity', 0), min_val=0)
        total_remaining = safe_int(request.POST.get('total_remaining', 0), min_val=0)
        total_sales = parse_value(request.POST.get('total_sales', 0))
        total_revenue = parse_value(request.POST.get('total_revenue', 0))
        sales_price_quantity_1 = request.POST.get('sales_price_quantity_1',0)
        sales_price_quantity_2 = request.POST.get('sales_price_quantity_2',0)
        sales_price_quantity_3 = request.POST.get('sales_price_quantity_3',0)

        # その他の売上関連のデータ
        others_sales_1 = request.POST.get('selected_item_1', '')
        others_price1 = safe_int(request.POST.get('others_price1', 0), min_val=0)
        others_sales_quantity1 = safe_int(request.POST.get('others_sales_quantity1', 0), min_val=0)
        others_sales_2 = request.POST.get('selected_item_2', '')
        others_price2 = safe_int(request.POST.get('others_price2', 0), min_val=0)
        others_sales_quantity2 = safe_int(request.POST.get('others_sales_quantity2', 0), min_val=0)
        total_others_sales = parse_value(request.POST.get('total_others_sales', 0))

        # 割引関連のデータ（safe_intで型安全に変換）
        no_rice_quantity = safe_int(request.POST.get('no_rice_quantity', 0), min_val=0)
        extra_rice_quantity = safe_int(request.POST.get('extra_rice_quantity', 0), min_val=0)
        coupon_type_600 = safe_int(request.POST.get('coupon_type_600', 0), min_val=0)
        coupon_type_700 = safe_int(request.POST.get('coupon_type_700', 0), min_val=0)
        coupon_type_750 = safe_int(request.POST.get('coupon_type_750', 0), min_val=0)
        discount_50 = safe_int(request.POST.get('discount_50', 0), min_val=0)
        discount_100 = safe_int(request.POST.get('discount_100', 0), min_val=0)
        # 割引関連のデータ(サービス)
        service_name = request.POST.get('service_name', 0)
        service_price = request.POST.get('service_price', 0)
        service_type_600 = safe_int(request.POST.get('service_type_600', 0), min_val=0)
        service_type_700 = safe_int(request.POST.get('service_type_700', 0), min_val=0)
        service_type_750 = safe_int(request.POST.get('service_type_750', 0), min_val=0)
        service_type_100 = safe_int(request.POST.get('service_type_100', 0), min_val=0)
        total_discount = parse_value(request.POST.get('total_discount', '0'))

        # 売上金関連のデータ（safe_intで型安全に変換）
        paypay = safe_int(request.POST.get('paypay', 0), min_val=0)
        digital_payment = safe_int(request.POST.get('digital_payment', 0), min_val=0)
        cash = safe_int(request.POST.get('cash', 0), min_val=0)
        sales_difference = parse_value(request.POST.get('sales_difference', '0'))

        # 時間データの取得
        departure_time = request.POST.get('departure_time')
        arrival_time = request.POST.get('arrival_time')
        opening_time = request.POST.get('opening_time')
        sold_out_time = request.POST.get('sold_out_time')
        closing_time = request.POST.get('closing_time')

        # 経費関連のデータ（safe_intで型安全に変換）
        gasolin = safe_int(request.POST.get('gasolin', 0), min_val=0)
        highway = safe_int(request.POST.get('highway', 0), min_val=0)
        parking = safe_int(request.POST.get('parking', 0), min_val=0)
        part = safe_int(request.POST.get('part', 0), min_val=0)
        others = safe_int(request.POST.get('others', 0), min_val=0)

        # 情報関連のデータ
        comment = request.POST.get('comment', '')
        food_count_setting = request.POST.get('food_count_setting', '')

        # 日付と販売場所に基づいてデータを取得
        item_quantities = ItemQuantity.objects.filter(
            target_date=selected_date,
            sales_location__name=selected_location
        ).select_related('product', 'sales_location')


        try:
            service = SalesLocation.objects.get(name=selected_location)
        except SalesLocation.DoesNotExist:
            messages.error(request, f'販売所「{selected_location}」が見つかりません。', extra_tags='alert alert-danger')
            return redirect('daily_report')
        logger.debug("サービス情報: %s (%s円)", service.service_name, service.service_price)
        
        # 商品の情報を取得
        products = Product.objects.filter(
            no__in=item_quantities.values_list('product__no', flat=True),
            itemquantity__target_date=selected_date  # target_dateを条件に追加
        )
        logger.debug("item_quantities count: %d", item_quantities.count())
        
        # 商品情報を辞書にまとめる
        product_data = {
            product.no: product for product in products
        }
        # 週の途中でメニュー名が変わっていれば、その日の名前を出す（日計表にはこの名前で残る）
        day_names = names_on(list(products), parse_date(selected_date) if selected_date else None)

        # 各商品の持参数を計算
        item_data = []
        unique_prices = set()  # ユニークな価格を格納するセット
        price_book = PriceBook(selected_date)
        codes = known_codes()
        for item in item_quantities:
            product = product_data.get(item.product.no)
            if product:
                # 販売所の価格パターン×日付で値段を決める（パターン不明の販売所は0円）
                price = price_book.price(product, pattern_of(item.sales_location, codes=codes))

                unique_prices.add(price)  # ユニークな価格を追加

                item_data.append({
                    'menu_no': product.no,
                    'menu_name': day_names.get(product.id, product.name),
                    'price': price,
                    'quantity': item.quantity,
                    'remaining': item.quantity,
                    'total_sales': 0,
                    'is_bento': is_bento(product),
                })
        # unique_pricesをリストに変換し、降順にソート
        unique_prices = sorted(list(unique_prices), reverse=True)

        # menu_noでソート
        item_data = sorted(item_data, key=lambda x: x['menu_no'])

        # 割引欄はその日の割引項目と、この販売所で売る弁当の値段から作る（金額をコードに書かない）
        report_date = parse_date(selected_date) if selected_date else None
        bento_prices = sorted({it['price'] for it in item_data if it['is_bento'] and it['price'] > 0}, reverse=True)
        discount_fields = drc.input_fields(report_date, service, bento_prices) if report_date else []

        def form_page(sent_status, restore_draft=False):
            return render(request, 'daily_report.html', {
                'dates': dates,
                'locations': locations,
                'item_data': item_data,
                'selected_date': selected_date,
                'selected_location': selected_location,
                'selected_person': selected_person,
                'selected_weather': selected_weather,
                'weather_options': weather_options,
                'temp_options': temp_options,
                'selected_temp': selected_temp,
                'othersitem': others_item,
                'service': service,
                'comment': comment,
                'food_count_setting': food_count_setting,
                'unique_prices': unique_prices,
                'sent_status': sent_status,
                'restore_draft': restore_draft,
                **(dqf.input_context(service, report_date) if report_date else {}),
                **_stamp_coupon_context(service, report_date),
                **_discount_context(service, discount_fields, bento_prices, [
                    drc.EntryRow(it['menu_no'], it['price'], it['quantity'], it['quantity'],
                                 is_large=not it['is_bento'])
                    for it in item_data
                ]),
            })

        def refused(sent_status):
            # 入力はフォーム送信の直前に端末へ一時保存してあるので、画面を戻したら自動で復元させる
            messages.error(request, sent_status.refusal, extra_tags='alert alert-danger')
            return form_page(sent_status, restore_draft=True)

        def same_day_location():
            return DailyReport.objects.filter(date=report_date, location=selected_location)

        # 日付と販売場所に基づいて既存のDailyReportを取得または作成
        if action == 'send':
            logger.debug("送信処理開始: 担当者=%s", selected_person)
            
            # 既存のレポートを確認
            existing_report = DailyReport.objects.filter(
                date=parse_date(selected_date),
                location=selected_location
            ).first()
            
            # confirmedがTrueの場合は処理を中止
            if existing_report and existing_report.confirmed:
                messages.error(request, f'この日付（{selected_date}）の{selected_location}の日計表は既に集計済みのため、送信できません。', extra_tags='alert alert-danger')
                return redirect('daily_report')
            early = drg.status_for(request.user, existing_report)
            if early and early.blocked:
                return refused(early)

            # 画面に出した割引欄と、送信時に作り直した欄が食い違う＝表示後に日付・販売所を変えた
            if _is_legacy_discount_form(request.POST):
                discount_lines = _legacy_form_lines(DailyReport(
                    date=report_date, service_name=service_name or '', service_price=service_price or 0,
                    no_rice_quantity=no_rice_quantity, extra_rice_quantity=extra_rice_quantity,
                    discount_50=discount_50, discount_100=discount_100,
                    coupon_type_600=coupon_type_600, coupon_type_700=coupon_type_700, coupon_type_750=coupon_type_750,
                    service_type_600=service_type_600, service_type_700=service_type_700,
                    service_type_750=service_type_750, service_type_100=service_type_100,
                ), selected_date, selected_location)
            else:
                discount_lines = drc.read_quantities(discount_fields, request.POST)
            if _has_unknown_discount_input(request.POST, discount_fields):
                messages.error(request, '日付か販売所が「データを表示」のときと変わっています。「データを表示」を押し直してから送信してください。',
                               extra_tags='alert alert-danger')
                return redirect('daily_report')

            # 合計はサーバーで計算し直す（画面のJSが古くても正しい値を残す）
            rows = [
                drc.EntryRow(it['menu_no'], it['price'],
                             safe_int(request.POST.get(f'quantity_{it["menu_no"]}', 0), min_val=0),
                             safe_int(request.POST.get(f'remaining_{it["menu_no"]}', 0), min_val=0),
                             is_large=not it['is_bento'])
                for it in item_data
            ]
            calc = drc.totals(
                rows, others_price1 * others_sales_quantity1 + others_price2 * others_sales_quantity2,
                discount_lines, [paypay, digital_payment, cash],
            )
            _log_if_client_totals_differ(selected_date, selected_location, calc, {
                'total_discount': total_discount, 'total_revenue': total_revenue, 'sales_difference': sales_difference,
            })
            total_quantity = calc['total_quantity']
            total_remaining = calc['total_remaining']
            total_sales_quantity = calc['total_sales_quantity']
            total_others_sales = calc['total_others_sales']
            total_discount = calc['total_discount']
            total_revenue = calc['total_revenue']
            sales_difference = calc['sales_difference']
            sales_price_quantity_1 = calc['sales_price_quantity_1']
            sales_price_quantity_2 = calc['sales_price_quantity_2']
            sales_price_quantity_3 = calc['sales_price_quantity_3']
            legacy = drc.legacy_values(discount_lines, report_date)
            no_rice_quantity = legacy['no_rice_quantity']
            extra_rice_quantity = legacy['extra_rice_quantity']
            discount_50 = legacy['discount_50']
            discount_100 = legacy['discount_100']
            coupon_type_600 = legacy['coupon_type_600']
            coupon_type_700 = legacy['coupon_type_700']
            coupon_type_750 = legacy['coupon_type_750']
            service_type_600 = legacy['service_type_600']
            service_type_700 = legacy['service_type_700']
            service_type_750 = legacy['service_type_750']
            service_type_100 = legacy['service_type_100']
            if drc.service_mode(service):
                service_price = service.service_price
            rows_by_no = {row.product_no: row for row in rows}

            header = {
                'location_no':service.no,
                'person_in_charge': selected_person,
                'weather': ','.join(selected_weather),
                'temp': ','.join(selected_temp),
                'total_quantity': total_quantity,
                'sales_price_quantity_1': sales_price_quantity_1,
                'sales_price_quantity_2': sales_price_quantity_2,
                'sales_price_quantity_3': sales_price_quantity_3,
                'total_sales_quantity': total_sales_quantity,
                'total_remaining': total_remaining,
                'total_revenue': total_revenue,
                'others_sales_1': others_sales_1,
                'others_price1': others_price1,
                'others_sales_quantity1': others_sales_quantity1,
                'others_sales_2': others_sales_2,
                'others_price2': others_price2,
                'others_sales_quantity2': others_sales_quantity2,
                'total_others_sales': total_others_sales,
                'no_rice_quantity': no_rice_quantity,
                'extra_rice_quantity': extra_rice_quantity,
                'coupon_type_600': coupon_type_600,
                'coupon_type_700': coupon_type_700,
                'coupon_type_750': coupon_type_750,
                'discount_50': discount_50,
                'discount_100': discount_100,
                'service_name': service_name,
                'service_price': service_price,
                'service_type_600': service_type_600,
                'service_type_700': service_type_700,
                'service_type_750': service_type_750,
                'service_type_100': service_type_100,
                'total_discount': total_discount,
                'paypay': paypay,
                'digital_payment': digital_payment,
                'cash': cash,
                'sales_difference': sales_difference,
                'departure_time': departure_time if departure_time else None,
                'arrival_time': arrival_time if arrival_time else None,
                'opening_time': opening_time if opening_time else None,
                'sold_out_time': sold_out_time if sold_out_time else None,
                'closing_time': closing_time if closing_time else None,
                'gasolin': gasolin,
                'highway': highway,
                'parking': parking,
                'part': part,
                'others': others,
                'comments': comment,
                'food_count_setting': food_count_setting,
                'submitted_by': request.user,
                **dqf.answer_fields(request.POST, service, report_date, total_sales_quantity,
                                    total_remaining, sold_out_time, user=request.user),
            }
            sent_at = timezone.now()

            # C7: ヘッダ・明細・古エントリ削除をまとめてトランザクション保存。
            # 行ロックで「表示〜送信の間に別の人が送った」を止め、ロックできる行が無い同時の初回送信は一意制約で止める
            # （update_or_create は一意制約違反を「既存を更新」に切り替えてしまうので使わない）
            try:
                with transaction.atomic():
                    report = same_day_location().select_for_update().first()
                    created = False
                    if report is None:
                        try:
                            with transaction.atomic():
                                report = DailyReport.objects.create(
                                    date=report_date, location=selected_location,
                                    first_submitted_at=sent_at, last_submitted_at=sent_at, **header,
                                )
                                created = True
                        except IntegrityError:
                            report = same_day_location().select_for_update().first()
                    if not created:
                        status = drg.status_for(request.user, report)
                        if status.blocked:
                            raise _SendRefused(status)
                        drg.keep_copy(report, request.user)
                        for field, value in header.items():
                            setattr(report, field, value)
                        report.last_submitted_at = sent_at
                        report.save()
                    _save_report_details(report, item_data, rows_by_no, request.POST, discount_lines,
                                         selected_location, report_date)
            except _SendRefused as stop:
                return refused(stop.status)
        else:
            return form_page(drg.status_for(request.user, same_day_location().select_related('submitted_by').first()))

        # クエスト演出キューに未読データがあれば演出ページへ、なければ完了ページへ
        if request.user.is_authenticated:
            from quest.models import CelebrationQueue
            has_celebration = CelebrationQueue.objects.filter(
                user=request.user,
                is_read=False,
            ).exists()
            if has_celebration:
                from django.urls import reverse as url_reverse
                return redirect(url_reverse('quest:celebration'))
        return redirect('submission_complete')  # 完了ページにリダイレクト

    return render(request, 'daily_report.html', {
        'dates': dates,
        'locations': locations,
        'weather_options': weather_options,
        'temp_options': temp_options,
        'item_data': item_data,
        'service': service,
        'selected_person': selected_person  # first_nameを渡す
    })


class _SendRefused(Exception):
    def __init__(self, status):
        super().__init__(status.refusal)
        self.status = status


def _save_report_details(report, item_data, rows_by_no, post, discount_lines, selected_location, report_date):
    """日計表の明細・割引明細・明日以降の予定を、送信した内容で置き換える。"""
    processed_product_nos = []
    for item in item_data:
        row = rows_by_no[item['menu_no']]
        DailyReportEntry.objects.update_or_create(
            report=report,
            product_no=item.get('menu_no', 0),
            defaults={
                'product': item.get('menu_name', ''),
                'quantity': row.quantity,
                'sales_quantity': row.sales_quantity,
                'remaining_number': row.remaining,
                'total_sales': row.total_sales,
                'unit_price': item['price'],
                'sold_out': post.get(f'sold_out_{item["menu_no"]}', 'off') == 'on',
                'popular': post.get(f'popular_{item["menu_no"]}', 'off') == 'on',
                'unpopular': post.get(f'unpopular_{item["menu_no"]}', 'off') == 'on'
            }
        )
        processed_product_nos.append(item.get('menu_no', 0))
    # 現在のitem_dataに存在しない古いエントリを削除
    report.entries.exclude(product_no__in=processed_product_nos).delete()
    save_lines(report, discount_lines)
    dqf.save_plans_and_events(report, post, selected_location, report_date)


def _stamp_coupon_context(location, report_date, open_details=False):
    """日計表の割引に出す「スタンプカードのクーポン」（見せるだけ）。失敗しても日計表は止めない。"""
    if location is None or report_date is None:
        return {}
    from stamps.services import coupons_used_at
    base = {'sc_date_label': dqf.day_label(report_date), 'sc_open': open_details}
    try:
        data = coupons_used_at(location, report_date)
    except Exception:
        logger.exception("スタンプのクーポン集計に失敗: %s %s", location, report_date)
        return {**base, 'stamp_coupons': {'error': True}}
    return {**base, 'stamp_coupons': data} if data is not None else {}


def _discount_context(location, fields, bento_prices, rows, note='', layout='input'):
    """日計表の割引欄・値段ごとの販売数のテンプレート用の値（入力フォーム・編集画面で共通）。
    layout='edit' は編集画面のほかのセクションと同じ見た目（ラベル「〜:」・横並び）で出す。"""
    mode = drc.service_mode(location) if location else None
    return {
        'discount_layout': layout,
        'discount_edit_rows': drc.edit_rows(fields),
        'discount_groups': drc.grouped(fields),
        'discount_signature': drc.signature(fields),
        'discount_note': note,
        'price_rows': drc.price_summary(rows),
        'service_mode': mode,
        'service_label': f"{location.service_name} {int(location.service_price)}円" if mode else '',
        'bento_prices_missing': not bento_prices,
    }


def _is_legacy_discount_form(post):
    """デプロイ前から開いていた古い画面からの送信か（新しい画面にだけ discount_signature がある）。"""
    return 'discount_signature' not in post


def _legacy_form_lines(report_like, date, location):
    """古い画面の旧カラム（coupon_type_700 など）から割引明細を作る。入れた割引を0にしないため。"""
    logger.warning("日計表 %s %s：古い画面から送信されたため、旧カラムから割引を読み取りました", date, location)
    return legacy_lines(report_like)


def _has_unknown_discount_input(post, fields):
    """作り直した割引欄にない名前で、1個以上入っている欄があるか。"""
    known = {f.name for f in fields}
    for name, value in post.items():
        if name.startswith('disc_') and name not in known and safe_int(value, min_val=0) > 0:
            return True
    return False


def _log_if_client_totals_differ(date, location, calc, client):
    diffs = {k: (client[k], calc[k]) for k in client if int(client[k] or 0) != int(calc[k])}
    if diffs:
        logger.warning("日計表 %s %s：画面の合計とサーバー計算が違うためサーバーの値で保存（画面, サーバー）=%s",
                       date, location, diffs)


@login_required
def submission_complete_view(request):
    return render(request, 'submission_complete.html')


# DailyReportリストを表示するビュー
@menu_permission_required('can_view_daily_report_list')
def daily_report_list(request):
    search_date_start = request.GET.get('search_date_start', '')
    search_date_end = request.GET.get('search_date_end', '')
    search_location = request.GET.get('search_location', '')
    search_person = request.GET.get('search_person', '')

    daily_reports = DailyReport.objects.all()

    if search_date_start and search_date_end:
        # 範囲指定でフィルタリング
        daily_reports = daily_reports.filter(date__range=[search_date_start, search_date_end])
    if search_location:
        daily_reports = daily_reports.filter(location=search_location)
    if search_person:
        daily_reports = daily_reports.filter(person_in_charge=search_person)

    # 販売場所・担当者で絞り込むと日付ごとの件数集約は意味が薄くなるので、
    # 絞り込み時は明細行（1レポート＝1行）で表示する
    is_filtered = bool(search_location or search_person)

    if is_filtered:
        filtered_reports = daily_reports.order_by('-date', 'location_no')
        aggregated_reports = None
    else:
        filtered_reports = None
        # 日付ごとにレポートを集約
        aggregated_reports = (
            daily_reports
            .values('date')  # 日付ごとにグループ化
            .annotate(
                count=Count('id'),  # 各グループの件数
                latest_update=Max('updated_at')  # 最新の更新日時
            )
            .order_by('-date')
        )

    # 送信されたデータを取得
    submitted_locations = daily_reports.values_list('location', flat=True).distinct()
    all_locations = SalesLocation.objects.all().order_by('no')

    # 送信されていない場所を特定
    not_submitted_locations = [location.name for location in all_locations if location.name not in submitted_locations]

    # 絞り込み用の担当者リスト（登録済みの担当者名を重複なしで取得）
    person_choices = (
        DailyReport.objects
        .exclude(person_in_charge__isnull=True)
        .exclude(person_in_charge='')
        .values_list('person_in_charge', flat=True)
        .distinct()
        .order_by('person_in_charge')
    )

    # その日の振り返り（日付ごと・全店ぶん）。入力できるのは食数予測と同じ権限の人
    from sales.day_review import display_rows, location_marks, mark_for, modal_data, reviews_by_date
    from sales.models import DayReviewEvent
    from sales.permissions import has_menu_permission
    can_edit_review = has_menu_permission(request.user, 'can_view_performance_by_location')
    if is_filtered:
        filtered_reports = list(filtered_reports)
        reviews = reviews_by_date({r.date for r in filtered_reports})
        marks = location_marks(reviews)
        for r in filtered_reports:
            r.review_mark = mark_for(marks, r.date, r.location)
        has_review_mark = any(r.review_mark for r in filtered_reports)
    else:
        aggregated_reports = list(aggregated_reports)
        reviews = reviews_by_date(row['date'] for row in aggregated_reports)
        for row in aggregated_reports:
            review = reviews.get(row['date'])
            row['review'] = review
            row['review_rows'] = display_rows(review) if review else []
        has_review_mark = False

    context = {
        'aggregated_reports': aggregated_reports,
        'filtered_reports': filtered_reports,
        'can_edit_review': can_edit_review,
        'reviews_json': modal_data(reviews) if can_edit_review and not is_filtered else None,
        'review_locations': all_locations if can_edit_review and not is_filtered else None,
        'review_kinds': DayReviewEvent.KIND_CHOICES,
        'has_review_mark': has_review_mark,
        'review_saved': request.GET.get('saved', ''),
        'review_deleted': request.GET.get('deleted', ''),
        'review_error': request.GET.get('review_error', ''),
        'review_error_list': request.session.pop('day_review_errors', []) if request.GET.get('review_error') else [],
        'is_filtered': is_filtered,
        'search_date_start': search_date_start,
        'search_date_end': search_date_end,
        'search_location': search_location,
        'search_person': search_person,
        'location_choices': all_locations,
        'person_choices': person_choices,
        'not_submitted_locations': not_submitted_locations,
        'submitted_count': len(submitted_locations),
        'total_locations': all_locations.count(),
    }
    return render(request, 'daily_report_list.html', context)


@require_POST
@menu_permission_required('can_view_performance_by_location')
def daily_report_review_save(request, date):
    """その日の振り返りの保存・削除。結果は一覧のその日の行に出す。"""
    from urllib.parse import urlencode
    from sales.day_review import save_review
    from sales.models import DayReview
    try:
        day = datetime.strptime(date, '%Y-%m-%d').date()
    except ValueError:
        return redirect('daily_report_list')
    keys = ('search_date_start', 'search_date_end', 'search_location', 'search_person')
    query = {k: request.POST.get(k) for k in keys if request.POST.get(k)}
    if request.POST.get('action') == 'delete':
        DayReview.objects.filter(date=day).delete()
        query['deleted'] = date
    else:
        errors = save_review(day, request.POST, request.user)
        if errors:
            request.session['day_review_errors'] = errors
            query['review_error'] = date
        else:
            query['saved'] = date
    return redirect(f"{reverse('daily_report_list')}?{urlencode(query)}#day-{date}")

# Location別の詳細ビュー
@menu_permission_required('can_view_daily_report_list')
def daily_report_detail(request, date):
    # 文字列の日付をdatetimeオブジェクトに変換
    date = datetime.strptime(date, '%Y-%m-%d').date()  # 例: '2024-10-05'の形式

    reports_by_location = DailyReport.objects.filter(date=date).annotate(
        unread_count=Count(
            'messages',
            filter=Q(
                messages__admin_user=request.user,
                messages__sender_role='employee',
                messages__is_read=False
            )
        )
    ).order_by('location_no')

    # 送信されたデータを取得
    submitted_locations = reports_by_location.values_list('location', flat=True).distinct()
    all_locations = SalesLocation.objects.all()

    # 送信されていない場所を特定
    not_submitted_locations = [location.name for location in all_locations if location.name not in submitted_locations]

    context = {
        'reports_by_location': reports_by_location,
        'date': date,
        'not_submitted_locations': not_submitted_locations,
        'submitted_count': len(submitted_locations),
        'total_locations': all_locations.count(),
    }
    return render(request, 'daily_report_detail.html', context)

@login_required
def daily_report_detail_rol(request):

    # 現在ログインしているユーザー名を取得
    current_user = f"{request.user.last_name} {request.user.first_name}"  # スペースで区切る


    reports_by_location = DailyReport.objects.filter(
        person_in_charge=current_user
    ).annotate(
        unread_count=Count(
            'messages',
            filter=Q(messages__sender_role='admin', messages__is_read=False)
        )
    ).order_by('-date')

    context = {
        'reports_by_location': reports_by_location,
    }
    return render(request, 'daily_report_detail_rol.html', context)
# --- 日計表編集ビュー 共通ヘルパー（C6: daily_report_edit / _rol の重複を集約）---
def _prepare_report_pricing(report):
    """日計表編集ビュー（daily_report_edit / _rol）共通の準備処理。
    report に拠点のサービス情報を付与し、(entries, product_prices) を返す。"""
    entries = report.entries.all().order_by('product_no')

    pattern = 'A'
    for location in SalesLocation.objects.all():
        if location.name == report.location:
            report.service_name = location.service_name
            report.service_price = location.service_price
            report.service_style = location.service_style
            pattern = pattern_of(location)
            break

    price_book = PriceBook(report.date)

    def _price_for(product):
        # 単価を保存していない古い明細で、販売数0のときのフォールバック用
        return price_book.price(product, pattern)

    date_str = str(report.date)  # ISO形式。ItemQuantity.target_dateの保存形式と一致
    product_prices = {}
    item_quantities = ItemQuantity.objects.filter(
        target_date=date_str, sales_location__name=report.location
    ).select_related('product')
    for iq in item_quantities:
        product_prices[iq.product.no] = _price_for(iq.product)

    # product_pricesが不完全な場合、Productモデルから直接単価を補完する
    missing_nos = set(e.product_no for e in entries) - set(product_prices.keys())
    if missing_nos:
        iq_any = ItemQuantity.objects.filter(target_date=date_str).first()
        if iq_any:
            for product in Product.objects.filter(no__in=missing_nos, week=iq_any.target_week):
                product_prices[product.no] = _price_for(product)
    return entries, product_prices


def _save_report_entries(request, entries, product_prices):
    """日計表明細（entries）をPOST値で更新保存する。daily_report_edit / _rol 共通。"""
    for entry in entries:
        if entry.unit_price is None:
            # 移行前の古い明細：編集画面に出していた単価（_attach_derived_prices と同じ決め方）で残す
            entry.unit_price = _derive_unit_price(entry, product_prices)
        entry.unit_price = _edit_unit_price(entry, request.POST)
        pno = entry.product_no
        quantity = request.POST.get(f'quantity_{pno}')
        remaining_number = request.POST.get(f'remaining_{pno}')

        entry.product = request.POST.get(f'product_{pno}', entry.product)
        entry.quantity = safe_int(quantity, min_val=0)
        entry.remaining_number = safe_int(remaining_number, min_val=0)
        # 販売数と売上は画面の値を使わず、持参数−残数 と 保存済みの単価 で出す（画面の計算と同じ式）
        entry.sales_quantity = max(0, entry.quantity - entry.remaining_number)
        entry.total_sales = entry.sales_quantity * int(entry.unit_price or 0)
        entry.sold_out = request.POST.get(f'sold_out_{pno}') is not None
        entry.popular = request.POST.get(f'popular_{pno}') is not None
        entry.unpopular = request.POST.get(f'unpopular_{pno}') is not None
        entry.save()


def _edit_unit_price(entry, post):
    """編集の計算に使う単価。単価が分からない古い明細（販売数0でメニューも見つからない）だけは、
    今までどおり画面の売上から出す（売上を0円で上書きしないため）。"""
    unit = int(getattr(entry, 'derived_price', None) or entry.unit_price or 0)
    if unit:
        return unit
    sales = max(0, safe_int(post.get(f'quantity_{entry.product_no}'), min_val=0)
                - safe_int(post.get(f'remaining_{entry.product_no}'), min_val=0))
    total = safe_int(post.get(f'total_sales_{entry.product_no}'), min_val=0)
    return total // sales if sales else 0


def _is_large_entry(entry):
    return entry.product_no == 11 or '大盛り' in (entry.product or '')


def _edit_discount_setup(report, entries):
    """編集画面の割引欄と、値段ごとの販売数の元データ。entries には derived_price を付けておくこと。"""
    location = SalesLocation.objects.filter(name=report.location).first()
    rows = [drc.EntryRow(e.product_no, e.derived_price, e.quantity, e.remaining_number,
                         is_large=_is_large_entry(e)) for e in entries]
    bento_prices = sorted({r.unit_price for r in rows if not r.is_large and r.unit_price > 0}, reverse=True)
    fields = drc.edit_fields(report, location, bento_prices)
    context = _discount_context(location, fields, bento_prices, rows,
                                note=f"この日（{report.date:%Y/%m/%d}）の値段で表示しています。", layout='edit')
    return fields, context


def _edit_post_data(request):
    """編集画面のPOSTに、フォームの必須欄だけど画面にない欄の初期値を入れる。"""
    post_data = request.POST.copy()
    if not post_data.get('service_name'):
        post_data['service_name'] = 'なし'
    if not post_data.get('service_price'):
        post_data['service_price'] = '0'
    # 単価別販売数・割引の旧カラムはサーバーで計算し直すので、画面からは送らない
    for name in [f'sales_price_quantity_{i}' for i in range(1, 4)] + list(drc.LEGACY_DISCOUNT_FIELDS):
        if not post_data.get(name):
            post_data[name] = '0'
    return post_data


def _apply_edit_totals(request, report, entries, fields):
    """編集の保存前に、割引明細と合計をサーバーで計算して report に入れる。割引明細を返す。"""
    if _is_legacy_discount_form(request.POST):
        # 古い画面の旧カラムはフォームが report に入れている
        lines = _legacy_form_lines(report, report.date, report.location)
    else:
        lines = drc.read_quantities(fields, request.POST)
    rows = [drc.EntryRow(e.product_no, _edit_unit_price(e, request.POST),
                         safe_int(request.POST.get(f'quantity_{e.product_no}'), min_val=0),
                         safe_int(request.POST.get(f'remaining_{e.product_no}'), min_val=0),
                         is_large=_is_large_entry(e)) for e in entries]
    others_total = (int(report.others_price1 or 0) * int(report.others_sales_quantity1 or 0)
                    + int(report.others_price2 or 0) * int(report.others_sales_quantity2 or 0))
    calc = drc.totals(rows, others_total, lines,
                      [int(report.paypay or 0), int(report.digital_payment or 0), int(report.cash or 0)])
    _log_if_client_totals_differ(report.date, report.location, calc, {
        'total_discount': report.total_discount, 'total_revenue': report.total_revenue,
        'sales_difference': report.sales_difference,
    })
    for name, value in {**calc, **drc.legacy_values(lines, report.date)}.items():
        setattr(report, name, value)
    return lines


def _derive_unit_price(entry, product_prices):
    """明細の単価。保存済みならそれ、古い明細は「売上÷販売数」、販売数0ならその日の値段。"""
    if entry.unit_price is not None:
        return int(entry.unit_price)
    if entry.sales_quantity and entry.sales_quantity > 0:
        return int(entry.total_sales / entry.sales_quantity)
    return product_prices.get(entry.product_no, 0)


def _attach_derived_prices(entries, product_prices):
    """各 entry に derived_price を付与し、ユニーク単価リスト（降順）を返す。"""
    unique_prices = set()
    for entry in entries:
        entry.derived_price = _derive_unit_price(entry, product_prices)
        if entry.derived_price > 0:
            unique_prices.add(entry.derived_price)
    return sorted(unique_prices, reverse=True)


# 編集ビュー（管理者用）
@login_required
@staff_member_required
def daily_report_edit(request, pk):
    report = get_object_or_404(DailyReport, pk=pk)
    legacy_weather, legacy_temp = dqf.legacy_weather_temp(report)
    entries, product_prices = _prepare_report_pricing(report)
    entries = list(entries)
    unique_prices = _attach_derived_prices(entries, product_prices)
    discount_fields, discount_context = _edit_discount_setup(report, entries)

    if request.method == "POST":
        # TimeFormのインスタンスを作成
        time_form = TimeForm(request.POST)
        form = DailyReportForm(_edit_post_data(request), instance=report)

        if form.is_valid() and time_form.is_valid():
            # フォームと明細をまとめて保存（C7: 途中で失敗したらロールバック）
            with transaction.atomic():
                report = form.save(commit=False)
                discount_lines = _apply_edit_totals(request, report, entries, discount_fields)
                dqf.apply_edit_answers(report, request.POST, legacy_weather, legacy_temp)
                report.save()
                _save_report_entries(request, entries, product_prices)
                save_lines(report, discount_lines)
                dqf.save_plans_and_events(report, request.POST, report.location, report.date)
            messages.success(request, "更新されました")
            return redirect('daily_report_detail', date=report.date)
        else:
            logger.warning("daily_report_edit フォームエラー: %s / %s", form.errors, time_form.errors)

    else:
        form = DailyReportForm(instance=report)
        time_form = TimeForm(initial={
            'departure_time': report.departure_time,
            'arrival_time': report.arrival_time,
            'opening_time': report.opening_time,
            'sold_out_time': report.sold_out_time,
            'closing_time': report.closing_time,
        })

    # 管理者がページを開いたとき、自分宛の従業員返信を既読にする
    ReportMessage.objects.filter(
        report=report, admin_user=request.user, sender_role='employee', is_read=False
    ).update(is_read=True)

    admin_text_qs = ReportMessage.objects.filter(
        report=report, admin_user=request.user, parent__isnull=True, message_type__in=('text', 'stamp')
    ).prefetch_related('replies').select_related('sender', 'stamp')
    admin_reaction_qs = ReportMessage.objects.filter(
        report=report, admin_user=request.user, message_type='reaction'
    ).select_related('sender')
    field_thread_pairs = []
    for _fk, _fl in [('comments', 'コメント'), ('food_count_setting', '明日の食数設定')]:
        _texts = list(admin_text_qs.filter(field_target=_fk))
        _reactions = list(admin_reaction_qs.filter(field_target=_fk))
        _reacted = {r.emoji for r in _reactions}
        _reaction_pks = [r.pk for r in _reactions]
        _reaction_replies = list(ReportMessage.objects.filter(
            parent_id__in=_reaction_pks
        ).select_related('sender').order_by('created_at')) if _reaction_pks else []
        field_thread_pairs.append((_fk, _fl, _texts, _reactions, _reacted, _reaction_replies))

    return render(request, 'daily_report_edit.html', {
        'form': form,
        'time_form': time_form,
        'report': report,
        'entries': entries,
        'unique_prices': unique_prices,
        **discount_context,
        **dqf.edit_context(report),
        **_stamp_coupon_context(SalesLocation.objects.filter(name=report.location).first(), report.date, True),
        'field_thread_pairs': field_thread_pairs,
        'emoji_choices': ['👍', '❤️', '😊', '👏', '🎉'],
    })

# 編集ビュー
@login_required
def daily_report_edit_rol(request, pk):
    report = get_object_or_404(DailyReport, pk=pk)
    # pk書き換えによる他人の日計表の編集を防ぐ。管理者は全件可、一般従業員は自分の提出分のみ
    if not (request.user.is_staff or is_report_owner(request.user, report)):
        raise PermissionDenied("この日計表を編集する権限がありません。")
    legacy_weather, legacy_temp = dqf.legacy_weather_temp(report)
    entries, product_prices = _prepare_report_pricing(report)

    entries = list(entries)
    unique_prices = _attach_derived_prices(entries, product_prices)
    discount_fields, discount_context = _edit_discount_setup(report, entries)

    if request.method == "POST":
        time_form = TimeForm(request.POST)
        form = DailyReportForm(_edit_post_data(request), instance=report)

        if form.is_valid() and time_form.is_valid():
            try:
                # フォームと明細をまとめて保存（C7: 途中で失敗したらロールバック）
                with transaction.atomic():
                    report = form.save(commit=False)
                    discount_lines = _apply_edit_totals(request, report, entries, discount_fields)
                    dqf.apply_edit_answers(report, request.POST, legacy_weather, legacy_temp)
                    report.save()
                    _save_report_entries(request, entries, product_prices)
                    save_lines(report, discount_lines)
                    dqf.save_plans_and_events(report, request.POST, report.location, report.date)
                messages.success(request, "更新されました")
                return redirect('daily_report_detail_rol')
            except Exception as e:
                logger.error("daily_report_edit_rol 保存エラー: %s", e)
                messages.error(request, f"更新中にエラーが発生しました: {str(e)}")
        else:
            logger.warning("daily_report_edit_rol フォームエラー: %s / %s", form.errors, time_form.errors)

    else:
        form = DailyReportForm(instance=report)
        time_form = TimeForm(initial={
            'departure_time': report.departure_time,
            'arrival_time': report.arrival_time,
            'opening_time': report.opening_time,
            'sold_out_time': report.sold_out_time,
            'closing_time': report.closing_time,
        })

    user = request.user
    full_name = f"{user.last_name} {user.first_name}".strip()
    _msg_base = ReportMessage.objects.filter(
        report=report
    ).filter(
        Q(report__submitted_by=user) |
        Q(report__submitted_by__isnull=True, report__person_in_charge=full_name)
    ).select_related('sender', 'admin_user').order_by('created_at')
    _msg_base.filter(sender_role='admin', is_read=False).update(is_read=True)
    def _thread_messages(field_key):
        return list(_msg_base.filter(
            message_type__in=('text', 'stamp'), parent__isnull=True, field_target=field_key
        ).prefetch_related('replies').select_related('stamp'))

    text_messages = _msg_base.filter(message_type__in=('text', 'stamp'), parent__isnull=True).prefetch_related('replies').select_related('stamp')
    text_messages_comments = _thread_messages('comments')
    text_messages_food = _thread_messages('food_count_setting')

    def _reaction_data(field_key):
        field_reactions = _msg_base.filter(message_type='reaction', field_target=field_key)
        summary = {}
        first_pk = None
        reaction_pks = []
        for r in field_reactions:
            name = f"{r.sender.last_name} {r.sender.first_name}".strip()
            summary.setdefault(r.emoji, []).append(name)
            reaction_pks.append(r.pk)
            if first_pk is None:
                first_pk = r.pk
        replies = list(
            _msg_base.filter(parent_id__in=reaction_pks, message_type='text')
            .order_by('created_at').select_related('sender')
        ) if reaction_pks else []
        return summary, first_pk, replies

    reactions_comments, reactions_comments_parent_pk, reactions_comments_replies = _reaction_data('comments')
    reactions_food, reactions_food_parent_pk, reactions_food_replies = _reaction_data('food_count_setting')

    context = {
        'form': form,
        'time_form': time_form,
        'report': report,
        'entries': entries,
        'unique_prices': unique_prices,
        **discount_context,
        **dqf.edit_context(report),
        **_stamp_coupon_context(SalesLocation.objects.filter(name=report.location).first(), report.date, True),
        'text_messages': text_messages,
        'field_thread_pairs': [
            ('comments', 'コメント', text_messages_comments),
            ('food_count_setting', '明日の食数設定', text_messages_food),
        ],
        'reactions_comments': reactions_comments,
        'reactions_comments_parent_pk': reactions_comments_parent_pk,
        'reactions_comments_replies': reactions_comments_replies,
        'reactions_food': reactions_food,
        'reactions_food_parent_pk': reactions_food_parent_pk,
        'reactions_food_replies': reactions_food_replies,
    }
    return render(request, 'daily_report_edit_rol.html', context)

# 削除ビュー（管理者用）
@login_required
@staff_member_required
def daily_report_delete(request, pk):
    report = get_object_or_404(DailyReport, pk=pk)
    if request.method == "POST":
        report.delete()
        messages.success(request, '削除しました。')
        return redirect('daily_report_detail', date=report.date)
    return redirect('daily_report_detail', date=report.date)  # GETリクエスト時は詳細ページにリダイレクト

@menu_permission_required('can_view_daily_report_list', json=True)
@require_POST
def update_confirmation(request, report_id):
    try:
        report = DailyReport.objects.get(pk=report_id)
        data = json.loads(request.body)
        report.confirmed = data['confirmed']
        report.save()
        return JsonResponse({'status': 'success'})
    except Exception as e:
        return JsonResponse({'status': 'error'}, status=400)


# メニューデータ(Product)の一覧表示、編集、削除
@menu_permission_required('can_view_product_list')
def product_list_view(request):
    # weekごとに集約して表示
    weeks = Product.objects.order_by('-week').values('week').distinct()
    context = {
        'weeks': weeks,
    }
    return render(request, 'product_list.html', context)

@menu_permission_required('can_view_product_list')
def product_detail_view(request, week):
    # 指定されたweekに対応するすべてのProductオブジェクトを取得
    products = Product.objects.filter(week=week)

    if request.method == 'POST':
        # 各フォームを作成し、POST データを処理
        forms = [ProductForm(request.POST, instance=product, prefix=f'form_{i}') for i, product in enumerate(products)]
        if all(form.is_valid() for form in forms):
            for form in forms:
                form.save()
            return redirect('product_list')
    else:
        # 編集フォームの準備
        forms = [ProductForm(instance=product, prefix=f'form_{i}') for i, product in enumerate(products)]

    context = {
        'week': week,
        'products': products,
        'forms': forms,
    }
    return render(request, 'product_detail.html', context)
@menu_permission_required('can_view_product_list')
@require_POST
def delete_product_view(request, week):
    # GET で消せると、リンクの先読みや履歴からの再表示で1週分が消えてしまう
    Product.objects.filter(week=week).delete()
    return redirect('product_list')

@menu_permission_required('can_view_location_list')
def location_list_view(request):
    if request.method == 'POST':
        # 削除リクエストの場合
        if 'delete' in request.POST:
            selected_ids = request.POST.getlist('selected_ids')
            SalesLocation.objects.filter(id__in=selected_ids).delete()
            messages.success(request, '選択した販売場所データを削除しました。')
            return _location_list_redirect(request)

        # 振分設定のタブの欄。名前がおかしければ何も保存しない（他のタブの欄も）
        if request.POST.get('alloc') == '1':
            alloc_errors = _allocation_errors(request.POST)
            if alloc_errors:
                for e in alloc_errors:
                    messages.error(request, e)
                return _location_list_redirect(request)

        # 上書き保存のリクエスト
        # 旧実装は while ループで「NOが空の行が来たら break」していたため、途中行の
        # NOを空にすると以降の行が保存されない静かなデータ欠落があった。
        # csrf や selected_ids も混ざるため、行indexは正規表現で全件抽出する。
        location_data = request.POST
        row_indexes = sorted({
            int(match.group(1))
            for key in location_data
            for match in [re.match(r'location\[(\d+)\]\[no\]', key)]
            if match
        })

        skipped_rows = 0
        allowed_patterns = {p.code for p in assignable_patterns(timezone.localdate())}
        kept_patterns = []
        route_ids = set(CarpoolRoute.objects.values_list('id', flat=True))
        for i in row_indexes:
            # 既存行は隠しフィールドの id をキーに更新する（並べ替え・NO変更でも
            # 同一レコードを保つ。ItemQuantity が SalesLocation を id でFK参照しているため、
            # id を保たないと持参数データが別拠点に紐づいてしまう）。
            row_id = (location_data.get(f'location[{i}][id]') or '').strip()
            no = (location_data.get(f'location[{i}][no]') or '').strip()
            name = (location_data.get(f'location[{i}][name]') or '').strip()

            # NO・販売場所名が両方空の行はスキップ（新規追加した空行など）
            if not no and not name:
                continue
            # NOは整数キー。未入力では保存できないので警告対象にしてスキップ
            if not no:
                skipped_rows += 1
                continue

            fields = {
                'no': no,
                'name': name,
                'type': location_data.get(f'location[{i}][type]'),
                'price_type': location_data.get(f'location[{i}][price_type]'),
                'service_name': location_data.get(f'location[{i}][service_name]'),
                'service_price': location_data.get(f'location[{i}][service_price]') or 0,
                'service_style': location_data.get(f'location[{i}][service_style]'),
                'direct_return': location_data.get(f'location[{i}][direct_return]') or 0,
                'accepts_digital_payment': location_data.get(f'location[{i}][accepts_digital_payment]') == '1',
                'expects_cash': location_data.get(f'location[{i}][expects_cash]') == '1',
            }
            # シフト・便のタブの欄（旧シフト管理の販売場所設定・ルート設定）。欄が描かれた行だけ更新する
            if location_data.get(f'location[{i}][shift]') == '1':
                fields.update(_shift_fields(location_data, i, route_ids))
            # 価格表に値段がない価格パターンにはできない（日計表の値段が0円になるため）。今の設定は変えない
            existing = SalesLocation.objects.filter(id=row_id).first() if row_id else None
            if fields['price_type'] not in allowed_patterns and (existing is None or fields['price_type'] != existing.price_type):
                fields['price_type'] = existing.price_type if existing else ''
                kept_patterns.append(name or no)
            # データを保存（1行のエラーで全体を止めず、その行だけスキップして続行）
            try:
                if not (row_id and SalesLocation.objects.filter(id=row_id).update(**fields)):
                    SalesLocation.objects.create(**fields)
            except Exception as e:
                messages.error(request, f'NO {no} の保存でエラーが発生しました: {str(e)}')
                continue

        if request.POST.get('alloc') == '1':
            _save_allocation(request.POST)
        if request.POST.get('pub') == '1':
            _save_public_status(request)

        if skipped_rows:
            messages.warning(request, f'NOが未入力の{skipped_rows}行は保存しませんでした。')
        if kept_patterns:
            messages.warning(request, f'価格表に値段がない価格タイプは設定できないため、{"・".join(kept_patterns)}の価格タイプは変更しませんでした。')
        messages.success(request, '販売場所データを更新しました。')
        return _location_list_redirect(request)

    # データを取得して表示
    locations = SalesLocation.objects.select_related('carpool_route').order_by('no')
    patterns = assignable_patterns(timezone.localdate())
    return render(request, 'location_list.html', {
        'locations': locations,
        'alloc_columns': iq_allocation_columns(),
        'public_rows': _public_rows(),
        'routes': CarpoolRoute.objects.annotate(location_count=Count('locations')),
        'weather_areas': SalesLocation.WEATHER_AREA_CHOICES,
        'priorities': [c for c, _ in SalesLocation._meta.get_field('priority').choices],
        'patterns': patterns,
        'pattern_codes': [p.code for p in patterns],
        'pattern_options': [{'code': p.code, 'name': p.label} for p in patterns],
    })

LOCATION_LIST_TABS = ('basic', 'shift', 'routes', 'allocation', 'status')


def _public_rows():
    """［出店状況］タブの行。並びは公開ページの順（空＝末尾に販売場所No.順）。"""
    today = timezone.localdate()
    locs = sorted(SalesLocation.objects.all(),
                  key=lambda loc: (loc.public_order is None, loc.public_order or 0, loc.no, loc.id))
    return [{
        'loc': loc,
        # 本日の上書きは今日設定したものだけ（前の日の値は「なし」）
        'override': loc.today_override if loc.today_override_date == today else '',
    } for loc in locs]


def _save_public_status(request):
    """公開ページの並び・掲載・本日の上書き・QR受付。公開ページに関わる値が変わったらすぐ反映する。"""
    data = request.POST
    today = timezone.localdate()
    overrides = {c for c, _ in SalesLocation.TODAY_OVERRIDE_CHOICES}
    changed = False
    ids = [int(x) for x in data.getlist('pub_row') if x.isdigit()]
    locs = {loc.id: loc for loc in SalesLocation.objects.filter(id__in=ids)}
    for order, lid in enumerate(ids, start=1):
        loc = locs.get(lid)
        if loc is None:
            continue
        before = (loc.public_order, loc.excluded_from_public_status, loc.today_override, loc.today_override_date)
        loc.public_order = order
        loc.excluded_from_public_status = data.get(f'pub_show_{lid}') != '1'
        loc.qr_enabled = data.get(f'pub_qr_{lid}') == '1'
        ov = data.get(f'pub_override_{lid}', '')
        if ov in overrides:
            current = loc.today_override if loc.today_override_date == today else ''
            if ov != current:
                loc.today_override, loc.today_override_date = ov, (today if ov else None)
        after = (loc.public_order, loc.excluded_from_public_status, loc.today_override, loc.today_override_date)
        if before != after:
            changed = True
        loc.save(update_fields=['public_order', 'excluded_from_public_status', 'qr_enabled',
                                'today_override', 'today_override_date'])
    if changed:
        try:
            call_command('publish_status_json')
            messages.success(request, '出店状況ページ 更新')
        except Exception:
            logger.exception('出店状況タブの保存後の publish_status_json に失敗')
            messages.warning(request, '出店状況ページの更新失敗（翌朝8:00に反映）')


@menu_permission_required('can_view_location_list')
@require_POST
def location_qr_pdf_view(request):
    """［出店状況］タブで選んだ店の完売・お休みQR（1店2ページ）。"""
    from sales.qr_pdf import build_qr_pdf  # 重い import を遅延
    ids = [int(x) for x in request.POST.getlist('pub_sel') if x.isdigit()]
    locs = list(SalesLocation.objects.filter(id__in=ids).order_by('no'))
    if not locs:
        messages.warning(request, '販売場所 未選択')
        return HttpResponseRedirect(reverse('location_list') + '?tab=status')
    pdf = build_qr_pdf(locs, lambda token, kind: request.build_absolute_uri(f'/q/{kind}/{token}/'))
    response = HttpResponse(pdf, content_type='application/pdf')
    response['Content-Disposition'] = f'inline; filename="lunchnet-qr-{len(locs)}.pdf"'
    return response


def _allocation_rows(data):
    """振分設定の行（画面の並び順）。キーは L<販売場所id> / X<項目id> / N<新しい行の番号> / T（臨時の列の位置）。"""
    return [k for k in data.getlist('alloc_row') if re.fullmatch(r'[LXN]\d+|T', k)]


def _allocation_errors(data):
    deleted = set(data.getlist('alloc_delete'))
    location_names = set(SalesLocation.objects.values_list('name', flat=True))
    errors, seen, dup, same = [], set(), [], []
    for key in _allocation_rows(data):
        if key[0] in 'LT' or key in deleted:
            continue
        name = (data.get(f'alloc_name_{key}') or '').strip()
        if not name:
            errors.append('名前が空の項目あり')
            continue
        if name in location_names:
            same.append(name)
        elif name in seen:
            dup.append(name)
        seen.add(name)
    if same:
        errors.append('販売場所と同じ名前：' + '・'.join(same))
    if dup:
        errors.append('名前の重複：' + '・'.join(dup))
    return list(dict.fromkeys(errors))


def _save_allocation(data):
    """並び（画面の行の順に1から）・消し込み不要・振分の便・振分だけの項目の追加/名前/削除・臨時の列の位置。"""
    deleted = set(data.getlist('alloc_delete'))
    route_ids = set(CarpoolRoute.objects.values_list('id', flat=True))

    def route_of(key):
        # 振分の便（シフトの便とは別）。欄が無い・知らない値は「なし」
        value = (data.get(f'alloc_route_{key}') or '').strip()
        return int(value) if value.isdigit() and int(value) in route_ids else None

    with transaction.atomic():
        # 臨時の列（その日だけ・temp_date あり）はこのタブで扱わない
        registered = AllocationExtra.objects.filter(temp_date__isnull=True)
        registered.filter(id__in=[int(k[1:]) for k in deleted if re.fullmatch(r'X\d+', k)]).delete()
        order = 0
        for key in _allocation_rows(data):
            if key in deleted:
                continue
            order += 1
            if key == 'T':
                layout = AllocationLayout.objects.first() or AllocationLayout()
                layout.temp_order = order
                layout.save()
                continue
            skip = data.get(f'alloc_skip_{key}') == '1'
            route = route_of(key)
            if key[0] == 'L':
                SalesLocation.objects.filter(id=int(key[1:])).update(
                    allocation_order=order, allocation_check_skip=skip, allocation_route_id=route)
                continue
            name = data.get(f'alloc_name_{key}', '').strip()
            if key[0] == 'X':
                registered.filter(id=int(key[1:])).update(
                    name=name, allocation_order=order, check_skip=skip, allocation_route_id=route)
            else:
                AllocationExtra.objects.create(name=name, allocation_order=order, check_skip=skip, allocation_route_id=route)


def _location_list_redirect(request):
    tab = request.POST.get('tab')
    url = reverse('location_list')
    return HttpResponseRedirect(f'{url}?tab={tab}' if tab in LOCATION_LIST_TABS else url)


def _shift_fields(data, i, route_ids):
    route_id = (data.get(f'location[{i}][carpool_route]') or '').strip()
    fields = {
        'carpool_route_id': int(route_id) if route_id.isdigit() and int(route_id) in route_ids else None,
        'requires_drive': data.get(f'location[{i}][requires_drive]') == '1',
        'excluded_from_shift': data.get(f'location[{i}][excluded_from_shift]') == '1',
    }
    priority = data.get(f'location[{i}][priority]')
    if priority in dict(SalesLocation._meta.get_field('priority').choices):
        fields['priority'] = priority
    area = data.get(f'location[{i}][weather_area]')
    if area in dict(SalesLocation.WEATHER_AREA_CHOICES):
        fields['weather_area'] = area
    return fields


@menu_permission_required('can_view_location_list')
@require_POST
def location_routes_view(request):
    """便（同乗ルート）の追加・編集・削除。持参数の並びの区切りとシフトの同乗表示に使う。"""
    delete_id = request.POST.get('delete_route')
    if delete_id:
        route = CarpoolRoute.objects.filter(id=delete_id).first()
        if route:
            route.delete()  # 店の便は未設定に戻る（SET_NULL）
            messages.success(request, f'便「{route.name}」を削除しました。')
        return HttpResponseRedirect(reverse('location_list') + '?tab=routes')

    errors = []
    for route in CarpoolRoute.objects.all():
        name = (request.POST.get(f'route_{route.id}_name') or '').strip()
        time = parse_time(request.POST.get(f'route_{route.id}_time') or '')
        order = request.POST.get(f'route_{route.id}_order', '')
        if not name or time is None:
            errors.append(route.name)
            continue
        route.name, route.departure_time = name, time
        if order.lstrip('-').isdigit():
            route.display_order = int(order)
        route.save()
    name = (request.POST.get('new_name') or '').strip()
    time = parse_time(request.POST.get('new_time') or '')
    order = request.POST.get('new_order', '')
    if name or request.POST.get('new_time'):
        if name and time is not None:
            CarpoolRoute.objects.create(name=name, departure_time=time,
                                        display_order=int(order) if order.lstrip('-').isdigit() else 0)
        else:
            errors.append('新規')
    if errors:
        messages.warning(request, f'便名・出発時刻が空の行は保存なし：{"・".join(errors)}')
    messages.success(request, '便を保存しました。')
    return HttpResponseRedirect(reverse('location_list') + '?tab=routes')


@menu_permission_required('can_view_others_item')
def others_list_view(request):
    if request.method == 'POST':
    # 削除リクエストの場合
        if 'delete' in request.POST:
            selected_ids = request.POST.getlist('selected_ids')
            OthersItem.objects.filter(id__in=selected_ids).delete()
            messages.success(request, '選択した項目を削除しました。')
            return HttpResponseRedirect(reverse('others_item_list'))

        # 上書き保存のリクエスト
        # フォームは others[i][no] / others[i][name] / others[i][price] 形式で送られる。
        # csrf や selected_ids も POST に混ざるため、行インデックスは正規表現で抽出する。
        others_data = request.POST
        row_indexes = sorted({
            int(match.group(1))
            for key in others_data
            for match in [re.match(r'others\[(\d+)\]\[no\]', key)]
            if match
        })

        skipped_rows = 0
        allowed_patterns = {p.code for p in assignable_patterns(timezone.localdate())}
        kept_patterns = []
        route_ids = set(CarpoolRoute.objects.values_list('id', flat=True))
        for i in row_indexes:
            # 既存行は隠しフィールドの id をキーに更新する。
            # NOをキーにすると、並べ替え（NO振り直し）やNO手動変更のときに
            # 別レコードを上書きしてしまうため、必ず id 基準で同一性を保つ。
            row_id = (others_data.get(f'others[{i}][id]') or '').strip()
            no = (others_data.get(f'others[{i}][no]') or '').strip()
            name = (others_data.get(f'others[{i}][name]') or '').strip()
            price = (others_data.get(f'others[{i}][price]') or '').strip()

            # NO・商品名が両方空の行はスキップ（新規追加した空行など）
            if not no and not name:
                continue
            # NOは整数キー。未入力では保存できないので警告対象にしてスキップ
            if not no:
                skipped_rows += 1
                continue

            fields = {'no': no, 'name': name, 'price': price or 0}
            # row_id があり、その行が現存すれば更新。無ければ（新規行 or 既に削除済み）新規作成
            if not (row_id and OthersItem.objects.filter(id=row_id).update(**fields)):
                OthersItem.objects.create(**fields)

        if skipped_rows:
            messages.warning(request, f'NOが未入力の{skipped_rows}行は保存しませんでした。')
        messages.success(request, 'その他の項目を更新しました。')
        return HttpResponseRedirect(reverse('others_item_list'))

    # データを取得して表示
    item = OthersItem.objects.all().order_by('no')
    return render(request, 'others_item_list.html', {'item':item})


# 持参数データ(ItemQuantity)の一覧表示、編集、削除
@menu_permission_required('can_view_item_quantity')
def item_quantity_list_view(request):

    item_dates = ItemQuantity.objects.order_by('-target_date').values('target_date','target_week').distinct()  # target_date のみを取得
    editable = {d.isoformat() for d in iq_editable_dates(timezone.localdate())}
    item_date = []
    for item in item_dates:
        item_date.append({
            'target_date': datetime.strptime(item['target_date'], '%Y-%m-%d') , # 適切なフォーマットを指定
            'target_week': datetime.strptime(item['target_week'], '%Y-%m-%d'),
            'iso': item['target_date'],
            'editable': item['target_date'] in editable,
        })
    today_iso = timezone.localdate().isoformat()
    context = {
        'item_date': item_date,
        'today_edit': today_iso if any(i['iso'] == today_iso for i in item_date) else None,
    }
    return render(request, 'item_quantity_list.html', context)

@menu_permission_required('can_view_item_quantity')
def item_quantity_detail_view(request, date):
    # 詳細画面は修正画面に一本化。旧URL（"YYYY-MM-DD HH:MM:SS" 形式）のブックマークを生かすため転送だけ残す
    return redirect('item_quantity_edit', date[:10])


def _aggregate_daily_performance(current_date, daily_reports, daily_orders):
    """1日分の販売(DailyReport)+受注(Order)データを合算して返す"""
    # DailyReport集計
    dr_total_quantity = daily_reports.aggregate(v=Sum('total_quantity'))['v'] or 0
    dr_total_sales = daily_reports.aggregate(v=Sum('total_sales_quantity'))['v'] or 0
    dr_total_remaining = daily_reports.aggregate(v=Sum('total_remaining'))['v'] or 0
    dr_total_revenue = daily_reports.aggregate(v=Sum('total_revenue'))['v'] or 0
    dr_cash = daily_reports.aggregate(v=Sum('cash'))['v'] or 0
    dr_paypay = daily_reports.aggregate(v=Sum('paypay'))['v'] or 0
    dr_digital = daily_reports.aggregate(v=Sum('digital_payment'))['v'] or 0

    # Order集計
    order_item_agg = OrderItem.objects.filter(order__in=daily_orders).aggregate(
        total_qty=Sum('quantity'),
        total_subtotal=Sum('subtotal'),
    )
    order_quantity = order_item_agg['total_qty'] or 0
    order_item_revenue = float(order_item_agg['total_subtotal'] or 0)

    order_extra_revenue = float(
        OrderExtraItem.objects.filter(order__in=daily_orders)
        .aggregate(total=Sum('subtotal'))['total'] or 0
    )
    order_revenue = order_item_revenue + order_extra_revenue

    # Order決済方法別集計
    order_cash = 0
    order_paypay = 0
    order_invoice = 0

    order_pay_items = (
        OrderItem.objects.filter(order__in=daily_orders)
        .values('order__customer__payment_method__name')
        .annotate(revenue=Sum('subtotal'))
    )
    order_pay_extras = (
        OrderExtraItem.objects.filter(order__in=daily_orders)
        .values('order__customer__payment_method__name')
        .annotate(revenue=Sum('subtotal'))
    )

    for entry in list(order_pay_items) + list(order_pay_extras):
        name = entry['order__customer__payment_method__name'] or ''
        rev = float(entry['revenue'] or 0)
        if '現金' in name:
            order_cash += rev
        elif 'PayPay' in name or 'paypay' in name.lower():
            order_paypay += rev
        elif '請求書' in name:
            order_invoice += rev

    # 合算
    combined_quantity = float(dr_total_quantity) + order_quantity
    combined_sales = float(dr_total_sales) + order_quantity
    combined_remaining = float(dr_total_remaining)
    combined_revenue = float(dr_total_revenue) + order_revenue
    combined_cash = float(dr_cash) + order_cash
    combined_paypay = float(dr_paypay) + order_paypay
    combined_digital = float(dr_digital)
    combined_invoice = order_invoice

    # 廃棄率: DailyReport残数 / (DailyReport持参数 + Order数量) × 100
    waste_denominator = float(dr_total_quantity) + order_quantity
    waste_rate = 0 if waste_denominator == 0 else (float(dr_total_remaining) / waste_denominator) * 100

    return {
        'date': current_date,
        'total_quantity': combined_quantity,
        'total_sales_quantity': combined_sales,
        'total_remaining': combined_remaining,
        'total_revenue': combined_revenue,
        'cash': combined_cash,
        'paypay': combined_paypay,
        'digital_payment': combined_digital,
        'invoice_payment': combined_invoice,
        'waste_rate': waste_rate,
    }


# 実績データ確認ビュー
@menu_permission_required('can_view_performance_data')
def performance_data_view(request):
    # 現在の日付
    today = datetime.today()
    current_year = today.year
    current_month = today.month

    # GETリクエストから日付範囲を取得
    search_date_start = request.GET.get('search_date_start')
    search_date_end = request.GET.get('search_date_end')
    date_range_option = request.GET.get('range')

    # GETリクエストから月パラメータを取得
    month_param = request.GET.get('month')  # e.g. '2026-03'

    # ボタンで選択された範囲に基づいて日付を設定
    if date_range_option == 'this_month':
        # 今月の初日から今日までの範囲
        start_date = make_aware(datetime(current_year, current_month, 1))
        end_date = make_aware(today + timedelta(days=1))  # 本日を含めるために1日追加
    elif date_range_option == 'last_month':
        # 先月の初日から月末までの範囲
        last_month = current_month - 1 if current_month > 1 else 12
        last_year = current_year if current_month > 1 else current_year - 1
        start_date = make_aware(datetime(last_year, last_month, 1))
        end_date = make_aware(datetime(last_year, last_month, (today.replace(day=1) - timedelta(days=1)).day))
    elif date_range_option == 'two_months_ago':
        # 先々月の初日から月末までの範囲
        two_months_ago = current_month - 2 if current_month > 2 else 12 + (current_month - 2)
        two_years_ago = current_year if current_month > 2 else current_year - 1
        start_date = make_aware(datetime(two_years_ago, two_months_ago, 1))
        end_date = make_aware(datetime(two_years_ago, two_months_ago, (today.replace(day=1) - timedelta(days=1)).day))
    elif month_param:
        # 月選択セレクターから
        try:
            m_year, m_month = map(int, month_param.split('-'))
            start_date = make_aware(datetime(m_year, m_month, 1))
            last_day = calendar.monthrange(m_year, m_month)[1]
            end_date = make_aware(datetime(m_year, m_month, last_day)) + timedelta(days=1)
        except (ValueError, AttributeError):
            start_date = make_aware(today.replace(day=1))
            end_date = make_aware(today + timedelta(days=1))
    else:
        # デフォルトは今月
        start_date = make_aware(today.replace(day=1))
        end_date = make_aware(today + timedelta(days=1))  # 今日を含めるために1日追加

    # 日付範囲に基づいてレポートを取得
    reports = DailyReport.objects.filter(date__range=[start_date, end_date])
    orders = Order.objects.filter(delivery_date__range=[start_date, end_date])

    # 日付ごとに集計データを取得
    date_range = (end_date - start_date).days
    summary_data = []

    total_quantity = 0
    total_sales_quantity = 0
    total_remaining = 0
    total_revenue = 0
    cash = 0
    paypay = 0
    digital_payment = 0
    invoice_payment = 0

    for i in range(date_range):
        current_date = start_date + timedelta(days=i)
        daily_reports = reports.filter(date=current_date)
        daily_orders = orders.filter(delivery_date=current_date)

        day_data = _aggregate_daily_performance(current_date, daily_reports, daily_orders)
        summary_data.append(day_data)

        # 合計値の計算
        total_quantity += day_data['total_quantity']
        total_sales_quantity += day_data['total_sales_quantity']
        total_remaining += day_data['total_remaining']
        total_revenue += day_data['total_revenue']
        cash += day_data['cash']
        paypay += day_data['paypay']
        digital_payment += day_data['digital_payment']
        invoice_payment += day_data['invoice_payment']

    # 全体の廃棄率計算
    total_waste_rate = 0 if total_quantity == 0 else (total_remaining / total_quantity) * 100

    # CSV用・テンプレート用に計算済み日付文字列を生成
    computed_start = start_date.strftime('%Y-%m-%d')
    computed_end = (end_date - timedelta(days=1)).strftime('%Y-%m-%d')
    current_month_str = start_date.strftime('%Y-%m')

    # テンプレートにデータを渡す
    context = {
        'summary_data': summary_data,
        'search_date_start': computed_start,
        'search_date_end': computed_end,
        'current_month': current_month_str,
        'total_quantity': total_quantity,
        'total_sales_quantity': total_sales_quantity,
        'total_remaining': total_remaining,
        'total_revenue': total_revenue,
        'cash': cash,
        'paypay': paypay,
        'digital_payment': digital_payment,
        'invoice_payment': invoice_payment,
        'total_waste_rate': total_waste_rate,
    }

    return render(request, 'performance_data_template.html', context)

@menu_permission_required('can_view_performance_data')
def menu_sales_performance_view(request, year, month, day):
    selected_date = date(year, month, day)

    # ダッシュボードと同じ集計（販売+受注）
    day_dashboard = _build_day_dashboard(selected_date)
    # おかず表 = NO1〜10 + その他(仕出し等)、大盛りごはん表 = NO11
    menu_rows = [r for r in day_dashboard['menu_summary'] if r['product_no'] == '' or 1 <= r['product_no'] <= 10]
    large_rice_rows = [r for r in day_dashboard['menu_summary'] if r['product_no'] == LARGE_RICE_PRODUCT_NO]

    # 合計値を計算（おかず表）
    total_quantity_sum = sum(r['total_quantity'] for r in menu_rows)
    total_sales_quantity_sum = sum(r['total_sales_quantity'] for r in menu_rows)
    total_remaining_sum = sum(r['total_remaining'] for r in menu_rows)
    total_popular_count = sum(r['popular_count'] for r in menu_rows)
    total_unpopular_count = sum(r['unpopular_count'] for r in menu_rows)

    # 合計行の廃棄率も計算
    total_waste_rate = (total_remaining_sum / total_quantity_sum * 100) if total_quantity_sum > 0 else 0

    context = {
        **day_dashboard,
        'selected_date': selected_date,
        'menu_rows': menu_rows,
        'large_rice_rows': large_rice_rows,
        'total_quantity_sum': total_quantity_sum,
        'total_sales_quantity_sum': total_sales_quantity_sum,
        'total_remaining_sum': total_remaining_sum,
        'total_popular_count': total_popular_count,
        'total_unpopular_count': total_unpopular_count,
        'total_waste_rate': total_waste_rate,
    }
    return render(request, 'menu_sales_performance_template.html', context)




# 販売場所別実績データビュー
@menu_permission_required('can_view_performance_by_location')
def performance_by_location_view(request):
    # 現在の年と月を初期値として取得する
    current_year = date.today().year
    current_month = date.today().month
    # 検索された年と月を取得（指定がない場合は現在の年と月を使用）
    search_year = int(request.GET.get('search_year', current_year))
    search_month = int(request.GET.get('search_month', current_month))

    # 販売場所の選択リストを取得
    selected_locations = request.GET.getlist('sales_locations')  # リスト形式で取得

    # 現在の月の全日付を取得
    start_date = date(search_year, search_month, 1)
    end_date = start_date + relativedelta(months=1) - timedelta(days=1)
    days_in_month = [start_date + timedelta(days=i) for i in range((end_date - start_date).days + 1)]

    # 日本語の曜日リスト（インデックス: 0=月曜日, 1=火曜日...6=日曜日）
    JAPANESE_WEEKDAYS = ['月', '火', '水', '木', '金', '土', '日']

    # 各日付に対応する日本語の曜日を取得
    days_with_weekdays = [
        (day, JAPANESE_WEEKDAYS[day.weekday()]) for day in days_in_month
    ]

    # 対象月のデータを取得
    reports = DailyReport.objects.filter(date__range=(start_date, end_date))

    # 選択された販売場所に基づいてフィルタリング
# 「全ての販売場所」もしくは未選択なら全ての販売場所を表示
    if 'all' in selected_locations or not selected_locations:
        locations = SalesLocation.objects.all()
    else:
        # 選択された販売場所だけを表示
        locations = SalesLocation.objects.filter(id__in=selected_locations)


    # 販売場所ごとの日別販売数データを集計
    summary_data = []
    for location in locations:
        day_reports = reports.filter(location=location)

        # 日ごとの合計販売数をリスト化
        sales_per_day = []
        for day in range(1, end_date.day + 1):
            day_date = date(int(search_year), int(search_month), day)
            total_sales = day_reports.filter(date=day_date).aggregate(total_sales=Sum('total_sales_quantity'))['total_sales'] or 0
            sales_per_day.append(total_sales)

        # 0を除外して平均値を計算、整数に丸める
        valid_sales = [sale for sale in sales_per_day if sale > 0]  # 1以上のデータのみを含む
        if valid_sales:
            average_sales = sum(valid_sales) // len(valid_sales)  # 整数で計算
        else:
            average_sales = 0

        # 前月のデータを取得し、前月の平均値を計算（こちらも0を除外）
        previous_month_start = start_date - relativedelta(months=1)
        previous_month_end = previous_month_start + relativedelta(months=1) - timedelta(days=1)
        previous_month_reports = DailyReport.objects.filter(location=location, date__range=(previous_month_start, previous_month_end))

        previous_month_sales = previous_month_reports.values_list('total_sales_quantity', flat=True)
        previous_month_sales = [sale for sale in previous_month_sales if sale > 0]  # 0を除外

        if previous_month_sales:
            previous_month_average = sum(previous_month_sales) // len(previous_month_sales)  # 整数で計算
        else:
            previous_month_average = 0

        # 前月比を整数で計算
        if previous_month_average > 0:
            comparison_to_last_month = average_sales - previous_month_average
            comparison_to_last_month_abs = abs(comparison_to_last_month)  # 絶対値を計算
        else:
            comparison_to_last_month = None
            comparison_to_last_month_abs = None

        # データをリストに追加
        summary_data.append({
            'location': location,
            'sales': sales_per_day,
            'average_sales': average_sales,
            'comparison_to_last_month': comparison_to_last_month,
            'comparison_to_last_month_abs': comparison_to_last_month_abs,  # 絶対値も追加
        })

    context = {
        'summary_data': summary_data,
        'days_in_month': days_with_weekdays,
        'search_year': search_year,  # テンプレートに渡す
        'search_month': search_month,  # テンプレートに渡す
        'locations': SalesLocation.objects.all(),  # 販売場所の全リストを渡す
        'selected_locations': selected_locations,  # 選択された販売場所を渡す
    }

    return render(request, 'performance_by_location_template.html', context)

@login_required
def performance_by_location_view_rol(request):
    # 現在の年と月を初期値として取得する
    current_year = date.today().year
    current_month = date.today().month
    # 検索された年と月を取得（指定がない場合は現在の年と月を使用）
    search_year = int(request.GET.get('search_year', current_year))
    search_month = int(request.GET.get('search_month', current_month))

    # 販売場所の選択リストを取得
    selected_locations = request.GET.getlist('sales_locations')  # リスト形式で取得

    # 現在の月の全日付を取得
    start_date = date(search_year, search_month, 1)
    end_date = start_date + relativedelta(months=1) - timedelta(days=1)
    days_in_month = [start_date + timedelta(days=i) for i in range((end_date - start_date).days + 1)]

    # 日本語の曜日リスト（インデックス: 0=月曜日, 1=火曜日...6=日曜日）
    JAPANESE_WEEKDAYS = ['月', '火', '水', '木', '金', '土', '日']

    # 各日付に対応する日本語の曜日を取得
    days_with_weekdays = [
        (day, JAPANESE_WEEKDAYS[day.weekday()]) for day in days_in_month
    ]

    # 対象月のデータを取得
    reports = DailyReport.objects.filter(date__range=(start_date, end_date))

    # 選択された販売場所に基づいてフィルタリング
# 「全ての販売場所」もしくは未選択なら全ての販売場所を表示
    if 'all' in selected_locations or not selected_locations:
        locations = SalesLocation.objects.all()
    else:
        # 選択された販売場所だけを表示
        locations = SalesLocation.objects.filter(id__in=selected_locations)


    # 販売場所ごとの日別販売数データを集計
    summary_data = []
    for location in locations:
        day_reports = reports.filter(location=location)

        # 日ごとの合計販売数をリスト化
        sales_per_day = []
        for day in range(1, end_date.day + 1):
            day_date = date(int(search_year), int(search_month), day)
            total_sales = day_reports.filter(date=day_date).aggregate(total_sales=Sum('total_sales_quantity'))['total_sales'] or 0
            sales_per_day.append(total_sales)

        # 0を除外して平均値を計算、整数に丸める
        valid_sales = [sale for sale in sales_per_day if sale > 0]  # 1以上のデータのみを含む
        if valid_sales:
            average_sales = sum(valid_sales) // len(valid_sales)  # 整数で計算
        else:
            average_sales = 0

        # 前月のデータを取得し、前月の平均値を計算（こちらも0を除外）
        previous_month_start = start_date - relativedelta(months=1)
        previous_month_end = previous_month_start + relativedelta(months=1) - timedelta(days=1)
        previous_month_reports = DailyReport.objects.filter(location=location, date__range=(previous_month_start, previous_month_end))

        previous_month_sales = previous_month_reports.values_list('total_sales_quantity', flat=True)
        previous_month_sales = [sale for sale in previous_month_sales if sale > 0]  # 0を除外

        if previous_month_sales:
            previous_month_average = sum(previous_month_sales) // len(previous_month_sales)  # 整数で計算
        else:
            previous_month_average = 0

        # 前月比を整数で計算
        if previous_month_average > 0:
            comparison_to_last_month = average_sales - previous_month_average
            comparison_to_last_month_abs = abs(comparison_to_last_month)  # 絶対値を計算
        else:
            comparison_to_last_month = None
            comparison_to_last_month_abs = None

        # データをリストに追加
        summary_data.append({
            'location': location,
            'sales': sales_per_day,
            'average_sales': average_sales,
            'comparison_to_last_month': comparison_to_last_month,
            'comparison_to_last_month_abs': comparison_to_last_month_abs,  # 絶対値も追加
        })

    context = {
        'summary_data': summary_data,
        'days_in_month': days_with_weekdays,
        'search_year': search_year,  # テンプレートに渡す
        'search_month': search_month,  # テンプレートに渡す
        'locations': SalesLocation.objects.all(),  # 販売場所の全リストを渡す
        'selected_locations': selected_locations,  # 選択された販売場所を渡す
    }

    return render(request, 'performance_by_location_template_rol.html', context)

# CSVダウンロード機能
@menu_permission_required('can_view_performance_data')
def download_csv(request):
    # GETリクエストから日付範囲を取得
    search_date_start = request.GET.get('search_date_start')
    search_date_end = request.GET.get('search_date_end')

    # デフォルト値として今日の日付を設定
    today = datetime.today().date()

    try:
        if search_date_start and search_date_end:
            # 文字列から日付オブジェクトに変換
            start_date = datetime.strptime(search_date_start, '%Y-%m-%d').date()
            end_date = datetime.strptime(search_date_end, '%Y-%m-%d').date()
            end_date = end_date + timedelta(days=1)
        else:
            # デフォルトは今日の日付を範囲とする
            start_date = today
            end_date = today + timedelta(days=1)
    except ValueError:
        # 日付の変換に失敗した場合は今日の日付を使用
        start_date = today
        end_date = today + timedelta(days=1)

    # 日付範囲に基づいてレポートを取得
    reports = DailyReport.objects.filter(date__range=[start_date, end_date])
    orders = Order.objects.filter(delivery_date__range=[start_date, end_date])

    # レスポンスをCSV形式で作成（Shift-JISエンコーディングを指定）
    response = HttpResponse(content_type='text/csv; charset=shift-jis')
    filename = "販売実績集計データ.csv"
    filename_encoded = urllib.parse.quote(filename)
    response['Content-Disposition'] = f'attachment; filename*=UTF-8\'\'{filename_encoded}'

    # Shift-JIS用のCSVライターを作成
    writer = csv.writer(response)

    # ヘッダーをShift-JISでエンコード
    header = ['日付', '総持参数', '総販売数', '総残数', '売上総額(¥)', '現金(¥)', 'PayPay(¥)', '電子決済(¥)', '請求書払い(¥)', '廃棄率(%)']
    writer.writerow([h.encode('shift-jis', 'ignore').decode('shift-jis') for h in header])

    # 日付ごとに集計データを取得してCSVに書き込む
    date_range = (end_date - start_date).days

    for i in range(date_range):
        current_date = start_date + timedelta(days=i)
        daily_reports = reports.filter(date=current_date)
        daily_orders = orders.filter(delivery_date=current_date)

        day_data = _aggregate_daily_performance(current_date, daily_reports, daily_orders)

        # 日付を文字列に変換
        date_str = current_date.strftime('%Y-%m-%d')

        # データ行を作成してShift-JISでエンコード
        row = [
            date_str,
            str(day_data['total_quantity']),
            str(day_data['total_sales_quantity']),
            str(day_data['total_remaining']),
            str(day_data['total_revenue']),
            str(day_data['cash']),
            str(day_data['paypay']),
            str(day_data['digital_payment']),
            str(day_data['invoice_payment']),
            f"{day_data['waste_rate']:.1f}"
        ]
        writer.writerow([str(item).encode('shift-jis', 'ignore').decode('shift-jis') for item in row])

    return response

def _csv_breakdowns(report):
    """日計表CSVの末尾の内訳3列：単価別（商品ごとの記録から）・クーポン・サービス（割引明細から）。"""
    by_price = {}
    for entry in report.entries.all():
        unit = int(entry.unit_price) if entry.unit_price is not None else (
            int(entry.total_sales) // entry.sales_quantity if entry.sales_quantity else 0)
        if unit > 0:
            by_price[unit] = by_price.get(unit, 0) + entry.sales_quantity
    price_text = " / ".join(f"{p}:{q}" for p, q in sorted(by_price.items(), reverse=True))

    def lines_text(group):
        parts = []
        for line in sorted(report.discount_lines.all(), key=lambda l: -l.base_price):
            if line.group != group:
                continue
            parts.append(f"割引{line.unit_amount}:{line.quantity}" if line.label == SERVICE_FLAT_LABEL
                         else f"{line.base_price}:{line.quantity}")
        return " / ".join(parts)

    return [price_text, lines_text("coupon"), lines_text("service")]


def _csv_extra_items(report, labels):
    """割引設定で後から足した項目の枚数（列の並びは labels）。"""
    counts = {}
    for line in report.discount_lines.all():
        if line.item is not None and not line.item.legacy_field:
            counts[line.item.csv_label] = counts.get(line.item.csv_label, 0) + line.quantity
    return [counts.get(label, 0) for label in labels]


CSV_ENTRY_SLOTS = 11  # 日計表CSVの商品枠数（ヘッダーの商品名1〜11）
CSV_ENTRY_COLS = 9    # 1商品あたりの列数


# 売場の様子（2026-10 追加）。割引の追加列のさらに後ろに出す（既存列の位置を動かさない）
SITUATION_CSV_HEADER = ['販売中の天気', '体感（選択）', '判定', 'ふだんの販売数', '気づいたこと', 'ひと言',
                        '買えなかった人数', 'いつもの担当', '雨量(11-13時)', '気温(11-13時)', '体感温度(11-13時)',
                        '風速(11-13時)', '降雪(11-13時)', '明日以降の食数']


def _csv_situation(report):
    labels = dict(DailyReport.WEATHER_CHOICES)
    feels = dict(DailyReport.FEELS_CHOICES)
    kinds = dict(DailyReport.UNUSUAL_CHOICES)
    regular = {True: 'はい', False: 'いいえ'}.get(report.staff_is_regular, '')
    return [labels.get(report.weather_during_sales, ''), feels.get(report.feels, ''),
            kinds.get(report.unusual_kind, '') if report.usual_sales is not None or report.unusual_kind else '',
            report.usual_sales if report.usual_sales is not None else '',
            '／'.join(report.unusual_reasons or []), report.unusual_note,
            report.lost_customers if report.lost_customers is not None else '', regular,
            *['' if v is None else v for v in (report.auto_lunch_precip, report.auto_lunch_temp,
                                                report.auto_lunch_feels, report.auto_lunch_wind,
                                                report.auto_lunch_snow)],
            _csv_plans(report)]


def _csv_plans(report):
    """1枚の日計表に何日分も書けるので1列にまとめる。例：10/22:40〜45 取置き10 雨なら38 ／ 10/23:50"""
    parts = []
    for p in sorted(report.quantity_plans.all(), key=lambda x: x.target_date):
        text = f"{p.target_date.month}/{p.target_date.day}:{p.qty_label or '—'}"
        if p.kept is not None:
            text += f" 取置き{p.kept}"
        if p.rain_label:
            text += f" 雨なら{p.rain_label}"
        parts.append(text)
    return ' ／ '.join(parts)


# CSVダウンロード機能(allreport)
@menu_permission_required('can_view_daily_report_list')
def download_csv_allreport(request):
    # HTTPレスポンスにCSVのヘッダーを設定（文字コードをUTF-8に変更）
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response.write('\ufeff')  # ← この1行でUTF-8のBOMを付加
    filename = "日計表送信データ.csv"
    filename_encoded = urllib.parse.quote(filename)
    response['Content-Disposition'] = f'attachment; filename*=UTF-8\'\'{filename_encoded}'

    # UTF-8用のCSVライターを作成
    writer = csv.writer(response)

    # モデルの全フィールドを取得
    fields = [field.name for field in DailyReport._meta.get_fields()]

    # CSVヘッダーを書き込み（Shift-JISでエンコード）
    header = ['レポートID', '販売場所NO', '日付', '販売場所', '担当者', '天気', '気温', '総持参数', 
              '単価別販売数1', '単価別販売数2', '単価別販売数3', '総販売数', '総残数', 
              'その他1項目', 'その他1単価', 'その他1販売数', 'その他2項目', 'その他2単価', 'その他2販売数', 
              'その他売上合計', '総売上', 'ご飯なし', 'ご飯追加', 'クーポン650', 'クーポン700',
              '割引・返金50円', '割引・返金100円', 'サービス名', 'サービス単価', 'サービス600', 
              'サービス700', 'サービス100', '割引合計', 'PayPay', '電子決済', '現金', '差額', 
              '出発時間', '到着時間', '開店時間', '完売時間', '閉店時間', 'ガソリン代', '高速代', 
              '駐車場代', 'パート代', 'その他経費', 'コメント', '明日の食数設定', '確認済み', '更新日時',
              '商品名1', '商品NO1', '持参数1', '販売数1', '残数1', '売上1', '完売1', '人気1', '不人気1',
              '商品名2', '商品NO2', '持参数2', '販売数2', '残数2', '売上2', '完売2', '人気2', '不人気2',
              '商品名3', '商品NO3', '持参数3', '販売数3', '残数3', '売上3', '完売3', '人気3', '不人気3',
              '商品名4', '商品NO4', '持参数4', '販売数4', '残数4', '売上4', '完売4', '人気4', '不人気4',
              '商品名5', '商品NO5', '持参数5', '販売数5', '残数5', '売上5', '完売5', '人気5', '不人気5',
              '商品名6', '商品NO6', '持参数6', '販売数6', '残数6', '売上6', '完売6', '人気6', '不人気6',
              '商品名7', '商品NO7', '持参数7', '販売数7', '残数7', '売上7', '完売7', '人気7', '不人気7',
              '商品名8', '商品NO8', '持参数8', '販売数8', '残数8', '売上8', '完売8', '人気8', '不人気8',
              '商品名9', '商品NO9', '持参数9', '販売数9', '残数9', '売上9', '完売9', '人気9', '不人気9',
              '商品名10', '商品NO10', '持参数10', '販売数10', '残数10', '売上10', '完売10', '人気10', '不人気10',
              '商品名11', '商品NO11', '持参数11', '販売数11', '残数11', '売上11', '完売11', '人気11', '不人気11',
              # 後から増えた列は既存列の位置を動かさないよう末尾に足す
              'クーポン750', 'サービス750',
              # 値段の種類が増えても列が増えないよう、内訳は「値段:個数」を1列にまとめる（S2）
              '単価別内訳', 'クーポン内訳', 'サービス内訳',
              ]# ヘッダーにエントリのフィールドを追加

    # 割引設定で後から足した項目は、内訳列のさらに後ろに作った順で列を足す（一度出した列は消さない）
    extra_labels = list(dict.fromkeys(
        DiscountItem.objects.filter(legacy_field='').order_by('id').values_list('csv_label', flat=True)))
    header = header + extra_labels + SITUATION_CSV_HEADER

    # ヘッダーを書き込む
    writer.writerow(header)

    # 日付範囲・販売場所・担当者で絞り込み（一覧画面と同じ条件でCSV出力）
    search_date_start = request.GET.get('search_date_start')
    search_date_end = request.GET.get('search_date_end')
    search_location = request.GET.get('search_location')
    search_person = request.GET.get('search_person')

    reports = DailyReport.objects.all().prefetch_related('entries', 'discount_lines__item', 'quantity_plans')

    if search_date_start and search_date_end:
        start_date = datetime.strptime(search_date_start, '%Y-%m-%d')
        end_date = datetime.strptime(search_date_end, '%Y-%m-%d')
        reports = reports.filter(date__range=(start_date, end_date))
    if search_location:
        reports = reports.filter(location=search_location)
    if search_person:
        reports = reports.filter(person_in_charge=search_person)

    # レコードを書き込み（文字列をShift-JISでエンコード）
    for report in reports:
        # DailyReport のデータを行に追加
        row = [
            report.id,  # レポートID
            report.location_no,  # 販売場所NO
            report.date,  # 日付
            report.location,  # 販売場所
            report.person_in_charge,  # 担当者
            report.weather,  # 天気
            report.temp,  # 気温
            report.total_quantity,  # 持参数合計
            report.sales_price_quantity_1,  # 単価別販売数1
            report.sales_price_quantity_2,  # 単価別販売数2
            report.sales_price_quantity_3,  # 単価別販売数3
            report.total_sales_quantity,  # 販売数合計
            report.total_remaining,  # 残数合計
            report.others_sales_1,  # その他1項目
            report.others_price1,  # その他1単価
            report.others_sales_quantity1,  # その他1販売数
            report.others_sales_2,  # その他2項目
            report.others_price2,  # その他2単価
            report.others_sales_quantity2,  # その他2販売数
            report.total_others_sales,  # その他売上合計
            report.total_revenue,  # 総売上
            report.no_rice_quantity,  # ご飯なし
            report.extra_rice_quantity,  # ご飯追加
            report.coupon_type_600,  # クーポン600
            report.coupon_type_700,  # クーポン700
            report.discount_50,  # 割引・返金50
            report.discount_100,  # 割引・返金100
            report.service_name,  # サービス名
            report.service_price,  # サービス価格
            report.service_type_600,  # サービス600
            report.service_type_700,  # サービス700
            report.service_type_100,  # サービス100
            report.total_discount,  # 割引合計
            report.paypay,  # PayPay
            report.digital_payment,  # 電子決済
            report.cash,  # 現金
            report.sales_difference,  # 差額
            report.departure_time,  # 出発時間
            report.arrival_time,  # 到着時間
            report.opening_time,  # 開店時間
            report.sold_out_time,  # 完売時間
            report.closing_time,  # 閉店時間
            report.gasolin,  # ガソリン代
            report.highway,  # 高速代
            report.parking,  # 駐車場代
            report.part,  # パート代
            report.others,  # その他経費
            report.comments,  # コメント
            report.food_count_setting,  # 明日の食数設定
            report.confirmed,  # 確認済みフラグ
            report.updated_at  # 更新日時
        ]

        # DailyReportEntry のデータを取得して行に追加
        entries = report.entries.all()
        entry_data = []
        for entry in entries:
            entry_data.extend([
                entry.product_no, entry.product, entry.quantity, entry.sales_quantity,
                entry.remaining_number, entry.total_sales, entry.sold_out, entry.popular, entry.unpopular
            ])
        # 商品枠（11枠×9列）を空欄で埋めて、末尾の追加列の位置を全行で揃える
        entry_data.extend([''] * (CSV_ENTRY_SLOTS * CSV_ENTRY_COLS - len(entry_data)))

        # 1行にまとめて書き込む（末尾の追加列はヘッダーの並びと合わせる）
        writer.writerow(row + entry_data + [report.coupon_type_750, report.service_type_750]
                        + _csv_breakdowns(report) + _csv_extra_items(report, extra_labels)
                        + _csv_situation(report))

    return response


@login_required
def location_performance_view(request, location_id, search_year, search_month):
    # 対象の販売場所を取得
    location = get_object_or_404(SalesLocation, id=location_id)

    # 対象月の最初と最後の日付を取得
    start_date = date(search_year, search_month, 1)
    end_date = start_date + relativedelta(months=1) - timedelta(days=1)

    # 現在の月の全日付を取得
    days_in_month = [start_date + timedelta(days=i) for i in range((end_date - start_date).days + 1)]

    # 対象月の日ごとの販売データを取得
    reports = DailyReport.objects.filter(location=location, date__range=(start_date, end_date))

    # 曜日を日本語に変換するマッピング
    day_of_week_japanese = ['日', '月', '火', '水', '木', '金', '土']

    # 曜日のラベルを作成（%Y-%m-%dに日本語の曜日を追加）
    labels = [day.strftime('%d') + f" ({day_of_week_japanese[day.weekday()]})" for day in days_in_month]


    # 日ごとの合計販売数をリスト化
    sales_per_day = []
    for day in days_in_month:
        total_sales = reports.filter(date=day).aggregate(total_sales=Sum('total_sales_quantity'))['total_sales'] or 0
        sales_per_day.append(total_sales)

    # 前月のデータを取得
    prev_month_start = start_date - relativedelta(months=1)
    prev_month_end = prev_month_start + relativedelta(months=1) - timedelta(days=1)

    # 前月の販売データを取得（0を除く）
    prev_month_reports = DailyReport.objects.filter(
        location=location, date__range=(prev_month_start, prev_month_end)
    ).exclude(total_sales_quantity=0)

    # 前月の平均販売数を計算（0を除いたデータのみで計算）
    total_sales_prev_month = prev_month_reports.aggregate(total_sales=Sum('total_sales_quantity'))['total_sales'] or 0
    days_in_prev_month = prev_month_reports.count()  # 0を除いた販売がある日の数を使用
    avg_sales_prev_month = total_sales_prev_month / days_in_prev_month if days_in_prev_month > 0 else 0

    # 日付と販売数をペアにする
    days_and_sales = zip(days_in_month, sales_per_day)

    # 戻り先のURLを構築
    previous_url = reverse('location_performance', kwargs={'location_id': location_id, 'search_year': search_year, 'search_month': search_month})

    # コンテキストにデータを渡す
    context = {
        'location': location,
        'search_year': search_year,
        'search_month': search_month,
        'days_in_month': days_in_month,  # 日付リストを直接渡す
        'sales_per_day': sales_per_day,  # 販売数リストを直接渡す
        'avg_sales_prev_month': avg_sales_prev_month,  # 前月の平均販売数（0を除いた）
        'labels': labels,  # 曜日ラベルを追加
        'previous_url': previous_url,  # 戻り先URLを渡す
        'selected_location': location_id,  # 戻るボタン用にlocation_idを追加
    }

    return render(request, 'location_performance_template.html', context)

@menu_permission_required('can_view_menu_history')
def menu_history_view(request):
    # 絞り込み条件（GETで受け取り、URL共有・戻る操作に対応）
    menu_name = request.GET.get('menu_name', '').strip()
    search_date_start = request.GET.get('search_date_start', '')
    search_date_end = request.GET.get('search_date_end', '')
    search_location = request.GET.get('search_location', '')
    sort = request.GET.get('sort', 'date_desc')

    # 絞り込み用の選択肢
    menu_choices = (
        DailyReportEntry.objects
        .exclude(product__isnull=True)
        .exclude(product='')
        .values_list('product', flat=True)
        .distinct()
        .order_by('product')
    )
    location_choices = SalesLocation.objects.all().order_by('no')

    summary_data = []
    period_summary = None

    if menu_name:
        entries = DailyReportEntry.objects.filter(product=menu_name).select_related('report')
        if search_date_start and search_date_end:
            entries = entries.filter(report__date__range=[search_date_start, search_date_end])
        if search_location:
            entries = entries.filter(report__location=search_location)

        # 日付ごとに集計（複数拠点分は合算）
        grouped = entries.values('report__date', 'product').annotate(
            total_quantity=Sum('quantity'),
            total_sales_quantity=Sum('sales_quantity'),
            total_remaining=Sum('remaining_number'),
            total_sales=Sum('total_sales'),
            sold_out_count=Count('id', filter=Q(sold_out=True)),
            popular_count=Count('id', filter=Q(popular=True)),
            unpopular_count=Count('id', filter=Q(unpopular=True)),
        )

        summary_data = list(grouped)
        for entry in summary_data:
            q = entry['total_quantity'] or 0
            r = entry['total_remaining'] or 0
            entry['waste_rate'] = (r / q * 100) if q > 0 else 0

        # 並べ替え
        if sort == 'date_asc':
            summary_data.sort(key=lambda e: e['report__date'])
        elif sort == 'waste_desc':
            summary_data.sort(key=lambda e: e['waste_rate'], reverse=True)
        elif sort == 'sales_desc':
            summary_data.sort(key=lambda e: e['total_sales_quantity'] or 0, reverse=True)
        else:  # date_desc（既定）
            summary_data.sort(key=lambda e: e['report__date'], reverse=True)

        # 期間サマリー（仕込み判断用の集計）
        agg = entries.aggregate(
            total_quantity=Sum('quantity'),
            total_sales_quantity=Sum('sales_quantity'),
            total_remaining=Sum('remaining_number'),
            total_sales=Sum('total_sales'),
            sold_out_count=Count('id', filter=Q(sold_out=True)),
        )
        day_count = entries.values('report__date').distinct().count()
        tq = agg['total_quantity'] or 0
        tr = agg['total_remaining'] or 0
        tsq = agg['total_sales_quantity'] or 0
        period_summary = {
            'total_quantity': tq,
            'total_sales_quantity': tsq,
            'total_remaining': tr,
            'total_sales': agg['total_sales'] or 0,
            'sold_out_count': agg['sold_out_count'] or 0,
            'waste_rate': (tr / tq * 100) if tq > 0 else 0,
            'day_count': day_count,
            # 1日あたり平均販売数＝仕込み目安
            'avg_sales_per_day': (tsq / day_count) if day_count > 0 else 0,
        }

    context = {
        'summary_data': summary_data,
        'period_summary': period_summary,
        'menu_name': menu_name,
        'menu_choices': menu_choices,
        'location_choices': location_choices,
        'search_date_start': search_date_start,
        'search_date_end': search_date_end,
        'search_location': search_location,
        'sort': sort,
    }
    return render(request, 'menu_history_template.html', context)


@menu_permission_required('can_view_menu_history')
def menu_ranking_view(request):
    """全メニュー横断で売れ行きをランキング表示（売れ残り・不振メニューの炙り出し用）"""
    # 絞り込み条件
    search_date_start = request.GET.get('search_date_start', '')
    search_date_end = request.GET.get('search_date_end', '')
    search_location = request.GET.get('search_location', '')
    sort = request.GET.get('sort', 'waste_desc')

    # 足切り日数（たまにしか出さない商品がノイズで上位に来ないように）
    try:
        min_days = int(request.GET.get('min_days', 3))
    except (TypeError, ValueError):
        min_days = 3

    location_choices = SalesLocation.objects.all().order_by('no')

    entries = (
        DailyReportEntry.objects
        .exclude(product__isnull=True)
        .exclude(product='')
        .select_related('report')
    )
    if search_date_start and search_date_end:
        entries = entries.filter(report__date__range=[search_date_start, search_date_end])
    if search_location:
        entries = entries.filter(report__location=search_location)

    # メニュー単位で期間集計
    grouped = entries.values('product').annotate(
        total_quantity=Sum('quantity'),
        total_sales_quantity=Sum('sales_quantity'),
        total_remaining=Sum('remaining_number'),
        total_sales=Sum('total_sales'),
        sold_out_count=Count('id', filter=Q(sold_out=True)),
        popular_count=Count('id', filter=Q(popular=True)),
        unpopular_count=Count('id', filter=Q(unpopular=True)),
        day_count=Count('report__date', distinct=True),
    )

    ranking = []
    for row in grouped:
        q = row['total_quantity'] or 0
        r = row['total_remaining'] or 0
        s = row['total_sales_quantity'] or 0
        d = row['day_count'] or 0
        # 足切り＆持参ゼロ（=実質未提供）を除外
        if d < min_days or q <= 0:
            continue
        row['waste_rate'] = (r / q * 100) if q > 0 else 0          # 廃棄率（売れ残り率）
        row['avg_sales_per_day'] = (s / d) if d > 0 else 0        # 1日平均販売数
        ranking.append(row)

    # 並べ替え（既定＝売れ残りワースト）
    if sort == 'sales_asc':
        ranking.sort(key=lambda e: e['total_sales_quantity'] or 0)
    elif sort == 'sales_desc':
        ranking.sort(key=lambda e: e['total_sales_quantity'] or 0, reverse=True)
    elif sort == 'avg_asc':
        ranking.sort(key=lambda e: e['avg_sales_per_day'])
    elif sort == 'avg_desc':
        ranking.sort(key=lambda e: e['avg_sales_per_day'], reverse=True)
    elif sort == 'waste_asc':
        ranking.sort(key=lambda e: e['waste_rate'])
    else:  # waste_desc（既定）
        ranking.sort(key=lambda e: e['waste_rate'], reverse=True)

    # 表示中が「売れ筋ベスト（good）」か「売れ残りワースト（bad）」か
    good_sorts = {'waste_asc', 'avg_desc', 'sales_desc'}
    ranking_mode = 'good' if sort in good_sorts else 'bad'

    context = {
        'ranking': ranking,
        'menu_count': len(ranking),
        'location_choices': location_choices,
        'search_date_start': search_date_start,
        'search_date_end': search_date_end,
        'search_location': search_location,
        'sort': sort,
        'ranking_mode': ranking_mode,
        'min_days': min_days,
    }
    return render(request, 'menu_ranking_template.html', context)


@menu_permission_required('can_view_performance_by_location')
def location_ranking_view(request):
    """販売場所を横断で売れ行きランキング表示（好調／不振の販売場所を炙り出す）"""
    # 絞り込み条件
    search_date_start = request.GET.get('search_date_start', '')
    search_date_end = request.GET.get('search_date_end', '')
    search_type = request.GET.get('search_type', '')
    sort = request.GET.get('sort', 'waste_desc')

    # 足切り日数（稼働の少ない場所がノイズで上位に来ないように）
    try:
        min_days = int(request.GET.get('min_days', 3))
    except (TypeError, ValueError):
        min_days = 3

    # 販売形式（SalesLocation.type）絞り込み用の選択肢
    type_choices = (
        SalesLocation.objects
        .exclude(type__isnull=True)
        .exclude(type='')
        .values_list('type', flat=True)
        .distinct()
        .order_by('type')
    )

    entries = (
        DailyReportEntry.objects
        .exclude(report__location__isnull=True)
        .exclude(report__location='')
        .select_related('report')
    )
    if search_date_start and search_date_end:
        entries = entries.filter(report__date__range=[search_date_start, search_date_end])
    if search_type:
        # 販売形式→対象の販売場所名に展開して絞り込み（type と location は名前で紐づく）
        type_location_names = SalesLocation.objects.filter(type=search_type).values_list('name', flat=True)
        entries = entries.filter(report__location__in=list(type_location_names))

    # お弁当（メニュー1〜10）だけを集計対象にする。大盛りごはん(11)や空行(product_no=0)は除外。
    # ＝持参数・販売数・残数・廃棄率・稼働日数すべてお弁当ベースで揃える。
    entries = entries.filter(product_no__gte=1, product_no__lte=10)

    # 販売場所単位で期間集計
    grouped = entries.values('report__location').annotate(
        total_quantity=Sum('quantity'),
        total_sales_quantity=Sum('sales_quantity'),
        total_remaining=Sum('remaining_number'),
        total_sales=Sum('total_sales'),
        day_count=Count('report__date', distinct=True),
    )

    # 完売回数＝「その日のお弁当(1〜10)がすべて完売した日」の数（メニュー別完売の合計ではない）。
    # 日(report)ごとに、持参したお弁当が1つ以上あり、その全部が完売なら“完売日”。
    # ＝日単位のカウントなので、完売回数が稼働日数を超えることはない。
    report_rollup = entries.values('report_id', 'report__location').annotate(
        bento_brought=Count('id', filter=Q(quantity__gt=0)),
        bento_soldout=Count('id', filter=Q(quantity__gt=0, sold_out=True)),
    )
    sold_out_days = {}
    for rr in report_rollup:
        if rr['bento_brought'] > 0 and rr['bento_brought'] == rr['bento_soldout']:
            loc = rr['report__location']
            sold_out_days[loc] = sold_out_days.get(loc, 0) + 1

    ranking = []
    for row in grouped:
        q = row['total_quantity'] or 0
        r = row['total_remaining'] or 0
        s = row['total_sales_quantity'] or 0
        d = row['day_count'] or 0
        # 足切り＆持参ゼロ（=実質未稼働）を除外
        if d < min_days or q <= 0:
            continue
        row['waste_rate'] = (r / q * 100) if q > 0 else 0          # 廃棄率（売れ残り率）
        row['avg_sales_per_day'] = (s / d) if d > 0 else 0        # 1日平均販売数
        row['sold_out_count'] = sold_out_days.get(row['report__location'], 0)  # お弁当全完売した日数
        ranking.append(row)

    # 並べ替え（既定＝売れ残りワースト）
    if sort == 'sales_asc':
        ranking.sort(key=lambda e: e['total_sales_quantity'] or 0)
    elif sort == 'sales_desc':
        ranking.sort(key=lambda e: e['total_sales_quantity'] or 0, reverse=True)
    elif sort == 'avg_asc':
        ranking.sort(key=lambda e: e['avg_sales_per_day'])
    elif sort == 'avg_desc':
        ranking.sort(key=lambda e: e['avg_sales_per_day'], reverse=True)
    elif sort == 'waste_asc':
        ranking.sort(key=lambda e: e['waste_rate'])
    else:  # waste_desc（既定）
        ranking.sort(key=lambda e: e['waste_rate'], reverse=True)

    # 表示中が「好調ベスト（good）」か「不振ワースト（bad）」か
    good_sorts = {'waste_asc', 'avg_desc', 'sales_desc'}
    ranking_mode = 'good' if sort in good_sorts else 'bad'

    context = {
        'ranking': ranking,
        'menu_count': len(ranking),
        'type_choices': type_choices,
        'search_date_start': search_date_start,
        'search_date_end': search_date_end,
        'search_type': search_type,
        'sort': sort,
        'ranking_mode': ranking_mode,
        'min_days': min_days,
    }
    return render(request, 'location_ranking_template.html', context)

@menu_permission_required(('can_view_performance_by_location', 'can_view_performance_by_location_rol'))
def performance_by_location_calender_view(request, location_id, search_year, search_month):
    # 対象の販売場所を取得
    location = get_object_or_404(SalesLocation, id=location_id)

    # 年と月の選択を処理
    if request.method == "GET":
        search_year = request.GET.get('year', search_year)
        search_month = request.GET.get('month', search_month)

    # 対象月の最初と最後の日付を取得
    start_date = date(int(search_year), int(search_month), 1)
    end_date = start_date + relativedelta(months=1) - timedelta(days=1)

    # 日曜日を最初の曜日として設定
    calendar.setfirstweekday(calendar.SUNDAY)

    # 現在の月の全日付を取得
    days_in_month = [start_date + timedelta(days=i) for i in range((end_date - start_date).days + 1)]

    # カレンダーの生成
    month_days = calendar.monthcalendar(int(search_year), int(search_month))

    # 対象月の日ごとの販売データを取得
    reports = DailyReport.objects.filter(location=location, date__range=(start_date, end_date))

    # 各日付に対する販売データを取得
    performance_data = defaultdict(lambda: {'sales': 0, 'total_quantity': 0, 'weather': None, 'closing_time': None})
    for report in reports:
        day = report.date.day
        performance_data[day]['sales'] += report.total_sales_quantity
        performance_data[day]['total_quantity'] += report.total_quantity  # total_quantityを追加
        if not performance_data[day]['closing_time'] or report.closing_time > performance_data[day]['closing_time']:
            performance_data[day]['closing_time'] = report.closing_time
        if performance_data[day]['weather'] is None:  # weatherを初期化
            performance_data[day]['weather'] = report.weather

    # コンテキストにデータを渡す
    context = {
        'location': location,
        'search_year': search_year,
        'search_month': search_month,
        'performance_data': performance_data,  # 日付ごとの販売データと閉店時間を含む
        'month_days': month_days,  # カレンダーの日付を追加
    }

    # 例: 年と月のリストを作成
    available_years = range(2020, datetime.today().year + 1)  # 2020年から現在の年まで
    available_months = range(1, 13)  # 1月から12月まで

    context.update({
        'available_years': available_years,  # 年のリストを追加
        'available_months': available_months,  # 月のリストを追加
    })

    return render(request, 'performance_by_location_calender.html', context)


@login_required
def get_shin_yokohama_users(request):
    """新横浜担当者一覧をJSON形式で返すAPIエンドポイント"""
    users = UserMenuPermission.objects.filter(shin_yokohama=True, user__is_active=True).select_related('user')
    data = [
        {'id': perm.user.id, 'name': f"{perm.user.last_name} {perm.user.first_name}"}
        for perm in users
    ]
    return JsonResponse(data, safe=False)


@menu_permission_required('can_view_dashboard')
def performance_analysis_view(request):
    """実績分析：期間ごとの売り場・メニューの実績と前月比・前週比・12か月推移（社長向け）"""
    from sales.performance_analysis import analyze, default_period

    today = timezone.localdate()
    default_start, default_end = default_period(today)
    start_raw = request.GET.get('start', '')
    end_raw = request.GET.get('end', '')
    error = None
    if start_raw or end_raw:
        try:
            start = date.fromisoformat(start_raw)
            end = date.fromisoformat(end_raw)
        except ValueError:
            error = '日付が不正です'
        else:
            if start > end:
                error = '開始日が終了日より後です'
    else:
        start, end = default_start, default_end

    last_month_end = today.replace(day=1) - timedelta(days=1)
    context = {
        'start_value': start_raw if error else start.isoformat(),
        'end_value': end_raw if error else end.isoformat(),
        'error': error,
        'a': None if error else analyze(start, end),
        'last_month_start': last_month_end.replace(day=1).isoformat(),
        'last_month_end': last_month_end.isoformat(),
    }
    if context['a']:
        from sales.permissions import is_admin
        from .forms import AnalysisBasisForm
        if is_admin(request.user):
            from sales.performance_analysis import default_rules
            context['basis_forms'] = {
                'location': AnalysisBasisForm(instance=context['a']['location_setting'], prefix='location'),
                'menu': AnalysisBasisForm(instance=context['a']['menu_setting'], prefix='menu'),
            }
            from sales.models import AnalysisBasisSetting
            context['color_choices'] = AnalysisBasisSetting.COLOR_CHOICES
            # 色の段は5行。保存済みの段、なければ「20%以上 赤太字・10%以上 オレンジ」を入れておき、残りは空行
            context['basis_bands'] = {}
            for t in ('location', 'menu'):
                bands = list(context['a'][f'{t}_setting'].waste_bands) or [
                    {'min': 20.0, 'color': 'danger', 'bold': True}, {'min': 10.0, 'color': 'orange', 'bold': False}]
                context['basis_bands'][t] = bands + [{'min': None, 'color': 'danger', 'bold': False}] * (5 - len(bands))
            # 条件の指標の選択肢（売り場とメニューで違う）。単位・桁・上限は入力欄の制約に使う
            from sales.models import (OTHER_RULE_LABEL, RULE_COLOR_CHOICES, RULE_COND_MAX, RULE_LABEL_MAX, RULE_MAX,
                                      RULE_METRIC_KEYS, RULE_METRICS, RULE_OPS, metric_name)

            def metric_attrs(k):
                return {'unit': RULE_METRICS[k][1], 'step': '0.1' if RULE_METRICS[k][2] else '1', 'max': RULE_METRICS[k][3]}
            context['rule_metrics'] = {
                t: [dict(metric_attrs(k), key=k, name=metric_name(k, t)) for k in RULE_METRIC_KEYS[t]]
                for t in ('location', 'menu')
            }
            # モーダルの「評価ごと」の欄：保存済みの評価、なければ今の基準線から作った初期値。条件には入力欄の単位等を付ける
            context['basis_rules'] = {
                t: [dict(r, conds=[dict(c, **metric_attrs(c['metric'])) for c in r['conds']]) for r in
                    (context['a'][f'{t}_setting'].normalized_rules() or default_rules(t, context['a'][f'{t}_basis']))]
                for t in ('location', 'menu')
            }
            context['rule_ops'] = list(RULE_OPS.items())
            context['rule_colors'] = RULE_COLOR_CHOICES
            context['rule_limits'] = {'max': RULE_MAX, 'cond_max': RULE_COND_MAX, 'label_max': RULE_LABEL_MAX,
                                      'other': OTHER_RULE_LABEL}
        from sales.day_review import stop_notes
        from sales.permissions import has_menu_permission
        context['stop_notes'] = stop_notes(start, end)
        context['notes_link'] = has_menu_permission(request.user, 'can_view_daily_report_list')
        context['notes_year'] = start.year != end.year
        context['saved'] = request.GET.get('saved', '')
        context['basis_error'] = request.GET.get('basis_error', '')
        # 保存できなかった理由（画面の確かめをすり抜けたときだけ。1回出したら消す）
        context['basis_error_list'] = request.session.pop('pa_basis_errors', []) if context['basis_error'] else []
        context['trend_has_data'] = any(not m['empty'] for m in context['a']['trend'])
        context['trend_data'] = {
            'labels': [m['month'].strftime('%Y/%m') for m in context['a']['trend']],
            'sales': [None if m['empty'] else m['sales'] for m in context['a']['trend']],
            'remaining': [None if m['empty'] else m['remaining'] for m in context['a']['trend']],
            'revenue': [None if m['empty'] else m['revenue'] for m in context['a']['trend']],
            'deltas': [None if m['empty'] else m['deltas'] for m in context['a']['trend']],
        }
    return render(request, 'performance_analysis.html', context)

@require_POST
@menu_permission_required('can_view_dashboard', staff=True)
def performance_analysis_basis_save(request, target):
    """実績分析の評価基準を保存して、同じ期間・同じセクションに戻る。"""
    from urllib.parse import urlencode
    from django.http import Http404
    from sales.models import AnalysisBasisLog, AnalysisBasisSetting
    from sales.performance_analysis import basis_setting
    from .forms import AnalysisBasisForm

    if target not in dict(AnalysisBasisSetting.TARGET_CHOICES):
        raise Http404
    setting = basis_setting(target)
    before = setting.summary()
    form = AnalysisBasisForm(request.POST, instance=setting, prefix=target)
    back = reverse('performance_analysis')
    query = urlencode({k: request.POST.get(k, '') for k in ('start', 'end') if request.POST.get(k)})
    anchor = '#sec-locations' if target == 'location' else '#sec-menus'
    # 保存の結果はセクションの中に出す（アンカーで飛ぶので画面上部の通知は見えない）
    if not form.is_valid():
        request.session['pa_basis_errors'] = [e for errors in form.errors.values() for e in errors]
        return redirect(f'{back}?{query}&basis_error={target}{anchor}')
    setting = form.save(commit=False)
    setting.updated_by = request.user
    setting.save()
    after = setting.summary()
    if after != before:
        AnalysisBasisLog.objects.create(target=target, before=before, after=after, changed_by=request.user)
    return redirect(f'{back}?{query}&saved={target}{anchor}')


# ===== メッセージ/リアクション AJAX ビュー =====

@login_required
@require_POST
def report_message_send(request, report_pk):
    """管理者が日計表コメントへテキスト返信またはリアクションを送る"""
    report = get_object_or_404(DailyReport, pk=report_pk)
    try:
        if not request.user.menu_permission.can_view_daily_report_list:
            return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)
    except Exception:
        return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)

    field_target = request.POST.get('field_target', 'comments')
    if field_target not in ('comments', 'food_count_setting'):
        return JsonResponse({'ok': False, 'error': '不正なフィールドです'}, status=400)

    message_type = request.POST.get('message_type', 'text')

    if message_type == 'reaction':
        emoji = request.POST.get('emoji', '')
        allowed = ['👍', '❤️', '😊', '👏', '🎉']
        if emoji not in allowed:
            return JsonResponse({'ok': False, 'error': '不正な絵文字です'}, status=400)
        existing = ReportMessage.objects.filter(
            report=report, admin_user=request.user, field_target=field_target,
            message_type='reaction', emoji=emoji, parent__isnull=True
        ).first()
        if existing:
            existing.delete()
            return JsonResponse({'ok': True, 'action': 'deleted'})
        msg = ReportMessage.objects.create(
            report=report, admin_user=request.user, sender=request.user,
            sender_role='admin', field_target=field_target,
            message_type='reaction', emoji=emoji, is_read=False
        )
        return JsonResponse({'ok': True, 'action': 'created', 'message_id': msg.pk})
    elif message_type == 'stamp':
        stamp_id = request.POST.get('stamp_id')
        try:
            stamp = CustomStamp.objects.get(pk=stamp_id, owner=request.user)
        except CustomStamp.DoesNotExist:
            return JsonResponse({'ok': False, 'error': 'スタンプが見つかりません'}, status=400)
        msg = ReportMessage.objects.create(
            report=report, admin_user=request.user, sender=request.user,
            sender_role='admin', field_target=field_target,
            message_type='stamp', stamp=stamp, is_read=False
        )
        return JsonResponse({
            'ok': True,
            'action': 'created',
            'message_id': msg.pk,
            'message_type': 'stamp',
            'stamp_image': stamp.image_data,
            'stamp_name': stamp.name,
            'sender_name': f"{request.user.last_name} {request.user.first_name}",
            'created_at': msg.created_at.strftime('%m/%d %H:%M'),
        })
    else:
        body = request.POST.get('body', '').strip()
        if not body:
            return JsonResponse({'ok': False, 'error': 'メッセージが空です'}, status=400)
        msg = ReportMessage.objects.create(
            report=report, admin_user=request.user, sender=request.user,
            sender_role='admin', field_target=field_target,
            message_type='text', body=body, is_read=False
        )
        return JsonResponse({
            'ok': True,
            'action': 'created',
            'message_id': msg.pk,
            'body': msg.body,
            'sender_name': f"{request.user.last_name} {request.user.first_name}",
            'created_at': msg.created_at.strftime('%m/%d %H:%M'),
        })


@login_required
@require_POST
def report_message_reply(request, message_pk):
    """従業員が管理者のメッセージへ返信する"""
    parent = get_object_or_404(ReportMessage, pk=message_pk)
    user = request.user
    full_name = f"{user.last_name} {user.first_name}".strip()
    report = parent.report

    is_owner = (
        (report.submitted_by is not None and report.submitted_by == user) or
        (report.submitted_by is None and report.person_in_charge == full_name)
    )
    if not is_owner:
        return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)
    if parent.parent_id is not None:
        return JsonResponse({'ok': False, 'error': '返信の返信はできません'}, status=400)

    body = request.POST.get('body', '').strip()
    if not body:
        return JsonResponse({'ok': False, 'error': 'メッセージが空です'}, status=400)

    msg = ReportMessage.objects.create(
        report=report, admin_user=parent.admin_user, sender=user,
        sender_role='employee', field_target=parent.field_target,
        message_type='text', body=body, parent=parent, is_read=False
    )
    return JsonResponse({
        'ok': True,
        'message_id': msg.pk,
        'body': msg.body,
        'sender_name': full_name,
        'created_at': msg.created_at.strftime('%m/%d %H:%M'),
    })


@login_required
@require_POST
def report_messages_mark_read(request, report_pk):
    """従業員が自分の日計表への管理者メッセージを既読にする"""
    report = get_object_or_404(DailyReport, pk=report_pk)
    user = request.user
    full_name = f"{user.last_name} {user.first_name}".strip()
    is_owner = (
        (report.submitted_by is not None and report.submitted_by == user) or
        (report.submitted_by is None and report.person_in_charge == full_name)
    )
    if not is_owner:
        return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)
    count = ReportMessage.objects.filter(
        report=report, sender_role='admin', is_read=False
    ).update(is_read=True)
    return JsonResponse({'ok': True, 'count': count})


@login_required
@require_POST
def messages_mark_all_read(request):
    """ダッシュボードの通知バナーを閉じたときに全未読を既読にする"""
    user = request.user
    try:
        is_admin = user.menu_permission.can_view_daily_report_list
    except Exception:
        is_admin = False
    if is_admin:
        ReportMessage.objects.filter(
            admin_user=user, sender_role='employee', is_read=False
        ).update(is_read=True)
    else:
        full_name = f"{user.last_name} {user.first_name}".strip()
        ReportMessage.objects.filter(
            Q(report__submitted_by=user) |
            Q(report__submitted_by__isnull=True, report__person_in_charge=full_name),
            sender_role='admin', is_read=False
        ).update(is_read=True)
    return JsonResponse({'ok': True})


# ===== カスタムスタンプ管理 =====

@login_required
def stamp_manage(request):
    """スタンプ管理ページ（管理者のみ自分のスタンプを管理）"""
    try:
        if not request.user.menu_permission.can_view_daily_report_list:
            return redirect('dashboard')
    except Exception:
        return redirect('dashboard')
    stamps = CustomStamp.objects.filter(owner=request.user)
    return render(request, 'stamp_manage.html', {'stamps': stamps})


@login_required
@require_POST
def stamp_upload(request):
    """スタンプ画像をアップロード（base64でDB保存）"""
    try:
        if not request.user.menu_permission.can_view_daily_report_list:
            return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)
    except Exception:
        return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)

    name = request.POST.get('name', '').strip()
    if not name:
        return JsonResponse({'ok': False, 'error': 'スタンプ名を入力してください'}, status=400)
    if len(name) > 50:
        return JsonResponse({'ok': False, 'error': 'スタンプ名は50文字以内にしてください'}, status=400)

    img_file = request.FILES.get('image')
    if not img_file:
        return JsonResponse({'ok': False, 'error': '画像ファイルを選択してください'}, status=400)

    allowed_types = ('image/png', 'image/jpeg', 'image/gif', 'image/webp')
    if img_file.content_type not in allowed_types:
        return JsonResponse({'ok': False, 'error': 'PNG/JPEG/GIF/WebP形式のみ対応しています'}, status=400)

    if img_file.size > 300 * 1024:
        return JsonResponse({'ok': False, 'error': 'ファイルサイズは300KB以内にしてください'}, status=400)

    if CustomStamp.objects.filter(owner=request.user).count() >= 30:
        return JsonResponse({'ok': False, 'error': 'スタンプは最大30個まで登録できます'}, status=400)

    raw = img_file.read()
    b64 = base64.b64encode(raw).decode('utf-8')
    data_uri = f"data:{img_file.content_type};base64,{b64}"

    stamp = CustomStamp.objects.create(owner=request.user, name=name, image_data=data_uri)
    return JsonResponse({'ok': True, 'id': stamp.pk, 'name': stamp.name, 'image': stamp.image_data})


@login_required
@require_POST
def stamp_delete(request, stamp_id):
    """スタンプ削除"""
    try:
        if not request.user.menu_permission.can_view_daily_report_list:
            return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)
    except Exception:
        return JsonResponse({'ok': False, 'error': '権限がありません'}, status=403)

    stamp = get_object_or_404(CustomStamp, pk=stamp_id, owner=request.user)
    stamp.delete()
    return JsonResponse({'ok': True})


@login_required
def stamp_list_api(request):
    """ログインユーザーのスタンプ一覧をJSONで返す"""
    try:
        if not request.user.menu_permission.can_view_daily_report_list:
            return JsonResponse({'ok': False, 'stamps': []})
    except Exception:
        return JsonResponse({'ok': False, 'stamps': []})

    stamps = list(CustomStamp.objects.filter(owner=request.user).values('id', 'name', 'image_data'))
    return JsonResponse({'ok': True, 'stamps': stamps})


# ============ 食数予測（直近営業日の需要を店舗別に予測・仕込みの目安） ============
# 計算は sales/meal_forecast.py（店は名前で数える・完売補正・直近の水準×曜日の癖）。

FORECAST_DAYS_AHEAD = 3      # 先の営業日を何日分予測するか
FORECAST_ACTIVE_DAYS = 56    # 直近この日数に稼働している店だけ対象（撤退店を除外）
FORECAST_HISTORY_DAYS = 400  # 予測・答え合わせ・月内のクセに使う遡り日数
FORECAST_WEEKDAY_JA = ["月", "火", "水", "木", "金", "土", "日"]


# --- 昼の雨（Open-Meteo・時間別予報）× 販売形式 -------------------------------
# 実データ校正（2025-09〜2026-10）：昼11〜13時の雨量で外の売場（テーブル・行商・車）は減り、
# 室内は減らない。一律に減らすと室内が完売するので、販売形式ごとの目安を出す（係数は sales/weather.py）。


def _sort_vals(l):
    """画面の列の並べ替えに使う生の値（表示用の加工なし・無い値は空）。"""
    plans, draft = l["plans"] or {}, l["draft"] or {}

    def blank(v):
        return "" if v is None else v
    return {
        "pred": l["pred"], "base": l["base"], "recent": l["recent"], "wd": l["weekday_pct"],
        "trend": blank(l["trend_pct"]), "soldout": l["sold_out_pct"], "rem": l["avg_rem"],
        "rain": l["rain_store_pct"] if l["rain_store_note"] else "",
        **{k: (plans.get(k) or {}).get("qty", "") for k in ("up", "keep", "waste")},
        **{k: blank(draft.get(k)) for k in ("draft", "diff", "buffer", "mid")},
    }


def _prev_lunch_level(td, today, area, weather, rows):
    """予測する日の前の営業日の昼の雨。今日以降は予報、過去はその店の日計表の天気。分からなければ None。"""
    d = td - timedelta(days=1)
    while not is_business_day(d):
        d -= timedelta(days=1)
    if d >= today:
        wx = weather.get(area, {}).get(d.isoformat())
        return wx["level"] if wx else None
    return next((r["level"] for r in reversed(rows) if r["date"] == d), None)


def _fetch_lunch_weather(today):
    """{地点: {日付: 昼の予報}}。取れなかった地点は入らない（＝補正なしで安全側に倒す）。日次でキャッシュ。"""
    from django.core.cache import cache
    from sales.weather import fetch_all_areas

    cache_key = "meal_forecast_lunch_weather_v3_%s" % today.isoformat()
    cached = cache.get(cache_key)
    if cached is not None:
        return cached
    result = fetch_all_areas()
    cache.set(cache_key, result, 3 * 3600)
    return result


def _latest_comments(names, today):
    """店ごとに、今日までで一番新しい日計表の「明日の食数設定」。(日付, 本文, 数字 or None)"""
    import re
    latest = {}
    for d, name, text in (DailyReport.objects
                          .filter(date__lte=today, date__gte=today - timedelta(days=7), location__in=names)
                          .exclude(food_count_setting="")
                          .order_by("date")
                          .values_list("date", "location", "food_count_setting")):
        body = (text or "").strip()
        nums = re.findall(r"\d{2,3}", body.translate(str.maketrans("０１２３４５６７８９", "0123456789")))
        latest[name.strip()] = (d, body, int(nums[0]) if len(nums) == 1 else None)
    return latest


def _plan_comment(plan):
    """現場が日計表に書いた「明日以降の食数」を、現場のひと言の列の形にする。"""
    if plan is None:
        return None
    memo = (plan.report.food_count_setting or "").strip() if plan.report_id else ""
    return {"date": plan.written_on, "text": memo, "num": plan.qty_label or None,
            "kept": plan.kept, "rain_num": plan.rain_label or None}


PLAN_NAMES = {"up": "売上UP", "keep": "現状維持", "waste": "廃棄率重視"}


def _draft_near(draft, plans):
    """下書き（持参数）が3パターンのどこに近いか。持参数どうしなので余裕分は引かない。"""
    vals = {k: v["qty"] for k, v in plans.items() if v}
    if not vals:
        return None
    if draft > max(vals.values()):
        return f"{PLAN_NAMES['up']}より多"
    if draft < min(vals.values()):
        return f"{PLAN_NAMES['waste']}より少"
    # 同じ差なら現状維持を優先
    order = sorted(vals, key=lambda k: (abs(vals[k] - draft), k != "keep"))
    return f"≒{PLAN_NAMES[order[0]]}"


def _plan_totals(locs):
    """その日の全店の見込み（3パターン＋全店に下書きがあれば下書き）。"""
    with_plans = [l for l in locs if l.get("plans")]
    if not with_plans:
        return None
    out = {}
    keys = ["up", "keep", "waste"]
    if all(l.get("draft") and l["draft"].get("outlook") for l in with_plans):
        keys.append("draft")
    for k in keys:
        items = [l["draft"]["outlook"] if k == "draft" else l["plans"][k] for l in with_plans]
        skipped = sum(1 for x in items if not x)
        items = [x for x in items if x]
        qty = sum(x["qty"] for x in items)
        sold = sum(x["sold"] for x in items)
        profits = [x["profit"] for x in items if x["profit"] is not None]
        out[k] = {"qty": qty, "sold": int(sold + 0.5), "waste_rate": round((qty - sold) / qty * 100, 1) if qty else 0,
                  "profit": int(sum(profits) + 0.5), "profit_partial": len(profits) < len(items),
                  "skipped": skipped}
    return out


DRAFT_FLAG_PCT = 0.15   # 下書きと予測がこれ以上違えば「要確認」
DRAFT_FLAG_MIN = 5      # かつ、これ以上の食数の差
DRAFT_BUFFER_SAMPLES = 20   # いつもの余裕分：直近何回の「完売しなかった日の残数」の中央値
SOLD_OUT_RATE_DAYS = 10     # 参考列「完売率」：直近何回
AVG_REM_SAMPLES = 4         # 参考列「平均残」：同じ曜日の直近何回
SOLD_OUT_STRONG_PCT = 60    # 完売率がこれ以上の店は強調（需要がさらに上の余地）
AVG_REM_HIGH = 6            # 平均残がこれ以上の店は強調


def _draft_comparison(draft, rows, pred):
    """D-2の下書きと予測を比べる。しょうへいの数はいつも需要より少し多い（意図した余裕分）ので、
    店ごとの「いつもの余裕分」（直近20回の、完売しなかった日の残数の中央値）を引いてから比べる。"""
    if draft is None:
        return None
    recent = [r["rem"] for r in rows if not r["sold_out"]][-DRAFT_BUFFER_SAMPLES:]
    buffer = sorted(recent)[len(recent) // 2] if recent else 0
    compare = draft - buffer
    diff = compare - pred
    flag = None
    if pred > 0 and abs(diff) >= DRAFT_FLAG_MIN and abs(diff) / pred >= DRAFT_FLAG_PCT:
        flag = "多い" if diff > 0 else "少ない"
    return {
        "draft": draft, "buffer": buffer, "diff": int(round(diff)),
        "flag": flag, "mid": int((pred + compare) / 2 + buffer + 0.5),
    }


def _meal_forecast(today, days_ahead=FORECAST_DAYS_AHEAD):
    """直近の営業日ぶんの需要を店舗別に予測。直近28日の答え合わせの誤差も同梱。"""
    from sales.meal_forecast import (AFTER_RAIN_FACTOR, BRIDGE_FACTOR, after_rain_factor, PLAN_MIN_SAMPLES, PLAN_SAMPLE_DAYS, THIRD_LABELS, backtest,
                                     bridge_days, demand_ratios, load_history, month_third, outlook, plan_quantities,
                                     predict, rain_multiplier, store_accuracy, store_plan_basis, third_effect)
    from sales.weather import (DEFAULT_AREA, RAIN_FACTORS, WEATHER_AREAS, WIND_FACTORS, WIND_STRONG, rain_factor,
                               wind_factor)

    # 予測から外した日は計算に使わないが、「同じ曜日の実績」には印付きで出す
    hist_all = load_history(today - timedelta(days=FORECAST_HISTORY_DAYS), today, keep_excluded=True)
    hist = {name: [r for r in rows if not r["excluded"]] for name, rows in hist_all.items()}
    active_since = today - timedelta(days=FORECAST_ACTIVE_DAYS)
    active = {name: rows for name, rows in hist.items() if rows and hist_all[name][-1]["date"] >= active_since}

    target_dates = []
    d = today + timedelta(days=1)
    while len(target_dates) < days_ahead:
        if is_business_day(d):   # 土日・祝日・会社の休みは売らないので予測しない
            target_dates.append(d)
        d += timedelta(days=1)
    bridges = bridge_days(target_dates)

    weather = _fetch_lunch_weather(today)            # {地点: {日付: 昼の予報}}（取れない地点は無い）
    # 並びの基本は販売場所No.順（画面で列の見出しを押すと並べ替え）
    loc_no = {name.strip(): no for name, no in SalesLocation.objects.values_list("name", "no")}
    loc_info = {name.strip(): (t, area) for name, t, area in
                SalesLocation.objects.values_list("name", "type", "weather_area")}
    comments = _latest_comments(list(active), today)
    from sales.daily_questions_form import latest_plans
    from sales.models import QuantityDraft, StoreEvent
    plans = {name: latest_plans(name, target_dates) for name in active}
    events = {}
    for e in StoreEvent.objects.filter(target_date__in=target_dates, location__in=list(active)):
        events.setdefault((e.target_date, e.location.strip()), []).append(e.note)
    drafts = {(d, name.strip()): q for d, name, q in
              QuantityDraft.objects.filter(target_date__in=target_dates).values_list("target_date", "location", "quantity")}

    weather_table = [
        {"area": area, "label": label,
         "days": [weather.get(area, {}).get(td.isoformat()) for td in target_dates]}
        for area, (label, _, _) in WEATHER_AREAS.items()
    ]

    # 店ごとの雨の強さ・弱さ（形態の補正に掛ける倍率）。日にちによらないので先に1回だけ計算する
    rain_mult = {name: rain_multiplier(rows, loc_info.get(name, ("", DEFAULT_AREA))[0])
                 for name, rows in active.items()}
    # 店ごとの精度の目安（直近の答え合わせ）。これも日にちによらない
    accuracy = {name: store_accuracy(rows, today) for name, rows in active.items()}

    # 3パターンの持参数の材料（店ごとの需要の散らばり・現状維持の倍率・単価）。失敗しても予測は出す
    plan_basis, plan_error = {}, False
    try:
        since = today - timedelta(days=PLAN_SAMPLE_DAYS)
        ratios = {name: demand_ratios(rows, loc_info.get(name, ("", DEFAULT_AREA))[0], rain_mult[name][0], since)
                  for name, rows in active.items()}
        pooled = [x for xs in ratios.values() for x in xs]
        for name, rows in active.items():
            own = ratios[name]
            thin = len(own) < PLAN_MIN_SAMPLES
            keep_ratio, price = store_plan_basis(rows)
            plan_basis[name] = {"ratios": own + pooled if thin else own, "thin": thin,
                                "keep": keep_ratio, "price": price}
    except Exception:
        logger.exception("3パターンの持参数の材料を作れませんでした")
        plan_error = True

    forecast_days = []
    for n_day, td in enumerate(target_dates):
        wd = td.weekday()
        third = month_third(td)
        locs = []
        for name, rows in active.items():
            p = predict(rows, wd)
            if not p:
                continue
            sales_type, area = loc_info.get(name, ("", DEFAULT_AREA))
            wx = weather.get(area, {}).get(td.isoformat())
            level = wx["level"] if wx else None
            mult = rain_mult[name][0]
            rain_f = rain_factor(level, sales_type) * (mult if level else 1.0)
            wind_f = wind_factor(wx.get("wind") if wx else None, sales_type)
            bridge_f = BRIDGE_FACTOR if td in bridges else 1.0
            after_f = after_rain_factor(level, _prev_lunch_level(td, today, area, weather, hist_all.get(name, [])),
                                        sales_type)
            factor = rain_f * wind_f * bridge_f * after_f
            same = [r for r in rows if r["wd"] == wd]
            recent10 = rows[-SOLD_OUT_RATE_DAYS:]
            eff = third_effect(rows, third)
            draft_info = _draft_comparison(drafts.get((td, name)), rows, p["pred"] * factor)
            plans, thin = None, False
            if not plan_error and plan_basis.get(name, {}).get("ratios"):
                b = plan_basis[name]
                plans, thin = plan_quantities(p["pred"] * factor, b["ratios"], b["keep"], b["price"]), b["thin"]
                for v in plans.values():
                    if v:
                        v["diff"] = v["qty"] - int(p["pred"] * factor + 0.5)
                if draft_info:
                    draft_info["near"] = _draft_near(draft_info["draft"], plans)
                    draft_info["outlook"] = outlook(draft_info["draft"], [p["pred"] * factor * r for r in b["ratios"]], b["price"])
            comment = comments.get(name) if n_day == 0 else None
            # 「10個程増やして」のような増減の数を、合計の数と取り違えて強調しない
            # （「明日は45で」のように大きく減らす合計は強調したいので、増減の言葉があるときだけ）
            num = comment[2] if comment else None
            if num is not None and num < p["pred"] * 0.5 and any(
                    w in comment[1] for w in ("増", "減", "追加", "足し", "プラス", "マイナス", "＋", "+")):
                num = None
            locs.append({
                "name": name, "no": loc_no.get(name), "type": sales_type, "area": WEATHER_AREAS.get(area, WEATHER_AREAS[DEFAULT_AREA])[0],
                "base": int(p["pred"] + 0.5),                 # 雨・強風・飛び石の補正がない場合
                "pred": int(p["pred"] * factor + 0.5),        # 補正込み（これを見る）
                "rain": level, "rain_pct": int(round((rain_f - 1) * 100)),
                "wind_pct": int(round((wind_f - 1) * 100)), "bridge_pct": int(round((bridge_f - 1) * 100)),
                "after_rain_pct": int(round((after_f - 1) * 100)),
                "adj_pct": int(round((factor - 1) * 100)),   # 雨・強風・飛び石をまとめた補正（画面はこの1つだけ）
                # 「雨」の日の補正（形態×店の倍率）。形態の値から3%以上ずれた店だけ、店名の欄に出す
                "rain_store_pct": int(round((rain_factor("雨", sales_type) * mult - 1) * 100)),
                "rain_store_note": abs(mult - 1) >= 0.03,
                "recent": int(p["recent"] + 0.5),
                "weekday_pct": int(round((p["weekday_idx"] - 1) * 100)),
                "trend_pct": None if p["trend"] is None else int(round(p["trend"] * 100)),
                "third_pct": None if eff is None else int(round(eff * 100)),
                "third_label": THIRD_LABELS[third],
                "last3": [{"date": r["date"], "sold": r["sold"], "sold_out": r["sold_out"], "lost": r.get("lost"),
                           "excluded": r["excluded"]}
                          for r in [r for r in hist_all[name] if r["wd"] == wd][-3:]][::-1],
                "avg_rem": round(sum(r["rem"] for r in same[-AVG_REM_SAMPLES:]) / len(same[-AVG_REM_SAMPLES:]), 1) if same else 0,
                "sold_out_pct": int(round(sum(r["sold_out"] for r in recent10) / len(recent10) * 100)),
                "comment": _plan_comment(plans.get(name, {}).get(td)) or (
                    None if not comment else {"date": comment[0], "text": comment[1], "num": num}),
                "events": events.get((td, name), []),
                "draft": draft_info,
                "plans": plans, "thin": thin, "accuracy": accuracy[name],
            })
        locs.sort(key=lambda x: (x["no"] is None, x["no"] or 0, x["name"]))
        for l in locs:
            l["sort_vals"] = _sort_vals(l)
        rainy = any(l["rain_pct"] for l in locs)
        bridge = td in bridges
        with_draft = [l for l in locs if l["draft"]]
        forecast_days.append({
            "date": td, "weekday": FORECAST_WEEKDAY_JA[wd], "locs": locs,
            # 祝日を飛ばすので「1つ目＝あす」とは限らない。日数で呼び方を決める
            "when": {1: "あす", 2: "あさって"}.get((td - today).days, f"{(td - today).days}日後"),
            "total": sum(l["pred"] for l in locs), "base_total": sum(l["base"] for l in locs),
            "rainy": rainy, "windy": any(l["wind_pct"] for l in locs), "bridge": bridge,
            "bridge_pct": int(round((BRIDGE_FACTOR - 1) * 100)),
            "after_rain": any(l["after_rain_pct"] for l in locs),
            "after_rain_pct": int(round((AFTER_RAIN_FACTOR - 1) * 100)),
            "adjusted": rainy or bridge or any(l["wind_pct"] or l["after_rain_pct"] for l in locs), "third_label": THIRD_LABELS[third], "show_comments": True,
            "has_draft": bool(with_draft),
            "draft_total": sum(l["draft"]["draft"] for l in with_draft),
            "draft_flags": sum(1 for l in with_draft if l["draft"]["flag"]),
            "plan_totals": _plan_totals(locs), "plan_error": plan_error,
        })
    return {"days": forecast_days, "backtest": backtest(active, today),
            "weather_table": weather_table, "weather_dates": target_dates,
            "rain_factors": RAIN_FACTORS, "wind_strong": WIND_STRONG,
            "wind_factor": WIND_FACTORS.get("テーブル", 1.0)}


def _num(x):
    """0.90→「0.9」・6.0→「6」。ヘルプの係数を定数のまま見せる。"""
    return f"{x:.2f}".rstrip("0").rstrip(".")


def _forecast_method():
    """？ヘルプ「計算方法」に出す数字。画面の説明が計算とずれないよう、すべて定数から作る。"""
    from django.conf import settings

    import sales.meal_forecast as mf
    import sales.weather as wx

    def by_factor(table):
        # 同じ係数の形態はまとめて「テーブル・行商」のように出す
        groups = {}
        for sales_type, f in table.items():
            groups.setdefault(f, []).append(sales_type)
        return [{"types": "・".join(types), "factor": f} for f, types in groups.items()]

    levels = [lv for _, lv in sorted(wx.RAIN_LEVELS)]
    rain_types = {}
    for lv in levels:
        for sales_type, f in wx.RAIN_FACTORS[lv].items():
            rain_types.setdefault(sales_type, []).append(_num(f))
    rain_rows = by_factor({t: "／".join(f"{lv}×{f}" for lv, f in zip(levels, fs)) for t, fs in rain_types.items()})
    excluded = list(getattr(settings, "MENU_HISTORY_EXCLUDED_LOCATIONS", [])) + ["配達"]
    return {
        "recent_days": mf.RECENT_DAYS, "recent_long_days": mf.RECENT_LONG_DAYS,
        "recent_short_share": _num(1 - mf.RECENT_LONG_SHARE), "recent_long_share": _num(mf.RECENT_LONG_SHARE),
        "weekday_samples": mf.WEEKDAY_SAMPLES, "level_days": mf.LEVEL_DAYS, "weekday_min": mf.WEEKDAY_MIN,
        "weekday_clip": "〜".join(_num(x) for x in mf.WEEKDAY_CLIP),
        "sold_out_uplift": _num(mf.SOLD_OUT_UPLIFT),
        "rain_levels": "／".join(f"{lv}{_num(mm)}mm〜" for mm, lv in sorted(wx.RAIN_LEVELS)),
        "rain_rows": [{"types": r["types"], "factors": r["factor"]} for r in rain_rows],
        "rain_store_clip": "〜".join(_num(x) for x in mf.RAIN_STORE_CLIP),
        "wind_strong": _num(wx.WIND_STRONG),
        "wind_rows": [{"types": r["types"], "factor": _num(r["factor"])} for r in by_factor(wx.WIND_FACTORS)],
        "bridge_factor": _num(mf.BRIDGE_FACTOR),
        "after_rain_factor": _num(mf.AFTER_RAIN_FACTOR),
        "after_rain_types": "・".join(mf.AFTER_RAIN_TYPES),
        "plan_sample_days": mf.PLAN_SAMPLE_DAYS,
        "plan_up_of10": int(round(mf.PLAN_UP_QUANTILE * 10)),
        "plan_keep_samples": mf.PLAN_KEEP_SAMPLES,
        "plan_waste_pct": _num(mf.PLAN_WASTE_TARGET * 100),
        "plan_min_samples": mf.PLAN_MIN_SAMPLES,
        "cost_rate_pct": _num(mf.COST_RATE * 100),
        "draft_buffer_samples": DRAFT_BUFFER_SAMPLES,
        "draft_flag_pct": _num(DRAFT_FLAG_PCT * 100), "draft_flag_min": DRAFT_FLAG_MIN,
        "trend_days": mf.TREND_DAYS,
        "sold_out_rate_days": SOLD_OUT_RATE_DAYS, "avg_rem_samples": AVG_REM_SAMPLES,
        "sold_out_strong_pct": SOLD_OUT_STRONG_PCT, "avg_rem_high": AVG_REM_HIGH,
        "active_days": FORECAST_ACTIVE_DAYS, "excluded_locations": "・".join(f"「{x}」" for x in excluded),
        "backtest_days": mf.BACKTEST_DAYS,
        "accuracy_marks": [{"mark": m, "limit": limit} for limit, m, _ in mf.ACCURACY_MARKS],
        "accuracy_low": mf.ACCURACY_LOW[0], "accuracy_low_limit": mf.ACCURACY_MARKS[-1][0],
        "accuracy_min_days": mf.ACCURACY_MIN_DAYS,
    }


def _summary_tip(totals):
    """「この日の見込み（全店）」のⓘ。除いた店があるときだけ一言足す。"""
    parts = ["全店の合計。計算はヘルプ"]
    if totals["up"]["profit_partial"]:
        parts.append("粗利*：単価の無い店を除く")
    if totals["keep"]["skipped"]:
        parts.append("現状維持*：—の店を除く")
    return "／".join(parts)


@menu_permission_required('can_view_performance_by_location')
def meal_forecast_view(request):
    """食数予測：直近の営業日ぶんの需要を店舗別に予測（仕込み量の目安・廃棄削減）。"""
    today = timezone.localdate()
    fc = _meal_forecast(today)
    method = _forecast_method()
    for day in fc["days"]:
        day["summary_tip"] = _summary_tip(day["plan_totals"]) if day["plan_totals"] else ""
    plan_tip = (f"売上UP＝10回中{method['plan_up_of10']}回売り切れない数／現状維持＝いつもの持参の倍率／"
                f"廃棄率重視＝廃棄率{method['plan_waste_pct']}%以下")
    accuracy_tip = (f"店の精度＝直近{method['backtest_days']}日のズレ率（小さいほど正確）／"
                    + "・".join(f"{m['mark']}{m['limit']}%以下" for m in method["accuracy_marks"])
                    + f"・{method['accuracy_low']}{method['accuracy_low_limit']}%超")
    return render(request, "meal_forecast.html", {
        "today": today, "fc": fc, "method": method, "plan_tip": plan_tip, "accuracy_tip": accuracy_tip,
        "plan_keys": ["up", "keep", "waste", "draft"], "plan_keys_store": ["up", "keep", "waste"],
        "plan_metrics": [("qty", "持参数"), ("sold", "売れる数"), ("waste_rate", "廃棄率"), ("profit", "粗利")],
    })
