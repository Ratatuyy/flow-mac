"""Connected Braille speed charts that grow left to right, then scroll."""

from collections import deque
import math
import time
from rich.text import Text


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
    # One sample per column. Start at the left; once full, discard old points
    # at the left instead of stretching or right-aligning a short history.
    values = values[-width:]
    previous = None
    for i, value in enumerate(values):
        value = value if math.isfinite(value) else 0
        x = i * 2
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
                current = self.histories[job["id"]] = (job["state"], deque(maxlen=600))
            history = current[1]
            while history and now - history[0][0] >= 600:
                history.popleft()
            if history and now - history[-1][0] < 0.9:
                continue
            stale = now - job.get("progress_at", 0) > 8
            history.append((now, 0 if stale else max(0, job["speed"]), job["progress"]))

    def lines(self, job, width, light=False):
        history = self.histories[job["id"]][1]
        sidebar = 21
        chart_width = max(2, width - sidebar - 4)
        speeds = [row[1] for row in history][-chart_width:]
        peak, average = max(speeds, default=0), sum(speeds) / max(1, len(speeds))
        chart = line_chart(speeds, chart_width, 3, peak)
        factor, unit = (10**6, "МБ/с") if peak == 0 else (1, "Б/с")
        for threshold, label in ((10**3, "КБ/с"), (10**6, "МБ/с"), (10**9, "ГБ/с")):
            if peak >= threshold:
                factor, unit = threshold, label
        metrics = [("ПИК", "СРЕДНЯЯ"),
                   (f"{peak / factor:.1f}".replace(".", ","), f"{average / factor:.1f}".replace(".", ",")),
                   (unit, unit)]
        foreground = "#253020" if light else "#e8ebe2"
        lines = []
        for index, (curve, metric) in enumerate(zip(chart, metrics, strict=True)):
            line = Text(" " + curve, style="#486d35" if light else "#bada98", no_wrap=True)
            line.append(" │ ", style="dim " + foreground)
            style = ("bold " if index == 1 else "dim ") + foreground
            line.append(f"{metric[0]:^9} {metric[1]:^9}", style=style)
            lines.append(line)
        return lines
