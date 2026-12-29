"""Access for programs: with a token of its own a program writes drafts through ``/api/editor/``, and nothing else.

The tokens are Wagtail's (``wagtailcore.APIToken``), which stores only a hash of them. Wagtail's own pages for
them come with its API v3, which the sites do not have, and write names and the first characters into the history
of the CMS, which is part of the site package.
"""

from typing import Any

from django import forms
from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.db.models import F
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from rest_framework.authentication import TokenAuthentication
from rest_framework.exceptions import AuthenticationFailed
from rest_framework.request import Request
from wagtail.admin import messages
from wagtail.admin.auth import permission_required
from wagtail.admin.menu import MenuItem
from wagtail.models import APIToken
from wagtail.users.utils import get_manageable_token_owners, user_can_manage_token

MANAGE = "wagtailcore.add_apitoken"  # one right for the page: who may create an access may also revoke it
ONLY_FOR = "api/editor/"  # the route that Django chose, so the look of the address does not matter
SECONDS_BETWEEN_NOTES = 60  # of the last use: not every request has to write


class ProgramAuthentication(TokenAuthentication):
    """``Authorization: Token <value>``; everywhere but in the editor API the header means nothing."""

    def authenticate(self, request: Request) -> tuple[Any, APIToken] | None:
        if not _is_editor_api(request):
            return None
        try:
            return super().authenticate(request)
        except AuthenticationFailed:
            # One answer for every reason, and nothing in it of what was sent.
            raise AuthenticationFailed(
                {"code": "invalid_token", "detail": "This access is unknown or has been revoked."}
            ) from None

    def authenticate_credentials(self, key: str) -> tuple[Any, APIToken]:
        hashes = APIToken.candidate_key_hashes(key)
        token = APIToken.objects.select_related("user").filter(key_hash__in=hashes, revoked_at=None).first()
        if token is None or not token.user.is_active:
            raise AuthenticationFailed
        now = timezone.now()
        if token.last_used_at is None or (now - token.last_used_at).total_seconds() >= SECONDS_BETWEEN_NOTES:
            APIToken.objects.filter(pk=token.pk).update(last_used_at=now)
        # What django-cast asks for, on top of the rights of the user: no publishing, no deleting, and no change
        # of anything that is public or planned.
        token.scope = "write"
        token.drafts_only = True
        return token.user, token

    def authenticate_header(self, request: Request) -> str | None:
        """Makes 401 of a refusal; elsewhere it stays 403, as without this class."""
        return super().authenticate_header(request) if _is_editor_api(request) else None


def _is_editor_api(request: Request) -> bool:
    match = request.resolver_match
    return match is not None and match.route.startswith(ONLY_FOR)


# IN THE CMS
# ----------------------------------------------------------------------------
class AccessForm(forms.Form):
    name = forms.CharField(
        label=_("Name of the program"), max_length=100, help_text=_("So that you recognise it in this list later.")
    )
    user = forms.ModelChoiceField(
        label=pgettext_lazy("access", "Account"),
        queryset=None,
        empty_label=None,
        help_text=_("The program may do no more than this account."),
    )

    def __init__(self, *args: Any, user: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        accounts = get_manageable_token_owners(user).filter(is_active=True)
        editors = [account.pk for account in accounts if account.has_perm("wagtailadmin.access_admin")]
        if len(editors) > 1:
            self.fields["user"].queryset = get_user_model().objects.filter(pk__in=editors)
            self.fields["user"].initial = user.pk
        else:
            del self.fields["user"]  # nothing to choose


@permission_required(MANAGE)
def programs(request: HttpRequest) -> HttpResponse:
    """The list with the form for one more. The answer to the form is the only page that ever shows the token."""
    form = AccessForm(request.POST or None, user=request.user)
    if request.method == "POST" and form.is_valid():
        name, owner = form.cleaned_data["name"], form.cleaned_data.get("user", request.user)
        _token, value = APIToken.create_token(user=owner, name=name)
        context = {"name": name, "value": value, "site_url": settings.SITE_URL}
        return TemplateResponse(request, "hosting/program_created.html", context)
    tokens = APIToken.objects.filter(user__in=get_manageable_token_owners(request.user)).select_related("user")
    context = {
        "form": form,
        "tokens": tokens.order_by(F("revoked_at").desc(nulls_first=True), "-created", "-pk"),
        "show_accounts": "user" in form.fields,
    }
    return TemplateResponse(request, "hosting/programs.html", context)


@permission_required(MANAGE)
def revoke(request: HttpRequest, pk: int) -> HttpResponse:
    token = get_object_or_404(APIToken.objects.select_related("user"), pk=pk)
    if not user_can_manage_token(request.user, token.user, MANAGE):
        raise PermissionDenied
    if token.revoked_at:
        return redirect("program_access")  # the second tap on the button
    if request.method != "POST":
        return TemplateResponse(request, "hosting/program_revoke.html", {"token": token})
    token.revoke()
    messages.success(request, gettext("“%(name)s” no longer has access to your site.") % {"name": token.name})
    return redirect("program_access")


urlpatterns = [
    path("program-access/", programs, name="program_access"),
    path("program-access/<int:pk>/revoke/", revoke, name="program_access_revoke"),
]


class ProgramsMenuItem(MenuItem):
    def __init__(self) -> None:
        address = reverse("program_access")
        super().__init__(_("Access for programs"), address, name="program-access", icon_name="key", order=650)

    def is_shown(self, request: HttpRequest) -> bool:
        return request.user.has_perm(MANAGE)
