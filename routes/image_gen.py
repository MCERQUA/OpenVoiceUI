"""
Image generation proxy — HuggingFace (default) / Google Gemini / Imagen APIs.
Keeps API keys server-side.

DEFAULT = FLUX.1-schnell via HF's nscale router (services/image_providers.py).
Gemini / Imagen / Nano Banana generation is IMPOSSIBLE (operator rule 2026-11-22:
Gemini is for looking at images, never generating them). services/gemini_guard.py
refuses every such request, and there is no setting that re-enables it. A text-only
request that names a Google model is served by the default model and the response
says so (`fallback_from`); a request that sends reference images to a Google model
is refused (403), because the hf: models are text-to-image only and silently
dropping the references would return the wrong picture. The Gemini functions below
are kept (never delete) but every call to them is refused before any request.

POST /api/image-gen
  body: { prompt, images?: [{mime_type, data: base64}], model?, quality?, aspect? }
  returns: { images: [{mime_type, data, url}], text, model, fallback_from? }

GET  /api/image-gen/config      — default model + which provider families are enabled
  NOTE: every generated image is saved to UPLOADS_DIR on the server immediately
        before the response is returned. `url` is the permanent server path.

  AGENT CALLERS (X-Agent-Key) ARE REFUSED with 403 agent_image_gen_refused, here and on
  /enhance: agents do not build images, the Mac lane does (services/agent_image_gate.py).

GET  /api/image-gen/saved       — load AI designs manifest (server-side, cross-device)
POST /api/image-gen/saved       — append or replace entry in manifest
DELETE /api/image-gen/saved     — remove an entry by url
"""
import base64
import json
import logging
import os
import threading
import time
import requests as http
from flask import Blueprint, jsonify, request
from pathlib import Path
from services.paths import UPLOADS_DIR
from services.metered_spend import log_spend
from services.image_providers import DEFAULT_IMAGE_MODEL, GEMINI_DISABLED_MESSAGE
from services.gemini_guard import GeminiGenerationBlocked, check_gemini_request, gemini_api_base
from services.safe_open import Anchored  # no-follow I/O (agent-writable dirs)
from services.agent_image_gate import agent_image_refusal  # agents never build images (Mike 2026-11-27)

logger = logging.getLogger(__name__)
image_gen_bp = Blueprint('image_gen', __name__)


# ── A 200 IS NOT AN IMAGE (the host agent 2026-08-26) ─────────────────────────────
# Providers return HTTP 200 with a JSON/text error body and an image-ish Content-Type.
# raise_for_status() cannot see that, and Content-Type is a LABEL the provider chose,
# not a measurement of the bytes. So the only honest check is the bytes themselves.
#
# MEASURED, this is not hypothetical — a fleet sweep of 64,131 files found 70 non-images
# saved under image extensions, including:
#   tenant-l/openvoiceui/uploads/example-jersey-{1..6}.jpg — 94 B of
#     {"error":"The requested model is deprecated and no longer supported by provider
#      hf-inference"} — served at HTTP 200 from tenant-l.jam-bot.com for 18 days
#   4 URLs on 3 live tenant-k client domains returning 200 with text/empty bodies
# tenant-l's own image-intel sidecar had diagnosed one of them on 2026-08-18 and nothing read it.
#
# This function FAILS LOUD. Writing the error body to disk is the failure mode we are
# removing; silently returning a placeholder would preserve it in a new costume.
_IMAGE_MAGIC = (
    (b'\x89PNG\r\n\x1a\n', 'image/png'),
    (b'\xff\xd8\xff',        'image/jpeg'),
    (b'GIF87a',               'image/gif'),
    (b'GIF89a',               'image/gif'),
    (b'BM',                   'image/bmp'),
    (b'II*\x00',              'image/tiff'),
    (b'MM\x00*',              'image/tiff'),
)


