class ScaleValue:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"value": ("INT", {"default": 2, "tooltip": "Integer to double"})}}

    RETURN_TYPES = ("INT",)
    FUNCTION = "run"
    CATEGORY = "Examples"

    def run(self, value):
        return (value * 2,)


NODE_CLASS_MAPPINGS = {"Example Double": ScaleValue}
NODE_DISPLAY_NAME_MAPPINGS = {"Example Double": "Double an integer"}
