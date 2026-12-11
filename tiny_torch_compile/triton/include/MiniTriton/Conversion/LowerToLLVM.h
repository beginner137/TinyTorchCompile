#pragma once

#include "mlir/Pass/Pass.h"
#include <memory>

namespace mini_triton
{
    std::unique_ptr<mlir::Pass> createLowerToLLVMPass();
    void registerLowerToLLVMPass();
}
