"""Keep Streamlit's host connection while displaying the same-origin workbench."""
from urllib.parse import urlsplit

import streamlit as st

st.set_page_config(page_title="气象分析工作台", page_icon="🌤️", layout="wide",
                   initial_sidebar_state="collapsed")
st.html("""
<style>
  [data-testid="stMainBlockContainer"] {padding:0;max-width:none}
  [data-testid="stHeader"], [data-testid="stToolbar"] {display:none}
  iframe[title="气象分析工作台"] {
    position:fixed;inset:0;width:100%;height:100dvh;border:0;display:block;
  }
</style>
""")
# Community Cloud wraps the Streamlit frontend under /~/+/. Do not accept an
# arbitrary frame URL from a browser or from query parameters.
page = urlsplit(st.context.url or "")
prefix = "/~/+" if page.path.startswith("/~/+/") or (page.hostname or "").endswith(".streamlit.app") else ""
st.iframe(f"{prefix}/workbench/", height="stretch", alt="气象分析工作台")
