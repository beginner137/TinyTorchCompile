module {
  func.func @lane_indices(%tid: i32) -> (i32, i32) {
    %c2 = arith.constant 2 : i32
    %c1 = arith.constant 1 : i32

    %i0 = arith.muli %tid, %c2 : i32
    %i1 = arith.addi %i0, %c1 : i32

    return %i0, %i1 : i32, i32
  }
}