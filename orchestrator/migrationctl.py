from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Optional, Dict, Any, List, Sequence

import typer
from datetime import datetime, timezone
import yaml

from .state import StateStore
from .report import Report, GateStatus, StepStatus
from .runner import run_step
from .checks import run_assessment_checks, AssessmentResult
from . import load_failures as lf
from . import reserved_scan, reserved_words

app = typer.Typer(add_completion=False, help="MySQL -> MariaDB migration orchestrator\n© 2026 MariaDB plc ")

DEFAULT_OUTDIR = "artifacts"
DEFAULT_STATE = "state.json"
DEFAULT_REPORT = "report.json"
DEFAULT_LOG = "run.log"

def _gate_reason(gate: Any) -> str:
    """Best-effort one-line explanation for a failing gate.

    Gates populate their explanation inconsistently: some set a message/reason
    attribute, others only leave structured data in details. Probe the common
    shapes and fall back to an empty string so the caller can still print the
    gate name on its own.
    """
    for attr in ("message", "reason", "summary"):
        value = getattr(gate, attr, None)
        if isinstance(value, str) and value.strip():
            return value.strip()

    details = getattr(gate, "details", None) or {}
    if not isinstance(details, dict):
        return ""

    for key in ("reason", "message", "summary", "error", "detail"):
        value = details.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    # Structured failures (e.g. binlog_source_compatibility): name the failing
    # keys rather than dumping nested payloads onto the terminal.
    failures = details.get("failures")
    if isinstance(failures, dict) and failures:
        return "failed on: " + ", ".join(sorted(failures.keys()))

    return ""


def _echo_failed_gates(result: Any) -> List[str]:
    """Print every failing gate to stdout. Returns the failing gate names."""
    failed = [g for g in result.gates if g.status == GateStatus.FAIL]
    if not failed:
        return []

    typer.echo("")
    typer.echo("Failed gates:")
    for gate in failed:
        reason = _gate_reason(gate)
        typer.echo(f"  - {gate.name}: {reason}" if reason else f"  - {gate.name}")
    typer.echo("")
    return [g.name for g in failed]


def _failure_hint_from_meta(meta: Optional[Dict[str, Any]]) -> Optional[str]:
    if not meta:
        return None
    tail = meta.get("output_tail") or []
    if not isinstance(tail, list):
        return None
    for line in reversed(tail):
        s = str(line)
        if "ERROR:" in s or "Got error:" in s:
            return s
    for line in reversed(tail):
        s = str(line).strip()
        if s:
            return s
    return None

def _load_yaml(path: Path) -> Dict[str, Any]:
    if not path.exists():
        raise typer.BadParameter(f"Config file not found: {path}")
    with path.open("r", encoding="utf-8") as f:
        return yaml.safe_load(f) or {}

def _ensure_outdir(outdir: Path) -> Path:
    """Create the output directory and return it as an absolute path.

    Phase scripts run with cwd set to the tool root, which is not the user's
    working directory under the zipapp bundle. A relative --out would make the
    scripts write somewhere the orchestrator never reads from.
    """
    outdir = outdir.resolve()
    outdir.mkdir(parents=True, exist_ok=True)
    return outdir

def _repo_root() -> Path:
    env = os.environ.get("MARIADB_MIGRATOR_ROOT")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[1]

def _load_step_map(repo_root: Path) -> Dict[str, Any]:
    step_map_path = repo_root / "orchestrator" / "step_map.yaml"
    if not step_map_path.exists():
        raise typer.BadParameter(f"Missing step map: {step_map_path}")
    return _load_yaml(step_map_path)

def _resolve_mode(cfg: Dict[str, Any], cli_mode: Optional[str]) -> str:
    if cli_mode:
        return cli_mode.strip().lower()
    return (cfg.get("mode") or "offline").lower()

def _validate_mode(step_map: Dict[str, Any], mode: str) -> None:
    modes = step_map.get("modes", {}) or {}
    if mode not in modes:
        available = ", ".join(sorted(modes.keys()))
        raise typer.BadParameter(f"Unknown mode/playbook: {mode}. Available: {available}")

def _require_env(env: Dict[str, str], keys: List[str], mode_value: str) -> None:
    missing = [k for k in keys if not env.get(k)]
    if missing:
        raise typer.BadParameter(
            f"Missing required env vars for mode '{mode_value}': {', '.join(missing)}"
        )

def _prompt_env(env: Dict[str, str], key: str, prompt: str, secret: bool = False) -> None:
    if env.get(key):
        return
    env[key] = typer.prompt(prompt, hide_input=secret, confirmation_prompt=False)

