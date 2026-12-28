"""Native-memory settings: changed only when asked, and given back (SDK-2227)."""

import json
import os

import pytest


@pytest.fixture
def am(suite, isolated_modules):
    if suite.name != "claude-code":
        pytest.skip("Claude settings")
    return isolated_modules(suite, "_auto_memory")


@pytest.fixture(autouse=True)
def nothing_asked(monkeypatch):
    for name in ("COGNEE_DISABLE_AUTO_MEMORY", "CLAUDE_PLUGIN_OPTION_DISABLE_CLAUDE_MEMORY"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_DISABLE_AUTO_MEMORY", raising=False)


def test_cloud_mode_changes_nothing_unless_asked(am):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "dark"}')
    notice = am.sync(cloud=True)
    assert "does not change it" in notice and "/memory" in notice
    assert am.sync(cloud=True) == ""  # said once
    assert settings.read_text() == '{"theme": "dark"}'
    assert not am.state()["plugin_owned"] and not am.state()["asked_for"]


def test_nothing_is_said_when_claude_memory_is_already_off(am):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"autoMemoryEnabled":false}')
    assert am.sync(cloud=True) == ""
    assert settings.read_text() == '{"autoMemoryEnabled":false}'


@pytest.mark.parametrize(
    "name", ["COGNEE_DISABLE_AUTO_MEMORY", "CLAUDE_PLUGIN_OPTION_DISABLE_CLAUDE_MEMORY"]
)
def test_asking_turns_it_off_and_says_how_to_undo(am, monkeypatch, name):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "dark"}')
    monkeypatch.setenv(name, "true")
    notice = am.sync(cloud=True)
    assert "as you asked" in notice and "/memory" in notice and "removed" in notice
    assert json.loads(settings.read_text()) == {"theme": "dark", "autoMemoryEnabled": False}
    assert am.sync(cloud=True) == ""
    # No longer asked: the setting comes back, and the advice is not repeated after it.
    monkeypatch.delenv(name)
    assert "gave back" in am.sync(cloud=True)
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert am.sync(cloud=True) == ""


def test_the_variable_wins_over_the_option(am, monkeypatch):
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_DISABLE_CLAUDE_MEMORY", "true")
    monkeypatch.setenv("COGNEE_DISABLE_AUTO_MEMORY", "false")
    assert not am.is_asked_for()
    monkeypatch.setenv("COGNEE_DISABLE_AUTO_MEMORY", "true")
    monkeypatch.setenv("CLAUDE_PLUGIN_OPTION_DISABLE_CLAUDE_MEMORY", "false")
    assert am.is_asked_for()


def test_a_setting_an_earlier_version_turned_off_is_given_back(am):
    """Before 1.8.18 cloud mode turned it off without asking: the marker says so."""
    settings, marker = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "dark", "autoMemoryEnabled": false}')
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"owned": True, "previous_present": False}))
    assert "gave back" in am.sync(cloud=True)
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert am.sync(cloud=True) == ""


def test_set_once_restore_missing_value(am, monkeypatch):
    settings, marker = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"statusLine": "mine"}))
    assert "next session" in am.configure()
    assert am.configure() == ""
    assert am.state()["plugin_owned"]
    assert json.loads(settings.read_text()) == {"statusLine": "mine", "autoMemoryEnabled": False}
    monkeypatch.setenv("COGNEE_DISABLE_AUTO_MEMORY", "false")
    assert "gave back" in am.sync(cloud=True)
    assert json.loads(settings.read_text()) == {"statusLine": "mine"}
    assert not am.state()["plugin_owned"]


def test_explicit_true_is_respected_and_reported_once(am):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"autoMemoryEnabled":true}')
    assert "left Claude's auto memory on" in am.configure()
    assert am.configure() == ""
    assert settings.read_text() == '{"autoMemoryEnabled":true}'
    assert not am.restore()


def test_preexisting_false_is_not_owned(am):
    settings, marker = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"autoMemoryEnabled":false}')
    assert am.configure() == ""
    assert not marker.exists()
    assert not am.restore()


def test_user_edit_after_plugin_write_survives_cleanup(am):
    am.configure()
    settings, marker = am._paths()
    settings.write_text('{"autoMemoryEnabled":true,"theme":"dark"}')
    assert am.restore()
    assert json.loads(settings.read_text()) == {"autoMemoryEnabled": True, "theme": "dark"}
    assert not marker.exists()


def test_corrupt_settings_preserved(am):
    settings, marker = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text("{bad")
    with pytest.raises(ValueError):
        am.configure()
    assert settings.read_text() == "{bad"
    assert not marker.exists()


def test_renderer_cleanup_restores_setting(am, suite, isolated_modules):
    am.configure()
    renderer = isolated_modules(suite, "cognee_statusline_render")
    renderer._evict_own_statusline()
    assert am.state()["enabled"] == "default"


def test_settings_keep_formatting_permissions_and_symlink(am, tmp_path):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    real = tmp_path / "dotfiles" / "claude-settings.json"
    real.parent.mkdir()
    real.write_text('{\n    "theme": "dark"\n}\n')
    real.chmod(0o644)
    try:
        settings.symlink_to(real)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    am.configure()
    assert settings.is_symlink() and settings.resolve() == real.resolve()
    assert real.read_text() == '{\n    "theme": "dark",\n    "autoMemoryEnabled": false\n}\n'
    if os.name != "nt":
        assert real.stat().st_mode & 0o777 == 0o644
    assert am.restore()
    assert real.read_text() == '{\n    "theme": "dark"\n}\n'


