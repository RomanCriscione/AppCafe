# core/urls.py
from django.urls import path
from core import app_links, views as core_views

urlpatterns = [
    path("", core_views.home, name="home"),
    path("about/", core_views.about_view, name="about"),
    path("contact/", core_views.contact_view, name="contact"),
    path("descargas/", core_views.descargas_view, name="descargas"),
    path("privacidad/",core_views.privacy_policy_view,name="privacy_policy",),
    path("terminos/", core_views.terms_view, name="terms"),
    path("eliminar-cuenta/",core_views.delete_account_request_view,name="delete_account_request",),

    # Links que abren la app
    path("c/<int:cafe_id>/", app_links.cafe_link, name="cafe_link"),
    path(".well-known/assetlinks.json", app_links.android_links),
    path(".well-known/apple-app-site-association", app_links.apple_links),

    # SEO
    path("sitemap.xml", core_views.sitemap_xml, name="django_sitemap"),
]

