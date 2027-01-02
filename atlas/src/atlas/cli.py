"""The `atlas` command line.

atlas search "query" --path ~/code/ignite
atlas stats --path ~/code/ignite
atlas issues --repo pytorch/ignite
atlas commits --repo pytorch/ignite
atlas init-db
atlas check-site https://atlas-example.onrender.com
atlas index --path ~/code/ignite --repo pytorch/ignite
atlas find "event handlers" --repo pytorch/ignite
atlas issue-stats --repo pytorch/ignite
atlas worker
atlas scheduler
atlas sync pytorch/ignite
atlas jobs
atlas notifier
atlas relay
atlas digest --day 2026-11-19
atlas retention --dry-run
atlas llm "What is an event in a training loop?" --stream
atlas llm-usage
atlas fit --email ada@example.com --repo pytorch/ignite --limit 5
atlas embed --repo pytorch/ignite
atlas ask "How do I stop training early?" --repo pytorch/ignite
atlas agent 3991 --email ada@example.com --repo pytorch/ignite
atlas agent-worker
atlas mcp --repo pytorch/ignite
atlas sandbox script.py --repo pytorch/ignite
atlas eval --cases ../evals/ignite.jsonl --thresholds ../evals/thresholds.json
atlas eval-agent --clone ../../ignite --email ada@example.com --repeat 3 --report report.json
atlas eval-report after.json --against before.json
atlas replay 12 --clone ../../ignite
"""

import argparse
import asyncio
import difflib
import json
import logging
import re
import sys
import textwrap
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import redis
from alembic import command as alembic_command
from alembic.config import Config as AlembicConfig
from sqlalchemy import Engine, create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session, sessionmaker

from atlas import answer, digest, evals, fit, gitrepo, issue_cache, storage, worker
from atlas.agent import evals as agent_evals
from atlas.agent import experiments, loop
from atlas.agent.briefs import as_markdown
from atlas.agent.codebase import Codebase, ProjectFiles
from atlas.agent.loop import AgentContext
from atlas.agent.mcp_server import serve
from atlas.agent.phases import guided, in_one_go
from atlas.agent.replay import replay
from atlas.agent.runs import (
    MODEL_SECONDS,
    NotIndexed,
    RunExists,
    RunLimits,
    TooManyRuns,
    claim_run,
    create_run,
    load_run,
)
from atlas.agent.toolbox import ToolBox
from atlas.agent.tools import code_tools, make_tools
from atlas.config import Settings
from atlas.embedding import embed_pending
from atlas.events import EventStream
from atlas.github import GitHubError, fetch_issues, fetch_recent_commits
from atlas.issue_cache import CachedIssues
from atlas.jobs import WorkerContext, create_job
from atlas.llm import ChatProvider, ChatRequest, ChatResult, LLMError, TextDelta, user
from atlas.llm.calls import cost_usd, make_chat, make_embeddings, record
from atlas.logs import configure_logging
from atlas.models import AgentRun, Issue, IssueFit, Job, LlmCall, Repo, RunStep, User
from atlas.notifier import run_notifier as run_notifier_loop
from atlas.outbox import run_relay as run_relay_loop
from atlas.personal_data import apply_retention
from atlas.queue import RedisQueue
from atlas.sandbox import Sandbox, SandboxError
from atlas.search import DEFAULT_EXTENSIONS, search
from atlas.site_check import check_site
from atlas.snapshots import SnapshotStore, make_s3_client
from atlas.stats import collect_stats
from atlas.timeouts import WORKER_LIMITS, hit_lock_timeout

