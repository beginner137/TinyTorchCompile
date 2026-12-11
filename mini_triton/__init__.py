"""Public API for the educational MiniTriton compiler (no Triton dependency)."""
from tiny_torch_compile.triton.frontend.jit import jit

__all__ = ['jit']
