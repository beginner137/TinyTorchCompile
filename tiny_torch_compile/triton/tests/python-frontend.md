# Python AST to NVIDIA PTX

The example now uses `tl.arange(0, 64)`, as agreed, to preserve full NVIDIA
warps. With two elements per thread this is exactly one 32-thread block.
`tl.arange(0, 8)` is explicitly rejected with these options.

## Build and run

From the repository root, using the installed Homebrew LLVM/MLIR 23.1.5:

```bash
export LLVM_BIN="$(brew --prefix llvm)/bin"
cmake -S tiny_torch_compile/triton -B tiny_torch_compile/triton/build -G Ninja \
  -DMLIR_DIR="$(brew --prefix llvm)/lib/cmake/mlir" \
  -DLLVM_DIR="$(brew --prefix llvm)/lib/cmake/llvm"
cmake --build tiny_torch_compile/triton/build
python3.11 -m examples.mini_triton_make_range
python3.11 -m unittest tiny_torch_compile.triton.tests.test_python_frontend -v
ctest --test-dir tiny_torch_compile/triton/build --output-on-failure
```

`LLVM_BIN` selects a coherent LLVM tool installation; otherwise tools are found
on PATH. `MINI_TRITON_OPT` can override the default local CMake executable.
Python's standard library is sufficient. Run from the repository root so both
Python packages are importable; there is no package installation step yet.
Use Python 3.11 for the project's separate bytecode tracer tests. The new AST
frontend was also tested under Python 3.13 and 3.14.

```python
from mini_triton import jit
import mini_triton.language as tl

@jit
def make_range():
    return tl.arange(0, 64)

result = make_range.compile(target="sm_80", size_per_thread=2)
print(result.ptx)
```

## Updated relevant directory tree

```text
mini_triton/
    __init__.py                  # Public jit import
    language.py                  # Compile-only tl.arange marker
examples/
    __init__.py
    mini_triton_make_range.py    # Runnable user API example
tiny_torch_compile/triton/
    frontend/
        __init__.py
        jit.py                  # Capture function; expose .compile()
        ast_frontend.py         # inspect + AST visitor + textual MiniTTIR
    compiler/
        __init__.py
        backend.py              # Subprocess pipeline and CompilationResult
    include/MiniTriton/
        Conversion/LowerToGPU.h # Pass factory and registration
        Target/TargetInfo.h     # Optional explicit sizePerThread
    lib/Conversion/
        LowerToGPU.cpp          # Existing pass, configurable/registered
        LowerToLLVM.cpp         # Existing per-thread lowering, unchanged
    tools/
        mini-triton-opt.cpp    # Registers MiniTTIR and both existing passes
        lower-make-range-nvidia.py # Original fixture, now shared backend
    tests/
        test_python_frontend.py
        python-frontend.md
        nvidia-pipeline.md
        ...                    # Existing C++ and MLIR tests
    CMakeLists.txt
    build/                     # Ignored build products
```

## Responsibilities and decisions

- `mini_triton/__init__.py` exposes `jit` without importing real Triton.
  `language.py` provides an `arange` marker that raises if executed directly.
- `frontend/jit.py` stores the function object without calling it. `.compile()`
  retrieves its source and invokes the separate frontend/backend layers.
- `frontend/ast_frontend.py` uses `inspect.getsource`, `textwrap.dedent`, and
  `ast.parse`. Its visitor accepts FunctionDef, Assign, Return, Name, Constant,
  Call, and Attribute, and rejects every other body node. Integer locals and
  aliases are resolved in a small symbol table. Calls must resolve to the actual
  `mini_triton.language` module's `arange` marker; no expression is evaluated.
  Emission uses the existing `mini.make_range` definition with i64 bounds and
  a static one-dimensional i32 tensor result. The C++ verifier checks the IR.
- `compiler/backend.py` validates layout options, invokes command-line tools
  with argument lists and stdin/stdout (no shell, global cwd change, or shared
  temporary files), and returns immutable `CompilationResult` data. `.ttir`,
  `.ttgir`, `.thread_ir`, `.nvvm`, `.llvm_ir`, and `.ptx` expose all stages;
  `.ast_dump` and `.threads_per_block` expose the parse tree and caller contract.
