"""Offline-safe V1 node implementation with lazy imports and memory preflight."""

from ._offline_memory import check_allocation


class DemoImageScaleNode:
    @classmethod
    def INPUT_TYPES(cls):
        return {
            "required": {
                "image": ("IMAGE", {"tooltip": "Input image batch [B, H, W, C]"}),
                "width": ("INT", {"default": 512, "min": 16, "max": 8192, "step": 8,
                                   "tooltip": "Target output width in pixels"}),
                "height": ("INT", {"default": 512, "min": 16, "max": 8192, "step": 8,
                                    "tooltip": "Target output height in pixels"}),
                "mode": (["bilinear", "nearest", "bicubic"], {"default": "bilinear",
                                                               "tooltip": "Interpolation mode"}),
            }
        }

    RETURN_TYPES = ("IMAGE",)
    RETURN_NAMES = ("image",)
    FUNCTION = "execute"
    CATEGORY = 'Examples/Offline'

    def execute(self, image, width, height, mode):
        # Lazy-import heavy runtime modules at execution time, never at startup.
        import torch.nn.functional as F

        batch, _, _, channels = image.shape
        elem = image.element_size()
        # Account for transposed input, resized NCHW buffer, and output NHWC buffer.
        additional_bytes = (
            batch * height * width * channels * elem * 2
            + image.numel() * elem
        )
        check_allocation(additional_bytes, image.device, "DemoImageScaleNode.execute")

        nchw = image.movedim(-1, 1)
        kwargs = {"align_corners": False} if mode in ("bilinear", "bicubic") else {}
        resized = F.interpolate(nchw, size=(height, width), mode=mode, **kwargs)
        output = resized.movedim(1, -1).contiguous()
        del nchw, resized
        return (output,)
