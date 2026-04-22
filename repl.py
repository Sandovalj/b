from __future__ import annotations

import shlex
from datetime import datetime
from pathlib import Path

from prompt_toolkit import PromptSession
from prompt_toolkit.completion import (
    Completer, Completion, CompleteEvent, PathCompleter, WordCompleter,
)
from prompt_toolkit.document import Document
from prompt_toolkit.history import FileHistory
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.progress import BarColumn, MofNCompleteColumn, Progress, SpinnerColumn, TextColumn
from rich.rule import Rule
from rich.table import Table

import config as cfg
from core.analyzer import Analyzer
from core.ingestor import Ingestor
from core.query import QueryEngine
from core.workspace import Workspace
from models.schema import (
    AssumptionCategory, Confidence, Severity, SystemProfile,
)

console = Console()

_COMMANDS = ["ingest", "systems", "assumptions", "tensions", "ask", "annotate", "forget", "help", "quit", "exit", "q"]

# Commands that accept --system <name>
_SYSTEM_FLAG_CMDS = {"assumptions", "tensions", "ask", "annotate", "forget"}


class _BCompleter(Completer):
    """Context-aware completer: commands, paths for ingest, system names for --system / forget."""

    def __init__(self, ws: Workspace) -> None:
        self._ws   = ws
        self._cmd  = WordCompleter(_COMMANDS, sentence=True)
        self._path = PathCompleter(expanduser=True)

    def _system_ids(self) -> list[str]:
        try:
            return [s.id for s in self._ws.get_systems()]
        except Exception:
            return []

    def get_completions(self, document: Document, complete_event: CompleteEvent):
        text  = document.text_before_cursor
        parts = text.split()

        # Still typing the command name
        if not parts or (len(parts) == 1 and not text.endswith(" ")):
            yield from self._cmd.get_completions(document, complete_event)
            return

        cmd = parts[0]

        # Path completion for ingest <path>
        if cmd == "ingest":
            # only complete the path token (second positional, not after --system)
            if "--system" not in parts and (len(parts) <= 2 and not (len(parts) == 2 and text.endswith(" "))):
                arg = parts[1] if len(parts) == 2 else ""
                fake = Document(arg, len(arg))
                yield from self._path.get_completions(fake, complete_event)
                return

        # System name completion: after --system flag, or as first arg of forget/annotate
        if cmd in _SYSTEM_FLAG_CMDS:
            # completing the value right after --system
            if len(parts) >= 2 and parts[-2] == "--system" and not text.endswith(" "):
                partial = parts[-1]
                for sid in self._system_ids():
                    if sid.startswith(partial):
                        yield Completion(sid, start_position=-len(partial))
                return
            # after "--system " (with trailing space)
            if text.endswith(" ") and parts[-1] == "--system":
                for sid in self._system_ids():
                    yield Completion(sid)
                return
            # forget / annotate: first positional arg is the system name
            if cmd in {"forget", "annotate"} and "--system" not in parts:
                if len(parts) == 1 and text.endswith(" "):
                    for sid in self._system_ids():
                        yield Completion(sid)
                    return
                if len(parts) == 2 and not text.endswith(" "):
                    partial = parts[1]
                    for sid in self._system_ids():
                        if sid.startswith(partial):
                            yield Completion(sid, start_position=-len(partial))
                    return


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def run(conf: dict) -> None:
    ws_path = Path(conf["workspace"]["path"]).expanduser()
    history_path = ws_path / "history"

    ws       = Workspace(conf)
    ing      = Ingestor(conf)
    analyzer = Analyzer(ws, conf)
    qe       = QueryEngine(ws, conf)

    session: PromptSession = PromptSession(
        history=FileHistory(str(history_path)),
        completer=_BCompleter(ws),
        bottom_toolbar=lambda: (
            f" B  |  workspace: {ws_path}  "
            f"|  model: {conf['models']['ingestion']}"
        ),
        complete_while_typing=True,
    )

    console.print(Panel(
        "[bold]B[/bold] — architectural intelligence beneath the surface\n"
        "Type [cyan]help[/cyan] for available commands.",
        box=box.ROUNDED,
    ))

    while True:
        try:
            raw = session.prompt("b> ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print("\n[dim]bye[/dim]")
            break

        if not raw:
            continue

        try:
            parts = shlex.split(raw)
        except ValueError as e:
            console.print(f"[red]Parse error: {e}[/red]")
            continue

        cmd, *args = parts
        cmd = cmd.lower()

        if cmd in ("quit", "exit", "q"):
            console.print("[dim]bye[/dim]")
            break
        elif cmd == "help":
            _cmd_help()
        elif cmd == "ingest":
            _cmd_ingest(args, ing, analyzer, ws, conf)
        elif cmd == "systems":
            _cmd_systems(ws)
        elif cmd == "assumptions":
            _cmd_assumptions(args, ws)
        elif cmd == "tensions":
            _cmd_tensions(args, ws)
        elif cmd == "ask":
            _cmd_ask(args, qe, ws)
        elif cmd == "annotate":
            _cmd_annotate(args, analyzer, ws)
        elif cmd == "forget":
            _cmd_forget(args, ws)
        else:
            console.print(f"[red]Unknown command:[/red] {cmd}  (type [cyan]help[/cyan])")

    ws.close()


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def _cmd_help() -> None:
    table = Table(box=box.SIMPLE_HEAD, show_header=False, padding=(0, 2))
    table.add_column("command", style="cyan", no_wrap=True)
    table.add_column("description")
    for cmd, desc in [
        ("ingest <path> [--system <name>]",           "Ingest a codebase, extract assumptions + cultural signals"),
        ("systems",                                    "List all ingested systems"),
        ("assumptions [--system <n>] [--category <c>] [--confidence <c>]", "Show extracted assumptions"),
        ("tensions [--system <n>] [--severity <s>] [--summary]", "Show tensions, grouped by system pair"),
        ("ask [--system <n>] <question>",              "Ask a natural language question about ingested systems"),
        ("annotate [--system <n>]",                    "Annotate and refine an assumption with domain knowledge"),
        ("forget <system>",                            "Remove a system and all its records from the workspace"),
        ("help",                                       "Show this message"),
        ("quit / exit / q",                            "Exit B"),
    ]:
        table.add_row(cmd, desc)
    console.print(table)


def _cmd_ingest(args: list[str], ing: Ingestor, analyzer: Analyzer, ws: Workspace, conf: dict) -> None:
    path_arg: str | None = None
    system_name: str | None = None

    i = 0
    while i < len(args):
        if args[i] == "--system" and i + 1 < len(args):
            system_name = args[i + 1]
            i += 2
        elif path_arg is None and not args[i].startswith("-"):
            path_arg = args[i]
            i += 1
        else:
            i += 1

    if not path_arg:
        console.print("[red]Usage: ingest <path> [--system <name>][/red]")
        return

    root = Path(path_arg).expanduser().resolve()
    if not root.exists():
        console.print(f"[red]Path not found: {root}[/red]")
        return

    if system_name is None:
        system_name = root.name

    console.print(Rule(f"[bold]Ingesting[/bold] [cyan]{root}[/cyan]"))
    console.print(f"  system : [green]{system_name}[/green]")

    # Walk or score depending on whether path is a file or directory
    with console.status("[dim]Scanning files…[/dim]"):
        if root.is_file():
            scored = [ing.score(root)]
        elif root.is_dir():
            scored = ing.prepare(root)
        else:
            console.print(f"[red]Not a file or directory: {root}[/red]")
            return

    if not scored:
        console.print("[yellow]No eligible files found.[/yellow]")
        return

    # Skip files already ingested for this system
    already_ingested = ws.get_ingested_file_paths(system_name)
    skipped = 0
    to_process = []
    for sf in scored:
        if str(sf.path) in already_ingested:
            skipped += 1
        else:
            to_process.append(sf)

    if skipped:
        console.print(f"  [dim]{skipped} file(s) already ingested — skipping[/dim]")
    if not to_process:
        console.print("[yellow]Nothing new to ingest.[/yellow]")
        return

    console.print(f"  [dim]{len(to_process)} file(s) to analyze[/dim]\n")

    all_assumptions:      list = []
    all_cultural_signals: list = []

    workers = conf.get("ingestion", {}).get("parallel_workers", 3)

    def _analyze_one(sf):
        chunks = ing.chunk(sf.path)
        assumptions, cultural_signals = analyzer.analyze_file(chunks, system_name)
        return sf.path, assumptions, cultural_signals

    from concurrent.futures import ThreadPoolExecutor, as_completed

    with Progress(
        SpinnerColumn(),
        TextColumn("[progress.description]{task.description}"),
        BarColumn(),
        MofNCompleteColumn(),
        console=console,
        transient=True,
    ) as progress:
        task = progress.add_task(f"Analyzing… (workers: {workers})", total=len(to_process))

        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(_analyze_one, sf): sf for sf in to_process}
            for future in as_completed(futures):
                sf = futures[future]
                try:
                    path, assumptions, cultural_signals = future.result()
                except Exception as e:
                    console.print(f"[red]Error analyzing {sf.path.name}:[/red] {e}")
                    progress.advance(task)
                    continue

                for a in assumptions:
                    ws.write_assumption(a)
                for cs in cultural_signals:
                    ws.write_cultural_signal(cs)

                ws.mark_file_ingested(system_name, str(path))
                all_assumptions.extend(assumptions)
                all_cultural_signals.extend(cultural_signals)
                progress.update(task, description=f"[dim]{sf.path.name[:40]}[/dim]")
                progress.advance(task)

    # Persist system profile (write_system merges with existing record)
    languages = sorted({sf.path.suffix.lstrip(".") or "unknown" for sf in to_process})
    profile = SystemProfile(
        id=system_name,
        name=system_name,
        path=str(root),
        ingested_at=datetime.utcnow(),
        file_count=len(to_process),
        languages=languages,
        assumptions=[a.id for a in all_assumptions],
        cultural_signals=[cs.id for cs in all_cultural_signals],
        summary=f"Ingested {len(to_process)} files from {root}",
    )
    ws.write_system(profile)

    # Tension scan across all new assumptions
    with console.status("[dim]Scanning for tensions…[/dim]"):
        tensions = analyzer.scan_tensions(all_assumptions)
    for t in tensions:
        ws.write_tension(t)

    # Summary table
    console.print()
    summary = Table(box=box.SIMPLE_HEAD, show_header=False)
    summary.add_column("metric", style="dim")
    summary.add_column("value",  style="bold")
    summary.add_row("files analyzed",    str(len(to_process)))
    if skipped:
        summary.add_row("files skipped",  f"[dim]{skipped}[/dim]")
    summary.add_row("assumptions",       str(len(all_assumptions)))
    summary.add_row("cultural signals",  str(len(all_cultural_signals)))
    summary.add_row("tensions detected", str(len(tensions)))
    console.print(summary)
    console.print(f"\n[green]Ingestion complete.[/green]  system: [cyan]{system_name}[/cyan]\n")