def test_single_line_settings_stay_single_line(am):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme":"dark"}')
    am.configure()
    assert settings.read_text() == '{"theme": "dark", "autoMemoryEnabled": false}'


def test_user_removing_the_key_is_respected(am):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "dark"}')
    assert "next session" in am.configure()
    settings.write_text('{"theme": "dark"}')  # the user deletes our setting
    assert am.configure() == ""
    assert am.configure() == ""
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert not am.restore()


def test_asking_again_after_the_option_was_off_counts(am, monkeypatch):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text("{}")
    monkeypatch.setenv(am.ENV, "true")
    assert "as you asked" in am.sync(cloud=True)
    settings.write_text("{}")  # the user deletes the line, as the README says
    assert am.sync(cloud=True) == ""  # and that holds while the option stays on
    assert settings.read_text() == "{}"
    monkeypatch.setenv(am.ENV, "false")
    am.sync(cloud=True)
    monkeypatch.setenv(am.ENV, "true")
    assert "as you asked" in am.sync(cloud=True)
    assert json.loads(settings.read_text()) == {"autoMemoryEnabled": False}


def test_restore_without_marker_leaves_claude_dir_alone(am):
    settings, _ = am._paths()
    assert not am.restore()
    assert not settings.parent.exists()


def test_local_mode_gives_the_setting_back(am, monkeypatch):
    settings, marker = am._paths()
    settings.parent.mkdir(parents=True)
    settings.write_text('{"theme": "dark"}')
    monkeypatch.setenv("COGNEE_DISABLE_AUTO_MEMORY", "true")
    assert "next session" in am.sync(cloud=True)
    assert "gave back" in am.sync(cloud=False)
    assert json.loads(settings.read_text()) == {"theme": "dark"}
    assert not marker.exists()
    assert am.sync(cloud=False) == ""


def write_settings(am, text):
    settings, _ = am._paths()
    settings.parent.mkdir(parents=True, exist_ok=True)
    settings.write_text(text)
    return settings


def test_the_row_asks_only_while_both_memories_are_on_and_nothing_is_decided(am, monkeypatch):
    settings = write_settings(am, "{}")
    assert am.should_ask(cloud=True) and not am.should_ask(cloud=False)
    for name, value in (
        (am.ENV, "false"),
        (am.ENV, "true"),
        (am.OPTION_ENV, "true"),
        ("CLAUDE_CODE_DISABLE_AUTO_MEMORY", "1"),
    ):
        with monkeypatch.context() as patch:
            patch.setenv(name, value)
            assert not am.should_ask(cloud=True), (name, value)
    settings.write_text('{"autoMemoryEnabled": false}')
    assert not am.should_ask(cloud=True)


def test_only_the_row_or_the_notice_speaks(am):
    write_settings(am, "{}")
    assert am.sync(cloud=True, row_drawn=True) == ""
    assert "does not change it" in am.sync(cloud=True)


def test_keep_both_changes_nothing_and_is_not_asked_again(am, capsys):
    settings = write_settings(am, '{"theme": "dark"}')
    assert am.main(["--choose", "both"]) == 0
    assert "both memories stay on" in capsys.readouterr().out
    assert settings.read_text() == '{"theme": "dark"}'
    assert not am.should_ask(cloud=True)
    assert am.sync(cloud=True) == ""
    assert settings.read_text() == '{"theme": "dark"}'


@pytest.mark.parametrize("before", ["{}", '{"autoMemoryEnabled": true}'])
def test_only_cognee_turns_it_off_until_the_user_turns_it_on(am, capsys, before):
    settings = write_settings(am, before)
    assert am.main(["--choose", "cognee"]) == 0
    assert "/memory" in capsys.readouterr().out
    assert json.loads(settings.read_text()) == {"autoMemoryEnabled": False}
    assert not am.should_ask(cloud=True)
    assert am.sync(cloud=True) == ""
    assert json.loads(settings.read_text()) == {"autoMemoryEnabled": False}
    settings.write_text('{"autoMemoryEnabled": true}')  # /memory
    am.sync(cloud=True)
    assert json.loads(settings.read_text()) == {"autoMemoryEnabled": True}


def test_only_cognee_counts_after_the_user_deleted_the_line_before(am, monkeypatch):
    settings = write_settings(am, "{}")
    monkeypatch.setenv(am.ENV, "true")
    am.sync(cloud=True)
    settings.write_text("{}")
    am.sync(cloud=True)
    monkeypatch.delenv(am.ENV)
    am.choose("cognee")
    assert json.loads(settings.read_text()) == {"autoMemoryEnabled": False}


def test_a_choice_that_cannot_be_carried_out_is_not_kept(am, capsys):
    settings = write_settings(am, "not json")
    assert am.main(["--choose", "cognee"]) == 1
    assert capsys.readouterr().err
    assert settings.read_text() == "not json"
    assert am._read_choice() == ""
