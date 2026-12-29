"""An app that only one of two sites has, as a desktop app brings its own."""

from cast.models import Episode
from django.db.models import CASCADE, CharField, ForeignKey, Model
from wagtail.models import Page, RevisionMixin


class Stop(RevisionMixin, Model):
    text = CharField(max_length=100)
    episode = ForeignKey(Episode, null=True, on_delete=CASCADE)

    def __str__(self) -> str:
        return self.text


class TourPage(Page):
    pass
