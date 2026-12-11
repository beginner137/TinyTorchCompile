# MiniTriton tests

The [Python frontend walkthrough](python-frontend.md) contains the `@jit` API,
build/run commands, AST dump, and all IR stages from Python source to `sm_80`
PTX. Its end-to-end tests are included in CTest as `python_frontend`.

From the repository root:

```bash
cmake --build tiny_torch_compile/triton/build
ctest --test-dir tiny_torch_compile/triton/build --output-on-failure
```

`TTIROpsTest.cpp` loads `elementwise.mlir`, verifies the complete masked
`(x * y + 1)^2` kernel, and checks a print/parse round trip. It also tests valid
scalar memory operations, invalid operands and attributes, and memory effects.
Tests use explicit failures rather than C++ assertions, so they run in Release
builds too. They require neither a GPU nor the Python Triton package.

`BlockedLayoutTest.cpp` checks that a `blocked<2, 32, 4>` layout maps all
warp/lane/slot combinations to 256 distinct indices in `[0, 256)`.
Run only this test from the repository root:

```bash
cmake --build tiny_torch_compile/triton/build --target blocked_layout_test
ctest --test-dir tiny_torch_compile/triton/build -R '^blocked_layout$' --output-on-failure
```

## TTGIR-to-LLVM range lowering

From `tiny_torch_compile/triton`:

```bash
cmake --build build
build/mini-triton-opt --mini-gpu-to-llvm tests/make_range.mlir
ctest --test-dir build --output-on-failure
```

The registered `mini-gpu-to-llvm` pass currently lowers only
`mini_gpu.make_range`. It accepts static 1D `i32` tensors with a blocked
encoding and exactly `sizePerThread * threadsPerWarp * warpsPerCTA` elements.
All layout factors must be positive and their product must fit signed `i32`.
The range must start at zero and end at the tensor length; the operation's
`num_warps` and `elements_per_lane` attributes must agree with the encoding.
Unsupported tensor types, ranges, and other TTGIR operations fail conversion.

Each tensor becomes an LLVM literal struct with `sizePerThread` `i32` fields.
Thread `t` computes field `s` as `t * sizePerThread + s`, using the existing
indexing and packing helpers. The caller must launch a 1D block with
`blockDim = (threadsPerWarp * warpsPerCTA, 1, 1)`; this pass does not create
or validate launches. For `blocked<2, 32, 4>`, 128 threads collectively cover
256 elements, and each thread returns `!llvm.struct<(i32, i32)>`.

Function signatures and returns are converted together so returned tensors
remain well typed. GPU, Arith, and LLVM operations with legal operand/result
types remain in the output. This is intermediate MLIR, not executable LLVM IR;
GPU intrinsic, arithmetic, and function-to-LLVM lowering are future steps.
Calls and other function control flow are outside this minimal pass.

`LowerToLLVMTest.cmake` checks the generated indices and packing, reparses the
output, and checks rejection of short/long/dynamic/multidimensional shapes,
unsupported element types, missing/zero/overflowing layouts, invalid range
bounds, conflicting attributes, and `mini_gpu.splat`.

## NVIDIA device-function pipeline

With the installed LLVM tools on `PATH`, run from `tiny_torch_compile/triton`:

```bash
python3 tools/lower-make-range-nvidia.py
```

This runs the existing MiniTriton pass, standard MLIR conversions including
`convert-gpu-to-nvvm`, LLVM IR translation, and NVPTX code generation for `sm_80`.
It preserves the struct return and emits a device function rather than a kernel.
See [the NVIDIA walkthrough](nvidia-pipeline.md) for exact commands, all generated
IR stages, module packaging requirements, and validation details.

## TTIR contracts

- `!mini.ptr<T>` points to an integer or floating-point scalar `T`.
- `mini.get_program_id` returns an `i32` program index for axis 0, 1, or 2.
- `mini.make_range` produces a nonempty static 1D `i32` tensor for `[start, end)`.
  Its length must equal `end - start`, and every generated value must fit `i32`.
- `mini.splat` broadcasts a numeric or pointer scalar to a nonempty static 1D
  tensor with the same element type.
- `mini.addptr` adds signed `i32` or `i64` offsets measured in **elements**.
  Pointer and offset operands must both be scalars or tensors with equal shapes.
  The result preserves the pointer type. Broadcast scalar pointers with `splat`
  before adding tensor offsets.
- `mini.load(ptr, mask, other)` reads only active lanes and returns `other` for
  masked-off lanes. `mini.store(ptr, value, mask)` writes only active lanes.
  Masks have `i1` elements; pointer, mask, and value shapes must match. Loaded or
  stored elements must match the pointee type, and `other` must have exactly the
  load result type. Masks and load fallbacks are mandatory in this initial API.
  Scalar operands are supported as well as nonempty static 1D tensors.
- Tensor encodings are rejected at this TTIR stage. No GPU layout is assigned.

Constants, index multiplication/addition, comparisons, and floating-point
arithmetic use `arith.constant`, `arith.muli`, `arith.addi`, `arith.cmpi`,
`arith.mulf`, and `arith.addf`. There are no duplicate MiniTriton arithmetic ops.

Loads declare a read effect and stores declare a write effect; neither is marked
pure. The other TTIR operations are pure. These tests validate representation
and verifier behavior, not runtime memory safety or GPU execution. GPU lowering
for the newly added operations is intentionally outside this change.
