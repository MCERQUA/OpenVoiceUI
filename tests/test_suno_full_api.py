"""The actions added for the rest of the Suno API, song_kit, and the fixes that came with them.

A stub plays the provider and its file host: no test reaches sunoapi.org or spends a credit, so
everything here is "not yet run for real".
"""
import json
import threading
import time
from pathlib import Path
from urllib.parse import urlparse

import pytest
from flask import Flask

import routes.music as music
import routes.suno as suno
from services import private_dir, quick_cues, song_cues, suno_lyrics, suno_limit

FILES = 'https://tempfile.aiquickdraw.com/'
ORDERS = ('/upload-extend', '/mashup', '/cover/generate', '/suno/recovery', '/remove-fx/generate',
          '/midi/generate', '/generate/speech', '/vocal-removal/generate', '/api/v1/generate',
          '/generate/extend', '/generate/upload-cover', '/replace-section', '/voice/regenerate',
          '/generate/sounds')


class Resp:
    def __init__(self, body=None, content=b'', status=200):
        self.status_code, self._body, self.content = status, body, content
        self.headers = {'Content-Length': str(len(content))} if content else {}
        self.text = json.dumps(body) if body is not None else ''

    def json(self):
        return self._body

    def iter_content(self, chunk_size=1):
        yield self.content

    def close(self):
        pass


