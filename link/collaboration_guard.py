"""只在已核验的监控行上查询。操作描述来自本机适配器，工作分类不代表授权。"""
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import tomllib

from link import desktop_observer
from link.transcript_decoder import native_path

MAX_BYTES = 8192
MAX_MATCHES = 50
MAX_FILE_BYTES = 512 * 1024
TEXT_SUFFIXES = {'.py', '.js', '.mjs', '.jsx', '.ts', '.tsx', '.go', '.rs', '.c', '.cpp', '.h', '.hpp',
                 '.java', '.cs', '.sh', '.ps1', '.html', '.css', '.md', '.rst', '.txt'}
SENSITIVE = re.compile(r'credential|secret|password|passwd|token|privatekey|apikey|accesskey|serviceaccount'
                       r'|id(?:rsa|dsa|ecdsa|ed25519)|密钥|密码|凭据')
SENSITIVE_PARTS = {'env', 'ssh', 'auth', 'key', 'keys', 'cookie', 'cookies', 'pem', 'p12', 'pfx', 'netrc', 'ppk'}
CREDENTIALS = re.compile(rb'-----BEGIN [A-Z ]*PRIVATE KEY-----'
                         rb'|PuTTY-User-Key-File-\d+:'
                         rb'|\b(?:machine\s+\S+|default)\s+(?:#[^\n]*\n\s*)*(?:login|password|account)\s+\S+'
                         rb'|(?:api[-_]?key|access[-_]?key|token|secret|password|passwd|authorization)["\']?\s*[:=]', re.I)
HOST = r'\w[\w-]*(?:\.\w[\w-]*)*'
MANIFESTS = {'python': 'pyproject.toml', 'node': 'package.json'}
EFFECTS = {'read_file': 'read', 'search_text': 'read', 'system_info': 'read', 'project_version': 'read',
           'write_file': 'write', 'run_script': 'execute', 'run_tests': 'execute', 'ssh': 'ssh', 'deploy': 'deploy'}


def _inspect(path, root=None):
    info = path.lstat()
    attributes = getattr(info, 'st_file_attributes', 0)
    if stat.S_ISLNK(info.st_mode) or attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ValueError()
    # Windows 盘符根目录本身可能隐藏。只过滤项目下的资料和中间目录。
    if root and root in path.parents and attributes & stat.FILE_ATTRIBUTE_HIDDEN:
        raise ValueError()
    if stat.S_ISDIR(info.st_mode):
        return info
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or not info.st_ino:
        raise ValueError()
    return info


def _check_path(path, *, directory=False, root=None):
    # 先逐级拒绝联接，再做规范化比对，避免预先解析到网络路径或短文件名别名。
    for parent in reversed(path.parents):
        if not stat.S_ISDIR(_inspect(parent, root).st_mode):
            raise ValueError()
    info = _inspect(path, root)
    if directory != stat.S_ISDIR(info.st_mode) or path.resolve(strict=True) != path:
        raise ValueError()
    return info


def _project_path(root):
    # 与监控的工作树归属规则一致。只解析已核验的句柄内容，不再按路径重开标记。
    path = root / '.git'
    try:
        marker = _inspect(path)
    except FileNotFoundError:
        return root
    if stat.S_ISDIR(marker.st_mode):
        return root
    try:
        match = desktop_observer._GITDIR.fullmatch(_read_bytes(path, marker, 4096).decode('utf-8'))
    except UnicodeDecodeError:
        return root
    if not match:
        return root
    gitdir = native_path(match[1])
    gitdir = Path(os.path.normpath(gitdir if gitdir.is_absolute() else root / gitdir))
    if gitdir.parts[-3:-1] == ('.git', 'worktrees'):
        return gitdir.parents[2]
    return root


def _root(row):
    if (not isinstance(row, dict) or row.get('status') != 'ready' or row.get('archived') is not False
            or row.get('project_verified', True) != 1):
        raise ValueError()
    root, project = Path(row['root']), Path(row['project'])
    for path in (root, project):
        if not path.is_absolute() or path == path.parent or '..' in path.parts or path.anchor.startswith(('//', '\\')):
            raise ValueError()
        if os.name == 'nt':
            import ctypes
            # 仅本机固定盘，排除映射的共享盘和无法识别的设备。
            if ctypes.windll.kernel32.GetDriveTypeW(path.anchor) != 3:
                raise ValueError()
    _check_path(root, directory=True)
    if _project_path(root) != project:
        raise ValueError()
    return root