def _cmd_systems(ws: Workspace) -> None:
    systems = ws.get_systems()
    if not systems:
        console.print("[dim]No systems ingested yet.[/dim]")
        return

    table = Table(title=f"Systems ({len(systems)})", box=box.SIMPLE_HEAD, expand=True)
    table.add_column("ID",          style="cyan")
    table.add_column("Files",       style="dim",  width=6)
    table.add_column("Languages",   style="dim")
    table.add_column("Assumptions",              width=11)
    table.add_column("Signals",                  width=8)
    table.add_column("Ingested")

    for s in systems:
        table.add_row(
            s.id,
            str(s.file_count),
            ", ".join(s.languages),
            str(len(s.assumptions)),
            str(len(s.cultural_signals)),
            s.ingested_at.strftime("%Y-%m-%d %H:%M"),
        )
    console.print(table)


def _cmd_assumptions(args: list[str], ws: Workspace) -> None:
    system     = None
    category   = None
    confidence = None

    i = 0
    while i < len(args):
        if args[i] == "--system" and i + 1 < len(args):
            system = args[i + 1]; i += 2
        elif args[i] == "--category" and i + 1 < len(args):
            try:
                category = AssumptionCategory(args[i + 1].lower())
            except ValueError:
                console.print(f"[red]Invalid category:[/red] {args[i+1]}")
                return
            i += 2
        elif args[i] == "--confidence" and i + 1 < len(args):
            try:
                confidence = Confidence(args[i + 1].lower())
            except ValueError:
                console.print(f"[red]Invalid confidence:[/red] {args[i+1]}")
                return
            i += 2
        else:
            i += 1

    assumptions = ws.get_assumptions(system=system, category=category, confidence=confidence)
    if not assumptions:
        console.print("[dim]No assumptions found.[/dim]")
        return

    table = Table(title=f"Assumptions ({len(assumptions)})", box=box.SIMPLE_HEAD, expand=True)
    table.add_column("System",     style="dim",    width=16)
    table.add_column("Category",   style="cyan",   width=12)
    table.add_column("Confidence", style="yellow", width=11)
    table.add_column("Statement",  ratio=1)

    for a in assumptions:
        conf_style = {"strong": "green", "inferred": "yellow", "speculative": "dim"}.get(
            a.confidence.value, "white"
        )
        table.add_row(
            a.system,
            a.category.value,
            f"[{conf_style}]{a.confidence.value}[/{conf_style}]",
            a.statement,
        )
    console.print(table)


