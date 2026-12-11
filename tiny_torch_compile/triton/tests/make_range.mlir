// Run: build/mini-triton-opt --mini-gpu-to-llvm tests/make_range.mlir
// Launch contract: 128 threads in x, 1 in y and z; two elements per thread.
#blocked = #mini_gpu.blocked<2, 32, 4>
module {
  func.func @make_range() -> tensor<256xi32, #blocked> {
    %range = "mini_gpu.make_range"() {
      start = 0 : i64, end = 256 : i64,
      num_warps = 4 : i64, elements_per_lane = 2 : i64
    } : () -> tensor<256xi32, #blocked>
    return %range : tensor<256xi32, #blocked>
  }
}
