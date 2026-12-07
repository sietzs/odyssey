"""Run the existing backend remotely over an authenticated OpenSSH tunnel."""
from __future__ import annotations

import asyncio
import base64
import io
import hashlib
import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import tomllib
import zipfile
import uuid
from pathlib import Path

import httpx

from .config import APP_DIR, Settings


BOOTSTRAP = r'''
import base64, io, json, os, socket, subprocess, sys, zipfile
from pathlib import Path
if sys.version_info < (3, 12):
    raise SystemExit("Remote Python 3.12 or later is required.")
payload = json.load(sys.stdin)
with socket.socket() as probe:
    probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    probe.bind(('127.0.0.1', payload['remote_port']))
base = Path.home() / '.local/share/odyssey-ssh'
base.mkdir(parents=True, exist_ok=True, mode=0o700)
os.chmod(base, 0o700)
with zipfile.ZipFile(io.BytesIO(base64.b64decode(payload['archive']))) as archive:
    for name in archive.namelist():
        if not name.startswith('app/') or '..' in Path(name).parts:
            raise SystemExit('Invalid deployment archive.')
    archive.extractall(base)
venv = base / '.venv'
if not (venv / 'bin/python').exists():
    subprocess.run([sys.executable, '-m', 'venv', str(venv)], check=True)
subprocess.run([str(venv / 'bin/python'), '-m', 'pip', 'install', *payload['dependencies']], check=True)
config = payload['environment']
config.update(AGENT_HOST='127.0.0.1', AGENT_PORT=str(payload['remote_port']),
    AGENT_ALLOWED_ROOT=str(Path.home()), AGENT_DATA_DIR=str(base / 'data'),
    AGENT_ALLOWED_HOSTS='backend', AGENT_FRONTEND_URL='http://127.0.0.1:6869/',
    AGENT_SESSION_COOKIE='odyssey_remote_session', AGENT_SSH_REMOTE_DISABLED='1',
    AGENT_REMOTE_WORKSPACE='1')
env_file = base / '.env'
fd = os.open(env_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, 'w', encoding='utf-8') as stream:
    for key, value in config.items():
        if any(c in str(value) for c in '\r\n\0'):
            raise SystemExit('Invalid environment setting.')
        stream.write(key + '=' + str(value) + '\n')
os.chmod(env_file, 0o600)
print('Remote backend prepared.')
'''

# Keep remote execution tied to the SSH connection, including a network loss.
RUNNER = r'''
import os, signal, subprocess, sys, threading
from pathlib import Path
base = Path.home() / '.local/share/odyssey-ssh'
environment = os.environ.copy()
environment['AGENT_ENV_FILE'] = str(base / '.env')
for line in (base / '.env').read_text(encoding='utf-8').splitlines():
    if line and not line.startswith('#') and '=' in line:
        key, value = line.split('=', 1)
        environment[key] = value
process = subprocess.Popen([str(base / '.venv/bin/python'), '-m', 'app.run'],
    cwd=base, env=environment, start_new_session=True)
def stop():
    sys.stdin.buffer.read()
    try:
        os.killpg(process.pid, signal.SIGTERM)
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
threading.Thread(target=stop, daemon=True).start()
raise SystemExit(process.wait())
'''


class SSHRemoteError(ValueError):
    pass


