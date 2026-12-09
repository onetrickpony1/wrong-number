from pathlib import Path

from conftest import REAL_HOME
from wrong_number.config import config_dir


def test_config_dir_never_resolves_under_the_real_home():
    d = config_dir().resolve()
    assert not d.is_relative_to(REAL_HOME.resolve()), f"{d} is inside the real home {REAL_HOME}"


def test_home_variables_point_at_the_temp_home(isolated_home):
    assert Path.home().resolve() == isolated_home.resolve()
    assert config_dir().resolve().is_relative_to(isolated_home.resolve())
