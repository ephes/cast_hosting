"""Sign the customer in with a link from the management site, without a password.

The management site signs a token that holds for one address, one minute and one
use. The format is described in docs/deployment.md.
"""

import base64
import hashlib
import json
import logging
import time
from contextlib import suppress
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from django.conf import settings
from django.contrib.auth import get_user_model, login
from django.contrib.auth.base_user import AbstractBaseUser
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseForbidden, HttpResponseRedirect
from django.urls import reverse
from django.utils.translation import gettext
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET

logger = logging.getLogger(__name__)

MAX_SECONDS = 60
CLOCK_DIFFERENCE = 30  # between the two servers


def owner() -> AbstractBaseUser | None:
    """The account of the customer: the oldest active superuser, which is the one that setup_instance created."""
    return get_user_model().objects.filter(is_superuser=True, is_active=True).order_by("pk").first()


@never_cache
@require_GET
def pdcst_login(request: HttpRequest) -> HttpResponse:
    if not settings.PDCST_LOGIN_PUBLIC_KEY:
        raise Http404
    editor = owner()
    if editor is None or not _redeem(request.GET.get("token", "")):
        response = HttpResponseForbidden(
            gettext("This link has expired or was already used. Please open the editor again.")
        )
        response.for_strangers = True  # type: ignore[attr-defined] - also on a private site
        return response
    login(request, editor, backend="django.contrib.auth.backends.ModelBackend")
    return HttpResponseRedirect(reverse("wagtailadmin_home"))


def _redeem(token: str) -> bool:
    """Check a token and use it up."""
    payload, _, signature = token.partition(".")
    try:
        key = Ed25519PublicKey.from_public_bytes(settings.PDCST_LOGIN_PUBLIC_KEY)
        key.verify(_decode(signature), payload.encode("ascii"))
        claims = json.loads(_decode(payload))
        audience, expires, token_id = claims["aud"], int(claims["exp"]), str(claims["jti"])
        site_id = claims.get("site_id")
    except InvalidSignature, ValueError, KeyError, TypeError:
        return False
    if settings.PDCST_SITE_ID and site_id != settings.PDCST_SITE_ID:
        logger.warning("A login link for another site at this address was refused.")
        return False
    now = time.time()
    if audience != settings.SITE_URL or not now < expires <= now + MAX_SECONDS + CLOCK_DIFFERENCE:
        return False
    return _use_once(token_id)


def _decode(text: str) -> bytes:
    return base64.b64decode(text + "=" * (-len(text) % 4), altchars=b"-_", validate=True)


def _use_once(token_id: str) -> bool:
    """Creating a file succeeds only once, also with several processes; the file cache cannot do that."""
    directory = Path(settings.DATA_DIR, "used-logins")
    directory.mkdir(exist_ok=True)
    for old in directory.iterdir():
        with suppress(FileNotFoundError):  # another login cleans up as well
            if old.stat().st_mtime < time.time() - 2 * (MAX_SECONDS + CLOCK_DIFFERENCE):
                old.unlink()
    try:
        (directory / hashlib.sha256(token_id.encode()).hexdigest()).touch(exist_ok=False)
    except FileExistsError:
        return False
    return True
