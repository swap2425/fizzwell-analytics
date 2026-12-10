"""CLI entrypoint for Fizzwell: ask, batch, eval, serve, mcp."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path

from fizzwell.config import BRIEF_QUESTIONS, DEFAULT_PORT, REPO_ROOT, get_model_name


def _port(value: str) -> int:
    try:
        port = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"invalid port {value!r}") from None
    if not 1 <= port <= 65535:
        raise argparse.ArgumentTypeError(f"port must be 1..65535, got {port}")
    return port


def _cmd_ask(args: argparse.Namespace) -> int:
    from fizzwell.agent.runner import ask_once

    try:
        res = asyncio.run(ask_once(args.question, thread_id=args.thread))
    except RuntimeError as exc:  # e.g. missing/invalid API key: one readable line, not a traceback
        print(f"fizzwell ask failed: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(
            json.dumps(
                {
                    "card": res.card.model_dump(),
                    "thread_id": res.thread_id,
                    "usage": {
                        "input_tokens": res.usage.input_tokens,
                        "output_tokens": res.usage.output_tokens,
                        "total_tokens": res.usage.total_tokens,
                    },
                    "tool_trace": [
                        {"tool": t.tool, "args": t.args, "elapsed_ms": t.elapsed_ms}
                        for t in res.tool_trace
                    ],
                },
                indent=2,
            )
        )
    else:
        print(res.card.to_markdown())
        print(
            f"\n---\nTokens: in={res.usage.input_tokens} (cache_read={res.usage.cache_read_tokens} "
            f"cache_create={res.usage.cache_creation_tokens}) out={res.usage.output_tokens} "
            f"total={res.usage.total_tokens} | Tools: {len(res.tool_trace)} | Thread: {res.thread_id}",
            file=sys.stderr,
        )
    return 0


def _cmd_batch(args: argparse.Namespace) -> int:
    from fizzwell.agent.runner import TokenUsage, ask_once
    from fizzwell.models import AnswerCard, Caveat

    async def _run_batch() -> int:
        out_path = Path(args.out)
        sem = asyncio.Semaphore(max(1, args.concurrency))

        async def _one(idx: int, question: str):
            async with sem:
                print(f"[{idx}/{len(BRIEF_QUESTIONS)}] {question}", file=sys.stderr)
                res = await ask_once(question)
                return idx, question, res

        tasks = [_one(i, q) for i, q in enumerate(BRIEF_QUESTIONS, start=1)]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        sections: list[str] = [
            f"# Fizzwell Performance Assistant — Q1–Q10 Answers\n\nModel: `{get_model_name()}`\n"
        ]
        total_usage = TokenUsage()
        had_error = False
        for idx, (question, item) in enumerate(zip(BRIEF_QUESTIONS, results), start=1):
            if isinstance(item, BaseException):
                had_error = True
                card = AnswerCard(
                    status="unanswerable",
                    headline="Error answering question",
                    summary=str(item),
                    period="",
                    market="",
                    working="Batch question failed with an exception.",
                    caveats=[Caveat(severity="error", text=str(item))],
                )
            else:
                _, _, res = item
                total_usage.add(res.usage)
                card = res.card
            sections.append(f"## Q{idx}. {question}\n\n{card.to_markdown()}\n")

        if had_error:  # never clobber a good answers file with error cards
            out_path = out_path.with_name(f"{out_path.stem}.failed.md")
            print(f"Some questions failed; wrote partial output to {out_path} instead.", file=sys.stderr)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        content = "\n---\n\n".join(sections)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=out_path.parent,
                prefix=f".{out_path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp_file:
                tmp_file.write(content)
                tmp_path = Path(tmp_file.name)
            os.replace(tmp_path, out_path)
        except BaseException:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

        print(
            f"Wrote {out_path} | Total tokens: in={total_usage.input_tokens} "
            f"out={total_usage.output_tokens} total={total_usage.total_tokens}",
            file=sys.stderr,
        )
        return 1 if had_error else 0

    return asyncio.run(_run_batch())


def _cmd_eval(args: argparse.Namespace) -> int:
    if str(REPO_ROOT) not in sys.path:
        sys.path.insert(0, str(REPO_ROOT))
    from evals.run_evals import run_suite

    return asyncio.run(
        run_suite(
            suite=args.suite,
            runs=args.runs,
            use_judge=args.judge,
            concurrency=args.concurrency,
            judge_model=args.judge_model,
        )
    )


def _cmd_serve(args: argparse.Namespace) -> int:
    import os
    import uvicorn
    from fizzwell.api.app import app, find_free_port
    from fizzwell.config import load_env

    load_env()
    try:
        preferred = args.port or _port(os.environ.get("PORT", str(DEFAULT_PORT)))
    except argparse.ArgumentTypeError as exc:
        print(f"fizzwell serve: bad PORT environment variable: {exc}", file=sys.stderr)
        return 2
    port = find_free_port(preferred, host=args.host)
    if port != preferred:
        print(f"Port {preferred} is busy; starting on free port {port}.")
    print(f"Fizzwell Assistant running at http://{args.host}:{port}")
    uvicorn.run(app, host=args.host, port=port, log_level="info")
    return 0


def _cmd_mcp(_args: argparse.Namespace) -> int:
    from fizzwell.mcp_server.server import main as mcp_main

    mcp_main()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="fizzwell", description="Fizzwell Performance Assistant CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ask = sub.add_parser("ask", help="Ask a single analytics question")
    p_ask.add_argument("question", help="Plain-English question")
    p_ask.add_argument("--thread", default=None, help="Conversation thread_id for follow-ups")
    p_ask.add_argument("--json", action="store_true", help="Output JSON instead of Markdown")
    p_ask.set_defaults(func=_cmd_ask)

    p_batch = sub.add_parser("batch", help="Run Q1–Q10 and write unedited answers.md")
    p_batch.add_argument("--out", default=str(REPO_ROOT / "answers.md"), help="Output Markdown path")
    p_batch.add_argument("--concurrency", type=int, default=5, help="Parallel questions (default 5)")
    p_batch.set_defaults(func=_cmd_batch)

    p_eval = sub.add_parser("eval", help="Run the multi-tier evaluation suite")
    p_eval.add_argument(
        "--suite",
        choices=["brief", "unseen", "holdout", "stress", "golden", "regression", "all", "full"],
        default="brief",
    )
    p_eval.add_argument("--runs", type=int, default=1, help="Repetitions per case for stability")
    p_eval.add_argument("--concurrency", type=int, default=7, help="Parallel eval calls (default 7)")
    p_eval.add_argument("--judge", action="store_true", help="Enable cross-family binary LLM judge")
    p_eval.add_argument("--judge-model", default=None, help="Override judge model ID")
    p_eval.set_defaults(func=_cmd_eval)

    p_serve = sub.add_parser("serve", help="Start local FastAPI + static web UI")
    p_serve.add_argument("--host", default="127.0.0.1")
    p_serve.add_argument("--port", type=_port, default=None)
    p_serve.set_defaults(func=_cmd_serve)

    p_mcp = sub.add_parser("mcp", help="Run FastMCP stdio server for external MCP hosts")
    p_mcp.set_defaults(func=_cmd_mcp)

    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
