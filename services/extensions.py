"""services/extensions.py — Generic external extension loader (OVU_EXT_DIR).

Loads optional external extensions declared via ``OVU_EXT_DIR`` (a single
directory path or an ``os.pathsep``-separated list of directories, each
containing an ``ext.json`` manifest with ``"schema": "ovu-ext/1"``).

Invariants:
- When ``OVU_EXT_DIR`` is unset or empty, every entry point is a strict no-op:
  zero routes added, zero blueprints registered, zero ``sys.path`` mutations.
- When ``OVU_EXT_DIR`` is explicitly set, validation is fail-closed: invalid
  JSON, unknown schema, missing paths, path traversal / symlink escapes,
  missing import targets, or route/blueprint/prefix/view-id collisions raise
  ``ExtensionLoadError`` rather than silently shadowing or partial-loading.
"""
from __future__ import annotations

import importlib
import json
import logging
import mimetypes
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.parse import urlencode

from flask import Blueprint, Flask, Response, current_app, has_app_context, jsonify, redirect, request

logger = logging.getLogger(__name__)

MANIFEST_FILENAME = 'ext.json'
SCHEMA_VERSION = 'ovu-ext/1'
HUB_MANIFEST_SCHEMA = 'ovu-hub-ext/1'
APP_EXTENSION_KEY = 'ovu_extensions'

_SLUG_RE = re.compile(r'^[a-z0-9][a-z0-9_-]{0,63}$')
_IMPORT_SPEC_RE = re.compile(
    r'^[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*:[A-Za-z_][A-Za-z0-9_]*$'
)
_COMMIT_OR_TAG_RE = re.compile(
    r'^(?:[0-9a-fA-F]{7,40}|v?[0-9]+\.[0-9]+\.[0-9]+(?:[.-][A-Za-z0-9._-]+)?)$'
)
_SEGMENT_RE = re.compile(r'^[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}$')
_CONTROL_CHARS_RE = re.compile(r'[\x00-\x1f\x7f]')
_HTTP_METHODS = frozenset({'GET', 'HEAD', 'POST', 'PUT', 'PATCH', 'DELETE', 'OPTIONS'})
_REDIRECT_STATUSES = frozenset({301, 302, 307, 308})

# Extensions may never declare self-gated prefixes or static mounts over core
# platform/admin surfaces.
_RESERVED_PREFIXES = frozenset({
    '/admin',
    '/src/admin.html',
    '/api/admin',
    '/api/vault',
    '/api/workspace',
    '/api/refactor',
    '/api/server-stats',
    '/api/plugins',
    '/api/services',
    '/api/version',
    '/api/biz',
    '/hub',
    '/connect/v1',
    '/pages',
})
_RESERVED_STATIC_PREFIXES = _RESERVED_PREFIXES | frozenset({
    '/api',
    '/static',
    '/src',
    '/jb',
    '/uploads',
    '/plugins',
})

# Strictly allowed static web asset types served via /hub/ext/assets/<ext>/<path>.
_HUB_ASSET_TYPES = {
    '.js': 'application/javascript',
    '.mjs': 'application/javascript',
    '.css': 'text/css',
    '.json': 'application/json',
    '.svg': 'image/svg+xml',
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
    '.ico': 'image/x-icon',
    '.woff2': 'font/woff2',
}


class ExtensionLoadError(RuntimeError):
    """Raised when an extension in OVU_EXT_DIR fails validation or loading."""


@dataclass(frozen=True)
class BodyLimitRule:
    extension: str
    prefix: str
    max_bytes: int
    methods: frozenset[str] | None = None
    path_contains: tuple[str, ...] = ()
    path_regex: re.Pattern[str] | None = None
    raw_body: bool = False
    label: str = ''

    def matches(self, method: str, path: str) -> bool:
        if self.methods is not None and method.upper() not in self.methods:
            return False
        if not path.startswith(self.prefix):
            return False
        for needle in self.path_contains:
            if needle not in path:
                return False
        if self.path_regex is not None and not self.path_regex.search(path):
            return False
        return True


@dataclass(frozen=True)
class StaticDirMount:
    extension: str
    url_prefix: str
    root_dir: Path


@dataclass(frozen=True)
class HubViewDescriptor:
    extension: str
    id: str
    label: str
    route: str
    module_rel: str
    module_path: Path
    css_rel: str | None = None
    css_path: Path | None = None
    icon: str | None = None
    section: str = 'extensions'
    order: int = 100
    admin_only: bool = False

    def to_manifest_dict(self) -> dict[str, Any]:
        return {
            'id': self.id,
            'extension': self.extension,
            'label': self.label,
            'icon': self.icon,
            'route': self.route,
            'module_url': f'/hub/ext/assets/{self.extension}/{self.module_rel}',
            'css_url': f'/hub/ext/assets/{self.extension}/{self.css_rel}' if self.css_rel else None,
            'section': self.section,
            'order': self.order,
            'admin_only': self.admin_only,
        }


@dataclass(frozen=True)
class ForwardParamRule:
    param: str
    pattern: re.Pattern[str]


@dataclass(frozen=True)
class ParamRedirectRule:
    param: str
    pattern: re.Pattern[str]
    to_path_template: str
    forward_params: tuple[ForwardParamRule, ...] = ()


@dataclass(frozen=True)
class LegacyRedirectRule:
    extension: str
    from_path: str
    to_path: str
    status: int = 302
    param_redirects: tuple[ParamRedirectRule, ...] = ()

    def resolve(self, args: Any) -> tuple[str, int]:
        if args:
            for pr in self.param_redirects:
                val = str(args.get(pr.param) or '').strip()
                if val and pr.pattern.fullmatch(val):
                    dest = pr.to_path_template.replace('{' + pr.param + '}', val)
                    forwarded: list[tuple[str, str]] = []
                    for fp in pr.forward_params:
                        fval = str(args.get(fp.param) or '').strip()
                        if fval and fp.pattern.fullmatch(fval):
                            forwarded.append((fp.param, fval))
                    if forwarded:
                        sep = '&' if '?' in dest else '?'
                        dest = dest + sep + urlencode(forwarded)
                    return dest, self.status
        return self.to_path, self.status


@dataclass(frozen=True)
class ExtensionManifest:
    root_dir: Path
    name: str
    version: str
    min_public_commit: str | None = None
    description: str = ''
    python_paths: tuple[Path, ...] = ()
    blueprints: tuple[str, ...] = ()
    biz_registrars: tuple[str, ...] = ()
    self_gated_prefixes: tuple[tuple[str, str], ...] = ()
    body_limits: tuple[BodyLimitRule, ...] = ()
    static_dirs: tuple[StaticDirMount, ...] = ()
    hub_views: tuple[HubViewDescriptor, ...] = ()
    hub_assets_dir: Path | None = None
    legacy_redirects: tuple[LegacyRedirectRule, ...] = ()


