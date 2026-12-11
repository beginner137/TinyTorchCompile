#!/usr/bin/env python3
"""Run the make_range teaching example through installed MLIR/LLVM to sm_80 PTX.

Only module packaging is adapted here; all operation conversions use MLIR passes.
This is deliberately specific to the single-module make_range fixture.
"""
import os
from pathlib import Path
import shlex
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[1]
os.chdir(ROOT)
OUT = Path('build/nvidia')
OUT.mkdir(parents=True, exist_ok=True)


def run(*args):
    print('+ ' + shlex.join(map(str, args)), flush=True)
    subprocess.run(list(map(str, args)), check=True)


def tool(name):
    # LLVM_BIN can select one coherent LLVM installation instead of PATH.
    path = str(Path(os.environ['LLVM_BIN']) / name) if 'LLVM_BIN' in os.environ else shutil.which(name)
    if not path or not Path(path).is_file():
        raise RuntimeError(f'Missing {name}; set LLVM_BIN to the LLVM bin directory')
    return path


mlir_opt, translate, llc, opt = map(tool, ['mlir-opt', 'mlir-translate', 'llc', 'opt'])
for executable in (mlir_opt, translate, llc):
    run(executable, '--version')
run('cmake', '--build', 'build', '--target', 'mini-triton-opt')
run('build/mini-triton-opt', '--mini-gpu-to-llvm', 'tests/make_range.mlir',
    '-o', OUT / '01-thread.mlir')

# The GPU conversion pass is anchored on gpu.module. Keep func.func: the
# standard Func conversion preserves its result and ordinary device-function ABI.
source = (OUT / '01-thread.mlir').read_text().strip().splitlines()
if source[0] != 'module {' or source[-1] != '}':
    raise RuntimeError('Expected the fixture to produce a plain builtin.module')
wrapped = ['module {', '  gpu.module @device {']
wrapped += ['  ' + line for line in source[1:-1]]
wrapped += ['  }', '}']
(OUT / '02-device.mlir').write_text('\n'.join(wrapped) + '\n')

run(mlir_opt, OUT / '02-device.mlir',
    '--pass-pipeline=builtin.module(convert-func-to-llvm,gpu.module(convert-gpu-to-nvvm),convert-arith-to-llvm,reconcile-unrealized-casts)',
    '-o', OUT / '03-nvvm.mlir')

# mlir-translate translates a builtin.module; translating the enclosing host
# module would silently omit this gpu.module's function. Extract its body.
converted = (OUT / '03-nvvm.mlir').read_text().strip().splitlines()
if converted[:2] != ['module {', '  gpu.module @device {'] or converted[-2:] != ['  }', '}']:
    raise RuntimeError('Expected exactly one device module in the generated output')
body = '\n'.join(line[2:] for line in converted[2:-2])
if 'gpu.' in body or 'func.func' in body or 'arith.' in body or 'unrealized_conversion_cast' in body:
    raise RuntimeError('Device body was not fully converted to LLVM + NVVM')
(OUT / '04-llvm-nvvm.mlir').write_text(
    'module attributes {llvm.target_triple = "nvptx64-nvidia-cuda"} {\n' + body + '\n}\n')
run(mlir_opt, OUT / '04-llvm-nvvm.mlir', '-o', os.devnull)
run(translate, '--mlir-to-llvmir', OUT / '04-llvm-nvvm.mlir', '-o', OUT / '05-make_range.ll')
run(opt, '-passes=verify', '-disable-output', OUT / '05-make_range.ll')
run(llc, '-mtriple=nvptx64-nvidia-cuda', '-mcpu=sm_80', '-O2', '-filetype=asm',
    OUT / '05-make_range.ll', '-o', OUT / '06-make_range.ptx')

llvm_ir = (OUT / '05-make_range.ll').read_text()
ptx = (OUT / '06-make_range.ptx').read_text()
if 'define { i32, i32 } @make_range()' not in llvm_ir or 'ret { i32, i32 }' not in llvm_ir:
    raise RuntimeError('LLVM IR lost the function or its struct return')
if 'ptx_kernel' in llvm_ir or '.entry' in ptx or '.visible .func' not in ptx:
    raise RuntimeError('Expected an externally visible device function, not a kernel')
if '.target sm_80' not in ptx or 'func_retval0[8]' not in ptx:
    raise RuntimeError('Expected sm_80 PTX with an eight-byte return value')
for name in ['01-thread.mlir', '02-device.mlir', '03-nvvm.mlir',
             '04-llvm-nvvm.mlir', '05-make_range.ll', '06-make_range.ptx']:
    print(f'\n--- {OUT / name} ---\n{(OUT / name).read_text()}', flush=True)
