from typing import Any

from cast.models import Blog
from cast.models.repository import contexts
from cast.models.theme import get_template_base_dir
from django.db import models
from django.http import HttpRequest
from django.utils.translation import gettext_lazy as _
from wagtail.admin.panels import FieldPanel
from wagtail.fields import RichTextField
from wagtail.models import Page, Site
from wagtail.search import index


class FooterPage(Page):
    """A page such as the legal notice. Once it is published, every page of the site links to it in its footer."""

    # Required, but only for publishing: an empty draft can wait for its text and never goes online by mistake.
    body = RichTextField(
        _("text of the page"),
        help_text=_(
            "Write the text of this page here and publish it. Until then nobody but you can see it, and after "
            "that its link is at the bottom of every page of your site. What a legal notice or a privacy policy has "
            "to say depends on your country and on what your site does; if in doubt, ask somebody who knows the law."
        ),
    )

    content_panels = [*Page.content_panels, FieldPanel("body")]
    search_fields = [*Page.search_fields, index.SearchField("body")]
    parent_page_types = ["cast.HomePage"]
    subpage_types: list[str] = []

    class Meta:
        verbose_name = _("page in the footer")
        verbose_name_plural = _("pages in the footer")

    def __str__(self) -> str:
        return self.title

    def get_context(self, request: HttpRequest, *args: Any, **kwargs: Any) -> dict[str, Any]:
        """With the podcast, whose name and links the themes show at the top of every page."""
        blog = Blog.objects.live().first()
        theme = get_template_base_dir(request, blog.template_base_dir if blog else None)
        return super().get_context(request, *args, **kwargs) | {
            "blog": blog.specific if blog else None,
            "blog_url": blog.get_url(request) if blog else "",
            "root_nav_links": contexts.root_navigation(Site.find_for_request(request), request),
            "template_base_dir": theme,
            "theme_base": f"cast/{theme}/base.html",
        }

    def get_template(self, request: HttpRequest, *args: Any, **kwargs: Any) -> str:
        blog = Blog.objects.live().first()
        theme = get_template_base_dir(request, blog.template_base_dir if blog else None)
        return "hosting/footer_page_plain.html" if theme == "plain" else "hosting/footer_page.html"


class TranscriptJob(models.Model):
    """A job that Voxhelm got. It stays when its audio is deleted, because the limits of a day count it.

    A job whose answer got lost has the ``task_ref`` of its order as ``job_id`` until Voxhelm tells its own.
    """

    job_id = models.CharField(max_length=255, unique=True)
    started_at = models.DateTimeField(db_index=True)
    seconds = models.PositiveIntegerField()

    def __str__(self) -> str:
        return self.job_id
