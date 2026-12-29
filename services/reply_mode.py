"""Account-wide speech preference, alongside the account's persistent database.

An OpenVoiceUI account has its own runtime volume. Profiles, browser sessions
and gateway turns within that account all use the same setting.
"""
import json
import logging
import re

from services import paths
from services.safe_open import Anchored


def _setting():
    return Anchored(paths.DB_PATH.parent, 'reply-mode.json')


def text_only() -> bool:
    try:
        return json.loads(_setting().read_text())['text_only'] is not False
    except FileNotFoundError:
        return False
    except (OSError, ValueError, KeyError, TypeError):
        # An unreadable preference must not unexpectedly speak in public.
        logging.getLogger(__name__).warning('Cannot read reply mode, keeping speech off')
        return True


def set_text_only(enabled: bool) -> None:
    if not isinstance(enabled, bool):
        raise ValueError('text_only must be a boolean')
    paths.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    _setting().atomic_write_text(json.dumps({'text_only': enabled}), mode=0o600)


def requested_mode(message: str):
    """Recognize standalone voice controls before any agent or waiting audio."""
    words = ' '.join(re.sub(r'[,!?.]', ' ', message.casefold()).split())
    words = words.removeprefix('please ').removesuffix(' please')
    if re.fullmatch(r'(?:turn (?:the )?voice off|turn off (?:the )?voice|voice off|'
                    r'be quiet just write|just write|(?:replies as )?text only|'
                    r'(?:turn on|enable) text only(?: replies)?)', words):
        return True
    if re.fullmatch(r'(?:turn (?:the )?voice (?:back )?on|turn (?:back )?on (?:the )?voice|'
                    r'voice (?:back )?on|(?:turn off|disable) text only(?: replies)?)', words):
        return False
    return None
