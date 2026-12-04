def post_worker_init(worker):
    from surveys import smtp_dispatch

    # Record the actual timeout after Gunicorn applies environment and CLI overrides.
    smtp_dispatch.web_worker_timeout = worker.cfg.timeout
