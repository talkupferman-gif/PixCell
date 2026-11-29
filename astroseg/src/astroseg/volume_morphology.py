"""Physical skeleton graphs; no synthetic bridges are painted into cell masks."""

from __future__ import annotations

from itertools import product

import numpy as np
from scipy import ndimage as ndi
from skimage.morphology import skeletonize

from .volume_io import atomic_json


def morphology(
    mask, soma, origin, z_positions, spacing_xy, depth_mode, graph_path=None
):
    mask, soma = np.asarray(mask, bool), np.asarray(soma, bool)
    physical = depth_mode == "optical_3d"
    if depth_mode == "unverified":
        raise ValueError("Physical morphology requires reviewed acquisition depth")
    origin = np.asarray(origin, int)
    if not physical:
        mask, soma = mask.any(0)[None], soma.any(0)[None]
    skeleton = (
        skeletonize(mask, method="lee")
        if mask.shape[0] > 1
        else skeletonize(mask[0])[None]
    )
    points = np.argwhere(skeleton)
    sx, sy = spacing_xy
    if len(points):
        zvalues = (
            np.asarray(z_positions)[points[:, 0] + origin[0]]
            if physical
            else np.zeros(len(points))
        )
        xyz = np.column_stack(
            ((points[:, 2] + origin[2]) * sx, (points[:, 1] + origin[1]) * sy, zvalues)
        )
    else:
        xyz = np.empty((0, 3))
    lookup = {tuple(point): i for i, point in enumerate(points)}
    edges, degrees, length = [], np.zeros(len(points), int), 0.0
    soma_nodes = soma[tuple(points.T)] if len(points) else np.zeros(0, bool)
    offsets = [
        delta
        for delta in product((-1, 0, 1), repeat=3)
        if delta != (0, 0, 0) and delta > (0, 0, 0)
    ]
    for i, point in enumerate(points):
        for delta in offsets:
            j = lookup.get(tuple(point + delta))
            if j is not None:
                distance = float(np.linalg.norm(xyz[i] - xyz[j]))
                edges.append([i, j, distance])
                degrees[i] += 1
                degrees[j] += 1
                if not (soma_nodes[i] and soma_nodes[j]):
                    length += distance
    junctions = np.zeros_like(skeleton)
    if len(points):
        junctions[tuple(points[(degrees > 2) & ~soma_nodes].T)] = True
    branches = int(ndi.label(junctions, np.ones((3, 3, 3)))[1])
    components = int(ndi.label(skeleton, np.ones((3, 3, 3)))[1])
    sholl = []
    soma_points = np.argwhere(soma)
    if len(soma_points):
        center_z = (
            float(np.mean(np.asarray(z_positions)[soma_points[:, 0] + origin[0]]))
            if physical
            else 0.0
        )
        center = np.array(
            [
                (soma_points[:, 2].mean() + origin[2]) * sx,
                (soma_points[:, 1].mean() + origin[1]) * sy,
                center_z,
            ]
        )
        radii = np.linalg.norm(xyz - center, axis=1)
        for radius in (
            np.arange(5.0, float(radii.max()) + 1e-6, 5.0) if len(radii) else []
        ):
            crossings = sum(
                (radii[a] < radius <= radii[b]) or (radii[b] < radius <= radii[a])
                for a, b, _ in edges
            )
            sholl.append({"radius_um": float(radius), "intersections": int(crossings)})
    volume = None
    if physical and len(z_positions) > 1 and len(soma_points):
        z = np.asarray(z_positions, float)
        # Midpoint slab thickness, endpoint half-spacing convention documented in graph.
        thickness = np.diff(
            np.r_[
                z[0] - (z[1] - z[0]) / 2,
                (z[:-1] + z[1:]) / 2,
                z[-1] + (z[-1] - z[-2]) / 2,
            ]
        )
        volume = float(
            (soma.sum((1, 2)) * thickness[origin[0] : origin[0] + soma.shape[0]]).sum()
            * sx
            * sy
        )
    graph = {
        "schema_version": 1,
        "coordinates": "physical_xyz_um",
        "depth_mode": depth_mode,
        "nodes_xyz_um": xyz.tolist(),
        "node_is_soma": soma_nodes.tolist(),
        "edges": edges,
        "edge_kind": "observed_skeleton",
        "soma_thickness_convention": "midpoint slabs; endpoints use nearest interval",
        "sholl": sholl,
        "inferred_identity_links": "See links.csv; no missing branch geometry is invented",
    }
    if graph_path:
        atomic_json(graph_path, graph)
    import json

    return {
        "soma_volume_um3": volume,
        "process_length_um": length,
        "branch_points": branches,
        "components": components,
        "sholl_json": json.dumps(sholl),
    }
