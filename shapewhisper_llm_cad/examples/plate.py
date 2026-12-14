"""Trusted parametric plate used by storage checks; all dimensions are mm."""

import cadquery as cq


def build(params):
    length = params["length"]
    width = params["width"]
    thickness = params["thickness"]
    hole_diameter = params["hole_diameter"]
    if min(length, width, thickness, hole_diameter) <= 0:
        raise ValueError("All plate dimensions must be positive")
    if hole_diameter >= min(length, width):
        raise ValueError("The hole must fit completely inside the plate")
    return (
        cq.Workplane("XY")
        .box(length, width, thickness)
        .faces(">Z")
        .workplane()
        .hole(hole_diameter)
    )
