# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 ArtecScanReader contributors
"""Read Artec Studio project files (.a3d + data/) without Artec Studio. See README.md and FORMAT.md."""
from .reader import (CHANNELS, NODE_TYPES, Frame, Node, Project, open_project, parse_geometry, pb_dump, pb_fields,
                     unwrap, wrapping)

__all__ = ["open_project", "Project", "Node", "Frame", "NODE_TYPES", "CHANNELS", "parse_geometry", "pb_dump", "pb_fields",
           "unwrap", "wrapping"]
__version__ = "0.1.0"
