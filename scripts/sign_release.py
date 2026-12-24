"""Sign release metadata locally. Only public .sig assets belong on GitHub."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from flow import __version__, release_auth as auth


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("image", type=Path)
    parser.add_argument("--key", type=Path, default=Path.home() / "Library/Application Support/FlowReleaseSigning/releases")
    args = parser.parse_args()
    tag = "v" + __version__
    image = args.image
    if not re.fullmatch(r"Flow-" + re.escape(__version__) + r"-(arm64|x86_64)(-test)?\.dmg", image.name):
        raise SystemExit("Unexpected installer name")
    if subprocess.check_output(["git", "status", "--porcelain"], cwd=ROOT):
        raise SystemExit("Commit and verify the release before signing")
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    with image.open("rb") as stream:
        checksum = hashlib.file_digest(stream, "sha256").hexdigest()
    for name, digest in ((image.name, checksum), ("source", commit)):
        message = auth.payload(tag, name, digest)
        signature = subprocess.check_output(["/usr/bin/ssh-keygen", "-Y", "sign", "-n", auth.NAMESPACE,
                                             "-f", str(args.key)], input=message, timeout=30)
        auth.verify(message, signature)
        path = image.parent / ((name if name != "source" else f"Flow-{__version__}-source") + ".sig")
        with path.open("xb") as out:
            out.write(signature)
        print("Signed", path.name)


if __name__ == "__main__":
    main()
