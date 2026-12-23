"""Turn the show notes of a stranger's feed into text blocks of this site."""

from bs4 import BeautifulSoup, Tag
from bs4.element import PreformattedString
from django.utils.html import escape, linebreaks, urlize
from wagtail.whitelist import Whitelister, allow_without_attributes, attribute_rule, check_url

BLOCKS = "blockquote br div h1 h2 h3 h4 h5 h6 hr li ol p pre table ul"
PLAIN = "b blockquote br code em h2 h3 h4 h5 h6 hr i li ol p pre strong sub sup ul"
# Players, forms and code go with their content. A header repeats title and date of the
# episode: that is how django-cast itself writes its feeds.
DROP = (
    "audio button embed footer form head header iframe math nav noscript object script select style svg template "
    "textarea video"
)


def _rename(name: str):
    def rule(tag: Tag) -> None:
        tag.name = name
        tag.attrs = {}

    return rule


def _paragraph_unless_nested(tag: Tag) -> None:
    if tag.find(BLOCKS.split()) or tag.find_parent(["li", "p"]):
        tag.unwrap()
    else:
        _rename("p")(tag)


class _Cleaner(Whitelister):
    """Wagtail's cleaner: every tag without a rule goes, its text stays."""

    element_rules = {
        "[document]": allow_without_attributes,
        "a": attribute_rule({"href": check_url}),
        "div": _paragraph_unless_nested,
        "h1": _rename("h2"),
        **dict.fromkeys(PLAIN.split(), allow_without_attributes),
    }

    def clean_string_node(self, doc, node) -> None:
        if isinstance(node, PreformattedString):  # comments, CDATA, declarations
            node.extract()

    def clean_tag_node(self, doc, tag) -> None:
        if tag.name in DROP.split():
            tag.decompose()
        else:
            super().clean_tag_node(doc, tag)


def clean_html(html: str) -> str:
    """Only text, simple formatting and links, safe to show on a page."""
    if not html.strip():
        return ""
    parsed = BeautifulSoup(html, "html.parser")
    if not parsed.find(BLOCKS.split()):
        # Without any structure the line breaks of the text count.
        html = linebreaks(html if parsed.find(True) else urlize(parsed.get_text(), autoescape=True))
    return _Cleaner().clean(html).strip()


def split_notes(html: str) -> tuple[str, str]:
    """Clean show notes: up to the first paragraph for the list of episodes, and the rest for the page."""
    nodes = BeautifulSoup(clean_html(html), "html.parser").contents
    paragraphs = (number for number, node in enumerate(nodes, 1) if node.name == "p" and node.get_text(strip=True))
    end = next(paragraphs, len(nodes))
    overview, detail = (
        "".join(node.decode(formatter=escape) if isinstance(node, Tag) else escape(node) for node in part).strip()
        for part in (nodes[:end], nodes[end:])
    )
    return overview, detail