def _sniff_image_mime(content):
    """Return the real mime from magic bytes, or None if these are not image bytes."""
    if not content or len(content) < 12:
        return None
    for magic, mime in _IMAGE_MAGIC:
        if content.startswith(magic):
            return mime
    # WEBP and other RIFF containers carry the format at offset 8.
    if content[:4] == b'RIFF' and content[8:12] == b'WEBP':
        return 'image/webp'
    if content[:4] == b'\x00\x00\x00\x18' or content[:4] == b'\x00\x00\x00\x1c':
        if content[4:8] in (b'ftyp',):
            return 'image/heic'
    return None


def _assert_image_bytes(content, provider, model_id, declared_ct):
    """Raise with the provider's actual message if `content` is not an image.

    The error body is the most useful thing we have for diagnosis, so it goes into the
    exception text (truncated) rather than to disk under a .png name.
    """
    real_mime = _sniff_image_mime(content)
    if real_mime:
        return real_mime
    snippet = ''
    try:
        snippet = content[:400].decode('utf-8', 'replace').strip()
    except Exception:
        snippet = repr(content[:120])
    # A provider error body is usually JSON with a human-readable message; surface it.
    try:
        parsed = json.loads(snippet)
        if isinstance(parsed, dict):
            snippet = parsed.get('error') or parsed.get('message') or snippet
            if isinstance(snippet, dict):
                snippet = snippet.get('message', str(snippet))
    except Exception:
        pass
    logger.error(
        'image_gen: %s/%s returned %d bytes that are NOT an image '
        '(declared Content-Type=%s) — refusing to save. Body: %s',
        provider, model_id, len(content or b''), declared_ct, snippet)
    raise ValueError(
        f'{provider} returned a non-image body for {model_id} '
        f'(declared {declared_ct}, {len(content or b"")} bytes): {snippet}')

GEMINI_KEY = os.getenv('GEMINI_API_KEY', '')
GEMINI_BASE = f'{gemini_api_base()}/models'   # Google, or the vision proxy (GEMINI_API_BASE)
HF_TOKEN = os.getenv('HF_TOKEN', '')
HF_INFERENCE_BASE = 'https://router.huggingface.co/hf-inference/models'  # DEAD (HTTP 410)
# 2026-08-27: hf-inference no longer serves FLUX — POSTing the line above returns
#   410 'The requested model is deprecated and no longer supported by provider hf-inference'
# (verified directly against the live endpoint, not inferred). HF's provider map lists
# fal-ai (our account is 403 exhausted), together (status=error), wavespeed and nscale.
# nscale is what the fleet's own skills/huggingface/scripts/hf-image-gen.sh already uses
# successfully, so it is the proven port target rather than a guess.
# NOT A URL SWAP: nscale is OpenAI-images-compatible — JSON in, JSON out with the image
# in .data[0].b64_json. Swapping only the URL would write a JSON envelope to disk as if
# it were a PNG.
HF_IMAGES_BASE = 'https://router.huggingface.co/nscale/v1/images/generations'

# Cheap-by-default (Mike 2026-07-28): last month's ~$100 Gemini bill was driven by
# generation defaulting to Nano Banana PRO (~$0.13-0.24/img). Flash image is ~4-6x
# cheaper and fine for drafts. Pro is still available — callers must ASK for it.
# 2026-11-22: Gemini image generation is impossible (services/gemini_guard.py); the
# default is FLUX.1-schnell on HF/nscale.
DEFAULT_MODEL = DEFAULT_IMAGE_MODEL

# HuggingFace model IDs — prefix with 'hf:' in the frontend
HF_MODELS = {
    'black-forest-labs/FLUX.1-schnell',
    'black-forest-labs/FLUX.1-dev',
    'stabilityai/stable-diffusion-xl-base-1.0',
    'stabilityai/stable-diffusion-3.5-large',
    'stabilityai/stable-diffusion-3.5-large-turbo',
}

