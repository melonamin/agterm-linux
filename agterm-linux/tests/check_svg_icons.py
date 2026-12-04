#!/usr/bin/env python3
"""Check that the bundled symbolic SVGs decode and fit GTK's icon viewport."""

import pathlib
import sys
import xml.etree.ElementTree as ET

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

icons = sorted(pathlib.Path(sys.argv[1]).rglob("*-symbolic.svg"))
if not icons:
    raise SystemExit("No bundled symbolic icons found")
for icon in icons:
    try:
        image = GdkPixbuf.Pixbuf.new_from_file(str(icon))
    except GLib.Error as error:
        raise SystemExit(
            "SVG icon decoding failed; install the platform SVG loader "
            f"(Ubuntu/Debian: librsvg2-common): {error}"
        ) from error
    if image.get_width() <= 0 or image.get_height() <= 0:
        raise SystemExit(f"SVG icon has no drawable pixels: {icon}")
    # GTK 4.20 can clip symbolic paths to the intrinsic size before scaling the icon.
    view_box = ET.parse(icon).getroot().get("viewBox")
    if view_box:
        viewport = tuple(map(float, view_box.replace(",", " ").split()))
        intrinsic = (0, 0, image.get_width(), image.get_height())
        if viewport != intrinsic:
            raise SystemExit(f"{icon}: viewBox {view_box!r} must match the intrinsic SVG dimensions")
print(f"OK: decoded all {len(icons)} bundled symbolic SVG icons")
