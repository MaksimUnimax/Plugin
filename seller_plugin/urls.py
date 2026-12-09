from django.conf import settings
from django.contrib.auth.views import LogoutView
from django.urls import path

from . import accounts, billing, sandbox, schedule_views, script_views, views, workspace_views

urlpatterns = [
    path("", views.cabinet, name="cabinet"),
    path("login/", views.CabinetLogin.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("register/", accounts.register, name="register"),
    path("register/sent/", accounts.register_done, name="register_done"),
    path("register/confirm/<str:token>/", accounts.activation_link, name="activation_link"),
    path("register/confirm/", accounts.activate, name="activate"),
    path("password/reset/", accounts.RequestPasswordReset.as_view(), name="password_reset"),
    path("password/reset/sent/", accounts.PasswordResetSent.as_view(), name="password_reset_done"),
    path("password/reset/<uidb64>/<token>/", accounts.ConfirmPasswordReset.as_view(), name="password_reset_confirm"),
    path("password/reset/complete/", accounts.PasswordChanged.as_view(), name="password_reset_complete"),
    path("billing/", billing.billing, name="billing"),
    path("sandbox/", sandbox.sandbox, name="sandbox"),
    path("workspace/", workspace_views.files_index, name="workspace"),
    path("workspace/export/", workspace_views.export_files, name="workspace_export"),
    path("workspace/<uuid:file_id>/", workspace_views.file_detail, name="workspace_detail"),
    path("workspace/<uuid:file_id>/download/", workspace_views.file_download, name="workspace_download"),
    path("scripts/", script_views.script_index, name="scripts"),
    path("scripts/<uuid:script_id>/", script_views.script_detail, name="personal_script"),
    path("keys/<uuid:key_id>/refresh/", views.update_key, {"mutation": "refresh"}, name="refresh"),
    path("keys/<uuid:key_id>/replace/", views.update_key, {"mutation": "replace"}, name="replace"),
    path("keys/<uuid:key_id>/chat/<uuid:connection_id>/consent/", views.consent, name="consent"),
    path("chat/access/", views.chat_access_overview),
    path("chat/calculations/", sandbox.chat_calculation),
    path("chat/keys/<uuid:key_id>/access/", views.chat_access),
    path("chat/keys/<uuid:key_id>/write-check/", views.chat_write_check),
]

if settings.EPAY_STAGE_ENABLED:
    urlpatterns += [
        path("billing/checkout/", billing.begin_checkout, name="begin_checkout"),
        path("billing/checkout/<uuid:checkout_id>/", billing.checkout_page, name="checkout"),
    ]

if settings.STAGE_LINK_ENABLED:
    from . import stage_connect, stage_market_reads, stage_permissions

    if settings.STAGE_WB_FINANCE_ENABLED:
        urlpatterns.append(path("internal/stage/market/<uuid:key_id>/wb-finance/", stage_market_reads.read,
                                {"operation": stage_market_reads.WB_FINANCE_REPORT}))

    urlpatterns += [
        path("chat/connect/", stage_connect.connection, name="stage_connection"),
        path("chat/connect/return/", stage_connect.oauth_return, name="stage_connect_return"),
        path("internal/stage/access/", stage_permissions.access),
        path("internal/stage/access/<uuid:key_id>/", stage_permissions.access),
        path("internal/stage/market/<uuid:key_id>/ozon-fbs/", stage_market_reads.read,
             {"operation": stage_market_reads.OZON_FBS}),
        path("internal/stage/market/<uuid:key_id>/ozon-accruals/", stage_market_reads.read,
             {"operation": stage_market_reads.OZON_FINANCE_ACCRUALS}),
        path("internal/stage/market/<uuid:key_id>/ozon-campaigns/", stage_market_reads.read,
             {"operation": stage_market_reads.OZON_CAMPAIGNS}),
        path("internal/stage/market/<uuid:key_id>/wb-campaigns/", stage_market_reads.read,
             {"operation": stage_market_reads.WB_CAMPAIGN_LIST}),
        path("internal/stage/calculations/", sandbox.stage_calculation),
        path("internal/stage/workspace/", workspace_views.stage_files),
        path("internal/stage/scripts/", script_views.stage_scripts),
        path("internal/stage/scripts/<uuid:script_id>/", script_views.stage_script_detail),
        path("internal/stage/scripts/<uuid:script_id>/draft/", script_views.stage_draft, {"action": "save"}),
        path("internal/stage/scripts/<uuid:script_id>/preview/", script_views.stage_draft, {"action": "preview"}),
        path("internal/stage/scripts/<uuid:script_id>/restore/", script_views.stage_draft, {"action": "restore"}),
        path("internal/stage/scripts/<uuid:script_id>/run/", script_views.stage_run_script),
        path("internal/stage/scripts/<uuid:script_id>/activate/", schedule_views.stage_activate),
        path("internal/stage/scripts/<uuid:script_id>/schedule/", schedule_views.stage_runs),
        path("internal/stage/scripts/<uuid:script_id>/schedule/ozon/", schedule_views.stage_ozon_schedule),
        path("internal/stage/scripts/<uuid:script_id>/schedule/ozon/daily/", schedule_views.stage_daily_ozon),
        path("internal/stage/scripts/<uuid:script_id>/schedule/ozon/daily/<uuid:schedule_id>/stop/",
             schedule_views.stage_stop_daily_ozon),
        path("internal/stage/scripts/<uuid:script_id>/schedule/<uuid:run_id>/", schedule_views.stage_run),
        path("internal/stage/scripts/<uuid:script_id>/schedule/<uuid:run_id>/cancel/", schedule_views.stage_cancel),
    ]
