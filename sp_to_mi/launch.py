"""
Start the Streamlit UI through uv, the same way on Windows, macOS and Linux:

    uv run sp2mi-ui      # the real thing, at http://localhost:8501
    uv run sp2mi-demo    # sample data, no Azure needed

Extra arguments go to Streamlit, e.g.  uv run sp2mi-ui --server.port 8502
"""
import os, sys
from pathlib import Path

APP = Path(__file__).resolve().parent.parent / "app.py"


def _run(demo: bool) -> None:
    if not APP.exists():
        sys.exit(f"app.py not found at {APP}. Run from the project folder after `uv sync`.")
    if demo:
        os.environ["SP2MI_DEMO"] = "1"
    from streamlit.web import cli as stcli
    sys.argv = ["streamlit", "run", str(APP), *sys.argv[1:]]
    sys.exit(stcli.main())


def ui() -> None:
    _run(demo=False)


def demo() -> None:
    _run(demo=True)
