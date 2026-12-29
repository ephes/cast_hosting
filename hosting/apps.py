from django.apps import AppConfig


class HostingConfig(AppConfig):
    name = "hosting"

    def ready(self) -> None:
        from . import episodes, footer, threads

        threads.correct_wagtail()
        episodes.simplify_editing()
        footer.keep_out_of_the_navigation()