# Resolution presets for HF models (actual pixel control)
HF_QUALITY_SIZES = {
    'standard': (1024, 1024),
    'high':     (1536, 1536),
    'ultra':    (2048, 2048),
}

# Aspect ratio → width/height multipliers (base is the quality size)
HF_ASPECT_RATIOS = {
    '1:1':  (1.0, 1.0),
    '16:9': (1.33, 0.75),
    '9:16': (0.75, 1.33),
    '4:3':  (1.15, 0.87),
    '3:4':  (0.87, 1.15),
    '3:2':  (1.22, 0.82),
    '2:3':  (0.82, 1.22),
}

AI_DESIGNS_MANIFEST = UPLOADS_DIR / 'ai-designs-manifest.json'


def _load_manifest():
    try:
        mf = Anchored(UPLOADS_DIR, AI_DESIGNS_MANIFEST)   # no-follow
        if mf.is_file():
            return json.loads(mf.read_text(max_bytes=32 * 1024 * 1024))
    except Exception:
        pass
    return []


_manifest_lock = threading.Lock()


def _save_manifest(entries):
    """Atomic write (tmp + replace) so a concurrent reader never sees a
    truncated file. Callers doing read-modify-write hold _manifest_lock."""
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    # random O_EXCL temp + rename (the fixed '.json.tmp' name could be pre-planted)
    Anchored(UPLOADS_DIR, AI_DESIGNS_MANIFEST).atomic_write_text(json.dumps(entries, indent=2))


def _save_generated_image(mime_type: str, b64_data: str) -> str:
    """Save a base64-encoded generated image to UPLOADS_DIR. Returns the /uploads/... URL."""
    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    ext = mime_type.split('/')[-1] if '/' in mime_type else 'png'
    filename = f'ai-gen-{int(time.time() * 1000)}.{ext}'
    path = UPLOADS_DIR / filename
    Anchored(UPLOADS_DIR, filename).write_bytes(base64.b64decode(b64_data))  # no-follow
    logger.info('image_gen: saved generated image → %s (%d bytes)', path, path.stat().st_size)
    return f'/uploads/{filename}'


def _generate_gemini(model, prompt, images):
    """generateContent-based models (Gemini, nano-banana, etc.) — UNREACHABLE: the guard
    call below refuses every image model / IMAGE modality before a request is sent."""
    parts = []
    for i, img in enumerate(images):
        data = img.get('data')
        if not data:
            logger.warning('image_gen: skipping ref image %d — missing data (client sent empty base64)', i)
            continue
        parts.append({'inline_data': {
            'mime_type': img.get('mime_type', 'image/png'),
            'data': data,
        }})
    parts.append({'text': prompt})
    logger.info('image_gen: model=%s images=%d prompt_len=%d', model, len([p for p in parts if 'inline_data' in p]), len(prompt))

    payload = {
        'contents': [{'role': 'user', 'parts': parts}],
        'generationConfig': {'responseModalities': ['IMAGE', 'TEXT']},
    }
    url = f'{GEMINI_BASE}/{model}:generateContent?key={GEMINI_KEY}'
    check_gemini_request(url, payload)   # raises GeminiGenerationBlocked: IMAGE modality
    resp = http.post(url, json=payload, timeout=90)
    # JamBot Books: in-container Gemini image gen (requests, no SDK to attach).
    try:
        from services.jambot_books_hook import record_provider_call
        record_provider_call('gemini', endpoint=f'/{model}:generateContent', op='image',
                             units='1', status=resp.status_code, model=model)
    except Exception:
        pass
    resp.raise_for_status()
    result = resp.json()

    images_out, text_out = [], ''
    for candidate in result.get('candidates', []):
        for part in candidate.get('content', {}).get('parts', []):
            if 'inlineData' in part:
                images_out.append({
                    'mime_type': part['inlineData']['mimeType'],
                    'data': part['inlineData']['data'],
                })
            elif 'text' in part:
                text_out += part['text']
    return images_out, text_out


