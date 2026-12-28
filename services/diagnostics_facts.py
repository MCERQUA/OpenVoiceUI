"""What /api/diagnostics says about now: the framework and voice of the active profile, and the turns really answered."""
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path


def voice_setup() -> dict:
    """{'framework', 'tts_provider'} of the active profile; a value that cannot be read is None."""
    out = {'framework': None, 'tts_provider': None}
    try:
        import routes.profiles as profiles_mod
        from profiles.manager import get_profile_manager
        from services.health import _active_gateway_id
        out['framework'] = _active_gateway_id()
        profile = get_profile_manager().get_profile(profiles_mod._active_profile_id)
        out['tts_provider'] = getattr(getattr(profile, 'voice', None), 'tts_provider', None)
    except Exception:
        pass
    return out


def last_hour_cutoff() -> str:
    """created_at is written as local ISO time ("T" in it), so it is compared with the same shape."""
    return (datetime.now() - timedelta(hours=1)).isoformat()


def turn_counts(db_path):
    """{'this_month', 'last_hour'} from the timing log, or None when it cannot be read."""
    if not Path(db_path).is_file():
        return None
    try:
        conn = sqlite3.connect(db_path)
        try:
            month, hour = conn.execute(
                'SELECT COUNT(CASE WHEN substr(created_at, 1, 7) = ? THEN 1 END), '
                'COUNT(CASE WHEN created_at > ? THEN 1 END) FROM conversation_metrics',
                (datetime.now().strftime('%Y-%m'), last_hour_cutoff())).fetchone()
        finally:
            conn.close()
    except sqlite3.Error:
        return None
    return {'this_month': month, 'last_hour': hour}