def _local_file(root, target):
    parts = re.split(r'[/\\]', target)
    for part in parts:
        words = re.split(r'[-_ .]', part.casefold())
        if (not part or part.startswith('.') or part.endswith((' ', '.')) or PureWindowsPath(part).is_reserved()
                or re.search(r'[<>:"|?*~]', part) or not SENSITIVE_PARTS.isdisjoint(words)
                or SENSITIVE.search(''.join(words))):
            raise ValueError()
    path = root.joinpath(*parts)
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise ValueError()
    return path


def _plan(row, operation):
    if not isinstance(operation, dict) or operation.keys() != {'tool', 'target', 'args', 'effect'}:
        raise ValueError()
    tool, target, args = operation['tool'], operation['target'], operation['args']
    if (not isinstance(tool, str) or tool not in EFFECTS or EFFECTS[tool] != operation['effect']
            or not isinstance(target, str) or not target.strip() or not target.isprintable() or len(target) > 512
            or not isinstance(args, dict)):
        raise ValueError()
    root = _root(row)
    if tool == 'system_info' and target in ('system', 'architecture') and not args:
        return 'read', None
    if tool == 'project_version' and target in MANIFESTS and not args:
        path = root / MANIFESTS[target]
    elif tool == 'read_file' and not args:
        path = _local_file(root, target)
    elif tool == 'search_text' and args.keys() == {'text'}:
        text = args['text']
        if not isinstance(text, str) or not text.strip() or not text.isprintable() or len(text) > 256:
            raise ValueError()
        path = _local_file(root, target)
    elif tool == 'write_file' and args.keys() == {'content'} and isinstance(args['content'], str):
        path = _local_file(root, target)
        _check_path(path.parent, directory=True, root=root)
    elif tool == 'ssh' and args.keys() == {'command'}:
        if (not re.fullmatch(r'(?:\w[\w.-]*@)?' + HOST, target)
                or not isinstance(args['command'], str) or not args['command'].strip() or '\0' in args['command']):
            raise ValueError()
        return 'work', None
    elif tool in ('run_script', 'run_tests', 'deploy') and args.keys() == {'argv'}:
        argv = args['argv']
        if not isinstance(argv, list) or not all(isinstance(arg, str) and '\0' not in arg for arg in argv):
            raise ValueError()
        if tool == 'run_script':
            _check_path(_local_file(root, target), root=root)
            return 'work', None
        if (tool == 'run_tests' and target == '.' and argv and argv[0].strip()
                or tool == 'deploy' and re.fullmatch(HOST, target)):
            return 'work', None
        raise ValueError()
    else:
        raise ValueError()
    try:
        _check_path(path, root=root)
    except FileNotFoundError:
        # 不存在的普通资料可以查询但会返回未知。新建文件仍须工作授权。
        pass
    return ('work' if tool == 'write_file' else 'read'), path


def classify(row: dict, operation: dict) -> str:
    """只识别已知工具及其明确的目标、参数与影响，权限由调用方另行检查。"""
    try:
        return _plan(row, operation)[0]
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return 'blocked'


def authorize(policy: str, operation_kind: str, approved: bool) -> str:
    """只处理本机分类与本机决定，调用者另行核实委托、会话和原端能力。"""
    if operation_kind == 'read':
        return 'proceed'
    if operation_kind != 'work' or policy not in ('confirm', 'allow'):
        return 'deny'
    return 'proceed' if policy == 'allow' or approved is True else 'wait'


def work_key(row: dict, operation: dict) -> str:
    """先核对当前目标，再固定完整操作。只统一文件分隔符和字段顺序，参数值逐项保留。"""
    if classify(row, operation) != 'work':
        raise ValueError('unavailable')
    if operation['tool'] in ('write_file', 'run_script'):
        operation = dict(operation, target=operation['target'].replace('\\', '/'))
    return json.dumps(operation, sort_keys=True)


