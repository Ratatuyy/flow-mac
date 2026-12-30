"""Durable, unrounded engine observations. No UI polling or invented backfill."""
import math
import time


def install_history(c):
    c.executescript("""
        CREATE TABLE IF NOT EXISTS transfer_samples (
            id INTEGER PRIMARY KEY, job_id TEXT NOT NULL, phase TEXT NOT NULL,
            at REAL NOT NULL, speed REAL NOT NULL, bytes_done INTEGER NOT NULL,
            bytes_total INTEGER NOT NULL, progress REAL NOT NULL,
            UNIQUE(job_id,phase,at)
        );
        CREATE INDEX IF NOT EXISTS sample_window ON transfer_samples(job_id,phase,at);
        CREATE TABLE IF NOT EXISTS transfer_pauses (
            job_id TEXT NOT NULL, phase TEXT NOT NULL, at REAL NOT NULL,
            PRIMARY KEY(job_id,phase,at)
        ) WITHOUT ROWID;
        -- Only a confirmed user pause, never zero speed, shutdown or recovery.
        -- Keep the event separate so it cannot alter peaks or averages.
        CREATE TRIGGER IF NOT EXISTS record_transfer_pause AFTER UPDATE OF state ON jobs
        WHEN NEW.state='paused' AND OLD.control='pause'
        BEGIN
            INSERT OR IGNORE INTO transfer_pauses(job_id,phase,at)
            SELECT job_id,phase,at FROM transfer_samples WHERE job_id=OLD.id AND at=OLD.progress_at
                AND phase IN (OLD.state, CASE WHEN OLD.state='processing' THEN 'encoding' END);
        END;
        CREATE TRIGGER IF NOT EXISTS forget_transfer_pauses AFTER DELETE ON jobs
        BEGIN DELETE FROM transfer_pauses WHERE job_id=OLD.id; END;
        CREATE TRIGGER IF NOT EXISTS record_transfer_sample AFTER UPDATE OF progress_at ON jobs
        WHEN NEW.progress_at > 0 AND NEW.progress_at != OLD.progress_at AND NEW.state = OLD.state
            AND NEW.state IN ('downloading','uploading','processing')
            AND NEW.speed IS NOT NULL AND NEW.speed >= 0 AND NEW.speed < 1e15
            AND (NEW.bytes_total > 0 OR NEW.speed > 0)
        BEGIN
            INSERT OR IGNORE INTO transfer_samples(job_id,phase,at,speed,bytes_done,bytes_total,progress)
            VALUES(NEW.id,NEW.state,NEW.progress_at,NEW.speed,NEW.bytes_done,NEW.bytes_total,NEW.progress);
        END;
        CREATE TRIGGER IF NOT EXISTS forget_transfer_samples AFTER DELETE ON jobs
        BEGIN DELETE FROM transfer_samples WHERE job_id=OLD.id; END;
        CREATE TRIGGER IF NOT EXISTS record_encoding_sample AFTER UPDATE OF progress_at ON jobs
        WHEN NEW.state='processing' AND OLD.state='processing'
            AND json_extract(NEW.meta,'$.variant_step')='encode'
            AND json_extract(NEW.meta,'$.encoding_duration')>0
            AND json_extract(NEW.meta,'$.encoding_source')=json_extract(OLD.meta,'$.encoding_source')
            AND NEW.progress_at>OLD.progress_at AND NEW.progress_at-OLD.progress_at<=8
            AND NEW.progress>=OLD.progress AND OLD.progress_at>=json_extract(NEW.meta,'$.encoding_started_at')
        BEGIN
            INSERT OR IGNORE INTO transfer_samples(job_id,phase,at,speed,bytes_done,bytes_total,progress)
            VALUES(NEW.id,'encoding',NEW.progress_at,
                (NEW.progress-OLD.progress)*json_extract(NEW.meta,'$.encoding_duration')/(NEW.progress_at-OLD.progress_at),
                0,0,NEW.progress);
        END;
    """)


def pause_times(c, jid, phase, start, end):
    return [row[0] for row in c.execute(
        "SELECT at FROM transfer_pauses WHERE job_id=? AND phase=? AND at BETWEEN ? AND ? ORDER BY at",
        (jid, phase, start, end))]


