"""Fresh-shell diagnostics must not launch a display or mutate a Compose project."""
from contextlib import nullcontext
from pathlib import Path
from subprocess import CalledProcessError
from unittest.mock import Mock

import pytest
import run_wayland


def test_sdk_probe_is_independent_of_native_gtk_and_packaged_app(monkeypatch, capsys):
    probe = Mock(side_effect=["3.14.1 4 24 2", "D-Bus 1.16.6", "mutter 48.7", "PipeWire 1.4.2"])
    command = Mock(side_effect=CalledProcessError(1, "flatpak info"))
    monkeypatch.setattr(run_wayland.subprocess, "check_output", probe)
    monkeypatch.setattr(run_wayland.subprocess, "run", command)
    assert run_wayland.check_ready() == 0
    sdk = probe.call_args_list[0].args[0]
    assert sdk[:4] == ["flatpak", "run", "--sandbox", "--command=python3"]
    manifest = run_wayland.CONFIG
    assert f"{manifest['sdk']}//{manifest['runtime-version']}" in sdk
    assert [call.args[0] for call in probe.call_args_list[1:]] == [
        ["dbus-daemon", "--version"], ["mutter", "--version"], ["pipewire", "--version"]]
    command.assert_called_once()
    assert command.call_args.args[0][:2] == ["flatpak", "info"]
    output = capsys.readouterr().out
    assert "Python 3.14.1, GTK 4.24.2" in output and "unavailable" in output


@pytest.mark.parametrize("missing", ["flatpak", "dbus-daemon", "mutter", "pipewire"])
def test_missing_prerequisite_fails_readiness(monkeypatch, capsys, missing):
    def probe(argv, **kwargs):
        if argv[0] == missing:
            raise FileNotFoundError(missing)
        return "3.14.1 4 24 2" if argv[0] == "flatpak" else "version"

    monkeypatch.setattr(run_wayland.subprocess, "check_output", probe)
    monkeypatch.setattr(run_wayland.subprocess, "run", Mock())
    assert run_wayland.check_ready() == 1
    output = capsys.readouterr().out
    assert missing in output and "Next:" in output


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[1] / "dev"))
    import setup

    dev = setup.DEV
    (tmp_path / "compose.yaml").write_bytes((dev / "compose.yaml").read_bytes())
    for name in ("DEV", "LOCAL", "CLIENT", "CERT", "KEY", "PASSWORD", "TOKEN"):
        monkeypatch.setattr(setup, name, tmp_path / getattr(setup, name).relative_to(dev))
    for path in (tmp_path / ".env", tmp_path / "https.conf", setup.CERT, setup.KEY, setup.PASSWORD, setup.TOKEN):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("test-secret")
    monkeypatch.setattr(setup.socket, "create_connection", Mock(return_value=nullcontext()))
    monkeypatch.setattr(setup, "api", Mock(side_effect=AssertionError))
    monkeypatch.setattr(setup.subprocess, "check_output", Mock())
    return setup


def test_stopped_project_is_not_a_missing_engine_or_a_port_conflict(project):
    command = project.subprocess.check_output
    command.side_effect = [FileNotFoundError, "version", "", "version", "romm exited"]
    with pytest.raises(SystemExit, match="unavailable"):
        project.ready(False)
    with pytest.raises(SystemExit, match="Port occupied"):
        project.ready(False)
    project.socket.create_connection.side_effect = ConnectionRefusedError
    with pytest.raises(SystemExit, match="stopped.*setup.py verify"):
        project.ready(False)
    assert all(call.args[0][1:3] in (("compose", "version"), ("ps", "--all"))
               for call in command.call_args_list)
    project.api.assert_not_called()


def test_podman_only_probes_heartbeat_and_rejects_wrong_version(project, capsys):
    services = "db running 3306/tcp\nromm running 127.0.0.1:8443->8443/tcp"
    project.subprocess.check_output.side_effect = ["version", "true", services] * 2
    project.api.side_effect = [{"SYSTEM": {"VERSION": "0.0.0"}}]
    with pytest.raises(SystemExit, match="Version mismatch"):
        project.ready(True)
    project.api.assert_called_once_with("heartbeat", timeout=3)
    output = capsys.readouterr().out
    assert "podman-compose" in output and "rommfolio-dev" in output and "8443" in output
    expected = output.split("configured RomM ")[1].split()[0]
    project.api.side_effect = [{"SYSTEM": {"VERSION": expected, "SHOW_SETUP_WIZARD": False}}]
    project.ready(True)
    assert "Next: python3 dev/setup.py check" in capsys.readouterr().out


def test_bad_heartbeat_never_echoes_server_response(project, capsys):
    project.subprocess.check_output.side_effect = [
        "version", "db running\nromm running 127.0.0.1:8443->8443/tcp"]
    project.api.side_effect = [{"SYSTEM": {"VERSION": "test-secret"}}]
    with pytest.raises(SystemExit, match="heartbeat unavailable") as error:
        project.ready(False)
    captured = capsys.readouterr()
    assert "test-secret" not in captured.out + captured.err + str(error.value)


