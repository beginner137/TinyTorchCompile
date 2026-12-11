#include "MiniTriton/Conversion/LowerToLLVM.h"
#include "MiniTriton/Conversion/LowerToGPU.h"
#include "MiniTriton/IR/MiniTritonDialect.h"
#include "MiniTriton/IR/MiniTritonGPU.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/GPU/IR/GPUDialect.h"
#include "mlir/Dialect/LLVMIR/LLVMDialect.h"
#include "mlir/Tools/mlir-opt/MlirOptMain.h"

int main(int argc, char **argv)
{
    mlir::DialectRegistry registry;
    registry.insert<mini_triton::MiniTritonDialect, mini_triton::gpu::MiniTritonGPUDialect,
                    mlir::func::FuncDialect, mlir::gpu::GPUDialect,
                    mlir::arith::ArithDialect, mlir::LLVM::LLVMDialect>();
    mini_triton::registerLowerToLLVMPass();
    mini_triton::registerLowerToGPUPass();
    return mlir::asMainReturnCode(
        mlir::MlirOptMain(argc, argv, "MiniTriton optimizer\n", registry));
}
