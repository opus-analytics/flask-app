from flask import Blueprint

from .errors import ApiError, register_error_handlers
from .limits import register_rate_limit_handler

enable_bp = Blueprint("enable", __name__)
register_error_handlers(enable_bp)
register_rate_limit_handler(enable_bp)

from . import routes_admin  # noqa: E402,F401  (registers routes on enable_bp)
from . import routes_contributor  # noqa: E402,F401
from . import routes_public  # noqa: E402,F401

__all__ = ["enable_bp", "ApiError"]
