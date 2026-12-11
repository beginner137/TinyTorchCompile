execute_process(COMMAND "${OPT}" --mini-gpu-to-llvm "${SOURCE}"
    RESULT_VARIABLE result OUTPUT_VARIABLE output ERROR_VARIABLE error)
if(NOT result EQUAL 0)
    message(FATAL_ERROR "Lowering failed: ${error}")
endif()
foreach(expected "!llvm.struct<(i32, i32)>" "gpu.thread_id x" "arith.index_cast"
                 "arith.constant 2 : i32" "arith.muli %0, %c2_i32"
                 "arith.addi %1, %c0_i32" "arith.addi %1, %c1_i32"
                 "llvm.insertvalue %2, %4[0]" "llvm.insertvalue %3, %5[1]"
                 "return %6 : !llvm.struct<(i32, i32)>")
    string(FIND "${output}" "${expected}" position)
    if(position EQUAL -1)
        message(FATAL_ERROR "Missing ${expected} in:\n${output}")
    endif()
endforeach()
if(output MATCHES "mini_gpu|tensor<|unrealized_conversion_cast")
    message(FATAL_ERROR "Unconverted operations or types:\n${output}")
endif()
# Reparse and verify the generated module independently.
file(WRITE "${WORK}/make_range.lowered.mlir" "${output}")
execute_process(COMMAND "${OPT}" "${WORK}/make_range.lowered.mlir"
    RESULT_VARIABLE result OUTPUT_QUIET ERROR_VARIABLE error)
if(NOT result EQUAL 0)
    message(FATAL_ERROR "Generated IR failed verification: ${error}")
endif()

file(READ "${SOURCE}" input)
function(reject name from to)
    string(REPLACE "${from}" "${to}" invalid "${input}")
    file(WRITE "${WORK}/make_range.${name}.mlir" "${invalid}")
    execute_process(COMMAND "${OPT}" --mini-gpu-to-llvm "${WORK}/make_range.${name}.mlir"
        RESULT_VARIABLE result OUTPUT_QUIET ERROR_VARIABLE error)
    if(result EQUAL 0 OR NOT error MATCHES "requires|must match|failed to legalize")
        message(FATAL_ERROR "Expected conversion rejection for ${name}: ${error}")
    endif()
endfunction()
reject(short_shape "256xi32" "128xi32")
reject(long_shape "256xi32" "512xi32")
reject(rank "256xi32" "16x16xi32")
reject(dynamic "256xi32" "?xi32")
reject(element_type "256xi32" "256xi64")
reject(no_layout ", #blocked" "")
reject(zero_layout "blocked<2, 32, 4>" "blocked<0, 32, 4>")
reject(overflow_layout "blocked<2, 32, 4>" "blocked<4294967295, 4294967295, 4>")
reject(start "start = 0" "start = 1")
reject(end "end = 256" "end = 255")
reject(warps "num_warps = 4" "num_warps = 8")
reject(elements "elements_per_lane = 2" "elements_per_lane = 1")

# No lowering for other TTGIR operations is provided yet.
set(input "module { func.func @splat(%x: i32) {
  %r = \"mini_gpu.splat\"(%x) {num_warps = 4 : i64, elements_per_lane = 2 : i64}
    : (i32) -> tensor<256xi32, #mini_gpu.blocked<2, 32, 4>>
  return
} }")
reject(splat "@splat" "@unsupported_splat")