def _enhance_prompt(idea: str, quality: str = 'standard', style: str = '') -> str:
    """Use Gemini Flash text to turn a rough idea into a detailed merch image prompt."""
    quality_context = {
        'standard': 'print-quality merch art',
        'high': 'high-resolution 2K print-quality merch art, sharp fine detail',
        'ultra': 'ultra-high-resolution 4K print-quality merch art, photorealistic detail, maximum sharpness',
    }.get(quality, 'print-quality merch art')

    style_instruction = (
        f"Art style: {style}. " if style else
        "Art style: vintage screen-print graphic tee art, bold ink outlines, flat cel-shading with 4-5 solid colors. "
    )

    system = (
        "You are an art director specializing in apparel graphics for trade and contractor merch. "
        "Turn rough ideas into image generation prompts that produce great t-shirt and hoodie designs.\n\n"
        "T-SHIRT DESIGN RULES — these are the most important:\n"
        "- Design must be ISOLATED: single bold graphic element on a solid black or transparent background. "
        "No scenic backgrounds, no landscapes, no environments behind the subject.\n"
        "- Use 3 to 5 solid bold colors maximum. High contrast. Prints cleanly on dark fabric.\n"
        "- Style should read like: vintage concert tee, old-school band shirt, Harley Davidson apparel, "
        "classic biker patch art, or retro work-wear graphic — NOT a photograph, NOT a painting, NOT a scene.\n"
        "- The subject (character, object, logo) must be large and centered. Readable at a glance.\n"
        "- Bold clean outlines on every element. No fine detail that disappears at shirt scale.\n"
        "- If there is a character, they should look like a mascot or graphic illustration — "
        "detailed face, gear, and posture — NOT a silhouette, NOT an outline-only figure.\n\n"
        f"{_niche_rules_block()}"
        "PROMPT FORMAT — write the prompt to include:\n"
        "1. Subject description (character/object/logo with specific details)\n"
        f"2. {style_instruction}\n"
        "3. Color palette (name 3-5 specific colors, e.g. 'burnt orange, cream white, black, gold')\n"
        "4. Isolated on solid black background\n"
        "5. End with: 'apparel graphic, screen-print style, bold outlines, print-ready, no background'\n\n"
        f"Quality: {quality_context}\n\n"
        "Return ONLY the prompt. No explanation, no quotes, no intro."
    )

    payload = {
        'contents': [{'role': 'user', 'parts': [{'text': idea}]}],
        'systemInstruction': {'parts': [{'text': system}]},
        'generationConfig': {'maxOutputTokens': 512, 'temperature': 0.9},
    }
    url = f'{GEMINI_BASE}/gemini-2.0-flash:generateContent?key={GEMINI_KEY}'
    check_gemini_request(url, payload)   # text in, text out: allowed
    resp = http.post(url, json=payload, timeout=30)
    resp.raise_for_status()
    result = resp.json()

    text = ''
    for candidate in result.get('candidates', []):
        for part in candidate.get('content', {}).get('parts', []):
            if 'text' in part:
                text += part['text']
    return text.strip()


