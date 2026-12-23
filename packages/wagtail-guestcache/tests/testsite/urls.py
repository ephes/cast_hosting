from django.urls import include, path
from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls

from . import views

urlpatterns = [
    path("probe/", views.probe, name="probe"),
    path("slow/", views.slow, name="slow"),
    path("private/", views.probe, name="private"),
    path("send/", views.send, name="send"),
    path("cms/", include(wagtailadmin_urls)),
    path("", include(wagtail_urls)),
]