@dataclass
class ExtensionRegistry:
    extensions: tuple[ExtensionManifest, ...] = ()
    self_gated_prefixes: tuple[tuple[str, str], ...] = ()
    body_limits: tuple[BodyLimitRule, ...] = ()
    hub_views: tuple[HubViewDescriptor, ...] = ()
    hub_asset_roots: dict[str, tuple[Path, frozenset[Path], tuple[Path, ...]]] = field(default_factory=dict)
    hub_admin_only_assets: dict[str, tuple[frozenset[Path], tuple[Path, ...]]] = field(default_factory=dict)
    legacy_redirects: dict[str, LegacyRedirectRule] = field(default_factory=dict)
    biz_namespaces: frozenset[str] = field(default_factory=frozenset)
    added_sys_paths: tuple[str, ...] = ()


EMPTY_REGISTRY = ExtensionRegistry()

# Set by routes/biz.py at import time so services/extensions.py stays decoupled.
_biz_registrar_hook: Callable[[Flask, str, list[Callable[..., Any]]], None] | None = None
# Tracks (resolved_root_str, registrar_spec) already bound onto the primary biz blueprint at import time.
_bound_biz_registrars: dict[tuple[str, str], str] = {}
# Tracks normalized /api/biz/v1/<seg> namespaces registered by each bound registrar.
_bound_biz_namespaces: dict[tuple[str, str], frozenset[str]] = {}


def _extract_biz_namespace(rule: str, api_prefix: str = '/api/biz/v1') -> str | None:
    """Return normalized first path segment under /api/biz/v1/<seg>/..., or None."""
    pref = api_prefix.rstrip('/') + '/'
    if not rule.startswith(pref):
        return None
    rest = rule[len(pref):].split('/', 1)[0]
    if not rest or '<' in rest:
        return None
    seg = re.sub(r'[^a-z0-9_]', '', rest.lower().replace('-', '_'))
    return seg or None


def set_biz_registrar_hook(hook: Callable[[Flask, str, list[Callable[..., Any]]], None] | None) -> None:
    """Register callback used when dynamically binding extension biz registrars to an app."""
    global _biz_registrar_hook
    _biz_registrar_hook = hook


def get_registry(app: Flask | None = None) -> ExtensionRegistry:
    """Return the active ExtensionRegistry for the given (or current) Flask app."""
    if app is not None:
        reg = app.extensions.get(APP_EXTENSION_KEY)
        return reg if isinstance(reg, ExtensionRegistry) else EMPTY_REGISTRY
    if has_app_context():
        reg = current_app.extensions.get(APP_EXTENSION_KEY)
        return reg if isinstance(reg, ExtensionRegistry) else EMPTY_REGISTRY
    return EMPTY_REGISTRY


def get_loaded_extensions(app: Flask | None = None) -> list[ExtensionManifest]:
    return list(get_registry(app).extensions)


# ---------------------------------------------------------------------------
# Path confinement + manifest parsing
# ---------------------------------------------------------------------------

def _normalize_rel_posix(raw: Any, field_name: str) -> str:
    if not isinstance(raw, str) or not raw.strip():
        raise ExtensionLoadError(f'{field_name} must be a non-empty relative path string')
    if _CONTROL_CHARS_RE.search(raw) or '\\' in raw:
        raise ExtensionLoadError(f'{field_name} contains disallowed characters: {raw!r}')
    if raw.startswith('/'):
        raise ExtensionLoadError(f'{field_name} must be relative to the extension dir: {raw!r}')
    parts = [p for p in raw.split('/') if p != '']
    if not parts:
        raise ExtensionLoadError(f'{field_name} must not be empty')
    for seg in parts:
        if seg in ('.', '..') or not _SEGMENT_RE.match(seg):
            raise ExtensionLoadError(f'{field_name} contains unsafe path segment {seg!r}: {raw!r}')
    return '/'.join(parts)


def _resolve_confined(
    ext_root: Path,
    raw_rel: Any,
    field_name: str,
    *,
    expect_dir: bool = False,
    expect_file: bool = False,
) -> tuple[str, Path]:
    rel = _normalize_rel_posix(raw_rel, field_name)
    root_real = ext_root.resolve(strict=True)
    cur = root_real
    for seg in rel.split('/'):
        cur = cur / seg
        if cur.is_symlink():
            raise ExtensionLoadError(f'{field_name} must not traverse symlinks: {raw_rel!r}')
    try:
        resolved = cur.resolve(strict=True)
    except OSError as exc:
        raise ExtensionLoadError(f'{field_name} path does not exist: {raw_rel!r}') from exc
    if not resolved.is_relative_to(root_real):
        raise ExtensionLoadError(f'{field_name} escapes extension directory: {raw_rel!r}')
    if expect_dir and not resolved.is_dir():
        raise ExtensionLoadError(f'{field_name} must be a directory: {raw_rel!r}')
    if expect_file and not resolved.is_file():
        raise ExtensionLoadError(f'{field_name} must be a regular file: {raw_rel!r}')
    return rel, resolved


def _format_bytes_label(n: int) -> str:
    if n % (1024 * 1024) == 0:
        return f'{n // (1024 * 1024)} MB'
    if n % 1024 == 0:
        return f'{n // 1024} KB'
    return f'{n} bytes'


def _normalize_url_prefix(raw: Any, field_name: str, reserved: frozenset[str]) -> tuple[str, str]:
    if not isinstance(raw, str) or not raw.startswith('/') or _CONTROL_CHARS_RE.search(raw):
        raise ExtensionLoadError(f'{field_name} must be a URL path starting with "/": {raw!r}')
    if '?' in raw or '#' in raw or '..' in raw.split('/') or '//' in raw:
        raise ExtensionLoadError(f'{field_name} is malformed: {raw!r}')
    bare = raw.rstrip('/')
    if not bare:
        raise ExtensionLoadError(f'{field_name} must not be root "/"')
    slash = bare + '/'
    for r in reserved:
        rb = r.rstrip('/')
        if bare == rb or bare.startswith(rb + '/') or rb.startswith(slash):
            raise ExtensionLoadError(f'{field_name} {raw!r} collides with reserved prefix {r!r}')
    return bare, slash


