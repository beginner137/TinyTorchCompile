
#include "MiniTriton/IR/MiniTritonGPUAttrs.h"
#include "MiniTriton/IR/MiniTritonGPUOps.h"
#include "MiniTriton/Conversion/LowerToLLVM.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include "mlir/Dialect/Func/Transforms/FuncConversions.h"
#include "mlir/Transforms/DialectConversion.h"
#include <limits>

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
    namespace
    {
        // One block, no masking or repeated tiles. Bound each multiplication
        // before performing it, since all index arithmetic below uses i32.
        bool isSupportedTensor(mlir::RankedTensorType type)
        {
            auto layout = mlir::dyn_cast_or_null<gpu::BlockedLayoutAttr>(type.getEncoding());
            if (!layout || type.getRank() != 1 || !type.hasStaticShape() ||
                !type.getElementType().isSignlessInteger(32))
                return false;
            int64_t elements = 1;
            for (unsigned factor : {layout.getSizePerThread(),
                                    layout.getThreadsPerWarp(), layout.getWarpsPerCTA()})
            {
                if (factor == 0 || elements > std::numeric_limits<int32_t>::max() / factor)
                    return false;
                elements *= factor;
            }
            return type.getDimSize(0) == elements;
        }

        struct BlockedTypeConverter : mlir::TypeConverter
        {
            BlockedTypeConverter()
            {
                addConversion([](mlir::Type type) -> mlir::Type {
                    // Do not let unsupported tensors fall through as identity conversions.
                    if (mlir::isa<mlir::ShapedType>(type))
                        return {};
                    return type;
                });
                addConversion([](mlir::RankedTensorType type) -> mlir::Type {
                    if (!isSupportedTensor(type))
                        return {};
                    auto layout = mlir::cast<gpu::BlockedLayoutAttr>(type.getEncoding());
                    llvm::SmallVector<mlir::Type> fields(
                        layout.getSizePerThread(), type.getElementType());
                    return mlir::LLVM::LLVMStructType::getLiteral(type.getContext(), fields);
                });
            }
        };

        struct MakeRangeOpLowering : mlir::OpConversionPattern<gpu::MakeRangeOp>
        {
            using OpConversionPattern::OpConversionPattern;

            mlir::LogicalResult matchAndRewrite(
                gpu::MakeRangeOp op, OpAdaptor,
                mlir::ConversionPatternRewriter &rewriter) const override
            {
                auto type = op.getResult().getType();
                if (!isSupportedTensor(type))
                    return op.emitError("requires a static 1D i32 blocked tensor covering exactly one block, "
                                        "with positive layout factors and an i32-sized element count");
                auto layout = mlir::cast<gpu::BlockedLayoutAttr>(type.getEncoding());
                if (op.getStart() != 0 || op.getEnd() != type.getDimSize(0))
                    return op.emitError("requires start = 0 and end equal to the tensor length");
                if (op.getNumWarps() != layout.getWarpsPerCTA() ||
                    op.getElementsPerLane() != layout.getSizePerThread())
                    return op.emitError("num_warps and elements_per_lane must match the blocked layout");

                // Launch contract: blockDim = (threadsPerWarp * warpsPerCTA, 1, 1).
                auto tid = getThreadId(rewriter, op.getLoc());
                auto indices = buildThreadIndices(rewriter, op.getLoc(), tid, layout);
                rewriter.replaceOp(op, packValues(rewriter, op.getLoc(), indices));
                return mlir::success();
            }
        };

        struct LowerToLLVMPass
            : mlir::PassWrapper<LowerToLLVMPass, mlir::OperationPass<mlir::ModuleOp>>
        {
            MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(LowerToLLVMPass)

            llvm::StringRef getArgument() const override { return "mini-gpu-to-llvm"; }
            llvm::StringRef getDescription() const override
            {
                return "Lower one-block MiniTriton GPU ranges to per-thread LLVM structs";
            }
            void getDependentDialects(mlir::DialectRegistry &registry) const override
            {
                registry.insert<mlir::gpu::GPUDialect, mlir::arith::ArithDialect,
                                mlir::LLVM::LLVMDialect, mlir::func::FuncDialect>();
            }
            void runOnOperation() override
            {
                auto &context = getContext();
                BlockedTypeConverter converter;
                mlir::RewritePatternSet patterns(&context);
                patterns.add<MakeRangeOpLowering>(converter, &context);
                mlir::populateFunctionOpInterfaceTypeConversionPattern<mlir::func::FuncOp>(patterns, converter);
                mlir::populateReturnOpTypeConversionPattern(patterns, converter);

                mlir::ConversionTarget target(context);
                target.addLegalOp<mlir::ModuleOp>();
                target.addIllegalDialect<gpu::MiniTritonGPUDialect>();
                // These dialects remain at this intermediate stage, but tensor
                // operations cannot be silently treated as per-thread scalar ops.
                target.addDynamicallyLegalDialect<mlir::gpu::GPUDialect,
                    mlir::arith::ArithDialect, mlir::LLVM::LLVMDialect>(
                    [&](mlir::Operation *op) { return converter.isLegal(op); });
                target.addDynamicallyLegalOp<mlir::func::FuncOp>([&](mlir::func::FuncOp op) {
                    return converter.isSignatureLegal(op.getFunctionType()) &&
                           converter.isLegal(&op.getBody());
                });
                target.addDynamicallyLegalOp<mlir::func::ReturnOp>(
                    [&](mlir::func::ReturnOp op) { return converter.isLegal(op); });
                if (mlir::failed(mlir::applyFullConversion(getOperation(), target, std::move(patterns))))
                    signalPassFailure();
            }
        };
    } // namespace

    std::unique_ptr<mlir::Pass> createLowerToLLVMPass()
    {
        return std::make_unique<LowerToLLVMPass>();
    }

    void registerLowerToLLVMPass()
    {
        mlir::PassRegistration<LowerToLLVMPass>();
    }
} // namespace mini_triton
