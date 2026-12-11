#include "MiniTriton/Conversion/LowerToGPU.h"
#include "MiniTriton/IR/MiniTritonOps.h"
#include "MiniTriton/IR/MiniTritonGPUOps.h"

#include "mlir/IR/PatternMatch.h"
#include "mlir/Transforms/GreedyPatternRewriteDriver.h"

#include "MiniTriton/IR/MiniTritonGPUAttrs.h"
#include "mlir/Dialect/Func/IR/FuncOps.h"
#include <limits>

namespace mini_triton
{

    struct SplatToGPUPattern
        : mlir::OpRewritePattern<SplatOp>
    {

        using OpRewritePattern::OpRewritePattern;

        mlir::LogicalResult matchAndRewrite(
            SplatOp op,
            mlir::PatternRewriter &rewriter) const override
        {

            rewriter.replaceOpWithNewOp<gpu::SplatOp>(
                op,
                op.getResult().getType(),
                op.getInput(),
                rewriter.getI64IntegerAttr(4),
                rewriter.getI64IntegerAttr(1));

            return mlir::success();
        }
    };

    struct MakeRangeToGPUPattern
        : mlir::OpRewritePattern<MakeRangeOp>
    {

        TargetInfo target_;

        MakeRangeToGPUPattern(
            mlir::MLIRContext *context,
            TargetInfo target) : OpRewritePattern<MakeRangeOp>(context),
                                 target_(target) {}

        mlir::LogicalResult matchAndRewrite(
            MakeRangeOp op,
            mlir::PatternRewriter &rewriter) const override
        {
            auto oldType = op.getResult().getType();
            unsigned sizePerThread = target_.sizePerThread ? target_.sizePerThread
                                                         : (target_.warpSize == 32 ? 2 : 1);
            auto layout = gpu::BlockedLayoutAttr::get(
                rewriter.getContext(),
                sizePerThread,
                target_.warpSize,
                target_.numWarps);

            auto gpuType = mlir::RankedTensorType::get(
                oldType.getShape(),
                oldType.getElementType(),
                layout);

            // Our demo function returns this tensor, so its
            // declared return type must change too.
            auto func = op->getParentOfType<mlir::func::FuncOp>();

            rewriter.modifyOpInPlace(func, [&]
                                     {
                auto oldFuncType = func.getFunctionType();
                func.setType(rewriter.getFunctionType(
                    oldFuncType.getInputs(), {gpuType}
                )); });

            rewriter.replaceOpWithNewOp<gpu::MakeRangeOp>(
                op,
                gpuType,
                op.getStartAttr(),
                op.getEndAttr(),
                rewriter.getI64IntegerAttr(target_.numWarps),
                rewriter.getI64IntegerAttr(sizePerThread));

            return mlir::success();
        }
    };

    mlir::LogicalResult lowerToGPU(mlir::ModuleOp module, TargetInfo target)
    {
        mlir::RewritePatternSet patterns(module.getContext());

        patterns.add<SplatToGPUPattern>(module.getContext());
        patterns.add<MakeRangeToGPUPattern>(
            module.getContext(), target);
        return mlir::applyPatternsGreedily(
            module.getOperation(),
            mlir::FrozenRewritePatternSet(std::move(patterns)));
    }

    struct LowerToGPUPass
        : mlir::PassWrapper<
              LowerToGPUPass,
              mlir::OperationPass<mlir::ModuleOp>>
    {
        TargetInfo target_{GPUVendor::NVIDIA, 32, 1};
        mlir::Pass::Option<unsigned> sizePerThread{
            *this, "size-per-thread", llvm::cl::desc("Elements owned by each thread"),
            llvm::cl::init(2)};
        mlir::Pass::Option<unsigned> numWarps{
            *this, "num-warps", llvm::cl::desc("Full NVIDIA warps per block"),
            llvm::cl::init(1)};

        LowerToGPUPass() = default;
        LowerToGPUPass(const LowerToGPUPass &other)
            : PassWrapper(other), target_(other.target_) {}

        explicit LowerToGPUPass(TargetInfo target)
            : target_(target)
        {
            sizePerThread = target.sizePerThread ? target.sizePerThread : (target.warpSize == 32 ? 2 : 1);
            numWarps = target.numWarps;
        }

        MLIR_DEFINE_EXPLICIT_INTERNAL_INLINE_TYPE_ID(LowerToGPUPass)
        llvm::StringRef getArgument() const override { return "mini-to-gpu"; }
        llvm::StringRef getDescription() const override { return "Assign blocked layouts to MiniTTIR ranges"; }

        void getDependentDialects(mlir::DialectRegistry &registry) const override
        {
            registry.insert<gpu::MiniTritonGPUDialect>();
        }

        void runOnOperation() override
        {
            target_.sizePerThread = sizePerThread;
            target_.numWarps = numWarps;
            if (!sizePerThread || !numWarps || numWarps > 32 ||
                uint64_t(sizePerThread) * target_.warpSize * numWarps > std::numeric_limits<int32_t>::max())
            {
                getOperation().emitError("requires positive layout factors, at most 32 warps, and an i32-sized block");
                return signalPassFailure();
            }
            auto check = getOperation().walk([&](MakeRangeOp op) {
                auto type = op.getResult().getType();
                if (op.getStart() != 0 || type.getDimSize(0) !=
                    int64_t(sizePerThread) * target_.warpSize * numWarps)
                {
                    op.emitError("requires start = 0 and a tensor covering exactly one full block");
                    return mlir::WalkResult::interrupt();
                }
                auto func = op->getParentOfType<mlir::func::FuncOp>();
                if (!func || func.getNumResults() != 1 || !op.getResult().hasOneUse() ||
                    !mlir::isa<mlir::func::ReturnOp>(*op.getResult().getUsers().begin()))
                {
                    op.emitError("range must be the single directly returned function result");
                    return mlir::WalkResult::interrupt();
                }
                return mlir::WalkResult::advance();
            });
            if (check.wasInterrupted())
                return signalPassFailure();
            if (mlir::failed(lowerToGPU(getOperation(), target_)))
            {
                signalPassFailure();
            }
        }
    };

    std::unique_ptr<mlir::Pass> createLowerToGPUPass(TargetInfo target)
    {
        return std::make_unique<LowerToGPUPass>(target);
    }

    void registerLowerToGPUPass()
    {
        mlir::PassRegistration<LowerToGPUPass>();
    }

} // namespace mini_triton
