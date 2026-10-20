"""Tests for the Mistral Vibe target in the Skill installer."""

from pathlib import Path

from scihub_cli import skill_installer


def test_parse_targets_accepts_mistral_vibe_explicitly():
    assert skill_installer._parse_targets(["mistral-vibe"]) == ["mistral-vibe"]


def test_target_paths_use_the_vibe_skills_directory(monkeypatch, tmp_path: Path):
    monkeypatch.delenv("VIBE_HOME", raising=False)
    monkeypatch.setattr(skill_installer, "_home", lambda: tmp_path)

    paths = skill_installer.target_paths()

    assert paths["mistral-vibe"] == tmp_path / ".vibe" / "skills" / "scihub-cli"


def test_vibe_home_env_var_overrides_the_default(monkeypatch, tmp_path: Path):
    monkeypatch.setenv("VIBE_HOME", str(tmp_path / "custom-vibe"))

    paths = skill_installer.target_paths()

    assert paths["mistral-vibe"] == tmp_path / "custom-vibe" / "skills" / "scihub-cli"


def test_install_skill_reaches_the_vibe_target(monkeypatch, tmp_path: Path):
    paths = {
        target: tmp_path / target / "skills" / "scihub-cli"
        for target in skill_installer.DEFAULT_TARGETS
    }
    monkeypatch.setattr(skill_installer, "target_paths", lambda: paths)

    installed = skill_installer.install_skill(["mistral-vibe"])

    assert installed == [paths["mistral-vibe"]]
    assert (
        (paths["mistral-vibe"] / "SKILL.md")
        .read_text(encoding="utf-8")
        .startswith("---\nname: scihub-cli\n")
    )


def test_vibe_mcp_add_command_registers_the_server():
    """The documented one-liner must be the exact Vibe CLI invocation."""
    from scihub_cli.mcp_server import vibe_mcp_add_command

    command = vibe_mcp_add_command()

    assert command[0] == "vibe"
    assert "mcp" in command and "add" in command
    assert "--transport" in command
    assert "stdio" in command
    assert "--command" in command
    assert "uvx" in command
    assert any("scihub-cli[mcp]" in arg for arg in command)
    assert any(arg.endswith("scihub-mcp") for arg in command)


def test_vibe_mcp_add_command_uses_a_bare_url_for_the_remote_transport():
    from scihub_cli.mcp_server import vibe_mcp_add_command

    command = vibe_mcp_add_command(remote_url="https://example.com/mcp")

    assert "--url" in command
    assert "https://example.com/mcp" in command
    assert "streamable-http" in command
    assert "--command" not in command
