from django.apps import AppConfig


class HostingConfig(AppConfig):
    name = "hosting"

    def ready(self) -> None:
        from . import episodes, threads

        threads.correct_wagtail()
        episodes.simplify_editing()
