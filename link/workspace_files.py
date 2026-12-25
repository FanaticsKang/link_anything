"""只为本机工作台提供项目路径补全和用户点击的预览，不执行外部程序。"""
import base64
import os
from pathlib import Path

SKIP = {'.git', '.hg', '.svn', '.venv', 'node_modules', '__pycache__', '.ssh'}
IMAGE_TYPES = {'.png': 'image/png', '.jpg': 'image/jpeg', '.jpeg': 'image/jpeg',
               '.gif': 'image/gif', '.webp': 'image/webp'}


def _allowed(path):
    return not any(part.casefold() in SKIP or ':' in part or part == '..' or
                   part.casefold().startswith('.env') or part.lower().endswith(('.pem', '.key'))
                   for part in path.parts)


def _file(root, name):
    if not isinstance(name, str) or not name or name.startswith(('\\\\', '//')) or '\x00' in name:
        raise ValueError('文件路径无效')
    path = root / name
    if not path.is_relative_to(root) or not _allowed(path.relative_to(root)):
        raise ValueError('仅允许查看项目内的普通文件')
    # 先检查每级目录，避免链接和 Windows 联接点把预览带到项目外。
    here = root
    for part in path.relative_to(root).parts:
        here /= part
        if here.is_symlink() or getattr(here, 'is_junction', lambda: False)():
            raise ValueError('不支持链接路径')
    if path.resolve() != path or not path.is_file():
        raise ValueError('未找到项目文件')
    return path


def project_files(root, data):
    try:
        if 'path' in data:
            path = _file(root, data['path'])
            mime = IMAGE_TYPES.get(path.suffix.lower())
            with path.open('rb') as stream:
                limit = 4 * 1024 * 1024 if mime else 512 * 1024
                content = stream.read(limit + 1)
            if len(content) > limit:
                raise ValueError('文件过大，请在本机编辑器查看')
            if mime:
                return {'image': f'data:{mime};base64,' + base64.b64encode(content).decode('ascii')}
            if b'\0' in content:
                raise ValueError('不支持二进制预览')
            return {'text': content.decode('utf-8-sig')}
        query = data.get('query', '')
        if not isinstance(query, str) or len(query) > 512:
            raise ValueError('搜索内容无效')
        paths = []
        remaining = 20000
        for parent, dirs, names in os.walk(root):
            base = Path(parent)
            dirs[:] = [name for name in dirs if _allowed(Path(name)) and not (base / name).is_symlink()
                       and not getattr(base / name, 'is_junction', lambda: False)()]
            for name in names:
                path = base / name
                rel = path.relative_to(root)
                if not _allowed(rel) or path.is_symlink() or query.casefold() not in rel.as_posix().casefold():
                    continue
                if 'size' in data and (name != query or path.stat().st_size != data['size']):
                    continue
                paths.append(rel.as_posix())
                if len(paths) >= 40:
                    return {'paths': paths}
            remaining -= len(names) + len(dirs)
            if remaining <= 0:
                break
        return {'paths': paths}
    except (OSError, UnicodeError):
        raise ValueError('文件不可读或不是 UTF-8 文本') from None
