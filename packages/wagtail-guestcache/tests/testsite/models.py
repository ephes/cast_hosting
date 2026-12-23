from django.db import models
from wagtail.models import Page


class TextPage(Page):
    text = models.TextField(blank=True)

    def get_context(self, request, *args, **kwargs):
        from .views import everything

        return {
            **super().get_context(request, *args, **kwargs),
            "remarks": Remark.objects.filter(page_pk=str(self.pk)),
            "everything": everything(request),
        }


class Remark(models.Model):
    """What visitors write below a page."""

    page_pk = models.TextField()
    text = models.TextField()

    def __str__(self) -> str:
        return self.text


class Setting(models.Model):
    """Shown on every page."""

    name = models.TextField(unique=True)

    def __str__(self) -> str:
        return self.name
