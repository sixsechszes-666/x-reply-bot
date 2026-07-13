"""Vendored x.com GraphQL read client (curl_cffi + auth_token cookie).

Copied from twitter_bot/curl_twi so the traders project is self-contained.
Public surface: TwitterClient (transport/auth) + TwitterReader (search etc.).
"""
from .client import TwitterClient
from .reader import TwitterReader
from .writer import TwitterWriter
from .telemetry import Telemetry
from .api import Twitter, load_creds
from .accounts import AccountPool, Account
from .pacer import ActionPacer, LimitReached
from . import errors
from .errors import (
    TwitterError, RateLimited, Unauthorized, Suspended, Forbidden, NotFound,
)

__all__ = [
    "Twitter", "TwitterClient", "TwitterReader", "TwitterWriter",
    "Telemetry", "AccountPool", "Account", "ActionPacer", "LimitReached",
    "load_creds", "errors",
    "TwitterError", "RateLimited", "Unauthorized", "Suspended", "Forbidden", "NotFound",
]
