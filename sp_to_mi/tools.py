"""
Conversion tools. Every change to the repo is made by these deterministic tools, never by a model:
an AI agent can only decide which tool to call next and explain the results.

The tools are methods of a ConversionSession (one working copy, one feature branch):

    s = ConversionSession(org, project, repo, branch, selected={...ids the person ticked...})
    s.scan_repo(); s.list_objects(only_selected=True)
    s.convert_databricks_bundle_job("DBX_BUNDLE_JOB:resources/jobs.yml#etl"); s.validate_changes()

Plain Python needs no LLM. For the optional AI agent the same methods become LangChain tools
(`langchain_tools(session)`, used by llm.run_agent and `uv run sp2mi-agent`).

Enforced here, whatever a model asks for:
- Results are redacted: emails and GUIDs are masked before they are returned.
- No tool takes or returns identity values. The commit guard gets them from the person, in memory only.
- Only objects the person selected can be converted. Identities can only be excluded, never re-included.
- Changes go on a feature/ branch. commit_changes runs Jobs API validation and the compliance guard first,
  and only when the person allowed commits. Push and the ADO variable group stay manual.
"""
import argparse, csv, difflib, functools, json, os, re, shutil, tempfile
from pathlib import Path

try:
    from sp_to_mi import core
except ImportError:  # inside the skill folder
    import core

MAX_TEXT = 12000          # cap on file content / diffs returned to a model
GUID_RE = re.compile(core.GUID)

# object id prefix -> the tool that converts it
TOOL_FOR = {
    "DBX_BUNDLE_JOB": "convert_databricks_bundle_job",
    "DBX_JOB_JSON": "convert_databricks_job_json",
    "WORKSPACE_ONLY": "export_and_convert_workspace_job",
    "CI_PIPELINE": "convert_cicd_pipeline",
    "ADF_PIPELINE": "convert_adf_pipeline",
    "ADF_LINKED_SERVICE": "convert_adf_linked_service",
}


class ToolError(Exception):
    """A tool refused or failed; the message is safe to show (it is redacted)."""


def redact(x):
    """Mask every email and GUID in a string or a nested structure."""
    if isinstance(x, str):
        x = core.EMAIL_RE.sub(lambda m: core.mask(m.group(0)), x)
        return GUID_RE.sub(lambda m: core.mask_id(m.group(0)), x)
    if isinstance(x, dict):
        return {redact(k): redact(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set)):
        return [redact(v) for v in x]
    return x


def _clip(text, limit=MAX_TEXT):
    return text if len(text) <= limit else text[:limit] + f"\n... ({len(text) - limit} more characters)"


def feature_name(name):
    name = (name or "").strip() or "feature/mi-migration"
    return name if name.startswith("feature/") else "feature/" + name


# ------------------------------------------------------------------ current vs new (line pairs of a dry run)
_STRUCT = re.compile(r'^\s*(?:[\[\]{},]+|"[^"]+"\s*:\s*[\[{]|-?\s*[\w.-]+:)\s*$')
_REF_ENV = [(re.compile(r"\$\{var\.(\w+)\}"), lambda m: core.VARS.get(m.group(1), ("",))[0]),
            (re.compile(r"__([A-Z_]+)__"), lambda m: m.group(1)),
            (re.compile(r"\$\(([A-Z_]+)\)"), lambda m: m.group(1)),
            (re.compile(r"globalParameters\.notification_group"), lambda m: "NOTIFICATION_GROUP")]


def ref_vars(text):
    """Variable names (MI_APPLICATION_ID, ...) referenced in a converted line."""
    found = [f(m) for rx, f in _REF_ENV for m in rx.finditer(text)]
    return [v for v in dict.fromkeys(found) if v in {e for e, _ in core.VARS.values()}]


def _indent(s):
    return len(s) - len(s.lstrip())


def _parent(lines, i):
    """The key a line sits under (skips bare brackets), for naming the setting."""
    ind = _indent(lines[i])
    for j in range(i - 1, -1, -1):
        s = lines[j]
        if s.strip() and _indent(s) < ind:
            if re.fullmatch(r"[\[\]{},\s]+", s):
                ind = _indent(s)
                continue
            return s.strip()
    return ""


