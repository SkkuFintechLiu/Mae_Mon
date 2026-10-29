"""Executable, offline source/contract probe. Never imports or activates a plugin."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re

REVIEWED_COMMIT = '5ae28f209c0253461131613fc1b2ea27920bec67'
SOURCE_BASE = f'https://github.com/titanwings/dsh-automation/blob/{REVIEWED_COMMIT}/'
# Actual Host Service inspection, 2026-10-25; not a promise about another runtime.
OBSERVED_CONTRACTS = {
    'runtime_version': '0.2.1-rc.2',
    'provenance': 'cordis_inspect_query host Service connection/webServer/workingDirectory',
    'connection': 'handle(channel: string, handler: ConnectionRpcHandler): () => Promise<void>; ConnectionRpcHandler = (endpoint: string, payload: unknown, signal: AbortSignal, peer: PeerScope) => Promise<ConnectionRpcHandlerResult>',
    'webServer': {'access': {'hardDependency': {'inject': ['webServer'], 'expression': 'ctx.webServer'}, 'optional': {'expression': 'ctx.get("webServer")', 'requiresUndefinedCheck': True}}},
    'workingDirectory': 'get(session: Session): string; ensure(agent: Agent, signal?: AbortSignal): Promise<string>; set(agent: Agent, path: string, signal?: AbortSignal): Promise<string>',
}
_FILES = ('package.json', 'src/index.ts', 'src/rpc.ts', 'src/executor.ts', 'src/service.ts', 'src/tools.ts')
_COVERAGE = {
    'rpc': ('src/rpc.ts', ('connection.rpc.handle', 'authority', 'peer')),
    'webServer_inject': ('src/index.ts', ('inject', 'webServer', 'connection')),
    'lifecycle': ('src/index.ts', ('ctx.effect', 'agent/created', 'agent/disposed', 'service.dispose', 'loader.await')),
    'tool': ('src/tools.ts', ('tools.register', 'parameters', 'execute')),
    'session_workspace': ('src/service.ts', ('resolveScope', 'session.header.cwd', 'workspaceRegistry.resolveByPath')),
    'permissions': ('src/executor.ts', ('setSandboxMode', 'setApprovalPolicy', 'tools.guard', 'run_in_background')),
    'log_stop': ('src/executor.ts', ('sessions.flush', 'turn/end', 'clearTimeout', 'removeCancellationListener', 'dispose')),
}


def probe_compatibility(source_root, *, contracts: dict | None = None) -> dict:
    """Read bounded local reviewed files and return evidence, blockers and unknowns.

    contracts may be actual saved Inspect results keyed by Service. The bundled
    snapshot is explicitly versioned; token observations never count as runtime passes.
    """
    root = Path(source_root).resolve(strict=True)
    contracts = OBSERVED_CONTRACTS if contracts is None else contracts
    sources, evidence, errors = {}, [], []
    for relative in _FILES:
        path = root / relative
        if not path.exists():
            errors.append({'path': relative, 'error': 'missing_source'})
            continue
        try:
            if any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root)):
                raise ValueError('symlink source refused')
            path.resolve(strict=True).relative_to(root)
            if path.stat().st_size > 2_000_000:
                raise ValueError('source exceeds 2MB limit')
            content = path.read_bytes()
            sources[relative] = content.decode('utf-8')
            evidence.append({'path': relative, 'sha256': hashlib.sha256(content).hexdigest(),
                             'reference_url': SOURCE_BASE + relative,
                             'provenance': 'local_input_not_authenticated_as_commit'})
        except (OSError, ValueError, UnicodeError) as exc:
            errors.append({'path': relative, 'error': str(exc)})
    try:
        version = json.loads(sources.get('package.json', '{}')).get('version')
    except (ValueError, AttributeError):
        version = None
        errors.append({'path': 'package.json', 'error': 'invalid_package_json'})
    checks = []
    for category, (relative, tokens) in _COVERAGE.items():
        source = sources.get(relative, '')
        checks.append({'category': category, 'status': 'unverified', 'method': 'local_static_token_observation',
                       'source': relative, 'observed': [token for token in tokens if token in source],
                       'missing': [token for token in tokens if token not in source],
                       'reason': 'source presence is not execution or behavioral validation'})
    rpc_contract = json.dumps(contracts.get('connection', ''), ensure_ascii=False)
    rpc = sources.get('src/rpc.ts', '')
    # shortcut: legacy call spelling only; use a TypeScript parser if reviewing rewritten adapters.
    legacy = bool(re.search(r'\},\s*\{\s*authority\s*:\s*[\"\']loopback[\"\']\s*\}\s*\)', rpc))
    if legacy and 'handle(channel: string, handler: ConnectionRpcHandler)' in rpc_contract:
        checks[0].update(status='incompatible', reason='legacy third authority argument is absent from inspected two-argument RPC contract; peer is handler argument four')
    index = sources.get('src/index.ts', '')
    inject = re.search(r'export\s+const\s+inject\s*=\s*\[([^\]]*)\]', index, re.DOTALL)
    injected = re.findall(r'[\"\']([^\"\']+)[\"\']', inject.group(1)) if inject else []
    checks[1]['declared_inject'] = injected
    if inject and 'webServer' not in injected and 'webServer' in contracts:
        checks[1]['reason'] = 'webServer not declared; historical 0.1.7 activation failed without inject; indirect dependency behavior not executed'
        if re.search(r'ctx\.webServer\b', index):
            checks[1].update(status='incompatible', reason='direct ctx.webServer access without declared inject')
    blockers = [c['category'] for c in checks if c['status'] == 'incompatible']
    return {'probe': 'offline_source_contract', 'plugin_version_claim': version,
            'reference_commit': REVIEWED_COMMIT, 'commit_identity_verified': False,
            'runtime_version': contracts.get('runtime_version'), 'contracts': contracts,
            'contract_sha256': hashlib.sha256(json.dumps(contracts, sort_keys=True).encode()).hexdigest(),
            'sources': evidence, 'errors': errors, 'checks': checks, 'blockers': blockers,
            'status': 'incompatible' if blockers else 'unverified',
            'runtime_execution': 'not_performed', 'end_to_end': 'unverified',
            'historical_observation': {'version': '0.1.7', 'runtime': '0.2.1-rc.2',
                'activation': 'failed', 'error': 'cannot get property "webServer" without inject',
                'removed_after_failure': True, 'provenance': 'prior local integration record; not a new activation test'}}


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('source_root', help='local reviewed source directory; no code is executed')
    parser.add_argument('--contracts', help='JSON file of actual Inspect results keyed by Service')
    args = parser.parse_args()
    observed = json.loads(Path(args.contracts).read_text()) if args.contracts else None
    print(json.dumps(probe_compatibility(args.source_root, contracts=observed), ensure_ascii=False))