def _generate_huggingface(model_id, prompt, quality='standard', aspect='1:1'):
    """HuggingFace Inference API — FLUX, Stable Diffusion, etc."""
    if not HF_TOKEN:
        raise ValueError('HF_TOKEN not configured on server')

    base_w, base_h = HF_QUALITY_SIZES.get(quality, (1024, 1024))
    ar_w, ar_h = HF_ASPECT_RATIOS.get(aspect, (1.0, 1.0))
    # Round to nearest 8 (required by most diffusion models)
    width = round(base_w * ar_w / 8) * 8
    height = round(base_h * ar_h / 8) * 8

    logger.info('image_gen: HF model=%s quality=%s size=%dx%d prompt_len=%d',
                model_id, quality, width, height, len(prompt))

    # nscale SILENTLY IGNORES width/height keys (the shape the old hf-inference path used)
    # and takes dimensions only via OpenAI's `size` string. Sending the old parameters block
    # would be accepted and quietly ignored — a wrong-size image with no error.
    payload = {
        'model': model_id,
        'prompt': prompt,
        'n': 1,
        'size': f'{width}x{height}',
    }

    url = HF_IMAGES_BASE
    headers = {
        'Authorization': f'Bearer {HF_TOKEN}',
        'Content-Type': 'application/json',
    }
    resp = http.post(url, json=payload, headers=headers, timeout=120)
    # JamBot Books: record the Hugging Face inference call (guarded).
    try:
        from services.jambot_books_hook import record_provider_call
        record_provider_call('hf', endpoint='/' + model_id, status=resp.status_code,
                             model=model_id)
    except Exception:
        pass
    resp.raise_for_status()

    # nscale returns JSON: {"data":[{"b64_json": "..."}]} — already base64. Decode it ONLY to
    # run the magic-byte assertion, then pass the ORIGINAL string through. Re-encoding it (as
    # the old raw-bytes path did) would double-encode and produce an unopenable file.
    try:
        body = resp.json()
        b64_data = body['data'][0]['b64_json']
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ValueError(
            f'HF/nscale returned 200 but no .data[0].b64_json ({type(exc).__name__}). '
            f'A 200 is not an image — body starts: {resp.text[:200]!r}'
        ) from exc
    try:
        raw = base64.b64decode(b64_data, validate=True)
    except Exception as exc:
        raise ValueError(f'HF/nscale b64_json is not valid base64: {exc}') from exc
    mime = _assert_image_bytes(raw, 'hf', model_id, 'image/png')

    images_out = [{'mime_type': mime, 'data': b64_data}]
    return images_out, ''


def _generate_imagen(model, prompt, aspect='1:1'):
    """predict-based models (Imagen 4, etc.) — UNREACHABLE: :predict is refused by the guard."""
    payload = {
        'instances': [{'prompt': prompt}],
        'parameters': {'sampleCount': 1, 'aspectRatio': aspect},
    }
    url = f'{GEMINI_BASE}/{model}:predict?key={GEMINI_KEY}'
    check_gemini_request(url, payload)   # raises GeminiGenerationBlocked: :predict
    resp = http.post(url, json=payload, timeout=90)
    # JamBot Books: in-container Imagen gen (same Google generativelanguage API + key).
    try:
        from services.jambot_books_hook import record_provider_call
        record_provider_call('gemini', endpoint=f'/{model}:predict', op='image',
                             units='1', status=resp.status_code, model=model)
    except Exception:
        pass
    resp.raise_for_status()
    result = resp.json()

    images_out = []
    for pred in result.get('predictions', []):
        if 'bytesBase64Encoded' in pred:
            images_out.append({
                'mime_type': pred.get('mimeType', 'image/png'),
                'data': pred['bytesBase64Encoded'],
            })
    return images_out, ''


