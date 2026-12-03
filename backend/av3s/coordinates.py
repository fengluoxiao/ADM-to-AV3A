# SPDX-License-Identifier: BSD-3-Clause
# Copyright (c) 2018-2019 EBU ADM Renderer Authors. All rights reserved.
# Adapted to a dependency-free point conversion; see licenses/EBU-ADM-Renderer.txt.
"""ADM polar-to-Cartesian conversion, ITU-R BS.2127-0 section 10.

The Cartesian ADM room is not a unit sphere. Reference:
https://github.com/ebu/ebu_adm_renderer/blob/master/ear/core/objectbased/conversion.py
"""
import math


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
