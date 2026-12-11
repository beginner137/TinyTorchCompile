"""Run from the repository root: python3 -m examples.mini_triton_make_range."""
from mini_triton import jit
import mini_triton.language as tl


@jit
def make_range():
    return tl.arange(0, 64)


if __name__ == '__main__':
    result = make_range.compile(target='sm_80', size_per_thread=2)
    print(result.ptx)
