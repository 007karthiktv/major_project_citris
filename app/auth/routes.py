"""Flask authentication routes: signup, login, session loading, and logout."""

import functools
import os
import re
from urllib.parse import urlparse

from flask import (
    Blueprint,
    current_app,
    g,
    jsonify,
    redirect,
    render_template,
    request,
    session,
    url_for,
)

from app.db import repository

auth_bp = Blueprint("auth", __name__)

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,32}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_API_PREFIXES = ("/transcribe", "/process", "/image_status")


def _resolve_secret_key(app) -> str:
    env_key = os.environ.get("FLASK_SECRET_KEY")
    if env_key:
        return env_key
    if app.config.get("SECRET_KEY"):
        return app.config["SECRET_KEY"]

    os.makedirs(app.instance_path, exist_ok=True)
    secret_file = os.path.join(app.instance_path, ".flask_secret")
    if os.path.exists(secret_file):
        with open(secret_file, "r", encoding="utf-8") as f:
            key = f.read().strip()
            if key:
                return key

    key = os.urandom(32).hex()
    with open(secret_file, "w", encoding="utf-8") as f:
        f.write(key)
    return key


def _is_safe_redirect(target: str) -> bool:
    if not target or not target.startswith("/") or target.startswith("//"):
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc


def _wants_json() -> bool:
    if request.is_json:
        return True
    if any(request.path.startswith(prefix) for prefix in _API_PREFIXES):
        return True
    best = request.accept_mimetypes.best_match(["application/json", "text/html"])
    return best == "application/json" and (
        request.accept_mimetypes[best] > request.accept_mimetypes["text/html"]
    )


def load_logged_in_user():
    user_id = session.get("user_id")
    if user_id is None:
        g.current_user = None
        return
    user = repository.get_user_by_id(user_id)
    if user is None:
        session.clear()
    g.current_user = user


def login_required(view):
    @functools.wraps(view)
    def wrapped_view(**kwargs):
        if getattr(g, "current_user", None) is None:
            if _wants_json():
                return jsonify({"error": "Authentication required."}), 401
            return redirect(url_for("auth.login", next=request.path))
        return view(**kwargs)

    return wrapped_view


def configure_auth(app):
    """Attach secret key, secure cookie defaults, session loader, and auth routes."""
    app.config["SECRET_KEY"] = _resolve_secret_key(app)
    app.config.setdefault("SESSION_COOKIE_HTTPONLY", True)
    app.config.setdefault("SESSION_COOKIE_SAMESITE", "Lax")

    if "auth" not in app.blueprints:
        app.register_blueprint(auth_bp)

    if load_logged_in_user not in app.before_request_funcs.get(None, []):
        app.before_request(load_logged_in_user)


def _extract_payload() -> dict:
    if request.is_json:
        return request.get_json(silent=True) or {}
    return request.form


@auth_bp.route("/register", methods=["GET", "POST"])
def register():
    if g.current_user is not None and request.method == "GET":
        return redirect(url_for("index"))

    if request.method == "GET":
        return render_template("register.html")

    data = _extract_payload()
    name = (data.get("name") or "").strip()
    username = (data.get("username") or "").strip()
    email = (data.get("email") or "").strip().lower()
    password = data.get("password") or ""

    error = None
    if not name or not username or not email or not password:
        error = "All fields are required."
    elif not _USERNAME_RE.match(username):
        error = "Username must be 3-32 characters (letters, numbers, _, ., -)."
    elif not _EMAIL_RE.match(email):
        error = "Please enter a valid email address."
    elif len(password) < 8:
        error = "Password must be at least 8 characters long."

    if error is None:
        try:
            user = repository.create_user(name=name, username=username, email=email, password=password)
        except ValueError as exc:
            error = str(exc)

    if error is not None:
        if _wants_json():
            status = 409 if "already" in error.lower() else 400
            return jsonify({"error": error}), status
        return render_template(
            "register.html",
            error=error,
            form={"name": name, "username": username, "email": email},
        ), 400

    session.clear()
    session["user_id"] = user["id"]
    session.permanent = True

    if _wants_json():
        return jsonify({"user": user}), 201
    return redirect(url_for("index"))


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if g.current_user is not None and request.method == "GET":
        return redirect(url_for("index"))

    if request.method == "GET":
        return render_template("login.html", next_url=request.args.get("next", ""))

    data = _extract_payload()
    username = (data.get("username") or "").strip()
    password = data.get("password") or ""
    next_url = (data.get("next") or request.args.get("next") or "").strip()

    user = repository.verify_user_credentials(username, password)
    if user is None:
        error = "Invalid username or password."
        if _wants_json():
            return jsonify({"error": error}), 401
        return render_template("login.html", error=error, username=username, next_url=next_url), 401

    session.clear()
    session["user_id"] = user["id"]
    session.permanent = True

    if _wants_json():
        return jsonify({"user": user}), 200
    target = next_url if _is_safe_redirect(next_url) else url_for("index")
    return redirect(target)


@auth_bp.route("/logout", methods=["POST"])
def logout():
    session.clear()
    if _wants_json():
        return jsonify({"message": "Logged out."}), 200
    return redirect(url_for("auth.login"))