- The existing `LowerToGPU` pass is registered as `mini-to-gpu`, with
  `size-per-thread` and `num-warps` options. The Python backend infers the warp
  count from `elements / (32 * size_per_thread)`, requiring an exact division
  and 1..32 full warps. Existing programmatic pass construction retains its
  target-specific defaults. Layout checks also run in the C++ pass.
- The existing TTGIR-to-LLVM pass and NVIDIA conversions are reused. The original
  NVIDIA fixture script now calls the same backend, avoiding two implementations
  of GPU-module wrapping, NVVM conversion, LLVM translation, and PTX generation.
  `func.func` becomes an ordinary device `llvm.func`; no kernel annotation is
  introduced. The converted GPU module is extracted before LLVM translation.

The exact backend command sequence is below. Each command consumes the previous
stage on stdin and produces its result on stdout; the Python code wraps the
thread module before the third command and extracts the device body afterwards.

```bash
build/mini-triton-opt '--mini-to-gpu=size-per-thread=2 num-warps=1'
build/mini-triton-opt --mini-gpu-to-llvm
mlir-opt '--pass-pipeline=builtin.module(convert-func-to-llvm,gpu.module(convert-gpu-to-nvvm),convert-arith-to-llvm,reconcile-unrealized-casts)'
mlir-translate --mlir-to-llvmir
opt -passes=verify -disable-output
llc -mtriple=nvptx64-nvidia-cuda -mcpu=sm_80 -O2 -filetype=asm
```

The `build/mini-triton-opt` path here is relative to `tiny_torch_compile/triton`;
the Python backend resolves it independently of the caller's working directory.
The `opt` command verifies LLVM IR without changing it before `llc` consumes it.

## Limitations and verification

Only synchronous, unannotated, zero-argument functions with one `tl.arange`
operation and one tensor return are supported. Simple integer assignments and
aliases are accepted; reassignment, closure captures, arbitrary globals, nested
functions, control flow, expressions, keyword calls, other decorators, and other
tensor operations are rejected. Source must be retrievable from a Python file;
interactive or dynamically created functions may not work with `inspect`.
Bounds must be signed i32 constants, start must be zero, and the tensor must
cover exactly one block. Only `sm_80` is currently exposed. No padding, masking,
partial warps, runtime arguments, GPU execution, or launch support is added.
The result is a device function returning per-thread values, not a kernel.

The new 10-test Python suite checks actual PTX generation, all result stages,
assignments, alternative valid layouts, concurrent independent compilations,
source errors, missing tools, rejection of unsupported syntax/types/layouts,
no body execution, and no real-Triton fallback. All four CTest tests passed.
The original 13 Python tests pass under their documented Python 3.11; five
bytecode-tracer tests fail on Python 3.14's unsupported opcodes, independently
of this AST frontend. PTX was compiled and LLVM IR verified, but no GPU was run.

## Example AST and generated IR

The following is captured from the real Python example, compiled with the local
LLVM/MLIR 23.1.5 installation. The decorator appears in the AST as metadata;
its expression and the function body are not evaluated by the compiler.

### AST

```text
FunctionDef(
  name='make_range',
  args=arguments(),
  body=[
    Return(
      value=Call(
        func=Attribute(
          value=Name(id='tl', ctx=Load()),
          attr='arange',
          ctx=Load()),
        args=[
          Constant(value=0),
          Constant(value=64)]))],
  decorator_list=[
    Name(id='jit', ctx=Load())])
```

### ttir

```mlir
module {
  func.func @make_range() -> tensor<64xi32> {
    %range = "mini.make_range"() {start = 0 : i64, end = 64 : i64} : () -> tensor<64xi32>
    return %range : tensor<64xi32>
  }
}
```

### ttgir

