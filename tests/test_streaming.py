import subprocess
import os
import sys
import time

import pytest
from flow.streaming import BufferedCloudStream
from flow.safety import FlowError


def process(code):
    return subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True
    )


def test_read_ahead_reassembles_short_pipe_reads_without_loss():
    p = process("import os\nfor i in range(1200):os.write(1, bytes([i%256])*1024)")
    try:
        stream = BufferedCloudStream(p, 1200 * 1024, lambda: "", capacity=512 * 1024, prefill=256 * 1024)
        result = b"".join(stream)
        assert result == b"".join(bytes([i % 256]) * 1024 for i in range(1200))
    finally:
        p.stdout.close()


def test_read_ahead_is_bounded_and_cancels_owned_process():
    p = process('import os\nwhile True:os.write(1,b"x"*65536)')
    stream = BufferedCloudStream(p, 100 * 1024**2, lambda: "", capacity=512 * 1024, prefill=256 * 1024)
    iterator = iter(stream)
    try:
        assert len(next(iterator)) == 256 * 1024
        time.sleep(0.1)
        assert stream.queue.qsize() <= 2
        iterator.close()
        assert p.poll() is not None
        assert not stream.thread.is_alive()
    finally:
        p.stdout.close()


def test_read_ahead_failure_never_publishes_truncated_success():
    p = process('import os;os.write(1,b"partial")')
    try:
        with pytest.raises(FlowError, match="test network failure"):
            b"".join(BufferedCloudStream(p, 1000, lambda: "test network failure"))
    finally:
        p.stdout.close()


def test_browser_playlist_seek_cache_and_cleanup(tmp_path, monkeypatch):
    from flow import browser_stream as b
    from flow.config import config

    monkeypatch.setattr(b, "ROOT", tmp_path / "browser-cache")
    monkeypatch.setattr(b, "probe", lambda url: {"duration": 145.5, "height": 1080, "audio_only": False})
    calls = []

    def encode(self, number):
        calls.append(number)
        # Match BrowserSession._encode: only publish a complete batch. Otherwise
        # segment(0) can return while the fake is still writing segments 1–7.
        folder = self.folder / f"pending-{number}"
        folder.mkdir()
        for i in range(number * b.BATCH, min((number + 1) * b.BATCH, self.count)):
            (folder / f"segment-{i:06d}.ts").write_bytes(f"own segment {i}".encode())
        os.replace(folder, self.folder / str(number))

    monkeypatch.setattr(b.BrowserSession, "_encode", encode)
    manager = b.BrowserStreams()
    try:
        session = manager.start(config()["watch_root"], "own.mkv", "http://localhost/own")
        other = manager.start(config()["watch_root"], "own.mkv", "http://localhost/own")
        assert other is not session
        manager.stop(other.id)
        assert manager.get(session.id) is session
        playlist = session.playlist("local-test-key").decode()
        assert "#EXT-X-ENDLIST" in playlist and "#EXTINF:1.500000" in playlist
        assert "#EXT-X-START:TIME-OFFSET=21.000000" in session.playlist("key", start=21).decode()
        assert session.segment(0) == b"own segment 0"
        assert session.ready_seconds(0) == 48
        assert session.ready_seconds(7) == 41
        assert session.ready_seconds(90) == 0
        assert session.segment(24) == b"own segment 24"
        with pytest.raises(FlowError):
            session.segment(-1)
        for n in (4, 8, 12, 16, 20):
            session.segment(n)
        assert len(session.jobs) <= 4
        folder = session.folder
        manager.stop(session.id)
        assert not folder.exists()
    finally:
        manager.close()


def test_browser_cache_evicts_old_session_and_expires(tmp_path, monkeypatch):
    from flow import browser_stream as b

    monkeypatch.setattr(b, "ROOT", tmp_path / "browser-cache")
    monkeypatch.setattr(b, "probe", lambda url: {"duration": 30, "height": 1080, "audio_only": False})
    manager = b.BrowserStreams()
    try:
        first = manager.start("gdrive:", "1", "http://localhost/1")
        manager.start("gdrive:", "2", "http://localhost/2")
        manager.start("gdrive:", "3", "http://localhost/3")
        assert first.closed.is_set() and not first.folder.exists()
        for session in manager.sessions.values():
            session.touched -= 601
        manager.expire()
        assert not manager.sessions
    finally:
        manager.close()


