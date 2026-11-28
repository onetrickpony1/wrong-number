from wrong_number.config import Chat, Config, State, load_config, save_config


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
