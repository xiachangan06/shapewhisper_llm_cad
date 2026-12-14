import cadquery as cq


def build(params):
    brim_diameter = params["brim_diameter"]
    brim_height = params["brim_height"]
    cone_height = params["cone_height"]
    base_diameter = params["base_diameter"]
    ball_radius = params["ball_radius"]
    overlap = 2.0
    top_radius = 6.0
    if not 2 * top_radius < base_diameter < brim_diameter:
        raise ValueError("Expected top diameter < base diameter < brim diameter")
    if min(brim_height, cone_height) <= overlap or ball_radius <= 0:
        raise ValueError("Invalid height or radius")

    z_base = brim_height - overlap
    z_center = z_base + cone_height
    brim = cq.Workplane("XY").circle(brim_diameter / 2).extrude(brim_height)
    body = cq.Solid.makeCone(base_diameter / 2, top_radius, cone_height, pnt=(0, 0, z_base))
    ball = cq.Workplane("XY").sphere(ball_radius).translate((0, 0, z_center))
    return brim.union(body).union(ball)
