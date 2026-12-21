"""sp2mi-ui / sp2mi-demo start Streamlit on app.py (Streamlit itself is stubbed, nothing is served)."""
import sys

import pytest
from streamlit.web import cli as stcli

from sp_to_mi import launch


@pytest.mark.parametrize("entry, demo", [(launch.ui, None), (launch.demo, "1")])
def test_entry_points(monkeypatch, entry, demo):
    seen = {}
    monkeypatch.setattr(stcli, "main", lambda: seen.update(argv=list(sys.argv)) or 0)
    monkeypatch.setattr(sys, "argv", ["sp2mi-ui", "--server.port", "8502"])
    monkeypatch.delenv("SP2MI_DEMO", raising=False)
    with pytest.raises(SystemExit) as done:
        entry()
    assert done.value.code == 0
    assert launch.APP.is_file()
    assert seen["argv"] == ["streamlit", "run", str(launch.APP), "--server.port", "8502"]
    assert launch.os.environ.get("SP2MI_DEMO") == demo


def test_sp2mi_without_a_command_lists_commands(monkeypatch, capsys):
    from sp_to_mi import core
    monkeypatch.setattr(sys, "argv", ["sp2mi"])
    core.main()   # no SystemExit: plain `uv run sp2mi` must not fail
    out = capsys.readouterr().out
    assert all(c in out for c in ("demo", "ui", "access", "inventory", "convert", "agent"))


@pytest.mark.parametrize("cmd, module, fn", [("demo", "sp_to_mi.launch", "demo"), ("ui", "sp_to_mi.launch", "ui"),
                                             ("access", "sp_to_mi.access", "main"), ("agent", "sp_to_mi.tools", "main")])
def test_sp2mi_forwards_commands(monkeypatch, cmd, module, fn):
    import importlib
    from sp_to_mi import core
    seen = {}
    monkeypatch.setattr(importlib.import_module(module), fn, lambda: seen.update(argv=list(sys.argv)))
    monkeypatch.setattr(sys, "argv", ["sp2mi", cmd, "--x", "1"])
    core.main()
    assert seen["argv"] == [f"sp2mi {cmd}", "--x", "1"]