def test_stream_restarts_at_exact_byte_without_losing_pending_chunk():
    payload = bytes(range(256)) * 5000
    first = process("import os;os.write(1,bytes(range(256))*37)")
    resumed = []
    children = [first]

    def restart(offset):
        resumed.append(offset)
        # Restart offset lies inside a 256 KiB buffer, so pending bytes must survive.
        child = process("import os; data=bytes(range(256))*5000;os.write(1,data[" + str(offset) + ":])")
        children.append(child)
        return child

    stream = BufferedCloudStream(first, len(payload), lambda: "temporary stream interruption", restart=restart)
    assert b"".join(stream) == payload
    assert resumed == [37 * 256]
    assert all(child.poll() is not None for child in children)


def test_incomplete_transcode_is_retried_before_publication(tmp_path, monkeypatch):
    from flow import browser_stream as b
    from flow.config import config

    monkeypatch.setattr(b, "ROOT", tmp_path / "cache")
    monkeypatch.setattr(b, "probe", lambda url: {"duration": 48, "height": 1080, "audio_only": False})
    counter = tmp_path / "attempts"
    shim = tmp_path / "ffmpeg-shim"
    shim.write_text(
        "#!"
        + os.path.realpath(sys.executable)
        + "\n"
        + "import sys\nfrom pathlib import Path\na=sys.argv;counter=Path("
        + repr(str(counter))
        + ")\n"
        + "n=int(counter.read_text())+1 if counter.exists() else 1;counter.write_text(str(n))\n"
        + 'out=Path(a[-1]);pattern=a[a.index("-hls_segment_filename")+1];first=int(a[a.index("-start_number")+1])\n'
        + "count=6 if n==1 else 8\n"
        + 'for i in range(count):Path(pattern%(first+i)).write_bytes(b"own test segment")\n'
        + 'out.write_text("#EXTM3U\\n"+"#EXTINF:6.000000,\\n"*count+"#EXT-X-ENDLIST\\n")\n'
    )
    shim.chmod(0o700)
    monkeypatch.setattr(b, "tool", lambda name: str(shim))
    manager = b.BrowserStreams()
    try:
        session = manager.start(config()["watch_root"], "own.mkv", "http://localhost/own")
        assert session.segment(7) == b"own test segment"
        assert counter.read_text() == "2"
        assert len(list((session.folder / "0").glob("*.ts"))) == 8
        assert not list(session.folder.glob("pending-*"))
    finally:
        manager.close()


def test_parallel_cloud_ranges_order_retry_and_cancel(tmp_path):
    from flow.streaming import ParallelCloudStream

    counter = tmp_path / "retry"

    def command(offset, length):
        # Finish out of order; one range is truncated on its first attempt.
        code = (
            "import os,time;from pathlib import Path;"
            f"o={offset};n={length};p=Path({str(counter)!r});"
            "time.sleep(.08 if o==0 else .01);"
            "short=o==4096 and not p.exists();"
            "p.touch() if short else None;"
            "os.write(1,bytes((i%251 for i in range(o,o+(n//2 if short else n)))))"
        )
        return [sys.executable, "-c", code]

    stream = ParallelCloudStream(command, 20000, chunk=4096, workers=3, prefill=8192)
    assert b"".join(stream) == bytes(i % 251 for i in range(20000))
    assert counter.exists()
    assert not stream.processes
    stream = ParallelCloudStream(command, 20000, chunk=4096, workers=3)
    iterator = iter(stream)
    next(iterator)
    iterator.close()
    assert stream.stop.is_set() and not stream.processes



def test_disconnected_player_cancels_before_first_cloud_range():
    from flow.streaming import ParallelCloudStream
    calls = []
    def fetch(offset, length, stop):
        assert stop.wait(2)
        return b'x' * length
    def disconnected():
        calls.append(1)
        return len(calls) > 1
    stream = ParallelCloudStream(None, 100, chunk=10, workers=2, prefill=20,
                                 fetch=fetch, cancelled=disconnected)
    with pytest.raises(FlowError, match='завершён'):
        b''.join(stream)
    assert stream.stop.is_set()