def _open_read(path):
    if os.name != 'nt':
        return os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    import _winapi
    import msvcrt
    # 只共享读取，打开重解析点本身，不跟随末级链接。
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 1, 0, _winapi.OPEN_EXISTING, 0x00200000, 0)
    try:
        return msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except OSError:
        _winapi.CloseHandle(handle)
        raise


def _read_bytes(path, before, limit, root=None):
    with os.fdopen(_open_read(path), 'rb') as stream:
        opened = os.fstat(stream.fileno())
        if (not stat.S_ISREG(opened.st_mode) or opened.st_nlink != 1 or not os.path.samestat(before, opened)
                or not os.path.samestat(opened, _check_path(path, root=root))):
            raise ValueError()
        return stream.read(limit)


def _contents(path, root):
    data = _read_bytes(path, _check_path(path, root=root), MAX_FILE_BYTES + 1, root)
    if len(data) > MAX_FILE_BYTES or b'\0' in data or CREDENTIALS.search(data):
        raise ValueError()
    return data.decode('utf-8-sig').replace('\r\n', '\n')


def _system_info(target):
    if os.name != 'nt':
        return os.uname().sysname if target == 'system' else os.uname().machine
    if target == 'system':
        return 'Windows'
    import ctypes
    # 系统 API 的首个 WORD 是处理器架构。避免命令行探测和环境变量回退。
    info = (ctypes.c_ushort * 32)()
    ctypes.windll.kernel32.GetNativeSystemInfo(info)
    return {0: 'x86', 5: 'ARM', 9: 'AMD64', 12: 'ARM64'}.get(info[0])


def _version(target, text):
    try:
        if target == 'python':
            version = tomllib.loads(text)['project']['requires-python']
        else:
            version = json.loads(text)['engines']['node']
    except (KeyError, TypeError, ValueError, RecursionError):
        return None
    if isinstance(version, str) and re.fullmatch(r'(?=.*[0-9])[0-9vXx.,<>=!~^*| -]{1,128}', version):
        return version


def _size(result):
    return len(json.dumps(result, ensure_ascii=False).encode())


def _excerpt(text):
    result = dict(state='ok', text=text[:MAX_BYTES])
    if len(text) <= MAX_BYTES and _size(result) <= MAX_BYTES:
        return result
    result['truncated'] = True
    low, high = 0, len(result['text'])
    while low < high:
        mid = (low + high + 1) // 2
        result['text'] = text[:mid]
        if _size(result) <= MAX_BYTES:
            low = mid
        else:
            high = mid - 1
    result['text'] = text[:low]
    return result


def _search(text, needle):
    matches = []
    result = dict(state='ok', matches=matches, truncated=True)
    for number, line in enumerate(text.splitlines(), 1):
        if needle not in line:
            continue
        matches.append(dict(line=number, text=line))
        if len(matches) > MAX_MATCHES or _size(result) > MAX_BYTES:
            matches.pop()
            return result if matches else dict(state='unknown')
    result.pop('truncated')
    return result if matches else dict(state='unknown')


def read_local(row: dict, query: dict) -> dict:
    """只给本机受限推理返回资料，不传原生记录、异常、路径或工作指令。"""
    if not isinstance(query, dict) or not isinstance(query.get('args'), dict):
        return dict(state='blocked')
    query = dict(query, args=query['args'].copy())
    try:
        kind, path = _plan(row, query)
        if kind != 'read':
            return dict(state='blocked')
        tool, target = query['tool'], query['target']
        if tool == 'system_info':
            value = _system_info(target)
        else:
            try:
                text = _contents(path, Path(row['root']))
            except FileNotFoundError:
                return dict(state='unknown')
            if tool == 'read_file':
                return _excerpt(text)
            if tool == 'search_text':
                return _search(text, query['args']['text'])
            value = _version(target, text)
        return dict(state='ok', value=value) if value else dict(state='unknown')
    except (KeyError, TypeError, ValueError, OSError, RuntimeError):
        return dict(state='blocked')
