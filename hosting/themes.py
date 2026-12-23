import re

from django.template import Origin
from django.template.loaders import app_directories


class Loader(app_directories.Loader):
    """Themes name the login of the account as the author of an episode. Here every account has the same
    login, so they name the author of the podcast instead, which the customer can change."""

    login = re.compile(r"\{\{\s*page\.owner\.username\s*\|\s*title\s*\}\}")

    def get_contents(self, origin: Origin) -> str:
        contents = super().get_contents(origin)
        if origin.template_name.endswith("/post_body.html"):
            contents = self.login.sub("{% firstof blog.author_name blog.title %}", contents)
        return contents
