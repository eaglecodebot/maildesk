"""The access-code sign-in page and the separately configured admin route."""

import re
import secrets
from pathlib import Path

from flask import Flask, abort, redirect, render_template, request, url_for

from railway_profiles import (
    ADMIN_COOKIE, ADMIN_LIFETIME, CODE_PATTERN, COMMON_SHORT_SECRETS, MIN_ADMIN_PASSWORD_LENGTH,
    MIN_SECRET_LENGTH, SHORT_CODE_LENGTH,
    SIGN_IN, SIGN_OUT, USER_COOKIE, USER_LIFETIME,
    clear_cookie, request_origin_allowed, set_cookie,
)


PROFILE_ID = re.compile(r"[a-f0-9]{32}")


def create_portal(repository, destinations, on_sign_out, on_profile_deleted):
    from pymongo.errors import DuplicateKeyError, PyMongoError

    templates = Path(__file__).parent / "Maildesk_Outlook" / "templates"
    app = Flask(__name__, template_folder=str(templates), static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 4096
    app.jinja_env.globals.update(short_code_length=SHORT_CODE_LENGTH,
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
        allowed = repository.reserve_attempt("user", request.remote_addr or "")
        short = len(code) < MIN_SECRET_LENGTH and CODE_PATTERN.fullmatch(code)
        short_attempt = None
        error = "Too many attempts. Try again in a few minutes."
        if allowed and short:
            # Bound guesses across all clients since a short code identifies the user directly.
            if code.isdecimal():
                short_attempt = repository.reserve_attempt("user-short-numeric-code", "", window_seconds=86400, limit=10)
                error = "Too many short numeric code attempts. Try again tomorrow."
            else:
                short_attempt = repository.reserve_attempt("user-short-code", "", window_seconds=300, limit=8)
            allowed = short_attempt
        if not allowed:
            return render_template("portal_login.html", title="Sign in to Maildesk", target=target,
                                   error=error), 429
        profile = repository.authenticate(code)
        token = repository.issue_session("user", profile["_id"], profile["revision"]) if profile else None
        if not token:
            return render_template("portal_login.html", title="Sign in to Maildesk", target=target,
                                   error="That access code could not be used."), 401
        if short_attempt:
            repository.release_attempt(short_attempt)
        response = redirect(target, 303)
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
        if request.method in {"GET", "HEAD"}:
            if session:
                delete_id = request.args.get("delete")
                if delete_id is not None:
                    if not PROFILE_ID.fullmatch(delete_id):
                        abort(404)
                    user = repository.profiles.find_one({"_id": delete_id}, {"label": 1})
                    if user is None:
                        abort(404)
                    return render_template("portal_admin.html", delete_user=user)
                result = request.args.get("result")
                if result and request.method == "GET":
                    receipt = repository.take_profile_code_receipt(session["_id"], result)
                    if receipt:
                        notice = "User created." if receipt["created"] else "Access code replaced."
                        return users_page(code=receipt["code"], notice=notice)
                return users_page(notice="User deleted." if request.args.get("deleted") == "1" else None)
            return render_template("portal_login.html", title="Admin sign-in", admin=True)
        action = request.form.get("action")
        if not session:
            if action != "sign-in":
                abort(403)
            allowed = repository.reserve_attempt("admin", request.remote_addr or "")
            if allowed and repository.short_admin_password:
                allowed = repository.reserve_attempt("admin-short-password", "", window_seconds=600, limit=5)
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
        if action != "create" and not PROFILE_ID.fullmatch(ident):
            abort(400)
        if action in {"enable", "disable"}:
            if not repository.set_profile_enabled(ident, enabled=action == "enable"):
                abort(404)
            return redirect(admin_path, 303)
        if action == "delete":
            repository.delete_profile(ident)
            on_profile_deleted(ident)
            repository.revoke_profile_sessions(ident)
            return redirect(url_for("admin", deleted=1), 303)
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
            return users_page(error=f"Use {SHORT_CODE_LENGTH} to 128 letters, digits, or these characters: . _ ~ -", status=400)
        elif len(code) < MIN_SECRET_LENGTH and (
            code.casefold() in COMMON_SHORT_SECRETS or len(set(code.casefold())) == 1 or
            (code.isdecimal() and (code in "0123456789" or code in "9876543210" or
                                   code[:3] * 2 == code or code[:2] * 3 == code))
        ):
            return users_page(error="Choose a less predictable access code.", status=400)
        try:
            if action == "create":
                label = request.form.get("label", "").strip()
                if not 1 <= len(label) <= 100:
                    return users_page(error="Enter a name up to 100 characters.", status=400)
                result = repository.save_profile_code(session["_id"], code, label=label)
            else:
                result = repository.save_profile_code(session["_id"], code, ident=ident)
            if not result:
                abort(404)
        except DuplicateKeyError:
            return users_page(error="That access code is already in use.", status=409)
        return redirect(f"{admin_path}?result={result}", 303)

    return app.wsgi_app
