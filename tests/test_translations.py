"""Every translation key the code uses has its text and icon."""

import json
from pathlib import Path
import re

PACKAGE = Path(__file__).parent.parent / "custom_components" / "email_ha"
STRINGS = json.loads((PACKAGE / "translations" / "en.json").read_text())
ICONS = json.loads((PACKAGE / "icons.json").read_text())


def test_exception_keys_translated() -> None:
    """Each key an exception raised in the code names has a message."""
    keys = set(
        re.findall(
            r'translation_key="([a-z_]+)"',
            "".join(
                (PACKAGE / name).read_text()
                for name in ("services.py", "coordinator.py")
            ),
        )
    )
    assert keys
    for key in keys:
        assert STRINGS["exceptions"][key]["message"], key


def test_entity_keys_translated() -> None:
    """Each sensor translation key has a name and an icon."""
    keys = set(
        re.findall(r'translation_key="([a-z_]+)"', (PACKAGE / "sensor.py").read_text())
    )
    assert keys == {"unread_count", "total_count", "folders", "last_email"}
    for key in keys:
        assert STRINGS["entity"]["sensor"][key]["name"], key
        assert ICONS["entity"]["sensor"][key]["default"].startswith("mdi:"), key


def test_action_icon() -> None:
    """The action has an icon."""
    assert ICONS["services"]["query_emails"]["service"].startswith("mdi:")
