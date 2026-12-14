import cadquery as cq


def build(params):
    h = params["height"]
    outer_base = params["bottom_diameter"] / 2
    outer_top = params["top_diameter"] / 2
    wall = params["wall_thickness"]
    floor = params["bottom_thickness"]
    rim_height = params["rim_height"]
    rim = params["rim_diameter"] / 2
    if not (0 < wall < outer_base <= outer_top <= rim and 0 < floor < h - rim_height < h):
        raise ValueError("Check wall, base and rim sizes")
    slope = (outer_top - outer_base) / h
    profile = [
        (0, 0), (outer_base, 0),
        (outer_top - slope * rim_height, h - rim_height),
        (rim, h - rim_height), (rim, h),
        (outer_top - wall, h),
        (outer_base + slope * floor - wall, floor),
        (0, floor),
    ]
    return cq.Workplane("XZ").polyline(profile).close().revolve(360, (0, 0), (0, 1))
