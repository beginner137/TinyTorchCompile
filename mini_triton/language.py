"""Syntax markers recognized by the AST frontend, not executable tensor ops."""


def arange(start, end):
    raise RuntimeError('tl.arange is compile-only; use @jit and .compile()')
