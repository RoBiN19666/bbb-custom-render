"""Authorize Greenlight cookies for the loopback admin/retry APIs.

The session lookup goes through a root-owned local nginx endpoint rather than
straight to Greenlight's Docker listener on 127.0.0.1:5050.  A local
unprivileged process can bind that Docker port while Greenlight is stopped;
it cannot bind the privileged port 80 used by nginx.  If the internal
endpoint is not available, the public site URL is tried with normal TLS
verification.
"""

import json
import os
import shlex
import socket
import ssl
import urllib.error
import urllib.parse
import urllib.request


CONFIG_FILE = "/etc/bbb-custom-render.conf"
INTERNAL_SESSION_URL = "http://127.0.0.1/bbb-custom-internal/session"


def read_config(path=CONFIG_FILE):
    """Read the small shell-style configuration without executing it."""

    values = {}
    try:
        with open(path, encoding="utf-8") as source:
            for line in source:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, raw_value = line.split("=", 1)
                key = key.strip()
                if key not in (
                    "BBB_BASE_URL",
                    "BBB_SESSION_CHECK_URL",
                    "BBB_SESSION_CHECK_HOST",
                    "BBB_API_CA_BUNDLE",
                ):
                    continue
                try:
                    parts = shlex.split(raw_value, posix=True)
                    values[key] = parts[0] if parts else ""
                except ValueError:
                    values[key] = raw_value.strip().strip("\"'")
    except OSError:
        pass
    return values


def site_origin(config=None):
    config = read_config() if config is None else config
    base = config.get("BBB_BASE_URL", "").strip()
    if base:
        parsed = urllib.parse.urlsplit(base)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return "{}://{}".format(parsed.scheme, parsed.netloc)
    hostname = socket.getfqdn() or socket.gethostname() or "localhost"
    return "https://{}".format(hostname)


def site_hostname(config=None):
    config = read_config() if config is None else config
    override = config.get("BBB_SESSION_CHECK_HOST", "").strip()
    if override:
        return override
    parsed = urllib.parse.urlsplit(site_origin(config))
    return parsed.hostname or parsed.netloc


def session_candidates(config=None):
    """Return (url, host_header) pairs in preferred order."""

    config = read_config() if config is None else config
    hostname = site_hostname(config)
    override = config.get("BBB_SESSION_CHECK_URL", "").strip()
    if override:
        return [(override, hostname)]

    origin = urllib.parse.urlsplit(site_origin(config))
    scheme = origin.scheme if origin.scheme in ("http", "https") else "https"
    public = "{}://{}/api/v1/sessions.json".format(
        scheme,
        origin.netloc or hostname,
    )
    return [
        (INTERNAL_SESSION_URL, hostname),
        (public, None),
    ]


def _opener(ca_bundle=None):
    context = ssl.create_default_context(cafile=ca_bundle or None)
    return urllib.request.build_opener(
        urllib.request.ProxyHandler({}),
        urllib.request.HTTPSHandler(context=context),
    )


def _request_payload(url, cookie, host_header=None, timeout=5, ca_bundle=None):
    headers = {
        "Cookie": cookie,
        "Accept": "application/json",
    }
    if host_header:
        headers["Host"] = host_header
    request = urllib.request.Request(url, headers=headers)
    opener = _opener(ca_bundle)
    with opener.open(request, timeout=timeout) as response:
        body = response.read(1024 * 1024)
    return json.loads(body.decode("utf-8"))


def _permission_allowed(permissions, permission):
    if not isinstance(permissions, dict):
        return False
    value = permissions.get(permission)
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() == "true"


def permission_allowed(payload, permission):
    if not isinstance(payload, dict):
        return False
    user = payload.get("data")
    if not isinstance(user, dict) or user.get("signed_in") is not True:
        return False
    if user.get("super_admin") is True:
        return True
    return _permission_allowed(user.get("permissions"), permission)


def signed_in_payload(cookie, config=None, timeout=5):
    config = read_config() if config is None else config
    if not cookie:
        return None, "Требуется вход в Greenlight"
    ca_bundle = config.get("BBB_API_CA_BUNDLE") or None
    last_error = "Greenlight недоступен"
    for url, host_header in session_candidates(config):
        try:
            payload = _request_payload(
                url, cookie, host_header, timeout=timeout,
                ca_bundle=ca_bundle,
            )
        except urllib.error.HTTPError as error:
            if error.code in (401, 403):
                return None, "Требуется вход в Greenlight"
            last_error = "Greenlight недоступен"
            continue
        except (OSError, ValueError, ssl.SSLError, urllib.error.URLError):
            last_error = "Greenlight недоступен"
            continue
        if isinstance(payload, dict) and isinstance(payload.get("data"), dict):
            return payload, None
    return None, last_error


def authorize(cookie, permission, config=None, timeout=5):
    payload, error = signed_in_payload(cookie, config=config, timeout=timeout)
    if payload is None:
        return False, error
    user = payload.get("data") or {}
    if not isinstance(user, dict) or user.get("signed_in") is not True:
        return False, "Требуется вход в Greenlight"
    if not permission_allowed(payload, permission):
        return False, "Недостаточно прав"
    return True, ""
