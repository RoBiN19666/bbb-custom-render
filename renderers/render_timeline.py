"""Map raw BBB event timestamps onto the published recording timeline.

The raw ``events.xml`` file describes the whole meeting, including time
before recording was started, time after it was stopped and pauses between
recording marks.  BBB publishes only the intervals between pairs of
``RecordStatusEvent`` events, and uses a cumulative offset to compress the
pauses.  The renderers must use the same mapping or chat, participants,
cameras and polls drift away from the published video.
"""

from bisect import bisect_right


UTC_FIELD = "timestampUTC"
MONO_ATTR = "timestamp"
RECORD_STATUS_EVENT = "RecordStatusEvent"


def _as_int(value):
    if value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None


def _event_utc(event):
    return _as_int(event.findtext(UTC_FIELD))


def _event_mono(event):
    return _as_int(event.attrib.get(MONO_ATTR))


class RecordingTimeline:
    """Conversions between raw event time and published recording time."""

    def __init__(self, events):
        self.events = list(events)
        utc_times = [value for value in (_event_utc(e) for e in self.events)
                     if value is not None]
        mono_times = [value for value in (_event_mono(e) for e in self.events)
                      if value is not None]

        self.utc_offset_ms = None
        for event in self.events:
            utc = _event_utc(event)
            mono = _event_mono(event)
            if utc is not None and mono is not None:
                self.utc_offset_ms = utc - mono
                break

        if utc_times and not mono_times:
            self.clock = "utc"
        elif utc_times and self.utc_offset_ms is not None:
            self.clock = "utc"
        elif mono_times:
            self.clock = "mono"
        elif utc_times:
            self.clock = "utc"
        else:
            self.clock = None

        event_times = [self.event_time_ms(event) for event in self.events]
        event_times = [value for value in event_times if value is not None]
        self.first_event_ms = min(event_times) if event_times else None
        self.last_event_ms = max(event_times) if event_times else None

        mark_times = []
        if self.clock is not None:
            mark_times = [
                self.event_time_ms(event)
                for event in self.events
                if event.attrib.get("eventname") == RECORD_STATUS_EVENT
            ]
            mark_times = [value for value in mark_times if value is not None]
            mark_times.sort()

        self.has_marks = bool(mark_times)
        if not mark_times and self.first_event_ms is not None:
            # BBB treats event files without record marks as recorded from
            # the first event to the last event.
            mark_times = [self.first_event_ms]
        if mark_times and len(mark_times) % 2:
            # An unmatched start means recording continued until the last
            # event; this is what the BBB publisher does.
            mark_times.append(self.last_event_ms or mark_times[-1])

        intervals = []
        for index in range(0, max(0, len(mark_times) - 1), 2):
            start = mark_times[index]
            stop = mark_times[index + 1]
            if stop > start:
                intervals.append((start, stop))
        self.intervals = intervals
        self.duration_seconds = sum(stop - start for start, stop in intervals) / 1000.0

        self._spans = []
        published = 0.0
        for start, stop in intervals:
            length = (stop - start) / 1000.0
            self._spans.append((start, stop, published, published + length))
            published += length
        self._starts = [span[0] for span in self._spans]
        self._published_starts = [span[2] for span in self._spans]

        if intervals:
            self.start_ms = intervals[0][0]
            self.stop_ms = intervals[-1][1]
        else:
            self.start_ms = self.first_event_ms
            self.stop_ms = self.last_event_ms

        if self.clock == "utc" and self.start_ms is not None:
            self.start_epoch_ms = self.start_ms
        elif self.start_ms is not None and self.utc_offset_ms is not None:
            self.start_epoch_ms = self.start_ms + self.utc_offset_ms
        else:
            self.start_epoch_ms = None

    def event_time_ms(self, event):
        """Return an event timestamp in the timeline's chosen clock."""

        utc = _event_utc(event)
        mono = _event_mono(event)
        if self.clock == "utc":
            if utc is not None:
                return utc
            if mono is not None and self.utc_offset_ms is not None:
                return mono + self.utc_offset_ms
            return mono
        if self.clock == "mono":
            if mono is not None:
                return mono
            if utc is not None and self.utc_offset_ms is not None:
                return utc - self.utc_offset_ms
            return utc
        return utc if utc is not None else mono

    def to_clock_ms(self, epoch_ms):
        """Convert an epoch-millisecond value (for example a camera filename
        timestamp) into the timeline clock."""

        if epoch_ms is None:
            return None
        if self.clock == "utc":
            return epoch_ms
        if self.utc_offset_ms is not None:
            return epoch_ms - self.utc_offset_ms
        return None

    def _locate(self, ms):
        if not self._spans:
            return None
        index = bisect_right(self._starts, ms) - 1
        if index < 0:
            return None
        return self._spans[index]

    def map_ms(self, ms, inside_only=False, span_only=False):
        """Map raw milliseconds to seconds in the published recording.

        ``inside_only`` admits only timestamps that fall inside a recorded
        interval (used for chat messages and polls).  ``span_only`` admits
        the whole recording span and maps pauses to the boundary (used for
        state changes such as talking).  With neither flag, times before the
        first mark map to 0 and times after the last mark map to the end,
        mirroring BBB's ``translate_timestamp``.
        """

        if ms is None or not self._spans:
            return 0.0 if not (inside_only or span_only) else None
        if span_only and (ms < self.start_ms or ms > self.stop_ms):
            return None
        if ms < self._spans[0][0]:
            return None if inside_only else 0.0
        if ms > self._spans[-1][1]:
            return None if inside_only else self.duration_seconds

        index = bisect_right(self._starts, ms) - 1
        if index < 0:
            return None if inside_only else 0.0
        start, stop, published_start, published_end = self._spans[index]
        if ms <= stop:
            return published_start + (ms - start) / 1000.0
        if inside_only:
            return None
        return published_end

    def map_event_time(self, event, inside_only=False, span_only=False):
        value = self.event_time_ms(event)
        if value is None:
            return None
        return self.map_ms(value, inside_only=inside_only, span_only=span_only)

    def in_recording(self, ms):
        if ms is None or not self._spans:
            return False
        if ms < self.start_ms or ms > self.stop_ms:
            return False
        index = bisect_right(self._starts, ms) - 1
        return index >= 0 and ms <= self._spans[index][1]

    def clip_interval(self, start_ms, end_ms):
        """Clip a raw interval to recorded segments and return published
        intervals.  ``None`` for end_ms means "until the end of recording"."""

        if not self._spans:
            return []
        if start_ms is None:
            start_ms = self.start_ms
        if end_ms is None:
            end_ms = self.stop_ms
        if start_ms is None or end_ms is None or end_ms <= start_ms:
            return []

        result = []
        for raw_start, raw_stop, published_start, _published_end in self._spans:
            overlap_start = max(start_ms, raw_start)
            overlap_stop = min(end_ms, raw_stop)
            if overlap_stop <= overlap_start:
                continue
            start = published_start + (overlap_start - raw_start) / 1000.0
            stop = published_start + (overlap_stop - raw_start) / 1000.0
            if result and abs(result[-1][1] - start) < 1e-6:
                result[-1] = (result[-1][0], stop)
            else:
                result.append((start, stop))
        return result

    def raw_time_for(self, published_seconds):
        """Return the raw timestamp (same clock) for a published time."""

        if published_seconds is None or not self._spans:
            return None
        if published_seconds < 0:
            return None
        index = bisect_right(self._published_starts, published_seconds) - 1
        if index < 0:
            return None
        raw_start, raw_stop, published_start, published_end = self._spans[index]
        if published_seconds > published_end:
            return None
        return raw_start + (published_seconds - published_start) * 1000.0
