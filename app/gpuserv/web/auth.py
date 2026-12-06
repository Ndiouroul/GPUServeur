"""Connexion de l'administrateur unique (« dash »). Aucune page d'inscription : la création d'un second
compte humain est impossible (README §3.1)."""
import time
from functools import wraps

from flask import Blueprint, abort, flash, g, redirect, render_template, request, session, url_for

from ..services import admin_auth, ratelimit

bp = Blueprint("auth", __name__)


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not g.get("admin"):
            if request.method == "GET":
                return redirect(url_for("auth.login", next=request.path))
            abort(401)
        return fn(*args, **kwargs)
    return wrapper


def _safe_next(target):
    if target and target.startswith("/") and not target.startswith("//") and "\\" not in target \
            and not target.startswith("/api/") and all(32 <= ord(c) < 127 for c in target):
        return target
    return None


@bp.route("/connexion", methods=["GET", "POST"])
def login():
    if g.get("admin"):
        return redirect(url_for("dashboard.home"))
    if request.method == "POST":
        ip = request.remote_addr or ""
        if ratelimit.hit(f"login:{ip}", 10, 300):
            flash("Trop de tentatives depuis cette adresse : réessayez dans quelques minutes.", "error")
            return render_template("auth/login.html"), 429
        a = admin_auth.login(request.form.get("username"), request.form.get("password"), ip)
        session.clear()
        session.permanent = False
        session.update(aid=a.id, sv=a.session_version, iat=int(time.time()))
        return redirect(_safe_next(request.form.get("next")) or url_for("dashboard.home"))
    return render_template("auth/login.html")


@bp.route("/deconnexion", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("auth.login"))


@bp.route("/compte", methods=["GET", "POST"])
@admin_required
def account():
    created = None
    if request.method == "POST":
        action = request.form.get("action")
        if action == "password":
            if request.form.get("new_password") != request.form.get("confirm"):
                flash("Les deux mots de passe ne correspondent pas.", "error")
            else:
                admin_auth.change_password(g.admin, request.form.get("current"), request.form.get("new_password"))
                session["sv"] = g.admin.session_version
                flash("Mot de passe modifié ; les autres sessions sont fermées.", "success")
        elif action == "token":
            _t, created = admin_auth.create_token(request.form.get("name"), request.form.get("days") or 90)
            flash("Jeton créé : copiez-le maintenant, il ne sera plus affiché.", "success")
        elif action == "revoke":
            admin_auth.revoke_token(request.form.get("token_id"))
            flash("Jeton révoqué.", "success")
        if not created:
            return redirect(url_for("auth.account"))
    return render_template("auth/account.html", tokens=admin_auth.tokens(), created=created)
