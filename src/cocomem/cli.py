"""The cocomem command line."""

from __future__ import annotations

import asyncio
import os
import sys
import sysconfig
import time
from pathlib import Path
from typing import Annotated

import typer

from cocomem import __version__, ops
from cocomem.paths import Paths, PermissionsError, get_paths
from cocomem.settings import (
    ExcludeSpec,
    Settings,
    SettingsError,
    Source,
    is_set_up,
    is_supervised,
    load_settings,
    save_settings,
)

app = typer.Typer(
    name="cocomem",
    help="Search the session history of your coding agents.",
    no_args_is_help=True,
    add_completion=False,
)
sources_app = typer.Typer(help="Which session folders are indexed.", no_args_is_help=True)
exclude_app = typer.Typer(help="Sessions that are not indexed.", no_args_is_help=True)
daemon_app = typer.Typer(help="The background indexer.", no_args_is_help=True)
hook_app = typer.Typer(help="Commands for agent hooks.", hidden=True, no_args_is_help=True)
app.add_typer(sources_app, name="sources")
app.add_typer(exclude_app, name="exclude")
app.add_typer(daemon_app, name="daemon")
app.add_typer(hook_app, name="hook")


# --- helpers -----------------------------------------------------------------------------


def _paths() -> Paths:
    paths = get_paths()
    try:
        paths.ensure()
    except PermissionsError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(ops.EXIT_ERROR) from None
    return paths


def _finish(outcome: ops.Outcome) -> None:
    for note in outcome.notes:
        typer.echo(note, err=True)
    if outcome.text:
        typer.echo(outcome.text, err=outcome.code != ops.EXIT_OK)
    if outcome.code != ops.EXIT_OK:
        raise typer.Exit(outcome.code)


def _settings(paths: Paths) -> Settings:
    try:
        return load_settings(paths)
    except SettingsError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(ops.EXIT_USAGE) from None


def _csv(value: str | None) -> list[str] | None:
    return [v.strip() for v in value.split(",") if v.strip()] if value else None


def _is_free_threaded() -> bool:
    return bool(sysconfig.get_config_var("Py_GIL_DISABLED"))


FREE_THREADED_WARNING = (
    "This Python is a free-threaded build. CocoIndex is about 30 times slower on it "
    "(cocoindex issue #2898); indexing will be slow. Install cocomem on a standard build."
)

# --- read commands -----------------------------------------------------------------------

ProjectOpt = Annotated[
    str | None, typer.Option("--project", help="A project id or name. Default: this directory's.")
]
AllOpt = Annotated[bool, typer.Option("--all", help="Every project.")]
SourceOpt = Annotated[str | None, typer.Option("--source", help="One source by name.")]
JsonOpt = Annotated[bool, typer.Option("--json", help="Print JSON.")]
KindOpt = Annotated[
    str | None, typer.Option("--kind", help="Event kinds, comma-separated. See `cocomem describe`.")
]


