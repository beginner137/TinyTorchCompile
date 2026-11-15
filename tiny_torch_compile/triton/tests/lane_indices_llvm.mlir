module {
  llvm.func @lane_indices(%arg0: i32) -> !llvm.struct<(i32, i32)> {
    %0 = llvm.mlir.constant(2 : i32) : i32
    %1 = llvm.mlir.constant(1 : i32) : i32
    %2 = llvm.mul %arg0, %0 : i32
    %3 = llvm.add %2, %1 : i32
    %4 = llvm.mlir.poison : !llvm.struct<(i32, i32)>
    %5 = llvm.insertvalue %2, %4[0] : !llvm.struct<(i32, i32)> 
    %6 = llvm.insertvalue %3, %5[1] : !llvm.struct<(i32, i32)> 
    llvm.return %6 : !llvm.struct<(i32, i32)>
  }
}