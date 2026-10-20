"""Small connected Braille line charts, bounded to the last two minutes."""

from collections import deque
import math
import time
from rich.text import Text
from .config import pretty_bytes


def line_chart(values, width, height, ceiling):
    """Draw connected sub-cell pixels rather than a row of bar characters."""
    width, height = max(2, width), max(1, height)
    canvas = [[0] * width for _ in range(height)]
    dots = ((0, 3), (1, 4), (2, 5), (6, 7))

    def point(x, y):
        canvas[y // 4][x // 2] |= 1 << dots[y % 4][x % 2]

    values = list(values)
    if not values:
        return [" " * width] * height
    # Keep short histories at the right edge. One column represents one second;
    # downsample a full window so the chart fits narrow terminals too.
    if len(values) > width:
        values = [values[round(i * (len(values) - 1) / (width - 1))] for i in range(width)]
    start = (width - len(values)) * 2
    previous = None
    for i, value in enumerate(values):
        value = value if math.isfinite(value) else 0
        x = start + i * 2
        y = round((1 - min(1, max(0, value / max(1, ceiling)))) * (height * 4 - 1))
        if previous is not None:
            old_x, old_y = previous
            steps = max(x - old_x, abs(y - old_y))
            for step in range(steps + 1):
                point(round(old_x + (x - old_x) * step / max(1, steps)),
                      round(old_y + (y - old_y) * step / max(1, steps)))
        point(x, y)
        previous = x, y
    return ["".join(chr(0x2800 + cell) if cell else " " for cell in row) for row in canvas]


class TransferGraphs:
    def __init__(self):
        self.histories = {}

    def sample(self, jobs, now=None):
        now = time.time() if now is None else now
        active = {j["id"] for j in jobs if j["state"] in ("downloading", "uploading")}
        self.histories = {key: value for key, value in self.histories.items() if key in active}
        for job in jobs:
            if job["id"] not in active:
                continue
            current = self.histories.get(job["id"])
            if current is None or current[0] != job["state"]:
                current = self.histories[job["id"]] = (job["state"], deque(maxlen=120))
            history = current[1]
            while history and now - history[0][0] >= 120:
                history.popleft()
            if history and now - history[-1][0] < 0.9:
                continue
            stale = now - job.get("progress_at", 0) > 8
            history.append((now, 0 if stale else max(0, job["speed"]), job["progress"]))

    def cells(self, job, width, light=False):
        history = self.histories[job["id"]][1]
        speeds = [row[1] for row in history]
        peak, average = max(speeds, default=0), sum(speeds) / max(1, len(speeds))
        title = Text(job["title"].replace("\n", " "), overflow="ellipsis", no_wrap=True)
        title.truncate(width)
        title.append("\nСкорость · 2 мин", style="dim")
        for row in line_chart(speeds, width, 2, peak):
            title.append("\n" + row, style="#486d35" if light else "#bada98")
        title.append("\nПрогресс · 0–100%\n", style="dim")
        title.append(line_chart([row[2] for row in history], width, 1, 1)[0],
                     style="#4e7190" if light else "#91bedd")
        return title, Text(
            f"\nПик {pretty_bytes(peak)}/с\nСред. {pretty_bytes(average)}/с\n"
            + ("Ожидаем данные…" if speeds and speeds[-1] == 0 else ""), style="dim"
        )
