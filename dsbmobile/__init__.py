"""Unofficial Python client and HTTP API for DSBmobile (dsbmobile.de) substitution plans.

Not affiliated with heinekingmedia GmbH, the maker of DSBmobile.
"""

from .client import AuthenticationError, DSBClient, DSBError
from .models import NewsItem, Page, Plan, UntisDay
from .untis import parse_untis_html

__all__ = [
    "DSBClient",
    "DSBError",
    "AuthenticationError",
    "Plan",
    "Page",
    "NewsItem",
    "UntisDay",
    "parse_untis_html",
]
__version__ = "1.0.0"
