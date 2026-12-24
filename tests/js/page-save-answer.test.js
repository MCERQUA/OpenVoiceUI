// The image splitter counts a picture as saved only when the server's answer names the saved file (url).
// Both Save paths: one cut picture, and all of them.
//   node tests/js/page-save-answer.test.js
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const PAGE = process.env.PAGE || path.join(__dirname, '..', '..', 'default-pages', 'image-splitter.html');
const SRC = fs.readFileSync(PAGE, 'utf8');

// A function written at the start of a line, up to its closing brace at the start of a line.
function take(name) {
    const found = SRC.match(new RegExp(`\\n((?:async )?function ${name}\\([\\s\\S]*?\\n\\})\\n`));
    assert.ok(found, `function ${name} not found`);
    return found[1];
}

const helpers = ['uploadAnswerError', 'refusalText'].filter((name) => SRC.includes(`function ${name}(`));
const code = [...helpers, 'saveCellToUploads', 'uploadCellsToWorkspace'].map(take).join('\n');

function world(status, text) {
    const said = [];
    class Xhr {
        open() {}
        setRequestHeader() {}
        send() { this.status = status; this.responseText = text; setImmediate(() => this.onload()); }
    }
    const fakes = {
        window: {}, sourceImg: {}, XMLHttpRequest: Xhr,
        fetch: async () => ({ ok: status < 300, status, text: async () => text, json: async () => JSON.parse(text) }),
        FormData: class { append() {} }, File: class {},
        cellToBlob: async () => 'blob', makeCellCanvas: () => null, cellFilename: () => 'cell.png',
        getCellRects: () => [{ idx: 1 }], selectedRects: (all) => all, fmt: () => ({ mime: 'image/png', ext: 'png' }),
        setStatus: (message, kind) => said.push({ message, kind }),
    };
    const build = new Function(...Object.keys(fakes), `${code}\nreturn { saveCellToUploads, uploadCellsToWorkspace };`);
    return { said, page: build(...Object.values(fakes)) };
}

(async () => {
    const paths = {
        one: (page) => page.saveCellToUploads({ idx: 1 }, 1, { textContent: 'Save' }),
        all: (page) => page.uploadCellsToWorkspace(),
    };
    for (const [name, run] of Object.entries(paths)) {
        const good = world(200, JSON.stringify({ url: '/uploads/cell.png' }));
        await run(good.page);
        assert.strictEqual(good.said.at(-1).kind, 'success', `${name}: a saved file is reported saved`);
        for (const [text, words] of [['{"error":"No room"}', 'No room'], ['<html>sign in</html>', 'did not confirm']]) {
            const bad = world(200, text);
            await run(bad.page);
            assert.strictEqual(bad.said.at(-1).kind, 'error', `${name}: ${text} is not saved`);
            assert.ok(bad.said.at(-1).message.includes(words), `${name}: says ${words}`);
        }
    }
    console.log('OK page-save-answer');
})().catch((error) => { console.error('FAIL', error.message); process.exit(1); });
