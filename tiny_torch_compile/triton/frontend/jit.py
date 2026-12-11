"""Capture a function and expose explicit compilation; never execute its body."""
import inspect
from .ast_frontend import emit_ttir
from ..compiler.backend import compile_ttir


class JITFunction:
    def __init__(self, function):
        if not inspect.isfunction(function):
            raise TypeError('@jit requires a Python function')
        self.function = function
        self.__name__ = function.__name__
        self.__doc__ = function.__doc__

    def compile(self, *, target='sm_80', size_per_thread=2):
        frontend = emit_ttir(self.function)
        return compile_ttir(frontend, target=target, size_per_thread=size_per_thread)

    def __call__(self, *args, **kwargs):
        raise TypeError('MiniTriton has no runtime execution; use .compile()')


def jit(function):
    return JITFunction(function)
