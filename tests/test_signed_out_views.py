"""What the open music, profile, voice and Suno addresses answer without a sign-in.

The addresses stay open for the shared lists (public canvas pages play from them; the agent asks for the newest
song and the voices without a key). Everything that moves the player, puts words into the agent's context or
belongs to the owner needs a sign-in or the agent key.
"""
import pytest

KEY = 'agent-key-signed-out'
AGENT = {'X-Agent-Key': KEY}


@pytest.fixture()
def app_client(tmp_path, monkeypatch):
    pytest.importorskip('flask_cors')
    pytest.importorskip('flask_limiter')
    pytest.importorskip('flask_sock')
    monkeypatch.setenv('CLERK_PUBLISHABLE_KEY', 'pk_test_ZHVtbXkuY2xlcmsuYWNjb3VudHMuZGV2JA')
    monkeypatch.setenv('AGENT_API_KEY', KEY)

    import routes.music as music
    import routes.profiles as profiles
    import routes.suno as suno
    import routes.voice_tool as voice_tool
    import services.auth as auth
    import services.voice_tool_state as voice_state
    from app import create_app

    library, generated, state = tmp_path / 'music', tmp_path / 'generated_music', tmp_path / 'state'
    for folder in (library, generated, state):
        folder.mkdir()
    (library / 'open-tune.mp3').write_bytes(b'a')
    (library / 'own-tune.mp3').write_bytes(b'bb')
    (library / 'put-away.mp3').write_bytes(b'ccc')
    (generated / 'fresh.mp3').write_bytes(b'dddd')
    monkeypatch.setattr(music, 'SONG_STATE_DIR', state)
    monkeypatch.setattr(music, 'MUSIC_DIR', library)
    monkeypatch.setattr(music, 'GENERATED_MUSIC_DIR', generated)
    monkeypatch.setattr(music, 'SHUFFLE_BAG_PATH', tmp_path / 'bags.json')
    for key, value in (('current_playlist', 'library'), ('current_track', None), ('playing', False),
                       ('next_track', None), ('dj_transition_pending', False), ('volume', 0.5)):
        monkeypatch.setitem(music.current_music_state, key, value)

    # "Bearer good" is the signed-in owner; nothing else is anybody
    monkeypatch.setattr(auth, 'verify_clerk_token', lambda token: 'user_owner' if token == 'good' else None)

    monkeypatch.setattr(voice_tool.vm, 'agent_voice_catalog', lambda refresh=False: [])
    monkeypatch.setattr(voice_tool.vm, 'cast_for', lambda catalog: [])
    monkeypatch.setattr(voice_tool, '_profile_voice', lambda: 'voice-a')
    monkeypatch.setattr(voice_state, 'load_state', lambda: {
        'sticky': {'profile_id': 'default', 'provider': 'p', 'voice': 'v', 'at': '2026-01-01T00:00:00',
                   'asked_by': 'the owner by name', 'reason': 'private reason', 'previous': None},
        'history': [], 'mlx_granted': []})

    app, _ = create_app(config_override={'TESTING': True, 'RATELIMIT_ENABLED': False})
    for bp in (music.music_bp, profiles.profiles_bp, suno.suno_bp, voice_tool.voice_tool_bp):
        app.register_blueprint(bp)
    client = app.test_client(use_cookies=False)

    owner = {'Authorization': 'Bearer good'}
    made = client.post('/api/music/playlists', json={'name': 'Secret list'}, headers=owner).get_json()
    own_list = made['playlist']['id']
    for body in ({'action': 'add', 'songs': ['library/own-tune.mp3'], 'to': own_list},
                 {'action': 'other', 'songs': ['library/put-away.mp3']}):
        answer = client.post('/api/music/manage', json=body, headers=owner)
        assert answer.status_code == 200, answer.get_json()
    music.current_music_state['current_playlist'] = own_list
    return client, music, own_list


def _player(music):
    return dict(music.current_music_state)


def _names(answer):
    return sorted(t['filename'] for t in answer.get_json()['tracks'])


def test_signed_out_gets_the_shared_lists_and_moves_nothing(app_client):
    client, music, _ = app_client
    before = _player(music)
    for query in ('', '?action=list', '?action=list&playlist=library', '?playlist=music'):
        answer = client.get('/api/music' + query)
        assert answer.status_code == 200 and answer.get_json()['playlist'] == 'library', (query, answer.data)
        assert _names(answer) == ['open-tune.mp3', 'own-tune.mp3'], query     # never the song put away
    assert _names(client.get('/api/music?action=list&playlist=generated')) == ['fresh.mp3']
    assert client.get('/api/music?action=latest').get_json()['track']['filename'] == 'fresh.mp3'
    assert _player(music) == before


