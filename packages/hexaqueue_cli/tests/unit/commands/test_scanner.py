"""Unit tests for hq scanner CLI commands."""

from pathlib import Path

from typer.testing import CliRunner

from hexaqueue_cli.main import app

runner = CliRunner()


def test_cli_scanner_help() -> None:
    """Verify hq scanner --help displays subcommands."""
    res = runner.invoke(app, ["scanner", "--help"])
    exit_code = res.exit_code
    assert exit_code == 0
    stdout = res.stdout
    assert "file" in stdout
    assert "daemon" in stdout
    assert "ping" in stdout


def test_cli_scanner_file_clean(tmp_path: Path) -> None:
    """Verify scanning a clean file returns success exit code 0."""
    target_file = tmp_path / "clean_test_artifact.bin"
    target_file.write_bytes(b"safe and non-malicious content")

    res = runner.invoke(app, ["scanner", "file", str(target_file)])
    exit_code = res.exit_code
    assert exit_code == 0
    stdout = res.stdout
    assert "Artifact is verified clean" in stdout


def test_cli_scanner_ping() -> None:
    """Verify hq scanner ping executes without crashing."""
    res = runner.invoke(
        app,
        ["scanner", "ping", "--clamav-socket", "/nonexistent/path/clamd.ctl"],
    )
    exit_code = res.exit_code
    assert exit_code == 0
    stdout = res.stdout
    assert "unreachable" in stdout or "healthy" in stdout


def test_cli_scanner_file_infected_and_rule(
    tmp_path: Path,
    monkeypatch,
) -> None:
    """Verify threat detection exits with code 2 when --rule flags a file."""
    from hexaqueue_cli.commands import scanner as scanner_cmd
    from hexaqueue_core.ports.security import SecurityScanResult

    target_file = tmp_path / "bad.bin"
    target_file.write_bytes(b"eicar-like-payload")
    rule_file = tmp_path / "test.yar"
    rule_file.write_text('rule Test { strings: $a = "eicar" condition: $a }')

    class _InfectedEngine:
        def __init__(self, config: object) -> None:
            self.config = config

        async def scan_file(self, _path: Path) -> SecurityScanResult:
            return SecurityScanResult(
                is_clean=False,
                scanner_engine="yara-x",
                threat_name="Test.Eicar",
            )

    monkeypatch.setattr(scanner_cmd, "YaraRuleScannerAdapter", _InfectedEngine)
    res = runner.invoke(
        app,
        ["scanner", "file", str(target_file), "--rule", str(rule_file)],
    )
    assert res.exit_code == 2
    assert "INFECTED" in res.stdout
    assert "Test.Eicar" in res.stdout


def test_cli_scanner_ping_healthy(monkeypatch) -> None:
    """Verify healthy ClamAV ping reports success."""
    from hexaqueue_cli.commands import scanner as scanner_cmd

    class _HealthyClam:
        def __init__(self, config: object) -> None:
            self.config = config

        async def ping(self) -> bool:
            return True

    monkeypatch.setattr(scanner_cmd, "ClamAvDaemonAdapter", _HealthyClam)
    res = runner.invoke(app, ["scanner", "ping"])
    assert res.exit_code == 0
    assert "healthy" in res.stdout


def test_cli_scanner_daemon_lifecycle(monkeypatch) -> None:
    """Verify hq scanner daemon starts, stops, and prints metrics summary."""
    from hexaqueue_cli.commands import scanner as scanner_cmd
    from hexaqueue_scanner.domain.models import ScannerMetrics

    class _FakeDaemon:
        def __init__(self) -> None:
            self.started = False
            self.stopped = False

        async def start(self) -> None:
            self.started = True

        def is_running(self) -> bool:
            return False

        async def stop(self) -> None:
            self.stopped = True

        def get_metrics(self) -> ScannerMetrics:
            return ScannerMetrics(total_scans=2, approved_scans=2)

    fake = _FakeDaemon()
    monkeypatch.setattr(scanner_cmd, "create_scanner_daemon", lambda **_kwargs: fake)
    res = runner.invoke(app, ["scanner", "daemon", "--poll-interval", "0.1"])
    assert res.exit_code == 0
    assert fake.started is True
    assert fake.stopped is True
    assert "Processed: 2" in res.stdout
