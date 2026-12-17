class ScaleValue:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"value": ("INT", {"default": 2, "tooltip": "要翻倍的整数"})}}

    RETURN_TYPES = ("INT",)
    FUNCTION = "run"
    CATEGORY = "Examples"

    def run(self, value):
        return (value * 2,)


NODE_CLASS_MAPPINGS = {"Example Double": ScaleValue}
NODE_DISPLAY_NAME_MAPPINGS = {"Example Double": "整数翻倍"}
