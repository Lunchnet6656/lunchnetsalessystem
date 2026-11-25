"""lunchnetsale URL Configuration

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/4.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""
# lunchnetsale/urls.py
from django.contrib import admin
from django.urls import path, include
from . import views
from . import daily_questions_views
from django.contrib.auth import views as auth_views
from .views import locked_out_view,my_page,submit_shift,edit_shift
from sales import qr_views as sales_qr_views
from sales import api_views as sales_api_views
from sales import price_admin_views
from sales import menu_list_views
from sales import item_quantity_edit_views
from sales import direct_return_views
from sales import user_admin_views
from stamps import views as stamp_views

urlpatterns = [
    # スタンプ用LIFFのエンドポイント（ルート）。LINEが ?liff.state=/stamp/<token>/ で
    # 実パスを渡すので、本来のスタンプURLへ振り直す。liff.state無しの通常アクセスは404（従来どおり）。
    path('', stamp_views.liff_entry, name='liff_entry'),
    path('secure-admin/', admin.site.urls),
    path('shifts/', include('shifts.urls')),
    path('orders/', include('orders.urls')),
    path('fees/', include('fees.urls')),
    path('quest/', include('quest.urls')),
    path('attendance/', include('attendance.urls')),
    path('reserve/', include('reservations.urls')),
    path('stamp/', include('stamps.urls')),
    path('login/', views.login_view, name='login'),
    path('logout/', auth_views.LogoutView.as_view(), name='logout'),
    path('dashboard/', views.dashboard_view, name='dashboard'),
    # 価格・メニュー（本部の担当者用）
    path('prices/', price_admin_views.price_table_list, name='price_table_list'),
    path('prices/new/', price_admin_views.price_table_new, name='price_table_new'),
    path('prices/<int:pk>/edit/', price_admin_views.price_table_edit, name='price_table_edit'),
    path('prices/confirm/', price_admin_views.price_table_confirm, name='price_table_confirm'),
    path('prices/register/', price_admin_views.price_table_register, name='price_table_register'),
    path('prices/<int:pk>/cancel/', price_admin_views.price_table_cancel, name='price_table_cancel'),
    path('prices/customers/', price_admin_views.customer_price_list, name='customer_price_list'),
    path('prices/customers/<int:customer_pk>/new/', price_admin_views.customer_price_new, name='customer_price_new'),
    path('prices/customers/<int:customer_pk>/confirm/', price_admin_views.customer_price_confirm, name='customer_price_confirm'),
    path('prices/customers/<int:customer_pk>/register/', price_admin_views.customer_price_register, name='customer_price_register'),
    path('prices/customers/table/<int:pk>/edit/', price_admin_views.customer_price_edit, name='customer_price_edit'),
    path('prices/customers/table/<int:pk>/cancel/', price_admin_views.customer_price_cancel, name='customer_price_cancel'),
    path('prices/ranks/', price_admin_views.price_rank_list, name='price_rank_list'),
    path('prices/patterns/', price_admin_views.price_pattern_list, name='price_pattern_list'),
    path('discounts/', price_admin_views.discount_item_list, name='discount_item_list'),
    path('discounts/add/', price_admin_views.discount_add, name='discount_add'),
    path('discounts/<int:pk>/change/', price_admin_views.discount_change, name='discount_change'),
    path('discounts/<int:pk>/end/', price_admin_views.discount_end, name='discount_end'),
    path('discounts/<int:pk>/cancel-plan/', price_admin_views.discount_cancel_plan, name='discount_cancel_plan'),
    path('discounts/<int:pk>/move/<str:step>/', price_admin_views.discount_move, name='discount_move'),
    path('discounts/apply/', price_admin_views.discount_apply, name='discount_apply'),
    path('menus/list/', menu_list_views.staff_menu_list, name='staff_menu_list'),
    path('menus/week/', price_admin_views.menu_week_list, name='menu_week_list'),
    path('menus/dictionary/', price_admin_views.menu_dictionary, name='menu_dictionary'),
    path('menus/rules/', price_admin_views.menu_rules, name='menu_rules'),
    path('menus/week/<str:week>/', price_admin_views.menu_week_detail, name='menu_week_detail'),
    path('upload/', views.upload_view, name='upload'),
    path('api/item-quantity/', sales_api_views.api_item_quantity, name='api_item_quantity'),
    path('api/menu/', sales_api_views.api_menu, name='api_menu'),
    path('api/menu-history.csv', sales_api_views.api_menu_history, name='api_menu_history'),
    path('api/draft-quantity/', sales_api_views.api_draft_quantity, name='api_draft_quantity'),
    path('register/', user_admin_views.register, name='register'),
    path('locked_out/', views.locked_out_view, name='locked_out'),

    path('mypage/', my_page, name='mypage'),
    path('submit-shift/', submit_shift, name='submit_shift'),
    path('edit_shift/', edit_shift, name='edit_shift'),
    path('shift_settings/', views.shift_settings, name='shift_settings'),
    path('shift_request_list/', views.shift_request_list, name='shift_request_list'),
    path('shift_request_list/<int:pk>/', views.shift_request_detail, name='shift_request_detail'),
    path('export_shift_request', views.export_shift_request, name='export_shift_request'),

    path('users/', user_admin_views.user_list, name='user_list'),
    path('user/edit/<int:user_id>/', user_admin_views.user_edit, name='user_edit'),
    path('user/<int:user_id>/password/', user_admin_views.user_password, name='user_password'),
    path('user/<int:user_id>/deactivate/', user_admin_views.user_deactivate, name='user_deactivate'),
    path('user/<int:user_id>/activate/', user_admin_views.user_activate, name='user_activate'),
    path('user/<int:user_id>/unlock/', user_admin_views.user_unlock, name='user_unlock'),
    path('user/toggle_direct_return/<int:user_id>/', user_admin_views.toggle_direct_return, name='toggle_direct_return'),

    path('others_item_list/', views.others_list_view, name='others_item_list'),
    path('direct_return_attendance/', direct_return_views.attendance, name='direct_return_attendance'),
    path('direct_return_attendance/staff/<int:user_id>/', direct_return_views.staff_detail, name='direct_return_staff'),
    path('direct_return_attendance/staff/<int:user_id>/extra/new/', direct_return_views.extra_new, name='direct_return_extra_new'),
    path('direct_return_attendance/extra/<int:pk>/delete/', direct_return_views.extra_delete, name='direct_return_extra_delete'),
    path('direct_return_attendance/work_times/', direct_return_views.work_time_list, name='direct_return_work_times'),
    path('direct_return_attendance/work_times/<int:location_id>/', direct_return_views.work_time_form, name='direct_return_work_time'),
    path('direct_return_attendance/work_times/delete/<int:pk>/', direct_return_views.work_time_delete, name='direct_return_work_time_delete'),

    path('daily_report/', views.daily_report_view, name='daily_report'), #日計表のURL
    path('submission_complete/', views.submission_complete_view, name='submission_complete'),  # 完了ページのURL

    path('daily_report_list/', views.daily_report_list, name='daily_report_list'),
    path('daily_report_list/review/<str:date>/', views.daily_report_review_save, name='daily_report_review_save'),  # その日の振り返り（日付の詳細より上）
    path('daily_report_list/<str:date>/', views.daily_report_detail, name='daily_report_detail'),  # 日付をキーにした詳細ページ
    path('daily_report_list/<int:pk>/edit/', views.daily_report_edit, name='daily_report_edit'),
    path('daily_report_list/<int:pk>/delete/', views.daily_report_delete, name='daily_report_delete'),

    path('daily_report_detail_rol/', views.daily_report_detail_rol, name='daily_report_detail_rol'), #一般用日計表送信確認
    path('daily_report_detail_rol/<int:pk>/edit/', views.daily_report_edit_rol, name='daily_report_edit_rol'),#一般用日計表明細確認

    path('products/', views.product_list_view, name='product_list'),
    path('products/<str:week>/', views.product_detail_view, name='product_detail'),
    path('products/delete/<str:week>/', views.delete_product_view, name='delete_product'),

    path('location_list', views.location_list_view, name='location_list'),
    path('location_list/routes/', views.location_routes_view, name='location_routes'),
    path('location_list/qr_pdf/', views.location_qr_pdf_view, name='location_qr_pdf'),

    path('item_quantity_list/', views.item_quantity_list_view, name='item_quantity_list'),
    path('item_quantity_list/<str:date>/', views.item_quantity_detail_view, name='item_quantity_detail'),
    path('item_quantity_list/<str:date>/edit/', item_quantity_edit_views.item_quantity_edit, name='item_quantity_edit'),
    path('item_quantity_list/<str:date>/edit/save/', item_quantity_edit_views.item_quantity_edit_save, name='item_quantity_edit_save'),
    path('item_quantity_list/<str:date>/edit/checks/', item_quantity_edit_views.item_quantity_checks, name='item_quantity_checks'),
    path('item_quantity_list/<str:date>/edit/adjust/', item_quantity_edit_views.item_quantity_adjust, name='item_quantity_adjust'),
    path('item_quantity_list/<str:date>/print/', item_quantity_edit_views.item_quantity_print, name='item_quantity_print'),
    path('item_quantity_list/<str:date>/print.png', item_quantity_edit_views.item_quantity_print_png, name='item_quantity_print_png'),

    path('performance_data/', views.performance_data_view, name='performance_data'),
    path('performance_data/<int:year>/<int:month>/<int:day>/', views.menu_sales_performance_view, name='menu_sales_performance'),

    path('performance_by_location/', views.performance_by_location_view, name='performance_by_location'),
    path('performance_by_location_rol/', views.performance_by_location_view_rol, name='performance_by_location_rol'),
    path('download_csv/', views.download_csv, name='download_csv'),
    path('download_csv_allreport/', views.download_csv_allreport, name='download_csv_allreport'),
    path('location/<int:location_id>/performance/<int:search_year>/<int:search_month>/', views.performance_by_location_calender_view, name='performance_by_location_calender'),

    path('menu-history/', views.menu_history_view, name='menu_history'),
    path('menu-ranking/', views.menu_ranking_view, name='menu_ranking'),
    path('location-ranking/', views.location_ranking_view, name='location_ranking'),
    path('meal-forecast/', views.meal_forecast_view, name='meal_forecast'),
    path('daily-report-questions/', daily_questions_views.daily_report_questions_view, name='daily_report_questions'),
    path('performance-analysis/', views.performance_analysis_view, name='performance_analysis'),
    path('performance-analysis/basis/<str:target>/', views.performance_analysis_basis_save, name='performance_analysis_basis_save'),

    path('update_confirmation/<int:report_id>/', views.update_confirmation, name='update_confirmation'),

    path('api/shin_yokohama_users/', views.get_shin_yokohama_users, name='shin_yokohama_users'),

    # メッセージ/リアクション
    path('report/<int:report_pk>/messages/send/', views.report_message_send, name='report_message_send'),
    path('report/messages/<int:message_pk>/reply/', views.report_message_reply, name='report_message_reply'),
    path('report/<int:report_pk>/messages/mark_read/', views.report_messages_mark_read, name='report_messages_mark_read'),
    path('messages/mark-all-read/', views.messages_mark_all_read, name='messages_mark_all_read'),

    # カスタムスタンプ
    path('stamps/', views.stamp_manage, name='stamp_manage'),
    path('stamps/upload/', views.stamp_upload, name='stamp_upload'),
    path('stamps/<int:stamp_id>/delete/', views.stamp_delete, name='stamp_delete'),
    path('stamps/list/', views.stamp_list_api, name='stamp_list_api'),

    # 出店状況ページ QRコード（売場スタッフ用・本日の上書き）
    # 仕様: .company/engineering/harness/specs/w001-本日の出店状況ページ.md「QR拡張」
    path('q/sold-out/<str:token>/', sales_qr_views.qr_sold_out, name='qr_sold_out'),
    path('q/closed/<str:token>/', sales_qr_views.qr_closed, name='qr_closed'),
]
