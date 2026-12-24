"""`python -m app` starts everything."""
import uvicorn

from . import config

uvicorn.run("app.web:app", host="0.0.0.0", port=config.PORT, proxy_headers=True, forwarded_allow_ips="*")
