def client_ip(request):
    """IP de la persona, detrás de Cloudflare y del proxy de Render."""
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "").split(",")[0]
    return (
        request.META.get("HTTP_CF_CONNECTING_IP")
        or forwarded
        or request.META.get("REMOTE_ADDR", "")
    ).strip()
