"""Validate release version references and browser JS without reading runtime state."""

import ast
import re
import runpy
import subprocess
import tempfile
import tomllib
from pathlib import Path

root = Path(__file__).resolve().parent.parent
if (root / ".git").exists():
    # Check the index too. Adding a pattern to .gitignore alone cannot
    # untrack a credential export, database or private diagnostic.
    tracked_ignored = subprocess.check_output(
        ["git", "ls-files", "--cached", "--ignored", "--exclude-from=.gitignore", "-z"], cwd=root
    )
    if tracked_ignored:
        raise SystemExit("Tracked files match privacy exclusions. Inspect git ls-files -ci --exclude-from=.gitignore")
for name in ("README.md", "README.en.md", "AGENTS.md", "ИНСТРУКЦИЯ.md", "THIRD_PARTY_NOTICES.md"):
    for href in re.findall(r"\]\(([^)]+)\)", (root / name).read_text()):
        if not href.startswith(("https://", "http://", "#")):
            assert (root / href.split("#")[0]).is_file(), f"Broken link in {name}: {href}"
version = tomllib.loads((root / "pyproject.toml").read_text())["project"]["version"]
assert re.fullmatch(r"\d+\.\d+\.\d+", version), "Use MAJOR.MINOR.PATCH"
module = ast.parse((root / "flow/__init__.py").read_text())
runtime = next(
    ast.literal_eval(node.value)
    for node in module.body
    if isinstance(node, ast.Assign)
    and any(isinstance(target, ast.Name) and target.id == "__version__" for target in node.targets)
)
assert runtime == version, "Runtime and package versions differ"
for name in ("README.md", "README.en.md", "flow/help-en.md", "flow/help.md", "ИНСТРУКЦИЯ.md"):
    assert version in (root / name).read_text().splitlines()[0], f"Stale version in {name}"
assert f"## {version} —" in (root / "CHANGELOG.md").read_text(), "Missing release changelog"
asset = runpy.run_path(str(root / "flow/web_language.py"))["asset"]
scripts = []
for language in ("ru", "en"):
    for name in ("watch.html", "player.html"):
        html = asset(name, language).decode()
        assert f'lang="{language}"' in html, name
        scripts.extend(re.findall(r"<script\b[^>]*>(.*?)</script>", html, re.S | re.I))
    scripts.append(asset("watch.js", language).decode())
assert scripts, "No browser script found"
plugin = root / "flow/skip_plugin"
scripts.extend(script.read_text() for script in plugin.glob("*.js"))
for html in plugin.glob("*.html"):
    scripts.extend(re.findall(r"<script>(.*?)</script>", html.read_text(), re.S | re.I))
for test in ("skip_player.js", "skip_grains.js"):
    subprocess.run(["node", str(root/"tests"/test)], check=True)
with tempfile.TemporaryDirectory(prefix="flow-js-check-") as directory:
    for index, script in enumerate(scripts):
        path = Path(directory) / f"script-{index}.js"
        path.write_text(script)
        subprocess.run(["node", "--check", str(path)], check=True)
print(f"Version {version} and browser JavaScript verified")
