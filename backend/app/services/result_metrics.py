from app.models.result import Result


def dnf_distance_and_pace(result: Result | None) -> tuple[float | None, float | None]:
    """Display a DNF's actual distance, even if validation stored the group target.
    Older results or manual entries without a measurement use the stored distance.
    Read-time calculation also covers results later marked DNF by a moderator.
    """
    if result is None:
        return None, None
    distance = result.measured_distance_km
    if distance is None or distance <= 0:
        distance = result.distance_km
    if distance <= 0:
        return None, None
    pace = result.duration_seconds / distance if result.duration_seconds > 0 else None
    return distance, pace