@image_gen_bp.route('/api/image-gen', methods=['POST'])
def generate_image():
    # Agents do not build images; a person in the UI still can. The refusal comes BEFORE any
    # provider call, so an agent request spends nothing. See services/agent_image_gate.py.
    refused = agent_image_refusal('/api/image-gen')
    if refused:
        return refused
    data = request.get_json(silent=True) or {}
    prompt = (data.get('prompt') or '').strip()
    images = data.get('images', [])
    model = data.get('model') or DEFAULT_MODEL
    quality = (data.get('quality') or 'standard').strip()
    aspect = (data.get('aspect') or '1:1').strip()

    if not prompt:
        return jsonify({'error': 'prompt is required'}), 400

    # Every non-hf: model on this route is a Google (Gemini / Imagen / Nano Banana) model.
    fallback_from = None
    if not model.startswith('hf:'):
        if any((img or {}).get('data') for img in (images or [])):
            # Image editing needs a model that reads reference images; the hf: models do
            # not. Refuse rather than return a picture that ignored the references.
            return jsonify({
                'error': GEMINI_DISABLED_MESSAGE + ' Reference-image editing is not '
                         'available with the hf: models, which are text-to-image only.',
                'code': 'gemini_image_gen_disabled',
                'requested_model': model,
                'default_model': DEFAULT_MODEL,
            }), 403
        logger.warning('image_gen: %s requested; Gemini never generates images — serving %s',
                       model, DEFAULT_MODEL)
        fallback_from, model = model, DEFAULT_MODEL

    try:
        is_hf = model.startswith('hf:')
        is_imagen = model.startswith('imagen-')

        if is_hf:
            hf_model_id = model[3:]  # strip 'hf:' prefix
            if not HF_TOKEN:
                return jsonify({'error': 'HF_TOKEN not configured on server'}), 503
            imgs_out, text_out = _generate_huggingface(hf_model_id, prompt, quality, aspect)
        elif is_imagen:
            if not GEMINI_KEY:
                return jsonify({'error': 'GEMINI_API_KEY not configured on server'}), 503
            imgs_out, text_out = _generate_imagen(model, prompt, aspect)
        else:
            if not GEMINI_KEY:
                return jsonify({'error': 'GEMINI_API_KEY not configured on server'}), 503
            imgs_out, text_out = _generate_gemini(model, prompt, images)

        # Spend tally — the call was made (and billed) whether or not an image came back.
        log_spend('image-gen', model, cost_key='hf-inference' if is_hf else None)

        if not imgs_out:
            return jsonify({'error': 'Model returned no image', 'text': text_out}), 502

        # Save every generated image to disk immediately — before the response leaves the server.
        # The client receives a permanent /uploads/... URL; no client-side upload step needed.
        for img in imgs_out:
            try:
                img['url'] = _save_generated_image(img['mime_type'], img['data'])
            except Exception as save_err:
                logger.error('image_gen: failed to save image to disk: %s', save_err)
                img['url'] = None  # client must handle this case

        out = {'images': imgs_out, 'text': text_out, 'model': model}
        if fallback_from:
            out['fallback_from'] = fallback_from
            out['notice'] = (f'{fallback_from} is not available (Gemini is used only to look '
                             f'at images, never to generate them); generated with {model} instead.')
        return jsonify(out)

    except GeminiGenerationBlocked as e:
        return jsonify({'error': str(e), 'code': 'gemini_image_gen_disabled'}), 403
    except http.HTTPError as e:
        # `if e.response` is always False for an error Response (Response.__bool__ is
        # .ok), which hid the upstream body behind str(e). Test for None instead.
        # The status we return stays 502: an upstream 401 must not reach the browser
        # as a 401 (that reads as "you are logged out").
        upstream = e.response.status_code if e.response is not None else None
        body = e.response.text[:400] if e.response is not None else str(e)
        logger.error('image-gen HTTP error (upstream %s): %s', upstream, body)
        out = {'error': body, 'upstream_status': upstream}
        if upstream in (401, 403):
            key = 'HF_TOKEN' if model.startswith('hf:') else 'GEMINI_API_KEY'
            out['error'] = (f'The image provider rejected this server\'s {key} '
                            f'(HTTP {upstream}); the key needs replacing. Provider said: {body}')
            out['code'] = 'provider_key_rejected'
        return jsonify(out), 502
    except Exception as e:
        logger.exception('image-gen error')
        return jsonify({'error': str(e)}), 500


