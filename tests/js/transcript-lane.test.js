const assert = require('node:assert/strict');
const { makeApp, check, finish } = require('./app-harness');

function lane(app) {
    const requests = app.posts.filter(p => p.body?.message === 'same message');
    assert.equal(requests.length, 1);
    return requests[0].body.lane;
}

for (const textMode of [true, false]) {
    check('typing with textMode=' + textMode, async () => {
        const app = makeApp();
        app.w.TranscriptPanel.textMode = textMode;
        app.w.document.getElementById('tp-text-input').value = 'same message';
        await app.w.TranscriptPanel.sendText();
        await app.advance(500);
        assert.equal(lane(app), 'text');
    });
}

check('speech recognition marks voice', async () => {
    const app = makeApp();
    await app.tapTalk();
    app.say('same message');
    await app.advance(5000);
    assert.equal(lane(app), 'voice');
});

check('unmarked sends stay unknown', async () => {
    const app = makeApp();
    await app.cm.sendMessage('same message');
    assert.equal(lane(app), null);
});
finish();