```mlir
module {
  func.func @make_range() -> tensor<64xi32, #mini_gpu.blocked<2, 32, 1>> {
    %0 = "mini_gpu.make_range"() <{elements_per_lane = 2 : i64, end = 64 : i64, num_warps = 1 : i64, start = 0 : i64}> : () -> tensor<64xi32, #mini_gpu.blocked<2, 32, 1>>
    return %0 : tensor<64xi32, #mini_gpu.blocked<2, 32, 1>>
  }
}
```

### thread_ir

```mlir
module {
  func.func @make_range() -> !llvm.struct<(i32, i32)> {
    %thread_id_x = gpu.thread_id x
    %0 = arith.index_cast %thread_id_x : index to i32
    %c2_i32 = arith.constant 2 : i32
    %1 = arith.muli %0, %c2_i32 : i32
    %c0_i32 = arith.constant 0 : i32
    %2 = arith.addi %1, %c0_i32 : i32
    %c1_i32 = arith.constant 1 : i32
    %3 = arith.addi %1, %c1_i32 : i32
    %4 = llvm.mlir.undef : !llvm.struct<(i32, i32)>
    %5 = llvm.insertvalue %2, %4[0] : !llvm.struct<(i32, i32)> 
    %6 = llvm.insertvalue %3, %5[1] : !llvm.struct<(i32, i32)> 
    return %6 : !llvm.struct<(i32, i32)>
  }
}
```

### nvvm

```mlir
module attributes {llvm.target_triple = "nvptx64-nvidia-cuda"} {
  llvm.func @make_range() -> !llvm.struct<(i32, i32)> {
    %0 = llvm.mlir.undef : !llvm.struct<(i32, i32)>
    %1 = llvm.mlir.constant(1 : i32) : i32
    %2 = llvm.mlir.constant(2 : i32) : i32
    %3 = nvvm.read.ptx.sreg.tid.x : i32
    %4 = llvm.sext %3 : i32 to i64
    %5 = llvm.trunc %4 : i64 to i32
    %6 = llvm.mul %5, %2 : i32
    %7 = llvm.add %6, %1 : i32
    %8 = llvm.insertvalue %6, %0[0] : !llvm.struct<(i32, i32)> 
    %9 = llvm.insertvalue %7, %8[1] : !llvm.struct<(i32, i32)> 
    llvm.return %9 : !llvm.struct<(i32, i32)>
  }
}
```

### llvm_ir

```llvm
; ModuleID = 'LLVMDialectModule'
source_filename = "LLVMDialectModule"
target triple = "nvptx64-nvidia-cuda"

define { i32, i32 } @make_range() {
  %1 = call i32 @llvm.nvvm.read.ptx.sreg.tid.x()
  %2 = sext i32 %1 to i64
  %3 = trunc i64 %2 to i32
  %4 = mul i32 %3, 2
  %5 = add i32 %4, 1
  %6 = insertvalue { i32, i32 } undef, i32 %4, 0
  %7 = insertvalue { i32, i32 } %6, i32 %5, 1
  ret { i32, i32 } %7
}

; Function Attrs: nocallback nofree nosync nounwind speculatable willreturn memory(none)
declare noundef range(i32 0, 1024) i32 @llvm.nvvm.read.ptx.sreg.tid.x() #0

attributes #0 = { nocallback nofree nosync nounwind speculatable willreturn memory(none) }

!llvm.module.flags = !{!0}

!0 = !{i32 2, !"Debug Info Version", i32 3}
```

### ptx

```ptx
//
// Generated by LLVM NVPTX Back-End
//

.version 7.0
.target sm_80
.address_size 64

	// .globl	make_range              // -- Begin function make_range
                                        // @make_range
.visible .func  (.param .align 4 .b8 func_retval0[8]) make_range()
{
	.reg .b32 	%r<4>;

// %bb.0:
	mov.u32 	%r1, %tid.x;
	shl.b32 	%r2, %r1, 1;
	or.b32 	%r3, %r2, 1;
	st.param.b32 	[func_retval0], %r2;
	st.param.b32 	[func_retval0+4], %r3;
	ret;
                                        // -- End function
}
```
