/* verbs.js — Shared Action Registry & 12 contract canvas-action verbs (Contract §6.2, G8/C2/C7).
 * Strictly same-origin; ZERO agent confirm_mark verb; agent writes stamped via:'agent'.
 */

import { saveJobState, saveViewState, postProposal, postFeedback } from './api.js';

export const ACTION_REGISTRY = Object.freeze([
  'takeoff.open',
  'takeoff.focus_line',
  'takeoff.new',
  'takeoff.filter',
  'read_state',
  'show_proof',
  'answer_question',
  'accept_assumption',
  'set_option',
  'open_3d',
  'submit_correction',
  'propose_mark',
]);

export function installVerbListener(controller) {
  window.addEventListener('message', async (ev) => {
    if (ev.origin !== window.location.origin) return;
    const msg = ev.data;
    if (!msg || typeof msg !== 'object' || msg.type !== 'canvas-action') return;
    const action = String(msg.action || '');
    const payload = (msg.payload && typeof msg.payload === 'object') ? msg.payload : {};

    let result;
    try {
      result = await dispatchVerb(action, payload, controller);
    } catch (err) {
      result = { ok: false, error: (err && err.message) || 'Action failed', state: controller.snapshot() };
    }

    const reply = {
      type: 'canvas-action-result',
      action,
      ok: Boolean(result.ok),
      error: result.error || undefined,
      state: result.state || controller.snapshot(),
    };
    try {
      await saveViewState({
        job: controller.state.job || null,
        rev: controller.state.rev || null,
        view: controller.state.view,
        last_action_result: { action, ok: reply.ok, error: reply.error || null, at: new Date().toISOString() },
      });
    } catch (_) {
      // non-fatal heartbeat
    }
    controller.recordLastAction(action, reply.ok, reply.error);
    if (ev.source && typeof ev.source.postMessage === 'function') {
      ev.source.postMessage(reply, window.location.origin);
    }
  });
}

async function dispatchVerb(action, payload, ctrl) {
  if (!ACTION_REGISTRY.includes(action)) {
    return { ok: false, error: `Unknown or forbidden action: ${action}` };
  }
  const st = ctrl.state;
  const actionId = payload.agent_action_id || `act-${Date.now().toString(36)}`;

  switch (action) {
    case 'takeoff.open':
      if (!payload.job || typeof payload.job !== 'string') return { ok: false, error: 'job is required' };
      await ctrl.selectJob(payload.job, payload.rev || null, 'overview');
      return { ok: true };

    case 'takeoff.focus_line':
      if (!payload.line_anchor && !payload.item_id) return { ok: false, error: 'line_anchor or item_id is required' };
      if (payload.job && payload.job !== st.job) await ctrl.selectJob(payload.job, null, 'items');
      ctrl.focusLine(payload.line_anchor || payload.item_id);
      return { ok: true };

    case 'takeoff.new':
      ctrl.setView('new');
      return { ok: true };

    case 'takeoff.filter':
      st.filterStatus = String(payload.status || 'all');
      ctrl.setView('jobs');
      return { ok: true };

    case 'read_state':
      return { ok: true, state: ctrl.snapshot() };

    case 'show_proof':
      if (!payload.proof_id) return { ok: false, error: 'proof_id is required' };
      ctrl.openProofModal(String(payload.proof_id), payload.caption || '');
      return { ok: true };

    case 'answer_question':
      if (!st.job || !payload.question_id || payload.answer == null) {
        return { ok: false, error: 'job, question_id, and answer are required' };
      }
      await saveJobState(st.job, {
        kind: 'answer',
        target_id: String(payload.question_id),
        value: String(payload.answer),
        via: 'agent',
        agent_action_id: actionId,
        voice_turn_id: payload.voice_turn_id || null,
        revision_hash: st.detail && st.detail.revision_hash,
      });
      await ctrl.refreshJobState();
      return { ok: true };

    case 'accept_assumption':
      if (!st.job || !payload.assumption_id || typeof payload.accepted !== 'boolean') {
        return { ok: false, error: 'job, assumption_id, and boolean accepted are required' };
      }
      await saveJobState(st.job, {
        kind: 'assumption',
        target_id: String(payload.assumption_id),
        value: payload.accepted,
        via: 'agent',
        agent_action_id: actionId,
        voice_turn_id: payload.voice_turn_id || null,
        revision_hash: st.detail && st.detail.revision_hash,
      });
      await ctrl.refreshJobState();
      return { ok: true };

    case 'set_option':
      if (!st.job || !payload.option_id || payload.value == null) {
        return { ok: false, error: 'job, option_id, and value are required' };
      }
      await saveJobState(st.job, {
        kind: 'option',
        target_id: String(payload.option_id),
        value: payload.value,
        via: 'agent',
        agent_action_id: actionId,
        voice_turn_id: payload.voice_turn_id || null,
        revision_hash: st.detail && st.detail.revision_hash,
      });
      await ctrl.refreshJobState();
      return { ok: true };

    case 'open_3d':
      if (payload.job && payload.job !== st.job) await ctrl.selectJob(payload.job, payload.rev || null, 'plans');
      st.planUi.mode = '3d';
      ctrl.setView('plans');
      return { ok: true };

    case 'submit_correction':
      if (!st.job || !payload.item_id || payload.corrected_value == null || !payload.error_reason) {
        return { ok: false, error: 'job, item_id, corrected_value, and error_reason are required' };
      }
      await postFeedback(st.job, {
        item_id: String(payload.item_id),
        node_id: payload.node_id || null,
        aspect_group: payload.aspect_group || 'qty',
        aspect_kind: payload.aspect_kind || 'other',
        corrected_value: payload.corrected_value,
        error_reason: String(payload.error_reason),
        note: String(payload.note || ''),
        via: 'agent',
        agent_action_id: actionId,
        revision_hash: st.detail && st.detail.revision_hash,
      });
      await ctrl.reloadActiveJob();
      return { ok: true };

    case 'propose_mark':
      if (!st.job || !payload.item_id || !payload.node_id || !payload.aspect_group || !payload.aspect_kind || !payload.proposed_verdict) {
        return { ok: false, error: 'job, item_id, node_id, aspect_group, aspect_kind, proposed_verdict are required' };
      }
      await postProposal(st.job, {
        revision_hash: st.detail && st.detail.revision_hash,
        items: [{
          item_id: String(payload.item_id),
          node_id: String(payload.node_id),
          aspect_group: String(payload.aspect_group),
          aspect_kind: String(payload.aspect_kind),
          proposed_verdict: String(payload.proposed_verdict),
          note: String(payload.note || ''),
        }],
      });
      await ctrl.refreshProposal();
      return { ok: true };

    default:
      return { ok: false, error: `Unhandled verb: ${action}` };
  }
}
