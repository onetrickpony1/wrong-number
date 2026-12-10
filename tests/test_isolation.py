import os
from pathlib import Path

from conftest import REAL_HOME
from wrong_number.config import config_dir


def test_config_dir_never_resolves_under_the_real_home(tmp_path_factory):
    # On Windows the temp folder itself is inside your home (AppData\Local\Temp): a folder there is still a test
    # folder, anything else under the real home is not
    d = config_dir().resolve()
    temp = tmp_path_factory.getbasetemp().resolve()
    assert d.is_relative_to(temp) or not d.is_relative_to(REAL_HOME.resolve()), f"{d} is inside the real home"


def test_home_variables_point_at_the_temp_home(isolated_home):
    assert Path.home().resolve() == isolated_home.resolve()
    assert Path(os.path.expanduser("~")).resolve() == isolated_home.resolve()
    assert config_dir().resolve().is_relative_to(isolated_home.resolve())
    for name in ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_STATE_HOME",
                 "XDG_DATA_HOME", "XDG_CACHE_HOME", "WRONG_NUMBER_HOME"):
        assert Path(os.environ[name]).resolve().is_relative_to(isolated_home.resolve()), name
