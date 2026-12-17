"""Lightweight package entrypoint: registration only, no heavy imports or I/O."""

from .nodes import DemoImageScaleNode

NODE_CLASS_MAPPINGS = {'ExampleOfflineScale': DemoImageScaleNode}
NODE_DISPLAY_NAME_MAPPINGS = {'ExampleOfflineScale': 'Example Offline Scale'}
__all__ = ["NODE_CLASS_MAPPINGS", "NODE_DISPLAY_NAME_MAPPINGS"]
