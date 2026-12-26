"""附件仅用本机生成的编号定位，远端文件名只作展示。"""
import base64
import hashlib
import json
import tempfile
import uuid
from pathlib import Path

BLOCK = 262144
LIMIT = 64 * 1024**2


def path(store, item, attachment):
    if item['direction'] == 'out':
        key = uuid.UUID(attachment['attachment_id']).hex
        return store.root / 'mail_out' / key
    return _folder(store, item) / _key(attachment['attachment_id'])


def _key(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def _folder(store, item):
    return store.root / 'mail_in' / _key([item['sender'], item['recipient'], item['message_id']])


def snapshot(store, paths, media='files'):
    """返回可直接放入待发信封的本地描述，发送时复核中心分类。"""
    if media not in ('images', 'files'):
        raise ValueError('Invalid media.')
    folder = store.root / 'mail_out'
    folder.mkdir(exist_ok=True)
    results = []
    with tempfile.TemporaryDirectory(dir=folder) as tmp:
        for source in map(Path, paths):
            if not source.is_file() or source.stat().st_size > LIMIT:
                raise ValueError('Invalid attachment.')
            aid = uuid.uuid4().hex
            digest = hashlib.sha256()
            with source.open('rb') as stream, (Path(tmp) / aid).open('xb') as output:
                while block := stream.read(BLOCK):
                    if output.tell() + len(block) > LIMIT:
                        raise ValueError('Attachment too large.')
                    output.write(block)
                    digest.update(block)
                results.append(dict(attachment_id=aid, name=source.name, size=output.tell(),
                                    sha256=digest.hexdigest(), media=media))
        for file in Path(tmp).iterdir():
            file.rename(folder / file.name)
    return results


def upload(store, item, attachment, request):
    data = {k: item[k] for k in ('recipient', 'connection_id', 'message_id')}
    data.update(agent_id=item['sender']['agent_id'])
    data.update({k: attachment[k] for k in ('attachment_id', 'name', 'size', 'sha256')})
    with path(store, item, attachment).open('rb') as stream:
        offset = 0
        while True:
            stream.seek(offset)
            chunk = base64.b64encode(stream.read(BLOCK)).decode()
            reply = request('upload', dict(data, offset=offset, chunk=chunk))
            if reply['attachment']:
                return reply['attachment']
            if not offset < reply['offset'] < data['size']:
                raise ValueError('Invalid upload offset.')
            offset = reply['offset']


def _complete(folder, attachments):
    for attachment in attachments:
        file = folder / _key(attachment['attachment_id'])
        if not file.is_file() or file.stat().st_size != attachment['size']:
            return False
        with file.open('rb') as stream:
            if hashlib.file_digest(stream, 'sha256').hexdigest() != attachment['sha256']:
                return False
    return True


def download(store, item, request):
    """先在同一卷完成整封信的校验，再一次性发布全部附件。"""
    if not item['attachments']:
        return
    folder = _folder(store, item)
    folder.parent.mkdir(exist_ok=True)
    if _complete(folder, item['attachments']):
        return
    with tempfile.TemporaryDirectory(dir=folder.parent) as tmp:
        fresh = Path(tmp) / 'fresh'
        fresh.mkdir()
        for attachment in item['attachments']:
            aid = attachment['attachment_id']
            size = attachment['size']
            if not 0 <= size <= LIMIT:
                raise ValueError('Invalid attachment size.')
            digest = hashlib.sha256()
            with (fresh / _key(aid)).open('xb') as stream:
                while stream.tell() < size:
                    data = dict(sender=item['sender'], message_id=item['message_id'],
                                attachment_id=aid, offset=stream.tell())
                    block = base64.b64decode(request('download', data)['chunk'], validate=True)
                    if len(block) != min(BLOCK, size - stream.tell()):
                        raise ValueError('Incomplete attachment.')
                    digest.update(block)
                    stream.write(block)
            if digest.hexdigest() != attachment['sha256']:
                raise ValueError('Invalid attachment digest.')
        if folder.exists():
            folder.rename(Path(tmp) / 'damaged')
        fresh.rename(folder)
