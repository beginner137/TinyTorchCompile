"""AST validation and real command-line compilation; no GPU or Triton needed."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from mini_triton import jit
import mini_triton.language as tl
from examples.mini_triton_make_range import make_range
from tiny_torch_compile.triton.frontend.ast_frontend import emit_ttir, FrontendError
from tiny_torch_compile.triton.compiler.backend import CompilationError, run, mini_opt


@jit
def assigned_range():
    start = 0
    end = 64
    values = tl.arange(start, end)
    alias = values
    return alias


@jit
def small_range():
    return tl.arange(0, 8)


@jit
def two_warps():
    return tl.arange(0, 128)


class FrontendTests(unittest.TestCase):
    def test_capture_does_not_execute(self):
        state = []

        def body():
            state.append('executed')
            return tl.arange(0, 64)

        captured = jit(body)
        self.assertEqual(state, [])
        with self.assertRaises(FrontendError):
            captured.compile()
        with self.assertRaises(TypeError):
            captured()
        self.assertEqual(state, [])

    def test_assignments_and_ast(self):
        result = emit_ttir(assigned_range.function)
        self.assertIn('"mini.make_range"', result.ttir)
        self.assertIn('tensor<64xi32>', result.ttir)
        self.assertIn('Assign(', result.ast_dump)
        self.assertEqual(result.elements, 64)

    def test_reject_unsupported_syntax(self):
        bodies = [
            'return tl.arange(0, 64) + 1',
            'for x in range(2):\n        return tl.arange(0, 64)',
            'if True:\n        return tl.arange(0, 64)',
            'return tl.arange(0.0, 64)',
            'return tl.arange(False, 64)',
            'return tl.arange(-1, 64)',
            'return tl.arange(1, 64)',
            'return tl.arange(0, 0)',
            'return tl.arange(0, 2147483648)',
            'return tl.arange(start=0, end=64)',
            'return tl.zeros(64)',
            'return unknown',
            'return 64',
            'return',
            'a, b = 0, 64\n    return tl.arange(a, b)',
            'a = 0\n    a = 1\n    return tl.arange(a, 64)',
            'a = tl.arange(0, 64)\n    return tl.arange(0, 64)',
            'return tl.arange(0, 64)\n    x = 1',
            'tl = 0\n    return tl.arange(0, 64)',
            'def inner():\n        return 0\n    return tl.arange(0, 64)',
            'def inner():\n        return tl.arange(0, 64)\n    return inner',
        ]
        for body in bodies:
            with self.subTest(body=body), patch('inspect.getsource', return_value='def f():\n    ' + body + '\n'):
                with self.assertRaises(FrontendError):
                    emit_ttir(make_range.function)
        for source in ['def f(x):\n    return tl.arange(0, 64)',
                       'async def f():\n    return tl.arange(0, 64)',
                       '@other\ndef f():\n    return tl.arange(0, 64)',
                       'def f() -> int:\n    return tl.arange(0, 64)']:
            with self.subTest(source=source), patch('inspect.getsource', return_value=source):
                with self.assertRaises(FrontendError):
                    emit_ttir(make_range.function)

    def test_source_unavailable(self):
        with patch('inspect.getsource', side_effect=OSError('no source')):
            with self.assertRaisesRegex(FrontendError, 'source is unavailable'):
                emit_ttir(make_range.function)

    def test_no_triton_fallback(self):
        with patch.dict(make_range.function.__globals__, {'tl': object()}):
            with self.assertRaises(FrontendError):
                emit_ttir(make_range.function)

    def test_invalid_layout_and_target(self):
        with self.assertRaisesRegex(ValueError, 'full NVIDIA warps'):
            small_range.compile()
        for size in [0, -1, True, 1.5, 3, 2**32]:
            with self.subTest(size=size), self.assertRaises(ValueError):
                make_range.compile(size_per_thread=size)
        with self.assertRaisesRegex(ValueError, 'sm_80'):
            make_range.compile(target='gfx942')

    def test_end_to_end(self):
        # If compilation tried to execute tl.arange this test would fail.
        with patch.object(tl, 'arange', side_effect=AssertionError('body executed')):
            result = make_range.compile(target='sm_80', size_per_thread=2)
        self.assertIn('"mini.make_range"', result.ttir)
        self.assertIn('"mini_gpu.make_range"', result.ttgir)
        self.assertIn('#mini_gpu.blocked<2, 32, 1>', result.ttgir)
        self.assertIn('gpu.thread_id x', result.thread_ir)
        self.assertIn('!llvm.struct<(i32, i32)>', result.thread_ir)
        self.assertIn('nvvm.read.ptx.sreg.tid.x', result.nvvm)
        self.assertNotIn('gpu.module', result.nvvm)
        self.assertIn('define { i32, i32 } @make_range()', result.llvm_ir)
        self.assertIn('ret { i32, i32 }', result.llvm_ir)
        self.assertIn('.target sm_80', result.ptx)
        self.assertIn('.visible .func', result.ptx)
        self.assertIn('func_retval0[8]', result.ptx)
        self.assertIn('[func_retval0+4]', result.ptx)
        self.assertNotIn('.entry', result.ptx)
        self.assertEqual(result.threads_per_block, 32)

    def test_other_valid_layouts_and_independent_compiles(self):
        with ThreadPoolExecutor(2) as executor:
            results = list(executor.map(lambda f: f.compile(size_per_thread=1),
                                        [assigned_range, two_warps]))
        self.assertEqual([r.threads_per_block for r in results], [64, 128])
        for result in results:
            self.assertIn('!llvm.struct<(i32)>', result.thread_ir)
            self.assertIn('func_retval0[4]', result.ptx)

    def test_cpp_rejects_mismatched_layout(self):
        ttir = emit_ttir(make_range.function).ttir
        with self.assertRaisesRegex(CompilationError, 'exactly one full block'):
            run([mini_opt(), '--mini-to-gpu=size-per-thread=2 num-warps=4'], ttir)

    def test_missing_compiler_is_actionable(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch.dict('os.environ', {'MINI_TRITON_OPT': str(Path(directory) / 'missing')}):
                with self.assertRaisesRegex(CompilationError, 'build.*CMake target'):
                    make_range.compile()


if __name__ == '__main__':
    unittest.main()
