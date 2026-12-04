"""One SMTP operation, confined to the lifetime of an Admin request."""

import json
import signal
import sys


SMTP_SOCKET_TIMEOUT = 3
SMTP_DEADLINE = 8
web_worker_timeout = None


def main():
    # On Render, also bound the child's lifetime if the web worker is killed.
    if hasattr(signal, "alarm"):
        signal.alarm(SMTP_DEADLINE)
    sys.stdin.reconfigure(encoding="utf-8")
    payload = json.load(sys.stdin)

    import django

    django.setup()
    from .sending import send_message

    result = send_message(**payload, timeout=SMTP_SOCKET_TIMEOUT)
    sys.stdout.write(json.dumps(result))


if __name__ == "__main__":
    main()