def _prompt_required_env(env: Dict[str, str], mode_value: str, non_interactive: bool) -> None:
    if non_interactive:
        return

    # For staged mode, the phase determines which side's prompts apply:
    #   dump_and_load (default) — both source and target prompts
    #   dump_only               — source prompts only (no target)
    #   load_only               — target prompts only (no source); STAGED_DUMP_DIR required
    staged_phase = env.get("STAGED_PHASE", "dump_and_load") if mode_value == "staged" else ""
    skip_source = (staged_phase == "load_only")
    skip_target = (staged_phase == "dump_only") or (mode_value == "inplace")

    if not skip_source:
        _prompt_env(env, "SRC_HOST", "Source host")
        _prompt_env(env, "SRC_PORT", "Source port")
        if mode_value != "inplace" and not env.get("SRC_DB") and not env.get("SRC_DBS"):
            dbs = typer.prompt("Source database(s) (comma-separated for multiple)")
            if "," in dbs:
                env["SRC_DBS"] = dbs
            else:
                env["SRC_DB"] = dbs
        _prompt_env(env, "SRC_ADMIN_USER", "Source admin user")
        _prompt_env(env, "SRC_ADMIN_PASS", "Source admin password", secret=True)

    if not skip_target:
        _prompt_env(env, "TGT_HOST", "Target host")
        _prompt_env(env, "TGT_PORT", "Target port")
        _prompt_env(env, "TGT_ADMIN_USER", "Target admin user")
        _prompt_env(env, "TGT_ADMIN_PASS", "Target admin password", secret=True)
    if mode_value == "binlog":
        _prompt_env(env, "REPL_USER", "Replication user")
        _prompt_env(env, "REPL_PASS", "Replication password", secret=True)
    if mode_value == "replace_slave":
        _prompt_env(env, "REPL_USER", "Replication user")
        _prompt_env(env, "REPL_PASS", "Replication password", secret=True)
        _prompt_env(env, "TGT_SSH_HOST", "Target SSH host")
        _prompt_env(env, "TGT_SSH_USER", "Target SSH user")
        _prompt_env(env, "REPLACE_TARGET_OS", "Target OS (ubuntu|debian|rocky|rhel|centos7|sles)")
        _prompt_env(env, "REPLACE_MARIADB_VERSION", "MariaDB version (for example 11.8)")
    if mode_value == "inplace":
        _prompt_env(env, "INPLACE_BACKUP_DIR", "In-place backup directory")
        _prompt_env(env, "INPLACE_TARGET_OS", "In-place target OS (ubuntu|debian|rocky|rhel|centos7|sles)")
        _prompt_env(env, "INPLACE_MARIADB_VERSION", "In-place MariaDB version (for example 11.8)")
    if mode_value == "staged" and staged_phase == "load_only":
        _prompt_env(env, "STAGED_DUMP_DIR", "Path to existing dump directory (must contain manifest.txt)")

    # Admin-only flow: align migration creds with admin creds.
    if env.get("SRC_ADMIN_USER"):
        env["SRC_USER"] = env["SRC_ADMIN_USER"]
    if env.get("SRC_ADMIN_PASS"):
        env["SRC_PASS"] = env["SRC_ADMIN_PASS"]
    if env.get("TGT_ADMIN_USER"):
        env["TGT_USER"] = env["TGT_ADMIN_USER"]
    if env.get("TGT_ADMIN_PASS"):
        env["TGT_PASS"] = env["TGT_ADMIN_PASS"]

    # two_step uses installed sqldata by default; no SQLINESDATA_CMD* prompts required.

def _gate_run_on_load_failures(out: Path, env: Dict[str, str], report: Report) -> bool:
    """Stop a run phase that is about to load over known load failures.

    The run phase's own precheck step writes load_fail_objects.tsv but nothing
    classifies it, so until now `migrationctl run` would load past a construct
    the assessment already knew would fail -- leaving the target partly
    migrated, and in the view case leaving mariadb-dump's placeholder view
    behind, which returns rows that look real. Object-level findings only:
    collations, encryption and the sign-off classes need the full collect()
    pipeline, which lives in the assess path.

    Returns True to proceed.
    """
    tsv = out / "precheck" / "load_fail_objects.tsv"
    if not tsv.is_file():
        return True

    selected = [d.strip() for d in (env.get("SRC_DBS") or env.get("SRC_DB") or "").split(",") if d.strip()]

    blocking: List[Sequence[str]] = []
    try:
        for line in tsv.read_text(encoding="utf-8").splitlines():
            row = line.split("\t")
            if len(row) < 6:
                continue
            # Same scoping as _filter_by_schema(): an empty selection means
            # unknown scope and is left unfiltered.
            if selected and row[0] not in selected:
                continue
            if lf.feature_class(row[1]) in (lf.CLASS_LOAD_FAIL, lf.CLASS_RUNTIME_FAIL):
                blocking.append(row)
    except OSError as exc:
        report.log(f"WARN: could not read {tsv}: {exc}")
        return True

    # Reserved-word findings in stored code (MIGTK-52). The bodies arrive
    # hex-encoded and need the scanner, so they are not in load_fail_objects.tsv.
    rw_tsv = out / "precheck" / "reserved_word_bodies.tsv"
    if rw_tsv.is_file():
        try:
            rw_rows = [ln.split("\t") for ln in
                       rw_tsv.read_text(encoding="utf-8", errors="replace").splitlines()
                       if ln.strip()]
        except OSError as exc:
            report.log(f"WARN: could not read {rw_tsv}: {exc}")
            rw_rows = []
        if selected:
            rw_rows = [r for r in rw_rows if r and r[0] in selected]
        blocking.extend(
            r[:5] + [reserved_scan.label(r[5])]
            for r in reserved_scan.scan_rows(rw_rows, reserved_words.words())
        )

    if not blocking:
        return True

    typer.echo("")
    typer.echo(f"LOAD FAILURES: {len(blocking)} object(s) the target will reject.")
    typer.echo("")
    for row in blocking:
        name = f"{row[0]}.{row[4]}" if row[4] else row[0]
        typer.echo(f"  {row[3]:<18} {name}  ({row[5]}, error {row[2]})")
    typer.echo("")
    typer.echo(f"  Detail: {tsv}")
    typer.echo("  Run the assess phase for the full report and remedies.")
    typer.echo("")
    for row in blocking:
        report.log(f"LOAD_FAIL {row[0]}.{row[4]} {row[1]} {row[2]}")

    if not sys.stdin.isatty():
        if str(env.get("MIGRATOR_BLOCK_ON_LOAD_FAILURES", "0")) == "1":
            typer.echo("Stopping: MIGRATOR_BLOCK_ON_LOAD_FAILURES=1 and the source has load failures.")
            return False
        typer.echo("Non-interactive session; continuing. Set MIGRATOR_BLOCK_ON_LOAD_FAILURES=1 to stop on load failures.")
        return True

    if typer.confirm(f"Proceed with the load anyway? {len(blocking)} object(s) will fail.", default=False):
        typer.echo(f"Continuing with {len(blocking)} unresolved failure(s) at operator request.")
        return True

    typer.echo("Run stopped at operator request.")
    return False


