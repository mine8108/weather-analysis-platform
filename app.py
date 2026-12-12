"""Community Cloud entry point. One Streamlit process serves the UI and API."""
from contextlib import asynccontextmanager
from pathlib import Path

import streamlit as st
from starlette.responses import JSONResponse
from starlette.routing import Mount, Route

from api.main import app as workbench
from api.main import lifespan as workbench_lifespan
from streamlit_bridge import PUBLIC_ORIGIN, serve_workbench


async def check_transport(request):
    """Short-lived compatibility check. No access to app sessions or credentials."""
    headers = request.headers
    result = JSONResponse({
        "method": request.method,
        "site": headers.get("origin") == PUBLIC_ORIGIN,
        "referer": headers.get("referer", "").startswith(PUBLIC_ORIGIN + "/"),
        "header": headers.get("x-weather-request") == "1",
        "sec_site": headers.get("sec-fetch-site") == "same-origin",
        "json": headers.get("content-type") == "application/json",
        "form": headers.get("content-type", "").startswith("multipart/form-data"),
        "cookie": request.cookies.get("weather_transport_check") == "1",
        "sample": request.query_params.get("sample") == "1",
    }, headers={"Cache-Control": "no-store", "X-Weather-Check": "1",
                "Content-Disposition": "inline"})
    result.set_cookie("weather_transport_check", "1", max_age=60, secure=True,
                      httponly=True, samesite="strict")
    return result


@asynccontextmanager
async def lifespan(_app):
    # A mounted Starlette application doesn't receive lifespan events itself.
    async with workbench_lifespan(workbench):
        yield


app = st.App(
    Path(__file__).with_name("legacy_app.py"),
    routes=[Route("/workbench/transport-check", check_transport, methods=["GET", "POST"]),
            Mount("/workbench", app=serve_workbench)],
    lifespan=lifespan,
)

if __name__ == "__main__":
    app.run()