@app.command()
def search(
    query: Annotated[list[str], typer.Argument(help="Words that must all match.")],
    project: ProjectOpt = None,
    all_projects: AllOpt = False,
    kind: KindOpt = None,
    since: Annotated[str | None, typer.Option(help="For example 7d, 12h, 2026-11-01.")] = None,
    until: Annotated[str | None, typer.Option(help="A date or a time.")] = None,
    session: Annotated[str | None, typer.Option(help="One session, by id prefix.")] = None,
    source: SourceOpt = None,
    file: Annotated[str | None, typer.Option(help="Only turns that touched this file.")] = None,
    tool: Annotated[str | None, typer.Option(help="Only events of this tool.")] = None,
    limit: Annotated[int, typer.Option("-n", "--limit", min=1, max=1000)] = 10,
    offset: Annotated[int, typer.Option(min=0)] = 0,
    fts: Annotated[bool, typer.Option("--fts", help="Pass the query to FTS5 unchanged.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Find events in past sessions. Prints ranked snippets with their addresses."""
    _finish(
        ops.search(
            " ".join(query),
            project=project,
            all_projects=all_projects,
            source=source,
            kinds=_csv(kind),
            since=since,
            until=until,
            session=session,
            file=file,
            tool=tool,
            limit=limit,
            offset=offset,
            fts_syntax=fts,
            as_json=as_json,
            paths=_paths(),
        )
    )


@app.command()
def read(
    session: Annotated[str, typer.Argument(help="<session> or <session>:<seq>.")],
    around: Annotated[int | None, typer.Option(help="Records on each side of <seq>.")] = None,
    turn: Annotated[int | None, typer.Option(help="One whole turn.")] = None,
    from_seq: Annotated[int | None, typer.Option("--from", help="First record.")] = None,
    to_seq: Annotated[int | None, typer.Option("--to", help="Last record.")] = None,
    kind: KindOpt = None,
    source: SourceOpt = None,
    max_chars: Annotated[int, typer.Option(help="Stop after about this much output.")] = 8000,
    event_chars: Annotated[int, typer.Option(help="Cut each event at this length.")] = 2000,
    raw: Annotated[bool, typer.Option("--raw", help="The original log lines.")] = False,
    as_json: JsonOpt = False,
) -> None:
    """Read records of a session, verbatim. With only a session, list its turns."""
    _finish(
        ops.read(
            session,
            source=source,
            around=around,
            turn=turn,
            from_seq=from_seq,
            to_seq=to_seq,
            kinds=_csv(kind),
            max_chars=max_chars,
            event_chars=event_chars,
            raw=raw,
            as_json=as_json,
            paths=_paths(),
        )
    )


@app.command()
def sessions(
    project: ProjectOpt = None,
    all_projects: AllOpt = False,
    since: Annotated[str | None, typer.Option()] = None,
    until: Annotated[str | None, typer.Option()] = None,
    branch: Annotated[str | None, typer.Option()] = None,
    file: Annotated[str | None, typer.Option(help="Sessions that touched this file.")] = None,
    agent: Annotated[str | None, typer.Option(help="claude-code or codex.")] = None,
    source: SourceOpt = None,
    subagents: Annotated[bool, typer.Option("--subagents", help="Include subagents.")] = False,
    limit: Annotated[int, typer.Option("-n", "--limit", min=1)] = 20,
    as_json: JsonOpt = False,
) -> None:
    """List past sessions, newest first."""
    _finish(
        ops.sessions(
            project=project,
            all_projects=all_projects,
            source=source,
            since=since,
            until=until,
            branch=branch,
            file=file,
            agent=agent,
            include_subagents=subagents,
            limit=limit,
            as_json=as_json,
            paths=_paths(),
        )
    )


@app.command()
def query(
    sql: Annotated[str, typer.Argument(help="One SELECT statement.")],
    limit: Annotated[int, typer.Option(min=1)] = 200,
    as_json: JsonOpt = False,
) -> None:
    """Run read-only SQL over the index. See `cocomem describe` for the schema."""
    _finish(ops.query(sql, limit=limit, as_json=as_json, paths=_paths()))


@app.command()
def describe() -> None:
    """Print the schema of the index, the event kinds, and example queries."""
    _finish(ops.describe())


@app.command()
def brief(
    project: ProjectOpt = None,
    hook: Annotated[
        bool, typer.Option("--hook", help="Short form for a session-start hook.")
    ] = False,
    as_json: JsonOpt = False,
) -> None:
    """Recent sessions, unfinished work, edited files, and commands of a project."""
    if hook:
        _hook_output(lambda: ops.brief(project=project, hook=True, paths=get_paths()))
        return
    _finish(ops.brief(project=project, as_json=as_json, paths=_paths()))


def _hook_output(run) -> None:  # type: ignore[no-untyped-def]
    """A hook must never block or break an agent session: print nothing on any failure."""
    try:
        if not is_set_up(get_paths()):
            return
        outcome = run()
        if outcome.code == ops.EXIT_OK and outcome.text:
            typer.echo(outcome.text)
    except Exception:  # noqa: BLE001
        return


@hook_app.command("post-compact")
def hook_post_compact() -> None:
    """Printed after a context compaction."""

    def run() -> ops.Outcome:
        return ops.Outcome(
            text="Earlier turns of this session are still readable. "
            "Run `cocomem sessions -n 3` to find this session, then `cocomem read <session>`."
        )

    _hook_output(run)


# --- setup -------------------------------------------------------------------------------


@app.command()
def init(
    yes: Annotated[
        bool, typer.Option("--yes", "-y", help="Take every default; ask nothing.")
    ] = False,
) -> None:
    """Choose which agent session folders to index, and start indexing."""
    from cocomem import discovery

    paths = _paths()
    interactive = sys.stdin.isatty() and sys.stdout.isatty() and not yes
    found = discovery.discover()
    supported = [f for f in found if f.supported]
    current: Settings | None = None
    if is_set_up(paths):
        current = _settings(paths)

    if _is_free_threaded():
        typer.echo(f"warning: {FREE_THREADED_WARNING}", err=True)

    typer.echo("Agent sessions found on this machine:")
    for f in found:
        mark = "x" if f.supported else " "
        count = f"{f.n_sessions:>6,} sessions" if f.supported else f.note or ""
        typer.echo(f"  [{mark}] {f.agent:<12} {f.root:<44} {count}")
        if f.supported and f.note:
            typer.echo(f"      {f.note}")
    if not supported and not (current and current.sources):
        typer.echo("\nNo Claude Code or Codex sessions were found. Nothing to index.", err=True)
        raise typer.Exit(ops.EXIT_ERROR)

    known = {s.root: s for s in (current.sources if current else [])}
    chosen: list[Source] = []
    enabled_before = {s.root for s in known.values() if s.enabled}
    if interactive:
        import questionary

        picked = questionary.checkbox(
            "Which sources should cocomem index?",
            choices=[
                questionary.Choice(
                    f"{f.agent}  {f.root}  ({f.n_sessions:,} sessions)",
                    value=f.root,
                    checked=(f.root in enabled_before) if current else True,
                )
                for f in supported
            ],
        ).ask()
        if picked is None:
            raise typer.Exit(ops.EXIT_ERROR)
        selected = set(picked)
    else:
        selected = enabled_before if current else {f.root for f in supported}

    for f in supported:
        prior = known.pop(f.root, None)
        source = prior or f.source()
        source.enabled = f.root in selected
        chosen.append(source)
    chosen.extend(known.values())  # sources the user added by hand stay as they are

    settings = current or Settings()
    settings.sources = chosen
    try:
        save_settings(paths, settings)
    except SettingsError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(ops.EXIT_USAGE) from None

    typer.echo(
        "\nThe index follows these folders: when an agent deletes a session, "
        "cocomem forgets it too."
    )
    duplicates = discovery.duplicate_session_ids(settings.enabled_specs())
    if duplicates:
        typer.echo(
            f"note: {len(duplicates)} sessions are in more than one source and will be indexed "
            "once for each. Disable one with: cocomem sources disable <name>",
            err=True,
        )

    if interactive:
        import questionary

        if questionary.confirm(
            "Set up agent integrations (skill, hooks, MCP)?", default=True
        ).ask():
            _install_agents(settings)
        if questionary.confirm("Run cocomem in the background at login?", default=True).ask():
            _daemon_install(paths)

    _wait_until_live(paths)
    typer.echo('\nTry:  cocomem search "<something you worked on>"')


def _wait_until_live(paths: Paths) -> None:
    from cocomem.daemon import client

    typer.echo("Indexing…")
    started = time.monotonic()
    last = ""
    while True:
        try:
            status = client.status(paths)
        except Exception as e:  # noqa: BLE001
            typer.echo(f"The daemon did not start: {e}", err=True)
            raise typer.Exit(ops.EXIT_ERROR) from None
        n_sessions = status.counts.get("sessions", 0)
        n_events = status.counts.get("events", 0)
        line = f"  {n_sessions:,} sessions, {n_events:,} events"
        if status.phase == "live":
            typer.echo(f"{line} in {time.monotonic() - started:.0f} s.")
            for name, problem in ((s.name, s.error) for s in status.sources if s.error):
                typer.echo(f"  warning: source {name}: {problem}", err=True)
            return
        if line != last and sys.stdout.isatty():
            typer.echo(line + "\r", nl=False)
            last = line
        time.sleep(0.5)


def _install_agents(settings: Settings) -> None:
    from cocomem.integrations import claude_code, codex

    for source in settings.sources:
        if not source.enabled:
            continue
        if source.agent == "claude-code":
            profile = Path(os.path.expanduser(source.root)).parent
            for line in claude_code.install(profile):
                typer.echo(f"  {line}")
        elif source.agent == "codex":
            for line in codex.install(Path(os.path.expanduser(source.root))):
                typer.echo(f"  {line}")


@app.command()
def install(
    agent: Annotated[str, typer.Argument(help="claude-code or codex.")],
    profile: Annotated[
        list[Path] | None,
        typer.Option(help="A Claude Code profile folder, or the Codex home. Repeatable."),
    ] = None,
) -> None:
    """Add the cocomem skill, hooks or MCP entry to an agent's configuration."""
    _install_or_uninstall(agent, profile, install=True)


@app.command()
def uninstall(
    agent: Annotated[str, typer.Argument(help="claude-code or codex.")],
    profile: Annotated[list[Path] | None, typer.Option(help="Repeatable.")] = None,
) -> None:
    """Remove what `cocomem install` added."""
    _install_or_uninstall(agent, profile, install=False)


def _install_or_uninstall(agent: str, profiles: list[Path] | None, *, install: bool) -> None:
    from cocomem.integrations import claude_code, codex

    paths = _paths()
    targets = [p.expanduser() for p in profiles or []]
    if not targets:
        settings = _settings(paths)
        for source in settings.sources:
            if source.agent != agent:
                continue
            root = Path(os.path.expanduser(source.root))
            targets.append(root.parent if agent == "claude-code" else root)
    if agent not in ("claude-code", "codex"):
        typer.echo("The agent must be claude-code or codex.", err=True)
        raise typer.Exit(ops.EXIT_USAGE)
    if not targets:
        typer.echo(f"No {agent} source is set up. Give --profile <folder>.", err=True)
        raise typer.Exit(ops.EXIT_USAGE)
    module = claude_code if agent == "claude-code" else codex
    for target in targets:
        done = module.install(target) if install else module.uninstall(target)
        for line in done or [f"nothing to do in {target}"]:
            typer.echo(line)


# --- sources and exclusions --------------------------------------------------------------


@sources_app.command("list")
def sources_list() -> None:
    """Show the sources."""
    settings = _settings(_paths())
    for s in settings.sources:
        state = "enabled " if s.enabled else "disabled"
        typer.echo(f"{s.name:<24} {s.agent:<12} {state} {s.root}")


@sources_app.command("add")
def sources_add(
    name: Annotated[str, typer.Argument(help="A short name.")],
    agent: Annotated[str, typer.Argument(help="claude-code or codex.")],
    root: Annotated[str, typer.Argument(help="A profile's projects folder, or the Codex home.")],
) -> None:
    """Add a source."""
    paths = _paths()
    settings = _settings(paths)
    settings.sources.append(Source(name=name, agent=agent, root=root))
    _save(paths, settings)


@sources_app.command("remove")
def sources_remove(name: str) -> None:
    """Remove a source. Its sessions leave the index."""
    paths = _paths()
    settings = _settings(paths)
    _find_source(settings, name)
    settings.sources = [s for s in settings.sources if s.name != name]
    _save(paths, settings)


@sources_app.command("enable")
def sources_enable(name: str) -> None:
    """Index a source again."""
    paths = _paths()
    settings = _settings(paths)
    _find_source(settings, name).enabled = True
    _save(paths, settings)


@sources_app.command("disable")
def sources_disable(name: str) -> None:
    """Stop indexing a source. Its sessions leave the index."""
    paths = _paths()
    settings = _settings(paths)
    _find_source(settings, name).enabled = False
    _save(paths, settings)


def _find_source(settings: Settings, name: str) -> Source:
    for s in settings.sources:
        if s.name == name:
            return s
    typer.echo(f"There is no source named {name!r}.", err=True)
    raise typer.Exit(ops.EXIT_USAGE)


def _save(paths: Paths, settings: Settings) -> None:
    try:
        save_settings(paths, settings)
    except SettingsError as e:
        typer.echo(str(e), err=True)
        raise typer.Exit(ops.EXIT_USAGE) from None
    typer.echo("Saved. The index updates on the next cocomem command.")


_EXCLUDE_KINDS = ("path", "project", "session")


def _exclude_edit(kind: str, value: str, *, add: bool) -> None:
    if kind not in _EXCLUDE_KINDS:
        typer.echo("The kind must be path, project or session.", err=True)
        raise typer.Exit(ops.EXIT_USAGE)
    paths = _paths()
    settings = _settings(paths)
    ex = settings.exclude
    values = {"path": list(ex.paths), "project": list(ex.projects), "session": list(ex.sessions)}
    if add and value not in values[kind]:
        values[kind].append(value)
    if not add:
        if value not in values[kind]:
            typer.echo(f"{value!r} is not excluded.", err=True)
            raise typer.Exit(ops.EXIT_USAGE)
        values[kind].remove(value)
    settings.exclude = ExcludeSpec(
        paths=tuple(values["path"]),
        projects=tuple(values["project"]),
        sessions=tuple(values["session"]),
    )
    _save(paths, settings)


@exclude_app.command("add")
def exclude_add(
    kind: Annotated[str, typer.Argument(help="path, project or session.")],
    value: Annotated[
        str, typer.Argument(help="A glob on the working directory, a project id, or a session id.")
    ],
) -> None:
    """Stop indexing some sessions. The session files are not touched."""
    _exclude_edit(kind, value, add=True)


@exclude_app.command("remove")
def exclude_remove(kind: str, value: str) -> None:
    """Index them again."""
    _exclude_edit(kind, value, add=False)


@exclude_app.command("list")
def exclude_list() -> None:
    """Show the exclusions."""
    ex = _settings(_paths()).exclude
    for kind, values in (("path", ex.paths), ("project", ex.projects), ("session", ex.sessions)):
        for value in values:
            typer.echo(f"{kind:<8} {value}")


# --- daemon and maintenance --------------------------------------------------------------


@app.command()
def status() -> None:
    """Show the daemon, the sources, and what is indexed."""
    from cocomem import discovery
    from cocomem.daemon import client

    paths = _paths()
    settings = _settings(paths)
    try:
        st = client.status(paths)
    except Exception as e:  # noqa: BLE001
        typer.echo(f"The daemon is not reachable: {e}", err=True)
        raise typer.Exit(ops.EXIT_ERROR) from None
    typer.echo(f"daemon: {st.phase}" + (" (login service)" if is_supervised(settings) else ""))
    for s in st.sources:
        typer.echo(
            f"  {s.name:<24} {s.agent:<12} {s.root}" + (f"  ERROR: {s.error}" if s.error else "")
        )
    typer.echo("indexed: " + ", ".join(f"{n:,} {t}" for t, n in st.counts.items()))
    duplicates = discovery.duplicate_session_ids(settings.enabled_specs())
    if duplicates:
        typer.echo(f"note: {len(duplicates)} session ids are in more than one source.")
    for line in st.errors[-10:]:
        typer.echo(f"  failed: {line}")


@app.command()
def reindex() -> None:
    """Throw the index away and build it again from the session files."""
    from cocomem.daemon import client

    paths = _paths()
    _settings(paths)
    try:
        client.request_rebuild(paths)
    except Exception as e:  # noqa: BLE001
        typer.echo(f"Reindex failed: {e}", err=True)
        raise typer.Exit(ops.EXIT_ERROR) from None
    _wait_until_live(paths)


@app.command()
def doctor(
    file: Annotated[
        Path | None, typer.Option(help="Parse one session file and show what it would give.")
    ] = None,
    agent: Annotated[str, typer.Option(help="The agent of --file.")] = "claude-code",
) -> None:
    """Check the setup and report problems."""
    from cocomem import doctor as doctor_mod

    if file is not None:
        typer.echo(doctor_mod.inspect_file(file, agent))
        return
    ok, text = doctor_mod.run_checks(get_paths(), free_threaded=_is_free_threaded())
    typer.echo(text)
    if not ok:
        raise typer.Exit(ops.EXIT_ERROR)


@daemon_app.command("status")
def daemon_status() -> None:
    """Whether the daemon runs, and its phase."""
    status()


@daemon_app.command("stop")
def daemon_stop() -> None:
    """Stop the daemon. It starts again on the next cocomem command."""
    from cocomem.daemon import client

    paths = _paths()
    settings = _settings(paths)
    if is_supervised(settings):
        typer.echo(
            "The daemon runs as a login service, which would start it again. "
            "Use `cocomem daemon restart`, or `cocomem daemon uninstall` to remove the service.",
            err=True,
        )
        raise typer.Exit(ops.EXIT_USAGE)
    stopped = client.stop_running_daemon(paths)
    typer.echo("Stopped." if stopped else "The daemon was not running.")


@daemon_app.command("restart")
def daemon_restart() -> None:
    """Stop the daemon and start it again."""
    from cocomem.daemon import client

    paths = _paths()
    _settings(paths)
    try:
        client.restart_daemon(paths)
    except Exception as e:  # noqa: BLE001
        typer.echo(f"Restart failed: {e}", err=True)
        raise typer.Exit(ops.EXIT_ERROR) from None
    typer.echo("Restarted.")


def _daemon_install(paths: Paths) -> None:
    from cocomem.daemon import service

    try:
        for line in service.install_service(paths):
            typer.echo(f"  {line}")
    except Exception as e:  # noqa: BLE001
        typer.echo(f"Could not install the login service: {e}", err=True)


@daemon_app.command("install")
def daemon_install() -> None:
    """Run the daemon at login, as a launchd agent or a systemd user service."""
    paths = _paths()
    _settings(paths)
    _daemon_install(paths)


@daemon_app.command("uninstall")
def daemon_uninstall() -> None:
    """Remove the login service."""
    from cocomem.daemon import service

    paths = _paths()
    _settings(paths)
    for line in service.uninstall_service(paths):
        typer.echo(line)


@app.command("run-daemon", hidden=True)
def run_daemon_command() -> None:
    """Run the daemon in the foreground. Started by the client or a login service."""
    from cocomem.daemon.server import run_daemon

    run_daemon()


@app.command()
def mcp() -> None:
    """Run the MCP server on stdio."""
    from cocomem import mcp_server

    asyncio.run(mcp_server.serve())


@app.command()
def version() -> None:
    """Print the version."""
    typer.echo(__version__)