def _cmd_tensions(args: list[str], ws: Workspace) -> None:
    system   = None
    severity = None
    summary  = False

    i = 0
    while i < len(args):
        if args[i] == "--system" and i + 1 < len(args):
            system = args[i + 1]; i += 2
        elif args[i] == "--severity" and i + 1 < len(args):
            try:
                severity = Severity(args[i + 1].lower())
            except ValueError:
                console.print(f"[red]Invalid severity:[/red] {args[i+1]}")
                return
            i += 2
        elif args[i] == "--summary":
            summary = True; i += 1
        else:
            i += 1

    tensions = ws.get_tensions(system=system, severity=severity)
    if not tensions:
        console.print("[dim]No tensions found.[/dim]")
        return

    if summary:
        _tensions_summary(tensions)
        return

    # Group by system pair for readability
    from collections import defaultdict
    pairs: dict[tuple[str, str], list] = defaultdict(list)
    for t in tensions:
        pair = (t.system_a, t.system_b)
        pairs[pair].append(t)

    for (sys_a, sys_b), group in sorted(pairs.items()):
        label = f"{sys_a} ↔ {sys_b}" if sys_a != sys_b else f"{sys_a} (intra)"
        table = Table(
            title=f"[dim]{label}[/dim]  [bold]{len(group)}[/bold] tension(s)",
            box=box.SIMPLE_HEAD, expand=True,
        )
        table.add_column("Type",      style="magenta", width=12)
        table.add_column("Severity",  style="yellow",  width=9)
        table.add_column("Statement", ratio=1)

        sev_order = {"high": 0, "medium": 1, "low": 2}
        for t in sorted(group, key=lambda x: sev_order.get(x.severity.value, 9)):
            sev_style = {"high": "red", "medium": "yellow", "low": "dim"}.get(t.severity.value, "white")
            table.add_row(
                t.tension_type.value,
                f"[{sev_style}]{t.severity.value}[/{sev_style}]",
                t.statement,
            )
        console.print(table)

    console.print(f"[dim]Total: {len(tensions)} tension(s) across {len(pairs)} system pair(s)[/dim]\n")


