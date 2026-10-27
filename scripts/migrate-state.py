"""Mover fragmentos históricos explícitos conservando bytes y manifiestos; sin sobreescribir."""
import argparse
import hashlib
import shutil
from pathlib import Path
from psycode_agent.filesystem import private_directory
from psycode_agent.fragment_store import FragmentStore
p=argparse.ArgumentParser();p.add_argument('--old-fragments',type=Path,required=True);p.add_argument('--state-root',type=Path,required=True)
a=p.parse_args()
if not a.state_root.is_absolute():p.error('--state-root debe ser absoluto')
if not a.old_fragments.is_dir():raise SystemExit("SOURCE_NOT_FOUND")
source=FragmentStore(a.old_fragments)
for item in source.pending():
    if hashlib.sha256(item['audio_path'].read_bytes()).hexdigest()!=item['metadata']['checksum_sha256']:
        raise SystemExit('SOURCE_CHECKSUM_MISMATCH')
target=a.state_root/'fragments'
if target.exists() and any(target.iterdir()):raise SystemExit('DESTINATION_NOT_EMPTY')
private_directory(target)
for path in a.old_fragments.iterdir():
    if path.is_symlink():raise SystemExit('SYMLINK_REJECTED')
    if path.is_dir():shutil.copytree(path,target/path.name)
for item in FragmentStore(target).pending():
    if hashlib.sha256(item['audio_path'].read_bytes()).hexdigest()!=item['metadata']['checksum_sha256']:
        raise SystemExit('DESTINATION_CHECKSUM_MISMATCH')
print('COPIED_AND_VERIFIED: conservar el origen hasta revisión operacional; no se borró audio.')
