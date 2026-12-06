"""Versions des clients et compatibilité (readme_cons §24).

Les applications desktop, mobiles et clients API s'identifient par l'en-tête `X-Client-Version: <client>/<x.y.z>`
(ex. « desktop/1.4.2 »). Une version inférieure au minimum configuré (MIN_CLIENT_VERSIONS, ex.
"desktop=1.2.0,mobile=1.0.0") est refusée (HTTP 426) : risque de sécurité ou d'incompatibilité. Les clients
inconnus ou sans en-tête restent acceptés (navigateurs, intégrations existantes) ; la version est journalisée.
"""
import re

from flask import g, jsonify, request

_HEADER = re.compile(r"^([a-z][a-z0-9_-]{0,30})/(\d{1,4})\.(\d{1,4})(?:\.(\d{1,6}))?")


def parse_minimums(raw):
    out = {}
    for part in (raw or "").split(","):
        name, _, version = part.strip().partition("=")
        m = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?", version.strip())
        if name.strip() and m:
            out[name.strip().lower()] = tuple(int(x or 0) for x in m.groups())
    return out


def parse_header(value):
    m = _HEADER.match((value or "").strip().lower())
    if not m:
        return None, None
    return m.group(1), tuple(int(x or 0) for x in m.groups()[1:])


def install(app, api_prefix="/api/"):
    minimums = parse_minimums(app.config.get("MIN_CLIENT_VERSIONS", ""))

    @app.before_request
    def _client_version():
        name, version = parse_header(request.headers.get("X-Client-Version"))
        g.client_name, g.client_version = name, version
        if not name or name not in minimums or version >= minimums[name]:
            return None
        required = ".".join(map(str, minimums[name]))
        body = {"success": False, "code": "CLIENT_VERSION_UNSUPPORTED",
                "message": f"Version {name} trop ancienne : {required} minimum. Mettez l'application à jour.",
                "data": None, "error": {"client": name, "minimum": required}}
        if request.path.startswith(api_prefix):
            resp = jsonify(body)
        else:
            resp = app.response_class(body["message"], mimetype="text/plain")
        resp.status_code = 426
        resp.headers["X-Min-Client-Version"] = f"{name}/{required}"
        return resp
    return app