def history_window(c, jid, phase, seconds, columns, *, now=None, live=False, minute=0, zoom=None, auto_minute=False):
    columns = max(2, min(400, int(columns)))
    # Independent index lookups. Counting the entire phase for every minute
    # would make browsing a long transfer as expensive as reading it all.
    first, last = c.execute("""
        SELECT (SELECT MIN(at) FROM transfer_samples WHERE job_id=?1 AND phase=?2),
               (SELECT MAX(at) FROM transfer_samples WHERE job_id=?1 AND phase=?2)
    """, (jid, phase)).fetchone()
    if first is None:
        return None
    if auto_minute:
        # Choose from the same indexed bounds as the query, without scanning
        # the entire transfer before every one-minute refresh.
        seconds = 60 if last - first >= 60 else None
        live = live and seconds is not None
    now = time.time() if now is None else now
    end = max(last, now) if live else last
    start = max(first, end - seconds) if seconds else first
    # Page zero is the existing last-minute view. Keep empty minutes and gaps
    # on the same clock, including a partial minute at the oldest edge.
    minutes = max(1, math.ceil((last - first) / 60))
    minute = min(minutes - 1, max(0, minute)) if seconds == 60 and not live else 0
    zoomed = bool(zoom and seconds != 60 and not live and start <= zoom[0] < zoom[1] <= end)
    if minute:
        end = last - minute * 60
        start = max(first, end - 60)
    elif zoomed:
        start, end = zoom
    # Keep the familiar one-minute growth; longer views fit available history
    # instead of reserving a mostly empty future hour to the right.
    if seconds == 60:
        plot_end = end if minute else start + 60
    else:
        plot_end = end if end > start else start + 1
    step = (plot_end - start) / columns
    params = dict(jid=jid, phase=phase, start=start, end=end, step=step, columns=columns)
    rows = c.execute("""
        WITH points AS (
            SELECT at,speed,MIN(:columns-1,CAST((at-:start)/:step AS INTEGER)) AS x
            FROM transfer_samples WHERE job_id=:jid AND phase=:phase AND at BETWEEN :start AND :end
        ), buckets AS (
            SELECT x,MIN(speed) AS low,MAX(speed) AS high,SUM(speed) AS total,COUNT(*) AS count,
                MIN(at) AS first_at,MAX(at) AS last_at FROM points GROUP BY x
        ), lows AS (SELECT x,MIN(speed),at AS low_at FROM points GROUP BY x),
        highs AS (SELECT x,MAX(speed),at AS high_at FROM points GROUP BY x)
        SELECT buckets.*,lows.low_at,highs.high_at FROM buckets
        JOIN lows USING(x) JOIN highs USING(x) ORDER BY x
    """, params).fetchall()
    buckets = [dict(r) for r in rows]
    count = sum(r['count'] for r in buckets)
    peak = max((r['high'] for r in buckets), default=0)
    return dict(start=start, end=end, plot_end=plot_end, step=step, columns=columns, seconds=seconds,
                buckets=buckets, count=count, peak=peak, pauses=pause_times(c, jid, phase, start, end),
                average=sum(r['total'] for r in buckets) / count if count else 0,
                first=first, last=last, minute=minute, minutes=minutes, zoomed=zoomed)


def trend_rate(buckets, index):
    """A display-only local average; raw observations/extrema remain untouched."""
    bucket = buckets[index]
    rate = bucket['total'] / bucket['count']
    if bucket['count'] < 3:
        return rate
    total, weight = rate, 1.0
    for neighbor in (index - 1, index + 1):
        if not 0 <= neighbor < len(buckets):
            continue
        other = buckets[neighbor]
        gap = (bucket['first_at'] - other['last_at'] if neighbor < index
               else other['first_at'] - bucket['last_at'])
        if gap <= 4 and abs(other['x'] - bucket['x']) == 1:
            total += .2 * other['total'] / other['count']
            weight += .2
    return total / weight


def observed_point(c, jid, phase, window, column, speed):
    if not window or not 0 <= column < window['columns']:
        return None
    if not any(b['x'] == column for b in window['buckets']):
        middle = window['start'] + (column + .5) * window['step']
        left = c.execute("""SELECT at,speed,bytes_done,bytes_total FROM transfer_samples
            WHERE job_id=? AND phase=? AND at BETWEEN ? AND ? ORDER BY at DESC LIMIT 1""",
            (jid, phase, window['start'], middle)).fetchone()
        right = c.execute("""SELECT at,speed,bytes_done,bytes_total FROM transfer_samples
            WHERE job_id=? AND phase=? AND at>? AND at<=? ORDER BY at LIMIT 1""",
            (jid, phase, middle, window['end'])).fetchone()
        if left and right and right['at'] - left['at'] <= 4:
            point = dict(min((left, right), key=lambda r: abs(r['at'] - middle)))
            point['nearby'] = True
            return point
        return None
    start = window['start'] + column * window['step']
    boundary = start + window['step']
    # A terminal cell may represent many observations. Choose a real sample
    # closest to the hovered speed; never invent an interpolated timestamp/rate.
    r = c.execute('''SELECT at,speed,bytes_done,bytes_total FROM transfer_samples
        WHERE job_id=? AND phase=? AND at>=? AND at<=? AND (at<? OR ?)
        ORDER BY ABS(speed-?),at DESC LIMIT 1''',
        (jid, phase, start, window['end'], boundary, column == window['columns'] - 1, speed)).fetchone()
    return dict(r) if r else None


def ceiling(value):
    if value <= 0:
        return 1
    scale = 10 ** math.floor(math.log10(value))
    return next(n * scale for n in (1, 2, 5, 10) if n * scale >= value)
