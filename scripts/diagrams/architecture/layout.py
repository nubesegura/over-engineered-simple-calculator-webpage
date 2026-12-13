"""Shared canvas of the architecture page: zones and the slots where a scene may place its nodes.

Every scene draws its own nodes (ids carry a scene prefix), but all scenes share these zones, so a
node is always drawn inside the boundary it really lives in. A zone is shown only while one of its
nodes is visible. CloudFront is a global service; the stacks live in us-east-2 except the
certificate stack (us-east-1). DNS records belong to the DNS repository (other repositories zone).
"""

from typing import Any

SIZE = [1400, 820]
NODE = [200, 56]

ZONES: list[dict[str, Any]] = [
    {"id": "out", "x": 10, "y": 10, "w": 180, "h": 800, "label": "Internet and GitHub"},
    {
        "id": "other",
        "x": 198,
        "y": 10,
        "w": 180,
        "h": 800,
        "label": "Other repositories",
        "inner": True,
    },
    {
        "id": "aws",
        "x": 386,
        "y": 10,
        "w": 1004,
        "h": 800,
        "label": "AWS account of the environment (dev or prod)",
    },
    {
        "id": "glob",
        "x": 398,
        "y": 44,
        "w": 236,
        "h": 560,
        "label": "Global services",
        "inner": True,
    },
    {
        "id": "use2",
        "x": 646,
        "y": 44,
        "w": 734,
        "h": 560,
        "label": "Region us-east-2",
        "icon": "region",
        "inner": True,
    },
    {
        "id": "use1",
        "x": 398,
        "y": 616,
        "w": 982,
        "h": 184,
        "label": "Region us-east-1",
        "icon": "region",
        "inner": True,
    },
]


def _slot(x: int, y: int, w: int) -> dict[str, int]:
    return {"x": x, "y": y, "w": w}


def OUT(y: int) -> dict[str, int]:  # noqa: N802 - slot helpers read like coordinates in the scene files
    """Left column: browser, owner, GitHub."""
    return _slot(18, y, 164)


def OTH(y: int) -> dict[str, int]:  # noqa: N802
    """Resources of other repositories (grey dashed zone)."""
    return _slot(206, y, 164)


def G(y: int) -> dict[str, int]:  # noqa: N802
    """Global services: CloudFront."""
    return _slot(416, y, 200)


def U2(col: int, y: int) -> dict[str, int]:  # noqa: N802
    """Region us-east-2, three columns (0 to 2)."""
    return _slot(664 + 240 * col, y, 200)


def U1(col: int) -> dict[str, int]:  # noqa: N802
    """Region us-east-1, one row, four columns (0 to 3)."""
    return _slot(416 + 240 * col, 700, 200)
