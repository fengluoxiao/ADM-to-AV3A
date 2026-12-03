# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2018-2019 EBU ADM Renderer Authors. All rights reserved.
# Adapted to a dependency-free point conversion; see licenses/EBU-ADM-Renderer.txt.
"""ADM polar-to-Cartesian conversion, ITU-R BS.2127-0 section 10.

The Cartesian ADM room is not a unit sphere. Reference:
https://github.com/ebu/ebu_adm_renderer/blob/master/ear/core/objectbased/conversion.py
"""
import math
from dataclasses import replace


def adm_cartesian(azimuth, elevation, distance=1.):
    if not all(math.isfinite(v) for v in (azimuth, elevation, distance)) or not (
            -180 <= azimuth <= 180 and -90 <= elevation <= 90 and 0 <= distance <= 1):
        raise ValueError('ADM 极坐标超出支持范围。')
    a = abs(azimuth)
    if a <= 30:
        lo, hi, p0, p1 = 0, 30, (0, 1), (-1, 1)
    elif a <= 110:
        lo, hi, p0, p1 = 30, 110, (-1, 1), (-1, -1)
    else:
        lo, hi, p0, p1 = 110, 250, (-1, -1), (1, -1)
    mid = (lo + hi) / 2
    gain = .5 + .5 * math.tan(math.radians(a - mid)) / math.tan(math.radians((hi - lo) / 2))
    gain = min(1., max(0., gain))
    t = math.atan2(gain, 1 - gain) * 2 / math.pi
    if abs(elevation) > 30:
        el = 45 + 45 * (abs(elevation) - 30) / 60
        z = math.copysign(distance, elevation)
        radius = distance * math.tan(math.radians(90 - el))
    else:
        z = math.tan(math.radians(elevation * 1.5)) * distance
        radius = distance
    x = (p0[0] + (p1[0] - p0[0]) * t) * radius
    y = (p0[1] + (p1[1] - p0[1]) * t) * radius
    return (-x if azimuth < 0 else x), y, z


def sphere_to_adm(point):
    """Map a normalized MPEG-H direction to ADM room coordinates."""
    radius = math.hypot(point.x, point.y, point.z)
    if radius > 1 + 1e-6:
        raise ValueError('MPEG-H 球面坐标半径超出归一化范围。')
    azimuth = math.degrees(math.atan2(-point.x, point.y))
    elevation = math.degrees(math.asin(max(-1., min(1., point.z / radius)))) if radius else 0.
    xyz = adm_cartesian(azimuth, elevation, min(1., radius))
    return replace(point, x=xyz[0], y=xyz[1], z=xyz[2])


def mpegh_target_mapping(codec):
    """Describe target coordinates separately from decoded source coordinates."""
    room = codec in ('ac4', 'eac3')
    return dict(source_coordinate_system='mpeg_h_unit_sphere',
                target_coordinate_system='adm_room' if room else 'avs3_cartesian_sphere',
                coordinate_conversion='ITU-R BS.2127-0 section 10' if room else 'preserve normalized spherical direction',
                negative_height='project to horizontal' if codec == 'eac3' else 'preserve signed Z',
                layout_policy='preserve per-signal positions; no forced 7.1.2 bed',
                extent='isotropic size approximation; source spread is not lossless',
                position_quantization='native JOC/OAMD' if codec == 'eac3' else 'X/Y 1/62; Z 1/15' if codec == 'ac4' else 'X/Y/Z 8/6/4 bits')


def scene_for_codec(scene, codec):
    """Convert sphere scenes before AC-4 clustering and metadata sampling.

    AVS3 uses geometric Cartesian directions. JOC converts to ADM while
    creating its native ADM input. Ordinary ADM/JSONL already uses ADM axes.
    """
    if scene.coordinate_system != 'mpeg_h_unit_sphere' or codec != 'ac4':
        return scene
    if scene.evaluator:
        def evaluate(sample):
            return [sphere_to_adm(point) for point in scene.at(sample)]
        return replace(scene, evaluator=evaluate, coordinate_system='adm')
    return replace(scene, frames=[[sphere_to_adm(p) for p in frame] for frame in scene.frames],
                   coordinate_system='adm')
