"""CLI port validation, serve error handling and batch failure output."""

from __future__ import annotations

import argparse
from pathlib import Path
from types import SimpleNamespace

import pytest

from fizzwell import cli
from fizzwell.agent import runner


@pytest.mark.parametrize("bad", ["65540", "0", "abc", "-1"])
def test_port_arg_rejected(bad: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(["serve", "--port", bad])
    assert exc.value.code == 2
    assert "port" in capsys.readouterr().err


def test_serve_bad_port_env_is_clean_error(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr("fizzwell.config.load_env", lambda: None)
    monkeypatch.setenv("PORT", "abc")
    assert cli._cmd_serve(argparse.Namespace(host="127.0.0.1", port=None)) == 2
    assert "PORT" in capsys.readouterr().err


def test_batch_failure_does_not_overwrite_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "answers.md"
    out.write_text("GOOD", encoding="utf-8")

    async def fake(question: str):
        raise RuntimeError("no api key")

    monkeypatch.setattr("fizzwell.agent.runner.ask_once", fake)
    assert cli._cmd_batch(argparse.Namespace(out=str(out), concurrency=2)) == 1
    assert out.read_text(encoding="utf-8") == "GOOD"
    assert "no api key" in (tmp_path / "answers.failed.md").read_text(encoding="utf-8")


def test_batch_success_writes_target(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    out = tmp_path / "answers.md"

    async def fake(question: str):
        return SimpleNamespace(
            card=runner._recursion_limit_card(),
            usage=runner.TokenUsage(input_tokens=1, output_tokens=1, total_tokens=2),
        )

    monkeypatch.setattr("fizzwell.agent.runner.ask_once", fake)
    assert cli._cmd_batch(argparse.Namespace(out=str(out), concurrency=2)) == 0
    assert out.exists() and not (tmp_path / "answers.failed.md").exists()


def test_ask_error_prints_one_line(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    async def fake(question: str, thread_id=None):
        raise RuntimeError("Anthropic authentication failed")

    monkeypatch.setattr("fizzwell.agent.runner.ask_once", fake)
    assert cli._cmd_ask(argparse.Namespace(question="q", thread=None, json=False)) == 1
    assert capsys.readouterr().err.strip() == "fizzwell ask failed: Anthropic authentication failed"