def _setting(text, parent):
    p = parent.lower()
    if "run_as" in p or "run_as" in text:
        return "Run as"
    if re.search(r"user_name|group_name|permission_level|\blevel\b|DBX_ACCESS_GROUP|dbx_access_group", text) \
            or "permission" in p or "access_control" in p:
        return "Permission"
    if "@" in text or "notification_group" in text.lower() or "email" in p or "notif" in p:
        return "Notification email"
    if re.search(r"service_principal|servicePrincipalId|client[_-]?id|mi_application_id", text, re.I):
        return "Service principal → managed identity"
    if re.search(r"authentication|accessToken|MSI", text):
        return "ADF authentication"
    return "Other"


def _clean(line):
    return line.strip().rstrip(",").removeprefix("- ")


_MISSING = object()


def _show(v, missing):
    if v is _MISSING:
        return missing
    return _clip(json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else str(v), 140)


def _jdiff(a, b, path, out):
    if isinstance(a, dict) and isinstance(b, dict):
        for k in list(a) + [k for k in b if k not in a]:
            _jdiff(a.get(k, _MISSING), b.get(k, _MISSING), f"{path}.{k}" if path else k, out)
    elif isinstance(a, list) and isinstance(b, list):
        for i in range(max(len(a), len(b))):
            x, y = (a[i] if i < len(a) else _MISSING), (b[i] if i < len(b) else _MISSING)
            if isinstance(x, dict) and isinstance(y, dict) and set(x) != set(y):
                out.append((f"{path}[{i}]", x, y))        # e.g. an ACL entry: show the whole entry
            else:
                _jdiff(x, y, f"{path}[{i}]", out)
    elif a != b:
        out.append((path, a, b))


def change_pairs(old, new, as_json=False):
    """[(setting, where, current, new)] for every change between two texts (JSON compared by key path)."""
    out = []
    if as_json:
        diffs = []
        _jdiff(json.loads(old), json.loads(new), "", diffs)
        for path, a, b in diffs:
            cur, nxt = _show(a, "(not set)"), _show(b, "(removed)")
            out.append((_setting(f"{path} {cur} {nxt}", path), path, cur, nxt))
        return out
    a, b = old.splitlines(), new.splitlines()
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag == "equal":
            continue
        for k in range(max(i2 - i1, j2 - j1)):
            i, j = i1 + k, j1 + k
            cur, nxt = (a[i] if i < i2 else ""), (b[j] if j < j2 else "")
            if all(not x.strip() or _STRUCT.match(x) for x in (cur, nxt)):
                continue
            parent = _parent(a, i) if cur else _parent(b, j)
            out.append((_setting(f"{cur} {nxt}", parent), parent.rstrip(":"),
                        _clean(cur) or "(not set)", _clean(nxt) or "(removed)"))
    return out


def filtered(fn):
    """Run a session method with the session's identity filter (scoped to this call and thread)."""
    @functools.wraps(fn)
    def run(self, *a, **kw):
        with core.identity_filter(self.allowed):
            return fn(self, *a, **kw)
    return run


def tool(fn):
    """Mark a session method as a tool. Runs with the session's identity filter; results are redacted;
    core's exits become ToolError."""
    inner = filtered(fn)

    @functools.wraps(fn)
    def run(self, *a, **kw):
        try:
            return redact(inner(self, *a, **kw))
        except SystemExit as e:
            raise ToolError(redact(str(e))) from None
    run.is_tool = True
    return run


