"""Every translation key and action the code uses has its text and icon."""

import json
from pathlib import Path
import re

import yaml

from custom_components.email_ha.const import (
    ACCESS_MODIFY,
    ACCESS_READ_ONLY,
    CONF_ACCESS,
)

PACKAGE = Path(__file__).parent.parent / "custom_components" / "email_ha"
STRINGS = json.loads((PACKAGE / "translations" / "en.json").read_text())
ICONS = json.loads((PACKAGE / "icons.json").read_text())


def _keys(*modules: str) -> set[str]:
    code = "".join((PACKAGE / module).read_text() for module in modules)
    return set(re.findall(r'translation_key="([a-z_]+)"', code))


def test_exception_keys_translated() -> None:
    """Each key an exception raised in the code names has a message."""
    keys = _keys("__init__.py", "coordinator.py", "services.py")
    assert keys
    for key in keys:
        assert STRINGS["exceptions"][key]["message"], key


def test_entity_keys_translated() -> None:
    """Each sensor translation key has a name and an icon."""
    keys = _keys("sensor.py")
    assert keys == {"unread_count", "total_count", "folders", "last_email"}
    for key in keys:
        assert STRINGS["entity"]["sensor"][key]["name"], key
        assert ICONS["entity"]["sensor"][key]["default"].startswith("mdi:"), key


def test_selector_options_translated() -> None:
    """The access selector's options have their text."""
    assert set(STRINGS["selector"][CONF_ACCESS]["options"]) == {
        ACCESS_READ_ONLY,
        ACCESS_MODIFY,
    }


def test_actions_translated() -> None:
    """Every action has a name, a description, text for each field, and an icon."""
    services = yaml.safe_load((PACKAGE / "services.yaml").read_text())
    assert set(services) == set(STRINGS["services"]) == set(ICONS["services"])
    for name, service in services.items():
        text = STRINGS["services"][name]
        assert text["name"], name
        assert text["description"], name
        assert set(service["fields"]) == set(text["fields"]), name
        assert ICONS["services"][name]["service"].startswith("mdi:"), name