def _tensions_summary(tensions: list) -> None:
    """High-level view: one row per system pair with counts by severity."""
    from collections import defaultdict
    pairs: dict[tuple[str, str], dict] = defaultdict(lambda: {"high": 0, "medium": 0, "low": 0, "total": 0})
    for t in tensions:
        key = (t.system_a, t.system_b)
        pairs[key][t.severity.value] += 1
        pairs[key]["total"] += 1

    table = Table(title="Tensions — summary", box=box.SIMPLE_HEAD, expand=True)
    table.add_column("System pair",          style="cyan")
    table.add_column("Total",  style="bold", width=6)
    table.add_column("High",   style="red",  width=6)
    table.add_column("Medium", style="yellow", width=7)
    table.add_column("Low",    style="dim",  width=5)

    for (sys_a, sys_b), counts in sorted(pairs.items(), key=lambda x: -x[1]["total"]):
        label = f"{sys_a} ↔ {sys_b}" if sys_a != sys_b else f"{sys_a} (intra)"
        table.add_row(
            label,
            str(counts["total"]),
            str(counts["high"]) if counts["high"] else "—",
            str(counts["medium"]) if counts["medium"] else "—",
            str(counts["low"]) if counts["low"] else "—",
        )
    console.print(table)


def _cmd_ask(args: list[str], qe: QueryEngine, ws: Workspace) -> None:
    explicit_system: str | None = None
    question_parts: list[str] = []

    i = 0
    while i < len(args):
        if args[i] == "--system" and i + 1 < len(args):
            explicit_system = args[i + 1]
            i += 2
        else:
            question_parts.append(args[i])
            i += 1

    question = " ".join(question_parts).strip()
    if not question:
        console.print("[red]Usage: ask [--system <name>] <question>[/red]")
        return

    # Auto-detect system scope from question text when --system is not given
    system = explicit_system
    scope_note = ""
    if system is None:
        known = [s.id for s in ws.get_systems()]
        q_lower = question.lower()
        matches = [sid for sid in known if sid.lower() in q_lower]
        if len(matches) == 1:
            system = matches[0]
            scope_note = f"  [dim]auto-detected scope: [cyan]{system}[/cyan] (use --system to override)[/dim]\n"
        elif len(matches) > 1:
            scope_note = f"  [dim]multiple systems detected ({', '.join(matches)}) — searching across all[/dim]\n"
        # else: no system name in question, search all

    scope_label = f" [dim](scope: {system})[/dim]" if system else " [dim](all systems)[/dim]"
    console.print(Rule(f"[bold]Ask[/bold]{scope_label}"))
    console.print(f"  [dim]{question}[/dim]")
    if scope_note:
        console.print(scope_note, end="")
    else:
        console.print()

    with console.status(f"[green]Thinking with {qe._model}…[/green]"):
        result = qe.ask(question, system=system)

    # Confidence colour
    conf_style = {"strong": "green", "inferred": "yellow", "speculative": "dim"}.get(
        result.confidence, "white"
    )

    from rich.markdown import Markdown
    from rich import box as rbox
    from rich.panel import Panel

    console.print(Panel(
        result.answer,
        title=f"[{conf_style}]{result.confidence}[/{conf_style}] confidence",
        box=rbox.ROUNDED,
        padding=(1, 2),
    ))

    if result.basis:
        console.print("\n[dim]Grounded in:[/dim]")
        for b in result.basis:
            console.print(f"  [dim]· {b}[/dim]")

    if result.gaps:
        console.print(f"\n[yellow]Gaps:[/yellow] {result.gaps}")

    evidence_counts = (
        f"[dim]{len(result.assumptions_used)} assumptions · "
        f"{len(result.signals_used)} signals · "
        f"{len(result.tensions_used)} tensions retrieved[/dim]"
    )
    console.print(f"\n{evidence_counts}\n")


