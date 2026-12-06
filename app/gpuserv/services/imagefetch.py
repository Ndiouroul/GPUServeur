"""Récupération des images d'une demande de validation, protégée contre la falsification de requêtes (SSRF).

Les applications transmettent des URL signées vers leurs propres médias. Y-GPU ne les suit que si :
- le schéma est http(s), sans identifiants ni redirection ;
- l'hôte est celui de l'adresse interne ou de rappel de l'application, ou un hôte d'images déclaré pour elle ;
- aucune adresse résolue n'est locale (boucle, lien local / métadonnées cloud, multicast, réservée) ;
- le contenu est une image reconnue par sa signature binaire, dans la limite de taille configurée.
Une image peut aussi être transmise directement (``data_base64`` + ``mime``).
"""
import base64
import ipaddress
import socket
from urllib.parse import urlsplit

SIGNATURES = {"image/png": (b"\x89PNG\r\n\x1a\n",), "image/jpeg": (b"\xff\xd8\xff",),
              "image/gif": (b"GIF87a", b"GIF89a"), "image/webp": (b"RIFF",)}


class ImageRejected(Exception):
    pass


def _pinned_adapter_class():
    from requests.adapters import HTTPAdapter

    class PinnedTLS(HTTPAdapter):
        """Connexion TLS à une IP déjà contrôlée, avec SNI et vérification du certificat sur le nom d'hôte."""

        def __init__(self, hostname, **kw):
            self._hostname = hostname
            super().__init__(**kw)

        def init_poolmanager(self, *args, **kwargs):
            kwargs["server_hostname"] = self._hostname
            kwargs["assert_hostname"] = self._hostname
            super().init_poolmanager(*args, **kwargs)
    return PinnedTLS


def _PinnedTLS(hostname):  # noqa: N802 - fabrique (import paresseux de requests)
    return _pinned_adapter_class()(hostname)


def sniff(data):
    for mime, sigs in SIGNATURES.items():
        if any(data.startswith(s) for s in sigs):
            if mime == "image/webp" and data[8:12] != b"WEBP":
                continue
            return mime
    return None


def _allowed_hosts(app):
    hosts = {h.split(":")[0] for h in (app.media_hosts or [])}
    for url in (app.internal_url, app.callback_url):
        if url:
            hosts.add((urlsplit(url).hostname or "").lower())
    return {h for h in hosts if h}


def _check_ip(ip):
    addr = ipaddress.ip_address(ip)
    if (addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified or addr.is_reserved
            or (addr.version == 6 and addr.ipv4_mapped and _bad4(addr.ipv4_mapped))):
        raise ImageRejected("Adresse de destination interdite.")


def _bad4(a):
    return a.is_loopback or a.is_link_local or a.is_unspecified or a.is_multicast or a.is_reserved


def fetch(app, image, max_bytes, timeout=10):
    """Renvoie (octets, type MIME) ou lève ImageRejected."""
    if not isinstance(image, dict):
        raise ImageRejected("Description d'image invalide.")
    if image.get("data_base64"):
        try:
            data = base64.b64decode(str(image["data_base64"]), validate=True)
        except (ValueError, TypeError):
            raise ImageRejected("Image encodée invalide.")
        if len(data) > max_bytes:
            raise ImageRejected("Image trop volumineuse.")
        mime = sniff(data)
        if not mime:
            raise ImageRejected("Format d'image non reconnu.")
        return data, mime
    url = str(image.get("url") or "")
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host or parts.username or parts.password or len(url) > 2048:
        raise ImageRejected("URL d'image invalide.")
    if host not in _allowed_hosts(app):
        raise ImageRejected("Hôte d'image non autorisé pour cette application.")
    try:
        infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80),
                                   proto=socket.IPPROTO_TCP)
    except socket.gaierror:
        raise ImageRejected("Hôte d'image introuvable.")
    for info in infos:
        _check_ip(info[4][0])
    import requests
    # Connexion à l'adresse vérifiée ci-dessus (pas de seconde résolution : protège du « DNS rebinding ») ;
    # le nom d'hôte reste utilisé pour l'en-tête Host et, en HTTPS, pour SNI et la vérification du certificat.
    ip = infos[0][4][0]
    port = parts.port or (443 if parts.scheme == "https" else 80)
    netloc = f"[{ip}]:{port}" if ":" in ip else f"{ip}:{port}"
    pinned = parts._replace(netloc=netloc).geturl()
    session = requests.Session()
    if parts.scheme == "https":
        session.mount("https://", _PinnedTLS(host))
    try:
        with session.get(pinned, stream=True, timeout=timeout, allow_redirects=False,
                         headers={"User-Agent": "Y-GPU-Server/1", "Accept": "image/*",
                                  "Host": parts.netloc.rsplit("@", 1)[-1]}) as resp:
            if resp.status_code != 200:
                raise ImageRejected(f"Image indisponible (HTTP {resp.status_code}).")
            declared = int(resp.headers.get("Content-Length") or 0)
            if declared > max_bytes:
                raise ImageRejected("Image trop volumineuse.")
            chunks, total = [], 0
            for chunk in resp.iter_content(65536):
                total += len(chunk)
                if total > max_bytes:
                    raise ImageRejected("Image trop volumineuse.")
                chunks.append(chunk)
    except requests.RequestException as exc:
        raise ImageRejected(f"Image injoignable ({type(exc).__name__}).")
    finally:
        session.close()
    data = b"".join(chunks)
    mime = sniff(data)
    if not mime:
        raise ImageRejected("Le contenu n'est pas une image reconnue.")
    return data, mime
