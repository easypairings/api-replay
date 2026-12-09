from collections.abc import Iterable


class BadResponseError(Exception):
    def __init__(self, status_code: int, body: str, *args: object) -> None:
        self.status_code = status_code
        self.body = body
        super().__init__(*args)

    def __str__(self) -> str:
        return f"Status: {self.status_code}\n{self.body}"


class MissingSettingsError(Exception):
    def __init__(self, settings: Iterable[str], *args: object) -> None:
        self.settings = list(settings)
        super().__init__(*args)

    def __str__(self) -> str:
        return f"The following settings are required but missing: {', '.join(self.settings)}"


class DuplicateSlugError(Exception):
    def __init__(self, slug: str, *args: object) -> None:
        self.slug = slug
        super().__init__(*args)

    def __str__(self) -> str:
        return f"A source already exists with slug {self.slug}"


class NotFoundError(Exception):
    """Raised when saving an object whose source (or the object itself) was deleted."""