@pytest.mark.parametrize("running", [(), ("db",), ("db", "romm")])
def test_verification_restores_only_started_services(project, monkeypatch, running):
    (project.LOCAL / "baseline.json").write_text("{}")
    stack = {name: (name, name in running) for name in ("db", "romm")}
    monkeypatch.setattr(project, "inspect_stack", lambda *_: stack)
    command = project.subprocess.check_output
    command.side_effect = None
    command.return_value = '[{"State":{"Status":"running","Health":{"Status":"healthy"}}}]'
    project.api.side_effect = [{"SYSTEM": {"VERSION": "0.0.0", "SHOW_SETUP_WIZARD": False}}]
    with pytest.raises(SystemExit, match="version"):
        project.verify(False, True)
    started = [name for name in stack if name not in running]
    changes = [args[0][1:] for args, _ in command.call_args_list if args[0][1] in ("start", "stop")]
    assert changes == ([("start", name) for name in started]
                       + [("stop", name) for name in reversed(started)])
    project.api.assert_called_once_with("heartbeat", timeout=5)


def test_missing_baseline_never_starts_or_repins(project):
    with pytest.raises(SystemExit, match="baseline.json"):
        project.verify(False, False)
    assert project.subprocess.check_output.call_count == 1
    assert not (project.LOCAL / "baseline.json").exists()


def test_foreign_checkout_is_not_our_project(project):
    probe = Mock(side_effect=["a b", '[{"Config":{"Labels":{"com.docker.compose.project":'
                                     '"rommfolio-dev","com.docker.compose.project.working_dir":'
                                     '"/another/dev","com.docker.compose.service":"db"}}}]'])
    with pytest.raises(SystemExit, match="ownership"):
        project.inspect_stack("docker", "rommfolio-dev", probe)


def test_health_timeout_stops_database_without_starting_romm(project, monkeypatch):
    (project.LOCAL / "baseline.json").write_text("{}")
    monkeypatch.setattr(project, "inspect_stack", lambda *_: {"db": ("db-id", False)})
    monkeypatch.setattr(project.time, "monotonic", Mock(side_effect=[0, 181]))
    command = project.subprocess.check_output
    command.side_effect = ["version", "db-id", '[{"State":{"Status":"running"}}]', "db-id"]
    with pytest.raises(SystemExit, match="db not healthy"):
        project.verify(False, True)
    assert command.call_args.args[0] == ("docker", "stop", "db-id")
    project.api.assert_not_called()


def test_flatpak_and_external_frontend_share_only_test_folders(project, monkeypatch):
    from unittest.mock import patch

    root = project.CLIENT
    execute = Mock()
    monkeypatch.setattr(project.os, "execlp", execute)
    with patch.dict(project.os.environ):
        project.prepare_client()
        assert project.os.environ["XDG_DATA_HOME"] == str(root / "data")
        project.frontend()
        home = root / "frontend"
        execute.assert_called_once_with("es-de", "es-de", "--home", str(home), "--no-update-check")
        assert project.os.environ["HOME"] == str(home)
        for link, folder in (("ROMs", "roms"), ("ES-DE/gamelists", "gamelists"), ("ES-DE/downloaded_media", "media")):
            assert (home / link).resolve(strict=True) == root / folder

        (home / "ROMs").unlink()
        (home / "ROMs").symlink_to(project.LOCAL)
        with pytest.raises(SystemExit, match="Unexpected frontend link"):
            project.frontend()
        execute.assert_called_once()


def test_private_reset_requires_ownership_and_archives_client(project, monkeypatch):
    import private

    root = project.DEV
    monkeypatch.setattr(project, "SOURCE", root)
    (root / "compose.yaml").write_text("name: rommfolio-private")
    (root / "seeded").touch()
    project.CLIENT.mkdir()
    save = project.CLIENT / "save"
    save.write_bytes(b"retained")
    inspect = Mock(side_effect=SystemExit("Unexpected volume owner"))
    monkeypatch.setattr(project, "inspect_stack", inspect)
    with pytest.raises(SystemExit, match="volume owner"):
        private.manage("reset", False)
    project.subprocess.check_output.assert_not_called()
    assert save.exists() and project.TOKEN.exists()

    inspect.side_effect = None
    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", Mock(side_effect=PermissionError))
        with pytest.raises(PermissionError):
            private.manage("reset", False)
    project.subprocess.check_output.assert_not_called()
    assert save.exists() and project.TOKEN.exists() and (root / "seeded").exists()

    private.manage("reset", False)
    project.subprocess.check_output.assert_called_once_with(
        ("docker", "compose", "-p", "rommfolio-private", "-f", "compose.yaml", "down", "-v"),
        cwd=root, text=True)
    assert not (root / "seeded").exists() and not project.TOKEN.exists()
    assert not project.CLIENT.exists()
    assert next(root.glob("reset-*/flatpak/save")).read_bytes() == b"retained"