def _write_load_failure_artifacts(result: Any, out: Path, report: Report) -> None:
    """Write load_failure_report.txt and load_failures.count into the assess dir.

    Both are written unconditionally, including a zero-finding report: the
    launcher treats a missing .count as "assessment predates this feature"
    and stays quiet, so an explicit 0 is what says the check actually ran.
    """
    load_set = getattr(result, "load_failures", None)
    if load_set is None:
        return

    databases = getattr(result, "selected_dbs", []) or []
    src = getattr(result, "source", {}) or {}
    source_host = f"{src.get('host', '')}:{src.get('port', '')}".strip(":")
    text = lf.render_report(
        load_set, databases,
        source_host=source_host,
        generated_at=datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
    )
    try:
        (out / "load_failure_report.txt").write_text(text, encoding="utf-8")
        # Two integers: the gate prompts on the first, mentions the second.
        (out / "load_failures.count").write_text(f"{load_set.count}\n", encoding="utf-8")
        (out / "sign_off.count").write_text(f"{load_set.sign_off_count}\n", encoding="utf-8")
    except OSError as exc:
        report.log(f"WARN: could not write load failure report: {exc}")

    for line in text.splitlines():
        report.log(line)

    for line in lf.render_summary(load_set):
        typer.echo(line)
    if load_set.count or load_set.sign_off_count:
        typer.echo(f"Full report: {out / 'load_failure_report.txt'}")
        typer.echo("")


