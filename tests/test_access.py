"""Prerequisites logic: scope filtering, blocking, confirmations."""
from sp_to_mi import access


def test_scope_and_blocking():
    res = {k: (True, "") for k, *_ in access.REQUIREMENTS}
    res["dbx_cli"] = (False, "not installed")
    rows, blocking, _ = access.evaluate(res, ["adf"])
    assert not blocking, "Databricks CLI is not needed for ADF-only work"
    assert next(r for r in rows if r["id"] == "dbx_cli")["status"] == "not needed"
    rows, blocking, _ = access.evaluate(res, ["dbx"])
    assert [r["id"] for r in blocking] == ["dbx_cli"]


def test_confirmations_and_deploy_not_blocking():
    res = {k: (True, "") for k, *_ in access.REQUIREMENTS}
    res["ado_contribute"] = (None, "confirm")
    res["dbx_manage"] = (False, "no")          # deploy stage: needed later, not blocking
    _, blocking, confirm = access.evaluate(res, ["dbx"])
    assert not blocking and [r["id"] for r in confirm] == ["ado_contribute"]
    _, _, confirm = access.evaluate(res, ["dbx"], confirmed={"ado_contribute"})
    assert not confirm
    assert "Contribute" in access.access_request(access.evaluate(res, ["dbx"])[0], ["dbx"])