def _cmd_annotate(args: list[str], analyzer: Analyzer, ws: Workspace) -> None:
    system: str | None = None
    i = 0
    while i < len(args):
        if args[i] == "--system" and i + 1 < len(args):
            system = args[i + 1]; i += 2
        else:
            i += 1

    assumptions = ws.get_assumptions(system=system)
    if not assumptions:
        msg = f"No assumptions found" + (f" for system '{system}'" if system else "") + "."
        console.print(f"[dim]{msg}[/dim]")
        return

    console.print(Rule("[bold]Annotate[/bold]"))
    if system:
        console.print(f"  system: [cyan]{system}[/cyan]\n")

    # Show numbered list
    table = Table(box=box.SIMPLE_HEAD, expand=True, show_header=True)
    table.add_column("#",          style="dim",    width=4)
    table.add_column("System",     style="dim",    width=16)
    table.add_column("Category",   style="cyan",   width=12)
    table.add_column("Confidence", style="yellow", width=11)
    table.add_column("Statement",  ratio=1)
    for idx, a in enumerate(assumptions, 1):
        conf_style = {"strong": "green", "inferred": "yellow", "speculative": "dim"}.get(
            a.confidence.value, "white"
        )
        table.add_row(
            str(idx),
            a.system,
            a.category.value,
            f"[{conf_style}]{a.confidence.value}[/{conf_style}]",
            a.statement,
        )
    console.print(table)

    while True:
        console.print("Pick an assumption to annotate (number, or Enter to cancel):")
        try:
            raw = input("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not raw:
            return
        try:
            idx = int(raw) - 1
            if not (0 <= idx < len(assumptions)):
                console.print(f"[red]Enter a number between 1 and {len(assumptions)}.[/red]")
                continue
        except ValueError:
            console.print("[red]Enter a number.[/red]")
            continue

        target = assumptions[idx]
        console.print(f"\n  [bold cyan]#{idx + 1}[/bold cyan] [{target.category.value}] {target.statement}")
        console.print(f"  [dim]confidence: {target.confidence.value}[/dim]\n")
        console.print("Your annotation (what you know that B missed or got wrong):")
        try:
            annotation = input("  > ").strip()
        except (EOFError, KeyboardInterrupt):
            console.print()
            return
        if not annotation:
            console.print("[dim]No annotation entered — skipping.[/dim]")
            continue

        # Persist annotation before LLM call
        ws.write_annotation(target.id, annotation, target_type="assumption")
        console.print("  [dim]Annotation stored.[/dim]")

        from pathlib import Path as _Path
        root = _Path(target.evidence[0].file).parent if target.evidence else _Path(".")

        with console.status("[green]Re-analyzing with annotation…[/green]"):
            refined, tension = analyzer.refine(target, annotation, root)

        if refined:
            ws.write_assumption(refined)
            conf_style = {"strong": "green", "inferred": "yellow", "speculative": "dim"}.get(
                refined.confidence.value, "white"
            )
            console.print(f"\n  [bold]Refined assumption[/bold] [{conf_style}]{refined.confidence.value}[/{conf_style}]:")
            console.print(f"  {refined.statement}")
            console.print(f"  [dim]demands_from: {', '.join(refined.demands_from) or '—'}[/dim]")
        else:
            console.print("  [dim]LLM did not produce a refined assumption.[/dim]")

        if tension:
            ws.write_tension(tension)
            sev_style = {"high": "red", "medium": "yellow", "low": "dim"}.get(tension.severity.value, "white")
            console.print(f"\n  [bold]Tension detected[/bold] [{sev_style}]{tension.severity.value}[/{sev_style}] / {tension.tension_type.value}:")
            console.print(f"  {tension.statement}")
        else:
            console.print("  [dim]No tension from this annotation.[/dim]")

        console.print()
        console.print("Annotate another? (number, or Enter to finish):")


def _cmd_forget(args: list[str], ws: Workspace) -> None:
    system = args[0] if args else None
    if not system:
        console.print("[red]Usage: forget <system-name>[/red]")
        return

    systems = {s.id for s in ws.get_systems()}
    if system not in systems:
        console.print(f"[red]System not found:[/red] {system}")
        console.print(f"  Known systems: {', '.join(sorted(systems)) or '(none)'}")
        return

    console.print(f"[yellow]This will permanently delete[/yellow] system [cyan]{system}[/cyan] and all its records.")
    console.print("Type the system name to confirm, or Enter to cancel:")
    try:
        confirm = input("  > ").strip()
    except (EOFError, KeyboardInterrupt):
        console.print("\n[dim]Cancelled.[/dim]")
        return

    if confirm != system:
        console.print("[dim]Cancelled.[/dim]")
        return

    with console.status(f"[red]Deleting {system}…[/red]"):
        ws.delete_system(system)

    console.print(f"[green]Done.[/green] System [cyan]{system}[/cyan] removed.\n")
