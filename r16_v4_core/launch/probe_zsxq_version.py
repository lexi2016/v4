"""Controlled identity check for the existing ZSXQ CLI without provider access."""
from __future__ import annotations

import argparse
from hashlib import file_digest, sha256
import json
import os
from pathlib import Path
import pwd
import subprocess
import sys
from tempfile import TemporaryDirectory

_SANDBOX = Path('/usr/bin/sandbox-exec')
_KNOWN_ZSXQ_VERSION_SHA = '86cd3cb3d3517f8b9ea43d3e5a4d241e69962f3a6f259b72c4c2e96fb774819d'
_PACKAGE_MEMBER = ('@zsxq', 'cli-darwin-arm64', 'bin', 'zsxq-cli')
_VERSION = 'zsxq-cli version 0.4.9'


def _sha(path: Path) -> str:
    with path.open('rb') as handle:
        return file_digest(handle, 'sha256').hexdigest()


def probe_version(executable: Path) -> dict:
    if (sys.platform != 'darwin' or not executable.is_absolute() or executable.resolve() != executable
            or executable.parts[-4:] != _PACKAGE_MEMBER or not executable.is_file()
            or not os.access(executable, os.X_OK) or _sha(executable) != _KNOWN_ZSXQ_VERSION_SHA):
        raise ValueError('ZSXQ_VERSION_EXECUTABLE_NOT_ADMITTED')
    with TemporaryDirectory(prefix='v4-zsxq-version-', dir='/private/tmp') as temp:
        private, command = json.dumps(temp), json.dumps(str(executable), ensure_ascii=False)
        home = json.dumps(pwd.getpwuid(os.getuid()).pw_dir, ensure_ascii=False)
        profile = (
            '(version 1)(allow default)(deny network*)(deny process-exec)(deny file-write*)'
            f'(deny file-read* (subpath {home}) (subpath "/Library/Keychains"))'
            f'(allow process-exec (literal {command}))(allow file-read* (literal {command}))'
            f'(allow file-write* (subpath {private}))'
        )
        env = {'HOME': temp, 'TMPDIR': temp, 'PATH': '/usr/bin:/bin'}
        result = subprocess.run([str(_SANDBOX), '-p', profile, str(executable), '--version'],
                                env=env, cwd=temp, capture_output=True, text=True, timeout=5, check=False)
        if result.returncode != 0 or result.stdout.strip() != _VERSION:
            raise ValueError('ZSXQ_VERSION_PROBE_BLOCKED')
        if _sha(executable) != _KNOWN_ZSXQ_VERSION_SHA:
            raise ValueError('ZSXQ_VERSION_EXECUTABLE_CHANGED')
    return {
        'schema': 'v4.zsxq_version_boundary_observation.v1',
        'scope': 'CONTROLLED_GENUINE_VERSION_ONLY', 'version': _VERSION,
        'argv': ['--version'], 'exit_status': result.returncode,
        'executable_sha256': _KNOWN_ZSXQ_VERSION_SHA, 'sandbox_sha256': _sha(_SANDBOX),
        'profile_sha256': sha256(profile.encode()).hexdigest(), 'environment_keys': sorted(env),
        'possible_executable_roles': ['MACOS_SEATBELT', 'ZSXQ_VERSION_CLI'],
        'observed_version_completions': 1, 'os_policy': {'network': 'DENY', 'other_process_exec': 'DENY',
                                              'user_home_file_access': 'DENY_EXCEPT_EXACT_CLI'},
        'source_config_admitted': False, 'provider_fetch': 'NOT_RUN', 'admitted_futu_history_adapters': 0,
        'process_internal_method_counts': {'status': 'UNKNOWN', 'network_attempts': None,
                                           'process_attempts': None, 'futu_history_calls': None},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('executable', type=Path)
    print(json.dumps(probe_version(parser.parse_args().executable), sort_keys=True))


if __name__ == '__main__':
    main()
