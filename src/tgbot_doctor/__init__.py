"""tgbot-doctor: diagnose why a Telegram bot is quiet."""

from .doctor import ApiError, Check, HttpTransport, Report, diagnose

__version__ = "0.1.1"
__all__ = ["ApiError", "Check", "HttpTransport", "Report", "diagnose", "__version__"]