def _niche_rules_block() -> str:
    """Optional trade/niche rules appended to the merch art-director prompt.

    IMAGE_GEN_NICHE_RULES (one line; a literal backslash-n becomes a newline) or
    IMAGE_GEN_NICHE_RULES_FILE (a UTF-8 text file). Unset = no niche rules, so a plain
    install never forces one trade's equipment into every design."""
    text = (os.getenv('IMAGE_GEN_NICHE_RULES') or '').replace('\\n', '\n').strip()
    path = (os.getenv('IMAGE_GEN_NICHE_RULES_FILE') or '').strip()
    if not text and path:
        try:
            text = Path(path).read_text(encoding='utf-8').strip()
        except OSError as exc:
            logger.warning('image-gen: niche rules file unreadable (%s): %s', path, exc)
    return f"{text}\n\n" if text else ""


@image_gen_bp.route('/api/image-gen/config', methods=['GET'])
def image_gen_config():
    """What the image studio should offer: the default model and which provider
    families can actually run here. Booleans only — never a key or key prefix.
    gemini_enabled is always False: Gemini never generates images here."""
    return jsonify({
        'default_model': DEFAULT_MODEL,
        'gemini_enabled': False,
        'hf_enabled': bool(HF_TOKEN),
    })


@image_gen_bp.route('/api/image-gen/enhance', methods=['POST'])
def enhance_prompt_route():
    """Enhance a rough idea into a detailed merch image prompt using Gemini."""
    refused = agent_image_refusal('/api/image-gen/enhance')   # only feeds image generation
    if refused:
        return refused
    if not GEMINI_KEY:
        return jsonify({'error': 'GEMINI_API_KEY not configured on server'}), 503

    data = request.get_json(silent=True) or {}
    idea = (data.get('idea') or '').strip()
    quality = (data.get('quality') or 'standard').strip()
    style = (data.get('style') or '').strip()

    if not idea:
        return jsonify({'error': 'idea is required'}), 400

    try:
        enhanced = _enhance_prompt(idea, quality, style)
        log_spend('image-gen/enhance', 'enhance-prompt')
        if not enhanced:
            return jsonify({'error': 'LLM returned empty response'}), 502
        logger.info('enhance_prompt: idea_len=%d → prompt_len=%d quality=%s', len(idea), len(enhanced), quality)
        return jsonify({'prompt': enhanced})
    except http.HTTPError as e:
        body = e.response.text[:400] if e.response else str(e)
        logger.error('enhance_prompt HTTP error: %s', body)
        return jsonify({'error': body}), e.response.status_code if e.response else 502
    except Exception as e:
        logger.exception('enhance_prompt error')
        return jsonify({'error': str(e)}), 500


@image_gen_bp.route('/api/image-gen/saved', methods=['GET'])
def get_saved_designs():
    """Return all saved AI designs — persisted on server, works across devices."""
    return jsonify(_load_manifest())


@image_gen_bp.route('/api/image-gen/saved', methods=['POST'])
def save_design():
    """Prepend a design entry to the server-side manifest."""
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    name = (data.get('name') or 'AI Generated').strip()[:80]
    ts = data.get('ts') or 0

    if not url:
        return jsonify({'error': 'url is required'}), 400

    with _manifest_lock:
        entries = _load_manifest()
        # Avoid duplicates — remove existing entry for same URL first
        entries = [e for e in entries if e.get('url') != url]
        entries.insert(0, {'url': url, 'name': name, 'ts': ts})
        _save_manifest(entries)
    logger.info('ai-designs manifest: saved %d entries', len(entries))
    return jsonify({'ok': True, 'count': len(entries)})


@image_gen_bp.route('/api/image-gen/saved', methods=['DELETE'])
def delete_saved_design():
    """Remove a design entry from the manifest by URL."""
    data = request.get_json(silent=True) or {}
    url = (data.get('url') or '').strip()
    if not url:
        return jsonify({'error': 'url is required'}), 400

    with _manifest_lock:
        entries = _load_manifest()
        entries = [e for e in entries if e.get('url') != url]
        _save_manifest(entries)
    return jsonify({'ok': True, 'count': len(entries)})
