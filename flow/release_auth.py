"""A release is trusted only when the installed Flow key verifies its exact identity."""
from pathlib import Path
import subprocess
import tempfile

from .installation import InstallError
from .i18n import translate as _t

PUBLIC_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFzX1SjYnW9AmehbpA0gvEvImtbJYqQz8Xl/pz1diMyZ"
NAMESPACE = "flow-mac-release-v1"


def payload(tag, artifact, digest):
    return f"Ratatuyy/flow-mac\n{tag}\n{artifact}\n{digest}\n".encode("ascii")


def verify(message, signature):
    with tempfile.TemporaryDirectory() as folder:
        signers = Path(folder) / "signers"
        signers.write_text("flow " + PUBLIC_KEY + "\n")
        file = Path(folder) / "signature"
        file.write_bytes(signature)
        try:
            subprocess.run(["/usr/bin/ssh-keygen", "-Y", "verify", "-f", str(signers),
                            "-I", "flow", "-n", NAMESPACE, "-s", str(file)],
                           check=True, timeout=10, input=message, capture_output=True)
        except (OSError, subprocess.SubprocessError):
            raise InstallError(_t("Подпись обновления не подтверждена. Установка отменена.")) from None
