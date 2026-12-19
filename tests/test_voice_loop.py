"""Tests for continuous voice loop, paused pipeline, and expanded local decider verbs."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from freefall import audio, cli
from freefall.audio import FakeSTT, VoicePipeline, write_wav
from freefall.audio.sources import wav_chunks
from freefall.brain import RunResult
from freefall.config import Config
from freefall.decide.base import Question
from freefall.decide.local import LocalDecider


def test_local_decider_recognizes_common_desktop_verbs():
    decider = LocalDecider()
    q = Question("addressed_to_agent", "predicate", "Is this for the agent?")
    for cmd in ("press enter", "maximize this window", "copy that", "what is on my screen", "refresh the page"):
        (ans,) = asyncio.run(decider.decide([q], text=cmd))
        assert ans.probability == 0.85, cmd
    (bg,) = asyncio.run(decider.decide([q], text="nice weather today"))
    assert bg.probability == 0.3


def test_voice_pipeline_waits_for_final_and_respects_pause(tmp_path):
    rate = 16000
    tone = b"\x00\x20" * (rate // 2)
    silence = b"\x00\x00" * int(rate * 1.2)
    path = tmp_path / "cmd.wav"
    write_wav(path, tone + silence, rate)

    intents, finals, ignored = [], [], []
    pipe = VoicePipeline(
        FakeSTT("maximize the browser"),
        LocalDecider(),
        partial_every_s=0.1,
        hangover_ms=900,
        act_on_partial=False,
        on_intent=intents.append,
        on_final=finals.append,
        on_ignored=ignored.append,
    )
    events = asyncio.run(pipe.run(wav_chunks(path, realtime=False)))
    assert not any(e.kind == "partial" or e.kind == "intent" for e in events)
    assert intents == ["maximize the browser"]
    assert finals == ["maximize the browser"]
    assert ignored == []

    # When paused, incoming chunks produce no events.
    pipe2 = VoicePipeline(FakeSTT("open notepad"), None, paused=True, on_final=finals.append)
    events2 = asyncio.run(pipe2.run(wav_chunks(path, realtime=False)))
    assert events2 == []


def test_cli_loop_runs_multiple_voice_commands_and_exits_on_exit_phrase(tmp_path, monkeypatch):
    from test_voice_local import _fake_capture

    _fake_capture(monkeypatch)
    speech = b"\x00\x20" * 4800 + bytes(19200)

    async def fake_mic():
        for _ in range(3):
            for i in range(0, len(speech), 960):
                yield speech[i : i + 960], 16000
        await asyncio.Future()

    transcribe = AsyncMock(side_effect=["open notepad", "scroll down", "exit"])
    monkeypatch.setattr(audio, "mic_chunks", fake_mic)
    monkeypatch.setattr(audio, "make_stt", lambda *_: SimpleNamespace(name="fake", transcribe=transcribe))
    monkeypatch.setattr(
        "freefall.tasks.TaskStore",
        lambda *a, **kw: SimpleNamespace(
            add=lambda title, activate=False: SimpleNamespace(id=1, title=title, status="active"),
            done=lambda _id: None,
            list=lambda _status=None: [],
            active=lambda: None,
            close=lambda: None,
        ),
    )
    monkeypatch.setattr("freefall.telemetry.Telemetry", Mock())
    ran = []

    async def fake_brain_run(self, task):
        ran.append(task)
        return RunResult(status="done", summary=f"ran {task}")

    monkeypatch.setattr("freefall.brain.Brain.run", fake_brain_run)

    cfg = Config(
        provider="fake:demo",
        decider="local",
        stt="fake:ok",
        vad_hangover_ms=400,
        data_dir=str(tmp_path),
        runs_dir=str(tmp_path / "runs"),
    )
    args = cli.build_parser().parse_args(["run", "--voice", "--loop", "--no-tap"])
    code = asyncio.run(asyncio.wait_for(cli._run_async(args, cfg), 5))
    assert code == 0
    assert ran == ["open notepad", "scroll down"]


def test_cli_loop_requires_voice(capsys):
    args = cli.build_parser().parse_args(["run", "--text", "hi", "--loop"])
    code = cli.cmd_run(args)
    assert code == 2
    assert "--loop requires --voice" in capsys.readouterr().out


def test_gemini_stt_sets_minimal_thinking_for_fast_accent_transcription(monkeypatch):
    import httpx

    from freefall.audio import stt as stt_mod

    seen = {}

    def handler(req: httpx.Request) -> httpx.Response:
        import json

        seen["payload"] = json.loads(req.content)
        return httpx.Response(
            200,
            json={"candidates": [{"content": {"parts": [{"text": "open chrome"}]}}]},
        )

    mock = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(stt_mod, "client", lambda _url: mock)
    rec = stt_mod.GeminiTranscription("gemini-3.1-flash-lite", "k", "https://generativelanguage.googleapis.com/v1beta")
    text = asyncio.run(rec.transcribe(b"\x00\x00" * 1600, 16000))
    assert text == "open chrome"
    assert seen["payload"]["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}


def test_try_instant_cli_runs_without_llm_roundtrip():
    from freefall.act.executor import Executor
    from freefall.act.quartz import DryRunBackend
    from freefall.capture.ring import FrameRing
    from freefall.clock import SessionClock
    from freefall.safety.gate import SafetyGate
    from freefall.types import DisplayGeometry, Frame

    ring = FrameRing(4)
    ring.push(
        Frame(seq=1, t=0.0, width=1280, height=720, jpeg=b"x", display=DisplayGeometry(1, 0, 0, 1920, 1080, 1.0, True))
    )
    gate = SafetyGate(LocalDecider(), live=False, confirmations=False)
    executor = Executor(DryRunBackend(), SessionClock(), live=False)
    logs = []
    res, scroll = asyncio.run(
        cli._try_instant_cli("scroll down", None, gate, executor, ring, lambda: (500.0, 500.0), logs.append)
    )
    assert res is not None and res.status == "done" and res.commands == 1
    assert scroll == (0, 360)
    assert any("instant: scroll" in line for line in logs)


def test_open_target_windows_refuses_bad_schemes(monkeypatch):
    import sys

    if sys.platform != "win32":
        pytest.skip("Windows-only")
    from freefall.act.windows import open_target_windows

    opened, err = open_target_windows("file:///C:/Windows/System32/cmd.exe")
    assert opened is None and err and "open_scheme_refused" in err
