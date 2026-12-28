"""An add-on whose keys the account already holds is marked; one that was put aside is not offered."""
import json

import pytest

import services.plugins as plugins


@pytest.mark.parametrize('needed, value, marked', [
    (['DEMO_CRM_KEY'], 'x', True), (['DEMO_CRM_KEY'], ' ', False), (['DEMO_CRM_KEY'], None, False),
    (['DEMO_CRM_KEY', 'DEMO_OTHER_KEY'], 'x', False), ([], 'x', False), (None, 'x', False), ('DEMO_CRM_KEY', 'x', False)])
def test_marked_only_when_every_key_is_there(tmp_path, monkeypatch, needed, value, marked):
    monkeypatch.delenv('DEMO_OTHER_KEY', raising=False)
    monkeypatch.setenv('DEMO_CRM_KEY', value) if value is not None else monkeypatch.delenv('DEMO_CRM_KEY', raising=False)
    monkeypatch.setattr(plugins, 'PLUGIN_CATALOG_DIR', tmp_path)
    monkeypatch.setattr(plugins, '_registry', {})
    monkeypatch.setattr(plugins, '_fetch_remote_registry', lambda: [])
    for name in ('crm', 'old-tool.removed'):
        (tmp_path / name).mkdir()
        (tmp_path / name / 'plugin.json').write_text(json.dumps({'id': name, 'requires_env': needed}))
    assert [(p['id'], p['_connected']) for p in plugins.get_available_plugins()] == [('crm', marked)]