class Stub:
    """The provider: orders are recorded, record-info answers what the test put there."""

    def __init__(self):
        self.sent, self.uploads, self.answers, self.order_answer = [], [], {}, None

    def post(self, url, headers=None, json=None, data=None, files=None, timeout=None):
        path = urlparse(url).path
        if 'file-' in path:
            self.uploads.append((path, json, data, files))
            return Resp({'code': 200, 'data': {'downloadUrl': FILES + 'hosted.mp3'}})
        self.sent.append((path, json))
        if self.order_answer is not None:
            return self.order_answer
        key = 'task_id' if path.endswith('/suno/recovery') else 'taskId'
        return Resp({'code': 200, 'msg': 'success', 'data': {key: f'task{len(self.sent)}'}})

    def get(self, url, headers=None, params=None, timeout=None, stream=False, allow_redirects=True):
        if url.startswith(FILES):
            return Resp(content=b'bytes of ' + url.encode())
        path = urlparse(url).path
        for suffix, answer in self.answers.items():
            if path.endswith(suffix):
                return Resp(answer)
        return Resp({'code': 200, 'data': {'status': 'PENDING', 'successFlag': 'PENDING'}})

    def orders(self):
        return [p for p, _ in self.sent if p.endswith(ORDERS)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    gen, pages, uploads = tmp_path / 'generated_music', tmp_path / 'canvas-pages', tmp_path / 'uploads'
    for d in (gen, gen / 'sfx', pages / '_data', uploads):
        d.mkdir(parents=True)
    monkeypatch.setattr(suno, 'GENERATED_MUSIC_DIR', gen)
    monkeypatch.setattr(suno, 'GENERATED_SOUNDS_DIR', gen / 'sfx')
    monkeypatch.setattr(suno, 'GENERATED_METADATA_FILE', gen / 'generated_metadata.json')
    monkeypatch.setattr(suno, 'UPLOADS_DIR', uploads)
    monkeypatch.setattr(suno, '_CANVAS_ROOT', pages)
    monkeypatch.setattr(suno, '_stems_dir', lambda: pages / '_data' / 'stems')
    monkeypatch.setattr(suno, 'CANVAS_PAGES_DIR', pages, raising=False)
    monkeypatch.setattr(music, 'GENERATED_MUSIC_DIR', gen)
    monkeypatch.setattr(music, 'MUSIC_DIR', tmp_path / 'music')
    monkeypatch.setattr(music, 'SONG_STATE_DIR', tmp_path / 'song-state')
    monkeypatch.setattr(song_cues, 'CANVAS_PAGES_DIR', pages)
    monkeypatch.setattr(song_cues, 'CUES_DIR', pages / '_data' / 'song-cues')
    monkeypatch.setattr(suno_lyrics, 'CACHE_DIR', pages / '_data' / 'singalong')
    monkeypatch.setattr(private_dir, 'PRIVATE_DIR', tmp_path / 'private')
    (tmp_path / 'count').mkdir(mode=0o700)
    (tmp_path / 'mountinfo').write_text(f'30 22 8:1 /kept {tmp_path}/count rw - ext4 /dev/made-up rw\n')
    monkeypatch.setenv('SUNO_COUNT_DIR', str(tmp_path / 'count'))
    monkeypatch.setattr(suno_limit, 'MOUNTINFO', str(tmp_path / 'mountinfo'))
    for name in ('SUNO_GUARD_MODE', 'SUNO_REPEAT_RULE'):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(suno, 'SUNO_API_KEY', 'stub-key')
    monkeypatch.setattr(suno, 'SUNO_CALLBACK_URL', 'https://app.example.com/api/suno/callback')
    monkeypatch.setattr(suno, '_PUBLIC_BASE_URL', 'https://app.example.com')
    monkeypatch.setattr(suno, '_resolve_download_host', lambda host, port: ['93.184.216.34'])
    for name in ('_spawn_side_poller', '_spawn_stem_poller'):
        monkeypatch.setattr(suno, name, lambda *a: None)
    monkeypatch.setattr(suno, '_wake_collector', lambda *a, **k: None)
    monkeypatch.setattr(suno, '_schedule_lyrics_fetch', lambda *a, **k: None)
    monkeypatch.setattr('routes.canvas._private_canvas_api_denied', lambda *a: None)
    suno.suno_jobs.clear()
    del suno.failed_songs_queue[:]
    stub = Stub()
    monkeypatch.setattr(suno.http_requests, 'post', stub.post)
    monkeypatch.setattr(suno.http_requests, 'get', stub.get)
    app = Flask(__name__)
    app.register_blueprint(suno.suno_bp)
    app.register_blueprint(music.music_bp)
    client = app.test_client()

    class Env:
        pass

    e = Env()
    e.gen, e.pages, e.uploads, e.stub, e.client, e.app = gen, pages, uploads, stub, client, app
    e.call = lambda action, **body: client.post('/api/suno', json={'action': action, **body}).get_json()
    yield e
    suno.suno_jobs.clear()
    del suno.failed_songs_queue[:]


def served(env, url):
    """The download address answers. The no-follow send needs /proc, so only Linux can show it."""
    return not Path('/proc/self/fd').exists() or env.client.get(url).status_code == 200


def song(env, name='one.mp3', task='srctask', audio='srcaudio', duration=100):
    (env.gen / name).write_bytes(b'ID3 song')
    meta = suno._load_generated_metadata()
    meta[name] = {'title': 'One', 'task_id': task, 'suno_id': audio, 'duration_seconds': duration}
    suno.GENERATED_METADATA_FILE.write_text(json.dumps(meta))
    return name


def enforce(monkeypatch, cap='0'):
    monkeypatch.setenv('SUNO_GUARD_MODE', 'enforce')
    monkeypatch.setattr(suno, '_RECEIPT_TENANT', 'someone')
    monkeypatch.setattr(suno.suno_guard, 'daily_cap', lambda: 0 if cap == '0' else int(cap))


def music_done(n=2):
    return {'code': 200, 'data': {'status': 'SUCCESS', 'response': {'sunoData': [
        {'id': f'clip{i}', 'audioUrl': f'{FILES}take{i}.mp3', 'title': 'Made', 'duration': 30}
        for i in range(1, n + 1)]}}}


# what each side result looks like when finished, per the provider's docs
DONE = {
    'cover_image': ('/cover/record-info', {'code': 200, 'data': {'successFlag': 1, 'response': {
        'images': [FILES + 'a.png', FILES + 'b.jpg']}}}),
    'recover_audio': ('/recovery/record-info', {'code': 200, 'data': [
        {'id': 'srcaudio', 'status': 'success', 'audio_url': FILES + 'r.mp3'},
        {'id': 'other', 'status': 'failed', 'error': 'account_missing'}]}),
    'remove_fx': ('/remove-fx/record-info', {'code': 200, 'data': {'successFlag': 'SUCCESS', 'response': {
        'originData': [{'id': 'd1', 'audio_url': FILES + 'd1.mp3'}, {'id': 'd2', 'audio_url': FILES + 'd2.mp3'}]}}}),
    'midi': ('/midi/record-info', {'code': 200, 'data': {'successFlag': 1, 'midiData': {
        'state': 'complete', 'instruments': [{'name': 'Drums', 'notes': []}]}}}),
    'speech': ('/generate/record-info', music_done()),
}
FAILED = {
    'cover_image': {'code': 200, 'data': {'successFlag': 3, 'errorMessage': 'nope'}},
    'recover_audio': {'code': 500, 'data': [{'id': 'srcaudio', 'status': 'failed', 'error': 'nope'}]},
    'remove_fx': {'code': 200, 'data': {'successFlag': 'GENERATE_AUDIO_FAILED', 'errorMessage': 'nope'}},
    'midi': {'code': 200, 'data': {'successFlag': 3, 'errorMessage': 'nope'}},
    'speech': {'code': 200, 'data': {'status': 'GENERATE_AUDIO_FAILED', 'errorMessage': 'nope'}},
}


def ask(env, op):
    """A good order of each side action, with what it needs in place."""
    song(env)
    if op == 'midi':
        suno._task_log('submitted', op='stem_separate', task_id='septask', src_audio_id='srcaudio')
    extra = {'prompt': 'a short radio hello'} if op == 'speech' else {}
    return env.call(op, filename='one.mp3', **extra)


@pytest.mark.parametrize('op', sorted(DONE))
def test_side_result_still_working_then_saved_and_never_paid_twice(env, op):
    first = ask(env, op)
    assert first['action'] == 'generating', first
    assert env.call('status', job_id=first['job_id'])['status'] == 'generating'
    again = ask(env, op)
    assert again['reused'] is True and len(env.stub.orders()) == 1
    env.stub.answers[DONE[op][0]] = DONE[op][1]
    done = env.call('status', job_id=first['job_id'])
    assert done['action'] == 'complete', done
    for f in done['files']:
        path = env.gen / suno._SIDE[op]['subdir'] / f['name']
        assert path.is_file() and path.name.startswith('one-')
        assert served(env, f['url'])
    third = ask(env, op)
    assert third['cached'] is True and len(env.stub.orders()) == 1
    if op != 'speech':
        assert env.call(f'{op}_info', filename='one.mp3')['action'] == 'complete'
    env.call(op, filename='one.mp3', repeat=True, **({'prompt': 'a short radio hello'} if op == 'speech' else {}))
    assert len(env.stub.orders()) == 2


@pytest.mark.parametrize('op', sorted(FAILED))
def test_side_result_provider_failure_is_said_and_may_be_ordered_again(env, op):
    first = ask(env, op)
    env.stub.answers[DONE[op][0]] = FAILED[op]
    said = env.call('status', job_id=first['job_id'])
    assert said['action'] == 'failed', said
    env.stub.answers.clear()
    assert ask(env, op)['action'] == 'generating' and len(env.stub.orders()) == 2


@pytest.mark.parametrize('op', sorted(DONE))
def test_side_order_refused_or_unclear(env, monkeypatch, op):
    env.stub.order_answer = Resp({'code': 429, 'msg': 'credits are insufficient'})
    assert 'insufficient' in ask(env, op)['response']
    env.stub.order_answer = None
    assert ask(env, op)['action'] == 'generating'          # a clear refusal does not block a new try
    env.stub.sent.clear()
    for rec in (env.gen / 'kit').glob('*.json'):
        rec.write_text(json.dumps(dict(json.loads(rec.read_text()), state='unclear')))
    assert ask(env, op)['code'] == 'order_unclear' and not env.stub.orders()


@pytest.mark.parametrize('op', sorted(DONE))
def test_side_order_spend_guard_fires_before_the_provider(env, monkeypatch, op):
    enforce(monkeypatch)
    said = ask(env, op)
    assert said['guard'] == 'suno-spend' and not env.stub.orders()


@pytest.mark.parametrize('action,body', [
    ('cover_image', {}), ('cover_image', {'task_id': 'not-ours'}), ('recover_audio', {'filename': '../x.mp3'}),
    ('recover_audio_info', {}), ('midi', {'filename': 'one.mp3'}), ('midi', {'task_id': 'not-ours'}),
    ('midi_info', {'task_id': 'not-ours'}), ('remove_fx', {}), ('remove_fx', {'audio_url': 'file:///etc/hosts'}),
    ('remove_fx', {'filename': 'one.mp3', 'stem': 'drums'}), ('speech', {}),
    ('speech', {'prompt': 'x' * 3001}), ('speech', {'script': 'hi', 'prompt': 'x'}),
    ('speech', {'prompt': 'hi', 'tone': 'calm'}), ('speech', {'script': 'hi', 'variety': 9}),
    ('speech', {'prompt': 'hi', 'model': 'V5_5'}), ('upload_extend', {}),
    ('upload_extend', {'filename': '../../etc/hosts'}), ('upload_extend', {'filename': 'none.mp3'}),
    ('upload_extend', {'filename': 'one.mp3', 'continue_at': 0}),
    ('upload_extend', {'filename': 'one.mp3', 'continue_at': 100}),
    ('upload_extend', {'filename': 'one.mp3', 'model': 'V9'}),
    ('upload_extend', {'filename': 'one.mp3', 'title': 'x' * 101}),
    ('upload_extend', {'filename': 'one.mp3', 'style_weight': 'nan'}),
    ('mashup', {'filenames': ['one.mp3']}), ('mashup', {'filenames': ['one.mp3', 'one.mp3'], 'duration': 5}),
    ('mashup', {'filenames': ['one.mp3', 'one.mp3'], 'duration': 30, 'model': 'V4'}),
    ('voice_regenerate', {}), ('song_kit', {}), ('song_kit', {'filename': '../one.mp3'}),
    ('song_kit', {'filename': 'generated_metadata.json'}), ('song_kit', {'filename': {'a': 1}}),
    ('file_upload', {'file': '/etc/hosts'}), ('file_upload', {'file': 'uploads/../x.mp3'}),
    ('file_upload', {'file': 'uploads/notes.pdf'}), ('file_upload', {'file': 'other/x.mp3'}),
    ('file_upload', {'file': 'uploads/link.mp3'}), ('file_upload', {}),
    ('sfx', {'prompt': 'blip', 'key': 'H'}), ('sfx', {'prompt': 'blip', 'tempo': 999}),
    ('voice_validate', {'voiceUrl': FILES + 'v.mp3', 'vocalStartS': 0, 'vocalEndS': 9, 'language': 'xx'}),
    ('voice_generate', {'task_id': 't', 'verifyUrl': FILES + 'v.mp3', 'singer_skill_level': 'star'}),
    ('stem_separate', {'filename': 'one.mp3', 'type': 'split_stem_advanced', 'stem_name': 'Kazoo'}),
])
def test_bad_input_sends_nothing(env, action, body):
    song(env)
    (env.uploads / 'notes.pdf').write_bytes(b'private')
    (env.gen.parent / 'secret.mp3').write_bytes(b'private')
    (env.uploads / 'link.mp3').symlink_to(env.gen.parent / 'secret.mp3')
    said = env.call(action, **body)
    assert said['action'] == 'error', said
    assert not env.stub.sent and not env.stub.uploads


@pytest.mark.parametrize('action,body,endpoint', [
    ('upload_extend', {'filename': 'one.mp3', 'lyrics': 'la', 'continue_at': 20}, '/generate/upload-extend'),
    ('mashup', {'filenames': ['one.mp3', FILES + 'b.mp3'], 'style': 'house', 'duration': 60, 'model': 'V6'},
     '/generate/mashup'),
])
def test_new_song_actions_make_one_job_and_save_both_takes(env, action, body, endpoint):
    song(env)
    first = env.call(action, **body)
    assert first['action'] == 'generating', first
    path, sent = env.stub.sent[-1]
    assert path.endswith(endpoint) and sent['callBackUrl']
    assert env.call(action, **body)['reused'] is True and len(env.stub.orders()) == 1
    job = suno.suno_jobs[first['job_id']]
    job['created_at'] -= 60
    assert env.call('status', job_id=first['job_id'])['status'] == 'generating'
    env.stub.answers['/generate/record-info'] = music_done()
    done = env.call('status', job_id=first['job_id'])
    assert done['action'] == 'complete', done
    name = done['url'].rsplit('/', 1)[1]
    entry = suno._load_generated_metadata()[name]
    second = entry['second_version']
    assert (env.gen / name).is_file() and (env.gen / second['filename']).is_file()
    assert second['version_of'] == name and second['suno_id'] == 'clip2'
    assert [p.name for p in env.gen.glob('*.mp3')] .count(name) == 1 and len(list(env.gen.glob('*.mp3'))) == 2
    kit = env.call('song_kit', filename=name)
    assert kit['second_version']['url'] == '/generated_music/' + second['filename']
    assert served(env, kit['second_version']['url'])
    assert action in suno._COLLECT_OPS


@pytest.mark.parametrize('action,body', [
    ('upload_extend', {'filename': 'one.mp3'}), ('mashup', {'filenames': ['one.mp3', 'one.mp3']})])
def test_new_song_actions_api_error_and_spend_guard(env, monkeypatch, action, body):
    song(env)
    env.stub.order_answer = Resp({'code': 455, 'msg': 'maintenance'})
    assert 'maintenance' in env.call(action, **body)['response']
    env.stub.order_answer = None
    env.stub.sent.clear()
    enforce(monkeypatch)
    assert env.call(action, **body)['guard'] == 'suno-spend' and not env.stub.orders()


def test_voice_regenerate_uses_the_provider_spelling(env):
    assert env.call('voice_regenerate', task_id='voicetask')['action'] == 'voice_regenerate'
    assert env.stub.sent[-1][1] == {'taskId': 'voicetask',
                                    'calBackUrl': 'https://app.example.com/api/suno/callback'}
    env.stub.order_answer = Resp({'code': 500, 'msg': 'broken'})
    assert 'broken' in env.call('voice_regenerate', task_id='voicetask')['response']


def test_file_upload_of_own_audio_small_and_large(env, monkeypatch):
    (env.uploads / 'take.wav').write_bytes(b'RIFF voice')
    said = env.call('file_upload', file='uploads/take.wav')
    assert said['action'] == 'file_upload'
    path, body, _, _ = env.stub.uploads[-1]
    assert path.endswith('/file-base64-upload') and body['base64Data'].startswith('data:audio/wav;base64,')
    assert body['fileName'].startswith('take-') and body['fileName'] != 'take.wav'
    monkeypatch.setattr(suno, '_UPLOAD_BASE64_MAX', 4)
    env.call('file_upload', file='uploads/take.wav')
    path, _, data, files = env.stub.uploads[-1]
    assert path.endswith('/file-stream-upload') and data['uploadPath'] == 'uploads' and files['file']


def test_callback_for_a_side_task_saves_from_the_provider_not_from_the_body(env):
    first = ask(env, 'cover_image')
    env.stub.answers[DONE['cover_image'][0]] = DONE['cover_image'][1]
    r = env.client.post('/api/suno/callback', json={'code': 200, 'data': {
        'taskId': first['task_id'], 'images': ['https://elsewhere.example.com/x.png']}})
    assert r.get_json() == {'status': 'ok'}
    assert len(list((env.gen / 'covers').iterdir())) == 2


def test_recovery_callback_has_the_task_id_at_the_top(env):
    first = ask(env, 'recover_audio')
    env.stub.answers[DONE['recover_audio'][0]] = DONE['recover_audio'][1]
    r = env.client.post('/api/suno/callback',
                        json={'code': 200, 'task_id': first['task_id'], 'data': [{'status': 'success'}]})
    assert r.get_json() == {'status': 'ok'} and list((env.gen / 'recovered').iterdir())


def test_cover_made_before_hands_back_the_existing_task(env):
    env.stub.order_answer = Resp({'code': 400, 'msg': 'already generated', 'data': {'taskId': 'oldcover'}})
    env.stub.answers[DONE['cover_image'][0]] = DONE['cover_image'][1]
    said = ask(env, 'cover_image')
    assert said['action'] == 'complete' and said['task_id'] == 'oldcover'


def split_done():
    names = ('vocal', 'backingVocals', 'drums', 'bass', 'guitar', 'keyboard', 'percussion', 'strings',
             'synth', 'fx', 'brass', 'woodwinds')
    response = {f'{n}Url': f'{FILES}{n}.mp3' for n in names}
    response['originUrl'] = FILES + 'mix.mp3'
    response['originData'] = [{'id': 'id-drums', 'audio_url': FILES + 'drums.mp3', 'stem_type_group_name': 'Drums'}]
    return {'code': 200, 'data': {'successFlag': 'SUCCESS', 'response': response}}


def test_every_stem_of_a_full_split_is_saved_shown_and_not_bought_twice(env):
    song(env)
    first = env.call('stem_separate', filename='one.mp3', type='split_stem')
    env.stub.answers['/vocal-removal/record-info'] = split_done()
    done = env.call('stem_result', task_id=first['task_id'], filename='one.mp3')
    assert done['action'] == 'complete' and len(done['stems']) == 12, done
    assert len(env.call('song_kit', filename='one.mp3')['stems']) == 12
    cached = env.call('stem_separate', filename='one.mp3', type='split_stem')
    assert cached['task_id'] == 'cached' and len(cached['stems']) == 12 and len(env.stub.orders()) == 1
    # MIDI of one stem uses the separation task and that stem's id
    env.call('midi', filename='one.mp3', stem='Drums')
    assert env.stub.sent[-1][1]['taskId'] == first['task_id'] and env.stub.sent[-1][1]['audioId'] == 'id-drums'
    # on purpose: bought again, the earlier files are kept
    again = env.call('stem_separate', filename='one.mp3', type='split_stem', repeat=True)
    assert again['action'] == 'generating'
    env.call('stem_result', task_id=again['task_id'], filename='one.mp3')
    stems = env.pages / '_data' / 'stems'
    assert len(list(stems.glob('one-drums.before-*.mp3'))) == 1 and (stems / 'one-drums.mp3').is_file()


def test_a_single_stem_that_is_not_the_vocal_finishes_and_two_stems_do_not_answer_for_twelve(env):
    song(env)
    first = env.call('stem_separate', filename='one.mp3', type='split_stem_advanced', stem_name='Drum Kit')
    env.stub.answers['/vocal-removal/record-info'] = {'code': 200, 'data': {'successFlag': 'SUCCESS', 'response': {
        'originData': [{'id': 'k', 'audio_url': FILES + 'kit.mp3', 'stem_type_group_name': 'Drum Kit'}]}}}
    done = env.call('stem_result', task_id=first['task_id'], filename='one.mp3')
    assert done['action'] == 'complete' and 'drum_kit' in done['stems'], done
    assert env.call('stem_separate', filename='one.mp3', type='split_stem_advanced',
                    stem_name='Drum Kit')['task_id'] == 'cached'
    env.stub.answers.clear()
    assert env.call('stem_separate', filename='one.mp3', type='split_stem')['action'] == 'generating'
    assert env.call('stem_separate', filename='one.mp3')['code'] == 'stem_busy'
    assert len(env.stub.orders()) == 2


def test_song_kit_lists_what_is_there_and_what_makes_the_rest(env):
    name = song(env)
    cues = env.pages / '_data' / 'song-cues'
    cues.mkdir(parents=True)
    (cues / 'cues-one.json').write_text(json.dumps({'bpm': 124, 'src_bytes': (env.gen / name).stat().st_size}))
    lyrics = env.pages / '_data' / 'singalong'
    lyrics.mkdir(parents=True)
    (lyrics / 'lyrics-one.json').write_text(json.dumps({'source': 'suno', 'lines': [{'words': []}]}))
    before = sorted(str(p) for p in env.gen.parent.rglob('*'))
    kit = env.call('song_kit', filename=name)
    assert kit['bpm'] == 124 and kit['lyrics']['lines'] and kit['file']['url'] == '/generated_music/one.mp3'
    missing = {m['part']: m['action'] for m in kit['missing']}
    assert missing['stems'] == 'stem_separate' and missing['midi'] == 'midi' and 'cue' not in missing
    assert not env.stub.sent and sorted(str(p) for p in env.gen.parent.rglob('*')) == before
    (cues / 'cues-one.json').write_text(json.dumps({'bpm': 90, 'src_bytes': 1}))     # another file's sheet
    assert env.call('song_kit', filename=name)['cue'] is None


def sent_generate(env, **body):
    env.stub.sent.clear()
    said = env.call('generate', **body)
    return said, (env.stub.sent[-1][1] if env.stub.sent else None)


def test_generate_modes_models_and_new_fields(env, monkeypatch):
    _, plain = sent_generate(env, prompt='a happy song', vocal_gender='f')
    assert plain['customMode'] is False and 'vocalGender' not in plain and plain['model'] == 'V5_5'
    _, words = sent_generate(env, lyrics='[Verse]\nla', vocal_gender='f', model='V6', duration=90,
                             negative_tags='metal', variety=2, max_mode=True)
    assert words['vocalGender'] == 'f' and words['duration'] == 90 and words['negativeTags'] == 'metal'
    assert words['variety'] == 2 and words['maxMode'] is True and words['model'] == 'V6'
    _, voice = sent_generate(env, style='pop', persona_id='v1', persona_model='voice_persona')
    assert voice['customMode'] is True and voice['vocalGender'] == 'm'
    _, midi = sent_generate(env, midi_urls=[FILES + 'a.mid'], model='V6_WILD')
    assert midi['midiUrls'] == [FILES + 'a.mid'] and midi['customMode'] is False
    for bad in ({'prompt': 'x', 'duration': 90}, {'lyrics': 'la', 'duration': 9}, {'lyrics': 'la', 'model': 'V7'},
                {'lyrics': 'l' * 5001}, {'lyrics': 'la', 'style': 's' * 201, 'model': 'V4'},
                {'lyrics': 'la', 'midi_urls': [FILES + 'a.mid']}, {'style': 'x', 'custom_mode': True}):
        said, body = sent_generate(env, **bad)
        assert said['action'] == 'error' and body is None, bad
    monkeypatch.setattr(suno, 'SUNO_DEFAULT_MODEL', 'V6_1')
    assert sent_generate(env, prompt='a song')[1]['model'] == 'V6_1'
    song(env)
    for action, extra in (('extend', {}), ('cover', {}), ('upload_extend', {}),
                          ('add_vocals', {'prompt': 'la'}), ('add_instrumental', {}), ('sfx', {'prompt': 'blip'})):
        env.stub.sent.clear()
        env.call(action, filename='one.mp3', **extra)
        assert env.stub.sent[-1][1]['model'] == 'V6_1', action


def test_extend_and_cover_never_make_up_lyrics(env):
    song(env)
    env.call('cover', filename='one.mp3', style='bossa nova')
    cover = env.stub.sent[-1][1]
    assert 'prompt' not in cover and 'customMode' not in cover and cover['style'] == 'bossa nova'
    env.call('cover', filename='one.mp3')
    assert 'prompt' not in env.stub.sent[-1][1]
    env.call('extend', filename='one.mp3', continue_at=30)
    extend = env.stub.sent[-1][1]
    assert 'prompt' not in extend and 'defaultParamFlag' not in extend and extend['continueAt'] == 30
    env.call('extend', filename='one.mp3')
    assert set(env.stub.sent[-1][1]) == {'audioId', 'taskId', 'model', 'callBackUrl'}
    env.stub.sent.clear()
    for at in (0, -1, 100):
        assert env.call('extend', filename='one.mp3', continue_at=at)['action'] == 'error'
    assert not env.stub.sent


def test_replace_section_length_limits(env):
    song(env, duration=60)
    for start, end in ((0, 9.9), (0, 30.5)):
        said = env.call('replace_section', filename='one.mp3', prompt='la', start_time=start, end_time=end)
        assert said['action'] == 'error' and not env.stub.sent
    assert env.call('replace_section', filename='one.mp3', prompt='la', start_time=10,
                    end_time=25)['action'] == 'generating'


def test_new_private_reads_are_gated_and_client_refusal_covers_new_paid_actions():
    assert {'song_kit', 'cover_image_info', 'recover_audio_info', 'remove_fx_info', 'midi_info'} \
        <= suno._PRIVATE_READ_ACTIONS
    paid = {'upload_extend', 'mashup', 'speech', 'remove_fx', 'midi', 'cover_image', 'recover_audio'}
    assert paid <= suno._CLIENT_REFUSED_ACTIONS and paid <= suno.suno_guard.GEN_OPS
    app_py = (Path(__file__).parent.parent / 'app.py').read_text()
    start = app_py.index("'/api/suno': ('list', frozenset({")
    assert 'song_kit' not in app_py[start:start + 200]


@pytest.mark.parametrize('action, asked', [
    ('stem_separate', {'filename': 'one.mp3'}),
    ('upload_extend', {'filename': 'one.mp3', 'continue_at': 20}),
    ('mashup', {'filenames': ['one.mp3', 'two.mp3']}),
])
def test_two_equal_orders_at_the_same_moment_are_paid_once(env, monkeypatch, action, asked):
    song(env)
    if action == 'mashup':
        song(env, 'two.mp3')
    real = suno.http_requests.post

    def slow(url, **kw):
        time.sleep(0.3)          # the provider takes its time: the second request arrives meanwhile
        return real(url, **kw)

    monkeypatch.setattr(suno.http_requests, 'post', slow)
    start, answers = threading.Barrier(2), []

    def ask():
        with env.app.test_client() as client:
            start.wait()
            answers.append(client.post('/api/suno', json={'action': action, **asked}).get_json())

    both = [threading.Thread(target=ask) for _ in range(2)]
    for t in both:
        t.start()
    for t in both:
        t.join(20)
    assert len(answers) == 2 and [a['action'] for a in answers] == ['generating'] * 2, answers
    assert len(env.stub.orders()) == 1, env.stub.orders()
    assert answers[0]['task_id'] == answers[1]['task_id'] and sum(bool(a.get('reused')) for a in answers) == 1
