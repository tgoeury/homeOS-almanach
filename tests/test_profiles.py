"""
Profils homeOS : sélecteur du portail dans la page, SDK copiés tels quels.
"""

from __future__ import annotations

import pytest

from tests.helpers import PORTAL, ROOT, run_py

_PAGE = (
    "import app\n"
    "r = app.server.test_client().get('/')\n"
    "html = r.get_data(as_text=True)\n"
    "print(r.status_code, 'profile-picker.js' in html, 'data-service=\"extended_dashboard\"' in html)\n"
)


def test_page_renders_when_portal_down(tmp_path):
    """Portail injoignable : la page s'affiche, avec la balise du sélecteur."""
    res = run_py(_PAGE, HOMEOS_CONFIG_FILE=str(tmp_path / "absent.yml"),
                 HOMEOS_PORTAL_URL="http://127.0.0.1:9")
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().splitlines()[-1] == "200 True True"


def test_no_picker_without_portal_url(tmp_path):
    res = run_py(_PAGE, HOMEOS_CONFIG_FILE=str(tmp_path / "absent.yml"))
    assert res.returncode == 0, res.stderr
    assert res.stdout.strip().splitlines()[-1] == "200 False False"


@pytest.mark.parametrize("name", ["homeos_config.py", "homeos_profiles.py"])
def test_sdk_copied_verbatim(name):
    ref = PORTAL / "sdk" / name
    if not ref.is_file():
        pytest.skip("dépôt du portail absent")
    assert (ROOT / name).read_bytes() == ref.read_bytes()
