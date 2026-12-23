"""Forms on pages from the cache.

A shared page must not carry anybody's CSRF token, so guests get their pages without one. When they send a
form, the browser itself says where the form comes from, and it does not let a foreign page lie about it.
Go accepts requests by the same rule (net/http.CrossOriginProtection).
"""

from typing import Any

from django.http import HttpRequest
from django.middleware.csrf import CsrfViewMiddleware

from .conf import config


def no_token(request: HttpRequest) -> dict[str, Any]:
    """Context processor: {% csrf_token %} renders nothing on a page that is shared."""
    return {"csrf_token": ""} if getattr(request, "is_guest_page", False) else {}


class GuestCsrf(CsrfViewMiddleware):
    """Replaces Django's CSRF middleware: visitors without a login need no token if the browser vouches for them.

    The session may exist, a comment or the choice of a theme creates one. Whoever is logged in needs the token
    as before, and so does a browser that says nothing.
    """

    def _check_token(self, request: HttpRequest) -> None:
        user = getattr(request, "user", None)
        if config()["ENABLED"] and user is not None and not user.is_authenticated:
            site = request.META.get("HTTP_SEC_FETCH_SITE")
            # Older browsers send only Origin. The caller has already refused a wrong one.
            if site == "same-origin" or (site is None and "HTTP_ORIGIN" in request.META):
                return
        super()._check_token(request)