def parse_ssh_config(text: str, key_root: Path, previous: list[dict]) -> list[dict]:
    if not isinstance(text, str) or len(text.encode('utf-8')) > 65536 or '\0' in text:
        raise SSHRemoteError('SSH config must be UTF-8 text under 64 KiB.')
    blocks = [(['*'], {})]
    aliases = []
    names = {'hostname': 'host', 'user': 'user', 'port': 'port', 'identityfile': 'key_file'}
    for number, line in enumerate(text.splitlines(), 1):
        lexer = shlex.shlex(re.sub(r'^(\s*[A-Za-z]+)\s*=\s*', r'\1 ', line), posix=True)
        lexer.whitespace_split = True
        lexer.escape = ''  # Preserve Windows IdentityFile paths.
        try:
            parts = list(lexer)
        except ValueError as error:
            raise SSHRemoteError(f'Line {number}: invalid quoting.') from error
        if not parts:
            continue
        keyword = parts[0].lower()
        if keyword == 'host':
            if len(parts) < 2 or any(not re.fullmatch(r'[A-Za-z0-9*?._-]+', name) for name in parts[1:]):
                raise SSHRemoteError(f'Line {number}: invalid Host alias.')
            blocks.append((parts[1:], {}))
            aliases.extend(name for name in parts[1:] if '*' not in name and '?' not in name)
        elif keyword in names and len(parts) == 2:
            blocks[-1][1].setdefault(names[keyword], parts[1])
        elif keyword == 'identitiesonly' and len(parts) == 2 and parts[1].lower() == 'yes':
            continue  # The controller always enforces IdentitiesOnly=yes.
        else:
            raise SSHRemoteError(f'Line {number}: {parts[0]} is not supported. Use Host, HostName, User, Port and IdentityFile.')
    result = []
    for alias in dict.fromkeys(aliases):
        values = {}
        for patterns, options in blocks:
            if any(fnmatch.fnmatchcase(alias, pattern) for pattern in patterns):
                for key, value in options.items():
                    values.setdefault(key, value)
        old = next((item for item in previous if item.get('alias', item['id']) == alias), {})
        values.setdefault('host', alias)
        if 'port' in values:
            try:
                values['port'] = int(values['port'])
            except ValueError as error:
                raise SSHRemoteError(f'{alias}: invalid Port.') from error
        if values.get('key_file'):
            values['key_file'] = values['key_file'].replace('\\', '/').rsplit('/', 1)[-1]
        same_host = old.get('host') == values['host'] and old.get('port', 22) == values.get('port', 22)
        values.update(remote_port=old.get('remote_port', 7575), host_key=old.get('host_key', '') if same_host else '')
        connection = validate_connection(values, key_root, require_auth=False)
        connection.update(id=old.get('id', str(uuid.uuid5(uuid.NAMESPACE_URL, 'odyssey-ssh:' + alias))), alias=alias, label=old.get('label', alias))
        result.append(connection)
    return result


