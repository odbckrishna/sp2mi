"""Offline end-to-end test: builds a sample repo, runs inventory + selective convert, checks results.
No Azure access needed (clone/token are stubbed with a local bare repo)."""
import csv, json, os, subprocess, sys, tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sp_to_mi import core  # noqa: E402

from sp_to_mi.demo import SAMPLE  # noqa: E402

SECRETS = dict(MI_APPLICATION_ID="11111111-2222-3333-4444-555555555555",
               NOTIFICATION_GROUP="dataops@contoso.com", DBX_ACCESS_GROUP="dbx-admins")


def sh(*a, cwd=None):
    subprocess.run(a, cwd=cwd, check=True, capture_output=True)


def main():
    tmp = Path(tempfile.mkdtemp()); os.chdir(tmp)
    sh("git", "init", "-q", "--bare", "origin.git"); sh("git", "init", "-q", "-b", "main", "seed")
    for f, c in SAMPLE.items():
        Path("seed", f).parent.mkdir(parents=True, exist_ok=True); Path("seed", f).write_text(c)
    env = dict(GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
    os.environ.update(env)
    sh("git", "add", ".", cwd="seed"); sh("git", "commit", "-qm", "init", cwd="seed")
    sh("git", "push", "-q", str(tmp / "origin.git"), "main", cwd="seed")

    core.token = lambda r: "x"
    core.clone = lambda o, p, r, b, d: sh("git", "clone", "-q", "--branch", b, str(tmp / "origin.git"), d)

    sys.argv = ["x", "inventory", "--org", "o", "--project", "p", "--repo", "R", "--branch", "main"]
    core.main()
    rows = list(csv.DictReader(open("inventory.csv")))
    assert len(rows) == 6, rows
    for r in rows:
        r["convert"] = "Y" if r["name"] != "sales_etl_backup" else ""
    with open("inventory.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=rows[0].keys()); w.writeheader(); w.writerows(rows)

    # exclude one identity everywhere: jane.doe stays untouched
    idrows = list(csv.DictReader(open("identities.csv")))
    assert idrows and all("@" not in r["key"] for r in idrows)
    jane = core.ident_key("jane.doe@contoso.com")
    for r in idrows:
        if r["key"] == jane: r["convert"] = "N"
    with open("identities.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=idrows[0].keys()); w.writeheader(); w.writerows(idrows)

    os.environ.update(SECRETS)
    sys.argv = ["x", "convert", "--org", "o", "--project", "p", "--repo", "R", "--branch", "main",
                "--selection", "inventory.csv", "--identities", "identities.csv", "--feature-branch", "mi-test", "--yes", "--push"]
    core.main()

    repo = tmp / "work" / "R"
    jobs = (repo / "resources/jobs.yml").read_text()
    assert "service_principal_name: ${var.mi_application_id}" in jobs
    assert "/Users/john.smith@contoso.com/etl" in jobs, "personal path must not be rewritten"
    assert jobs.count("user_name: john.smith@contoso.com") == 1, "unselected backup job must stay untouched"
    assert "user_name: jane.doe@contoso.com" in jobs, "excluded identity must stay unchanged"
    assert "service_principal_name: ${var.mi_application_id}" in jobs
    fin = json.loads((repo / "databricks/jobs/finance.json").read_text())
    assert fin["run_as"] == {"service_principal_name": "__MI_APPLICATION_ID__"} and "job_id" not in fin
    assert json.loads((repo / "linkedService/ls_dbx.json").read_text())["properties"]["typeProperties"]["authentication"] == "MSI"
    assert Path("payloads/finance.reset.json").exists()
    for p in list(repo.rglob("*")) + list(Path("payloads").rglob("*")):
        if ".git" not in p.parts and p.is_file():
            assert not any(v in p.read_text() for v in SECRETS.values()), f"secret leaked in {p}"
    assert "feature/mi-test" in subprocess.run(["git", "--git-dir", "origin.git", "branch"], capture_output=True, text=True).stdout
    print("\nALL TESTS PASSED")


if __name__ == "__main__":
    main()
