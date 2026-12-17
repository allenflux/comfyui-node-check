"""Preflight additional working memory before large allocations."""


class MemoryBudgetExceeded(RuntimeError):
    """Raised when an operation exceeds the current RAM or VRAM safety budget."""


def tensor_bytes(tensor) -> int:
    return int(tensor.numel() * tensor.element_size())


def check_allocation(required_bytes: int, device, operation: str) -> None:
    """Verify additional RAM/VRAM headroom before allocating large buffers."""
    if required_bytes <= 0:
        return
    import torch
    from comfy import memory_management, model_management

    target = torch.get_default_device() if device is None else torch.device(device)
    if target.type == "cpu":
        memory_management.check_cpu_allocation(required_bytes, target, operation)
        return
    if target.type == "meta":
        return
    if target.type == "mps":
        memory_management.check_cpu_allocation(required_bytes, torch.device("cpu"), operation)
        if not hasattr(torch.mps, "recommended_max_memory"):
            return
        available = torch.mps.recommended_max_memory() - torch.mps.driver_allocated_memory()
    else:
        available = model_management.get_free_memory(target)
    available = max(0, int(available))
    # Reserve 10% headroom for allocator rounding and neighboring graph buffers.
    budget = available - available // 10
    if required_bytes > budget:
        raise MemoryBudgetExceeded(
            f"{operation} needs {required_bytes / 2**20:.1f} MiB of additional memory on "
            f"{target}, but the available budget is {budget / 2**20:.1f} MiB. "
            "Reduce image dimensions, batch size, or frame count and try again."
        )
