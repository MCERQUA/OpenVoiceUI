/* Content feed: videos and photos from uploads + posts + articles, newest first; logos and unsafe urls never appear;
   the lightbox only opens same-origin files. */
import assert from 'node:assert/strict';
import { buildFeedItems } from '../../hub/assets/js/views/content.js';
import { lightboxHtml } from '../../hub/assets/js/lightbox.js';

const now = new Date('2026-12-19T20:00:00Z');
const items = buildFeedItems({
  now,
  media: [
    { name: 'job-walkthrough.mp4', rel_path: 'job-walkthrough.mp4', kind: 'video', url: '/uploads/job-walkthrough.mp4', modified_at: '2026-12-18T10:00:00Z' },
    { name: 'attic.jpg', rel_path: 'attic.jpg', kind: 'image', url: '/uploads/attic.jpg', modified_at: '2026-12-19T09:00:00Z' },
    { name: 'company-logo.png', rel_path: 'brand/company-logo.png', kind: 'image', url: '/uploads/brand/company-logo.png', modified_at: '2026-12-19T09:30:00Z' },
    { name: 'evil.jpg', kind: 'image', url: 'https://example.com/evil.jpg', modified_at: '2026-12-19T09:40:00Z' },
    { name: 'song.mp3', kind: 'audio', url: '/uploads/song.mp3', modified_at: '2026-12-19T09:50:00Z' }
  ],
  posts: [{ id: 'p1', title: 'Winter special', caption: 'Save on insulation', media: [{ src: '/uploads/ws.jpg', kind: 'image' }], updated_at: '2026-12-19T12:00:00Z' }],
  articles: [{ title: 'Attic guide', updated_at: '2026-12-01T00:00:00Z', updated_label: '1 Dec 2026' }]
});
assert.deepEqual(items.map(i => i.kind), ['post', 'photo', 'video', 'article'], 'newest first; logo, off-site url and audio excluded');
assert.equal(items[0].src, '/uploads/ws.jpg');
assert.equal(items.some(i => /logo|evil|song/.test(i.title + (i.src || ''))), false);

const h = lightboxHtml({ src: '/uploads/a.mp4', kind: 'video', title: 'Walk <b>through</b>', text: 'words' });
assert.match(h, /<video/); assert.doesNotMatch(h, /<b>through/, 'title is escaped');
assert.match(lightboxHtml({ src: '/uploads/a.jpg', kind: 'image', title: 't' }), /<img/);
console.log('PASS content-feed');