DEFAULT_REPO = "pytorch/ignite"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="atlas", description="Explore a codebase.")
    commands = parser.add_subparsers(dest="command", required=True)

    search_parser = commands.add_parser("search", help="find lines containing a query")
    search_parser.add_argument("query", help="text to look for")
    search_parser.add_argument("--path", type=Path, default=Path("."), help="folder to search")
    search_parser.add_argument("-i", "--ignore-case", action="store_true")
    search_parser.add_argument("--regex", action="store_true", help="treat query as a regex")
    search_parser.add_argument("--limit", type=int, default=None, help="stop after N matches")
    search_parser.add_argument("--json", action="store_true", help="print results as JSON")
    search_parser.add_argument(
        "--ext",
        nargs="+",
        default=list(DEFAULT_EXTENSIONS),
        help="file extensions to include (default: .py .md .rst)",
    )

    stats_parser = commands.add_parser("stats", help="count files and lines by type")
    stats_parser.add_argument("--path", type=Path, default=Path("."), help="folder to measure")
    stats_parser.add_argument("--top", type=int, default=5, help="how many largest files to show")
    stats_parser.add_argument("--ext", nargs="+", default=list(DEFAULT_EXTENSIONS))

    issues_parser = commands.add_parser("issues", help="list open issues from GitHub")
    issues_parser.add_argument("--repo", default=DEFAULT_REPO, help="owner/name on GitHub")
    issues_parser.add_argument(
        "--label",
        action="append",
        help="issue label; repeat for several (default: good first issue)",
    )
    issues_parser.add_argument("--refresh", action="store_true", help="ignore the cached copy")
    issues_parser.add_argument(
        "--max-age", type=int, default=60, help="minutes a cached copy stays valid"
    )
    issues_parser.add_argument("--cache", type=Path, default=None, help="cache file location")
    issues_parser.add_argument("--json", action="store_true", help="print results as JSON")
    issues_parser.add_argument("--save", action="store_true", help="also store them in Postgres")

    commits_parser = commands.add_parser("commits", help="list recent commits from GitHub")
    commits_parser.add_argument("--repo", default=DEFAULT_REPO, help="owner/name on GitHub")
    commits_parser.add_argument("--limit", type=int, default=10, help="how many (1 to 100)")

    commands.add_parser("init-db", help="create or upgrade the database tables")

    check_parser = commands.add_parser("check-site", help="check a deployed Atlas from outside")
    check_parser.add_argument("url", help="for example https://atlas-example.onrender.com")

    admin_parser = commands.add_parser("make-admin", help="give a user the admin role")
    admin_parser.add_argument("--email", required=True)

    index_parser = commands.add_parser("index", help="store a codebase in Postgres")
    index_parser.add_argument("--path", type=Path, default=Path("."), help="folder to index")
    index_parser.add_argument("--repo", default=DEFAULT_REPO, help="name to store it under")
    index_parser.add_argument("--ext", nargs="+", default=list(DEFAULT_EXTENSIONS))

    find_parser = commands.add_parser("find", help="search by keyword, meaning or both")
    find_parser.add_argument("query", help="words to look for")
    find_parser.add_argument("--repo", default=DEFAULT_REPO)
    find_parser.add_argument("--limit", type=int, default=10)
    find_parser.add_argument(
        "--mode", choices=["keyword", "semantic", "hybrid"], default="keyword", help="lesson 6.6"
    )

    stats_db_parser = commands.add_parser("issue-stats", help="summarise stored issues")
    stats_db_parser.add_argument("--repo", default=DEFAULT_REPO)

    commands.add_parser("worker", help="run background jobs from the queue")
    commands.add_parser("scheduler", help="queue a sync of every repository, periodically")
    commands.add_parser("notifier", help="turn issue events into users' notifications")
    commands.add_parser("relay", help="publish events about agent runs (lesson 9.3)")

    llm_parser = commands.add_parser("llm", help="ask the configured language model")
    llm_parser.add_argument("prompt")
    llm_parser.add_argument("--system", default="", help="instructions for the model")
    llm_parser.add_argument("--max-tokens", type=int, default=1024)
    llm_parser.add_argument("--stream", action="store_true", help="print the answer as it comes")

    fit_parser = commands.add_parser("fit", help="score open issues against a user's skills")
    fit_parser.add_argument("--email", required=True)
    fit_parser.add_argument("--repo", default=DEFAULT_REPO)
    fit_parser.add_argument("--limit", type=int, default=None, help="score at most N issues")

    commands.add_parser("llm-usage", help="calls, tokens and cost per purpose, from the log")

    embed_parser = commands.add_parser("embed", help="embed a repository's pending chunks now")
    embed_parser.add_argument("--repo", default=DEFAULT_REPO)

    ask_parser = commands.add_parser("ask", help="answer a question from the indexed code")
    ask_parser.add_argument("question")
    ask_parser.add_argument("--repo", default=DEFAULT_REPO)

    agent_parser = commands.add_parser("agent", help="investigate an issue and watch it here")
    agent_parser.add_argument("issue_number", type=int)
    agent_parser.add_argument("--email", required=True, help="whose run it is")
    agent_parser.add_argument("--repo", default=DEFAULT_REPO)
    commands.add_parser("agent-worker", help="work on agent runs until stopped (lesson 8.3)")

    mcp_parser = commands.add_parser("mcp", help="offer the agent's tools to an MCP client")
    mcp_parser.add_argument("--repo", default=DEFAULT_REPO)

    sandbox_parser = commands.add_parser(
        "sandbox", help="run a Python script next to a project's files, cut off from the rest"
    )
    sandbox_parser.add_argument("script", type=Path)
    sandbox_parser.add_argument("--repo", default=DEFAULT_REPO)

    eval_parser = commands.add_parser("eval", help="measure retrieval and answers (lesson 6.8)")
    # evals/ sits next to atlas/ in the course repository; commands run from atlas/.
    eval_parser.add_argument("--cases", type=Path, default=Path("../evals/ignite.jsonl"))
    eval_parser.add_argument("--repo", default=DEFAULT_REPO)
    eval_parser.add_argument("--retrieval-only", action="store_true", help="no chat model")
    eval_parser.add_argument("--thresholds", type=Path, help="fail if a score is below these")
    eval_parser.add_argument("--hand-grades", type=Path, help="check the judge against these")
    eval_parser.add_argument("--report", type=Path, help="write every result here, as JSON")

    cases_parser = commands.add_parser(
        "eval-agent", help="let the agent work on issues whose answer is known (lesson 8.9)"
    )
    cases_parser.add_argument("--cases", type=Path, default=Path("../evals/agent_ignite.jsonl"))
    cases_parser.add_argument(
        "--split",
        choices=["tune", "held_out"],
        default="tune",
        help="held_out only for a final score: whoever looks at it often tunes to it",
    )
    cases_parser.add_argument("--only", nargs="+", default=[], help="ids of cases to run")
    cases_parser.add_argument("--repeat", type=int, default=1, help="runs of each case")
    cases_parser.add_argument("--clone", type=Path, required=True, help="the project")
    cases_parser.add_argument("--email", required=True, help="whose runs they are")
    cases_parser.add_argument("--repo", default=DEFAULT_REPO)
    cases_parser.add_argument("--check-cases", action="store_true", help="are the cases right?")
    cases_parser.add_argument(
        "--report", type=Path, help="write every result here, and go on with it if it exists"
    )
    cases_parser.add_argument(
        "--copy", type=int, metavar="RUN", help="start from the first steps of this run"
    )
    cases_parser.add_argument("--before", type=int, metavar="STEP", help="with --copy: up to here")

    report_parser = commands.add_parser(
        "eval-report", help="add up reports of eval-agent, and compare them (lesson 10.3)"
    )
    report_parser.add_argument("reports", type=Path, nargs="+")
    report_parser.add_argument("--against", type=Path, nargs="+", help="reports from before")
    report_parser.add_argument("--out", type=Path, help="write the sum of the reports here")

    replay_parser = commands.add_parser(
        "replay", help="ask today's tools what a saved run asked, and show what changed (10.8)"
    )
    replay_parser.add_argument("run_id", type=int)
    replay_parser.add_argument(
        "--with-sandbox", action="store_true", help="run its scripts, too: up to minutes each"
    )
    replay_parser.add_argument(
        "--clone", type=Path, help="take the files from this clone, not from the object storage"
    )

    retention_parser = commands.add_parser(
        "retention", help="delete personal data that has outlived its purpose"
    )
    retention_parser.add_argument(
        "--dry-run", action="store_true", help="only count what would be deleted"
    )

    digest_parser = commands.add_parser("digest", help="build every user's daily digest")
    digest_parser.add_argument(
        "--day",
        type=date.fromisoformat,
        default=None,
        help="the digest's date, YYYY-MM-DD (default: today, UTC); it covers the day before",
    )

    sync_parser = commands.add_parser("sync", help="queue a sync of one repository now")
    sync_parser.add_argument("repo", help="owner/name of a tracked repository")

    jobs_parser = commands.add_parser("jobs", help="list recent background jobs")
    jobs_parser.add_argument("--limit", type=int, default=20)

    return parser


