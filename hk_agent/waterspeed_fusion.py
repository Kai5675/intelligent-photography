"""Waterspeed controls layered on the Coach renderer and LMH Basic policy."""

from dataclasses import dataclass
from math import atan2, degrees, hypot, isfinite

from hk_agent.core import Composition, Config
from lmh.agent_tools import goal_to_actions


@dataclass(frozen=True)
class PoseError:
    azimuth: float
    height: float
    radius: float


def difference(current, target, pivot):
    """Signed change from one world position to another about the subject."""
    cx, cy = current[0] - pivot[0], current[1] - pivot[1]
    tx, ty = target[0] - pivot[0], target[1] - pivot[1]
    r_current, r_target = hypot(cx, cy), hypot(tx, ty)
    if min(r_current, r_target) <= 1e-6:
        raise ValueError("Horizontal orbit requires a nonzero subject radius")
    heading = degrees(atan2(ty, tx) - atan2(cy, cx))
    return PoseError((heading + 180) % 360 - 180, target[2] - current[2], r_target - r_current)


def within_pose_tolerance(error):
    return abs(error.azimuth) <= 8 and abs(error.height) <= .20 and abs(error.radius) <= .20


def composition_error(current: Composition, target: Composition):
    if current.subject != target.subject:
        raise ValueError("The composition measurements must describe the same subject")
    return {
        "center": max(abs(a - b) for a, b in zip(current.center, target.center)),
        "height_ratio": abs(current.height_ratio - target.height_ratio),
    }


def composition_passes(current, target, config):
    errors = composition_error(current, target)
    limits = config.composition_limits(target.height_ratio)
    return all(errors[name] <= limits[name] + 1e-9 for name in config.requirements)


def basic_motion(current, target, config: Config):
    if composition_passes(current, target, config):
        return None
    result = goal_to_actions(
        target.goal(), list(current.center), current.height_ratio,
        max_actions=1, explain=True, **config.translator_options(),
    )
    if result["status"] != "ok" or len(result["actions"]) != 1:
        raise ValueError(result.get("reason") or "LMH did not produce one supported action")
    return result["actions"][0]


def geometry_candidates(error):
    """Offer one-axis improvements in order, so framing can rule out a candidate."""
    for name, residual, limit, epsilon, unit in (
        ("orbit", error.azimuth, 45, .05, "degree"),
        ("elevate", error.height, .75, .005, "scene_unit"),
        ("radial", error.radius, .50, .005, "scene_unit"),
    ):
        if not isfinite(residual):
            raise ValueError("Camera residual is not finite")
        if abs(residual) > epsilon:
            yield {"name": name, "value": max(-limit, min(limit, residual)), "unit": unit}


def accepts_motion(before, after, name):
    """A geometric action must improve its own axis without reversing another."""
    pairs = {
        "orbit": (before.azimuth, after.azimuth),
        "elevate": (before.height, after.height),
        "radial": (before.radius, after.radius),
    }
    for axis, (old, new) in pairs.items():
        if axis == name:
            if abs(new) >= abs(old) - 1e-6:
                return False
        elif abs(new) > abs(old) + 1e-4:
            return False
    return True
