"""Community Cloud entry point. One Streamlit process serves the UI and API."""
from contextlib import asynccontextmanager
from pathlib import Path

import streamlit as st
from starlette.routing import Mount

from api.main import app as workbench
from api.main import lifespan as workbench_lifespan
from streamlit_bridge import serve_workbench


@asynccontextmanager
async def lifespan(_app):
    # A mounted Starlette application doesn't receive lifespan events itself.
    async with workbench_lifespan(workbench):
        yield


app = st.App(
    Path(__file__).with_name("streamlit_page.py"),
    routes=[Mount("/workbench", app=serve_workbench)],
    lifespan=lifespan,
)

if __name__ == "__main__":
    app.run()
