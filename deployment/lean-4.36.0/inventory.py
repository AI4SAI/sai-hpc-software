"""Record content and relative symlinks without executing the installed payload."""
import hashlib
import json
from pathlib import Path
import sys


def inventory(prefix):
    prefix = Path(prefix).resolve(strict=True)
    rows = []
    for path in sorted(prefix.rglob('*')):
        rel = str(path.relative_to(prefix))
        if path.is_symlink():
            target = path.readlink()
            if target.is_absolute() or not path.resolve().is_relative_to(prefix):
                raise ValueError('nonlocal link: ' + rel)
            rows.append({'path': rel, 'kind': 'symlink', 'target': str(target)})
        elif path.is_file():
            with path.open('rb') as stream:
                digest = hashlib.file_digest(stream, 'sha256').hexdigest()
            rows.append({'path': rel, 'kind': 'file', 'sha256': digest,
                         'executable': bool(path.stat().st_mode & 0o111)})
        elif not path.is_dir():
            raise ValueError('unexpected file type: ' + rel)
    return rows


def check_permissions(prefix):
    """Require shared readability/traversal, without granting write access."""
    prefix = Path(prefix)
    for path in [prefix, *prefix.rglob('*')]:
        if path.is_symlink():
            continue
        mode = path.stat().st_mode
        required = 0o555 if path.is_dir() or mode & 0o111 else 0o444
        if mode & required != required or mode & 0o022:
            raise ValueError('not safely shareable: ' + str(path))


if __name__ == '__main__':
    Path(sys.argv[2]).write_text(json.dumps(inventory(sys.argv[1]), indent=2)+'\n')
