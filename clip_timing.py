"""Conservative, read-only timing correction for finalized MP4 segments.

A backwards clock step can leave a run of successive packets just one tick
apart. Only change the run's sample delta and dependent duration fields.
All offsets and payloads remain identical, including for HTTP byte ranges.
"""
import os
import stat
import struct


class Unsupported(ValueError):
    pass


def require(condition):
    if not condition:
        raise Unsupported()


def boxes(data, start, end):
    """Payload bounds for the segmenter's ordinary 32-bit MP4 boxes."""
    for _ in range(128):
        if start == end:
            return
        require(start + 8 <= end)
        size, name = struct.unpack_from('>I4s', data, start)
        require(8 <= size <= end - start)
        yield name, start + 8, start + size
        start += size
    raise Unsupported()


def child(data, parent, name):
    matches = [(lo, hi) for tag, lo, hi in boxes(data, *parent) if tag == name]
    require(len(matches) == 1)
    return matches[0]


def uint(data, area, offset):
    start, end = area
    require(start + offset + 4 <= end)
    return struct.unpack_from('>I', data, start + offset)[0]


def cadence(data, table, scale, ticks):
    """Estimate a local period independently on both sides of one collapse."""
    stts = child(data, table, b'stts')
    count = uint(data, stts, 4)
    require(uint(data, stts, 0) == 0 and 3 <= count <= 100_000)
    require(stts[1] - stts[0] == 8 + 8 * count)
    samples = elapsed = 0
    run = None
    for index, (n, delta) in enumerate(struct.iter_unpack('>II', data[stts[0]+8:stts[1]])):
        require(n and delta)
        if delta == 1 and n >= 8:
            require(run is None)
            run = (stts[0] + 12 + index * 8, samples, elapsed, n)
        samples += n
        elapsed += n * delta
    require(run and elapsed == ticks and samples == uint(data, child(data, table, b'stsz'), 8))
    offset, before, clock, length = run
    after = samples - length - before
    require(min(before, after) >= 16 and min(clock, ticks-clock-length) >= scale)
    left, right = clock / before, (ticks-clock-length) / after
    require(abs(left-right) <= .05 * min(left, right))
    period = round((ticks-length) / (samples-length))
    require(period >= 20 and .005 <= period/scale <= .2)
    extra = length * (period-1)
    require(.5 <= extra/scale <= 10)
    return offset, period, extra, clock/scale


def track(data, area, movie_scale):
    mdia = child(data, area, b'mdia')
    kind = uint(data, child(data, mdia, b'hdlr'), 8).to_bytes(4, 'big')
    table = child(data, child(data, mdia, b'minf'), b'stbl')
    # Reordered pictures and nontrivial edits need different timing rules.
    require(not any(tag == b'ctts' for tag, _, _ in boxes(data, *table)))
    mdhd = child(data, mdia, b'mdhd')
    tkhd = child(data, area, b'tkhd')
    edits = child(data, child(data, area, b'edts'), b'elst')
    require(all(uint(data, box, 0) >> 24 == 0 for box in (tkhd, mdhd, edits)))
    scale, ticks = uint(data, mdhd, 12), uint(data, mdhd, 16)
    require(scale > 0)
    offset, period, extra, position = cadence(data, table, scale, ticks)
    count = uint(data, edits, 4)
    require(count in (1, 2) and edits[1]-edits[0] == 8 + count*12)
    delay = 0
    if count == 2:
        require(uint(data, edits, 12) == 0xffffffff and uint(data, edits, 16) == 65536)
        delay = uint(data, edits, 8)
    last = 8 + 12*(count-1)
    require(uint(data, edits, last+4) == 0 and uint(data, edits, last+8) == 65536)
    length = uint(data, edits, last)
    old = uint(data, tkhd, 20)
    require(abs(length - ticks * movie_scale / scale) <= 1 and abs(old-length-delay) <= 1)
    added = round(extra * movie_scale / scale)
    edits_list = [(offset, period), (mdhd[0]+16, ticks+extra),
                  (tkhd[0]+20, old+added), (edits[0]+last, length+added)]
    return kind, old, old+added, position + delay/movie_scale, edits_list


def needs_check(wall, seconds):
    return .4 <= wall-seconds <= 10.4


def correction(path, mtime, size, seconds, audio, finalized):
    """Return (duration, byte patches) or the original for ambiguous evidence."""
    try:
        number = int(path.stem[-6:])
        require(number > 0)
        previous = path.with_name(f'{path.name[:-10]}{number-1:06d}.mp4')
        prev = previous.stat(follow_symlinks=False)
        wall = mtime - prev.st_mtime
        # Most clips exit here. A delay alone is never enough to fill a gap.
        require(stat.S_ISREG(prev.st_mode) and prev.st_nlink == 1 and needs_check(wall, seconds))
        require(finalized(previous, prev.st_mtime, prev.st_size))
        with path.open('rb') as stream:
            current = os.fstat(stream.fileno())
            require((current.st_mtime, current.st_size) == (mtime, size))
            # Only the local recorder's fast-start MP4 layout is supported.
            header = stream.read(4096)
            _, lo, hi = next(b for b in boxes(header, 0, size) if b[0] == b'moov')
            require(hi <= 4*1024*1024)
            data = memoryview(header[:hi] + stream.read(max(0, hi-len(header))))
            require(len(data) == hi)
        mvhd = child(data, (lo, hi), b'mvhd')
        scale = uint(data, mvhd, 12)
        require(scale and uint(data, mvhd, 0) == 0)
        areas = [(a, b) for tag, a, b in boxes(data, lo, hi) if tag == b'trak']
        require(len(areas) == (2 if audio else 1))
        tracks = [track(data, area, scale) for area in areas]
        require(sorted(t[0] for t in tracks) == ([b'soun',b'vide'] if audio else [b'vide']))
        duration = max(t[2] for t in tracks)
        require(max(t[1] for t in tracks) == uint(data, mvhd, 16))
        require(abs(duration/scale-wall) <= .35)
        patches = [(mvhd[0]+16, duration)]
        for _, old, new, when, changes in tracks:
            require(abs(when-tracks[0][3]) <= .25 and abs(new-duration) <= .25*scale)
            require(abs((new-old) - (tracks[0][2]-tracks[0][1])) <= .2*scale)
            patches.extend(changes)
        return duration/scale, tuple(sorted((off, struct.pack('>I', value)) for off,value in patches))
    except (OSError, ValueError, struct.error, StopIteration):
        return seconds, ()


def patch_range(block, start, patches):
    """Overlay only bytes requested, even for a range splitting a field."""
    end = start + len(block)
    if not patches or start >= patches[-1][0] + 4:
        return block
    result = bytearray(block)
    for offset, value in patches:
        a, b = max(start, offset), min(end, offset + len(value))
        if a < b:
            result[a-start:b-start] = value[a-offset:b-offset]
    return bytes(result)
