"""Hub URLs as they may be shown to a person: never with their password."""
from urllib.parse import urlsplit, urlunsplit


def safe_url(url):
    """A Redis URL without its password (the user name, if any, stays)."""
    u = urlsplit(url)
    if u.password is None:
        return url
    name = f"[{u.hostname}]" if ":" in (u.hostname or "") else (u.hostname or "")
    host = name + (f":{u.port}" if u.port else "")
    return urlunsplit((u.scheme, (f"{u.username}@" if u.username else "") + host, u.path, u.query, u.fragment))
