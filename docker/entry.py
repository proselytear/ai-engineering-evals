"""Use the owner of the mounted checkout for reports, without passing host credentials."""
import os
from pathlib import Path
import sys

root = Path.cwd()
owner = root.stat()
out = root / ".work"
if os.getuid() == 0:
    if not any(out.iterdir()) and out.stat().st_uid == 0:
        os.chown(out, owner.st_uid, owner.st_gid)
    os.setgroups([])
    os.setgid(owner.st_gid)
    os.setuid(owner.st_uid)
if not (root / ".git").is_dir() or not os.access(out, os.W_OK):
    sys.exit("Откройте клон Evals с каталогом .git и разрешите запись в его .work.")
os.execv(sys.executable, [sys.executable, "-B", *sys.argv[1:]])
