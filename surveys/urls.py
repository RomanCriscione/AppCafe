from django.urls import path

from . import views

app_name = "surveys"
urlpatterns = [
    path("enlace/", views.entry, name="entry"),
    path("baja/", views.entry, {"purpose": "unsubscribe"}, name="unsubscribe"),
    path("responder/", views.respond, name="respond"),
    path("gracias/", views.thanks, name="thanks"),
    path("confirmar-baja/", views.confirm_unsubscribe, name="confirm_unsubscribe"),
    path("preferencias/", views.preferences, name="preferences"),
]
