from wagtail import hooks


@hooks.register("before_serve_page")
def remember_page(page, request, serve_args, serve_kwargs):
    """A change that belongs to one page, such as a comment, throws away only the answers of this page."""
    request.guest_page_id = page.pk