@pytest.mark.parametrize('query', [
    'action=play', 'action=play&track=open-tune', 'action=pause', 'action=resume', 'action=stop', 'action=skip',
    'action=next', 'action=next_up', 'action=volume&volume=100', 'action=status', 'action=shuffle', 'action=sync',
    'action=confirm&reservation_id=x', 'action=spotify&track=any+words', 'action=external&title=any+words',
    'action=list&playlist=other', 'action=latest&playlist=other',
])
def test_signed_out_cannot_move_the_player_or_read_it(app_client, query):
    client, music, own_list = app_client
    before = _player(music)
    for headers in ({}, {'X-Agent-Key': 'wrong'}, {'Authorization': 'Bearer bad'}, {'Cookie': '__session=old'}):
        answer = client.get('/api/music?' + query, headers=headers)
        assert answer.status_code == 401, (query, headers, answer.data)
        assert client.head('/api/music?' + query, headers=headers).status_code == 401
    assert client.get(f'/api/music?action=list&playlist={own_list}').status_code == 401
    assert client.get('/api/music?action=list&playlist=pl_never').status_code == 401     # no telling which exist
    assert _player(music) == before


def test_signed_out_learns_nothing_about_own_lists_or_the_next_song(app_client):
    client, music, _ = app_client
    music.current_music_state.update(next_track={'name': 'own-tune', 'filename': 'own-tune.mp3'},
                                     dj_transition_pending=True)
    for path in ('/api/music/playlists', '/api/music/transition', '/api/music/manage',
                 '/api/music/playlist/library/order', '/api/music/playlist/generated/order'):
        answer = client.get(path)
        assert answer.status_code == 401, path
        assert b'Secret list' not in answer.data and b'own-tune' not in answer.data
    assert music.current_music_state['dj_transition_pending'] is True, 'a stranger used up the transition'
    assert client.get('/api/music/transition', headers=AGENT).get_json()['transition_pending'] is True


@pytest.mark.parametrize('headers', [AGENT, {'Authorization': 'Bearer good'}, {'Cookie': '__session=good'}])
def test_the_owner_and_the_agent_see_and_play_as_before(app_client, headers):
    client, music, own_list = app_client
    listed = client.get('/api/music?action=list', headers=headers)
    assert listed.get_json()['playlist'] == own_list and _names(listed) == ['own-tune.mp3']
    assert _names(client.get('/api/music?action=list&playlist=other', headers=headers)) == ['put-away.mp3']
    assert client.get('/api/music/playlists', headers=headers).status_code == 200
    assert client.get('/api/music?action=play&playlist=library&track=open-tune', headers=headers).status_code == 200
    assert client.get('/api/music?action=status', headers=headers).get_json()['playing'] is True


def test_signed_out_gets_profile_names_only(app_client):
    client = app_client[0]
    stranger = client.get('/api/profiles').get_json()['profiles']
    assert stranger and all(sorted(p) == ['id', 'name'] for p in stranger)
    for headers in (AGENT, {'Authorization': 'Bearer good'}):
        full = client.get('/api/profiles', headers=headers).get_json()['profiles']
        assert all({'description', 'adapter_config'} <= set(p) for p in full)


def test_signed_out_gets_the_voice_but_not_who_asked_for_it(app_client):
    client = app_client[0]
    answer = client.get('/api/tts/agent-voices')
    assert answer.status_code == 200
    assert answer.get_json()['sticky'] == {'profile_id': 'default', 'provider': 'p', 'voice': 'v'}
    assert b'the owner by name' not in answer.data and b'private reason' not in answer.data
    assert client.get('/api/tts/agent-voices', headers=AGENT).get_json()['sticky']['asked_by']


def test_suno_status_needs_a_sign_in(app_client, monkeypatch):
    client = app_client[0]
    for query in ('?action=status', '?action=status&job_id=x'):
        assert client.get('/api/suno' + query).status_code == 401
        assert client.get('/api/suno' + query, headers=AGENT).status_code != 401
    assert client.get('/api/suno?action=list').status_code == 200
