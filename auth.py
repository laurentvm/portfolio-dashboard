"""
Authentication module for Portfolio Visualizer

Implements form-based authentication with Flask sessions.
Supports both local development (env vars) and production (Secret Manager).
"""

import os
import logging
from functools import wraps
from flask import request, Response, redirect, url_for, session

from config import Config


logger = logging.getLogger(__name__)


def _get_credentials():
    """Get authentication credentials from environment or Secret Manager.

    Returns:
        tuple: (username, password) or (None, None) if not configured
    """
    # Try environment variables first (local development)
    username = os.getenv("AUTH_USERNAME")
    password = os.getenv("AUTH_PASSWORD")

    if username and password:
        logger.info("Using authentication credentials from environment variables")
        return username.strip(), password.strip()

    # Try Google Secret Manager in production
    if Config.is_production() and Config.GOOGLE_CLOUD_PROJECT:
        try:
            from google.cloud import secretmanager

            client = secretmanager.SecretManagerServiceClient()
            project_id = Config.GOOGLE_CLOUD_PROJECT

            # Fetch username
            username_name = f"projects/{project_id}/secrets/auth-username/versions/latest"
            username_response = client.access_secret_version(request={"name": username_name})
            username = username_response.payload.data.decode("UTF-8").strip()

            # Fetch password
            password_name = f"projects/{project_id}/secrets/auth-password/versions/latest"
            password_response = client.access_secret_version(request={"name": password_name})
            password = password_response.payload.data.decode("UTF-8").strip()

            logger.info("Using authentication credentials from Secret Manager")
            return username, password

        except Exception as exc:
            logger.error("Failed to load credentials from Secret Manager: %s", exc)
            return None, None

    logger.warning("No authentication credentials configured")
    return None, None


# Load credentials at module import
_USERNAME, _PASSWORD = _get_credentials()
logger.info(
    "Authentication module initialized: auth_enabled=%s (username: %s)",
    _USERNAME is not None and _PASSWORD is not None,
    _USERNAME if _USERNAME else "NOT SET"
)


def check_auth(username: str, password: str) -> bool:
    """Check if username/password combination is valid.

    Args:
        username: Provided username
        password: Provided password

    Returns:
        bool: True if credentials are valid
    """
    if not _USERNAME or not _PASSWORD:
        # No auth configured, allow access (development mode)
        return True

    return username == _USERNAME and password == _PASSWORD


def login_user(username: str) -> None:
    """Log in a user by setting session variables.

    Args:
        username: Username to store in session
    """
    session['logged_in'] = True
    session['username'] = username
    logger.info("User logged in: %s", username)


def logout_user() -> None:
    """Log out the current user by clearing session."""
    username = session.get('username', 'unknown')
    session.clear()
    logger.info("User logged out: %s", username)


def is_logged_in() -> bool:
    """Check if user is currently logged in.

    Returns:
        bool: True if user is authenticated
    """
    # If auth is not enabled, allow access
    if not is_auth_enabled():
        return True

    return session.get('logged_in', False)


def require_auth(f):
    """Decorator to require authentication for a route.

    Redirects to login page if user is not authenticated.

    Usage:
        @app.route("/protected")
        @require_auth
        def protected_route():
            return "Secret data"
    """
    @wraps(f)
    def decorated(*args, **kwargs):
        if not is_logged_in():
            logger.warning("Unauthorized access attempt to %s", request.path)
            # Store the originally requested URL to redirect after login
            session['next_url'] = request.url
            return redirect(url_for('login_page'))

        return f(*args, **kwargs)

    return decorated


def is_auth_enabled() -> bool:
    """Check if authentication is enabled.

    Returns:
        bool: True if auth credentials are configured
    """
    return _USERNAME is not None and _PASSWORD is not None
