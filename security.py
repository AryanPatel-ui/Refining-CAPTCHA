"""Production verification with Cloudflare Turnstile Siteverify."""
import json
import os
from urllib.parse import urlencode
from urllib.request import Request, urlopen

SITEVERIFY_URL = "https://challenges.cloudflare.com/turnstile/v0/siteverify"


def turnstile_config():
    site_key = os.getenv("CAPTCHA_TURNSTILE_SITE_KEY", "")
    secret = os.getenv("CAPTCHA_TURNSTILE_SECRET", "")
    hostname = os.getenv("CAPTCHA_TURNSTILE_HOSTNAME", "")
    if not any((site_key, secret, hostname)):
        if os.getenv("CAPTCHA_ENV") == "production":
            raise RuntimeError("Production requires Turnstile site key, secret, and hostname.")
        return None
    if not all((site_key, secret, hostname)):
        raise RuntimeError("Set all three CAPTCHA_TURNSTILE_* settings together.")
    return {"site_key": site_key, "secret": secret, "hostname": hostname}


def verify_turnstile(token: str | None, action: str, config: dict) -> bool:
    if not token or len(token) > 2048:
        return False
    payload = urlencode({"secret": config["secret"], "response": token}).encode()
    request = Request(SITEVERIFY_URL, data=payload, method="POST",
                      headers={"Content-Type": "application/x-www-form-urlencoded"})
    try:
        with urlopen(request, timeout=5) as response:
            result = json.load(response)
    except (OSError, ValueError):
        return False
    if not isinstance(result, dict):
        return False
    return (result.get("success") is True
            and result.get("hostname") == config["hostname"]
            and result.get("action") == action)