class ConversionSession:
    def __init__(self, org, project, repo, branch, selected=None, feature_branch="feature/mi-migration",
                 databricks_host=None, workdir="./work", payload_dir="./payloads", allowed_keys=None,
                 values=None, allow_commit=False, change_log="change_log.csv"):
        self.org, self.project, self.repo, self.branch = org, project, repo, branch
        self.selected = set(selected or [])
        self.feature = feature_name(feature_branch)   # created at the first conversion
        self.host = databricks_host
        self.workdir, self.payload_dir, self.change_log = str(workdir), str(payload_dir), str(change_log)
        self.allowed = set(allowed_keys) if allowed_keys is not None else None
        # Entered identity values: only for the commit guard. Never returned by a tool or sent to a model.
        self._values = {k: v for k, v in (values if values is not None else
                        {e: os.environ.get(e, "") for e, _ in core.VARS.values()}).items() if v}
        self.allow_commit = allow_commit
        self.dest, self.items, self.idents, self.ws = None, {}, [], None
        self.converted = {}          # object id -> converted item (an exported workspace job becomes a JSON job)
        self.log, self.scaffold_log = [], []
        self.dirty = self.committed = self.pushed = self.branch_started = False

    # ------------------------------------------------------------ helpers (not tools)
    def _ready(self):
        if self.dest is None:
            self.scan_repo()

    def _item(self, object_id):
        self._ready()
        oid = str(object_id).strip()
        if oid in self.items:
            return self.items[oid]
        for it in self.items.values():   # a redacted id, or the row number
            if redact(it["id"]) == oid or str(it["no"]) == oid:
                return it
        raise ToolError(f"Unknown object '{oid}'. Use list_objects to see the ids.")

    def _ctx(self, payload_dir=None):
        return dict(host=self.host, ws=self.ws, payload_dir=payload_dir or self.payload_dir, errors=[])

    def _row(self, it):
        return dict(id=it["id"], no=it["no"], type=it["type"], name=it["name"], file=it["file"],
                    findings=it["identity_issues"], status=it.get("status_hint", ""),
                    selected=it["id"] in self.selected, converted=it["id"] in self.converted,
                    tool=TOOL_FOR.get(it["id"].partition(":")[0], ""))

    def _text_of(self, it):
        if it["id"].startswith("WORKSPACE_ONLY:"):
            return json.dumps(core.ws_get_job(self.host, int(it["id"].partition(":")[2])), indent=2)
        text = core.item_path(self.dest, it).read_text(encoding="utf-8", errors="ignore")
        if it["id"].startswith("DBX_BUNDLE_JOB:"):
            lines = text.splitlines(keepends=True)
            s, e = core.yaml_job_blocks(lines)[it["id"].partition("#")[2]]
            text = "".join(lines[s:e])
        return text

    def _diff(self, base, new, files=None):
        out, changed = [], []
        for p in sorted(Path(new).rglob("*")):
            if not p.is_file() or ".git" in p.parts:
                continue
            rel = p.relative_to(new).as_posix()
            if files is not None and rel not in files:
                continue
            old = Path(base, rel)
            a = old.read_text(encoding="utf-8", errors="ignore").splitlines() if old.exists() else []
            b = p.read_text(encoding="utf-8", errors="ignore").splitlines()
            if a != b:
                changed.append(rel)
                out += difflib.unified_diff(a, b, f"a/{rel}", f"b/{rel}", n=2, lineterm="")
        return changed, _clip("\n".join(out))

    def _convert(self, object_id, kind):
        it = self._item(object_id)
        have = it["id"].partition(":")[0]
        if have != kind:
            raise ToolError(f"{it['id']} is a {it['type']}; use {TOOL_FOR.get(have, 'no tool (not convertible)')}.")
        if it["id"] not in self.selected:
            raise ToolError(f"'{it['name']}' was not selected by the user. Only selected objects can be converted; "
                            "ask the user to select it (Convert tab, or convert=Y in inventory.csv).")
        if it["id"] in self.converted:
            raise ToolError(f"'{it['name']}' is already converted.")
        if not self.branch_started:
            self.feature = feature_name(self.feature)
            core.start_branch(self.dest, self.feature)
            self.branch_started = True
        ctx, log, conv = self._ctx(), [], it
        if kind == "WORKSPACE_ONLY":
            conv, log = core.export_workspace_job(self.dest, it, ctx)
        log += core.CONVERTERS[conv["id"].partition(":")[0]](self.dest, conv, ctx)
        self.converted[it["id"]] = conv
        self.log += [(conv["file"], it["name"], line) for line in log or ["nothing to change"]]
        self.dirty, self.committed = True, False
        return dict(object=it["name"], file=conv["file"], changes=log or ["nothing to change"],
                    validation_errors=ctx["errors"],
                    status="converted with validation errors - nothing can be committed until fixed"
                    if ctx["errors"] else "converted")

    def _before_text(self, it):
        """The object as the converter sees it before converting (JSON normalised, so only real changes show)."""
        kind = it["id"].partition(":")[0]
        if kind in ("DBX_JOB_JSON", "WORKSPACE_ONLY"):
            live = (self.ws or {}).get(it["name"]) if kind == "DBX_JOB_JSON" else None
            if kind == "WORKSPACE_ONLY" or live:
                d = core.ws_get_job(self.host, int(live["job_id"] if live else it["id"].partition(":")[2]))
            else:
                d = json.loads(core.item_path(self.dest, it).read_text(encoding="utf-8"))
            s, acl, _ = core.clean_job(d)
            acl = core._acl_core(acl)
            return json.dumps({**s, **({"access_control_list": acl} if acl else {})}, indent=2)
        text = core.object_text(self.dest, it)
        return json.dumps(json.loads(text), indent=4) if kind == "ADF_LINKED_SERVICE" else text

    @filtered
    def compare(self, object_ids):
        """Current vs new for every change the converters would make to these objects (dry run on a copy,
        nothing changes). Rows: id, object, type, file, setting, where, current, new. Masked."""
        self._ready()
        rows = []
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp, "repo")
            shutil.copytree(self.dest, copy, ignore=shutil.ignore_patterns(".git"))
            ctx = self._ctx(payload_dir=str(Path(tmp, "payloads")))
            for oid in object_ids:
                it, conv = self._item(oid), None
                old = self._before_text(it)
                conv = it
                if it["id"].startswith("WORKSPACE_ONLY:"):
                    conv, _ = core.export_workspace_job(str(copy), it, ctx)
                core.CONVERTERS[conv["id"].partition(":")[0]](str(copy), conv, ctx)
                new = core.object_text(copy, conv)
                as_json = not conv["id"].startswith(("DBX_BUNDLE_JOB:", "CI_PIPELINE:"))
                rows += [dict(id=it["id"], object=it["name"], type=it["type"], file=conv["file"], setting=s,
                              where=w, current=c, new=n)
                         for s, w, c, n in change_pairs(old, new, as_json)]
        return redact(rows)

    @filtered
    def statuses(self):
        """{object id: dict(status, todo, manual)} on the production branch, honouring the identity filter."""
        self._ready()
        out = {}
        for oid, it in self.items.items():
            if oid.startswith("WORKSPACE_ONLY:"):
                pend = core.is_candidate(it["identity_issues"])
                out[oid] = dict(status="Pending" if pend else "Not impacted",
                                todo=[it["identity_issues"]] if pend else [], manual=[])
            else:
                out[oid] = core.object_status(self.dest, it)
        return out

    def push(self):
        """Push the committed feature branch. A person's action from the UI/CLI - never a tool for a model."""
        if not self.committed:
            raise ToolError("Nothing committed to push.")
        try:
            core.push(self.dest, self.feature)
        except SystemExit as e:
            raise ToolError(redact(str(e))) from None
        self.pushed = True
        return self.feature

    def _checks(self):
        """Deploy scaffolding, Jobs API validation, bundle validate and the compliance guard."""
        items = list(self.converted.values())
        for entry in core.scaffold(self.dest, items):
            if entry not in self.scaffold_log:
                self.scaffold_log.append(entry)
        errors = core.validate_converted(self.dest, items)
        bundle = [m for _, _, m in core.bundle_validate(self.dest, items)]
        leaks = core.find_leaks(self.dest, self._values) + core.find_leaks(self.payload_dir, self._values)
        return errors, bundle, leaks

    # ------------------------------------------------------------ tools
    @tool
    def scan_repo(self):
        """Clone the production branch, start the feature branch and find every object to convert.
        Runs automatically before the first tool; safe to call again (returns the summary)."""
        if self.dest is None:
            dest = Path(self.workdir, self.repo)
            if dest.exists():
                raise ToolError(f"{dest} already exists; use another work folder.")
            dest.parent.mkdir(parents=True, exist_ok=True)
            core.clone(self.org, self.project, self.repo, self.branch, str(dest))
            if not Path(f"{dest}__base").exists():   # snapshot for show_changes (REST mode already keeps one)
                shutil.copytree(dest, f"{dest}__base", ignore=shutil.ignore_patterns(".git"))
            self.dest = str(dest)
            items = core.discover(dest)
            self.host = (self.host or core.default_dbx_host() or "").rstrip("/") or None
            self.ws = core.workspace_jobs(self.host) if self.host else None
            items += core.workspace_only_items(items, self.ws)
            for i, it in enumerate(items, 1):
                it.update(no=i, identity_issues="; ".join(it["iss"]) or "none")
            self.items = {it["id"]: it for it in items}
            self.idents = core.collect_identities(dest)
        types = {}
        for it in self.items.values():
            types[it["type"]] = types.get(it["type"], 0) + 1
        return dict(repo=f"{self.org}/{self.project}/{self.repo}", production_branch=self.branch,
                    feature_branch=self.feature, workspace_compared=self.ws is not None,
                    objects=len(self.items), by_type=types,
                    selected_by_user=len([i for i in self.items if i in self.selected]),
                    selected_not_found=sorted(self.selected - set(self.items)),
                    identities_found=len(self.idents), commits_allowed=self.allow_commit)

    @tool
    def list_objects(self, only_selected: bool = False):
        """List objects: id, type, name, file, identity findings, status hint, whether the user selected it,
        whether it is converted, and which tool converts it."""
        self._ready()
        return [self._row(it) for it in self.items.values() if not only_selected or it["id"] in self.selected]

    @tool
    def list_identities(self):
        """Service principal IDs and emails found in the repo (masked), with the key used to exclude one."""
        self._ready()
        return [dict(key=d["key"], identity=d["identity"], kind=d["kind"], occurrences=d["occurrences"],
                     files=d["files"], included=self.allowed is None or d["key"] in self.allowed)
                for d in self.idents]

    @tool
    def exclude_identities(self, keys: list[str]):
        """Exclude identities (by key from list_identities) so they stay unchanged in every file.
        Only before anything is converted. Excluded identities can't be re-included here."""
        self._ready()
        if self.converted:
            raise ToolError("Identities can only be excluded before converting anything.")
        known = {d["key"] for d in self.idents}
        unknown = [k for k in keys if k not in known]
        if unknown:
            raise ToolError(f"Unknown identity key(s): {unknown}. Use list_identities.")
        self.allowed = (known if self.allowed is None else self.allowed) - set(keys)
        return dict(excluded_now=len(keys), included=len(self.allowed), total=len(known))

    @tool
    def show_object(self, object_id: str):
        """The object's current content (the job block for a bundle job), masked."""
        it = self._item(object_id)
        return dict(id=it["id"], type=it["type"], name=it["name"], file=it["file"], content=_clip(self._text_of(it)))

    @tool
    def preview_conversion(self, object_id: str):
        """Dry run: what the conversion tool would change in this object (unified diff) and the validation
        result. Changes nothing in the working copy."""
        it = self._item(object_id)
        with tempfile.TemporaryDirectory() as tmp:
            copy = Path(tmp, "repo")
            shutil.copytree(self.dest, copy, ignore=shutil.ignore_patterns(".git"))
            ctx = self._ctx(payload_dir=str(Path(tmp, "payloads")))
            log = [line for _, _, line in core.convert_item(str(copy), dict(it), ctx)]
            files, diff = self._diff(self.dest, copy)
        return dict(object=it["name"], would_change=files, changes=log, validation_errors=ctx["errors"], diff=diff,
                    selected_by_user=it["id"] in self.selected)

    @tool
    def current_vs_new(self, object_id: str):
        """Current vs new value of every setting the conversion would change in this object (run as,
        permissions, notification emails, service principal IDs, ADF authentication). Changes nothing."""
        it = self._item(object_id)
        return dict(object=it["name"], changes=[{k: r[k] for k in ("setting", "where", "current", "new")}
                                                for r in self.compare([it["id"]])])

    @tool
    def convert_databricks_bundle_job(self, object_id: str):
        """Convert one selected Databricks bundle job (id DBX_BUNDLE_JOB:...): run_as, user permissions,
        service principal IDs and emails become ${var.*} references. Validated against the Jobs API 2.2."""
        return self._convert(object_id, "DBX_BUNDLE_JOB")

    @tool
    def convert_databricks_job_json(self, object_id: str):
        """Convert one selected Databricks job JSON (id DBX_JOB_JSON:...): takes the live workspace version if
        there is one, drops read-only fields, run_as / permissions / emails become __TOKEN__ placeholders,
        validates against the Jobs API 2.2 and writes reset/create/permissions payloads outside the repo."""
        return self._convert(object_id, "DBX_JOB_JSON")

    @tool
    def export_and_convert_workspace_job(self, object_id: str):
        """For a selected job that exists only in the workspace (id WORKSPACE_ONLY:<job_id>): export it into
        databricks/jobs/<name>.json, then convert it like a job JSON."""
        return self._convert(object_id, "WORKSPACE_ONLY")

    @tool
    def convert_cicd_pipeline(self, object_id: str):
        """Convert one selected Azure DevOps pipeline (id CI_PIPELINE:...): service principal client IDs become
        $(MI_APPLICATION_ID), emails become $(NOTIFICATION_GROUP)."""
        return self._convert(object_id, "CI_PIPELINE")

    @tool
    def convert_adf_pipeline(self, object_id: str):
        """Convert one selected ADF pipeline (id ADF_PIPELINE:...): hardcoded emails become the global
        parameter notification_group."""
        return self._convert(object_id, "ADF_PIPELINE")

    @tool
    def convert_adf_linked_service(self, object_id: str):
        """Convert one selected ADF Databricks linked service (id ADF_LINKED_SERVICE:...): access token
        becomes managed identity (MSI). Reports MANUAL when workspaceResourceId is missing."""
        return self._convert(object_id, "ADF_LINKED_SERVICE")

    @tool
    def manual_guidance(self, object_id: str):
        """Fixed, reviewed steps for findings that are never changed automatically (personal /Users paths,
        Spark OAuth, PATs, SP secrets, service connections, linked services without workspaceResourceId)."""
        it = self._item(object_id)
        found = core.manual_guidance(self._text_of(it), it["type"])
        return dict(object=it["name"], manual_items=[dict(finding=f, steps=s) for f, s in found]
                    or "No manual items for this object.")

    @tool
    def validate_changes(self):
        """Check everything converted so far: deploy files (bundle variables, ADF global parameter, CI template),
        Jobs API 2.2 validation, `databricks bundle validate` when the CLI is there, and the compliance guard."""
        self._ready()
        if not self.converted:
            return dict(ready_to_commit=False, reason="Nothing converted yet.")
        errors, bundle, leaks = self._checks()
        return dict(ready_to_commit=not errors and not leaks, objects_converted=len(self.converted),
                    validation_errors=errors, bundle_validate=bundle,
                    compliance=f"an entered identity value was found in: {leaks}" if leaks else "ok",
                    deploy_files=[f"{f}: {c}" for f, _, c in self.scaffold_log])

    @tool
    def show_changes(self):
        """Files changed on the feature branch so far, with a unified diff (masked)."""
        self._ready()
        files, diff = self._diff(f"{self.dest}__base", self.dest)
        return dict(feature_branch=self.feature, files_changed=files, diff=diff or "No changes yet.")

    @tool
    def commit_changes(self):
        """Commit the converted objects on the feature branch, only if validation and the compliance guard pass
        and the user allowed commits. Never pushes: pushing and the pull request are done by the user."""
        self._ready()
        if not self.allow_commit:
            raise ToolError(f"The user has not allowed commits. Changes stay in the working copy {self.dest} "
                            "for the user to review.")
        if not self.converted:
            raise ToolError("Nothing converted yet.")
        if not self.dirty:
            return dict(committed=False, reason="Nothing new since the last commit.")
        errors, bundle, leaks = self._checks()
        if errors or leaks:
            raise ToolError("Not committed. " + (f"Validation errors: {errors}. " if errors else "")
                            + (f"Entered identity value found in: {leaks}." if leaks else ""))
        core.commit(self.dest, f"SP to MI conversion for {len(self.converted)} selected object(s)")
        rows = self.log + self.scaffold_log + [("databricks.yml", "-", m) for m in bundle]
        with open(self.change_log, "w", newline="") as f:
            w = csv.writer(f); w.writerow(["file", "object", "change"]); w.writerows(rows)
        self.dirty, self.committed = False, True
        return dict(committed=True, feature_branch=self.feature, base_branch=self.branch,
                    objects=len(self.converted), change_log=self.change_log,
                    next_steps="The user reviews the working copy, pushes the feature branch and raises a pull request.")