def format_ssh_config(connections: list[dict]) -> str:
    blocks = []
    for item in connections:
        alias = item.get('alias') or (item['label'] if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', item['label']) else item['id'])
        lines = [f'Host {alias}', f'    HostName {item["host"]}', f'    User {item["user"]}', f'    Port {item["port"]}']
        if item['key_file']:
            lines.append('    IdentityFile ' + json.dumps(item['key_file'], ensure_ascii=False))
        blocks.append('\n'.join(lines))
    return '\n\n'.join(blocks) + ('\n' if blocks else '')


def validate_connection(payload: dict, key_root: Path, *, require_auth: bool = True, require_workspace: bool = False) -> dict:
    host = payload.get('host', '')
    user = payload.get('user', '')
    workspace = payload.get('workspace', '')
    key = payload.get('key_file', '')
    password = payload.get('password', '')
    host_key = payload.get('host_key', '')
    port = payload.get('port', 22)
    remote_port = payload.get('remote_port', 7575)
    if not isinstance(host, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,252}', host):
        raise SSHRemoteError('SSH host must be a hostname or IPv4 address.')
    if not isinstance(user, str) or not re.fullmatch(r'[A-Za-z_][A-Za-z0-9_.-]{0,63}', user):
        raise SSHRemoteError('Invalid SSH username.')
    if not isinstance(workspace, str) or any(c in workspace for c in '\r\n\0') or (require_workspace and not workspace.startswith(('/', '~/'))):
        raise SSHRemoteError('Remote workspace must be an absolute Linux path or ~/path.')
    for value in (port, remote_port):
        if type(value) is not int or not 1 <= value <= 65535:
            raise SSHRemoteError('Ports must be integers between 1 and 65535.')
    if not isinstance(key, str) or (key and (Path(key).name != key or '/' in key or '\\' in key or key in {'.', '..'})):
        raise SSHRemoteError('key_file must be a filename inside the SSH key directory.')
    if key in {'known_hosts', 'askpass'}:
        raise SSHRemoteError('Select a private key file, not SSH metadata.')
    if key and not (key_root / key).is_file():
        raise SSHRemoteError('SSH key file was not found in the mounted SSH directory.')
    if key and not (key_root / key).resolve().is_relative_to(key_root.resolve()):
        raise SSHRemoteError('SSH key must stay inside the SSH key directory.')
    if not isinstance(password, str) or len(password) > 4096 or any(c in password for c in '\r\n\0'):
        raise SSHRemoteError('Invalid SSH password.')
    if require_auth and not key and not password:
        raise SSHRemoteError('Provide an SSH key filename or password.')
    if not isinstance(host_key, str) or (host_key and not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+', host_key)):
        raise SSHRemoteError('Invalid server host key.')
    if require_auth and not host_key and not (key_root / 'known_hosts').is_file():
        raise SSHRemoteError('known_hosts is missing. Verify and register the server host key using OpenSSH first.')
    return dict(host=host, user=user, port=port, remote_port=remote_port, workspace=workspace, key_file=key, host_key=host_key)


class SSHRemote:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.key_root = Path(os.environ.get('AGENT_SSH_KEY_DIR', str(Path.home() / '.ssh')))
        self.config_path = settings.data_dir / 'ssh-remote.json'
        self.text_config_path = settings.data_dir / 'ssh' / 'config'
        self.process: subprocess.Popen | None = None
        self.log = None
        self.credentials: tempfile.TemporaryDirectory | None = None
        self.password = ''
        self.active_id: str | None = None
        self.lock = asyncio.Lock()

    def profile(self) -> dict:
        saved = self.connections()
        return {'connection': next((item for item in saved if item['id'] == self.active_id), saved[0] if saved else {}),
                'connections': saved, 'active_id': self.active_id,
                'connected': self.process is not None and self.process.poll() is None,
                'available': bool(shutil.which('ssh')) and os.environ.get('AGENT_SSH_REMOTE_DISABLED') != '1',
                'remote': os.environ.get('AGENT_SSH_REMOTE_DISABLED') == '1', 'url': 'http://127.0.0.1:6869/'}

    def connections(self) -> list[dict]:
        previous = self.saved_connections()
        if self.text_config_path.exists():
            return parse_ssh_config(self.text_config_path.read_text(encoding='utf-8-sig'), self.key_root, previous)
        return previous

    def saved_connections(self) -> list[dict]:
        saved = json.loads(self.config_path.read_text(encoding='utf-8')) if self.config_path.exists() else {}
        return saved.get('connections', [{**saved, 'id': 'legacy', 'label': saved['host']}] if saved.get('host') else [])

    def write_connections(self, connections: list[dict]) -> None:
        for item in connections:
            item.setdefault('alias', item['label'] if re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,79}', item['label']) else item['id'])
        if len({item['alias'] for item in connections}) != len(connections):
            raise SSHRemoteError('SSH Host aliases must be unique.')
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.config_path.with_suffix('.tmp')
        temporary.write_text(json.dumps({'connections': connections}, ensure_ascii=False), encoding='utf-8')
        temporary.chmod(0o600)
        temporary.replace(self.config_path)
        self.write_config_text(format_ssh_config(connections))

    def write_config_text(self, text: str) -> None:
        self.text_config_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.text_config_path.with_suffix('.tmp')
        temporary.write_text(text, encoding='utf-8')
        temporary.chmod(0o600)
        temporary.replace(self.text_config_path)

    def config_text(self, mounted: bool = False) -> dict:
        path = self.key_root / 'config' if mounted else self.text_config_path
        if mounted and not path.is_file():
            raise SSHRemoteError('Mounted .ssh/config was not found. Open a config file from your PC instead.')
        text = path.read_text(encoding='utf-8-sig') if path.is_file() else format_ssh_config(self.connections())
        if len(text.encode('utf-8')) > 65536:
            raise SSHRemoteError('SSH config must be under 64 KiB.')
        return {'text': text, 'path': str(path)}

    def save_config_text(self, text: str) -> dict:
        if self.process is not None and self.process.poll() is None:
            raise SSHRemoteError('Disconnect before editing the SSH config file.')
        connections = parse_ssh_config(text, self.key_root, self.saved_connections())
        self.write_connections(connections)
        self.write_config_text(text)  # Preserve comments and formatting from the editor.
        return self.profile()

    def save_connection(self, payload: dict, connection_id: str | None = None) -> dict:
        if self.profile()['connected'] and self.active_id == connection_id:
            raise SSHRemoteError('Disconnect this server before editing it.')
        label = payload.get('label', payload.get('host', ''))
        if not isinstance(label, str) or not label.strip() or len(label) > 80 or any(c in label for c in '\r\n\0'):
            raise SSHRemoteError('Server name must contain 1 to 80 characters.')
        connection = validate_connection(payload, self.key_root, require_auth=False, require_workspace=False)
        saved = self.connections()
        if connection_id and not any(item['id'] == connection_id for item in saved):
            raise SSHRemoteError('SSH server was not found.')
        old = next((item for item in saved if item['id'] == connection_id), {})
        connection.update(id=connection_id or str(uuid.uuid4()), label=label.strip())
        if old.get('alias'):
            connection['alias'] = old['alias']
        self.write_connections([item for item in saved if item['id'] != connection['id']] + [connection])
        return connection

    def delete_connection(self, connection_id: str) -> dict:
        if self.profile()['connected'] and self.active_id == connection_id:
            raise SSHRemoteError('Disconnect this server before deleting it.')
        saved = self.connections()
        remaining = [item for item in saved if item['id'] != connection_id]
        if len(remaining) == len(saved):
            raise SSHRemoteError('SSH server was not found.')
        self.write_connections(remaining)
        return self.profile()

    def argv(self, connection: dict) -> list[str]:
        credentials = Path(self.credentials.name) if self.credentials else self.key_root
        argv = ['ssh', '-F', os.devnull, '-T', '-o', f'BatchMode={"no" if self.password else "yes"}',
                '-o', 'NumberOfPasswordPrompts=1', '-o', 'StrictHostKeyChecking=yes',
                '-o', 'ExitOnForwardFailure=yes', '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=15',
                '-o', 'ServerAliveCountMax=2', '-o', f'UserKnownHostsFile={credentials / "known_hosts"}',
                '-o', 'IdentitiesOnly=yes',
                '-p', str(connection['port']), '-l', connection['user'], connection['host']]
        if connection['key_file']:
            argv[1:1] = ['-i', str(credentials / connection['key_file'])]
        return argv

    def credential_files(self, connection: dict, password: str) -> None:
        self.credentials = tempfile.TemporaryDirectory(prefix='odyssey-ssh-')
        root = Path(self.credentials.name)
        self.password = password
        if connection['key_file']:
            key = root / connection['key_file']
            key.write_bytes((self.key_root / connection['key_file']).read_bytes())
            key.chmod(0o600)
        known = root / 'known_hosts'
        if connection['host_key']:
            host = connection['host'] if connection['port'] == 22 else f"[{connection['host']}]:{connection['port']}"
            known.write_text(f"{host} {connection['host_key']}\n", encoding='utf-8')
        else:
            known.write_bytes((self.key_root / 'known_hosts').read_bytes())
        known.chmod(0o600)
        if password:
            helper = root / 'askpass'
            # The password stays in process memory/environment, never in the helper or settings file.
            helper.write_text(f'#!{sys.executable}\nimport os\nprint(os.environ["ODYSSEY_SSH_PASSWORD"])\n', encoding='utf-8')
            helper.chmod(0o700)

    def environment(self) -> dict[str, str]:
        environment = os.environ.copy()
        if self.password:
            environment.update(SSH_ASKPASS=str(Path(self.credentials.name) / 'askpass'),
                               SSH_ASKPASS_REQUIRE='force', DISPLAY='odyssey', ODYSSEY_SSH_PASSWORD=self.password)
        return environment

    async def discover(self, payload: dict) -> dict:
        connection = validate_connection(payload, self.key_root, require_auth=False, require_workspace=False)
        process = await asyncio.create_subprocess_exec('ssh-keyscan', '-T', '5', '-p', str(connection['port']),
            '-t', 'ed25519', connection['host'], stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            output, _ = await asyncio.wait_for(process.communicate(), timeout=10)
        except BaseException:
            if process.returncode is None:
                process.kill()
            await process.wait()
            raise
        for line in output.decode('ascii', errors='replace').splitlines():
            fields = line.split()
            if len(fields) == 3 and fields[1] == 'ssh-ed25519':
                fingerprint = base64.b64encode(hashlib.sha256(base64.b64decode(fields[2])).digest()).decode().rstrip('=')
                return {'host_key': ' '.join(fields[1:]), 'fingerprint': 'SHA256:' + fingerprint}
        raise SSHRemoteError('SSH server did not return an Ed25519 host key.')

    async def test(self, payload: dict) -> dict:
        async with self.lock:
            if self.profile()['connected']:
                raise SSHRemoteError('Disconnect before testing a different connection.')
            connection = validate_connection(payload, self.key_root, require_workspace=False)
            try:
                self.credential_files(connection, payload.get('password', ''))
                process = await asyncio.create_subprocess_exec(*self.argv(connection), 'true',
                    env=self.environment(), stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.DEVNULL)
                try:
                    await asyncio.wait_for(process.wait(), timeout=20)
                except BaseException:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
                    raise
                if process.returncode:
                    raise SSHRemoteError('SSH authentication failed. Check the host key, user, password or key, and port.')
                return {'authenticated': True, 'message': 'SSH authentication succeeded; no files were changed.'}
            finally:
                self.clear_credentials()

    def clear_credentials(self) -> None:
        self.password = ''
        if self.credentials:
            self.credentials.cleanup()
            self.credentials = None

    def deployment(self, connection: dict) -> bytes:
        archive = io.BytesIO()
        with zipfile.ZipFile(archive, 'w', zipfile.ZIP_DEFLATED) as bundle:
            for path in (APP_DIR / 'app').rglob('*.py'):
                bundle.write(path, path.relative_to(APP_DIR).as_posix())
        dependencies = tomllib.loads((APP_DIR / 'pyproject.toml').read_text(encoding='utf-8'))['project']['dependencies']
        s = self.settings
        environment = {'AGENT_MODEL_PROVIDER': s.model_provider, 'AGENT_MODEL_BASE_URL': s.model_base_url,
                       'AGENT_MODEL_ID': s.model_id, 'AGENT_MODEL_CONTEXT_TOKENS': s.model_context_tokens or '',
                       'AGENT_FLASH_BASE_URL': s.flash_base_url, 'AGENT_FLASH_MODEL_ID': s.flash_model_id,
                       'VLLM_API_KEY': s.vllm_api_key, 'AGENT_OPENAI_API_KEY': s.openai_api_key,
                       'AGENT_ANTHROPIC_API_KEY': s.anthropic_api_key, 'AGENT_DEFAULT_TIMEZONE': s.default_timezone}
        return json.dumps({'archive': base64.b64encode(archive.getvalue()).decode('ascii'),
                           'dependencies': dependencies, 'environment': environment, **connection}).encode('utf-8')

    async def prepare(self, connection: dict) -> None:
        # Dependency installation logs never enter the browser or agent context.
        with tempfile.TemporaryFile() as output:
            try:
                process = await asyncio.create_subprocess_exec(*self.argv(connection), 'python3 -c ' + shlex.quote(BOOTSTRAP),
                    stdin=asyncio.subprocess.PIPE, stdout=output, stderr=output, env=self.environment())
                try:
                    await asyncio.wait_for(process.communicate(self.deployment(connection)), timeout=600)
                except BaseException:
                    if process.returncode is None:
                        process.kill()
                    await process.wait()
                    raise
            except TimeoutError as error:
                raise SSHRemoteError('SSH setup timed out. Check connectivity and remote package installation.') from error
            if process.returncode:
                raise SSHRemoteError('SSH setup failed. Check the key, known_hosts, Python 3.12+, venv/pip, and an unused remote port.')

    async def connect(self, payload: dict) -> dict:
        async with self.lock:
            if not self.profile()['available']:
                raise SSHRemoteError('SSH is not available in this backend.')
            if self.profile()['connected']:
                raise SSHRemoteError('Disconnect the existing SSH session first.')
            if self.process or self.credentials:
                await asyncio.to_thread(self.disconnect)
            connection = validate_connection(payload, self.key_root)
            if not shutil.which('ssh'):
                raise SSHRemoteError('OpenSSH client is not installed.')
            bind = '0.0.0.0' if os.environ.get('AGENT_CONTAINER') == '1' else '127.0.0.1'
            try:
                # Windows bind mounts can have loose modes; use a private temporary copy for OpenSSH.
                self.credential_files(connection, payload.get('password', ''))
                await self.prepare(connection)
                self.log = tempfile.TemporaryFile()
                argv = self.argv(connection)
                argv[1:1] = ['-L', f'{bind}:7374:127.0.0.1:{connection["remote_port"]}']
                self.process = subprocess.Popen(argv + ['python3 -c ' + shlex.quote(RUNNER)],
                                                stdin=subprocess.PIPE, stdout=self.log, stderr=self.log, env=self.environment())
                async with httpx.AsyncClient(timeout=2, trust_env=False) as client:
                    for _ in range(40):
                        if self.process.poll() is not None:
                            raise SSHRemoteError('SSH tunnel or remote backend exited before startup.')
                        try:
                            response = await client.get('http://127.0.0.1:7374/api/v1/health')
                            if response.status_code == 200:
                                self.active_id = payload.get('id')
                                return self.profile()
                        except httpx.HTTPError:
                            pass
                        await asyncio.sleep(0.5)
                raise SSHRemoteError('Remote backend did not become healthy.')
            except BaseException:
                await asyncio.to_thread(self.disconnect)
                raise

    def disconnect(self) -> dict:
        if self.process:
            if self.process.stdin:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=12)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            self.process = None
        if self.log:
            self.log.close()
            self.log = None
        self.clear_credentials()
        self.active_id = None
        return self.profile()
