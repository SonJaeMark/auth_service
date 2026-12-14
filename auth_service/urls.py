# auth_service/urls.py
from django.urls import path

from . import views

urlpatterns = [
    path("register", views.register, name="auth-register"),
    path("login", views.login, name="auth-login"),
    path("refresh", views.refresh_token, name="auth-refresh"),
    path("logout", views.logout, name="auth-logout"),
    path("me", views.me, name="auth-me"),
    path("users", views.list_users, name="auth-users"),
    path("users/<str:user_code>/status", views.set_user_status, name="auth-user-status"),
    path("change-password", views.change_password, name="auth-change-password"),
]
