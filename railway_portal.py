"""The access-code sign-in page and the separately configured admin route."""

import re
import secrets
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request

from railway_profiles import (
    ADMIN_COOKIE, ADMIN_LIFETIME, CODE_PATTERN, MIN_ADMIN_PASSWORD_LENGTH, MIN_SECRET_LENGTH, SHORT_CODE_LENGTH, SHORT_CODE_PATTERN,
    SIGN_IN, SIGN_OUT, USER_COOKIE, USER_LIFETIME,
    clear_cookie, request_origin_allowed, set_cookie,
)


def create_portal(repository, destinations, on_sign_out):
    from pymongo.errors import DuplicateKeyError, PyMongoError

    templates = Path(__file__).parent / "Maildesk_Outlook" / "templates"
    app = Flask(__name__, template_folder=str(templates), static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 4096
    app.jinja_env.globals.update(minimum_secret_length=MIN_SECRET_LENGTH, short_code_length=SHORT_CODE_LENGTH,
                                 minimum_admin_password_length=MIN_ADMIN_PASSWORD_LENGTH)
    admin_path = repository.admin_path

    @app.before_request
    def check_request():
        if not request.is_secure:
            abort(403)
        if request.method == "POST" and not request_origin_allowed(request, require_origin=True):
            abort(403)

    @app.after_request
    def safe_response(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
        )
        return response

    @app.errorhandler(PyMongoError)
    def unavailable(_error):
        return render_template("portal_login.html", title="Maildesk unavailable", unavailable=True), 503

    def destination():
        target = request.values.get("next", "/")
        return target if target in destinations and target.startswith("/") and not target.startswith("//") else "/"

    @app.route(SIGN_IN, methods=["GET", "POST"])
    def sign_in():
        target = destination()
        current = repository.get_session(request, "user")
        if current:
            return redirect(target, 303)
        if request.method == "GET":
            return render_template("portal_login.html", title="Sign in to Maildesk", target=target)
        code = request.form.get("access_code", "").strip()
        allowed = repository.allow_attempt("user", request.remote_addr or "")
        if allowed and SHORT_CODE_PATTERN.fullmatch(code):
            # Bound guesses across all clients since a short code identifies the user directly.
            allowed = repository.allow_attempt("user-short-code", "", window_seconds=300, limit=8)
        if not allowed:
            return render_template("portal_login.html", title="Sign in to Maildesk", target=target,
                                   error="Too many attempts. Try again in a few minutes."), 429
        profile = repository.authenticate(code)
        if not profile:
            return render_template("portal_login.html", title="Sign in to Maildesk", target=target,
                                   error="That access code could not be used."), 401
        response = redirect(target, 303)
        token = repository.issue_session("user", profile["_id"], profile["revision"])
        set_cookie(response, USER_COOKIE, token, USER_LIFETIME)
        return response

    @app.post(SIGN_OUT)
    def sign_out():
        session = repository.get_session(request, "user")
        if session:
            repository.sign_out(session)
            on_sign_out(session["_id"])
        response = redirect(SIGN_IN, 303)
        clear_cookie(response, USER_COOKIE)
        return response

    def users_page(*, error=None, code=None, notice=None, status=200):
        users = list(repository.profiles.find({}, {"label": 1, "enabled": 1}).sort("label", 1))
        return render_template("portal_admin.html", users=users, error=error, code=code, notice=notice), status

    @app.route(admin_path, methods=["GET", "POST"])
    def admin():
        session = repository.get_session(request, "admin")
        if request.method == "GET":
            if session:
                return users_page()
            return render_template("portal_login.html", title="Admin sign-in", admin=True)
        action = request.form.get("action")
        if not session:
            if action != "sign-in":
                abort(403)
            allowed = repository.allow_attempt("admin", request.remote_addr or "")
            if allowed and repository.short_admin_password:
                allowed = repository.allow_attempt("admin-short-password", "", window_seconds=600, limit=5)
            if not allowed:
                return render_template("portal_login.html", title="Admin sign-in", admin=True,
                                       error="Too many attempts. Try again in a few minutes."), 429
            if not repository.authenticate_admin(request.form.get("username", ""), request.form.get("password", "")):
                return render_template("portal_login.html", title="Admin sign-in", admin=True,
                                       error="Incorrect admin username or password."), 401
            response = redirect(admin_path, 303)
            token = repository.issue_session("admin", "admin", repository.admin_revision)
            set_cookie(response, ADMIN_COOKIE, token, ADMIN_LIFETIME)
            return response

        if action == "sign-out":
            repository.sign_out(session)
            response = redirect(admin_path, 303)
            clear_cookie(response, ADMIN_COOKIE)
            return response
        generate_short = action in {"create-short", "rotate-short"}
        if generate_short:
            action = action.removesuffix("-short")
        ident = request.form.get("user", "")
        if action != "create" and not re.fullmatch(r"[a-f0-9]{32}", ident):
            abort(400)
        if action in {"enable", "disable"}:
            if not repository.update_profile(ident, enabled=action == "enable"):
                abort(404)
            return redirect(admin_path, 303)
        if action not in {"create", "rotate"}:
            abort(400)

        code = request.form.get("access_code", "").strip()
        if generate_short:
            if code:
                return users_page(error="Clear the custom code field to generate a six-character code.", status=400)
            code = secrets.token_urlsafe(5)[:SHORT_CODE_LENGTH]
        elif not code:
            code = secrets.token_urlsafe(24)
        elif not CODE_PATTERN.fullmatch(code):
            return users_page(error=f"Use {MIN_SECRET_LENGTH} to 128 letters, digits, or these characters: . _ ~ -", status=400)
        try:
            if action == "create":
                label = request.form.get("label", "").strip()
                if not 1 <= len(label) <= 100:
                    return users_page(error="Enter a name up to 100 characters.", status=400)
                repository.create_profile(label, code)
            elif not repository.update_profile(ident, code=code):
                abort(404)
        except DuplicateKeyError:
            return users_page(error="That access code is already in use.", status=409)
        return users_page(code=code, notice="User created." if action == "create" else "Access code replaced.")

    return app.wsgi_app