@app.command()
def assess(
    config: Path = typer.Option(..., "--config", "-c", help="Source DB config YAML (read-only)."),
    out: Path = typer.Option(DEFAULT_OUTDIR, "--out", "-o", help="Output directory for artifacts."),
    mode: Optional[str] = typer.Option(
        None,
        "--mode",
        "--playbook",
        "-m",
        help="Selected migration mode (enables mode-aware gates, e.g. binlog/JSON compatibility).",
    ),
    non_interactive: bool = typer.Option(True, "--non-interactive", help="Never prompt; CI-safe."),
):
    """Run read-only assessment: safety gates + warnings + inventory."""
    repo_root = _repo_root()
    out = _ensure_outdir(out)

    # Initialize state + report
    state_path = out / DEFAULT_STATE
    report_path = out / DEFAULT_REPORT
    log_path = out / DEFAULT_LOG

    state = StateStore(state_path)
    report = Report(report_path, log_path)

    cfg = _load_yaml(config)
    # Added by Manoj on 08May
    # Phase-aware short-circuit: load_only has no source to assess. The
    if os.environ.get("STAGED_PHASE") == "load_only":
        report.start_run(mode="assessment", config_path=str(config))
        report.log("Skipping assessment: STAGED_PHASE=load_only has no source in scope.")
        report.finish_run(success=True, message="Skipped: load_only phase has no source to assess.")
        typer.echo("ASSESSMENT: SKIPPED (load_only: no source in scope)")
        return

    report.start_run(mode="assessment", config_path=str(config))

    try:
        # Perform assessment checks (read-only)
        result: AssessmentResult = run_assessment_checks(cfg, report, repo_root, out, mode=mode)
    except Exception as exc:
        msg = f"Assessment failed during checks: {exc}"
        report.log(f"ERROR: {msg}")
        report.finish_run(success=False, message=msg)
        typer.echo("ASSESSMENT: FAIL -- assessment did not complete")
        typer.echo(f"  Detail:    {Path(out) / 'report.json'}, run.log")
        raise typer.Exit(code=2)

    # Persist summary
    report.set_source(result.source)
    report.set_target(result.target)
    report.set_gates(result.gates)
    report.set_warnings(result.warnings)
    report.set_inventory(result.inventory)

    # Load-failure report. Written before the gate decision below, so the
    # operator still gets the list when some other gate fails the phase.
    # The .count file is the launcher's hook: bash reads one integer rather
    # than parsing report.json.
    _write_load_failure_artifacts(result, out, report)

    # User assessment (read-only). Runs only when the operator opted into
    # user migration via MIGRATE_APP_USERS=1, and only for user-facing modes.
    # Failures are logged but do NOT fail the assess phase: user migration is
    # optional and the operator can still proceed without it. The companion
    # write-phase script (scripts/09_migrate_app_users.sh) runs during the
    # run phase. Added in 1.2.3.
    if os.environ.get("MIGRATE_APP_USERS") == "1" and mode in (
        "one_step", "two_step", "binlog", "staged",
    ):
        assess_script = repo_root / "scripts" / "01_assess_app_users.sh"
        if assess_script.is_file() and os.access(assess_script, os.X_OK):
            env = os.environ.copy()
            # Surface the assess output dir so the script writes its report
            # alongside report.json/run.log instead of falling back to
            # artifacts/.
            env["ASSESS_DIR"] = str(out)
            try:
                proc = subprocess.run(
                    [str(assess_script)],
                    env=env,
                    capture_output=True,
                    text=True,
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
                for line in (proc.stdout or "").splitlines():
                    report.log(line)
                for line in (proc.stderr or "").splitlines():
                    report.log(f"STDERR: {line}")
                if proc.returncode != 0:
                    report.log(
                        f"WARN: user assessment script exited with code "
                        f"{proc.returncode}; continuing (assessment is optional)."
                    )
            except Exception as exc:
                report.log(f"WARN: user assessment script failed to invoke: {exc}")
        else:
            report.log(
                "NOTE: scripts/01_assess_app_users.sh not found or not executable; "
                "skipping user assessment."
            )

    # Gate decision
    if any(g.status == GateStatus.FAIL for g in result.gates):
        # Surface a friendly, actionable message on stdout for the binlog
        # source-compatibility gate before the generic FAIL summary. The
        # gate may report one or both sub-failures (JSON columns and/or
        # non-ROW binlog_format); render whichever are present.
        for g in result.gates:
            if g.name == "binlog_source_compatibility" and g.status == GateStatus.FAIL:
                failures = (g.details or {}).get("failures") or {}
                json_cols = failures.get("json_columns") or []
                bad_fmt = failures.get("binlog_format")
                bad_rvo = failures.get("binlog_row_value_options")
                bad_tc = failures.get("binlog_transaction_compression")
                src_ver = failures.get("source_version")
                if src_ver:
                    # Categorical version failure: the gate short-circuits on
                    # a pre-8.0 source, so this is the only failure present.
                    # Render its own message, not the JSON/format advisory.
                    typer.echo("")
                    typer.echo(f"ERROR: Replication mode is not supported from MySQL {src_ver} sources.")
                    typer.echo("Replication-based migration requires a MySQL 8.0+ source.")
                    typer.echo("")
                    typer.echo(f"For a MySQL {src_ver} source, use one of the offline migration modes:")
                    typer.echo("")
                    typer.echo("  - Serial Streaming Copy")
                    typer.echo("  - Parallel Restartable Streaming Copy")
                    typer.echo("  - Offline Copy")
                    typer.echo("")
                    break
                typer.echo("")
                typer.echo("ERROR: Source is not compatible with replication mode.")
                typer.echo("")

                if json_cols:
                    typer.echo("Detected JSON columns:")
                    for col in json_cols:
                        typer.echo(f"  {col}")
                    typer.echo("")
                    typer.echo("JSON column types are not supported for online replication-based migration.")
                    typer.echo("Please use one of the offline migration modes:")
                    typer.echo("")
                    typer.echo("  - Serial Streaming Copy")
                    typer.echo("  - Parallel Streaming Copy")
                    typer.echo("  - Offline Copy")
                    typer.echo("")

                if bad_fmt:
                    typer.echo(f"Source binlog_format is '{bad_fmt}'. Replication mode requires 'ROW'.")
                    typer.echo("")
                    typer.echo("To remediate, set the following in the source MySQL configuration")
                    typer.echo("(e.g. /etc/my.cnf or /etc/mysql/my.cnf) and restart the source server:")
                    typer.echo("")
                    typer.echo("  [mysqld]")
                    typer.echo("  binlog_format = ROW")
                    typer.echo("")

                if bad_rvo or bad_tc:
                    typer.echo("Source replication settings MariaDB cannot apply:")
                    typer.echo("")
                    if bad_rvo:
                        typer.echo(f"  binlog_row_value_options = '{bad_rvo}' (must be empty)")
                    if bad_tc:
                        typer.echo(f"  binlog_transaction_compression = {bad_tc} (must be OFF)")
                    typer.echo("")
                    typer.echo("Change them on the SOURCE MySQL server, live and in its config file so a")
                    typer.echo("restart does not undo it. On a managed service (e.g. RDS), use the parameter group.")
                    typer.echo("")
                    if bad_rvo:
                        typer.echo("  SET GLOBAL binlog_row_value_options = '';")
                    if bad_tc:
                        typer.echo("  SET GLOBAL binlog_transaction_compression = OFF;")
                    typer.echo("")
                    typer.echo("  [mysqld]")
                    if bad_rvo:
                        typer.echo("  (remove binlog_row_value_options, or leave it empty)")
                    if bad_tc:
                        typer.echo("  binlog_transaction_compression = OFF")
                    typer.echo("")
                break
        failed_names = _echo_failed_gates(result)
        for line in failed_names:
            report.log(f"GATE FAILED: {line}")
        summary = "Assessment failed: " + ", ".join(failed_names) if failed_names else \
            "Assessment failed: one or more hard gates failed."
        report.finish_run(success=False, message=summary)
        _out = Path(out)
        _lf = getattr(result, "load_failures", None)
        _nf = getattr(_lf, "count", 0) if _lf is not None else 0
        _ns = getattr(_lf, "sign_off_count", 0) if _lf is not None else 0
        _ng = len(failed_names)
        typer.echo(
            f"ASSESSMENT: FAIL -- {_ng} failed gate{'' if _ng == 1 else 's'}, "
            f"{_nf} load failure{'' if _nf == 1 else 's'}, "
            f"{_ns} sign-off item{'' if _ns == 1 else 's'}"
        )
        if (_out / "load_failure_report.txt").exists():
            typer.echo(f"  Findings:  {_out / 'load_failure_report.txt'}")
        typer.echo(f"  Detail:    {_out / 'report.json'}, run.log")
        raise typer.Exit(code=2)

    report.finish_run(success=True, message="Assessment complete. See findings before planning.")
    _lf = getattr(result, "load_failures", None)
    _nf = getattr(_lf, "count", 0) if _lf is not None else 0
    _ns = getattr(_lf, "sign_off_count", 0) if _lf is not None else 0
    _out = Path(out)
    typer.echo(
        f"ASSESSMENT: COMPLETE -- {_nf} blocker{'' if _nf == 1 else 's'}, "
        f"{_ns} sign-off item{'' if _ns == 1 else 's'}"
    )
    if (_out / "load_failure_report.txt").exists():
        typer.echo(f"  Findings:  {_out / 'load_failure_report.txt'}")
    typer.echo(f"  Detail:    {_out / 'report.json'}, run.log")


@app.command()
def plan(
    config: Path = typer.Option(..., "--config", "-c", help="Migration config YAML."),
    out: Path = typer.Option(DEFAULT_OUTDIR, "--out", "-o", help="Output directory for artifacts."),
    mode: str = typer.Option(
        ...,
        "--mode",
        "--playbook",
        "-m",
        help="Execution mode/playbook (e.g., offline, local, one_step, two_step, near_zero).",
    ),
):
    """Generate a plan from config + step map (no execution)."""
    repo_root = _repo_root()
    out = _ensure_outdir(out)

    report = Report(out / DEFAULT_REPORT, out / DEFAULT_LOG)
    report.start_run(mode="plan", config_path=str(config))

    cfg = _load_yaml(config)
    step_map = _load_step_map(repo_root)

    mode_value = _resolve_mode(cfg, mode)
    _validate_mode(step_map, mode_value)
    phases = step_map.get("modes", {}).get(mode_value, [])
    steps: List[Dict[str, Any]] = []
    for ph in phases:
        steps.extend(step_map.get("phases", {}).get(ph, []))

    env = cfg.get("env", {}) or {}
    env = {str(k): str(v) for k, v in env.items()}
    # Allow environment variables to override/extend config envs.
    env = {**env, **os.environ}
    if env.get("SRC_ADMIN_USER"):
        env.setdefault("SRC_USER", env["SRC_ADMIN_USER"])
    if env.get("SRC_ADMIN_PASS"):
        env.setdefault("SRC_PASS", env["SRC_ADMIN_PASS"])
    if env.get("TGT_ADMIN_USER"):
        env.setdefault("TGT_USER", env["TGT_ADMIN_USER"])
    if env.get("TGT_ADMIN_PASS"):
        env.setdefault("TGT_PASS", env["TGT_ADMIN_PASS"])
    _prompt_required_env(env, mode_value, non_interactive=False)
    if mode_value in ("one_step", "two_step", "binlog", "replace_slave"):
        _require_env(
            env,
            ["SRC_HOST", "TGT_HOST"],
            mode_value,
        )
        _require_env(
            env,
            ["SRC_ADMIN_USER", "SRC_ADMIN_PASS", "TGT_ADMIN_USER", "TGT_ADMIN_PASS"],
            mode_value,
        )
        install_target = str(env.get("INSTALL_TARGET_MARIADB", "0")).strip().lower() in ("1", "true", "yes", "y")
        if mode_value in ("one_step", "two_step") and install_target:
            _require_env(env, ["TGT_SSH_HOST"], mode_value)
        if not (env.get("SRC_DB") or env.get("SRC_DBS")):
            raise typer.BadParameter("Missing SRC_DB or SRC_DBS for one_step/two_step/binlog.")
        if mode_value in ("binlog", "replace_slave"):
            _require_env(env, ["REPL_USER", "REPL_PASS"], mode_value)
        if mode_value == "replace_slave":
            _require_env(
                env,
                ["TGT_SSH_HOST", "TGT_SSH_USER", "REPLACE_TARGET_OS", "REPLACE_MARIADB_VERSION"],
                mode_value,
            )
        if env.get("ALLOW_ROOT_USERS") not in ("1", "true", "TRUE", "True"):
            if (
                env.get("SRC_USER") == "root"
                or env.get("TGT_USER") == "root"
                or env.get("SRC_ADMIN_USER") == "root"
                or env.get("TGT_ADMIN_USER") == "root"
            ):
                raise typer.BadParameter(
                    "SRC/TGT admin and migration users must not be root. Set ALLOW_ROOT_USERS=1 to override."
                )
    if mode_value == "staged":
        staged_phase = env.get("STAGED_PHASE", "dump_and_load")
        if staged_phase not in ("dump_and_load", "dump_only", "load_only"):
            raise typer.BadParameter(
                f"Invalid STAGED_PHASE='{staged_phase}'. "
                "Must be one of: dump_and_load, dump_only, load_only"
            )
        # Make the resolved phase explicit so the plan reflects the value the
        # run phase will actually use (keeps plan/run defaults in lockstep).
        env["STAGED_PHASE"] = staged_phase
        if staged_phase != "load_only":
            _require_env(env, ["SRC_HOST", "SRC_ADMIN_USER", "SRC_ADMIN_PASS"], mode_value)
            if not (env.get("SRC_DB") or env.get("SRC_DBS")):
                raise typer.BadParameter(
                    f"Missing SRC_DB or SRC_DBS for staged ({staged_phase})."
                )
        if staged_phase != "dump_only":
            _require_env(env, ["TGT_HOST", "TGT_ADMIN_USER", "TGT_ADMIN_PASS"], mode_value)
            install_target = str(env.get("INSTALL_TARGET_MARIADB", "0")).strip().lower() in ("1", "true", "yes", "y")
            if install_target:
                _require_env(env, ["TGT_SSH_HOST"], mode_value)
        if staged_phase == "load_only":
            _require_env(env, ["STAGED_DUMP_DIR"], mode_value)
        if env.get("ALLOW_ROOT_USERS") not in ("1", "true", "TRUE", "True"):
            if (
                env.get("SRC_USER") == "root"
                or env.get("TGT_USER") == "root"
                or env.get("SRC_ADMIN_USER") == "root"
                or env.get("TGT_ADMIN_USER") == "root"
            ):
                raise typer.BadParameter(
                    "SRC/TGT admin and migration users must not be root. Set ALLOW_ROOT_USERS=1 to override."
                )
    if mode_value == "inplace":
        _require_env(
            env,
            ["SRC_HOST", "SRC_ADMIN_USER", "SRC_ADMIN_PASS", "INPLACE_BACKUP_DIR", "INPLACE_TARGET_OS", "INPLACE_MARIADB_VERSION"],
            mode_value,
        )
        if env.get("ALLOW_ROOT_USERS") not in ("1", "true", "TRUE", "True"):
            if env.get("SRC_ADMIN_USER") == "root":
                raise typer.BadParameter(
                    "SRC admin user must not be root. Set ALLOW_ROOT_USERS=1 to override."
                )

    report.set_plan({"mode": mode_value, "phases": phases, "steps": steps})
    report.finish_run(success=True, message="Plan generated (no execution).")
    typer.echo(f"PLAN: generated in {Path(out) / 'report.json'}")


@app.command()
def run(
    config: Path = typer.Option(..., "--config", "-c", help="Migration config YAML."),
    out: Path = typer.Option(DEFAULT_OUTDIR, "--out", "-o", help="Output directory for artifacts."),
    non_interactive: bool = typer.Option(False, "--non-interactive", help="Never prompt; CI-safe."),
    mode: str = typer.Option(
        ...,
        "--mode",
        "--playbook",
        "-m",
        help="Execution mode/playbook (e.g., offline, local, one_step, two_step, near_zero).",
    ),
):
    """Execute migration steps (offline mode) with resume-safe state tracking."""
    repo_root = _repo_root()
    out = _ensure_outdir(out)

    state = StateStore(out / DEFAULT_STATE)
    report = Report(out / DEFAULT_REPORT, out / DEFAULT_LOG)
    report.start_run(mode="run", config_path=str(config))

    cfg = _load_yaml(config)
    step_map = _load_step_map(repo_root)

    mode_value = _resolve_mode(cfg, mode)
    _validate_mode(step_map, mode_value)
    phases = step_map.get("modes", {}).get(mode_value, [])
    steps: List[Dict[str, Any]] = []
    for ph in phases:
        steps.extend(step_map.get("phases", {}).get(ph, []))

    report.set_plan({"mode": mode_value, "phases": phases, "steps": steps})
    
   #executor = cfg.get("executor", {}) or {}

    # Execute steps sequentially
    env = cfg.get("env", {}) or {}
    env = {str(k): str(v) for k, v in env.items()}
    # Allow environment variables to override/extend config envs.
    env = {**env, **os.environ}
    if env.get("SRC_ADMIN_USER"):
        env.setdefault("SRC_USER", env["SRC_ADMIN_USER"])
    if env.get("SRC_ADMIN_PASS"):
        env.setdefault("SRC_PASS", env["SRC_ADMIN_PASS"])
    if env.get("TGT_ADMIN_USER"):
        env.setdefault("TGT_USER", env["TGT_ADMIN_USER"])
    if env.get("TGT_ADMIN_PASS"):
        env.setdefault("TGT_PASS", env["TGT_ADMIN_PASS"])
    _prompt_required_env(env, mode_value, non_interactive)

    # Added 12Jun: direct `migrationctl run` invocations must provide the same
    # env contract as the launcher, which exports RUN_DIR before invoking
    # phase scripts. Scripts like 00_preflight_staged.sh default
    # STAGED_DUMP_DIR to RUN_DIR/dumps; without this, a direct run fails at
    # preflight ("STAGED_DUMP_DIR is not set and RUN_DIR is not set").
    # setdefault preserves a launcher-set RUN_DIR if one is already exported;
    # --out is authoritative only when RUN_DIR is absent.
    env.setdefault("RUN_DIR", str(out.resolve()))
    if env["RUN_DIR"] != str(out.resolve()):
        report.log(
            f"NOTE: RUN_DIR ({env['RUN_DIR']}) differs from --out ({out}); "
            "honoring RUN_DIR from environment (launcher-set)."
        )

    if mode_value in ("one_step", "two_step", "binlog", "replace_slave"):
        _require_env(
            env,
            ["SRC_HOST", "TGT_HOST"],
            mode_value,
        )
        _require_env(
            env,
            ["SRC_ADMIN_USER", "SRC_ADMIN_PASS", "TGT_ADMIN_USER", "TGT_ADMIN_PASS"],
            mode_value,
        )
        install_target = str(env.get("INSTALL_TARGET_MARIADB", "0")).strip().lower() in ("1", "true", "yes", "y")
        if mode_value in ("one_step", "two_step") and install_target:
            _require_env(env, ["TGT_SSH_HOST"], mode_value)
        if not (env.get("SRC_DB") or env.get("SRC_DBS")):
            raise typer.BadParameter("Missing SRC_DB or SRC_DBS for one_step/two_step/binlog.")
        if mode_value in ("binlog", "replace_slave"):
            _require_env(env, ["REPL_USER", "REPL_PASS"], mode_value)
        if mode_value == "replace_slave":
            _require_env(
                env,
                ["TGT_SSH_HOST", "TGT_SSH_USER", "REPLACE_TARGET_OS", "REPLACE_MARIADB_VERSION"],
                mode_value,
            )
        if env.get("ALLOW_ROOT_USERS") not in ("1", "true", "TRUE", "True"):
            if (
                env.get("SRC_USER") == "root"
                or env.get("TGT_USER") == "root"
                or env.get("SRC_ADMIN_USER") == "root"
                or env.get("TGT_ADMIN_USER") == "root"
            ):
                raise typer.BadParameter(
                    "SRC/TGT admin and migration users must not be root. Set ALLOW_ROOT_USERS=1 to override."
                )
    if mode_value == "staged":
        staged_phase = env.get("STAGED_PHASE", "dump_and_load")
        if staged_phase not in ("dump_and_load", "dump_only", "load_only"):
            raise typer.BadParameter(
                f"Invalid STAGED_PHASE='{staged_phase}'. "
                "Must be one of: dump_and_load, dump_only, load_only"
            )
        # Added 12Jun: pass the resolved phase to the phase scripts explicitly,
        # so the subprocess env doesn't depend on the operator (or launcher)
        # having exported STAGED_PHASE. Keeps migrationctl's validation and
        # 00_preflight_staged.sh's defaulting in lockstep rather than agreeing
        # by coincidence on 'dump_and_load'.
        env["STAGED_PHASE"] = staged_phase
        if staged_phase != "load_only":
            _require_env(env, ["SRC_HOST", "SRC_ADMIN_USER", "SRC_ADMIN_PASS"], mode_value)
            if not (env.get("SRC_DB") or env.get("SRC_DBS")):
                raise typer.BadParameter(
                    f"Missing SRC_DB or SRC_DBS for staged ({staged_phase})."
                )
        if staged_phase != "dump_only":
            _require_env(env, ["TGT_HOST", "TGT_ADMIN_USER", "TGT_ADMIN_PASS"], mode_value)
            install_target = str(env.get("INSTALL_TARGET_MARIADB", "0")).strip().lower() in ("1", "true", "yes", "y")
            if install_target:
                _require_env(env, ["TGT_SSH_HOST"], mode_value)
        if staged_phase == "load_only":
            _require_env(env, ["STAGED_DUMP_DIR"], mode_value)
        if env.get("ALLOW_ROOT_USERS") not in ("1", "true", "TRUE", "True"):
            if (
                env.get("SRC_USER") == "root"
                or env.get("TGT_USER") == "root"
                or env.get("SRC_ADMIN_USER") == "root"
                or env.get("TGT_ADMIN_USER") == "root"
            ):
                raise typer.BadParameter(
                    "SRC/TGT admin and migration users must not be root. Set ALLOW_ROOT_USERS=1 to override."
                )
    if mode_value == "inplace":
        _require_env(
            env,
            ["SRC_HOST", "SRC_ADMIN_USER", "SRC_ADMIN_PASS", "INPLACE_BACKUP_DIR", "INPLACE_TARGET_OS", "INPLACE_MARIADB_VERSION"],
            mode_value,
        )
        if env.get("ALLOW_ROOT_USERS") not in ("1", "true", "TRUE", "True"):
            if env.get("SRC_ADMIN_USER") == "root":
                raise typer.BadParameter(
                    "SRC admin user must not be root. Set ALLOW_ROOT_USERS=1 to override."
                )

    failures = []
    failure_meta: Optional[Dict[str, Any]] = None
    for s in steps:
        step_id = s["id"]
        name = s.get("name", step_id)
        script = s.get("script")
        args = s.get("args", []) or []

        # Skip completed
        if state.is_done(step_id):
            report.log(f"SKIP {step_id} ({name}) - already DONE")
            report.add_step(step_id, name, StepStatus.SKIPPED, details={"reason": "already_done"})
            # A resume reaches the load without re-running precheck, so the
            # gate has to fire on the skip too -- otherwise stopping at the
            # prompt and resuming walks straight past it.
            if step_id == "precheck" and not _gate_run_on_load_failures(out, env, report):
                report.finish_run(success=False, message="Stopped at the load-failure gate.")
                raise typer.Exit(code=1)
            continue

        report.log(f"RUN  {step_id} ({name}) -> {script}")
        step_env = dict(env)
        if step_id == "precheck":
            # Without these the script falls back to paths relative to its own
            # root, which under the zipapp bundle is a read-only cache dir.
            step_env["OUTDIR"] = str(out / "precheck")
            step_env["CHECKS_DIR"] = str(repo_root / "sql" / "checks")
        ok, meta = run_step(repo_root, script, args=args, extra_env=step_env, log=report.log)
        if ok:
            state.mark_done(step_id, meta=meta)
            report.add_step(step_id, name, StepStatus.DONE, details=meta)
            # The precheck step just wrote the findings; this is the last
            # point before a data-moving step runs.
            if step_id == "precheck" and not _gate_run_on_load_failures(out, env, report):
                report.finish_run(success=False, message="Stopped at the load-failure gate.")
                raise typer.Exit(code=1)
        else:
            state.mark_failed(step_id, meta=meta)
            report.add_step(step_id, name, StepStatus.FAILED, details=meta)
            failure_meta = meta
            failures.append(step_id)
            break  # fail-fast

    if failures:
        report.finish_run(success=False, message=f"Run failed at step: {failures[0]}")
        typer.echo(f"RUN: FAIL at {failures[0]} (see artifacts/run.log)")
        failure_hint = _failure_hint_from_meta(failure_meta)
        if failure_hint:
            typer.echo(f"OUT {failure_hint}")
        raise typer.Exit(code=3)

    report.finish_run(success=True, message="Run completed successfully.")
    typer.echo("RUN: PASS")


@app.command()
def resume(
    out: Path = typer.Option(DEFAULT_OUTDIR, "--out", "-o", help="Output directory containing state.json."),
    config: Optional[Path] = typer.Option(None, "--config", "-c", help="Migration config YAML. If omitted, uses path stored in report.json if present."),
    non_interactive: bool = typer.Option(False, "--non-interactive", help="Never prompt; CI-safe."),
    mode: str = typer.Option(
        ...,
        "--mode",
        "--playbook",
        "-m",
        help="Execution mode/playbook override.",
    ),
):
    """Resume a previously failed run using the state.json checkpoint."""
    report_path = out / DEFAULT_REPORT
    if config is None:
        if report_path.exists():
            data = json.loads(report_path.read_text(encoding="utf-8"))
            cfg_path = data.get("config_path")
            if cfg_path:
                config = Path(cfg_path)
    if config is None:
        raise typer.BadParameter("Config path not provided and not found in report.json")

    # Just call run() (it will skip DONE steps)
    run(config=config, out=out, non_interactive=non_interactive, mode=mode)


def main():
    app()


if __name__ == "__main__":
    main()
