// player-playlist-select.test.js — the player keeps its own list; the song manager only adds own playlists below it
//
//   node tests/js/player-playlist-select.test.js
//
// The song manager once replaced the list in the player and added a row to it. The player has to stay as it was:
// Generated Tracks and Playlist 1 first, one small button for the manager, nothing in the small view.
const fs = require('fs'), path = require('path'), vm = require('vm'), assert = require('assert');
const root = path.join(__dirname, '..', '..'), read = (f) => fs.readFileSync(path.join(root, f), 'utf8');
const src = read('src/app.js'), shell = read('src/ui/AppShell.js');
const from = src.indexOf('_fillPlaylistSelect(playlists) {'), to = src.indexOf('// Play exactly this song', from);
assert(from > 0 && to > from);
const opts = [{ value: 'generated', text: 'Generated Tracks' }, { value: 'music', text: 'Playlist 1' }];
const select = { options: opts, value: 'generated', add(o) { opts.push(o); } };
class Option { constructor(text, value) { this.text = text; this.value = value; } remove() { opts.splice(opts.indexOf(this), 1); } }
const ctx = vm.createContext({ document: { getElementById: () => select }, Option });
const player = vm.runInContext('({' + src.slice(from, to) + '})', ctx);
const names = () => opts.map((o) => o.text).join('|');
const all = { id: 'all', kind: 'all', name: 'All songs' }, other = { id: 'other', kind: 'other', name: 'Other' }, mine = { id: 'pl_1', kind: 'user', name: 'Gym' };

player.currentPlaylist = 'generated';
player._fillPlaylistSelect([all, other]); assert.equal(names(), 'Generated Tracks|Playlist 1'); assert.equal(select.value, 'generated');
player._fillPlaylistSelect([all, mine, other]); player._fillPlaylistSelect([all, mine, other]);
assert.equal(names(), 'Generated Tracks|Playlist 1|Gym');                             // added once, not twice
player.currentPlaylist = 'pl_1'; player._fillPlaylistSelect([all, mine, other]); assert.equal(select.value, 'pl_1');
player._fillPlaylistSelect([all, other]);                                             // the chosen playlist was deleted
assert.equal(player.currentPlaylist, 'generated'); assert.equal(select.value, 'generated'); assert.equal(names(), 'Generated Tracks|Playlist 1');
player.currentPlaylist = 'library'; player._fillPlaylistSelect([all, other]); assert.equal(select.value, 'music');   // Playlist 1 after SoundCloud

assert(/currentPlaylist: 'generated',/.test(src));
assert.equal(shell.split('class="mp-songs-btn"').length - 1, 1);
assert(!shell.slice(shell.indexOf('id="mp-mini"')).includes('mp-songs-btn'));
console.log('ok   the player keeps its own list');
