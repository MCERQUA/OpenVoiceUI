"""DeepSeek is offered in the model picker with both real model ids."""
import json
from pathlib import Path

from services import ai_providers

EXPECTED = {"deepseek-flash", "deepseek-v4-pro"}


def _check(entry):
    assert entry["envKey"] == "DEEPSEEK_API_KEY"
    assert entry["baseUrl"] == "https://api.deepseek.com/anthropic"
    assert entry["api"] == "anthropic-messages"
    assert {m["id"] for m in entry["models"]} == EXPECTED
    assert all(m["contextWindow"] == 1048576 for m in entry["models"])


def test_inline_default_has_deepseek():
    _check(ai_providers._DEFAULT_AI_PROVIDERS["deepseek"])


def test_config_file_has_deepseek():
    raw = json.loads(Path(ai_providers._CONFIG_PATH).read_text())
    _check(raw["providers"]["deepseek"])


def test_loader_offers_deepseek():
    _check(ai_providers.load_ai_providers()["deepseek"])
