from cast.views import defaults
from django.conf import settings
from django.contrib import admin
from django.urls import include, path, re_path
from wagtail import urls as wagtail_urls
from wagtail.admin import urls as wagtailadmin_urls
from wagtail.documents import urls as wagtaildocs_urls
from wagtail.views import serve

from hosting import views
from hosting.login import pdcst_login
from hosting.private_site import welcome

handler400 = defaults.bad_request
handler403 = defaults.permission_denied
handler404 = defaults.page_not_found
handler500 = defaults.server_error

urlpatterns = [
    # The start page is a Wagtail page; only the Bootstrap 5 theme needs its name.
    path("", serve, {"path": ""}, name="home"),
    path("health/", views.health, name="health"),
    path("pdcst-login/", pdcst_login, name="pdcst-login"),
    # Nobody gives a page such a name, so this takes no address away from a site.
    re_path("^welcome/(?P<key>[A-Za-z0-9]{32})/$", welcome, name="welcome"),
    path("admin/", admin.site.urls),
    path("cms/", include(wagtailadmin_urls)),
    path("documents/", include(wagtaildocs_urls)),
    path("comments/", include("cast.comments.urls")),
]

if settings.MEDIA_STORAGE == "local":
    urlpatterns.append(path("media/<path:path>", views.media, name="media"))

urlpatterns += [
    path("", include("cast.urls", namespace="cast")),
    path("", include(wagtail_urls)),
]
