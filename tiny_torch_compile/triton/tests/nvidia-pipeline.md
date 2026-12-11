# NVIDIA device-function lowering: make_range

This is captured output from Homebrew LLVM/MLIR **23.1.5**, with the NVPTX
backend registered, running on an Apple M3 host. The target is NVIDIA A100
(`sm_80`), not the host CPU. No CUDA toolkit or GPU execution is needed to
emit PTX. PTX assembly with `ptxas` and runtime execution were not performed.

From `tiny_torch_compile/triton`, reproduce every stage with:

```bash
python3 tools/lower-make-range-nvidia.py
```

Set `LLVM_BIN` to select a different LLVM installation. An existing configured
`build` directory is required. Generated artifacts go into ignored `build/nvidia`.
The script prints every intermediate file, and verifies the
LLVM IR, the device-function ABI, and the PTX target.

## Exact tool commands from this run

```bash
/opt/homebrew/opt/llvm/bin/mlir-opt --version
/opt/homebrew/opt/llvm/bin/mlir-translate --version
/opt/homebrew/opt/llvm/bin/llc --version
cmake --build build --target mini-triton-opt
build/mini-triton-opt --mini-gpu-to-llvm tests/make_range.mlir -o build/nvidia/01-thread.mlir
/opt/homebrew/opt/llvm/bin/mlir-opt build/nvidia/02-device.mlir '--pass-pipeline=builtin.module(convert-func-to-llvm,gpu.module(convert-gpu-to-nvvm),convert-arith-to-llvm,reconcile-unrealized-casts)' -o build/nvidia/03-nvvm.mlir
/opt/homebrew/opt/llvm/bin/mlir-opt build/nvidia/04-llvm-nvvm.mlir -o /dev/null
/opt/homebrew/opt/llvm/bin/mlir-translate --mlir-to-llvmir build/nvidia/04-llvm-nvvm.mlir -o build/nvidia/05-make_range.ll
/opt/homebrew/opt/llvm/bin/opt -passes=verify -disable-output build/nvidia/05-make_range.ll
/opt/homebrew/opt/llvm/bin/llc -mtriple=nvptx64-nvidia-cuda -mcpu=sm_80 -O2 -filetype=asm build/nvidia/05-make_range.ll -o build/nvidia/06-make_range.ptx
```

## Packaging and conversion decisions

`convert-gpu-to-nvvm` is anchored on `gpu.module` in this installation. Running
it on a plain module containing only `func.func` does not lower `gpu.thread_id`.
The driver wraps the original function in `gpu.module @device` for this pass.
This is module packaging, not an operation lowering pattern.

`convert-func-to-llvm` runs at the outer `builtin.module` level, before the
nested GPU pass. It converts `func.func` and `func.return`, preserving the
literal struct result. No `gpu.func` or kernel annotation is needed: this is an
ordinary device function. A kernel would use a different ABI and cannot preserve
this struct-returning signature as a launchable entry point.

The nested GPU pass converts `gpu.thread_id x` to `nvvm.read.ptx.sreg.tid.x`.
The pipeline also runs `convert-arith-to-llvm` and
`reconcile-unrealized-casts`. Some arithmetic is already converted/folded by the
GPU pass; the explicit arithmetic pass makes the intended final dialect clear.
The default 64-bit index conversion introduces a sign-extension/truncation pair;
the pair preserves the original i32 value and is removed by backend optimization.

Before translation, the driver copies the converted device body into a standalone
`builtin.module` and sets `llvm.target_triple = "nvptx64-nvidia-cuda"`. Translating
the enclosing module directly succeeds but omits the nested device function in
this tool version. The extraction and explicit output checks avoid that trap.
The two packaging steps only change module wrappers, leaving the function body
unchanged. Their deliberately fixture-specific implementation is in
[`compiler/backend.py`](../compiler/backend.py), shared with the Python AST frontend.
The standalone [`tools/lower-make-range-nvidia.py`](../tools/lower-make-range-nvidia.py)
now calls that backend. The captured file-based commands below are equivalent
to the shared backend's stdin/stdout subprocess pipeline.

The original contract still applies: callers use a 1D block of 128 threads.
Each thread `t` returns `{2*t, 2*t+1}`. No launch, host stub, memory store, or
other TTGIR lowering is added. PTX uses `.func`, not `.entry`, and returns both
i32 fields in an eight-byte parameter return area. The backend replaces multiply
by two with a left shift and addition of one with OR because the shifted value
has its low bit clear.

## Generated IR at every stage

### 01-thread.mlir: Per-thread MLIR from the existing MiniTriton pass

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

### 02-device.mlir: Device-module packaging, preserving func.func

```mlir
module {
  gpu.module @device {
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
}
```

### 03-nvvm.mlir: Standard conversion passes: LLVM + NVVM inside gpu.module

```mlir
module {
  gpu.module @device {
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
}
```

### 04-llvm-nvvm.mlir: Standalone device module for translation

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

### 05-make_range.ll: Native LLVM IR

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

### 06-make_range.ptx: NVPTX backend output for sm_80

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