def _parse_limit_entries(
    ext_name: str,
    entries: Any,
    field_name: str,
    *,
    default_raw_body: bool,
) -> list[BodyLimitRule]:
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ExtensionLoadError(f'{ext_name}: {field_name} must be a list')
    rules: list[BodyLimitRule] = []
    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ExtensionLoadError(f'{ext_name}: {field_name}[{idx}] must be an object')
        prefix = item.get('prefix')
        path_prefix = item.get('path_prefix')
        if prefix is not None and path_prefix is not None and prefix != path_prefix:
            raise ExtensionLoadError(
                f'{ext_name}: {field_name}[{idx}] has conflicting prefix and path_prefix'
            )
        chosen = prefix if prefix is not None else path_prefix
        if not isinstance(chosen, str) or not chosen.startswith('/') or _CONTROL_CHARS_RE.search(chosen):
            raise ExtensionLoadError(
                f'{ext_name}: {field_name}[{idx}].prefix must start with "/": {chosen!r}'
            )
        max_bytes = item.get('max_bytes')
        if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
            raise ExtensionLoadError(
                f'{ext_name}: {field_name}[{idx}].max_bytes must be a positive integer'
            )
        raw_methods = item.get('methods')
        methods: frozenset[str] | None = None
        if raw_methods is not None:
            if not isinstance(raw_methods, list) or not raw_methods:
                raise ExtensionLoadError(f'{ext_name}: {field_name}[{idx}].methods must be a non-empty list')
            norm_m = set()
            for m in raw_methods:
                if not isinstance(m, str) or m.upper() not in _HTTP_METHODS:
                    raise ExtensionLoadError(f'{ext_name}: {field_name}[{idx}] invalid HTTP method {m!r}')
                norm_m.add(m.upper())
            methods = frozenset(norm_m)
        raw_contains = item.get('path_contains')
        path_contains: tuple[str, ...] = ()
        if raw_contains is not None:
            if not isinstance(raw_contains, list) or not all(isinstance(s, str) and s for s in raw_contains):
                raise ExtensionLoadError(
                    f'{ext_name}: {field_name}[{idx}].path_contains must be a list of non-empty strings'
                )
            path_contains = tuple(raw_contains)
        raw_rx = item.get('path_regex')
        compiled_rx: re.Pattern[str] | None = None
        if raw_rx is not None:
            if not isinstance(raw_rx, str) or not raw_rx:
                raise ExtensionLoadError(f'{ext_name}: {field_name}[{idx}].path_regex must be a string')
            try:
                compiled_rx = re.compile(raw_rx)
            except re.error as exc:
                raise ExtensionLoadError(
                    f'{ext_name}: {field_name}[{idx}].path_regex invalid regex: {exc}'
                ) from exc
        raw_body = item.get('raw_body', default_raw_body)
        if not isinstance(raw_body, bool):
            raise ExtensionLoadError(f'{ext_name}: {field_name}[{idx}].raw_body must be a boolean')
        label = item.get('label')
        if label is None:
            label_str = _format_bytes_label(max_bytes)
        elif isinstance(label, str) and label.strip() and not _CONTROL_CHARS_RE.search(label):
            label_str = label.strip()
        else:
            raise ExtensionLoadError(f'{ext_name}: {field_name}[{idx}].label must be a clean string')
        rules.append(BodyLimitRule(
            extension=ext_name,
            prefix=chosen,
            max_bytes=max_bytes,
            methods=methods,
            path_contains=path_contains,
            path_regex=compiled_rx,
            raw_body=raw_body,
            label=label_str,
        ))
    return rules


def _parse_legacy_redirects(ext_name: str, entries: Any) -> list[LegacyRedirectRule]:
    if entries is None:
        return []
    if not isinstance(entries, list):
        raise ExtensionLoadError(f'{ext_name}: legacy_redirects must be a list')
    out: list[LegacyRedirectRule] = []
    seen_from: set[str] = set()
    for idx, item in enumerate(entries):
        if not isinstance(item, dict):
            raise ExtensionLoadError(f'{ext_name}: legacy_redirects[{idx}] must be an object')
        from_path = item.get('from_path')
        if (
            not isinstance(from_path, str)
            or not from_path.startswith('/')
            or len(from_path) < 2
            or '?' in from_path
            or '#' in from_path
            or '..' in from_path.split('/')
            or _CONTROL_CHARS_RE.search(from_path)
        ):
            raise ExtensionLoadError(
                f'{ext_name}: legacy_redirects[{idx}].from_path invalid: {from_path!r}'
            )
        if from_path in seen_from:
            raise ExtensionLoadError(
                f'{ext_name}: duplicate legacy_redirects from_path {from_path!r}'
            )
        seen_from.add(from_path)
        to_path = item.get('to_path')
        if (
            not isinstance(to_path, str)
            or not to_path.startswith('/')
            or to_path.startswith('//')
            or _CONTROL_CHARS_RE.search(to_path)
        ):
            raise ExtensionLoadError(
                f'{ext_name}: legacy_redirects[{idx}].to_path must be a relative path starting with "/": {to_path!r}'
            )
        status = item.get('status', 302)
        if not isinstance(status, int) or isinstance(status, bool) or status not in _REDIRECT_STATUSES:
            raise ExtensionLoadError(
                f'{ext_name}: legacy_redirects[{idx}].status must be one of {sorted(_REDIRECT_STATUSES)}'
            )
        raw_prs = item.get('param_redirects', [])
        if not isinstance(raw_prs, list):
            raise ExtensionLoadError(f'{ext_name}: legacy_redirects[{idx}].param_redirects must be a list')
        parsed_prs: list[ParamRedirectRule] = []
        for pidx, pr in enumerate(raw_prs):
            if not isinstance(pr, dict):
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}] must be an object'
                )
            p_name = pr.get('param')
            p_pat = pr.get('pattern')
            p_to = pr.get('to_path')
            p_icase = pr.get('ignore_case', False)
            if not isinstance(p_name, str) or not p_name or _CONTROL_CHARS_RE.search(p_name):
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}].param invalid'
                )
            if not isinstance(p_pat, str) or not p_pat:
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}].pattern invalid'
                )
            if not isinstance(p_icase, bool):
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}].ignore_case must be bool'
                )
            if (
                not isinstance(p_to, str)
                or not p_to.startswith('/')
                or p_to.startswith('//')
                or _CONTROL_CHARS_RE.search(p_to)
            ):
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}].to_path invalid: {p_to!r}'
                )
            try:
                compiled = re.compile(p_pat, re.IGNORECASE if p_icase else 0)
            except re.error as exc:
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}].pattern regex error: {exc}'
                ) from exc
            raw_fps = pr.get('forward_params', [])
            if not isinstance(raw_fps, list):
                raise ExtensionLoadError(
                    f'{ext_name}: legacy_redirects[{idx}].param_redirects[{pidx}].forward_params must be a list'
                )
            fps: list[ForwardParamRule] = []
            for fidx, fp in enumerate(raw_fps):
                if not isinstance(fp, dict):
                    raise ExtensionLoadError(
                        f'{ext_name}: forward_params[{fidx}] must be an object'
                    )
                fn = fp.get('param')
                fpat = fp.get('pattern')
                fic = fp.get('ignore_case', False)
                if not isinstance(fn, str) or not fn or not isinstance(fpat, str) or not fpat or not isinstance(fic, bool):
                    raise ExtensionLoadError(
                        f'{ext_name}: forward_params[{fidx}] invalid'
                    )
                try:
                    fcompiled = re.compile(fpat, re.IGNORECASE if fic else 0)
                except re.error as exc:
                    raise ExtensionLoadError(f'{ext_name}: forward_params[{fidx}] regex error: {exc}') from exc
                fps.append(ForwardParamRule(param=fn, pattern=fcompiled))
            parsed_prs.append(ParamRedirectRule(
                param=p_name,
                pattern=compiled,
                to_path_template=p_to,
                forward_params=tuple(fps),
            ))
        out.append(LegacyRedirectRule(
            extension=ext_name,
            from_path=from_path,
            to_path=to_path,
            status=status,
            param_redirects=tuple(parsed_prs),
        ))
    return out


