from django.conf import settings
from django.contrib.auth.views import LogoutView
from django.urls import include, path

from . import accounts, billing, sandbox, script_views, views, workspace_views
from . import public_site

urlpatterns = [
    path("", public_site.root if settings.PUBLIC_SITE_ENABLED else views.cabinet, name="cabinet"),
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

    urlpatterns += [
        path("chat/connect/", stage_connect.connection, name="stage_connection"),
        path("chat/connect/return/", stage_connect.oauth_return, name="stage_connect_return"),
        path("internal/stage/access/", stage_permissions.access),
        path("internal/stage/access/<uuid:key_id>/", stage_permissions.access),
        path("internal/stage/market/<uuid:key_id>/ozon-fbs/", stage_market_reads.read,
             {"operation": stage_market_reads.OZON_FBS}),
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
    ]
elif settings.CHATGPT_LINK_ENABLED:
    urlpatterns += [path("chat/connect/", views.chatgpt_connection, name="chatgpt_connection")]

if settings.CHATGPT_OAUTH_ENABLED:
    from .telegram import panel
    urlpatterns.append(path("notifications/", panel, name="notifications"))
    from .direct_oauth import metadata_routes, oauth_routes, revoke_cabinet_connection

    urlpatterns += [
        *metadata_routes,
        path("chat/connect/<uuid:family>/revoke/", revoke_cabinet_connection, name="chatgpt_revoke"),
        path("oauth/", include((oauth_routes, "oauth2_provider"))),
    ]

if settings.PUBLIC_SITE_ENABLED:
    urlpatterns += [
        path("about/ask", public_site.ask, name="public_ask"),
        path("about/ask/", public_site.ask),
        path("kk/about/ask", public_site.ask, {"lang": "kk"}, name="public_ask_kk"),
        path("kk/about/ask/", public_site.ask, {"lang": "kk"}),
        path("robots.txt", public_site.robots),
        path("sitemap.xml", public_site.sitemap),
        path("public-site/assets/<str:name>", public_site.asset),
        *[path(p["url"].lstrip("/"), public_site.page, {"key": p["key"]},
               name="public_" + p["key"]) for p in public_site.PAGES],
        *[path(p["url"].lstrip("/"), public_site.page, {"key": p["key"], "lang": "kk"},
               name="public_kk_" + p["key"]) for p in public_site.PAGES_BY_LANGUAGE["kk"].values()],
    ]


if settings.MANAGER_ENABLED:
    from . import manager_privacy, manager_views
    urlpatterns += [
        path("manager/state/", manager_views.state, name="manager_state"),
        path("manager/send/", manager_views.send, name="manager_send"),
        path("manager/adopt/", manager_views.adopt, name="manager_adopt"),
        path("manager/actions/<uuid:action_id>/confirm/", manager_views.confirm_action, name="manager_confirm_action"),
        path("manager/own-state/", manager_views.own_state, name="manager_own_state"),
        path("manager/history/", manager_privacy.history_page, name="manager_history"),
        path("manager/history/export/", manager_privacy.export_history, name="manager_history_export"),
        path("manager/history/delete/", manager_privacy.delete_history, name="manager_history_delete"),
        path("manager/support/", manager_views.support_page, name="manager_support"),
        path("manager/support/send/", manager_views.support_send, name="manager_support_send"),
        path("manager/support/<uuid:ticket_id>/", manager_views.support_status, name="manager_support_status"),
        path("manager/admin/", manager_views.admin_page, name="manager_admin"),
        path("manager/admin/overview/", manager_views.admin_overview),
        path("manager/admin/authorize/", manager_views.admin_authorize),
        path("manager/admin/credential/", manager_views.admin_credential),
        path("manager/admin/config/", manager_views.admin_config),
        path("manager/admin/report/", manager_views.admin_report, name="manager_admin_report"),
        path("manager/admin/customers/", manager_views.admin_customers),
        path("manager/admin/customers/<int:owner_id>/quota/", manager_views.admin_customer_quota),
        path("manager/admin/tickets/<uuid:ticket_id>/", manager_views.admin_ticket),
        path("manager/admin/customers/<int:owner_id>/support-role/", manager_views.admin_customer_support_role,
             name="manager_admin_customer_support_role"),
        path("manager/operator/support/", manager_views.operator_support, name="manager_operator_support"),
        path("manager/operator/support/<uuid:ticket_id>/", manager_views.operator_ticket, name="manager_operator_ticket"),
    ]
