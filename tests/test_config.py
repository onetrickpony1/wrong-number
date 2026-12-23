import pytest

from wrong_number.config import Chat, Config, ConfigError, State, load_config, save_config

RESIDENT = '\n[[resident]]\nname = "notes"\nfolder = "~/Notes"\n'


def test_config_round_trip_keeps_unknown_keys(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text('owner = "@me:x"\nfuture_option = "keep me"\nidle_minutes = 5\n')
    cfg = load_config(path)
    assert cfg.owner == "@me:x" and cfg.idle_minutes == 5
    cfg.show_tools = False
    save_config(cfg, path)
    again = load_config(path)
    assert again.extra == {"future_option": "keep me"}
    assert again.show_tools is False and again.idle_minutes == 5


def read(tmp_path, text, encoding="utf-8"):
    path = tmp_path / "config.toml"
    path.write_text(text, encoding=encoding)
    return load_config(path)


def test_the_documented_tables_can_be_added_to_a_saved_file(tmp_path):
    path = save_config(Config(), tmp_path / "config.toml")
    path.write_text(path.read_text() + RESIDENT + '\n[folders]\nsite = "~/site"\n')
    cfg = load_config(path)
    assert cfg.resident == [{"name": "notes", "folder": "~/Notes"}] and cfg.folders == {"site": "~/site"}


def test_resident_chats_are_saved_as_tables_that_more_can_follow(tmp_path):
    box = {"name": "box", "folder": "~/box", "commands": {"forget": "~/bin/b forget"}, "help": "~/h.md"}
    cfg = Config(resident=[box, {"name": "two", "folder": "/2"}],
                 extra={"later": [{"a": 1}], "table": {"b": {"c": 2}}, "plain": 3})
    path = save_config(cfg, tmp_path / "config.toml")
    assert path.read_text().count("[[resident]]") == 2 and "[resident.commands]" in path.read_text()
    path.write_text(path.read_text() + RESIDENT + "[[later]]\na = 2\n")
    again = load_config(path)
    assert again.resident == [box, {"name": "two", "folder": "/2"}, {"name": "notes", "folder": "~/Notes"}]
    assert again.extra == {"later": [{"a": 1}, {"a": 2}], "table": {"b": {"c": 2}}, "plain": 3}


def test_a_file_an_older_setup_wrote_takes_the_tables_too(tmp_path):
    assert read(tmp_path, "resident = []\nidle_minutes = 5\n" + RESIDENT).resident[0]["name"] == "notes"
    cfg = read(tmp_path, 'resident = [{name = "box", folder = "/b"}]\nfolders = {}\nidle_minutes = 5\n' + RESIDENT
               + '[folders]\nsite = "/s"\n')
    assert [r["name"] for r in cfg.resident] == ["box", "notes"]
    assert cfg.folders == {"site": "/s"} and cfg.idle_minutes == 5


def test_the_default_folder_can_start_with_a_tilde(isolated_home):
    assert Config(default_cwd="~/Projects").cwd == str(isolated_home / "Projects")
    assert Config().cwd == str(isolated_home)


def test_a_chat_saved_with_a_tilde_gets_its_folder(tmp_path, isolated_home):
    s = State(tmp_path / "state.json")
    s.chats["!a"] = Chat("!a", "Site fixes", "~/Projects")
    s.save()
    assert State(s.path).chats["!a"].cwd == str(isolated_home / "Projects")


@pytest.mark.parametrize("line, setting, used", [
    ('idle_minutes = "45"', "idle_minutes", 45),
    ('idle_minutes = "half an hour"', "idle_minutes", 30),
    ("idle_minutes = false", "idle_minutes", 0),
    ('close_idle_days = "0.5"', "close_idle_days", 0.5),
    ('files_keep_days = "for ever"', "files_keep_days", 0),  # never deletes on a guess
    ('terminal_answers = "false"', "terminal_answers", False),
    ('terminal_answers = "phone only"', "terminal_answers", False),
    ('mirror_sessions = "no"', "mirror_sessions", False),
    ("show_tools = 0", "show_tools", False),
    ("auto_title = false", "auto_title", "off"),
    ("permission_mode = 3", "permission_mode", "default"),
    ('folder_roots = "~/Work"', "folder_roots", ["~/Work"]),
    ('folders = "~/Work"', "folders", {}),
    ('[resident]\nname = "notes"\nfolder = "/n"', "resident", [{"name": "notes", "folder": "/n"}]),
])
def test_a_setting_of_the_wrong_type_is_named_and_a_safe_value_used(tmp_path, line, setting, used):
    cfg = read(tmp_path, f'owner = "@me:x"\n{line}\n')
    assert getattr(cfg, setting) == used and type(getattr(cfg, setting)) is type(used)
    assert len(cfg.mistakes) == 1 and f"`{setting}` (line 2)" in cfg.mistakes[0] and not cfg.stops
    again = load_config(save_config(cfg, tmp_path / "again.toml"))  # setup leaves the mistake for you to correct
    assert len(again.mistakes) == 1 and getattr(again, setting) == used


@pytest.mark.parametrize("line", ['extra_args = "--add-dir /data"', 'extra_args = ["--max-turns", 5]', "owner = 5",
                                  'claude_command = ["claude", "-x"]', 'access_token = ["sekrit"]'])
def test_a_setting_that_must_be_right_stops_the_start_without_showing_it(tmp_path, line):
    cfg = read(tmp_path, line + "\n")
    assert len(cfg.stops) == 1 and line.split(" ")[0] in cfg.stops[0] and "sekrit" not in cfg.stops[0]


def test_settings_that_worked_are_no_mistake(tmp_path):
    cfg = read(tmp_path, "idle_minutes = 2.5\nclose_idle_days = 1\nclose_leave_delay_hours = 0\nshow_cost = true\n"
               'extra_args = ["--add-dir", "/data"]\nfiles_dir = "/f"\nsomething_new = "x"\n')
    assert not cfg.mistakes and not cfg.stops
    assert (cfg.idle_minutes, cfg.close_idle_days, cfg.show_cost) == (2.5, 1, True)
    path = save_config(Config(), tmp_path / "all.toml")
    assert not load_config(path).mistakes and not load_config(path).stops


def test_a_byte_order_mark_is_fine(tmp_path):
    assert read(tmp_path, 'owner = "@me:x"\n', encoding="utf-8-sig").owner == "@me:x"


@pytest.mark.parametrize("text, words", [
    ('a = 1\nfiles_dir = "C:\\Users\\you\\Files"\n', ["line 2", "single quotes"]),
    ('a = 1\nfiles_dir = "C:\\Files"\n', ["line 2", "single quotes"]),
    ("model = opus\n", ["line 1", "quotes around it"]),
    ("model = 'a'\nidle_minutes = 1\nmodel = 'b'\n", ["`model` is in it twice", "lines 1 and 3"]),
])
def test_a_file_that_is_not_toml_is_explained(tmp_path, text, words):
    with pytest.raises(ConfigError) as err:
        read(tmp_path, text)
    assert str(tmp_path / "config.toml") in str(err.value)
    assert all(w in str(err.value) for w in words), str(err.value)


def test_a_file_in_another_encoding_is_explained(tmp_path):
    with pytest.raises(ConfigError, match="UTF-8"):
        read(tmp_path, 'owner = "@me:x"\n', encoding="utf-16")


def test_a_backslash_that_became_a_tab_is_named(tmp_path):
    cfg = read(tmp_path, 'files_dir = "C:\\temp"\n')
    assert "`files_dir` (line 1)" in cfg.mistakes[0] and "single quotes" in cfg.mistakes[0]


def test_state_round_trip(tmp_path):
    path = tmp_path / "state.json"
    s = State(path)
    s.lobby = "!l"
    s.chats["!a"] = Chat("!a", "Site fixes", "/tmp", session_id="abc")
    s.save()
    t = State(path)
    assert t.lobby == "!l"
    assert t.find("site FIXES").session_id == "abc"
    assert t.find("!a").name == "Site fixes"


def test_settings_from_before_the_rename_move_over(tmp_path, monkeypatch):
    from wrong_number.config import config_dir

    monkeypatch.delenv("WRONG_NUMBER_HOME", raising=False)
    monkeypatch.delenv("WRONGNUMBER_HOME", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.setattr("sys.platform", "linux")
    old = tmp_path / "wrongnumber"
    old.mkdir()
    (old / "config.toml").write_text("owner = \"@me:x\"\n")
    assert config_dir() == tmp_path / "wrong-number"
    assert (tmp_path / "wrong-number" / "config.toml").exists() and not old.exists()


def test_old_variable_names_still_work(monkeypatch, tmp_path):
    from wrong_number.config import config_dir

    monkeypatch.delenv("WRONG_NUMBER_HOME", raising=False)
    monkeypatch.setenv("WRONGNUMBER_HOME", str(tmp_path / "x"))
    assert config_dir() == tmp_path / "x"