def parse_ext_dirs(ext_dir: str | Path | Iterable[str | Path] | None = None) -> list[Path]:
    """Resolve OVU_EXT_DIR entries. Empty/unset -> []; missing dir -> ExtensionLoadError."""
    raw_entries: list[str]
    if ext_dir is None:
        env_val = os.getenv('OVU_EXT_DIR', '').strip()
        if not env_val:
            return []
        raw_entries = [p.strip() for p in env_val.split(os.pathsep) if p.strip()]
    elif isinstance(ext_dir, Path):
        raw_entries = [str(ext_dir)]
    elif isinstance(ext_dir, str):
        stripped = ext_dir.strip()
        if not stripped:
            return []
        raw_entries = [p.strip() for p in stripped.split(os.pathsep) if p.strip()]
    else:
        raw_entries = [str(p).strip() for p in ext_dir if str(p).strip()]

    dirs: list[Path] = []
    for entry in raw_entries:
        p = Path(entry)
        if not p.exists() or not p.is_dir():
            raise ExtensionLoadError(f'OVU_EXT_DIR entry does not exist or is not a directory: {entry!r}')
        dirs.append(p.resolve(strict=True))
    return dirs


def load_manifest(ext_root: Path) -> ExtensionManifest:
    """Validate and parse <ext_root>/ext.json fail-closed."""
    if not ext_root.exists() or not ext_root.is_dir():
        raise ExtensionLoadError(f'Extension root is not a directory: {ext_root}')
    root_real = ext_root.resolve(strict=True)
    manifest_file = root_real / MANIFEST_FILENAME
    if manifest_file.is_symlink():
        raise ExtensionLoadError(f'{MANIFEST_FILENAME} must not be a symlink: {manifest_file}')
    if not manifest_file.is_file():
        raise ExtensionLoadError(f'Missing {MANIFEST_FILENAME} in extension dir: {root_real}')
    try:
        raw = json.loads(manifest_file.read_text(encoding='utf-8'))
    except (OSError, ValueError) as exc:
        raise ExtensionLoadError(f'Invalid JSON in {manifest_file}: {exc}') from exc
    if not isinstance(raw, dict):
        raise ExtensionLoadError(f'{manifest_file} must contain a JSON object')

    schema = raw.get('schema')
    if schema != SCHEMA_VERSION:
        raise ExtensionLoadError(
            f'{manifest_file}: unsupported schema {schema!r} (expected {SCHEMA_VERSION!r})'
        )
    name = raw.get('name')
    if not isinstance(name, str) or not _SLUG_RE.match(name):
        raise ExtensionLoadError(f'{manifest_file}: invalid extension name {name!r}')
    version = raw.get('version')
    if not isinstance(version, str) or not version.strip() or len(version) > 64 or _CONTROL_CHARS_RE.search(version):
        raise ExtensionLoadError(f'{name}: invalid version {version!r}')

    min_public_commit = raw.get('min_public_commit')
    if min_public_commit is not None:
        if not isinstance(min_public_commit, str) or not _COMMIT_OR_TAG_RE.match(min_public_commit):
            raise ExtensionLoadError(
                f'{name}: invalid min_public_commit {min_public_commit!r}'
            )

    description = raw.get('description', '')
    if not isinstance(description, str):
        raise ExtensionLoadError(f'{name}: description must be a string')

    # python_paths
    raw_py_paths = raw.get('python_paths', [])
    if not isinstance(raw_py_paths, list):
        raise ExtensionLoadError(f'{name}: python_paths must be a list')
    python_paths: list[Path] = []
    for idx, p_rel in enumerate(raw_py_paths):
        _, resolved = _resolve_confined(root_real, p_rel, f'{name}.python_paths[{idx}]', expect_dir=True)
        python_paths.append(resolved)

    # blueprints
    raw_bps = raw.get('blueprints', [])
    if not isinstance(raw_bps, list):
        raise ExtensionLoadError(f'{name}: blueprints must be a list')
    blueprints: list[str] = []
    for idx, spec in enumerate(raw_bps):
        if not isinstance(spec, str) or not _IMPORT_SPEC_RE.match(spec):
            raise ExtensionLoadError(f'{name}: blueprints[{idx}] invalid import spec {spec!r}')
        blueprints.append(spec)

    # biz_registrars
    raw_regs = raw.get('biz_registrars', [])
    if not isinstance(raw_regs, list):
        raise ExtensionLoadError(f'{name}: biz_registrars must be a list')
    biz_registrars: list[str] = []
    for idx, spec in enumerate(raw_regs):
        if not isinstance(spec, str) or not _IMPORT_SPEC_RE.match(spec):
            raise ExtensionLoadError(f'{name}: biz_registrars[{idx}] invalid import spec {spec!r}')
        biz_registrars.append(spec)

    # self_gated_prefixes
    raw_sgp = raw.get('self_gated_prefixes', [])
    if not isinstance(raw_sgp, list):
        raise ExtensionLoadError(f'{name}: self_gated_prefixes must be a list')
    self_gated: list[tuple[str, str]] = []
    for idx, pref in enumerate(raw_sgp):
        self_gated.append(_normalize_url_prefix(pref, f'{name}.self_gated_prefixes[{idx}]', _RESERVED_PREFIXES))

    # body_limits + chunk_limits
    body_limits = _parse_limit_entries(name, raw.get('body_limits'), 'body_limits', default_raw_body=False)
    body_limits.extend(_parse_limit_entries(name, raw.get('chunk_limits'), 'chunk_limits', default_raw_body=True))

    # static_dirs
    raw_static = raw.get('static_dirs', [])
    if not isinstance(raw_static, list):
        raise ExtensionLoadError(f'{name}: static_dirs must be a list')
    static_dirs: list[StaticDirMount] = []
    for idx, entry in enumerate(raw_static):
        if not isinstance(entry, dict):
            raise ExtensionLoadError(f'{name}: static_dirs[{idx}] must be an object')
        bare, _ = _normalize_url_prefix(
            entry.get('url_prefix'), f'{name}.static_dirs[{idx}].url_prefix', _RESERVED_STATIC_PREFIXES
        )
        _, sdir = _resolve_confined(root_real, entry.get('dir'), f'{name}.static_dirs[{idx}].dir', expect_dir=True)
        static_dirs.append(StaticDirMount(extension=name, url_prefix=bare, root_dir=sdir))

    # hub_assets_dir (optional)
    hub_assets_dir: Path | None = None
    if raw.get('hub_assets_dir') is not None:
        _, had = _resolve_confined(root_real, raw.get('hub_assets_dir'), f'{name}.hub_assets_dir', expect_dir=True)
        if had == root_real:
            raise ExtensionLoadError(f'{name}: hub_assets_dir must be a subdirectory, not extension root')
        hub_assets_dir = had

    # hub_views
    raw_views = raw.get('hub_views', [])
    if not isinstance(raw_views, list):
        raise ExtensionLoadError(f'{name}: hub_views must be a list')
    hub_views: list[HubViewDescriptor] = []
    seen_view_ids: set[str] = set()
    for idx, entry in enumerate(raw_views):
        if not isinstance(entry, dict):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}] must be an object')
        vid = entry.get('id')
        if not isinstance(vid, str) or not _SLUG_RE.match(vid):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}].id invalid: {vid!r}')
        if vid in seen_view_ids:
            raise ExtensionLoadError(f'{name}: duplicate hub_views id {vid!r}')
        seen_view_ids.add(vid)
        vlabel = entry.get('label')
        if not isinstance(vlabel, str) or not vlabel.strip() or len(vlabel) > 80 or _CONTROL_CHARS_RE.search(vlabel):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}].label invalid')
        vroute = entry.get('route')
        if (
            not isinstance(vroute, str)
            or not vroute.strip()
            or len(vroute) > 160
            or any(c.isspace() for c in vroute)
            or _CONTROL_CHARS_RE.search(vroute)
        ):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}].route invalid: {vroute!r}')
        mod_rel, mod_path = _resolve_confined(
            root_real, entry.get('module'), f'{name}.hub_views[{idx}].module', expect_file=True
        )
        if mod_path.suffix.lower() not in ('.js', '.mjs'):
            raise ExtensionLoadError(
                f'{name}: hub_views[{idx}].module must be a .js or .mjs file: {mod_rel!r}'
            )
        css_rel: str | None = None
        css_path: Path | None = None
        if entry.get('css') is not None:
            css_rel, css_path = _resolve_confined(
                root_real, entry.get('css'), f'{name}.hub_views[{idx}].css', expect_file=True
            )
            if css_path.suffix.lower() != '.css':
                raise ExtensionLoadError(
                    f'{name}: hub_views[{idx}].css must be a .css file: {css_rel!r}'
                )
        icon = entry.get('icon')
        if icon is not None:
            if not isinstance(icon, str) or len(icon) > 64 or _CONTROL_CHARS_RE.search(icon):
                raise ExtensionLoadError(f'{name}: hub_views[{idx}].icon invalid')
        section = entry.get('section', 'extensions')
        if not isinstance(section, str) or not section.strip() or len(section) > 64 or _CONTROL_CHARS_RE.search(section):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}].section invalid')
        order = entry.get('order', 100)
        if not isinstance(order, int) or isinstance(order, bool):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}].order must be an integer')
        admin_only = entry.get('admin_only', False)
        if not isinstance(admin_only, bool):
            raise ExtensionLoadError(f'{name}: hub_views[{idx}].admin_only must be a boolean')
        hub_views.append(HubViewDescriptor(
            extension=name,
            id=vid,
            label=vlabel.strip(),
            route=vroute,
            module_rel=mod_rel,
            module_path=mod_path,
            css_rel=css_rel,
            css_path=css_path,
            icon=icon,
            section=section.strip(),
            order=order,
            admin_only=admin_only,
        ))

    # legacy_redirects
    legacy_redirects = _parse_legacy_redirects(name, raw.get('legacy_redirects'))

    return ExtensionManifest(
        root_dir=root_real,
        name=name,
        version=version.strip(),
        min_public_commit=min_public_commit,
        description=description,
        python_paths=tuple(python_paths),
        blueprints=tuple(blueprints),
        biz_registrars=tuple(biz_registrars),
        self_gated_prefixes=tuple(self_gated),
        body_limits=tuple(body_limits),
        static_dirs=tuple(static_dirs),
        hub_views=tuple(hub_views),
        hub_assets_dir=hub_assets_dir,
        legacy_redirects=tuple(legacy_redirects),
    )


