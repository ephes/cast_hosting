from typing import Any

from django import template
from wagtail.models import Page

from hosting.guests import invitation
from hosting.models import SiteAccess

register = template.Library()


@register.inclusion_tag("hosting/share_link.html")
def share_link(name: str, link: str) -> dict[str, Any]:
    """A link with the buttons to send and to copy it. ``name`` says which one, for the ears."""
    return {"name": name, "link": link}


@register.simple_tag
def invitation_to(page: Page) -> str:
    """Nothing on a public site."""
    return invitation(page) if SiteAccess.current().private else ""
