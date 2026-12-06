"""Render assets/AppIcon.icns and the web UI icon from assets/icon-1024.png.

assets/icon-1024.png is a 1024x1024 render of assets/icon.svg. On macOS you
can also build the .icns with Apple's iconutil from an .iconset folder.
"""
import os

from PIL import Image

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
src = Image.open(os.path.join(ROOT, "assets", "icon-1024.png")).convert("RGBA")
src.save(os.path.join(ROOT, "assets", "AppIcon.icns"))
src.resize((128, 128), Image.LANCZOS).save(os.path.join(ROOT, "storagelens", "ui", "icon.png"), optimize=True)
print("wrote assets/AppIcon.icns and storagelens/ui/icon.png")