# ---------------------------------------------------------------------------
# Import + collision helpers
# ---------------------------------------------------------------------------

def _ensure_sys_paths(manifest: ExtensionManifest) -> list[str]:
    added: list[str] = []
    candidates = [str(p) for p in manifest.python_paths]
    root_str = str(manifest.root_dir)
    if root_str not in candidates:
        candidates.append(root_str)
    for entry in candidates:
        if entry not in sys.path:
            sys.path.insert(0, entry)
            added.append(entry)
    return added


def _import_target(spec: str, context_label: str) -> Any:
    mod_name, attr_name = spec.split(':', 1)
    try:
        mod = importlib.import_module(mod_name)
    except Exception as exc:
        raise ExtensionLoadError(f'{context_label}: failed to import module {mod_name!r}: {exc}') from exc
    if not hasattr(mod, attr_name):
        raise ExtensionLoadError(f'{context_label}: module {mod_name!r} has no attribute {attr_name!r}')
    return getattr(mod, attr_name)


def _norm_methods(methods: Iterable[str] | None) -> set[str]:
    if not methods:
        return {'GET'}
    return {m.upper() for m in methods} - {'HEAD', 'OPTIONS'}


class _MockAppForRules:
    def __init__(self) -> None:
        self.rules: list[tuple[str, set[str], str]] = []

    def add_url_rule(self, rule: str, endpoint: str | None = None, view_func: Any = None, **kw: Any) -> None:
        ep = endpoint or (getattr(view_func, '__name__', '') if view_func else '')
        self.rules.append((rule, _norm_methods(kw.get('methods')), ep))

    def __getattr__(self, _name: str) -> Any:
        return lambda *a, **kw: None


class _MockBlueprintState:
    def __init__(self, bp: Blueprint) -> None:
        self.app = _MockAppForRules()
        self.blueprint = bp
        self.url_prefix = bp.url_prefix
        self.subdomain = bp.subdomain
        self.url_defaults: dict[str, Any] = {}
        self.name_prefix = ''
        self.options: dict[str, Any] = {}

    def add_url_rule(self, rule: str, endpoint: str | None = None, view_func: Any = None, **kw: Any) -> None:
        prefix = self.url_prefix or ''
        full_rule = (prefix.rstrip('/') + '/' + rule.lstrip('/')) if prefix else rule
        self.app.add_url_rule(full_rule, endpoint=endpoint, view_func=view_func, **kw)

    def __getattr__(self, _name: str) -> Any:
        return lambda *a, **kw: None


def _collect_deferred_bp_rules(
    bp: Blueprint,
    deferred_slice: Iterable[Callable[..., Any]],
) -> list[tuple[str, set[str], str]]:
    state = _MockBlueprintState(bp)
    for fn in deferred_slice:
        fn(state)
    return state.app.rules


def _probe_blueprint_rules(bp: Blueprint) -> tuple[set[tuple[str, str]], set[str]]:
    probe = Flask('_ovu_ext_probe', static_folder=None)
    try:
        probe.register_blueprint(bp)
    except Exception as exc:
        raise ExtensionLoadError(f'Blueprint {bp.name!r} failed probe registration: {exc}') from exc
    rule_methods: set[tuple[str, str]] = set()
    endpoints: set[str] = set()
    for r in probe.url_map.iter_rules():
        if r.endpoint == 'static':
            continue
        endpoints.add(r.endpoint)
        for m in _norm_methods(r.methods):
            rule_methods.add((r.rule, m))
    return rule_methods, endpoints


def _existing_app_rules(app: Flask) -> tuple[set[tuple[str, str]], set[str], set[str]]:
    rule_methods: set[tuple[str, str]] = set()
    endpoints: set[str] = set()
    paths: set[str] = set()
    for r in app.url_map.iter_rules():
        if r.endpoint == 'static':
            continue
        endpoints.add(r.endpoint)
        paths.add(r.rule)
        for m in _norm_methods(r.methods):
            rule_methods.add((r.rule, m))
    return rule_methods, endpoints, paths


