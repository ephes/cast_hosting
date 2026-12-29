import re

from django.template import Origin
from django.template.loaders import app_directories


class Loader(app_directories.Loader):
    """Two things that the themes cannot know.

    Themes name the login of the account as the author of an episode. Here every account has the same
    login, so they name the author of the podcast instead, which the customer can change.

    Three themes, and the error pages of React, have no footer, where the link to the legal notice belongs."""

    login = re.compile(
        r"""
        \{\{\s* page\.owner\.username\s*\|\s*title \s*\}\}
        | \{%\s* firstof\s+ (?P<owner>page\.owner|author)\.get_full_name\s+
              (?P=owner)\.username (?:\s*\|\s*title)? \s*%\}
        """,
        re.VERBOSE,
    )

    without_footer = {
        f"cast/{name}.html" for name in ("bootstrap5/base", "bootstrap4/base", "plain/base", "react/_error")
    }

    def get_contents(self, origin: Origin) -> str:
        contents = super().get_contents(origin)
        if origin.template_name.startswith("cast/"):
            contents = self.login.sub("{% firstof blog.author_name blog.title %}", contents)
        if origin.template_name in self.without_footer:
            contents = contents.replace("</body>", '{% include "hosting/footer.html" %}</body>')
        return contents
