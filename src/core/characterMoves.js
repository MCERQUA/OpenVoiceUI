// characterMoves.js: the tags that move the 3D character, [DANCE] [DANCE:style] [DANCE_STOP] [MOVE:name]. The one of the two
// 3D faces that is running does it (face/MascotFullFace.js). They work while a video plays (ui/CharacterOverVideo.js).

/** every character tag, for taking them out of shown and spoken text */
export const CHARACTER_TAGS = /\[(?:DANCE(?::[^\]]*)?|DANCE_STOP|MOVE:[^\]]*)\]/gi;

function ask(call, value) {
    for (const face of [window.MascotFullFace, window.MonitorHeadFace]) {
        const r = face?.[call]?.(value);
        if (r) return r;
    }
    return { ok: false, why: 'the 3D character is not the face on screen' };
}

export const character = {
    dance: (value) => ask('dance', value),
    stopDance: () => ask('stopDance'),
    move: (value) => ask('move', value),
};

/** run the character tags of one reply, each once however often the growing text is read */
export function runCharacterTags(text, { processed = new Set(), guard = (label, fn) => fn(), log } = {}) {
    const seen = new Map();
    for (const [tag, name, value = ''] of String(text || '').matchAll(/\[(DANCE_STOP|DANCE|MOVE)(?::([^\]]*))?\]/gi)) {
        const id = tag.toUpperCase();
        const nth = (seen.get(id) || 0) + 1;
        seen.set(id, nth);
        const key = `CHARACTER:${id}#${nth}`;
        if (processed.has(key)) continue;
        processed.add(key);
        const call = { DANCE: 'dance', DANCE_STOP: 'stopDance', MOVE: 'move' }[name.toUpperCase()];
        guard(key, () => { const r = character[call](value.trim()); log?.(r.ok ? r.note : r.why); });
    }
}