def _build_static_blueprint(mount: StaticDirMount, idx: int) -> Blueprint:
    bp_name = f'ovu_ext_static_{mount.extension}_{idx}'
    bp = Blueprint(bp_name, __name__)
    root_real = mount.root_dir.resolve(strict=True)

    @bp.get(f'{mount.url_prefix}/<path:rel>')
    def _serve_ext_static(rel: str):
        if _CONTROL_CHARS_RE.search(rel) or '\\' in rel:
            return jsonify({'error': 'Forbidden', 'code': 'forbidden'}), 403
        parts = [p for p in rel.split('/') if p != '']
        if not parts:
            return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
        for seg in parts:
            if seg in ('.', '..') or not _SEGMENT_RE.match(seg):
                return jsonify({'error': 'Forbidden', 'code': 'forbidden'}), 403
        cur = root_real
        for seg in parts:
            cur = cur / seg
            if cur.is_symlink():
                return jsonify({'error': 'Forbidden', 'code': 'forbidden'}), 403
        try:
            resolved = cur.resolve(strict=True)
        except OSError:
            return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
        if not resolved.is_relative_to(root_real):
            return jsonify({'error': 'Forbidden', 'code': 'forbidden'}), 403
        if not resolved.is_file():
            return jsonify({'error': 'Not found', 'code': 'not_found'}), 404
        mime = mimetypes.guess_type(resolved.name)[0] or 'application/octet-stream'
        resp = Response(resolved.read_bytes(), mimetype=mime)
        resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        resp.headers['X-Content-Type-Options'] = 'nosniff'
        return resp

    return bp


def _build_redirect_blueprint(ext_name: str, rules: list[LegacyRedirectRule]) -> Blueprint:
    bp = Blueprint(f'ovu_ext_redirects_{ext_name}', __name__)

    for idx, rule in enumerate(rules):
        def _make_view(r: LegacyRedirectRule):
            def _ext_legacy_redirect():
                dest, status = r.resolve(request.args)
                return redirect(dest, code=status)
            return _ext_legacy_redirect

        bp.add_url_rule(
            rule.from_path,
            endpoint=f'redirect_{idx}',
            view_func=_make_view(rule),
            methods=['GET'],
        )
    return bp


# ---------------------------------------------------------------------------
# Public wiring APIs
# ---------------------------------------------------------------------------

def register_biz_registrars_on_blueprint(
    biz_bp: Blueprint,
    api: str,
    pack_ctx: Any,
    *,
    ext_dir: str | Path | Iterable[str | Path] | None = None,
) -> list[str]:
    """Invoke extension biz_registrars on biz_bp before it is registered on app.

    Strict no-op (returns []) when OVU_EXT_DIR is unset/empty.
    """
    dirs = parse_ext_dirs(ext_dir)
    if not dirs:
        return []

    manifests = [load_manifest(d) for d in dirs]
    seen_names: set[str] = set()
    for m in manifests:
        if m.name in seen_names:
            raise ExtensionLoadError(f'Duplicate extension name: {m.name!r}')
        seen_names.add(m.name)

    existing_rules = _collect_deferred_bp_rules(biz_bp, biz_bp.deferred_functions)
    existing_rm: set[tuple[str, str]] = {
        (r, meth) for r, meths, _ in existing_rules for meth in meths
    }
    existing_eps: set[str] = {ep for _, _, ep in existing_rules if ep}

    registered_specs: list[str] = []
    for m in manifests:
        if not m.biz_registrars:
            continue
        _ensure_sys_paths(m)
        for spec in m.biz_registrars:
            fn = _import_target(spec, f'{m.name}.biz_registrars')
            if not callable(fn):
                raise ExtensionLoadError(f'{m.name}: biz_registrar {spec!r} is not callable')
            before_len = len(biz_bp.deferred_functions)
            try:
                fn(biz_bp, api, pack_ctx)
            except ExtensionLoadError:
                del biz_bp.deferred_functions[before_len:]
                raise
            except Exception as exc:
                del biz_bp.deferred_functions[before_len:]
                raise ExtensionLoadError(
                    f'{m.name}: biz_registrar {spec!r} raised {type(exc).__name__}: {exc}'
                ) from exc
            added = _collect_deferred_bp_rules(biz_bp, biz_bp.deferred_functions[before_len:])
            for rule, meths, ep in added:
                if ep and ep in existing_eps:
                    del biz_bp.deferred_functions[before_len:]
                    raise ExtensionLoadError(
                        f'{m.name}: biz_registrar {spec!r} endpoint collision on {ep!r}'
                    )
                for meth in meths:
                    if (rule, meth) in existing_rm:
                        del biz_bp.deferred_functions[before_len:]
                        raise ExtensionLoadError(
                            f'{m.name}: biz_registrar {spec!r} route collision on {meth} {rule}'
                        )
            ns_set: set[str] = set()
            for rule, meths, ep in added:
                if ep:
                    existing_eps.add(ep)
                for meth in meths:
                    existing_rm.add((rule, meth))
                ns = _extract_biz_namespace(rule, api)
                if ns:
                    ns_set.add(ns)
            _bound_biz_registrars[(str(m.root_dir), spec)] = biz_bp.name
            _bound_biz_namespaces[(str(m.root_dir), spec)] = frozenset(ns_set)
            registered_specs.append(f'{m.name}:{spec}')

    return registered_specs