def database_url() -> str | None:
    # Required for the database commands; read with the rest of the settings (lesson 4.2).
    return Settings().database_url


def worker_engine(url: str) -> Engine:
    # hide_parameters: a failed statement's error would otherwise quote every value in it,
    # and errors end up in logs (lesson 7.11).
    return create_engine(url, connect_args=WORKER_LIMITS, hide_parameters=True)


def open_database() -> Session | None:
    """A session on the configured database, or None after explaining what's missing."""
    url = database_url()
    if url is None:
        print(
            "atlas: set DATABASE_URL, for example "
            "postgresql+psycopg://atlas:atlas-dev-password@localhost:5432/atlas",
            file=sys.stderr,
        )
        return None
    return Session(worker_engine(url))


def folder_error(path: Path) -> int | None:
    """Print an error and return exit code 1 if path is not a folder."""
    if path.is_dir():
        return None
    print(f"atlas: not a folder: {path}", file=sys.stderr)
    return 1


def github_token() -> str | None:
    token = Settings().github_token
    return token.get_secret_value() if token is not None else None


def run_search(args: argparse.Namespace) -> int:
    error_code = folder_error(args.path)
    if error_code is not None:
        return error_code

    try:
        matches = search(
            args.path,
            args.query,
            ignore_case=args.ignore_case,
            use_regex=args.regex,
            extensions=tuple(args.ext),
            limit=args.limit,
        )
    except re.error as error:
        print(f"atlas: invalid regular expression: {error}", file=sys.stderr)
        return 1

    if args.json:
        records = [
            {"path": str(match.path), "line_number": match.line_number, "line": match.line}
            for match in matches
        ]
        print(json.dumps(records, indent=2))
        return 0

    for match in matches:
        print(f"{match.path}:{match.line_number}: {match.line}")

    # The count goes to stderr so `atlas search ... > results.txt` saves only the results.
    noun = "match" if len(matches) == 1 else "matches"
    print(f"{len(matches)} {noun}", file=sys.stderr)
    return 0


def run_stats(args: argparse.Namespace) -> int:
    error_code = folder_error(args.path)
    if error_code is not None:
        return error_code

    stats = collect_stats(args.path, tuple(args.ext), top=args.top)

    print(f"{'type':<6} {'files':>6} {'lines':>8}")
    for extension, totals in sorted(stats.totals_by_extension.items()):
        print(f"{extension:<6} {totals.files:>6} {totals.lines:>8}")

    print(f"\nLargest {len(stats.largest_files)} files:")
    for path, line_count in stats.largest_files:
        print(f"{line_count:>8}  {path}")
    return 0