TOOL_NAMES = [n for n, f in vars(ConversionSession).items() if getattr(f, "is_tool", False)]


def langchain_tools(session):
    """The session's tools as LangChain StructuredTools. Results are JSON text; errors come back as
    {"error": ...} so the agent can carry on."""
    from langchain_core.tools import StructuredTool

    def wrap(method):
        @functools.wraps(method)
        def run(**kw):
            try:
                out = method(**kw)
            except ToolError as e:
                out = {"error": str(e)}
            except Exception as e:  # noqa: BLE001 - report to the agent instead of crashing the run
                out = {"error": redact(f"{type(e).__name__}: {e}")}
            return _clip(json.dumps(out, indent=1, ensure_ascii=False, default=str), MAX_TEXT + 4000)
        return run

    return [StructuredTool.from_function(func=wrap(getattr(session, n)), name=n,
                                         description=" ".join(getattr(session, n).__doc__.split()))
            for n in TOOL_NAMES]


# ------------------------------------------------------------------ CLI: uv run sp2mi-agent
DEFAULT_INSTRUCTION = "Convert the selected objects, validate them, and list any manual items left."


def main():
    ap = argparse.ArgumentParser(description="AI agent for SP to MI conversion. The model only calls the "
                                             "conversion tools; it never writes code.")
    ap.add_argument("instruction", nargs="?", default=DEFAULT_INSTRUCTION)
    ap.add_argument("--org"); ap.add_argument("--project"); ap.add_argument("--repo")
    ap.add_argument("--branch", help="Production branch to start from (main, develop, ...)")
    ap.add_argument("--selection", help="inventory.csv with Y in the 'convert' column (only these can be converted)")
    ap.add_argument("--identities", help="identities.csv; convert=N excludes that identity everywhere")
    ap.add_argument("--feature-branch", default="feature/mi-migration")
    ap.add_argument("--databricks-host"); ap.add_argument("--workdir", default="./work")
    ap.add_argument("--payload-dir", default="./payloads"); ap.add_argument("--out", default="change_log.csv")
    ap.add_argument("--commit", action="store_true", help="Let the agent commit on the feature branch")
    ap.add_argument("--push", action="store_true", help="Push the feature branch after the agent committed")
    ap.add_argument("--list-tools", action="store_true", help="Print the tools and exit (no AI needed)")
    a = ap.parse_args()
    if a.list_tools:
        for n in TOOL_NAMES:
            print(f"{n:34} {' '.join(getattr(ConversionSession, n).__doc__.split())}")
        return
    missing = [f"--{k}" for k in ("org", "project", "repo", "branch") if not getattr(a, k)]
    if missing:
        ap.error("required: " + " ".join(missing))
    from sp_to_mi import llm
    if not llm.enabled():
        raise SystemExit("AI is off (LLM_PROVIDER=none). `uv run sp2mi convert` runs the same converters without AI.")
    selected = set()
    if a.selection:
        with open(a.selection) as f:
            selected = {r["id"] for r in csv.DictReader(f) if r.get("convert", "").strip().upper() in ("Y", "YES")}
    allowed = None
    if a.identities:
        core.load_identity_filter(a.identities)
        allowed = core.ALLOWED
    s = ConversionSession(a.org, a.project, a.repo, a.branch, selected=selected, feature_branch=a.feature_branch,
                          databricks_host=a.databricks_host, workdir=a.workdir, payload_dir=a.payload_dir,
                          allowed_keys=allowed, allow_commit=a.commit, change_log=a.out)
    print(f"{len(selected)} object(s) selected; commits {'allowed' if a.commit else 'not allowed'}.")

    def show(step):
        status = "ERROR" if '"error"' in step["result"][:20] else "ok"
        print(f"  -> {step['tool']}({json.dumps(step['args'])[1:-1]})  {status}")

    answer, _ = llm.run_agent(s, a.instruction, on_step=show)
    print("\n" + answer)
    if s.dest:
        print(f"\nWorking copy: {s.dest}   Feature branch: {s.feature}")
    if a.push and s.committed:
        core.push(s.dest, s.feature)
        print(f"Pushed '{s.feature}'. Raise a pull request into '{a.branch}'.")


if __name__ == "__main__":
    main()
