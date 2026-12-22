from dataclasses import dataclass


@dataclass(frozen=True)
class Violation:
    track_id: int
    rule: str
    seconds: float
    speed_kmh: float | None = None


def signed_distance(point, line, direction):
    x, y = point
    x1, y1 = line["p1"]["x"], line["p1"]["y"]
    x2, y2 = line["p2"]["x"], line["p2"]["y"]
    if direction in ("bottom-to-top", "top-to-bottom"):
        distance = y - (y1 + (y2 - y1) * (x - x1) / (x2 - x1))
        return distance if direction == "top-to-bottom" else -distance
    distance = x - (x1 + (x2 - x1) * (y - y1) / (y2 - y1))
    return distance if direction == "left-to-right" else -distance


def crossing_time(previous, current, line, direction):
    x0, y0, t0 = previous
    x1, y1, t1 = current
    start = signed_distance((x0, y0), line, direction)
    end = signed_distance((x1, y1), line, direction)
    if start > 0 or end <= 0:
        return None
    fraction = -start / (end - start)
    horizontal = direction in ("bottom-to-top", "top-to-bottom")
    axis = "x" if horizontal else "y"
    position = x0 + (x1 - x0) * fraction if horizontal else y0 + (y1 - y0) * fraction
    bounds = sorted((line["p1"][axis], line["p2"][axis]))
    if bounds[0] <= position <= bounds[1]:
        return t0 + (t1 - t0) * fraction
    return None


class ViolationChecker:
    def __init__(self, line, speed=None, zone=None):
        self.line = line
        self.speed = speed
        self.zone = zone
        self.previous = {}
        self.entry_times = {}
        self.reported = set()
        self.violated_ids = set()

    def check(self, track_id, point, seconds, is_red):
        current = (*point, seconds)
        previous = self.previous.get(track_id)
        self.previous[track_id] = current
        direction = self.line["direction"]
        events = []

        if previous is not None and seconds - previous[2] <= 2:
            crossing = crossing_time(previous, current, self.line, direction)
            if crossing is not None and is_red:
                events.append(Violation(track_id, "red_light", crossing))

            if self.speed:
                entry = crossing_time(previous, current, self.speed["entry"], direction)
                if entry is not None:
                    self.entry_times[track_id] = entry
                exit_time = crossing_time(previous, current, self.speed["exit"], direction)
                if exit_time is not None:
                    entry_time = self.entry_times.pop(track_id, None)
                    if entry_time is not None and exit_time > entry_time:
                        speed = self.speed["distance_m"] / (exit_time - entry_time) * 3.6
                        if speed > self.speed["limit_kmh"]:
                            events.append(Violation(track_id, "speeding", exit_time, round(speed, 1)))
        else:
            self.entry_times.pop(track_id, None)

        if self.zone:
            x, y = point
            if self.zone["x1"] <= x <= self.zone["x2"] and self.zone["y1"] <= y <= self.zone["y2"]:
                events.append(Violation(track_id, "restricted_zone", seconds))

        new_events = [event for event in events if (track_id, event.rule) not in self.reported]
        for event in new_events:
            self.reported.add((track_id, event.rule))
            self.violated_ids.add(track_id)
        return new_events

    def prune(self, seconds):
        expired = [track_id for track_id, position in self.previous.items() if seconds - position[2] > 10]
        for track_id in expired:
            del self.previous[track_id]
            self.entry_times.pop(track_id, None)