def run_issues(args: argparse.Namespace) -> int:
    labels = tuple(args.label or ["good first issue"])
    cache_path = args.cache or issue_cache.default_cache_path(args.repo)
    now = datetime.now(UTC)

    cached = None if args.refresh else issue_cache.load(cache_path)
    max_age = timedelta(minutes=args.max_age)
    use_cache = cached is not None and cached.is_usable(args.repo, labels, now, max_age)

    if cached is not None and use_cache:
        issues = cached.issues
        minutes_old = int((now - cached.fetched_at).total_seconds() // 60)
        source = f"cached copy from {minutes_old} min ago"
    else:
        try:
            issues = asyncio.run(fetch_issues(args.repo, list(labels), token=github_token()))
        except GitHubError as error:
            print(f"atlas: {error}", file=sys.stderr)
            return 1
        issue_cache.save(cache_path, CachedIssues(args.repo, labels, now, issues))
        source = "GitHub"

    if args.save:
        session = open_database()
        if session is None:
            return 1
        with session, session.begin():
            stored = storage.save_issues(session, args.repo, issues)
        print(f"stored {stored} issues in the database", file=sys.stderr)

    if args.json:
        records = [
            {
                "number": issue.number,
                "title": issue.title,
                "url": issue.url,
                "labels": list(issue.labels),
                "created_at": issue.created_at.isoformat(),
            }
            for issue in issues
        ]
        print(json.dumps(records, indent=2))
    else:
        for issue in issues:
            age_days = (now - issue.created_at).days
            print(f"#{issue.number:<6} {age_days:>4}d  {issue.title}  [{', '.join(issue.labels)}]")

    noun = "issue" if len(issues) == 1 else "issues"
    print(f"{len(issues)} open {noun} from {source}", file=sys.stderr)
    return 0


def run_commits(args: argparse.Namespace) -> int:
    limit_is_valid = 1 <= args.limit <= 100
    if not limit_is_valid:
        print("atlas: --limit must be between 1 and 100", file=sys.stderr)
        return 1

    try:
        commits = asyncio.run(fetch_recent_commits(args.repo, args.limit, token=github_token()))
    except GitHubError as error:
        print(f"atlas: {error}", file=sys.stderr)
        return 1

    for commit in commits:
        day = commit.committed_at.strftime("%Y-%m-%d")
        print(f"{commit.sha}  {day}  {commit.author:<20}  {commit.summary}")
    return 0


# About a minute of trying: long enough to outlast a report, short enough for a deploy.
MIGRATION_ATTEMPTS = 10
MIGRATION_PAUSE_SECONDS = 5


def run_init_db() -> int:
    """Bring the database schema up to date by running every pending migration (lesson 4.13)."""
    url = database_url()
    if url is None:
        return 1 if open_database() is None else 0

    config = AlembicConfig()
    config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    for attempt in range(1, MIGRATION_ATTEMPTS + 1):
        if attempt > 1:
            # Lets the requests that queued up behind the last attempt go through.
            time.sleep(MIGRATION_PAUSE_SECONDS)
        try:
            alembic_command.upgrade(config, "head")
        except OperationalError as error:
            if not hit_lock_timeout(error):
                raise
            print(
                f"attempt {attempt} of {MIGRATION_ATTEMPTS}: a table is in use, stepping aside",
                file=sys.stderr,
            )
            continue
        print("database schema is up to date", file=sys.stderr)
        return 0
    print(
        "atlas: couldn't lock a table to migrate it; run init-db again to continue", file=sys.stderr
    )
    return 1


def run_check_site(args: argparse.Namespace) -> int:
    problems = asyncio.run(check_site(args.url))
    for problem in problems:
        print(f"problem: {problem}")
    if problems:
        return 1
    print(f"{args.url} is fine")
    return 0


def run_make_admin(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1

    with session, session.begin():
        user = session.scalar(select(User).where(User.email == args.email.lower()))
        if user is None:
            print(f"atlas: no user with email {args.email}", file=sys.stderr)
            return 1
        user.role = "admin"
    print(f"{args.email} is now an administrator", file=sys.stderr)
    return 0


def run_index(args: argparse.Namespace) -> int:
    error_code = folder_error(args.path)
    if error_code is not None:
        return error_code
    session = open_database()
    if session is None:
        return 1

    # One transaction: searches see either the old index or the complete new one.
    with session, session.begin():
        summary = storage.index_folder(session, args.repo, args.path, extensions=tuple(args.ext))
        # An evaluation has to know which version of the code searches show (lesson 10.2).
        repo = storage.get_or_create_repo(session, args.repo)
        repo.indexed_commit = gitrepo.clean_commit(args.path)
    print(
        f"indexed {summary.documents} files into {summary.chunks} chunks "
        f"({summary.skipped} skipped) as {args.repo}",
        file=sys.stderr,
    )
    return 0


def run_find(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1

    settings = Settings()
    query_vector = None
    if args.mode != "keyword":
        embedder = make_embeddings(settings)
        try:
            query_vector = embedder.embed([args.query], "query")[0]
        except LLMError as error:
            print(f"atlas: {error}", file=sys.stderr)
            return 1
    with session:
        hits = storage.search_chunks(
            session,
            args.repo,
            args.query,
            args.mode,
            query_vector,
            model=settings.embedding_model,
            limit=args.limit,
        )

    for hit in hits:
        where = f"{hit.path}:{hit.start_line}-{hit.end_line}"
        print(f"{where}  {hit.symbol or ''}  {hit.rank:.3f}  {hit.snippet[:80]}")
    noun = "chunk" if len(hits) == 1 else "chunks"
    print(f"{len(hits)} {noun}", file=sys.stderr)
    return 0


def worker_context() -> WorkerContext | None:
    """Everything the background commands need, or None after explaining what's missing."""
    settings = Settings()
    if settings.database_url is None:
        open_database()  # prints the explanation
        return None
    factory = sessionmaker(worker_engine(settings.database_url))
    redis_client = redis.Redis.from_url(settings.redis_url)
    snapshots = SnapshotStore(make_s3_client(settings), settings.snapshot_bucket)
    events = EventStream(redis_client)
    embedder = make_embeddings(settings)
    return WorkerContext(
        factory,
        RedisQueue(redis_client),
        settings,
        snapshots,
        events,
        embedder,
        chat=make_chat(settings),
    )


def run_worker() -> int:
    ctx = worker_context()
    if ctx is None:
        return 1
    configure_logging()
    logging.getLogger("atlas").info("worker started")
    worker.work(ctx, worker.stop_on_signals())
    return 0


def run_scheduler() -> int:
    ctx = worker_context()
    if ctx is None:
        return 1
    configure_logging()
    worker.run_scheduler(ctx, worker.stop_on_signals())
    return 0


def run_notifier() -> int:
    ctx = worker_context()
    if ctx is None:
        return 1
    configure_logging()
    run_notifier_loop(ctx.session_factory, ctx.events, worker.stop_on_signals())
    return 0


def run_relay() -> int:
    ctx = worker_context()
    if ctx is None:
        return 1
    configure_logging()
    run_relay_loop(ctx.session_factory, ctx.events.client, worker.stop_on_signals())
    return 0


def run_llm(args: argparse.Namespace) -> int:
    settings = Settings()
    chat = make_chat(settings)
    request = ChatRequest(
        messages=[user(args.prompt)],
        system=args.system,
        max_tokens=args.max_tokens,
        purpose="cli",
    )
    try:
        result = stream_to_stdout(chat, request) if args.stream else chat.complete(request)
    except LLMError as error:
        print(f"atlas: {error}", file=sys.stderr)
        return 1
    if not args.stream:
        print(result.text)

    cost = cost_usd(result)
    cost_text = "unknown cost" if cost is None else f"${cost}"
    print(
        f"{result.model} via {result.provider}: {result.input_tokens} tokens in, "
        f"{result.output_tokens} out, {result.latency_ms / 1000:.1f} s, {cost_text}, "
        f"stopped: {result.stop_reason}",
        file=sys.stderr,
    )
    if settings.database_url is not None:
        engine = worker_engine(settings.database_url)
        with Session(engine) as session, session.begin():
            record(session, result, user_id=None)
    return 0


def run_embed(args: argparse.Namespace) -> int:
    """Embed without a worker: for a first local setup and for CI's evaluation run."""
    settings = Settings()
    if settings.database_url is None:
        open_database()  # prints the explanation
        return 1
    factory = sessionmaker(worker_engine(settings.database_url))
    with factory() as session:
        repo_id = session.scalar(select(Repo.id).where(Repo.full_name == args.repo))
    if repo_id is None:
        print(f"atlas: {args.repo} isn't indexed", file=sys.stderr)
        return 1

    embedder = make_embeddings(settings)
    total = 0
    while True:
        try:
            summary = embed_pending(factory, embedder, repo_id)
        except LLMError as error:
            print(f"atlas: {error}", file=sys.stderr)
            return 1
        total += summary.embedded
        print(f"embedded {total}; {summary.remaining} remaining", file=sys.stderr, flush=True)
        if not summary.remaining:
            return 0


def run_ask(args: argparse.Namespace) -> int:
    """One question, no conversation: the same retrieval and prompt as POST /ask."""
    session = open_database()
    if session is None:
        return 1
    settings = Settings()
    embedder = make_embeddings(settings)
    chat = make_chat(settings)
    with session:
        try:
            query_vector = embedder.embed([args.question], "query")[0]
        except LLMError as error:
            print(f"atlas: {error}", file=sys.stderr)
            return 1
        sources = answer.find_sources(
            session, args.repo, args.question, query_vector, embedder.model
        )
        for source in sources:
            print(f"[{source.number}] {source.location}  {source.symbol or ''}", file=sys.stderr)
        if not sources:
            print(answer.NOT_FOUND)
            return 0
        session.commit()  # the model can write for minutes: no transaction meanwhile (7.4)

        request = answer.answer_request(args.question, sources, history=[])
        try:
            result = stream_to_stdout(chat, request)
        except LLMError as error:
            print(f"atlas: {error}", file=sys.stderr)
            return 1
        record(session, result, user_id=None)
        session.commit()

    cited, invalid = answer.check_citations(result.text, sources)
    print(f"cited: {[s.number for s in cited]}; made up: {invalid}", file=sys.stderr)
    print(
        f"{result.model}: {result.input_tokens} tokens in, {result.output_tokens} out, "
        f"{result.latency_ms / 1000:.1f} s, stopped: {result.stop_reason}",
        file=sys.stderr,
    )
    return 0


def agent_context(settings: Settings) -> AgentContext | None:
    if settings.database_url is None:
        open_database()  # prints the explanation
        return None
    factory = sessionmaker(worker_engine(settings.database_url))
    embedder = make_embeddings(settings)
    plan = guided if settings.agent_phases else in_one_go
    return AgentContext(
        factory,
        make_chat(settings, timeout=MODEL_SECONDS),
        plan(
            make_tools(
                factory,
                embedder,
                SnapshotStore(make_s3_client(settings), settings.snapshot_bucket).download,
                settings.sandbox_images,
            )
        ),
        settings.daily_limit_usd,
    )


def with_files_from(
    download: Callable[[str, str], bytes], ctx: AgentContext, settings: Settings
) -> AgentContext:
    """The same agent, but the files of a project come from somewhere else."""
    plan = guided if settings.agent_phases else in_one_go
    tools = make_tools(
        ctx.session_factory, make_embeddings(settings), download, settings.sandbox_images
    )
    return replace(ctx, phase_for=plan(tools))


def run_agent_worker() -> int:
    ctx = agent_context(Settings())
    if ctx is None:
        return 1
    configure_logging()
    for image in Settings().sandbox_images.values():
        removed = Sandbox(image).remove_leftovers()
        logging.getLogger("atlas").info("sandboxes removed", extra={"removed": removed})
    logging.getLogger("atlas").info("agent worker started")
    loop.work(ctx, worker.stop_on_signals())
    return 0


def run_agent(args: argparse.Namespace) -> int:
    """One run in the terminal, showing every step as it is saved (lesson 8.3)."""
    settings = Settings()
    ctx = agent_context(settings)
    if ctx is None:
        return 1
    limits = RunLimits(
        settings.agent_max_turns, settings.agent_token_budget, settings.agent_max_minutes * 60
    )
    with ctx.session_factory() as session, session.begin():
        user_id = session.scalar(select(User.id).where(User.email == args.email.lower()))
        issue = session.scalar(
            select(Issue)
            .join(Issue.repo)
            .where(Repo.full_name == args.repo, Issue.number == args.issue_number)
        )
        if user_id is None or issue is None:
            print("atlas: no such user, or no such issue in the database", file=sys.stderr)
            return 1
        try:
            run_id = create_run(session, user_id, issue, limits).id
        except (NotIndexed, RunExists, TooManyRuns) as error:
            print(f"atlas: {error.__doc__}", file=sys.stderr)
            return 1
        claim_run(session, run_id)

    print(f"run {run_id}", file=sys.stderr)
    shown = 0
    goes_on = True
    while goes_on:
        goes_on = loop.take_step(ctx, run_id)
        with ctx.session_factory() as session:
            run = session.get_one(AgentRun, run_id)
            for step in run.steps[shown:]:
                print(step_line(step), file=sys.stderr)
            shown = len(run.steps)
            if run.brief is not None:
                print(as_markdown(run, run.brief, run.approval))
    if run.reason is not None:
        print(run.reason)
    print(
        f"{run.status}: {run.turns} turns, {run.tokens_used:,} tokens, {run.seconds_used:.0f} s",
        file=sys.stderr,
    )
    return 0 if run.status == "waiting_approval" else 1


def step_line(step: RunStep) -> str:
    seconds = (step.finished_at - step.started_at).total_seconds()
    if step.kind == "tool":
        what = f"{step.tool_name} {json.dumps(step.arguments)}"
        what += " -> error" if step.is_error else f" -> {len(step.content):,} characters"
    else:
        asked = ", ".join(call["name"] for call in step.tool_calls or [])
        what = f"asks for {asked}" if asked else textwrap.shorten(step.content, 80)
    return f"{step.ordinal:>3}  {step.kind:<5}  {seconds:>6.1f} s  {what}"


def run_mcp(args: argparse.Namespace) -> int:
    """The same tools, for somebody else's agent, over standard input and output (8.2)."""
    settings = Settings()
    if settings.database_url is None:
        open_database()  # prints the explanation
        return 1
    factory = sessionmaker(worker_engine(settings.database_url))
    with factory() as session:
        commit = session.scalar(select(Repo.indexed_commit).where(Repo.full_name == args.repo))
    if commit is None:
        print(f"atlas: {args.repo} has not been synced yet", file=sys.stderr)
        return 1
    snapshots = SnapshotStore(make_s3_client(settings), settings.snapshot_bucket)
    files = ProjectFiles(snapshots.download(args.repo, commit))
    codebase = Codebase(factory, make_embeddings(settings), args.repo, files)
    serve(ToolBox(code_tools(codebase)))
    return 0


def run_sandbox(args: argparse.Namespace) -> int:
    """What an agent's script would do, without an agent (lesson 8.4)."""
    settings = Settings()
    image = settings.sandbox_images.get(args.repo)
    if image is None:
        print(f"atlas: no sandbox image for {args.repo} (SANDBOX_IMAGES)", file=sys.stderr)
        return 1
    session = open_database()
    if session is None:
        return 1
    with session:
        commit = session.scalar(select(Repo.indexed_commit).where(Repo.full_name == args.repo))
    if commit is None:
        print(f"atlas: {args.repo} has not been synced yet", file=sys.stderr)
        return 1

    snapshots = SnapshotStore(make_s3_client(settings), settings.snapshot_bucket)
    script = args.script.read_text(encoding="utf-8")
    try:
        result = Sandbox(image).run(
            snapshots.download(args.repo, commit), ["python", "script.py"], {"script.py": script}
        )
    except SandboxError as error:
        print(f"atlas: {error}", file=sys.stderr)
        return 1
    print(result.output, end="")
    how = result.stopped_by or f"exit code {result.exit_code}"
    print(f"{args.repo} at {commit[:7]}: {how}, {result.seconds} s", file=sys.stderr)
    return 0 if result.succeeded else 1


def run_eval(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1
    settings = Settings()
    chat = None if args.retrieval_only else make_chat(settings)
    cases = evals.load_cases(args.cases)
    started = datetime.now(UTC)
    try:
        with session:
            report = evals.run_eval(session, chat, make_embeddings(settings), args.repo, cases)
        if chat is not None and args.hand_grades is not None:
            report["judge_agreement"] = evals.judge_agreement(chat, args.hand_grades)
    except LLMError as error:
        print(f"atlas: {error}", file=sys.stderr)
        return 1
    minutes = (datetime.now(UTC) - started).total_seconds() / 60
    report["minutes"] = round(minutes, 1)

    print(f"{len(cases)} cases in {minutes:.1f} min")
    for mode, scores in report["scores"]["retrieval"].items():
        values = ", ".join(f"{name} {value}" for name, value in scores.items())
        print(f"retrieval {mode:<8} {values}")
    if "answers" in report["scores"]:
        values = ", ".join(f"{k} {v}" for k, v in report["scores"]["answers"].items())
        print(f"answers   {values}")
    if "judge_agreement" in report:
        agreement = report["judge_agreement"]
        agreed, graded = agreement["agreed"], agreement["graded"]
        print(f"judge     agreed with the hand grades on {agreed} of {graded}")
    if args.report is not None:
        args.report.write_text(json.dumps(report, indent=2) + "\n")

    if args.thresholds is None:
        return 0
    thresholds = json.loads(args.thresholds.read_text())
    problems = evals.below_thresholds(report["scores"], thresholds)
    for problem in problems:
        print(f"FAIL {problem}", file=sys.stderr)
    return 1 if problems else 0


def run_agent_eval(args: argparse.Namespace) -> int:
    settings = Settings()
    ctx = agent_context(settings)
    if ctx is None:
        return 1
    cases = agent_evals.load_cases(args.cases)
    download = agent_evals.archive_from(args.clone)
    truth = agent_evals.Truth(download, args.repo, settings.sandbox_images[args.repo])
    if args.check_cases:
        cases = [case for case in cases if case.id in args.only or not args.only]
        problems = {case.id: truth.problem_with(case) for case in cases}
        for case_id, problem in problems.items():
            print(f"{case_id:<24} {problem or 'ok'}")
        return 1 if any(problems.values()) else 0

    cases = [case for case in cases if case.split == args.split]
    if args.only:
        cases = [case for case in cases if case.id in args.only]
    if not cases:
        print(f"atlas: no such case in the half {args.split}", file=sys.stderr)
        return 1
    ctx = with_files_from(download, ctx, settings)
    limits = RunLimits(
        settings.agent_max_turns, settings.agent_token_budget, settings.agent_max_minutes * 60
    )
    with ctx.session_factory() as session:
        user_id = session.scalar(select(User.id).where(User.email == args.email.lower()))
        indexed = session.scalar(select(Repo.indexed_commit).where(Repo.full_name == args.repo))
    if user_id is None:
        print("atlas: no such user", file=sys.stderr)
        return 1
    is_copy_unclear = args.copy is not None and (args.before is None or len(cases) != 1)
    if is_copy_unclear:
        print("atlas: --copy needs --before and one case (--only)", file=sys.stderr)
        return 1
    # Searching shows the index, reading shows the case's commit. A newer index would show
    # the agent the repaired code (lesson 10.2).
    elsewhere = sorted({case.commit for case in cases if case.commit != indexed})
    if elsewhere:
        print(
            f"atlas: the index holds commit {indexed}, these cases need {elsewhere[0]}. "
            f"Check it out in {args.clone}, then: atlas index, atlas embed",
            file=sys.stderr,
        )
        return 1

    setup = experiments.setup_of(ctx.chat, limits, settings.agent_phases)
    if args.copy is not None:
        setup["copied_from"] = [args.copy, args.before]
    try:
        report = experiments.open_report(args.report, setup)
    except experiments.MixedReports as error:
        print(f"atlas: {args.report}: {error} Use another file.", file=sys.stderr)
        return 1
    for case, attempt in experiments.to_do(cases, args.repeat, report.outcomes):
        try:
            outcome = agent_evals.run_case(
                ctx, case, user_id, limits, truth, args.copy, args.before
            )
        except LLMError as error:
            print(f"atlas: {case.id} was not measured: {error}", file=sys.stderr)
            return 1
        report.outcomes.append(replace(outcome, attempt=attempt))
        print(
            f"{case.id:<24} {'good' if outcome.is_good else 'BAD '}  {outcome.stage:<14}"
            f" {outcome.status:<17} {outcome.turns} turns  {outcome.tokens:,} tokens"
            f"  {outcome.seconds:.0f} s  run {outcome.run_id}  {outcome.reason or ''}".rstrip(),
            flush=True,
        )
        # After every run: a night of work shouldn't be lost with the last one.
        if args.report is not None:
            experiments.write_report(args.report, report)
    print_agent_report(report)
    return 0


def print_agent_report(report: experiments.Report) -> None:
    for name, value in agent_evals.summarize(report.outcomes).items():
        print(f"{name:<20} {value}")
    print("\nreal bugs, by how far the run got")
    for stage, count in agent_evals.count_stages(report.outcomes).items():
        print(f"  {stage:<18} {count:>3} {'#' * count}")
    shares = experiments.shares(report.outcomes).values()
    share = sum(shares) / len(shares)
    low, high = experiments.likely_range(share, len(shares))
    print(f"\ngood runs: {share:.0%}, likely between {low:.0%} and {high:.0%}")


def run_replay(args: argparse.Namespace) -> int:
    settings = Settings()
    ctx = agent_context(settings)
    if ctx is None:
        return 1
    if args.clone is not None:
        ctx = with_files_from(agent_evals.archive_from(args.clone), ctx, settings)
    with ctx.session_factory() as session:
        run = load_run(session, args.run_id)
    if run is None:
        print(f"atlas: there is no run {args.run_id}", file=sys.stderr)
        return 1

    result = replay(ctx.phase_for, run, args.with_sandbox)
    for change in result.changes:
        verdict = ""
        if change.after.is_error != change.before.is_error:
            verdict = ", now an error" if change.after.is_error else ", no longer an error"
        print(f"step {change.step}, {change.tool}{verdict}:")
        lines = difflib.unified_diff(
            change.before.content.splitlines(), change.after.content.splitlines(), n=0, lineterm=""
        )
        # The first two lines name files, and there are none.
        print("\n".join(f"  {line}" for line in list(lines)[2:]))
    print(
        f"{len(result.changes)} of {result.compared} answers changed, "
        f"{result.skipped} sandbox runs skipped"
    )
    return 1 if result.changes else 0


def run_eval_report(args: argparse.Namespace) -> int:
    try:
        report = experiments.merge([experiments.read_report(path) for path in args.reports])
        print_agent_report(report)
        if args.out is not None:
            experiments.write_report(args.out, report)
        if args.against is None:
            return 0
        before = experiments.merge([experiments.read_report(path) for path in args.against])
        result = experiments.compare(before.outcomes, report.outcomes)
        misled = experiments.compare(before.outcomes, report.outcomes, experiments.misleads_nobody)
    except experiments.MixedReports as error:
        print(f"atlas: {error}", file=sys.stderr)
        return 1
    print(f"\nbetter: {', '.join(result.better) or 'none'}")
    print(f"worse:  {', '.join(result.worse) or 'none'}")
    print(f"same:   {len(result.same)} cases")
    print(f"Two equal agents would differ this much in {result.by_luck:.0%} of comparisons.")
    print(f"more wrong briefs: {', '.join(misled.worse) or 'none'} (luck: {misled.by_luck:.0%})")
    print(f"fewer wrong briefs: {', '.join(misled.better) or 'none'}")
    return 0


def stream_to_stdout(chat: ChatProvider, request: ChatRequest) -> ChatResult:
    for event in chat.stream(request):
        if isinstance(event, TextDelta):
            print(event.text, end="", flush=True)
            continue
        print()
        return event
    raise LLMError("the stream ended without a result")


def run_fit(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1
    settings = Settings()
    chat = make_chat(settings)
    # No session.begin(): scoring commits after every issue, on its own.
    with session:
        learner = session.scalar(select(User).where(User.email == args.email.lower()))
        if learner is None:
            print(f"atlas: no user with email {args.email}", file=sys.stderr)
            return 1
        summary = fit.score_user_issues(
            session,
            chat,
            learner,
            args.repo,
            limit=args.limit,
            daily_limit_usd=settings.daily_limit_usd,
        )
        ranked = session.execute(
            select(IssueFit.score, Issue.number, Issue.title, IssueFit.reasons)
            .join(Issue, IssueFit.issue_id == Issue.id)
            .where(IssueFit.user_id == learner.id, IssueFit.score.is_not(None))
            .order_by(IssueFit.score.desc(), Issue.number.desc())
        ).all()

    for score, number, title, reasons in ranked:
        print(f"{score}/5  #{number:<5} {title[:60]}")
        print(f"        {'; '.join(reasons)}")
    print(
        f"{summary.scored} scored, {summary.failed} failed, {summary.unchanged} unchanged",
        file=sys.stderr,
    )
    if summary.limit_reached:
        print("stopped: this person's daily limit allows no more calls", file=sys.stderr)
    return 0


def run_llm_usage() -> int:
    session = open_database()
    if session is None:
        return 1
    with session:
        rows = session.execute(
            select(
                LlmCall.purpose,
                LlmCall.model,
                func.count(),
                func.sum(LlmCall.input_tokens),
                func.sum(LlmCall.cached_tokens),
                func.sum(LlmCall.output_tokens),
                func.avg(LlmCall.latency_ms),
                func.sum(LlmCall.cost_usd),
            )
            .group_by(LlmCall.purpose, LlmCall.model)
            .order_by(LlmCall.purpose, LlmCall.model)
        ).all()
    header = ("purpose", "model", "calls", "in", "cached", "out", "avg s", "cost")
    print("{:<12} {:<18} {:>5} {:>8} {:>8} {:>7} {:>6} {:>10}".format(*header))
    for purpose, model, calls, tokens_in, cached, tokens_out, avg_ms, cost in rows:
        cost_text = "?" if cost is None else f"${cost:.4f}"
        print(
            f"{purpose:<12} {model:<18} {calls:>5} {tokens_in:>8} {cached:>8} {tokens_out:>7} "
            f"{avg_ms / 1000:>6.1f} {cost_text:>10}"
        )
    return 0


def run_retention(args: argparse.Namespace) -> int:
    ctx = worker_context()
    if ctx is None:
        return 1
    counts = apply_retention(ctx.session_factory, dry_run=args.dry_run)
    for name, count in counts.items():
        print(f"{count:>7}  {name}")
    print("nothing deleted (dry run)" if args.dry_run else "deleted", file=sys.stderr)
    return 0


def run_digest(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1

    day = args.day or digest.today()
    with session, session.begin():
        created = digest.build_digests(session, day)
    print(f"{created} digests created for {day}", file=sys.stderr)
    return 0


def run_sync(args: argparse.Namespace) -> int:
    ctx = worker_context()
    if ctx is None:
        return 1

    job_ids = []
    with ctx.session_factory() as session, session.begin():
        repo_id = session.scalar(select(Repo.id).where(Repo.full_name == args.repo))
        if repo_id is None:
            print(f"atlas: {args.repo} is not tracked; add it first", file=sys.stderr)
            return 1
        for kind in ("sync_repo", "sync_issues"):
            job_id, created = create_job(session, kind, repo_id)
            if created:
                job_ids.append(job_id)
            print(f"{kind}: job {job_id}{'' if created else ' (already pending)'}")
    for job_id in job_ids:
        ctx.queue.send(job_id)
    return 0


def run_jobs(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1

    with session:
        rows = session.execute(
            select(Job, Repo.full_name)
            .join(Repo, Job.repo_id == Repo.id)
            .order_by(Job.id.desc())
            .limit(args.limit)
        ).all()

    for job, repo_name in rows:
        error = f"  {job.last_error}" if job.last_error else ""
        print(f"{job.id:>5}  {job.kind:<11}  {job.status:<9}  {job.attempts}  {repo_name}{error}")
    return 0


def run_issue_stats(args: argparse.Namespace) -> int:
    session = open_database()
    if session is None:
        return 1

    with session:
        by_label = storage.label_counts(session, args.repo)
        by_age = storage.age_buckets(session, args.repo, datetime.now(UTC))

    print("By label:")
    for name, count in by_label:
        print(f"{count:>5}  {name}")
    print("\nBy age:")
    for bucket, count in by_age:
        print(f"{count:>5}  {bucket}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        return dispatch(args)
    except OperationalError as error:
        # The usual cause: the database isn't running or the URL is wrong.
        print(f"atlas: cannot reach the database: {error.orig}", file=sys.stderr)
        return 1


def dispatch(args: argparse.Namespace) -> int:
    if args.command == "search":
        return run_search(args)
    if args.command == "stats":
        return run_stats(args)
    if args.command == "issues":
        return run_issues(args)
    if args.command == "commits":
        return run_commits(args)
    if args.command == "init-db":
        return run_init_db()
    if args.command == "check-site":
        return run_check_site(args)
    if args.command == "make-admin":
        return run_make_admin(args)
    if args.command == "index":
        return run_index(args)
    if args.command == "find":
        return run_find(args)
    if args.command == "worker":
        return run_worker()
    if args.command == "scheduler":
        return run_scheduler()
    if args.command == "llm":
        return run_llm(args)
    if args.command == "fit":
        return run_fit(args)
    if args.command == "llm-usage":
        return run_llm_usage()
    if args.command == "retention":
        return run_retention(args)
    if args.command == "digest":
        return run_digest(args)
    if args.command == "notifier":
        return run_notifier()
    if args.command == "relay":
        return run_relay()
    if args.command == "sync":
        return run_sync(args)
    if args.command == "jobs":
        return run_jobs(args)
    if args.command == "embed":
        return run_embed(args)
    if args.command == "ask":
        return run_ask(args)
    if args.command == "agent":
        return run_agent(args)
    if args.command == "agent-worker":
        return run_agent_worker()
    if args.command == "mcp":
        return run_mcp(args)
    if args.command == "sandbox":
        return run_sandbox(args)
    if args.command == "replay":
        return run_replay(args)
    if args.command == "eval-report":
        return run_eval_report(args)
    if args.command == "eval-agent":
        return run_agent_eval(args)
    if args.command == "eval":
        return run_eval(args)
    return run_issue_stats(args)


if __name__ == "__main__":
    sys.exit(main())
