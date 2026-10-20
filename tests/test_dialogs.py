from subprocess import CompletedProcess

import pytest

from flow.dialogs import choose_folder
from flow.safety import FlowError


def test_native_folder_keeps_literal_path(tmp_path, monkeypatch):
    selected = tmp_path / 'Видео "$(whoami)" '
    selected.mkdir()
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        assert kwargs == {"capture_output": True, "text": True}
        return CompletedProcess(args, 0, str(selected) + "/\n", "")

    monkeypatch.setattr("flow.dialogs.subprocess.run", run)
    assert choose_folder(str(selected)) == str(selected)
    assert calls[0][-1] == str(selected)
    assert str(selected) not in calls[0][2]


def test_native_folder_cancel_or_unavailable(tmp_path, monkeypatch):
    monkeypatch.setattr("flow.dialogs.subprocess.run", lambda *a, **kw: CompletedProcess(a, 0, "\n", ""))
    assert choose_folder(str(tmp_path)) is None
    monkeypatch.setattr(
        "flow.dialogs.subprocess.run", lambda *a, **kw: CompletedProcess(a, 0, str(tmp_path / "absent") + "\n", "")
    )
    with pytest.raises(FlowError, match="недоступна"):
        choose_folder(str(tmp_path))
