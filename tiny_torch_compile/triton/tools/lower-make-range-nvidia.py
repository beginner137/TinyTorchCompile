#!/usr/bin/env python3
"""Original MLIR fixture walkthrough, using the shared Python NVIDIA backend."""
from pathlib import Path
import subprocess
import sys

# Allow this standalone tool to import the repository package from any cwd.
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from tiny_torch_compile.triton.compiler.backend import ROOT, compile_thread_ir, run, mini_opt, tool


def main():
    out = ROOT / 'build/nvidia'
    out.mkdir(parents=True, exist_ok=True)
    for name in ('mlir-opt', 'mlir-translate', 'llc'):
        subprocess.run([tool(name), '--version'], check=True)
    subprocess.run(['cmake', '--build', str(ROOT / 'build'), '--target', 'mini-triton-opt'], check=True)
    thread = run([mini_opt(), '--mini-gpu-to-llvm'], (ROOT / 'tests/make_range.mlir').read_text())
    device, nested, nvvm, llvm_ir, ptx = compile_thread_ir(thread)
    artifacts = dict(zip(
        ['01-thread.mlir', '02-device.mlir', '03-nvvm.mlir',
         '04-llvm-nvvm.mlir', '05-make_range.ll', '06-make_range.ptx'],
        [thread, device, nested, nvvm, llvm_ir, ptx]))
    for name, contents in artifacts.items():
        (out / name).write_text(contents)
        print(f'\n--- {out / name} ---\n{contents}')


if __name__ == '__main__':
    main()
