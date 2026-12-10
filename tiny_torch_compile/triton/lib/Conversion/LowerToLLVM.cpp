
#include "MiniTriton/IR/MiniTritonGPUAttrs.h"

#include "mlir/Dialect/LLVMIR/LLVMDialect.h"
#include "mlir/Dialect/GPU/IR/GPUDialect.h"
#include "mlir/Dialect/Arith/IR/Arith.h"
#include "mlir/IR/Builders.h"
#include "llvm/ADT/SmallVector.h"

namespace mini_triton
{
    mlir::Value getThreadId(
        mlir::OpBuilder &builder,
        mlir::Location loc)
    {
        auto tid = mlir::gpu::ThreadIdOp::create(
            builder, loc, mlir::gpu::Dimension::x);

        return mlir::arith::IndexCastOp::create(
            builder, loc, builder.getI32Type(), tid);
    }

    llvm::SmallVector<mlir::Value> buildThreadIndices(
        mlir::OpBuilder &builder,
        mlir::Location loc,
        mlir::Value tid,
        gpu::BlockedLayoutAttr layout)
    {
        auto constant = [&](int64_t n) -> mlir::Value
        {
            return mlir::arith::ConstantIntOp::create(
                builder, loc, n, 32);
        };

        // First logical element owned by this thread
        auto base = mlir::arith::MulIOp::create(
            builder, loc, tid, constant(layout.getSizePerThread()));

        llvm::SmallVector<mlir::Value> indices;

        for (unsigned slot = 0;
             slot < layout.getSizePerThread();
             ++slot)
        {

            auto index = mlir::arith::AddIOp::create(
                builder, loc, base, constant(slot));

            indices.push_back(index);
        }

        return indices;
    }

    mlir::Value packValues(
        mlir::OpBuilder &builder,
        mlir::Location loc,
        llvm::ArrayRef<mlir::Value> values)
    {
        llvm::SmallVector<mlir::Type> types;

        for (auto value : values)
            types.push_back(value.getType());

        // constructs !llvm.struct<(i32, i32)>
        auto structType = mlir::LLVM::LLVMStructType::getLiteral(
            builder.getContext(), types);

        mlir::Value packed =
            mlir::LLVM::UndefOp::create(
                builder, loc, structType);

        for (int64_t i = 0; i < values.size(); ++i)
        {
            packed = mlir::LLVM::InsertValueOp::create(
                builder, loc, packed, values[i],
                llvm::ArrayRef<int64_t>{i});
        }
        return packed;
    }
} // namespace mini_triton
