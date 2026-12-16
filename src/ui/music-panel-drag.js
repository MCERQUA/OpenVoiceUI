// Drag handle for the music panel. Pointer Events so mouse, touch and pen all work.
// Position lives in CSS variables only (in memory, never localStorage); a reload re-docks the panel.
export function enableMusicPanelDrag(panel, handle) {
    if (!panel || !handle || handle._mpDragBound) return;
    handle._mpDragBound = true;
    let startX = 0, startY = 0, baseX = 0, baseY = 0, id = null;
    const num = (v) => parseFloat(v) || 0;
    const clamp = () => {
        const r = panel.getBoundingClientRect();
        let dx = num(panel.style.getPropertyValue('--mp-dx'));
        let dy = num(panel.style.getPropertyValue('--mp-dy'));
        if (r.left < 0) dx -= r.left;
        if (r.right > innerWidth) dx -= r.right - innerWidth;
        if (r.top < 0) dy -= r.top;
        if (r.top > innerHeight - 40) dy -= r.top - (innerHeight - 40);
        panel.style.setProperty('--mp-dx', dx + 'px');
        panel.style.setProperty('--mp-dy', dy + 'px');
    };
    handle.addEventListener('pointerdown', (e) => {
        if (e.pointerType === 'mouse' && e.button !== 0) return;
        id = e.pointerId;
        startX = e.clientX; startY = e.clientY;
        baseX = num(panel.style.getPropertyValue('--mp-dx'));
        baseY = num(panel.style.getPropertyValue('--mp-dy'));
        panel.classList.add('mp-dragging');
        try { handle.setPointerCapture(id); } catch (_) {}
        e.preventDefault();
    });
    handle.addEventListener('pointermove', (e) => {
        if (e.pointerId !== id) return;
        panel.style.setProperty('--mp-dx', (baseX + e.clientX - startX) + 'px');
        panel.style.setProperty('--mp-dy', (baseY + e.clientY - startY) + 'px');
    });
    const end = (e) => {
        if (e.pointerId !== id) return;
        id = null;
        panel.classList.remove('mp-dragging');
        clamp();
    };
    handle.addEventListener('pointerup', end);
    handle.addEventListener('pointercancel', end);
    // double-tap/click the grip to re-dock
    handle.addEventListener('dblclick', () => {
        panel.style.setProperty('--mp-dx', '0px');
        panel.style.setProperty('--mp-dy', '0px');
    });
}