def load_extensions(
    app: Flask,
    *,
    ext_dir: str | Path | Iterable[str | Path] | None = None,
) -> list[ExtensionManifest]:
    """Validate and load extensions from OVU_EXT_DIR into ``app``.

    Strict no-op when OVU_EXT_DIR is unset/empty (returns [], adds 0 routes).
    """
    dirs = parse_ext_dirs(ext_dir)
    if not dirs:
        app.extensions[APP_EXTENSION_KEY] = EMPTY_REGISTRY
        return []

    manifests: list[ExtensionManifest] = []
    seen_names: set[str] = set()
    seen_view_ids: set[str] = set()
    seen_sgp: set[str] = set()
    seen_static_prefixes: set[str] = set()
    seen_redirects: dict[str, LegacyRedirectRule] = {}

    for d in dirs:
        m = load_manifest(d)
        if m.name in seen_names:
            raise ExtensionLoadError(f'Duplicate extension name: {m.name!r}')
        seen_names.add(m.name)
        for v in m.hub_views:
            if v.id in seen_view_ids:
                raise ExtensionLoadError(f'Duplicate hub view id across extensions: {v.id!r}')
            seen_view_ids.add(v.id)
        for bare, _ in m.self_gated_prefixes:
            if bare in seen_sgp:
                raise ExtensionLoadError(f'Duplicate self_gated_prefix across extensions: {bare!r}')
            seen_sgp.add(bare)
        for sm in m.static_dirs:
            if sm.url_prefix in seen_static_prefixes:
                raise ExtensionLoadError(f'Duplicate static_dirs url_prefix: {sm.url_prefix!r}')
            seen_static_prefixes.add(sm.url_prefix)
        for lr in m.legacy_redirects:
            if lr.from_path in seen_redirects:
                raise ExtensionLoadError(f'Duplicate legacy_redirects from_path: {lr.from_path!r}')
            seen_redirects[lr.from_path] = lr
        manifests.append(m)

    existing_rm, existing_eps, existing_paths = _existing_app_rules(app)
    existing_bps = set(app.blueprints.keys())

    # Check self_gated_prefixes against already-registered built-in routes BEFORE
    # registering this extension's own blueprints (prevents self-gating built-in routes).
    for m in manifests:
        for bare, slash in m.self_gated_prefixes:
            for ep_path in existing_paths:
                if ep_path == bare or ep_path.startswith(slash):
                    raise ExtensionLoadError(
                        f'{m.name}: self_gated_prefix {bare!r} collides with existing route {ep_path!r}'
                    )

    # Check non-/pages/ legacy_redirects against existing routes.
    for m in manifests:
        for lr in m.legacy_redirects:
            if not lr.from_path.startswith('/pages/'):
                if (lr.from_path, 'GET') in existing_rm:
                    raise ExtensionLoadError(
                        f'{m.name}: legacy_redirect {lr.from_path!r} collides with existing route'
                    )

    # Check static_dirs prefixes against existing routes.
    for m in manifests:
        for sm in m.static_dirs:
            slash = sm.url_prefix + '/'
            for ep_path in existing_paths:
                if ep_path == sm.url_prefix or ep_path.startswith(slash):
                    raise ExtensionLoadError(
                        f'{m.name}: static_dirs url_prefix {sm.url_prefix!r} collides with existing route {ep_path!r}'
                    )

    # Stage all blueprints & dynamic biz registrars BEFORE mutating app.
    staged_bps: list[Blueprint] = []
    staged_dynamic_biz: list[tuple[str, list[Callable[..., Any]]]] = []
    added_sys_paths: list[str] = []

    planned_bps = set(existing_bps)
    planned_rm = set(existing_rm)
    planned_eps = set(existing_eps)

    for m in manifests:
        added_sys_paths.extend(_ensure_sys_paths(m))

        # 1. Blueprints
        for spec in m.blueprints:
            obj = _import_target(spec, f'{m.name}.blueprints')
            if isinstance(obj, Blueprint):
                bp = obj
            elif callable(obj):
                bp = obj()
                if not isinstance(bp, Blueprint):
                    raise ExtensionLoadError(
                        f'{m.name}: blueprint factory {spec!r} did not return a Flask Blueprint'
                    )
            else:
                raise ExtensionLoadError(
                    f'{m.name}: blueprint target {spec!r} is not a Flask Blueprint'
                )
            if bp.name in planned_bps:
                raise ExtensionLoadError(
                    f'{m.name}: blueprint name {bp.name!r} collides with an existing blueprint'
                )
            bp_rm, bp_eps = _probe_blueprint_rules(bp)
            ep_clash = bp_eps & planned_eps
            if ep_clash:
                raise ExtensionLoadError(
                    f'{m.name}: blueprint {bp.name!r} endpoint collision: {sorted(ep_clash)}'
                )
            rm_clash = bp_rm & planned_rm
            if rm_clash:
                raise ExtensionLoadError(
                    f'{m.name}: blueprint {bp.name!r} route collision: {sorted(rm_clash)}'
                )
            planned_bps.add(bp.name)
            planned_eps.update(bp_eps)
            planned_rm.update(bp_rm)
            staged_bps.append(bp)

        # 2. Static dirs
        for idx, sm in enumerate(m.static_dirs):
            sbp = _build_static_blueprint(sm, idx)
            if sbp.name in planned_bps:
                raise ExtensionLoadError(f'{m.name}: static blueprint collision {sbp.name!r}')
            s_rm, s_eps = _probe_blueprint_rules(sbp)
            if s_rm & planned_rm:
                raise ExtensionLoadError(
                    f'{m.name}: static_dirs {sm.url_prefix!r} route collision: {sorted(s_rm & planned_rm)}'
                )
            planned_bps.add(sbp.name)
            planned_eps.update(s_eps)
            planned_rm.update(s_rm)
            staged_bps.append(sbp)

        # 3. Non-/pages/ legacy redirects
        non_page_redirects = [lr for lr in m.legacy_redirects if not lr.from_path.startswith('/pages/')]
        if non_page_redirects:
            rbp = _build_redirect_blueprint(m.name, non_page_redirects)
            r_rm, r_eps = _probe_blueprint_rules(rbp)
            if r_rm & planned_rm:
                raise ExtensionLoadError(
                    f'{m.name}: legacy_redirects route collision: {sorted(r_rm & planned_rm)}'
                )
            planned_bps.add(rbp.name)
            planned_eps.update(r_eps)
            planned_rm.update(r_rm)
            staged_bps.append(rbp)

        # 4. Dynamic biz_registrars (when not already bound onto biz_bp at import time)
        unbound_regs: list[Callable[..., Any]] = []
        for spec in m.biz_registrars:
            bound_bp_name = _bound_biz_registrars.get((str(m.root_dir), spec))
            if bound_bp_name and bound_bp_name in app.blueprints:
                continue
            fn = _import_target(spec, f'{m.name}.biz_registrars')
            if not callable(fn):
                raise ExtensionLoadError(f'{m.name}: biz_registrar {spec!r} is not callable')
            unbound_regs.append(fn)
        if unbound_regs:
            if _biz_registrar_hook is None:
                raise ExtensionLoadError(
                    f'{m.name}: biz_registrars declared but biz registrar hook is not initialized'
                )
            staged_dynamic_biz.append((m.name, unbound_regs))

    # Build Hub asset allowlist per extension (plus admin-only asset guards)
    hub_asset_roots: dict[str, tuple[Path, frozenset[Path], tuple[Path, ...]]] = {}
    hub_admin_only_assets: dict[str, tuple[frozenset[Path], tuple[Path, ...]]] = {}
    for m in manifests:
        explicit_files: set[Path] = set()
        allowed_subdirs: list[Path] = []
        public_files: set[Path] = set()
        admin_files: set[Path] = set()
        public_subdirs: set[Path] = set()
        admin_subdirs: set[Path] = set()
        if m.hub_assets_dir is not None:
            allowed_subdirs.append(m.hub_assets_dir)
            public_subdirs.add(m.hub_assets_dir)
        for v in m.hub_views:
            explicit_files.add(v.module_path)
            if v.admin_only:
                admin_files.add(v.module_path)
            else:
                public_files.add(v.module_path)
            if v.module_path.parent != m.root_dir:
                if v.module_path.parent not in allowed_subdirs:
                    allowed_subdirs.append(v.module_path.parent)
                if v.admin_only:
                    admin_subdirs.add(v.module_path.parent)
                else:
                    public_subdirs.add(v.module_path.parent)
            if v.css_path is not None:
                explicit_files.add(v.css_path)
                if v.admin_only:
                    admin_files.add(v.css_path)
                else:
                    public_files.add(v.css_path)
                if v.css_path.parent != m.root_dir:
                    if v.css_path.parent not in allowed_subdirs:
                        allowed_subdirs.append(v.css_path.parent)
                    if v.admin_only:
                        admin_subdirs.add(v.css_path.parent)
                    else:
                        public_subdirs.add(v.css_path.parent)
        if explicit_files or allowed_subdirs:
            hub_asset_roots[m.name] = (m.root_dir, frozenset(explicit_files), tuple(allowed_subdirs))
        excl_admin_files = frozenset(admin_files - public_files)
        excl_admin_subdirs = tuple(
            sub for sub in sorted(admin_subdirs)
            if sub not in public_subdirs and not any(sub.is_relative_to(ps) for ps in public_subdirs)
        )
        if excl_admin_files or excl_admin_subdirs:
            hub_admin_only_assets[m.name] = (excl_admin_files, excl_admin_subdirs)

    # Validate dynamic biz registrars for route collisions before registering on app
    ext_biz_namespaces: set[str] = set()
    for m in manifests:
        for spec in m.biz_registrars:
            ext_biz_namespaces.update(_bound_biz_namespaces.get((str(m.root_dir), spec), ()))

    for ext_name, reg_fns in staged_dynamic_biz:
        probe_app = Flask('_ovu_ext_biz_probe', static_folder=None)
        _biz_registrar_hook(probe_app, ext_name, reg_fns)
        b_rm, b_eps, _ = _existing_app_rules(probe_app)
        if b_rm & planned_rm:
            raise ExtensionLoadError(
                f'{ext_name}: biz_registrars route collision: {sorted(b_rm & planned_rm)}'
            )
        if b_eps & planned_eps:
            raise ExtensionLoadError(
                f'{ext_name}: biz_registrars endpoint collision: {sorted(b_eps & planned_eps)}'
            )
        planned_rm.update(b_rm)
        planned_eps.update(b_eps)
        for rule, _meth in b_rm:
            ns = _extract_biz_namespace(rule)
            if ns:
                ext_biz_namespaces.add(ns)

    # All validation passed — register onto app atomically.
    for bp in staged_bps:
        app.register_blueprint(bp)
    for ext_name, reg_fns in staged_dynamic_biz:
        assert _biz_registrar_hook is not None
        _biz_registrar_hook(app, ext_name, reg_fns)

    all_views = sorted(
        (v for m in manifests for v in m.hub_views),
        key=lambda v: (v.order, v.extension, v.id),
    )
    registry = ExtensionRegistry(
        extensions=tuple(manifests),
        self_gated_prefixes=tuple(p for m in manifests for p in m.self_gated_prefixes),
        body_limits=tuple(r for m in manifests for r in m.body_limits),
        hub_views=tuple(all_views),
        hub_asset_roots=hub_asset_roots,
        hub_admin_only_assets=hub_admin_only_assets,
        legacy_redirects=dict(seen_redirects),
        biz_namespaces=frozenset(ext_biz_namespaces),
        added_sys_paths=tuple(added_sys_paths),
    )
    app.extensions[APP_EXTENSION_KEY] = registry
    logger.info(
        'Loaded %d extension(s) from OVU_EXT_DIR: %s',
        len(manifests),
        ', '.join(f'{m.name}@{m.version}' for m in manifests),
    )
    return manifests


