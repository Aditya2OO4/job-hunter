"""
Start the dashboard:  python run_dashboard.py
Then open http://127.0.0.1:8000
"""
import logging

import uvicorn

from app.core.config import settings

if __name__ == "__main__":
    if settings.dashboard_host not in ("127.0.0.1", "localhost", "::1"):
        logging.warning(
            f"Dashboard is binding to {settings.dashboard_host}: anyone who can reach this "
            "machine can read your resume and contact details. There is no login."
        )
    uvicorn.run("app.api.main:app", host=settings.dashboard_host, port=settings.dashboard_port)
