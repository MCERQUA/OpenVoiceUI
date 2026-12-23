/** The mouth drawn by WaveformModule in src/app.js, run for real with a canvas that only notes how high the line goes. */
const fs = require('fs'), path = require('path');
const app = fs.readFileSync(path.join(__dirname, '../../src/app.js'), 'utf8');
const from = app.indexOf('const WaveformModule = {'), src = app.slice(from, app.indexOf('// ===== STATUS MODULE', from));
let failed = 0;
const check = (name, ok, got) => { console.log((ok ? 'ok   ' : 'FAIL ') + name + (ok ? '' : ' — ' + got)); if (!ok) failed++; };

/** Drawn height in px (canvas is 80 tall) for a voice of this loudness (rms, 0..1). */
function height(rms, mascot) {
  let lo = 1e9, hi = -1e9;
  const note = (_x, y) => { lo = Math.min(lo, y); hi = Math.max(hi, y); };
  const ctx = { clearRect() { lo = 1e9; hi = -1e9; }, beginPath() {}, stroke() {}, moveTo: note, lineTo: note };
  const canvas = { getContext: () => ctx };
  const window = { __mascotMouth: mascot, audioAnalyser: { fftSize: 2048, getByteTimeDomainData(a) {
    for (let i = 0; i < a.length; i++) a[i] = Math.round(Math.max(0, Math.min(255, 128 + 128 * rms * Math.SQRT2 * Math.sin(i / 20))));
  } } };
  const M = new Function('window', 'document', 'requestAnimationFrame', src + '; return WaveformModule;')(window, { getElementById: () => canvas }, () => 0);
  M.init(); M.setSpeaking(true);
  for (let i = 0; i < 60; i++) M.animate();
  return hi - lo;
}

const quiet = height(0.05, true), normal = height(0.12, true), loud = height(0.25, true);
check('the character: normal speech opens the mouth over half of its height', normal > 40, normal);
check('the character: louder opens wider', quiet < normal && normal < loud && quiet > 20, [quiet, normal, loud]);
check('it stays inside its canvas, also when shouting', height(0.7, true) <= 72.5, height(0.7, true));
check('silence is a closed mouth', height(0, true) < 5, height(0, true));
check('the other faces draw it as before', Math.abs(height(0.12, false) - 2 * 36 * 0.12 * Math.SQRT2) < 2, height(0.12, false));
if (failed) process.exit(1);
console.log('all mascot-mouth checks passed');
