"""Agents do not build images (Mike, 2026-11-27).

    "i dont want agents building images all content work should get sent to the mac to be done"

Image GENERATION routes (`POST /api/image-gen`, `POST /api/image-gen/enhance`,
`POST /api/fal/image`) call this first. A request from the tenant agent is refused with a 403
JSON body that names where image work goes instead; a person using the image page in the UI
is unaffected, and the saved-designs manifest (`/api/image-gen/saved`) is never gated.

HOW AN AGENT IS TOLD FROM A PERSON
The app's login gate (`app.require_auth`) accepts exactly two kinds of caller on these paths:
  * a person: a Clerk session (Bearer JWT or `__session` cookie) -> `g.clerk_user_id` is set
  * the tenant agent: the internal `X-Agent-Key` header (openclaw calls over the Docker network)
A browser never sends `X-Agent-Key`, so its PRESENCE is the agent signal. Presence, not a
matching value: a wrong key is still an agent asking, and must not be read as "not an agent".
With Clerk ON, an agent that drops the header gets the gate's own 401, so it cannot slip past
by omitting it.

WHAT THIS CANNOT TELL (stated, not hidden)
  * Clerk OFF (single-user self-host, no login): a caller without `X-Agent-Key` is
    indistinguishable from the owner, so it is allowed, exactly as before.
  * A canvas page the agent WROTE, opened by the owner, runs in the owner's browser with the
    owner's session; its fetch looks like a person. That path needs a page-level control.

`IMAGE_GEN_ALLOW_AGENT=1` turns the refusal off for an install that wants agents to generate
(default OFF). `IMAGE_GEN_AGENT_ROUTE` replaces the "send it here instead" hint in the refusal,
and `IMAGE_GEN_AGENT_SEND_TO` (optional) adds a structured `send_to` target to the 403 body
(e.g. the address of the lane that makes images on an operator's deployment).
"""
import logging
import os

from flask import g, jsonify, request

logger = logging.getLogger(__name__)

DEFAULT_ROUTE_HINT = (
    'Agents do not generate images on this server: ask the person you work for to generate '
    'it in the UI, or set IMAGE_GEN_AGENT_ROUTE to name the workflow that makes images here.'
)

_TRUTHY = ('1', 'true', 'yes', 'on')


def _agents_allowed() -> bool:
    return (os.getenv('IMAGE_GEN_ALLOW_AGENT') or '').strip().lower() in _TRUTHY


def is_agent_caller() -> bool:
    """True when this request comes from an agent rather than a person.

    `X-Agent-Key` present (any value) -> agent. A person never sends that header.
    """
    return request.headers.get('X-Agent-Key') is not None


def agent_image_refusal(route: str):
    """Return a (response, 403) tuple to send back when an agent asks to generate an image,
    or None when the caller may proceed."""
    if _agents_allowed() or not is_agent_caller():
        return None
    custom = (os.getenv('IMAGE_GEN_AGENT_ROUTE') or '').strip()
    send_to = (os.getenv('IMAGE_GEN_AGENT_SEND_TO') or '').strip()
    logger.warning('image generation refused for an agent caller: route=%s user=%s',
                   route, g.get('clerk_user_id'))
    body = {
        'error': 'Agents do not generate images on this server.',
        'code': 'agent_image_gen_refused',
        'route': route,
        'how': custom or DEFAULT_ROUTE_HINT,
    }
    if send_to:
        body['send_to'] = send_to
    return jsonify(body), 403
