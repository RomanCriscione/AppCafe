"""
Envío por Firebase, que entrega en Android y en iPhone.

Cada celular se identifica con su "Firebase Installation ID" (fid), que
reemplaza a los tokens de registro que Google está retirando.
"""
import json
import logging
from concurrent.futures import ThreadPoolExecutor

import requests
from django.conf import settings
from google.auth.transport.requests import Request
from google.oauth2 import service_account

logger = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
SENT, FAILED, GONE = "sent", "failed", "gone"


def is_configured():
    return bool(settings.FIREBASE_CREDENTIALS)


def send_all(items):
    """items: [(token, title, body, data)]. Devuelve un resultado por item."""
    if not items:
        return []

    try:
        info = json.loads(settings.FIREBASE_CREDENTIALS)
        credentials = service_account.Credentials.from_service_account_info(
            info, scopes=[SCOPE],
        )
        credentials.refresh(Request())
        url = (
            "https://fcm.googleapis.com/v1/projects/"
            f"{info['project_id']}/messages:send"
        )
    except Exception as error:
        # Sin el detalle: podría incluir parte de la clave.
        logger.error("Firebase no aceptó la clave: %s", type(error).__name__)
        return [FAILED] * len(items)

    headers = {"Authorization": f"Bearer {credentials.token}"}

    with ThreadPoolExecutor(max_workers=8) as pool:
        return list(pool.map(lambda item: _send(url, headers, *item), items))


def _send(url, headers, token, title, body, data):
    payload = {
        "message": {
            "fid": token,
            "notification": {"title": title, "body": body},
            "data": {key: str(value) for key, value in data.items()},
            "android": {
                "priority": "HIGH",
                "notification": {"channel_id": "gota"},
            },
            "apns": {"payload": {"aps": {"sound": "default"}}},
        }
    }

    try:
        response = requests.post(
            url, json=payload, headers=headers, timeout=10,
        )
    except requests.RequestException as error:
        logger.warning("Firebase no respondió: %s", type(error).__name__)
        return FAILED

    if response.ok:
        return SENT
    # La app fue desinstalada o el identificador ya no vale.
    if response.status_code == 404 or "UNREGISTERED" in response.text:
        return GONE

    logger.warning("Firebase rechazó un envío: %s", response.status_code)
    return FAILED
