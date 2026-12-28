"""Freno a quien prueba contraseñas en el login de la app."""
from django.core.cache import cache
from django.utils.crypto import salted_hmac

from core.client_ip import client_ip

WINDOW = 15 * 60


def _limits(request, email):
    ip = client_ip(request)
    # Muchos celulares comparten IP: por eso ese límite es más alto.
    for name, value, limit in (
        ("email-ip", f"{email}|{ip}", 8),
        ("email", email, 30),
        ("ip", ip, 60),
    ):
        digest = salted_hmac("mobile-login", value, algorithm="sha256").hexdigest()
        yield f"mobile-login:{name}:{digest}", limit


def is_blocked(request, email):
    return any(cache.get(key, 0) >= limit for key, limit in _limits(request, email))


def register_failure(request, email):
    for key, _ in _limits(request, email):
        cache.add(key, 0, timeout=WINDOW)
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, 1, timeout=WINDOW)


def clear_failures(request, email):
    key, _ = next(_limits(request, email))
    cache.delete(key)
