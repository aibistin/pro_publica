"""Exception hierarchy for the application."""


class PP990Error(Exception):
    """Base class for all application errors."""


class ProPublicaAPIError(PP990Error):
    """ProPublica returned an error or an unexpected response."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class OrganizationNotFoundError(ProPublicaAPIError):
    """No organization exists for the requested EIN."""


class XmlUnavailableError(PP990Error):
    """A 990 XML file could not be obtained automatically.

    ``download_url`` is where a person can fetch it in a browser, so it can be
    imported manually.
    """

    def __init__(self, message: str, object_id: str, download_url: str | None = None) -> None:
        super().__init__(message)
        self.object_id = object_id
        self.download_url = download_url


class XmlParseError(PP990Error):
    """The file is not a readable IRS e-file 990 XML document."""