# ---------------------------------------------------------------------------
# Request-time lookup helpers (no-op fast path when no extensions loaded)
# ---------------------------------------------------------------------------

def is_self_gated_path(path: str, app: Flask | None = None) -> bool:
    """Return True if ``path`` falls under a loaded extension's self_gated_prefixes."""
    prefixes = get_registry(app).self_gated_prefixes
    if not prefixes:
        return False
    for bare, slash in prefixes:
        if path == bare or path.startswith(slash):
            return True
    return False


def is_ext_biz_namespace(seg: str, app: Flask | None = None) -> bool:
    """Return True if ``seg`` is a normalized /api/biz/v1/<seg> namespace registered by a loaded extension."""
    if not seg:
        return False
    return seg in get_registry(app).biz_namespaces


def match_body_limit(method: str, path: str, app: Flask | None = None) -> BodyLimitRule | None:
    """Return the first matching BodyLimitRule for ``(method, path)``, or None."""
    rules = get_registry(app).body_limits
    if not rules:
        return None
    for rule in rules:
        if rule.matches(method, path):
            return rule
    return None


def match_legacy_redirect(path: str, args: Any = None, app: Flask | None = None) -> tuple[str, int] | None:
    """Return ``(destination_url, status_code)`` if ``path`` matches an extension redirect."""
    redirects = get_registry(app).legacy_redirects
    if not redirects:
        return None
    rule = redirects.get(path)
    if rule is None:
        return None
    return rule.resolve(args)


def get_hub_ext_manifest(app: Flask | None = None, *, is_admin: bool = False) -> dict[str, Any]:
    """Build the JSON payload served at GET /hub/ext/manifest.json.

    Server-side fail-closed admin filter: views marked ``admin_only: true`` are
    omitted unless ``is_admin`` is explicitly True, and the top-level ``"admin"``
    flag reports the resolved admin status to the Hub shell.
    """
    reg = get_registry(app)
    admin_flag = bool(is_admin)
    return {
        'schema': HUB_MANIFEST_SCHEMA,
        'admin': admin_flag,
        'extensions': [
            {
                'name': m.name,
                'version': m.version,
                **({'min_public_commit': m.min_public_commit} if m.min_public_commit else {}),
            }
            for m in reg.extensions
        ],
        'views': [
            v.to_manifest_dict()
            for v in reg.hub_views
            if admin_flag or not v.admin_only
        ],
    }


def resolve_hub_ext_asset(
    ext_name: str,
    rel_path: str,
    app: Flask | None = None,
    *,
    is_admin: bool = False,
) -> tuple[str, Path | None, str | None]:
    """Resolve a hub extension asset safely beneath the extension's hub asset roots.

    Returns ``(status, path, mimetype)`` where status is ``'ok'``, ``'forbidden'``,
    or ``'not_found'``. Assets belonging exclusively to ``admin_only`` views are
    refused (``'forbidden'``) when ``is_admin`` is False.
    """
    if not _SLUG_RE.match(ext_name):
        return 'not_found', None, None
    reg = get_registry(app)
    entry = reg.hub_asset_roots.get(ext_name)
    if entry is None:
        return 'not_found', None, None
    ext_root, explicit_files, allowed_subdirs = entry

    if not rel_path or _CONTROL_CHARS_RE.search(rel_path) or '\\' in rel_path or rel_path.startswith('/'):
        return 'forbidden', None, None
    parts = [p for p in rel_path.split('/') if p != '']
    if not parts:
        return 'not_found', None, None
    for seg in parts:
        if seg in ('.', '..') or not _SEGMENT_RE.match(seg):
            return 'forbidden', None, None

    cur = ext_root
    for seg in parts:
        cur = cur / seg
        if cur.is_symlink():
            return 'forbidden', None, None
    try:
        resolved = cur.resolve(strict=True)
    except OSError:
        return 'not_found', None, None
    if not resolved.is_relative_to(ext_root) or not resolved.is_file():
        return 'forbidden', None, None

    mime = _HUB_ASSET_TYPES.get(resolved.suffix.lower())
    if mime is None:
        return 'forbidden', None, None

    allowed = (
        resolved in explicit_files
        or any(resolved.is_relative_to(sub) for sub in allowed_subdirs)
    )
    if not allowed:
        return 'forbidden', None, None

    if not is_admin:
        admin_guard = reg.hub_admin_only_assets.get(ext_name)
        if admin_guard is not None:
            excl_admin_files, excl_admin_subdirs = admin_guard
            if resolved in excl_admin_files or any(
                resolved.is_relative_to(sub) for sub in excl_admin_subdirs
            ):
                return 'forbidden', None, None

    return 'ok', resolved, mime
