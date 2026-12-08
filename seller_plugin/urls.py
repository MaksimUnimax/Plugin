from django.contrib.auth.views import LogoutView
from django.urls import path

from . import views

urlpatterns = [
    path("", views.cabinet, name="cabinet"),
    path("login/", views.CabinetLogin.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("keys/<uuid:key_id>/refresh/", views.update_key, {"mutation": "refresh"}, name="refresh"),
    path("keys/<uuid:key_id>/replace/", views.update_key, {"mutation": "replace"}, name="replace"),
    path("keys/<uuid:key_id>/chat/<uuid:connection_id>/consent/", views.consent, name="consent"),
    path("chat/access/", views.chat_access_overview),
    path("chat/keys/<uuid:key_id>/access/", views.chat_access),
    path("chat/keys/<uuid:key_id>/write-check/", views.chat_write_check),
]
