from wrongnumber.config import Chat, Config, State, load_config, save_config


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
