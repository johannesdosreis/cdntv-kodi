#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")/.."
python3 - <<'PY'
import os
import re
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

root = Path('plugin.video.cdntv')
addon = ET.parse(root / 'addon.xml').getroot()
version = addon.get('version', '')
if addon.get('id') != root.name or not re.fullmatch(r'[0-9]+(?:\.[0-9]+)+', version):
    raise SystemExit('Invalid add-on identity or version')
dist = Path('dist')
dist.mkdir(exist_ok=True)
output = dist / f'{root.name}-{version}.zip'
fd, temp = tempfile.mkstemp(dir=dist, suffix='.tmp')
os.close(fd)
try:
    with ZipFile(temp, 'w', ZIP_DEFLATED) as archive:
        for directory, folders, files in os.walk(root):
            folders[:] = sorted(name for name in folders if not name.startswith('.') and name not in ('__pycache__', 'tests'))
            for name in sorted(files):
                if name.startswith('.') or name.endswith(('.pyc', '.pyo')):
                    continue
                path = Path(directory) / name
                if path.is_symlink() or not path.is_file():
                    raise SystemExit('Unexpected non-regular add-on file')
                archive.write(path, path.as_posix())
    os.chmod(temp, 0o644)
    os.replace(temp, output)
finally:
    if os.path.exists(temp):
        os.unlink(temp)
print(output)
PY
